# ruff: noqa: F811 - fixtures of other test files are used by name
"""After ``kill -9``, a damaged database, a full disk: what is noticed, kept and gone on with."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from app.core.left_behind import AGENT, end_agents
from app.core.liveness import process_token
from app.database.backup import DatabaseBackupError, DatabaseBackupService, is_damaged
from app.database.models import (
    Artifact,
    IntegrationProposal,
    MemoryProposal,
    ProviderTurn,
    Task,
    TaskCheckpoint,
    WorkerRun,
)
from app.database.models import Session as SessionRow
from app.database.schema import SCHEMA_REVISION, current_revision, upgrade_database
from app.here import MAC
from app.paths import resolve_app_paths
from app.tests.fake_agent import PYTHONPATH, install_fake_agent, read_log
from app.tests.fake_ollama import FakeOllama, grounded_reply, patch_reply
from app.tests.test_offline_gate6_second_look import waiting_change
from app.tests.test_ordinary_projects import EDIT, last_proposal
from app.tests.test_two_windows import FIX, step, wait_for, window  # noqa: F401
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401
from app.tests.windows import Window

BACKEND = Path(__file__).resolve().parents[2]


def until(what: Callable[[], object], seconds: float = 15.0) -> bool:
    end = time.monotonic() + seconds
    while not what():
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def runs(pid: int) -> bool:
    return process_token(pid) is not None


def number_in(path: Path) -> int:
    assert until(lambda: path.is_file() and path.read_text().strip()), f"no {path.name}"
    number = int(path.read_text())
    return number if MAC else _seen_from_outside(number)


def _seen_from_outside(number: int) -> int:
    """In a closed room of Linux the processes have numbers of their own. If it has ended, it has
    none any more, and this is the number of a process that has ended as well."""
    for about in Path("/proc").glob("[0-9]*/status"):
        with suppress(OSError):
            numbers = re.search(r"^NSpid:(.*)$", about.read_text(), re.M)
            words = about.with_name("cmdline").read_bytes()
            if numbers and numbers[1].split()[1:] == [str(number)] and b"sleep" in words:
                return int(numbers[1].split()[0])
    gone = subprocess.Popen(["/bin/true"])
    gone.wait()
    return gone.pid


def logged(event: str) -> list[dict]:
    path = resolve_app_paths().logs_dir / "agentos.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    return [line["fields"] for line in map(json.loads, lines) if line["event"] == event]


# -- the database ---------------------------------------------------------------------------


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> Path:
    """The database of this home, made by the migrations, with one project and many rows."""
    path = resolve_app_paths().database_path
    upgrade_database(f"sqlite:///{path}", path)
    with sqlite3.connect(path) as connection:
        add_project(connection, "kept")
        connection.executemany(
            "INSERT INTO audit_logs (id, actor_type, action, resource_type, resource_id, result, "
            "metadata_json, created_at) VALUES (?, 'x', 'y', 'z', '1', 'ok', '{}', '2026-12-26')",
            [(f"row-{number}",) for number in range(3000)],
        )
    connection.close()
    return path


def add_project(connection: sqlite3.Connection, name: str) -> None:
    connection.execute(
        "INSERT INTO projects (id, name, root_path, default_branch, project_summary, created_at, "
        f"updated_at) VALUES ('{name}', '{name}', '/tmp/{name}', 'main', '', '2026', '2026')"
    )


def projects_in(path: Path) -> list[str]:
    connection = sqlite3.connect(path)
    try:
        return [row[0] for row in connection.execute("SELECT id FROM projects ORDER BY id")]
    finally:
        connection.close()


def change_and_die(path: Path) -> None:
    """A killed window leaves its last changes beside the database, in the file "-wal"."""
    crash = "import os, sqlite3, sys; c = sqlite3.connect(sys.argv[1]); "
    crash += "c.execute(\"UPDATE projects SET name = 'newer'\"); c.commit(); os._exit(9)"
    subprocess.run([sys.executable, "-c", crash, str(path)], check=False)
    assert Path(f"{path}-wal").stat().st_size


def names_in(path: Path) -> list[str]:
    connection = sqlite3.connect(path)
    try:
        return [row[0] for row in connection.execute("SELECT name FROM projects ORDER BY id")]
    finally:
        connection.close()


def damage(path: Path) -> str:
    """Overwrite pages in the middle, as a failing disk does. Returns the checksum after it."""
    with path.open("r+b") as stream:
        stream.seek(path.stat().st_size // 2)
        stream.write(b"\xff" * 4096 * 12)
    assert is_damaged(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_a_damaged_database_is_restored_and_kept(database: Path) -> None:
    """The restore first made a backup of the damaged file, which failed, and so it stopped."""
    backup = DatabaseBackupService().backup().path
    broken = damage(database)
    from app.diagnostics import _database

    [check] = _database(None)
    assert check.status == "problem" and check.fix is not None
    # The command that doctor names is the one that works, word for word.
    command = shlex.split(check.fix[check.fix.index("agentos db") :])[1:]
    assert command == ["db", "restore", str(backup), "--confirm"]
    result = CliRunner().invoke(cli.app, command)
    assert result.exit_code == 0, result.output
    assert projects_in(database) == ["kept"] and not is_damaged(database)
    [aside] = database.parent.glob("agentos.damaged-*.db")
    assert hashlib.sha256(aside.read_bytes()).hexdigest() == broken, "not one byte is changed"
    assert aside.name in "".join(result.output.split()), "and the person hears where it is"
    assert aside.stat().st_mode & 0o077 == 0


def test_doctor_names_the_newest_backup_of_exactly_this_database(
    database: Path, tmp_path: Path
) -> None:
    """All backups are in one folder: those of an import, and those of other databases."""
    from app.database.schema import restore_command
    from app.diagnostics import _database

    paths = resolve_app_paths()
    first = DatabaseBackupService().backup().path
    by_import = paths.backups_dir / "agentos.backup.20260101T000000Z.db"
    by_import.write_bytes(first.read_bytes())
    newest = DatabaseBackupService().backup().path
    other = tmp_path / "agentos.db"
    upgrade_database(f"sqlite:///{other}", other)
    of_other = DatabaseBackupService().backup(other).path
    damage(database)
    [check] = _database(None)
    assert check.fix is not None and check.fix.endswith(restore_command(newest, database, paths))
    damage(other)
    [check] = _database(str(other))
    assert check.fix is not None and check.fix.endswith(restore_command(of_other, other, paths))


def test_without_a_backup_the_person_hears_how_to_begin_again(
    database: Path, tmp_path: Path
) -> None:
    """Doctor sent them to an empty folder, and every other command named only an error."""
    damage(database)
    opened = CliRunner().invoke(cli.app, ["status"])
    assert opened.exit_code == 2 and "agentos doctor" in opened.output, opened.output
    from app.diagnostics import _database

    [check] = _database(None)
    assert check.fix is not None and "No good backup" in check.fix
    assert f"move {database} to another folder and run: agentos setup" in check.fix
    database.rename(tmp_path / database.name)
    done = CliRunner().invoke(cli.app, ["db", "upgrade"])
    assert done.exit_code == 0 and projects_in(database) == [], done.output


def test_the_last_changes_beside_a_damaged_database_are_moved_with_it(database: Path) -> None:
    """They are in a file of their own, and SQLite deletes it when a new database is made."""
    from app.diagnostics import _database

    change_and_die(database)
    damage(database)
    [check] = _database(None)
    assert check.fix is not None and "No good backup" in check.fix
    assert f"move {database}-wal, " in check.fix and f"move {database} to another" in check.fix


def test_a_damaged_backup_changes_nothing(database: Path) -> None:
    backup = DatabaseBackupService().backup().path
    damage(backup)
    before = database.read_bytes()
    done = CliRunner().invoke(cli.app, ["db", "restore", str(backup), "--confirm"])
    said = " ".join(done.output.split())
    assert done.exit_code == 2 and "is damaged itself, so nothing was changed" in said, said
    assert database.read_bytes() == before


@pytest.mark.parametrize("where", ["in the middle", "at the beginning"])
def test_an_upgrade_leaves_a_damaged_database_alone(where: str, database: Path) -> None:
    """It said that nothing was lost, because the database was new."""
    if where == "in the middle":
        damage(database)
    else:
        database.write_bytes(b"\0" * 9000)
    before = database.read_bytes()
    done = CliRunner().invoke(cli.app, ["db", "upgrade"])
    said = " ".join(done.output.split())
    assert done.exit_code == 2 and "is damaged" in said and "agentos doctor" in said, said
    assert database.read_bytes() == before


def test_a_file_that_is_no_database_at_all_any_more_is_replaced(database: Path) -> None:
    backup = DatabaseBackupService().backup().path
    database.write_bytes(b"\0" * 9000)
    done = DatabaseBackupService().restore(backup)
    assert done.kept_aside is not None and done.kept_aside.read_bytes() == b"\0" * 9000
    assert projects_in(database) == ["kept"]


@pytest.mark.parametrize("what", ["a text", "another program's database"])
def test_only_a_database_of_agentos_is_restored(
    what: str, database: Path, tmp_path: Path
) -> None:
    other = tmp_path / "other.db"
    if what == "a text":
        other.write_text("These are my notes.", encoding="utf-8")
    else:
        with sqlite3.connect(other) as connection:
            connection.execute("CREATE TABLE recipes (id TEXT)")
        connection.close()
    before = database.read_bytes()
    with pytest.raises(DatabaseBackupError, match="is not a database of AgentOS") as refused:
        DatabaseBackupService().restore(other)
    assert refused.value.reason_code == "BACKUP_NOT_AGENTOS"
    assert database.read_bytes() == before


def test_a_busy_database_is_not_taken_for_a_damaged_one(database: Path) -> None:
    connection = sqlite3.connect(database, isolation_level=None)
    connection.execute("PRAGMA locking_mode=EXCLUSIVE")
    connection.execute("BEGIN EXCLUSIVE")
    add_project(connection, "new")
    try:
        assert not is_damaged(database)
    finally:
        connection.execute("COMMIT")
        connection.close()


@pytest.mark.parametrize("why", ["busy", "not allowed"])
def test_nobody_is_sent_to_a_backup_because_a_database_cannot_be_read_right_now(
    why: str, database: Path
) -> None:
    """Doctor called it damaged, and named the command that puts an older state in its place."""
    from app.diagnostics import _database

    DatabaseBackupService().backup()
    connection = sqlite3.connect(database, isolation_level=None)
    connection.execute("PRAGMA journal_mode=DELETE")  # As it is right after a restore.
    if why == "busy":
        connection.execute("BEGIN EXCLUSIVE")
    else:
        database.chmod(0o000)
    try:
        [check] = _database(None)
        opened = CliRunner().invoke(cli.app, ["status"])
    finally:
        database.chmod(0o600)
        connection.close()
    assert check.status == "problem" and "cannot be read right now" in check.detail, check
    assert "restore" not in str(check.fix) and "damaged" not in check.detail
    assert opened.exit_code == 2 and "damaged" not in opened.output, opened.output


def test_a_restore_that_is_stopped_leaves_no_old_changes_beside_the_new_file(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite would write the last changes of the old database into the restored one."""
    from app.database import backup as module

    backup = DatabaseBackupService().backup().path
    change_and_die(database)
    replace = os.replace

    def stopped(source: Path, target: Path) -> None:
        replace(source, target)
        if Path(target) == database:
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(module.os, "replace", stopped)
        with pytest.raises(KeyboardInterrupt):
            DatabaseBackupService().restore(backup)
    assert names_in(database) == ["kept"] and not is_damaged(database)


