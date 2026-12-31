"""The first and the last steps with AgentOS: which version, is it ready, a new folder, backups."""

# ruff: noqa: F811 - fixtures of other test files are used by name
from __future__ import annotations

import asyncio
import json
import re
import shlex
import shutil
import sqlite3
import subprocess
import zipfile
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import (
    IntegrationProposal,
    ModelEligibility,
    Project,
    Provider,
    ProviderCredential,
    Task,
    Workspace,
)
from app.database.schema import SCHEMA_REVISION
from app.database.session import create_agentos_engine, create_session_factory
from app.diagnostics import Check, run_checks
from app.here import MAC
from app.inference.free_models import approve_models
from app.inference.registry import InferenceModelRegistry
from app.memory.markdown_store import MarkdownMemoryStore
from app.services.project_service import ensure_project, find_project
from app.tests.fake_agent import install_fake_agent
from app.tests.pty_terminal import BACKEND, PtyTerminal
from app.tests.test_cli_and_terminal import (  # noqa: F401
    FIXED,
    agentos,
    agents,
    git,
    home,
    open_terminal,
    prepared_home,
    repo,
)
from app.tests.test_free_models import LLAMA, TERMS, hosted
from app.tests.test_offline_gate6_second_look import finish, waiting_change
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_workflow_end_to_end import Terminal

Opener = Callable[..., PtyTerminal]
UNITTEST = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n"


def flat(text: str) -> str:
    return " ".join(text.split())


@pytest.fixture
def saved(home: Path) -> Iterator[Session]:
    """The database that the commands use, as another window would have it open."""
    engine = create_agentos_engine()
    session = create_session_factory(engine)()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def everything(folder: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(folder)): path.read_bytes()
        for path in sorted(folder.rglob("*"))
        # SQLite moves its own journal into the file when the last window closes.
        if path.is_file() and not path.name.startswith("agentos.db") and path.suffix != ".jsonl"
    }


# -- version -------------------------------------------------------------------------------------


@pytest.mark.skipif(not (BACKEND / "app" / "version.py").exists(), reason="no source here")
def test_the_version_tells_two_builds_apart(tmp_path: Path) -> None:
    from app.version import build

    empty = tmp_path / "home"
    shown = agentos(tmp_path, "--version", AGENTOS_HOME=str(empty))
    assert shown.returncode == 0, shown.stderr
    first, second, third = shown.stdout.splitlines()
    assert re.fullmatch(r"AgentOS \d+\.\d+\.\d+.*", first)
    assert third == f"Database schema {SCHEMA_REVISION}"
    assert not (empty / "agentos.db").exists(), "asking for the version sets nothing up"
    by_hand = subprocess.run(
        'find app -name "*.py" -not -path "app/tests/*" | LC_ALL=C sort | xargs shasum | shasum',
        shell=True, cwd=BACKEND, capture_output=True, text=True, check=True,
    ).stdout[:16]  # fmt: skip
    assert second.startswith(f"Build {by_hand}") and build() == by_hand
    (tmp_path / "app" / "tests").mkdir(parents=True)
    (tmp_path / "app" / "a.py").write_text("A = 1\n")
    one = build(tmp_path / "app")
    (tmp_path / "app" / "tests" / "test_a.py").write_text("x\n")
    assert build(tmp_path / "app") == one, "an installation has no tests"
    (tmp_path / "app" / "a.py").write_text("A = 2\n")
    assert build(tmp_path / "app") != one


# -- doctor --------------------------------------------------------------------------------------


def doctor() -> dict[str, Check]:
    return {check.name: check for check in asyncio.run(run_checks())}


