"""Checks behind ``agentos doctor``. Reading only: nothing is created, changed or repaired."""

from __future__ import annotations

import asyncio
import os
import shutil
import sqlite3
import stat
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from importlib import metadata
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.disk import FREE_SOME, LEAST_MB, LOW_MB, in_words, tightest
from app.core.resources import async_free_memory_mb
from app.core.switched_off import switched_off
from app.credentials.security import verify_secure_keyring_backend
from app.credentials.windows_vault import WindowsVault
from app.database.backup import newest_good_backup, out_of_reach
from app.database.models import ProviderCredential
from app.database.schema import (
    SCHEMA_REVISION,
    current_revision,
    cut_off_upgrade,
    restore_command,
)
from app.here import MAC, SAY_WHO_YOU_ARE, WSL, as_said_here, in_linux, windows_disks
from app.inference.config import InferenceConfig
from app.inference.free_models import approved_models, senior_names
from app.inference.providers.ollama.adapter import OllamaInferenceProvider
from app.paths import DatabaseConfigError, resolve_app_paths, resolve_database_url
from app.providers.copilot.adapter import keys_it_does_not_get
from app.providers.discovery import ProviderDiscovery, discover_providers
from app.providers.executable import find_provider_executable, only_on_a_mac
from app.security.git import LINE_ENDS, only_line_ends, run_git
from app.security.policy_service import PolicyService
from app.security.sandbox import has_sandbox
from app.services.coding_run_service import can_change_files

Status = Literal["ok", "warning", "problem"]
MINIMUM_PYTHON = (3, 12)
MAX_PATHS_CHECKED = 2000
ENDS_SOON = timedelta(days=3)
# What brings them, and what does not work without them.
_OPTIONAL_PACKAGES = {"openai-codex": "codex", "groq": "groq", "google-genai": "gemini"}
_LOCAL_ONLY = frozenset({"LOCAL", "LOCAL_ONLY"})

GET_GIT = in_linux("sudo apt install git")
GET_BWRAP = (
    f"Run: {in_linux('sudo apt install bubblewrap')}. If it is installed, this system does not let "
    'you use it: see "Linux and Windows" in the guide'
)


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    status: Status
    detail: str
    fix: str | None = None


def is_synced_to_icloud(path: Path, home: Path | None = None) -> bool:
    """macOS can move files under Desktop and Documents to iCloud, which breaks a venv."""
    base = (home or Path.home()).resolve()
    resolved = path.resolve()
    cloud = base / "Library" / "Mobile Documents"
    if resolved.is_relative_to(cloud):
        return True
    return any(
        resolved.is_relative_to(base / folder)
        and (cloud / "com~apple~CloudDocs" / folder).exists()
        for folder in ("Desktop", "Documents")
    )


def _python() -> Iterator[Check]:
    version = ".".join(map(str, sys.version_info[:3]))
    if sys.version_info >= MINIMUM_PYTHON:
        yield Check(name="Python", status="ok", detail=version)
    else:
        yield Check(
            name="Python",
            status="problem",
            detail=f"{version} is too old",
            fix="Install Python 3.13 and reinstall AgentOS with it.",
        )
    prefix = Path(sys.prefix)
    if is_synced_to_icloud(prefix):
        yield Check(
            name="Installation",
            status="warning",
            detail=f"{prefix} is synced by iCloud, which can remove or rename its files",
            fix="Install AgentOS outside Desktop and Documents, for example in ~/.agentos-venv.",
        )
    else:
        yield Check(name="Installation", status="ok", detail=str(prefix))