def test_setup_says_that_the_database_is_damaged(database: Path) -> None:
    database.write_bytes(database.read_bytes()[:100] + b"\xff" * 9000)
    done = CliRunner().invoke(cli.app, ["setup", "--non-interactive"])
    assert done.exit_code == 2 and isinstance(done.exception, SystemExit), repr(done.exception)
    assert "is damaged" in " ".join(done.output.split()) and "agentos doctor" in done.output


# -- an upgrade that is cut off -------------------------------------------------------------

UPGRADE = """
import sys, time
from pathlib import Path
from sqlalchemy import event
from sqlalchemy.engine import Engine
from app.database.schema import upgrade_database
@event.listens_for(Engine, "after_cursor_execute")
def slow(conn, cursor, statement, *_more):
    if "contract_json" in statement:
        Path(sys.argv[2]).touch(); time.sleep(60)
upgrade_database(f"sqlite:///{sys.argv[1]}", Path(sys.argv[1]))
"""


@pytest.fixture
def half_new(tmp_path: Path) -> Path:
    """A real upgrade, killed with SIGKILL between two steps of one migration."""
    from alembic.config import Config

    from alembic import command

    path = resolve_app_paths().database_path
    path.parent.mkdir(parents=True, exist_ok=True)
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    config.attributes["agentos_database_url"] = f"sqlite:///{path}"
    command.upgrade(config, "c9d7e4f6a810")
    with sqlite3.connect(path) as connection:
        add_project(connection, "kept")
    connection.close()
    at_it = tmp_path / "at-it"
    process = subprocess.Popen(
        [sys.executable, "-c", UPGRADE, str(path), str(at_it)],
        env={**os.environ, "PYTHONPATH": PYTHONPATH},
    )
    try:
        assert until(at_it.exists, 40), "the migration has not begun"
    finally:
        process.send_signal(signal.SIGKILL)
        process.wait(10)
    connection = sqlite3.connect(path)
    columns = [row[1] for row in connection.execute("PRAGMA table_info(tasks)")]
    connection.close()
    assert "contract_json" in columns and current_revision(path) == "c9d7e4f6a810", "half new"
    return path