def program(folder: Path, name: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("#!/bin/sh\necho 1.0\n")
    (folder / name).chmod(0o755)


def test_doctor_is_content_with_codex_alone(home: Path, agents: Path) -> None:
    assert doctor()["Coding agents"].status == "problem"
    program(agents, "codex")
    found = doctor()
    assert found["Coding agents"].status == "ok" and "codex" in found["Coding agents"].detail
    # The others are missing, and nobody needs them.
    assert found["GitHub Copilot"].status == found["Google Antigravity"].status == "ok"


def test_doctor_is_content_with_an_api_model_alone(saved: Session, agents: Path) -> None:
    registry = InferenceModelRegistry(saved)
    registry.upsert_model(hosted())
    models = registry.list_models(provider_type="groq")
    approve_models(saved, models, terms_url=TERMS)
    found = doctor()
    assert found["Coding agents"].status == "problem", "allowed, but not as a senior"
    assert found["Allowed models"].status == "ok" and "groq: 1" in found["Allowed models"].detail
    approve_models(saved, models, terms_url=TERMS, senior=True)
    found = doctor()
    assert found["Coding agents"].status == "ok", found["Coding agents"].detail
    assert LLAMA in found["Coding agents"].detail
    saved.query(Provider).filter_by(provider_type="groq").one().enabled = False
    saved.commit()
    off = doctor()["Coding agents"]
    assert off.status == "problem" and "switched off" in off.detail
    # The model itself is on. Only the command for its provider helps.
    assert str(off.fix).endswith("agentos providers enable groq")


def test_doctor_reads_a_database_that_was_just_restored(saved: Session, home: Path) -> None:
    registry = InferenceModelRegistry(saved)
    registry.upsert_model(hosted())
    approve_models(saved, registry.list_models(provider_type="groq"), terms_url=TERMS)
    saved.close()
    saved.get_bind().dispose()
    with sqlite3.connect(home / "agentos.db") as con:
        assert con.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
    assert "groq: 1" in doctor()["Allowed models"].detail


def test_doctor_sees_models_that_end_soon(saved: Session) -> None:
    registry = InferenceModelRegistry(saved)
    registry.upsert_model(hosted())
    models = registry.list_models(provider_type="groq")
    approve_models(saved, models, terms_url=TERMS)
    row = saved.query(ModelEligibility).filter_by(model_id=LLAMA).one()
    ends = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    approval = {**row.conditions_json["approval"], "expires_at": ends}
    row.conditions_json = {**row.conditions_json, "approval": approval}
    saved.commit()
    found = doctor()["Allowed models"]
    assert found.status == "warning" and "agentos models allow groq" in str(found.fix)


def test_doctor_names_a_package_only_if_it_is_needed(
    saved: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from importlib import metadata

    real = metadata.version

    def without_groq(name: str) -> str:
        if name == "groq":
            raise metadata.PackageNotFoundError(name)
        return real(name)

    monkeypatch.setattr("app.diagnostics.metadata.version", without_groq)
    assert doctor()["Optional packages"].status == "ok"
    saved.add(
        ProviderCredential(
            provider_type="groq", category="inference", credential_name="api_key",
            credential_ref="x", auth_method="api_key", connection_status="connected",
        )
    )  # fmt: skip
    saved.commit()
    found = doctor()["Optional packages"]
    assert found.status == "warning" and "groq" in found.detail and "pip install" in str(found.fix)


def test_doctor_sees_a_full_disk_and_changes_nothing(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = everything(home)
    for free, status in ((5000.0, "ok"), (1000.0, "warning"), (100.0, "problem")):
        monkeypatch.setattr("app.core.disk.free_disk_mb", lambda _place, free=free: free)
        assert doctor()["Disk"].status == status
    assert everything(home) == before


def test_doctor_as_json_stays_readable_for_scripts(home: Path, tmp_path: Path) -> None:
    shown = agentos(tmp_path, "doctor", "--json")
    names = [item["name"] for item in json.loads(shown.stdout)]
    assert {"Disk", "Allowed models", "Optional packages", "Coding agents"} <= set(names)
    assert shown.returncode == 1, "no agent here"


# -- a new folder --------------------------------------------------------------------------------


@pytest.fixture
def folder(tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder of a person who never used Git, below their own home folder."""
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("AUTHOR", "COMMITTER"):
        monkeypatch.delenv(f"GIT_{name}_NAME", raising=False)
    root = tmp_path / "My Shop"
    (root / "tests").mkdir(parents=True)
    (root / "prices.md").write_text("Tea: 3\n")
    (root / "tests" / "test_prices.py").write_text(UNITTEST)
    return root


def test_init_asks_for_the_history_and_the_checks(folder: Path, open_terminal: Opener) -> None:
    term = open_terminal(folder, "init")
    term.choose("Start one with Git now?", "y")
    shown = term.choose("Save them in .agentos.json", "y")
    assert "python3 -m unittest discover -s tests" in flat(shown)
    term.expect("Next:")
    assert "My Shop is ready" in flat(term.raw) and term.wait() == 0
    assert git(folder, "status", "--porcelain") == ""
    assert git(folder, "log", "--format=%s").splitlines() == [
        "Set up the checks of this project", "Start",
    ]  # fmt: skip
    again = agentos(folder, "init")
    assert again.returncode == 0 and "known already" in again.stdout, again.stdout
    assert "at most 300 seconds" in flat(again.stdout)
    listed = flat(agentos(folder, "projects", COLUMNS="400").stdout)
    assert "My Shop" in listed and "(this folder)" in listed


def test_init_does_nothing_without_a_yes(folder: Path, open_terminal: Opener) -> None:
    shown = agentos(folder, "init")
    assert shown.returncode == 2 and "--yes" in shown.stdout, shown.stdout
    term = open_terminal(folder, "init")
    term.choose("Start one with Git now?", "n")
    term.expect("nothing was changed")
    assert term.wait() == 1
    assert not (folder / ".git").exists() and not (folder / ".agentos.json").exists()
    assert "No projects yet" in agentos(folder, "projects").stdout


def test_init_for_a_script_and_for_wrong_folders(folder: Path, tmp_path: Path) -> None:
    shown = agentos(tmp_path, "init", str(folder), "--yes")
    assert shown.returncode == 0, shown.stdout
    assert json.loads((folder / ".agentos.json").read_text())["verification"]
    inside = agentos(folder / "tests", "init")
    assert "part of the project" in flat(inside.stdout) and inside.returncode == 0
    missing = agentos(tmp_path, "init", "not-there", "--yes")
    assert missing.returncode == 1 and "Create it first" in missing.stdout
    whole_home = agentos(tmp_path, "init", "--yes")
    assert whole_home.returncode == 1 and "no folder for one project" in flat(whole_home.stdout)
    assert not (tmp_path / ".git").exists()


def test_the_checks_can_be_looked_at_and_set_up_later(folder: Path) -> None:
    refused = agentos(folder, "checks", "setup", "--yes")
    assert refused.returncode == 1 and "agentos init" in refused.stdout
    git(folder, "init", "-q")
    git(folder, "config", "user.name", "T")
    git(folder, "config", "user.email", "t@example.com")
    git(folder, "add", ".")
    git(folder, "commit", "-qm", "start")
    shown = agentos(folder, "checks")
    assert "agentos checks setup" in shown.stdout and shown.returncode == 0
    assert agentos(folder, "checks", "setup").returncode == 2, "nobody can say yes here"
    assert not (folder / ".agentos.json").exists()
    assert agentos(folder, "checks", "setup", "--yes").returncode == 0
    (folder / ".agentos.json").write_text('{"verification": {"nonsense": "x"}}')
    wrong = agentos(folder, "checks")
    assert wrong.returncode == 1 and "not valid" in wrong.stdout


def test_the_terminal_starts_the_history_as_well(
    folder: Path, agents: Path, open_terminal: Opener
) -> None:
    (folder / "tests" / "test_prices.py").unlink()
    install_fake_agent(agents, "copilot", [{"say": "Plan: raise it."}, EDIT])
    term = open_terminal(folder)
    term.ready()
    term.type("Add the price of coffee to prices.md\r")
    term.choose("This folder has no history yet", "2")
    term.expect("Nothing was started")
    assert not (folder / ".git").exists()
    term.ready()
    term.type("Add the price of coffee to prices.md\r")
    term.choose("This folder has no history yet", "1")
    term.expect("The history is started")
    assert git(folder, "log", "--format=%s") == "Start"


# -- plan and replan from the shell --------------------------------------------------------------


def test_planning_from_the_shell_has_an_exit_code(repo: Path, home: Path) -> None:
    good = agentos(repo, "tasks", "plan", "Add a subtraction function")
    assert good.returncode == 0, good.stdout
    assert "Next: agentos tasks execute" in good.stdout, good.stdout
    for words in (["tasks", "plan", "Add it", "--workflow", "nonsense"], ["tasks", "plan", " "]):
        bad = agentos(repo, *words)
        assert bad.returncode == 2, bad.stdout
        assert not re.search(r"(?<!\w)/(?:run|plan|workflow)\b", bad.stdout), bad.stdout
    again = agentos(repo, "tasks", "plan", "Add a subtraction function")
    assert "agentos tasks plan --new" in flat(again.stdout), again.stdout
    assert agentos(repo, "tasks", "replan").returncode == 1, "nothing has failed"
    assert agentos(repo, "tasks", "replan", "ffffffff").returncode == 2


def test_replanning_a_failed_step_succeeds(repo: Path, saved: Session) -> None:
    term = Terminal(saved, repo)
    term.type("Fix the crash in subtraction in calc.py")
    step = saved.query(Task).filter(Task.name.contains(":fix]")).one()
    step.status, step.error_message = "FAILED", "The agent stopped"
    saved.commit()
    done = agentos(repo, "tasks", "replan", step.id[:8])
    assert done.returncode == 0 and "agentos tasks execute" in done.stdout, done.stdout


# -- a moved folder ------------------------------------------------------------------------------


def test_a_moved_project_keeps_its_work(repo: Path, agents: Path, saved: Session) -> None:
    again = {"write": {"src/calc.py": FIXED + "\n\ndef neg(a):\n    return -a\n"}}
    waiting_change(repo, agents, saved, again)
    proposal = saved.query(IntegrationProposal).one()
    moved = repo.with_name("calculator")
    shutil.move(repo, moved)
    lost = flat(agentos(moved, "projects", COLUMNS="400").stdout)
    assert "folder is gone" in lost and "agentos projects relink" in lost, lost
    # A person tries it out there first, which makes an entry of its own.
    assert agentos(moved, "init").returncode == 0
    key = find_project(saved, repo)
    assert key is not None
    assert agentos(moved, "projects", "relink", key.id[:8], str(moved)).returncode == 2
    done = agentos(moved, "projects", "relink", key.id[:8], str(moved), "--yes")
    assert done.returncode == 0, done.stdout
    saved.expire_all()
    assert (key.root_path, key.name) == (str(moved), "calculator")
    assert saved.query(Project).filter_by(root_path=str(moved)).count() == 1
    assert "folder is gone" not in agentos(moved, "projects", COLUMNS="400").stdout

    # The copy with the waiting change works as before, up to the merge.
    copy = Path(saved.query(Workspace).filter_by(id=proposal.workspace_id).one().worktree_path)
    assert git(copy, "rev-parse", "HEAD") == proposal.head_commit
    term = Terminal(saved, moved)
    assert "READY_FOR_REVIEW" in term.type(f"/verify {proposal.id[:8]}")
    # An agent can go on in it as well.
    term.type("/permission AUTO_EDIT")
    term.type(f"/deny {proposal.id[:8]} negative numbers are missing")
    term.type(f"/resume {proposal.task_id[:8]}")
    out = term.type(f"/run copilot {proposal.task_id[:8]}")
    saved.expire_all()
    second = saved.query(IntegrationProposal).filter_by(status="READY_FOR_REVIEW").one_or_none()
    assert second is not None, out
    finish(term, second.id[:8])
    assert "def neg" in (moved / "src" / "calc.py").read_text()


@pytest.mark.parametrize("case", ["a link stays behind", "other capitals"])
def test_a_project_is_linked_although_its_old_name_still_leads_there(
    case: str, repo: Path, saved: Session
) -> None:
    project = ensure_project(saved, repo)
    moved = repo.with_name("elsewhere" if case == "a link stays behind" else repo.name.upper())
    repo.rename(moved)
    if case == "a link stays behind":
        repo.symlink_to(moved)
    done = agentos(moved, "projects", "relink", project.id[:8], str(moved), "--yes")
    assert done.returncode == 0, done.stdout
    saved.expire_all()
    assert project.root_path == str(moved)
    assert "(this folder)" in flat(agentos(moved, "projects", COLUMNS="400").stdout)


@pytest.mark.parametrize("case", ["still there", "another project", "has work", "no history"])
def test_a_wrong_folder_is_not_linked(
    case: str, repo: Path, agents: Path, saved: Session, tmp_path: Path
) -> None:
    waiting_change(repo, agents, saved)
    project = find_project(saved, repo)
    assert project is not None
    target = tmp_path / "target"
    if case == "still there":
        shutil.copytree(repo, target)
    elif case == "no history":
        target.mkdir()
        shutil.move(repo, tmp_path / "elsewhere")
    else:
        target.mkdir()
        (target / "a.txt").write_text("a\n")
        git(target, "init", "-q", "-b", "main")
        git(target, "config", "user.name", "T")
        git(target, "config", "user.email", "t@example.com")
        git(target, "add", ".")
        git(target, "commit", "-qm", "other")
        if case == "has work":
            other = ensure_project(saved, target)
            saved.add(Task(project_id=other.id, name="x", description="x", role_required="coder"))
            saved.commit()
        shutil.move(repo, tmp_path / "elsewhere")
    words = ("projects", "relink", project.id[:8], str(target), "--yes")
    done = agentos(tmp_path, *words)
    said = {
        "still there": "is still in", "another project": "does not look like",
        "has work": "cannot be put together", "no history": "no Git history",
    }[case]  # fmt: skip
    assert done.returncode == 1 and said in flat(done.stdout), done.stdout
    saved.expire_all()
    assert project.root_path == str(repo)


def test_work_that_began_during_the_question_is_not_hidden(
    repo: Path, saved: Session, home: Path
) -> None:
    """Another window works in the new folder while this one waits for the yes."""
    from app.services.project_folders import RelinkError, plan_relink, relink

    project = ensure_project(saved, repo)
    moved = repo.with_name("elsewhere")
    repo.rename(moved)
    plan = plan_relink(saved, project, moved)
    engine = create_agentos_engine()
    with create_session_factory(engine)() as window:
        other = ensure_project(window, moved)
        window.add(Task(project_id=other.id, name="x", description="x", role_required="coder"))
        window.commit()
    engine.dispose()
    with pytest.raises(RelinkError, match="cannot be put together"):
        relink(saved, plan, actor="t")
    saved.expire_all()
    assert project.root_path == str(repo)
    assert saved.query(Project).filter_by(root_path=str(moved)).count() == 1


# -- backups -------------------------------------------------------------------------------------


def memory_file(project: Project, name: str = "PROJECT.md") -> Path:
    store = MarkdownMemoryStore(project.root_path, project_id=project.id)
    store.initialize()
    return store.memory_dir / name


def test_a_backup_brings_memory_workflows_and_settings_back(
    repo: Path, home: Path, saved: Session
) -> None:
    project = ensure_project(saved, repo)
    notes = memory_file(project)
    notes.write_text("We sell tea.\n")
    workflow = home / "projects" / project.id / "workflows" / "mine.json"
    workflow.parent.mkdir()
    workflow.write_text("{}\n")
    assert agentos(repo, "policy", "set", "--permission-mode", "PLAN").returncode == 0
    made = agentos(repo, "db", "backup")
    assert made.returncode == 0 and "keys, copies of projects" in flat(made.stdout), made.stdout
    (archive,) = (home / "backups").glob("*.files.zip")
    assert archive.stat().st_mode & 0o077 == 0

    notes.write_text("Nonsense.\n")
    workflow.unlink()
    later = notes.with_name("LATER.md")
    later.write_text("written after the backup\n")
    project.name = "wrong"
    saved.commit()
    confirm = ["policy", "set", "--permission-mode", "ASK", "--confirm"]
    assert agentos(repo, *confirm).returncode == 0
    saved.close()
    saved.get_bind().dispose()

    name = archive.name.replace(".files.zip", ".db")
    done = agentos(repo, "db", "restore", name, "--confirm")
    assert done.returncode == 0, done.stdout
    assert notes.read_text() == "We sell tea.\n" and workflow.read_text() == "{}\n"
    assert later.exists(), "what only exists now is not deleted"
    assert json.loads((home / "config" / "policy.json").read_text())["permission_mode"] == "PLAN"
    with sqlite3.connect(home / "agentos.db") as con:
        assert con.execute("SELECT name FROM projects").fetchone() == ("calc",)
    # The way back from the restore holds what was there before, files as well.
    newest = max((home / "backups").glob("*.files.zip"))
    with zipfile.ZipFile(newest) as kept:
        names = [item for item in kept.namelist() if item.endswith("memory/PROJECT.md")]
        assert kept.read(names[0]) == b"Nonsense.\n"


def test_a_backup_does_not_widen_what_agents_may_do(repo: Path, home: Path, saved: Session) -> None:
    ensure_project(saved, repo)
    wide = ["policy", "set", "--permission-mode", "AUTO_EDIT", "--confirm"]
    assert agentos(repo, *wide).returncode == 0
    assert agentos(repo, "db", "backup").returncode == 0
    assert agentos(repo, "policy", "set", "--permission-mode", "ASK").returncode == 0
    saved.close()
    saved.get_bind().dispose()
    (archive,) = (home / "backups").glob("*.files.zip")
    backup = str(archive).replace(".files.zip", ".db")
    done = agentos(repo, "db", "restore", backup, "--confirm")
    assert "the present ones stay" in flat(done.stdout) and "AUTO_EDIT" in done.stdout, done.stdout
    assert json.loads((home / "config" / "policy.json").read_text())["permission_mode"] == "ASK"


def test_a_foreign_database_is_not_restored(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    other = tmp_path / "photos.db"
    with sqlite3.connect(other) as con:
        con.execute("CREATE TABLE photos (id INTEGER)")
    text = tmp_path / "notes.db"
    text.write_text("not a database\n")
    before = everything(home)
    for path in (other, "~/photos.db", text, tmp_path / "missing.db"):
        done = agentos(tmp_path, "db", "restore", str(path), "--confirm")
        assert done.returncode == 2, done.stdout
    assert everything(home) == before
    assert agentos(tmp_path, "status").returncode == 0


def test_a_damaged_database_can_be_replaced(tmp_path: Path, home: Path) -> None:
    assert agentos(tmp_path, "db", "backup").returncode == 0
    (backup,) = (home / "backups").glob("agentos.*.db")
    broken = bytearray((home / "agentos.db").read_bytes())
    broken[4096:12288] = b"\xff" * 8192
    (home / "agentos.db").write_bytes(broken)
    assert agentos(tmp_path, "status").returncode == 2
    done = agentos(tmp_path, "db", "restore", str(backup), "--confirm")
    assert done.returncode == 0, done.stdout
    assert agentos(tmp_path, "status").returncode == 0
    (kept,) = home.glob("agentos.damaged-*.db")
    assert kept.read_bytes() == bytes(broken)


def test_a_damaged_archive_is_said_and_changes_nothing(home: Path) -> None:
    from app.database.backup_set import BackupSetError, restore_files
    from app.paths import resolve_app_paths

    archive = home / "broken.files.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as made:
        made.writestr("projects/p1/memory/A.md", "good")
        made.writestr("projects/p1/memory/B.md", "tea and coffee " * 500)
        start = made.getinfo("projects/p1/memory/B.md").header_offset
    content = bytearray(archive.read_bytes())
    begin = start + 30 + len("projects/p1/memory/B.md")
    content[begin : begin + 12] = b"\xff" * 12
    archive.write_bytes(content)
    before = everything(home)
    with pytest.raises(BackupSetError):
        restore_files(resolve_app_paths(), archive)
    assert everything(home) == before


@pytest.mark.parametrize(
    "name", ["projects/p1/memory/../../../x.md", "/etc/x", "projects/p1/worktrees/a/b", "x.md"]
)
def test_an_archive_with_strange_names_writes_nothing(name: str, home: Path) -> None:
    from app.database.backup_set import BackupSetError, restore_files
    from app.paths import resolve_app_paths

    archive = home / "strange.files.zip"
    with zipfile.ZipFile(archive, "w") as made:
        made.writestr("projects/p1/memory/PROJECT.md", "good")
        made.writestr(name, "bad")
    before = everything(home)
    with pytest.raises(BackupSetError):
        restore_files(resolve_app_paths(), archive)
    assert everything(home) == before


def test_old_backups_are_listed_and_removed_after_a_yes(
    home: Path, tmp_path: Path, open_terminal: Opener
) -> None:
    folder = home / "backups"
    folder.mkdir(exist_ok=True)
    for old in folder.iterdir():
        old.unlink()
    assert agentos(tmp_path, "db", "backup").returncode == 0
    (made,) = folder.glob("agentos.*.db")
    days = ("20260101", "20260102", "20260103")
    for day in days:
        shutil.copy(made, folder / f"agentos.{day}T100000.000001Z.db")
    for path in (made, *folder.glob("*.files.zip")):
        path.unlink()
    (folder / f"agentos.{days[0]}T100000.000001Z.files.zip").write_bytes(b"x")
    (folder / "policy.backup.20260101T000000Z.json").write_text("{}")
    listed = agentos(tmp_path, "db", "backups").stdout
    assert [day for day in ("03 Jan", "02 Jan", "01 Jan") if day in listed] == [
        "03 Jan", "02 Jan", "01 Jan",
    ]  # fmt: skip
    assert listed.index("03 Jan") < listed.index("01 Jan")
    everything_before = everything(folder)
    assert agentos(tmp_path, "db", "remove-backups", "--keep", "1").returncode == 2
    assert agentos(tmp_path, "db", "remove-backups", "nothing.db", "--yes").returncode == 2
    assert agentos(tmp_path, "db", "remove-backups", "--yes").returncode == 2
    assert everything(folder) == everything_before
    term = open_terminal(tmp_path, "db", "remove-backups", "--keep", "1")
    term.choose("Delete these 2 backups for good?", "y")
    term.expect("Removed 2")
    assert term.wait() == 0
    assert sorted(path.name for path in folder.iterdir()) == [
        f"agentos.{days[2]}T100000.000001Z.db", "policy.backup.20260101T000000Z.json",
    ]  # fmt: skip


# -- the end -------------------------------------------------------------------------------------


def test_the_uninstall_plan_lists_and_removes_nothing(
    repo: Path, agents: Path, saved: Session, home: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setenv("HOME", str(tmp_path))
    settings = tmp_path / ".codex" / "config.toml"
    settings.parent.mkdir()
    settings.write_text('[mcp_servers.agentos]\ncommand = "x"\n')
    waiting_change(repo, agents, saved)
    project = find_project(saved, repo)
    assert project is not None
    common = {"credential_ref": "x", "connection_status": "connected"}
    saved.add_all(
        [
            ProviderCredential(provider_type="groq", category="inference", auth_method="api_key",
                               credential_name="api_key", **common),
            ProviderCredential(provider_type="mcp_client", category="mcp", auth_method="token",
                               credential_name=f"codex:{project.id}", **common),
            ProviderCredential(provider_type="gemini", category="inference", auth_method="api_key",
                               credential_name="api_key", revoked_at=datetime.now(UTC), **common),
        ]
    )  # fmt: skip
    saved.commit()
    package = tmp_path / ".agentos" / "package"  # The one line of curl has kept it.
    (package / "scripts").mkdir(parents=True)
    (package / "scripts" / "uninstall.sh").write_text("")
    before, refs = everything(home), git(repo, "for-each-ref")
    assert agentos(tmp_path, "uninstall").returncode == 2, "it never removes by itself"
    shown = agentos(tmp_path, "uninstall", "--plan")
    out = shown.stdout
    assert shown.returncode == 0, out
    assert everything(home) == before and git(repo, "for-each-ref") == refs
    assert settings.exists()
    place = shlex.quote(str(repo))
    for expected in (
        f"1 in {repo}", "agentos disconnect groq", f"agentos --project {place} mcp revoke codex",
        str(settings), f"rm -r {home}", f"rm -r {package}", "1 with work that is not merged",
        "worktree prune",
    ):  # fmt: skip
        assert expected in out, f"{expected!r} is missing in:\n{out}"
    assert "gemini" not in out.replace("config/mcp_config", "")
    assert out.index("agentos disconnect") < out.index("rm -r "), "the keys go first"

    # The commands for the project do what they say, also for a person who copies them.
    git(repo, "branch", "agentos/my-own")
    shutil.rmtree(home)
    for line in out.splitlines():
        if line.strip().startswith(f"git -C {place}"):
            # As pasted into the shell of macOS, which takes a comment for more words there.
            typed = f"{line}\n[ $? = 0 ] || exit 3\n"
            shell = ["/bin/zsh", "-f", "-i", "-s"] if MAC else ["/bin/bash", "--norc", "-s"]
            done = subprocess.run(shell, input=typed, text=True)
            assert done.returncode == 0, line
    assert "task-" not in git(repo, "for-each-ref")
    assert "agentos/my-own" in git(repo, "branch"), "what is mine stays"
    assert len(git(repo, "worktree", "list").splitlines()) == 1
    assert git(repo, "status", "--porcelain") == ""


def test_the_uninstall_plan_works_without_a_database(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    (home / "agentos.db").unlink()
    shown = agentos(tmp_path, "uninstall", "--plan")
    assert shown.returncode == 0 and str(home) in shown.stdout, shown.stdout
    assert "cannot be used" in shown.stdout and not (home / "agentos.db").exists()