def _app_data() -> Iterator[Check]:
    root = resolve_app_paths().root_dir
    if not root.is_dir():
        yield Check(
            name="App data",
            status="problem",
            detail=f"{root} does not exist yet",
            fix="Run: agentos setup",
        )
        return
    exposed: list[Path] = []
    checked = 0
    for folder, names, files in os.walk(root):
        if "worktrees" in names:
            names.remove("worktrees")  # Copies of the user's own files, inside a private folder.
        for path in [Path(folder), *(Path(folder) / name for name in files)]:
            checked += 1
            try:
                if not path.is_symlink() and stat.S_IMODE(path.stat().st_mode) & 0o077:
                    exposed.append(path)
            except OSError:
                continue
        if checked > MAX_PATHS_CHECKED:
            break
    if exposed:
        open_root = bool(stat.S_IMODE(root.stat().st_mode) & 0o077)
        many = f"{len(exposed)} item(s)"
        yield Check(
            name="App data",
            status="problem" if open_root else "warning",
            detail=f"{many} can be read by other users, for example {exposed[0]}"
            if open_root
            # The folder around them is closed, so nobody gets to them. A copy of one would be open.
            else f"{many} would be open to other users in a copy or a backup, for example "
            f"{exposed[0]}. Here nobody else can reach them, because the folder itself is private",
            fix=f"Run: chmod -R go-rwx '{root}'",
        )
    else:
        yield Check(name="App data", status="ok", detail=f"{root} (private)")


def _database(cli_database: str | None) -> Iterator[Check]:
    try:
        _url, path = resolve_database_url(cli_database=cli_database)
    except DatabaseConfigError as exc:
        yield Check(name="Database", status="problem", detail=str(exc))
        return
    if path is None:
        yield Check(name="Database", status="warning", detail="in memory; nothing is kept")
        return
    if not path.is_file() or path.stat().st_size == 0:
        yield Check(
            name="Database",
            status="problem",
            detail=f"{path} is not set up yet",
            fix="Run: agentos setup",
        )
        return
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            result = connection.execute("PRAGMA integrity_check").fetchone()
        finally:
            connection.close()
        integrity = str(result[0]) if result else "no answer"
        revision = current_revision(path)
    except sqlite3.DatabaseError as exc:
        if out_of_reach(exc):  # Nobody should put an older state in the place of a good one.
            yield Check(
                name="Database",
                status="problem",
                detail=f"{path} cannot be read right now ({type(exc).__name__})",
                fix="Close other programs that use it, and look whether you may read the file. "
                "Then run: agentos doctor",
            )
            return
        integrity, revision = f"unreadable ({type(exc).__name__})", None
    if integrity != "ok":
        yield Check(
            name="Database",
            status="problem",
            detail=f"{path} is damaged: {integrity[:200]}",
            fix=_restore(path),
        )
    elif cut_off_upgrade(path) is not None:
        yield Check(
            name="Database",
            status="problem",
            detail=f"an upgrade of {path} was stopped in the middle",
            fix="Run: agentos db upgrade (it goes back to the backup from before and starts again)",
        )
    elif revision != SCHEMA_REVISION:
        yield Check(
            name="Database",
            status="problem",
            detail=f"{path} has schema {revision or 'none'}; this version needs {SCHEMA_REVISION}",
            fix="Run: agentos db upgrade (it makes a backup first)",
        )
    else:
        yield Check(name="Database", status="ok", detail=f"{path} (schema {revision}, intact)")


def _restore(path: Path) -> str:
    """The command with the newest good backup, or how to begin again if there is none."""
    paths = resolve_app_paths()
    backup = newest_good_backup(path, paths)
    if backup is None:
        # SQLite deletes them as soon as a new database is there.
        beside = [end for end in ("-wal", "-shm") if Path(f"{path}{end}").exists()]
        also = "".join(f"move {path}{end}, " for end in beside)
        return (
            f"No good backup of it was found in {paths.backups_dir}. To begin again with an empty "
            f"one, {also}move {path} to another folder and run: agentos setup"
        )
    return (
        "Restore your newest good backup. The damaged files are kept. Run: "
        f"{restore_command(backup, path, paths)}"
    )