def test_an_upgrade_that_was_killed_is_finished_by_the_next_one(half_new: Path) -> None:
    """Every later upgrade failed with "duplicate column name"."""
    from app.diagnostics import _database

    [check] = _database(None)
    assert "stopped in the middle" in check.detail and "agentos db upgrade" in str(check.fix)
    refused = CliRunner().invoke(cli.app, ["status"])
    assert refused.exit_code == 2 and "agentos db upgrade" in refused.output
    done = CliRunner().invoke(cli.app, ["db", "upgrade"])
    assert done.exit_code == 0 and "stopped in the middle" in done.output, done.output
    assert current_revision(half_new) == SCHEMA_REVISION and projects_in(half_new) == ["kept"]
    [aside] = half_new.parent.glob("agentos.half-upgraded-*.db")
    assert projects_in(aside) == ["kept"]
    again = CliRunner().invoke(cli.app, ["db", "upgrade"])
    assert again.exit_code == 0 and "stopped in the middle" not in again.output


def test_without_a_note_the_exact_command_is_named(half_new: Path) -> None:
    """So it was left by an earlier version, which wrote no note."""
    (half_new.parent / f".{half_new.name}.upgrading").unlink()
    [good] = resolve_app_paths().backups_dir.glob("agentos.*.db")
    for _try in range(2):  # Each one saves the half-new state once more, as the newest backup.
        failed = CliRunner().invoke(cli.app, ["db", "upgrade"])
        assert failed.exit_code == 2 and "UPGRADE_WAS_INTERRUPTED" in failed.output, failed.output
    said = " ".join(failed.output.split())
    restore, upgrade = said[said.index("agentos db restore") :].split(" && ")
    assert shlex.split(restore)[1:] == ["db", "restore", str(good), "--confirm"]
    for command in (restore, upgrade):
        done = CliRunner().invoke(cli.app, shlex.split(command)[1:])
        assert done.exit_code == 0, done.output
    assert current_revision(half_new) == SCHEMA_REVISION and projects_in(half_new) == ["kept"]


def test_nothing_is_put_back_from_a_damaged_backup(half_new: Path) -> None:
    [backup] = resolve_app_paths().backups_dir.glob("agentos.*.db")
    backup.write_bytes(b"\0" * 5000)
    before = half_new.read_bytes()
    failed = CliRunner().invoke(cli.app, ["db", "upgrade"])
    assert failed.exit_code == 2 and "missing or damaged" in " ".join(failed.output.split())
    assert half_new.read_bytes() == before


def test_a_restored_database_is_not_taken_for_a_half_new_one(half_new: Path) -> None:
    """The note is about one file. What was restored since then is another one."""
    [good] = resolve_app_paths().backups_dir.glob("agentos.*.db")
    DatabaseBackupService().restore(good)
    with sqlite3.connect(half_new) as connection:
        add_project(connection, "later")
    connection.close()
    done = upgrade_database(f"sqlite:///{half_new}", half_new)
    assert done.kept_aside is None and projects_in(half_new) == ["kept", "later"]


def test_work_that_was_saved_after_a_cut_off_upgrade_is_not_taken_back(half_new: Path) -> None:
    """The version before this one does not know the note, and opens the half-new database."""
    with sqlite3.connect(half_new) as connection:
        add_project(connection, "later")
    connection.close()
    failed = CliRunner().invoke(cli.app, ["db", "upgrade"])
    said = " ".join(failed.output.split())
    assert failed.exit_code == 2 and "UPGRADE_WAS_INTERRUPTED" in said, said
    assert "would take back" in said and projects_in(half_new) == ["kept", "later"]
    # Whoever does not need it can go on, and even then it is kept.
    restore, upgrade = said[said.index("agentos db restore") :].split(" && ")
    for command in (restore, upgrade):
        done = CliRunner().invoke(cli.app, shlex.split(command)[1:])
        assert done.exit_code == 0, done.output
    assert current_revision(half_new) == SCHEMA_REVISION and projects_in(half_new) == ["kept"]
    kept = resolve_app_paths().backups_dir.glob("agentos.*.db")
    assert ["kept", "later"] in [projects_in(backup) for backup in kept]


