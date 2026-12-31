"""What AgentOS has put where, and the command that removes each thing. Nothing is removed here."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session

from app.credentials.manager import CredentialManager
from app.database.models import IntegrationProposal, Project, ProviderCredential
from app.here import MAC, WSL, as_said_here
from app.mcp.auth import MCP_PROVIDER_TYPE
from app.paths import AppPaths, resolve_app_paths
from app.security.git import run_git
from app.services.project_folders import OPEN_CHANGES

# Where the coding agents keep their MCP servers, and the name of that part.
_MCP_SETTINGS = (
    ("~/.gemini/config/mcp_config.json", "mcpServers"),
    ("~/.gemini/settings.json", "mcpServers"),
    ("~/.copilot/mcp-config.json", "mcpServers"),
    ("~/.codex/config.toml", "mcp_servers"),
)
_LINKS = ("/opt/homebrew/bin/agentos", "/usr/local/bin/agentos", "~/.local/bin/agentos")
_BRANCHES = "refs/heads/agentos/task-*"


@dataclass
class Part:
    """One kind of thing: what there is, and how to remove it."""

    title: str
    found: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)


def uninstall_plan(db: Session | None, database: Path | None = None) -> list[Part]:
    """Everything in the order in which it has to go. Keys first: only AgentOS knows them all."""
    paths = resolve_app_paths()
    projects = db.query(Project).order_by(Project.created_at).all() if db is not None else []
    parts = [
        *([_unfinished(db, projects)] if db is not None else []),
        *([_keychain(db, projects)] if db is not None else []),
        _other_programs(),
        _data(paths, database),
        *(_in_project(project, paths) for project in projects),
        _program(),
    ]
    return [part for part in parts if part.found]


def _unfinished(db: Session, projects: list[Project]) -> Part:
    part = Part("Changes that still wait for your decision (they would be lost)")
    for project in projects:
        waiting = (
            db.query(IntegrationProposal)
            .filter_by(project_id=project.id)
            .filter(IntegrationProposal.status.in_(OPEN_CHANGES))
            .count()
        )
        if waiting:
            part.found.append(f"{waiting} in {project.root_path}")
            part.commands.append(
                f"agentos --project {shlex.quote(project.root_path)} integration proposals"
            )
    return part


def _keychain(db: Session, projects: list[Project]) -> Part:
    """Names only. No key is read for this."""
    part = Part(as_said_here("Keys and tokens in the Keychain of macOS"))
    folders = {project.id: project.root_path for project in projects}
    rows = (
        db.query(ProviderCredential)
        .filter(
            ProviderCredential.revoked_at.is_(None),
            ProviderCredential.credential_name != "native_auth",
        )
        .order_by(ProviderCredential.provider_type, ProviderCredential.credential_name)
    )
    for row in rows:
        service, account = CredentialManager._keychain_coords(
            row.provider_type, row.credential_name
        )
        part.found.append(f"{service} ({account})")
        if row.provider_type != MCP_PROVIDER_TYPE:
            command = f"agentos disconnect {row.provider_type}"
        else:
            client, _, project = row.credential_name.partition(":")
            if project in folders:
                place = shlex.quote(folders[project])
                command = f"agentos --project {place} mcp revoke {shlex.quote(client)}"
            else:
                command = _delete_key(service, account)
        if command not in part.commands:
            part.commands.append(command)
    return part


def _delete_key(service: str, account: str) -> str:
    """For an access of a project that is gone, so AgentOS has no command of its own for it."""
    if MAC:
        name = f"-s {shlex.quote(service)} -a {shlex.quote(account)}"
        return f"security delete-generic-password {name}"
    if WSL:
        return "bash ~/.agentos/package/scripts/uninstall.sh --data --plan"
    return f"secret-tool clear service {shlex.quote(service)} username {shlex.quote(account)}"


def _other_programs() -> Part:
    part = Part('Entries named "agentos" in the settings of other programs')
    for name, section in _MCP_SETTINGS:
        path = Path(name).expanduser()
        if _names_agentos(path, section):
            # Not as a comment behind the command: zsh takes that for more words of it.
            part.found.append(f'{path}: take out "agentos" below "{section}"')
            part.commands.append(f"{'open -t' if MAC else 'nano'} {shlex.quote(str(path))}")
    return part


def _names_agentos(path: Path, section: str) -> bool:
    try:
        text = path.read_text(encoding="utf-8")
        facts = tomllib.loads(text) if path.suffix == ".toml" else json.loads(text)
    except (OSError, ValueError):
        return False
    servers = facts.get(section) if isinstance(facts, dict) else None
    return isinstance(servers, dict) and "agentos" in servers


def _size(folder: Path) -> int:
    total = 0
    for place, _folders, names in os.walk(folder):
        for name in names:
            try:
                total += (Path(place) / name).lstat().st_size
            except OSError:
                continue
    return total


def in_words(size: int) -> str:
    return f"{size / 1e9:.1f} GB" if size >= 1e9 else f"{max(size, 100_000) / 1e6:.1f} MB"


def _data(paths: AppPaths, database: Path | None) -> Part:
    part = Part("The data of AgentOS: database, backups, project memory, copies of projects, logs")
    if paths.root_dir.is_dir():
        part.found.append(f"{paths.root_dir} ({in_words(_size(paths.root_dir))})")
        part.commands.append(f"rm -r {shlex.quote(str(paths.root_dir))}")
    if database is not None and database.is_file():
        if not database.resolve().is_relative_to(paths.root_dir):
            part.found.append(f"{database} (a database that you have named yourself)")
            files = " ".join(shlex.quote(f"{database}{end}") for end in ("", "-wal", "-shm"))
            part.commands.append(f"rm -f {files}")
    return part


def _in_project(project: Project, paths: AppPaths) -> Part:
    root = Path(project.root_path)
    part = Part(f"In your project {root}")
    if not (root / ".git").exists():
        return part
    place = shlex.quote(str(root))
    listed = run_git(root, "worktree", "list", "--porcelain", check=False).stdout.splitlines()
    copies = [
        line.removeprefix("worktree ")
        for line in listed
        if line.startswith("worktree ")
        and Path(line.removeprefix("worktree ")).is_relative_to(paths.root_dir)
    ]
    if copies:
        part.found.append(
            f"the entries of {len(copies)} copies of the project in Git (once the data is gone)"
        )
        part.commands.append(f"git -C {place} worktree prune")
    branches = _refs(root, _BRANCHES)
    kept = _refs(root, "refs/agentos/")
    if branches:
        merged = set(_refs(root, _BRANCHES, "--merged", "HEAD"))
        only_here = [name for name in branches if name not in merged]
        lost = f", {len(only_here)} with work that is not merged" if only_here else ""
        part.found.append(f"{len(branches)} branches agentos/task-...{lost}")
    if kept:
        part.found.append(f"{len(kept)} earlier versions of changes below refs/agentos/")
    if branches or kept:
        part.commands.append(
            f"git -C {place} for-each-ref --format='delete %(refname)' '{_BRANCHES}' "
            f"refs/agentos/ | git -C {place} update-ref --stdin"
        )
    shared = root / ".agentos" / "context"
    if shared.is_dir() and not shared.is_symlink():
        part.found.append(f"{shared}, the project memory that you have shared")
        part.commands.append(f"rm -r {shlex.quote(str(shared))}")
    if part.found and (root / ".agentos.json").is_file():
        part.found.append(".agentos.json with your checks. It is yours and does no harm")
    return part


def _refs(root: Path, prefix: str, *options: str) -> list[str]:
    shown = run_git(root, "for-each-ref", "--format=%(refname)", *options, prefix, check=False)
    return shown.stdout.splitlines()


def _program() -> Part:
    part = Part("The program itself")
    prefix = Path(sys.prefix)
    links = {Path(name).expanduser() for name in _LINKS}
    if found := shutil.which("agentos"):
        links.add(Path(found))
    for link in sorted(links):
        if link.is_symlink() and link.resolve().is_relative_to(prefix.resolve()):
            part.found.append(f"{link}, a link to it")
            part.commands.append(f"rm {shlex.quote(str(link))}")
    package = Path.home() / ".agentos" / "package"
    if (package / "scripts" / "uninstall.sh").is_file():
        part.found.append(f"{package}, what the installer has kept, with the uninstaller")
        part.commands.append(f"rm -r {shlex.quote(str(package))}")
    if (prefix / "pyvenv.cfg").is_file():
        part.found.append(f"{prefix}, the Python environment it runs in")
        part.commands.append(f"rm -r {shlex.quote(str(prefix))}")
    else:
        part.found.append(f"the package agentos in {prefix}")
        part.commands.append(f"{shlex.quote(sys.executable)} -m pip uninstall agentos")
    return part