def _disk() -> Check:
    found = tightest(resolve_app_paths().root_dir, Path.cwd())
    if found is None:
        return Check(name="Disk", status="warning", detail="free space could not be measured")
    free, place = found
    if free >= LOW_MB:
        return Check(name="Disk", status="ok", detail=f"{in_words(free)} free")
    return Check(
        name="Disk",
        status="problem" if free < LEAST_MB else "warning",
        detail=f"only {in_words(free)} free where {place} is",
        fix=f"{FREE_SOME} Old data of AgentOS: agentos db backups, agentos workspaces gc",
    )


def _keychain_policy_git() -> Iterator[Check]:
    backend = verify_secure_keyring_backend()
    vault = WSL and backend.available and backend.backend_name == "WindowsVault"
    if vault and (problem := WindowsVault().problem()):
        backend = backend.model_copy(update={"is_secure": False, "reason": problem})
    yield Check(
        name=as_said_here("Keychain"),
        status="ok" if (safe := backend.is_secure and backend.available) else "warning",
        detail=backend.reason,
        fix=None if safe else "Without it, API keys cannot be saved.",
    )
    policy, warning = PolicyService().load_with_status()
    yield Check(
        name="Policy",
        status="problem" if warning else "ok",
        detail=f"permission {policy.permission_mode}, routing {policy.routing_mode}, paid APIs off"
        + (f" ({warning}; safe defaults in use)" if warning else ""),
        fix="Check it with: agentos policy show" if warning else None,
    )
    if not has_sandbox():
        said = as_said_here(
            "macOS offers none here: agents that use tools, checks and hooks do not start"
        )
        yield Check(name="Sandbox", status="problem", detail=said, fix=None if MAC else GET_BWRAP)
    elif not PolicyService().in_force().sandbox_checks:
        yield Check(
            name="Sandbox",
            status="warning",
            detail="agents are in it, but the tests of your projects have all your rights",
            fix="agentos policy set --sandbox-checks",
        )
    else:
        said = "around agents with tools, checks and new hooks"
        yield Check(name="Sandbox", status="ok", detail=said)
    git = shutil.which("git")
    yield Check(
        name="Git",
        status="ok" if git else "problem",
        detail=git or "not installed",
        fix=None if git else f"Run: {'xcode-select --install' if MAC else GET_GIT}",
    )
    # Everybody who works on a Mac has said it. A new Ubuntu knows nobody.
    who = ("var", "GIT_COMMITTER_IDENT")
    if git and not MAC and run_git(Path.cwd(), *who, check=False).returncode != 0:
        yield Check(
            name="Git name",
            status="warning",
            detail="Git does not know your name here, so AgentOS could save no change",
            fix=SAY_WHO_YOU_ARE,
        )


def _windows_disk(folder: Path) -> Check | None:
    """What a project on the disk of Windows brings along, seen from WSL."""
    if not WSL or not any(folder.resolve().is_relative_to(disk) for disk in windows_disks()):
        return None
    name, slow = "Windows disk", "this folder lies on the disk of Windows, which is slow from WSL"
    if not (files := only_line_ends(folder)):
        return Check(name=name, status="ok", detail=slow)
    return Check(
        name=name,
        status="warning",
        detail=f"Git says that {len(files)} file(s) have changed, but only their line ends differ",
        fix=f"Run once in this folder: {LINE_ENDS}",
    )


async def _memory(needed: int) -> Check:
    available = await async_free_memory_mb()
    if available is None:
        return Check(name="Memory", status="warning", detail="could not be measured")
    if available < needed:
        return Check(
            name="Memory",
            status="warning",
            detail=f"{available:.0f} MB available; loading a local model needs {needed} MB",
            fix="Close other apps before using local models.",
        )
    return Check(name="Memory", status="ok", detail=f"{available:.0f} MB available")


def _copy_in_memory(path: Path) -> sqlite3.Connection:
    memory = sqlite3.connect(":memory:", check_same_thread=False)
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)) as source:
        source.backup(memory)
    return memory