def test_an_upgrade_that_cannot_go_back_does_not_call_the_database_new(
    half_new: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database import schema

    def full(*_args: Path) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    change_and_die(half_new)
    with monkeypatch.context() as patch:
        patch.setattr(schema, "standalone_copy", full)
        failed = CliRunner().invoke(cli.app, ["db", "upgrade"])
    said = " ".join(failed.output.split())
    assert failed.exit_code == 2 and "was new" not in said and "is kept" in said, said
    assert names_in(half_new) == ["newer"], "and nothing is taken from it before there is room"
    done = CliRunner().invoke(cli.app, ["db", "upgrade"])
    assert done.exit_code == 0 and projects_in(half_new) == ["kept"], done.output


def test_a_note_that_was_left_does_not_take_back_later_work(
    database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The upgrade was done, and only its note stayed. The next version went back to the backup."""
    from app.database import schema

    backup = DatabaseBackupService().backup().path
    note = "import sys; from pathlib import Path; from app.database import schema; "
    note += "schema._note_begin(*map(Path, sys.argv[1:]))"
    subprocess.run(
        [sys.executable, "-c", note, str(database), str(backup)],
        env={**os.environ, "PYTHONPATH": PYTHONPATH}, check=True,
    )  # fmt: skip
    with sqlite3.connect(database) as connection:
        add_project(connection, "later")
    connection.close()
    monkeypatch.setattr(schema, "SCHEMA_REVISION", "of-a-later-version")
    done = upgrade_database(f"sqlite:///{database}", database)
    assert done.kept_aside is None and projects_in(database) == ["kept", "later"]


# -- the coding agent of a killed window ----------------------------------------------------


def agent_of(db: Session, task: Task) -> tuple[int, dict]:
    """The process that was noted when it started, and the whole note."""

    def noted() -> dict | None:
        db.commit()
        db.expire_all()
        rows = db.query(TaskCheckpoint).filter_by(
            task_id=task.id, checkpoint_type="coding_run_started"
        )
        row = rows.order_by(TaskCheckpoint.created_at.desc()).first()
        return (row.payload_json or {}).get(AGENT) if row is not None else None

    assert until(noted), "nobody wrote down which process works for this run"
    facts = noted() or {}
    return int(facts["process"].split("@")[0]), facts


@pytest.mark.skipif(MAC, reason="on a Mac an agent outlives its window")
def test_on_linux_an_agent_and_what_it_started_end_with_their_window(
    window: Callable[..., Window], agents: Path, production_db: Session
) -> None:
    helper = agents / "helper"
    waits = f"sleep 90 & echo $! > '{helper}'; wait"
    turn = {"write": {"src/calc.py": "x = 1\n"}, "shell": [waits]}
    install_fake_agent(agents, "copilot", [turn])
    one, other = window(), window()
    begin(one)
    child = number_in(helper)
    fix = step(production_db, "fix")
    agent, _facts = agent_of(production_db, fix)
    assert runs(agent) and runs(child)
    one.kill()
    assert until(lambda: not runs(agent) and not runs(child), 5)
    assert "was interrupted" in other.type(f"/resume {fix.id}")
    install_fake_agent(agents, "copilot", [EDIT])
    other.type("/permission AUTO_EDIT")
    assert "Changed: src/calc.py" in other.type(f"/run copilot {fix.id} --senior")


def begin(one: Window) -> None:
    for line in ("/permission AUTO_EDIT", f"/plan {FIX}"):
        one.type(line)
    one.send("/run copilot --senior --scope src/")


@pytest.mark.skipif(not MAC, reason="on Linux an agent ends with its window")
def test_the_agent_of_a_killed_window_ends_before_the_step_runs_again(
    window: Callable[..., Window], agents: Path, production_db: Session, tmp_path: Path
) -> None:
    """It lived on, was noted nowhere, and wrote into the copy in which the next one worked."""
    half = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return\n"
    helper = agents / "helper"
    first = {
        "write": {"src/calc.py": half},
        "shell": [f"sleep 90 & echo $! > '{helper}'; wait"],
    }
    log = install_fake_agent(agents, "copilot", [first])
    one, other = window(), window()
    other.type("/permission AUTO_EDIT")
    begin(one)
    child = number_in(helper)
    fix = step(production_db, "fix")
    agent, facts = agent_of(production_db, fix)
    assert facts["process"] == process_token(agent) and facts["group"] is True
    assert "interrupted" not in other.type("/dag") and runs(agent), "its window is alive"
    one.kill()
    assert runs(agent) and runs(child), "both have outlived their window"

    said = other.type(f"/resume {fix.id}")
    assert "was interrupted" in said, said
    assert not runs(agent) and not runs(child), "the agent and what it had started"
    [noted] = logged("agent_left_behind")
    assert noted["pid"] == agent and noted["ended"] is True

    install_fake_agent(agents, "copilot", [EDIT])
    said = other.type(f"/run copilot {fix.id} --senior")
    assert step(production_db, "fix").status in {"VERIFYING", "COMPLETED"}, said
    _first, prompt = read_log(log, "prompt")
    assert "interrupted" in prompt and "half done" in prompt, "it knows what it finds there"
    change = production_db.query(IntegrationProposal).one()
    assert change.changed_files_json == ["src/calc.py"] and "return a - b" in change.diff_text

    states = [row.status for row in production_db.query(ProviderTurn).order_by("started_at")]
    assert states == ["interrupted", "completed"]


@pytest.mark.skipif(not MAC, reason="on Linux an agent ends with its window")
def test_what_a_gone_agent_had_started_ends_too(
    window: Callable[..., Window], agents: Path, production_db: Session, tmp_path: Path
) -> None:
    """Most agents end with their window, because nobody talks to them. A build goes on."""
    helper = agents / "helper"
    build = f"sleep 90 >/dev/null 2>&1 & echo $! > '{helper}'"
    install_fake_agent(agents, "copilot", [{"shell": [build, "sleep 1"]}])
    one, other = window(), window()
    begin(one)
    child = number_in(helper)
    fix = step(production_db, "fix")
    agent, _facts = agent_of(production_db, fix)
    one.kill()
    assert until(lambda: not runs(agent)) and runs(child)
    assert "was interrupted" in other.type("/dag")
    assert until(lambda: not runs(child), 5)


def test_a_group_that_works_elsewhere_is_not_ended(tmp_path: Path) -> None:
    """After a restart of the Mac, the ID of the agent can be that of any other group."""
    from app.core.left_behind import _others_work_in

    begun = subprocess.Popen(
        ["/bin/sh", "-c", "/bin/sleep 60 >/dev/null 2>&1 & echo $!"],
        cwd=tmp_path, stdout=subprocess.PIPE, text=True, start_new_session=True,
    )  # fmt: skip
    child = int(begun.communicate()[0])
    try:
        assert os.getpgid(child) == begun.pid and not runs(begun.pid)
        assert not _others_work_in(begun.pid, os.path.realpath(tmp_path / "copy"))
        assert _others_work_in(begun.pid, os.path.realpath(tmp_path))
    finally:
        os.kill(child, signal.SIGKILL)


def test_a_folder_with_an_accent_is_found_in_every_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a language, lsof writes "\\xc3\\xbc" instead of the letter."""
    from app.core.left_behind import _others_work_in

    copy = tmp_path / "f\u00fcr mich"
    copy.mkdir()
    for name in ("LANG", "LC_CTYPE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LC_ALL", "C")
    process = subprocess.Popen(["/bin/sleep", "60"], cwd=copy, start_new_session=True)
    try:
        assert until(lambda: _others_work_in(process.pid, os.path.realpath(copy)), 3)
    finally:
        process.kill()
        process.wait(10)


@pytest.mark.skipif(not MAC, reason="about ``ps``, which Linux is not asked with")
def test_a_question_that_was_cut_off_is_no_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ctrl+C ends ps as well. An agent that still runs was then taken for one that is gone."""
    from app.core import liveness

    def ended(*args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, -signal.SIGINT, "", "")

    monkeypatch.setattr(liveness.subprocess, "run", ended)
    assert liveness.ask_ps(4242, "lstart=") is None


def test_a_failure_in_between_does_not_hide_that_files_are_half_done(
    window: Callable[..., Window], agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [{**EDIT, "sleep": 60}])
    one, other = window(), window()
    other.type("/permission AUTO_EDIT")
    begin(one)
    wait_for(Path(f"{log}.sleeping"))
    fix = step(production_db, "fix")
    one.kill()
    for turn in ({"say": "I cannot go on.", "stop": "refusal"}, EDIT):
        install_fake_agent(agents, "copilot", [turn])
        other.type(f"/resume {fix.id}")
        said = other.type(f"/run copilot {fix.id} --senior")
    assert "Changed: src/calc.py" in said, said
    prompts = read_log(log, "prompt")
    assert ["half done" in prompt for prompt in prompts] == [False, True, True]


@pytest.mark.skipif(not MAC, reason="on Linux an agent ends with its window")
def test_a_run_ends_the_agent_also_if_the_step_was_settled_before(
    window: Callable[..., Window], agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [{**EDIT, "sleep": 60}])
    one = window()
    begin(one)
    wait_for(Path(f"{log}.sleeping"))
    fix = step(production_db, "fix")
    agent, _facts = agent_of(production_db, fix)
    one.kill()
    production_db.query(Task).filter_by(id=fix.id).update({"status": "READY"})
    production_db.commit()
    other = window()
    assert runs(agent)
    install_fake_agent(agents, "copilot", [EDIT])
    other.type("/permission AUTO_EDIT")
    said = other.type(f"/run copilot {fix.id} --senior")
    assert not runs(agent) and len(read_log(log, "prompt")) == 2, said


def test_nothing_but_exactly_that_process_is_ended(production_db: Session, repo: Path) -> None:
    """macOS gives the ID of an ended process to another one."""
    from app.services.project_service import ensure_project

    project = ensure_project(production_db, repo)
    mine = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
    orphans = [
        int(
            subprocess.run(
                ["/bin/sh", "-c", "/bin/sleep 60 >/dev/null 2>&1 & echo $!"],
                capture_output=True, text=True, check=True,
            ).stdout
        )
        for _ in range(3)
    ]  # fmt: skip
    other_time, of_a_living_one, left_behind = orphans
    notes = [
        ({"process": process_token(mine.pid), "group": True}, "999999@gone"),
        ({"process": f"{other_time}@Mon Jan 1 00:00:00 2024", "group": False}, "999999@gone"),
        ({"process": process_token(of_a_living_one), "group": False}, process_token()),
        # It leads no group, so this note is not about it either.
        ({"process": process_token(left_behind), "group": True}, "999999@gone"),
        ({"process": "1@" + str(process_token(1)).split("@")[1], "group": True}, "999999@gone"),
    ]
    task = Task(project_id=project.id, name="[x:fix] A", description="d", status="READY",
                role_required="backend_developer")  # fmt: skip
    production_db.add(task)
    production_db.flush()

    def note(agent: dict, owner: str | None) -> None:
        facts = {"owner": owner, "session_id": None, AGENT: agent}
        production_db.add(
            TaskCheckpoint(
                task_id=task.id, checkpoint_type="coding_run_started", payload_json=facts
            )
        )
        production_db.commit()

    try:
        for agent, owner in notes:
            note(agent, owner)
        assert end_agents(production_db, task.id) == []
        assert mine.poll() is None and all(map(runs, orphans)), "none of them is ours"
        note({"process": process_token(left_behind), "group": False}, "999999@gone")
        assert end_agents(production_db, task.id) == []
        assert not runs(left_behind) and all(map(runs, orphans[:2])) and mine.poll() is None
    finally:
        mine.kill()
        mine.wait(10)
        for pid in orphans[:2]:
            os.kill(pid, signal.SIGKILL)


@pytest.mark.skipif(not MAC, reason="on Linux an agent ends with its window")
def test_nothing_begins_while_nobody_knows_whether_the_old_agent_runs(
    window: Callable[..., Window], repo: Path, agents: Path, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    log = install_fake_agent(agents, "copilot", [{**EDIT, "sleep": 60}])
    one = window()
    begin(one)
    wait_for(Path(f"{log}.sleeping"))
    fix = step(production_db, "fix")
    agent, _facts = agent_of(production_db, fix)
    one.kill()
    production_db.query(Task).filter_by(id=fix.id).update({"status": "READY"})
    production_db.commit()
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    with monkeypatch.context() as patch:
        patch.setattr("app.core.left_behind.ask_ps", lambda *_args: None)
        out = " ".join(term.type(f"/run copilot {fix.id} --senior").split())
    assert "RESOURCES_BUSY" in out and "Try again in a moment" in out, out
    with monkeypatch.context() as patch:
        patch.setattr("app.core.left_behind._end", lambda *_args, **_kwargs: False)
        out = " ".join(term.type(f"/run copilot {fix.id} --senior").split())
    assert "AGENT_STILL_RUNS" in out and f"kill -9 {agent}" in out, out
    assert runs(agent) and len(read_log(log, "prompt")) == 1
    assert "Changed: src/calc.py" in term.type(f"/run copilot {fix.id} --senior")
    assert not runs(agent)


def test_an_agent_ends_when_the_terminal_window_is_closed(
    window: Callable[..., Window], agents: Path, production_db: Session
) -> None:
    """macOS tells only the group of AgentOS, and the agent has one of its own."""
    log = install_fake_agent(agents, "copilot", [{**EDIT, "sleep": 60}])
    one = window()
    begin(one)
    wait_for(Path(f"{log}.sleeping"))
    agent, _facts = agent_of(production_db, step(production_db, "fix"))
    one.process.send_signal(signal.SIGHUP)
    assert one.process.wait(10) == -signal.SIGHUP
    assert until(lambda: not runs(agent), 5)


def test_the_program_of_codex_is_noted_as_well() -> None:
    """Its package starts it. Here with a program that only listens, and with no account."""
    sdk = pytest.importorskip("openai_codex")
    from app.providers.codex.adapter import CodexSDKProvider

    provider, told = CodexSDKProvider(), []
    provider.on_process = told.append
    provider._codex = sdk.AsyncCodex(sdk.CodexConfig(launch_args_override=("/bin/cat",)))
    client = provider._codex._client._sync
    client.start()
    try:
        provider._tell_process()
        assert len(told) == 1 and runs(told[0]) and os.getpgid(told[0]) == os.getpgid(0)
    finally:
        client.close()


def test_what_an_agent_has_started_ends_with_it(
    repo: Path, agents: Path, production_db: Session, tmp_path: Path
) -> None:
    helper = agents / "helper"
    turn = {**EDIT, "shell": [f"sleep 90 >/dev/null 2>&1 & echo $! > '{helper}'"]}
    install_fake_agent(agents, "copilot", [turn])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type(f"/plan {FIX}")
    out = term.type("/run copilot --senior --scope src/")
    assert "Changed: src/calc.py" in out and not runs(number_in(helper)), out
    assert signal.getsignal(signal.SIGHUP) is signal.SIG_DFL, "as it was before"


@pytest.mark.asyncio
async def test_an_agent_ends_also_if_its_orderly_end_is_cut_off() -> None:
    """Ctrl+C while AgentOS waits for its end. It no longer gets the Ctrl+C itself."""
    from app.providers import own_group
    from app.providers.acp_client import ACPTransport

    stubborn = "trap '' TERM HUP INT; while :; do /bin/sleep 1; done"
    transport = ACPTransport("/bin/sh", ("-c", stubborn), cwd=str(BACKEND))
    await transport.start()
    assert transport.process is not None
    agent = transport.process.pid
    try:
        closing = asyncio.create_task(transport.close())
        await asyncio.sleep(0.3)
        closing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await closing
        await asyncio.sleep(0.3)
        assert not runs(agent), "nobody comes back to it: its session is closed"
        assert agent not in own_group._groups, "macOS can give its ID to another program"
    finally:
        own_group.send(agent, signal.SIGKILL)
        own_group.over(agent)


def test_a_window_that_was_killed_says_nothing_about_its_agent(
    production_db: Session, repo: Path
) -> None:
    from app.database.models import Agent, Provider
    from app.routing.coding_agent_router import CodingAgentRouter
    from app.services.project_service import ensure_project

    project = ensure_project(production_db, repo)
    provider = Provider(provider_type="copilot", display_name="Copilot", enabled=True)
    worker = Agent(logical_role="tester", display_name="Tester")
    production_db.add_all([provider, worker])
    production_db.flush()

    def turn(status: str) -> None:
        session = SessionRow(agent_id=worker.id, provider_id=provider.id, project_id=project.id,
                             status="interrupted")  # fmt: skip
        production_db.add(session)
        production_db.flush()
        production_db.add(ProviderTurn(session_id=session.id, status=status))
        production_db.commit()

    turn("completed")
    score = CodingAgentRouter(production_db)._historical_reliability_bonus
    before = score(provider.id)
    turn("running")
    turn("interrupted")
    assert score(provider.id) == before == 5.0
    turn("failed")
    assert score(provider.id) < before


def test_an_agent_that_says_nothing_is_stopped_at_its_limit(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:  # fmt: skip
    """The most expensive way to hang, and no test had ever gone there."""
    from app.config import get_settings

    monkeypatch.setenv("AGENTOS_EXECUTION_TIMEOUT_SECONDS", "3")
    get_settings.cache_clear()
    helper = agents / "helper"
    begun = {"write": {"src/calc.py": FIXED}, "shell": [f"echo $PPID > '{helper}'; sleep 90"]}
    install_fake_agent(agents, "copilot", [begun])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type(f"/plan {FIX}")
    try:
        started = time.monotonic()
        out = term.type("/run copilot --senior --scope src/")
        took = time.monotonic() - started
    finally:
        get_settings.cache_clear()
    assert "No answer within 3 seconds" in out and took < 40, out
    assert not runs(number_in(helper)), "the program has ended as well"
    fix = term.task("fix")
    assert fix.status == "FAILED" and "No answer within" in (fix.error_message or "")
    assert [row.status for row in production_db.query(ProviderTurn)] == ["failed"]
    saved = git(repo, "log", "--all", "--format=%H", "--", "src/calc.py").splitlines()
    assert len(saved) == 2, "what it had done until then is saved on the branch of the step"


# -- free models ----------------------------------------------------------------------------

ANSWER = "In src/calc.py add returns a + b, so the sum of both numbers comes back."
QUESTION = "How does calc.py add numbers?"


@pytest.fixture
def ollama(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., FakeOllama]]:
    started: list[FakeOllama] = []

    def start(reply: Callable[[dict], str]) -> FakeOllama:
        started.append(FakeOllama(reply))
        monkeypatch.setenv("OLLAMA_HOST", started[-1].url)
        return started[-1]

    yield start
    for server in started:
        server.close()


class Slow:
    """A free model that answers when the test lets it."""

    def __init__(self, reply: Callable[[dict], str]) -> None:
        self.reply, self.asked, self.go_on = reply, threading.Event(), threading.Event()

    def __call__(self, body: dict) -> str:
        self.asked.set()
        assert self.go_on.wait(60)
        return self.reply(body)


def jobs(db: Session) -> list[Task]:
    db.commit()
    db.expire_all()
    made = db.query(TaskCheckpoint.task_id).filter_by(checkpoint_type="delegation_created")
    return db.query(Task).filter(Task.id.in_(made)).order_by(Task.created_at).all()


OLD = "    return a + b\n"
ADDS_SUB = patch_reply("src/calc.py", OLD, OLD + "\n\ndef sub(a, b):\n    return a - b\n")


def begin_a_draft(one: Window, slow: Slow) -> None:
    one.type("/permission AUTO_EDIT")
    one.type(f"/plan {FIX}")
    slow.go_on.set()
    one.type("/run")  # The analysis.
    slow.go_on.clear()
    slow.asked.clear()
    one.send("/run copilot --scope src/")
    assert slow.asked.wait(30)


def test_a_second_window_leaves_the_jobs_of_a_living_one_alone(
    window: Callable[..., Window], ollama: Callable[..., FakeOllama], production_db: Session
) -> None:
    """It called them interrupted, and the first window then threw their answers away."""
    slow = Slow(grounded_reply(ANSWER))
    ollama(slow)
    one, other = window(), window()
    one.type(QUESTION)
    one.send("/run")
    assert slow.asked.wait(30)
    said = other.type("/dag")
    [job] = jobs(production_db)
    assert "interrupted" not in said and job.status == "RUNNING", said
    slow.go_on.set()
    said = one.read()
    assert "No senior credit used" in said and "comes back" in said, said
    assert [task.status for task in jobs(production_db)] == ["COMPLETED"]


def test_a_second_window_leaves_a_draft_of_a_living_one_alone(
    window: Callable[..., Window], ollama: Callable[..., FakeOllama], agents: Path,
    production_db: Session,
) -> None:  # fmt: skip
    """The step of a draft has not begun yet, so only the job itself can say whose it is."""
    slow = Slow(ADDS_SUB)
    ollama(slow)
    install_fake_agent(agents, "copilot", [{"say": "I read it, and all of it is right."}])
    one, other = window(), window()
    begin_a_draft(one, slow)
    said = other.type("/dag")
    assert jobs(production_db)[-1].status == "RUNNING", said
    slow.go_on.set()
    said = one.read()
    assert "changed src/calc.py. copilot reviews it" in said, said


def test_a_window_killed_during_the_work_of_a_free_model(
    window: Callable[..., Window], ollama: Callable[..., FakeOllama], production_db: Session
) -> None:
    slow = Slow(grounded_reply(ANSWER))
    server = ollama(slow)
    one, other = window(), window()
    one.type(QUESTION)
    one.send("/run")
    assert slow.asked.wait(30)
    [job] = jobs(production_db)
    one.kill()
    said = other.type("/dag")
    question = production_db.get(Task, job.parent_task_id)
    assert question is not None
    production_db.refresh(question)
    assert f"Task {question.id[:8]} was interrupted" in said, said
    assert said.count("was interrupted") == 1, "nobody waits for the job, so nobody hears of it"
    [job] = jobs(production_db)
    assert (question.status, job.status) == ("INTERRUPTED", "FAILED")
    states = {row.execution_status for row in production_db.query(WorkerRun)}
    assert not states & {"queued", "running"}, "its request does not count as running for good"
    slow.go_on.set()
    other.type(f"/resume {question.id}")
    said = other.type("/run")
    assert "comes back" in said and len(server.requests) == 2, said
    production_db.commit()
    production_db.refresh(question)
    assert question.status == "COMPLETED"


def test_a_window_killed_while_a_free_model_writes_a_draft(
    window: Callable[..., Window], ollama: Callable[..., FakeOllama], agents: Path,
    production_db: Session,
) -> None:  # fmt: skip
    """Here the step has not begun yet. Only the job looked as if it still ran."""
    slow = Slow(ADDS_SUB)
    ollama(slow)
    log = install_fake_agent(agents, "copilot", [{"say": "I read it, and all of it is right."}])
    one, other = window(), window()
    begin_a_draft(one, slow)
    other.type("/permission AUTO_EDIT")
    draft = jobs(production_db)[-1]
    assert draft.status == "RUNNING"
    one.kill()
    said = other.type("/dag")
    assert "was interrupted" not in said, said
    assert jobs(production_db)[-1].status == "FAILED"
    slow.go_on.set()
    said = other.type("/run copilot --scope src/")
    assert "changed src/calc.py. copilot reviews it" in said, said
    assert len(read_log(log, "prompt")) == 1
    change = production_db.query(IntegrationProposal).one()
    assert "+    return a - b" in change.diff_text


# -- merges ---------------------------------------------------------------------------------


@pytest.fixture
def slow_merge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., Path]]:
    """Git as a program that stops right before or right after it merges."""
    signs = tmp_path / "merging"

    def install(moment: str) -> Path:
        real = subprocess.run(
            ["/usr/bin/which", "git"], capture_output=True, text=True, check=True
        ).stdout.strip()
        folder = tmp_path / "slow-git"
        folder.mkdir()
        merges = f'"{real}" "$@"; ' if moment == "after" else ""
        (folder / "git").write_text(
            f'#!/bin/sh\ncase " $* " in *" merge --no-ff "*)\n  {merges}echo $$ > "{signs}"; '
            f'exec sleep 90;;\nesac\nexec "{real}" "$@"\n',
            encoding="utf-8",
        )
        (folder / "git").chmod(0o755)
        monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")
        return signs

    yield install
    if signs.is_file():
        try:
            os.kill(int(signs.read_text()), signal.SIGKILL)
        except ProcessLookupError:
            pass


@pytest.mark.parametrize("moment", ["before", "after"])
def test_a_window_killed_during_a_merge(
    moment: str, repo: Path, agents: Path, window: Callable[..., Window], production_db: Session,
    slow_merge: Callable[..., Path], monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    term = waiting_change(repo, agents, production_db)
    short = last_proposal(production_db)
    term.type(f"/approve {short} --accept-unverified --yes")
    path = os.environ["PATH"]
    signs = slow_merge(moment)
    one = window()
    one.send(f"/apply {short} --allow-protected --yes")
    number_in(signs)
    one.kill()
    monkeypatch.setenv("PATH", path)

    change = production_db.query(IntegrationProposal).one()
    production_db.refresh(change)
    assert change.status == "MERGE_IN_PROGRESS"
    said = Terminal(production_db, repo).buffer.getvalue()
    production_db.refresh(change)
    if moment == "after":
        assert "had been merged before AgentOS stopped" in said and change.status == "MERGED"
    else:
        assert "nothing was merged" in " ".join(said.split()), said
        assert change.status == "READY_FOR_REVIEW" and (repo / "src/calc.py").read_text() != FIXED
        again = Terminal(production_db, repo)
        again.type(f"/approve {short} --accept-unverified --yes")
        assert "Merged into main" in again.type(f"/apply {short} --allow-protected --yes")
    assert (repo / "src/calc.py").read_text() == FIXED and not git(repo, "status", "--porcelain")
    assert len(git(repo, "log", "--merges", "--format=%H").splitlines()) == 1, "merged once"
    assert term.task("fix").status == "COMPLETED"


def test_a_later_window_does_not_write_over_a_merge(
    repo: Path, agents: Path, production_db: Session
) -> None:
    """Both saw it approved. The second one wrote MERGE_FAILED over MERGED."""
    from app.database.session import create_session_factory
    from app.workspaces.proposals import IntegrationProposalService, ProposalMovedError

    term = waiting_change(repo, agents, production_db)
    short = last_proposal(production_db)
    term.type(f"/approve {short} --accept-unverified --yes")
    change = production_db.query(IntegrationProposal).one().id
    with create_session_factory(production_db.get_bind())() as db:  # type: ignore[arg-type]
        second = IntegrationProposalService(db)
        look = second.git_manager.detect_merge_conflicts

        def meanwhile(*args: object) -> dict[str, object]:
            """The last look of the second window. The first one merges in this moment."""
            found = look(*args)  # type: ignore[arg-type]
            first = IntegrationProposalService(production_db)
            assert first.apply(change, allow_protected=True).status == "MERGED"
            return found

        second.git_manager.detect_merge_conflicts = meanwhile  # type: ignore[method-assign]
        with pytest.raises(ProposalMovedError, match="Another window has just merged"):
            second.apply(change, allow_protected=True)
        db.rollback()
    production_db.expire_all()
    row = production_db.query(IntegrationProposal).one()
    assert row.status == "MERGED" and row.merge_commit == git(repo, "rev-parse", "HEAD")
    assert [item.action for item in row_history(production_db, change)].count("applied") == 1


def test_a_later_look_does_not_empty_a_change_that_was_merged(
    repo: Path, agents: Path, production_db: Session
) -> None:
    """After the merge nothing is new any more, and that was written over what was approved."""
    from app.database.session import create_session_factory
    from app.workspaces.proposals import IntegrationProposalService, ProposalMovedError

    waiting_change(repo, agents, production_db)
    row = production_db.query(IntegrationProposal).one()
    change, diff = row.id, row.diff_text
    with create_session_factory(production_db.get_bind())() as db:  # type: ignore[arg-type]
        second = IntegrationProposalService(db)
        look = second.git_manager.inspect_branch

        def in_use(*_args: object) -> None:
            raise OSError("a file is open")  # So the branch of the step stays for now.

        def meanwhile(*args: object, **more: object) -> dict[str, object]:
            """The second window has seen that it waits. The first one merges in this moment."""
            first = IntegrationProposalService(production_db)
            tidy = first.git_manager.workspace_service
            tidy.cleanup_after_merge = in_use  # type: ignore[method-assign]
            first.approve(change, accept_unverified=True)
            assert first.apply(change, allow_protected=True).status == "MERGED"
            return look(*args, **more)  # type: ignore[arg-type]

        second.git_manager.inspect_branch = meanwhile  # type: ignore[method-assign]
        with pytest.raises(ProposalMovedError, match="Another window has just merged"):
            second.approve(change, accept_unverified=True)
    production_db.expire_all()
    row = production_db.query(IntegrationProposal).one()
    assert row.status == "MERGED" and row.diff_text == diff and row.approved_by == "cli"


def row_history(db: Session, change: str) -> list:
    from app.workspaces.proposals import IntegrationProposalService

    return IntegrationProposalService(db).get_history(change)


# -- a memory write -------------------------------------------------------------------------

MERGE_MEMORY = """
import sys, time
from pathlib import Path
from app.database.session import create_agentos_engine, create_session_factory
from app.memory import markdown_store
from app.memory.coordinator import MemoryCoordinator
replace, moment = markdown_store.os.replace, sys.argv[4]
def slow(source, target):
    if Path(target).name != "DECISIONS.md": return replace(source, target)
    if moment == "after": replace(source, target)
    Path(sys.argv[3]).touch(); time.sleep(60)
markdown_store.os.replace = slow
db = create_session_factory(create_agentos_engine(cli_database=sys.argv[1]))()
MemoryCoordinator(db).merge_proposal(sys.argv[2])
"""


@pytest.mark.parametrize("moment", ["before", "after"])
def test_a_window_killed_while_it_writes_the_memory(
    moment: str, repo: Path, production_db: Session, tmp_path: Path
) -> None:
    from app.memory.coordinator import MemoryCoordinator, MemoryUpdateProposalInput
    from app.memory.markdown_store import MarkdownMemoryStore
    from app.services.project_service import ensure_project

    project = ensure_project(production_db, repo)
    production_db.commit()
    store = MarkdownMemoryStore(project.root_path, project_id=project.id)
    store.initialize()
    target = ".agentos/memory/DECISIONS.md"
    before, known = store.read_with_hash(target)
    row = MemoryCoordinator(production_db).submit_proposal(
        MemoryUpdateProposalInput(
            project_id=project.id, target_file=target, expected_hash=known,
            proposed_content="- Numbers are added as floats.", evidence="calc.py",
        )
    )  # fmt: skip
    production_db.commit()
    at_it = tmp_path / "at-it"
    database = str(production_db.get_bind().url.database)  # type: ignore[union-attr]
    process = subprocess.Popen(
        [sys.executable, "-c", MERGE_MEMORY, database, row.id, str(at_it), moment],
        env={**os.environ, "PYTHONPATH": PYTHONPATH},
    )
    try:
        assert until(at_it.exists, 30), "it has not come to the write"
    finally:
        process.send_signal(signal.SIGKILL)
        process.wait(10)
    now, _hash = store.read_with_hash(target)
    assert (now == before) is (moment == "before"), "the old text or the new one, never a part"
    production_db.expire_all()
    stored = production_db.get(MemoryProposal, row.id)
    assert stored is not None and stored.status == "pending"
    begun = list(store.memory_dir.glob(".agentos_tmp_*"))
    assert len(begun) == (moment == "before")
    for left in begun:
        os.utime(left, (time.time() - 7200, time.time() - 7200))
    assert MemoryCoordinator(production_db).merge_proposal(row.id).status == "merged"
    assert not list(store.memory_dir.glob(".agentos_tmp_*")), "nothing half written is left"
    text, _hash = store.read_with_hash(target)
    assert text.count("Numbers are added as floats.") == 1 and text.startswith(before.rstrip())


# -- a full disk ----------------------------------------------------------------------------


def test_room_is_measured_where_the_folder_will_be(tmp_path: Path) -> None:
    import shutil

    from app.core import disk

    source = Path(disk.__file__).read_text(encoding="utf-8")
    fresh: dict[str, object] = {"__name__": "disk_of_its_own"}
    exec(compile(source, disk.__file__, "exec"), fresh)  # noqa: S102 - without the stand-in
    found = fresh["free_disk_mb"](tmp_path / "not" / "there" / "yet")  # type: ignore[operator]
    assert abs(found - shutil.disk_usage(tmp_path).free / 1024**2) < 2048


@pytest.mark.parametrize(
    ("free", "begins", "status"), [(300.0, False, "problem"), (1500.0, True, "warning")]
)
def test_a_full_disk_is_said_before_a_run(
    free: float, begins: bool, status: str, repo: Path, agents: Path, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from app.core.disk import FREE_SOME
    from app.diagnostics import _disk

    assert _disk().status == "ok"
    monkeypatch.setattr("app.core.disk.free_disk_mb", lambda _folder: free)
    check = _disk()
    assert check.status == status and check.fix is not None and FREE_SOME in check.fix
    log = install_fake_agent(agents, "copilot", [{"say": "It adds."}] * 2)
    term = Terminal(production_db, repo)
    term.type(QUESTION)
    out = " ".join(term.type("/run copilot").split())
    assert ("It adds." in out) is begins and "of disk space is left" in out, out
    if not begins:
        assert "DISK_FULL" in out and "500 MB" in out and "Then try again" in out
        assert not log.exists() and production_db.query(SessionRow).count() == 0
        assert {row.status for row in production_db.query(Task)} <= {"PLANNED", "READY"}


# -- a saved result that is gone ------------------------------------------------------------


def test_a_plan_that_is_gone_from_the_disk_is_missed(
    repo: Path, agents: Path, production_db: Session
) -> None:
    """The next agent simply got no plan, and nobody heard of it."""
    log = install_fake_agent(agents, "copilot", [{"say": "Plan: add sub() to calc.py."}, EDIT])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot --senior")
    [saved] = production_db.query(Artifact).filter_by(
        task_id=term.task("design").id, artifact_type="worker_result"
    )
    Path(saved.file_path or "").unlink()
    out = " ".join(term.type("/run copilot --senior --scope src/").split())
    assert out.count("is gone or cannot be read") == 1 and "Changed: src/calc.py" in out, out
    [noted] = logged("saved_result_missing")
    assert noted["path"] == saved.file_path
    assert "its file is gone" in read_log(log, "prompt")[-1], "and the agent knows it as well"
    # The advice was /replan, which only takes a request in which something has failed.
    assert "/plan --new <request>" in out
    out = term.type("/plan --new Add a subtraction function")
    assert production_db.query(Task).filter(Task.name.contains(":design]")).count() == 2, out


@pytest.mark.parametrize("what", ["gone", "garbled"])
def test_a_free_model_hears_that_the_plan_is_gone(
    what: str, repo: Path, agents: Path, ollama: Callable[..., FakeOllama], production_db: Session
) -> None:
    server = ollama(ADDS_SUB)
    install_fake_agent(agents, "copilot", [{"say": "Plan: add sub() to calc.py."}, EDIT])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function to calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot --senior")
    [saved] = production_db.query(Artifact).filter_by(
        task_id=term.task("design").id, artifact_type="worker_result"
    )
    path = Path(saved.file_path or "")
    path.write_bytes(b"Plan \xff\xfe") if what == "garbled" else path.unlink()
    before = len(server.requests)
    out = term.type("/run copilot --scope src/")
    asked = [str(request) for request in server.requests[before:]]
    assert asked and any("its file is gone" in request for request in asked), out


def test_a_draft_that_is_gone_is_made_again(
    repo: Path, agents: Path, ollama: Callable[..., FakeOllama], production_db: Session
) -> None:
    ollama(ADDS_SUB)
    install_fake_agent(agents, "copilot", [{"say": "All of it is right as it is there."}] * 2)
    term = Terminal(production_db, repo)
    term.type(f"/plan {FIX}")
    term.type("/permission AUTO_EDIT")
    term.type("/run")
    fix = term.task("fix")
    term.shell._run_on_free_layer([fix])
    [draft] = production_db.query(Artifact).filter_by(task_id=fix.id, artifact_type="worker_patch")
    Path(draft.file_path or "").unlink()
    out = " ".join(term.type("/run copilot --scope src/").split())
    assert "so this work is done again" in out, out
    assert "changed src/calc.py. copilot reviews it" in out, out