@contextmanager
def _saved(cli_database: str | None) -> Iterator[Session | None]:
    """What the database holds, or ``None`` if it cannot be used. Nothing can be written.

    A copy, because each connection of AgentOS sets the journal of SQLite. A database that was
    just restored has another one, and could not be opened for reading only.
    """
    try:
        _url, path = resolve_database_url(cli_database=cli_database)
        usable = path is not None and current_revision(path) == SCHEMA_REVISION
    except (DatabaseConfigError, sqlite3.DatabaseError):
        usable, path = False, None
    if not usable or path is None:
        yield None
        return
    engine = create_engine("sqlite://", creator=lambda: _copy_in_memory(path))
    try:
        with Session(engine) as session:
            yield session
    finally:
        engine.dispose()


def _connected(session: Session | None) -> set[str]:
    if session is None:
        return set()
    rows = session.query(ProviderCredential.provider_type).filter(
        ProviderCredential.revoked_at.is_(None)
    )
    return {name for (name,) in rows}


def _packages(session: Session | None) -> Iterator[Check]:
    """The packages that an installation may lack, and whether something here needs them."""
    there, missing, needed = [], [], []
    connected = _connected(session) | ({"codex"} if find_provider_executable("codex") else set())
    for package, provider in _OPTIONAL_PACKAGES.items():
        try:
            there.append(f"{package} {metadata.version(package)}")
        except metadata.PackageNotFoundError:
            (needed if provider in connected else missing).append(package)
    detail = ", ".join(there) or "none installed"
    if missing:
        detail += f"; not installed and not needed: {', '.join(missing)}"
    if needed:
        yield Check(
            name="Optional packages",
            status="warning",
            detail=f"missing: {', '.join(needed)}, so AgentOS cannot use "
            + ", ".join(_OPTIONAL_PACKAGES[package] for package in needed),
            fix=f"In the folder of the source code: {sys.prefix}/bin/pip install "
            "--require-hashes -r backend/requirements-extras.lock",
        )
    else:
        yield Check(name="Optional packages", status="ok", detail=detail)


def _allowed_models(session: Session | None) -> Iterator[Check]:
    if session is None:
        return  # What is wrong with the database is said already.
    allowed = approved_models(session)
    if not allowed:
        yield Check(
            name="Allowed models",
            status="warning",
            detail="no hosted model is allowed (optional)",
            fix="To let free models work for you: agentos connect <provider>, then "
            "agentos models allow <provider>",
        )
        return
    counted: dict[str, int] = {}
    for provider, _model in allowed:
        counted[provider] = counted.get(provider, 0) + 1
    detail = ", ".join(f"{name}: {count}" for name, count in sorted(counted.items()))
    soon = sorted(
        {name for (name, _), ends in allowed.items() if ends - datetime.now(UTC) < ENDS_SOON}
    )
    yield Check(
        name="Allowed models",
        status="warning" if soon else "ok",
        detail=detail + (f"; some of {', '.join(soon)} end within 3 days" if soon else ""),
        fix="Allow them again: " + ", ".join(f"agentos models allow {name}" for name in soon)
        if soon
        else None,
    )


def _can_start(item: ProviderDiscovery) -> bool:
    """Codex needs its program and a package of AgentOS, the others only their program."""
    if item.provider_type == "codex":
        return item.usage_supported and item.executable_path not in {None, "openai-codex"}
    return item.executable_path is not None


async def _coding_agents(session: Session | None, routing: str) -> list[Check]:
    checks: list[Check] = []
    found = await discover_providers()
    off = switched_off(session) if session is not None else set()
    names = [item.provider_type for item in found if _can_start(item)]
    signed_out = {i.provider_type for i in found if i.authentication == "UNAUTHENTICATED"}
    if session is not None and routing not in _LOCAL_ONLY:
        names += senior_names(session)
    # The same question that a run asks: who may change files, and is not switched off.
    leads = [name for name in names if can_change_files(name)]
    active = [name for name in leads if not {name, name.partition(":")[0]} & off]
    ready = [name for name in active if name not in signed_out]
    for item in found:
        if item.executable_path is None:
            checks.append(
                Check(
                    name=item.display_name,
                    status="ok" if ready else "warning",
                    detail="only on a Mac so far (optional)"
                    if only_on_a_mac(item.provider_type)
                    else "not installed (optional)",
                )
            )
            continue
        if not _can_start(item):
            lacks = "its program" if item.usage_supported else "the package openai-codex"
            checks.append(
                Check(
                    name=item.display_name,
                    status="ok" if ready else "warning",
                    detail=f"cannot be used, because {lacks} is not installed (optional)",
                )
            )
            continue
        signed_in = {
            "AUTHENTICATED": "signed in",
            "UNAUTHENTICATED": "signed out",
            "UNKNOWN": "sign-in not checked",
        }.get(item.authentication, item.authentication)
        checks.append(
            Check(
                name=item.display_name,
                status="warning" if item.authentication == "UNAUTHENTICATED" else "ok",
                detail=f"{item.version or 'version unknown'}, {signed_in}",
                fix=keys_it_does_not_get() if item.provider_type == "copilot" else None,
            )
        )
    checks.append(_who_leads(leads, active, ready, off))
    return checks


def _who_leads(leads: list[str], active: list[str], ready: list[str], off: set[str]) -> Check:
    name = "Coding agents"
    if ready:
        return Check(name=name, status="ok", detail=f"can change files: {', '.join(ready)}")
    if active:
        return Check(
            name=name,
            status="problem",
            detail=f"signed out: {', '.join(active)}",
            fix="Sign in to one of them. `agentos connect <name>` says how.",
        )
    if leads:
        # An API model is mostly off because its provider is.
        switch = leads[0] if leads[0] in off else leads[0].partition(":")[0]
        return Check(
            name=name,
            status="problem",
            detail=f"switched off: {', '.join(leads)}",
            fix=f"Switch one on: agentos providers enable {switch}",
        )
    return Check(
        name=name,
        status="problem",
        detail="none installed that can change files",
        fix=(
            "Let a free API model do it: "
            if only_on_a_mac("copilot")
            else "Install Google Antigravity (agy), GitHub Copilot CLI or OpenAI Codex and sign "
            "in. Or let a free API model do it: "
        )
        + "agentos connect gemini, then agentos models allow gemini --senior",
    )


async def _ollama(config: InferenceConfig) -> Check:
    provider = OllamaInferenceProvider(config=config.ollama)
    try:
        health = await provider.health_check()
        if health.status != "HEALTHY":
            return Check(
                name="Ollama",
                status="warning",
                detail=f"not reachable at {provider.base_url}",
                fix="Start the Ollama app to use local models.",
            )
        models = await provider.discover_models()
    except Exception as exc:
        return Check(name="Ollama", status="warning", detail=f"{type(exc).__name__}: {exc}")
    finally:
        await provider.close()
    small = [m.model_id for m in models if (m.size_bytes or 0) <= config.ollama.max_model_bytes]
    if not small:
        return Check(
            name="Ollama",
            status="warning",
            detail=as_said_here(f"{len(models)} model(s), none small enough for this Mac"),
            fix="Run: ollama pull gemma3:1b",
        )
    return Check(name="Ollama", status="ok", detail=f"usable models: {', '.join(small)}")


async def run_checks(*, cli_database: str | None = None) -> list[Check]:
    config = InferenceConfig()
    checks = [*_python(), *_app_data(), *_database(cli_database), *_keychain_policy_git()]
    if (windows := _windows_disk(Path.cwd())) is not None:
        checks.append(windows)
    with _saved(cli_database) as session:
        try:
            _connected(session)
        except SQLAlchemyError:
            session = None  # Locked or damaged, which is said already.
        checks += [*_packages(session), *_allowed_models(session)]
        agents = await _coding_agents(session, PolicyService().load().routing_mode)
    memory, ollama = await asyncio.gather(
        _memory(config.ollama.min_available_memory_mb), _ollama(config)
    )
    return [*checks, _disk(), memory, *agents, ollama]
