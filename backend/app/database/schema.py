"""The database schema version this build works with, and the one upgrade path to it."""

from __future__ import annotations

import json
import os
import shlex
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.liveness import is_owner_alive, process_token
from app.database.backup import (
    DatabaseBackupError,
    DatabaseBackupService,
    backups_of,
    is_agentos_database,
    is_damaged,
    keep_aside,
    standalone_copy,
)
from app.database.locking import DatabaseAccessLock, DatabaseLockError
from app.database.session import (
    DatabasePermissionError,
    enforce_db_file_permissions,
    ensure_private_db_file,
)
from app.paths import AppPaths, resolve_app_paths

# Must equal the newest file in alembic/versions; a test checks it.
SCHEMA_REVISION = "b4d9e2c7a613"


class DatabaseUpgradeError(RuntimeError):
    def __init__(self, message: str, *, reason_code: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True)
class DatabaseUpgradeResult:
    path: Path
    previous_revision: str | None
    revision: str
    backup_path: Path | None
    # The half-new database of an upgrade that a crash had cut off before.
    kept_aside: Path | None = None


def current_revision(path: Path) -> str | None:
    """Read the schema version without changing the file. ``None`` means it has none."""
    if not path.is_file() or path.stat().st_size == 0:
        return None
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        row = connection.execute("SELECT version_num FROM alembic_version").fetchone()
        return str(row[0]) if row else None
    except sqlite3.OperationalError:
        return None
    finally:
        connection.close()


def migration_config_path() -> Path:
    source = Path(__file__).resolve().parents[2] / "alembic.ini"
    packaged = Path(sys.prefix) / "share" / "agentos" / "alembic.ini"
    for candidate in (source, packaged):
        if candidate.is_file():
            return candidate
    raise DatabaseUpgradeError(
        "The packaged migrations were not found. Reinstall AgentOS.",
        reason_code="ALEMBIC_CONFIG_MISSING",
    )


def _put_back(backup: Path, path: Path) -> None:
    temporary = path.with_name(f".{path.name}.rollback-{os.getpid()}.tmp")
    source = sqlite3.connect(f"file:{backup}?mode=ro", uri=True, timeout=5)
    try:
        standalone_copy(source, temporary)  # The disk can be full. Nothing is changed before.
        for suffix in ("-wal", "-shm"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)
        os.replace(temporary, path)
    finally:
        source.close()
        temporary.unlink(missing_ok=True)


# -- an upgrade that was cut off ----------------------------------------------------------------
#
# SQLite saves each step of a migration at once. After a crash or a power cut between two of them
# the tables are half new and the version is still the old one, so that every later upgrade fails
# at the first step that is there already. A note beside the database tells of it.


def _note_of(path: Path) -> Path:
    return path.with_name(f".{path.name}.upgrading")


def _note_begin(path: Path, backup: Path | None) -> None:
    facts = {
        "file": path.stat().st_ino,
        "to": SCHEMA_REVISION,
        "backup": str(backup) if backup is not None else None,
        "owner": process_token(),
    }
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW
    with os.fdopen(os.open(_note_of(path), flags, 0o600), "w", encoding="utf-8") as stream:
        json.dump(facts, stream)
        stream.flush()
        os.fsync(stream.fileno())


def cut_off_upgrade(path: Path) -> dict[str, Any] | None:
    """The note of an upgrade of exactly this file that began and never ended.

    What was restored or imported since is another file. An upgrade that runs right now is not
    cut off.
    """
    try:
        facts = json.loads(_note_of(path).read_text(encoding="utf-8"))
        same = isinstance(facts, dict) and facts.get("file") == path.stat().st_ino
        if not same or is_owner_alive(facts.get("owner")):
            return None
        # The version is written last. If it is there, only the note was left. A later AgentOS wants
        # another version, and must not go back behind everything that was done since.
        return None if current_revision(path) == facts.get("to") else facts
    except (OSError, ValueError, sqlite3.DatabaseError):
        return None


def _db_command(path: Path, paths: AppPaths) -> str:
    other = "" if path == paths.database_path else f"--database {shlex.quote(str(path))} "
    return f"agentos {other}db"


def restore_command(backup: Path, path: Path, paths: AppPaths) -> str:
    return f"{_db_command(path, paths)} restore {shlex.quote(str(backup))} --confirm"


def _back_and_again(backup: Path, path: Path, paths: AppPaths) -> str:
    return f"{restore_command(backup, path, paths)} && {_db_command(path, paths)} upgrade"


def _undo_half(path: Path, facts: dict[str, Any], paths: AppPaths) -> Path:
    """Go back to the state before the upgrade that was cut off. The half-new file is kept."""
    backup = Path(str(facts["backup"])) if facts.get("backup") else None
    if backup is not None and (is_damaged(backup) or not is_agentos_database(backup)):
        before = _backup_before(path, paths)
        raise DatabaseUpgradeError(
            "An earlier upgrade was stopped in the middle, and the backup from before it "
            f"({backup}) is missing or damaged. The database was left as it is. "
            + (
                "Another backup holds the same. Go back to it and upgrade again: "
                f"{_back_and_again(before, path, paths)}"
                if before is not None
                else f"Look for an older backup in {paths.backups_dir} and restore it with: "
                f"{_db_command(path, paths)} restore <file> --confirm"
            ),
            reason_code="UPGRADE_WAS_INTERRUPTED",
        )
    if backup is None:  # The database was new, and nothing was in it.
        aside = keep_aside(path, "half-upgraded")
        for suffix in ("-wal", "-shm", ""):
            Path(f"{path}{suffix}").unlink(missing_ok=True)
        return aside
    try:
        if _has_more(path, backup):
            raise DatabaseUpgradeError(
                "An earlier upgrade was stopped in the middle, and work was saved in the database "
                "since then. Going back to the backup from before it would take back that work, so "
                "nothing was changed. If you do not need it, go back and upgrade again. What is "
                f"there now is saved as a backup first: {_back_and_again(backup, path, paths)}",
                reason_code="UPGRADE_WAS_INTERRUPTED",
            )
        aside = keep_aside(path, "half-upgraded")
        _put_back(backup, path)
    except (OSError, sqlite3.Error) as exc:
        if is_damaged(path):
            raise _damaged() from exc
        raise DatabaseUpgradeError(
            "An earlier upgrade was stopped in the middle, and AgentOS could not go back to the "
            f"state before it ({type(exc).__name__}). That state is kept: {backup}. Look whether "
            "the disk is full, then run `agentos db upgrade` again.",
            reason_code="UPGRADE_WAS_INTERRUPTED",
        ) from exc
    return aside


def _rows(path: Path) -> tuple[set[str], dict[str, int]]:
    """How the tables are made, and how many rows each one has."""
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        made = connection.execute("SELECT type, name, sql FROM sqlite_master").fetchall()
        tables = [name for kind, name, _sql in made if kind == "table"]
        counts = {}
        for name in tables:
            quoted = str(name).replace('"', '""')
            counts[name] = connection.execute(f'SELECT count(*) FROM "{quoted}"').fetchone()[0]
        return {f"{name}: {sql}" for _kind, name, sql in made}, counts
    finally:
        connection.close()


def _has_more(path: Path, backup: Path) -> bool:
    """Whether somebody has worked with a half-new database since the backup from before.

    An earlier version of AgentOS does not know the note, and its version is still there.
    """
    (_made, now), (_made_then, then) = _rows(path), _rows(backup)
    return any(now.get(name, 0) > count for name, count in then.items())


def _backup_before(path: Path, paths: AppPaths) -> Path | None:
    """The newest backup of the same version and content whose tables are not half new.

    Earlier versions left no note, and each later try has saved the half-new state once more.
    """
    try:
        revision, (made, counts) = current_revision(path), _rows(path)
        for backup in backups_of(path, paths):
            if is_damaged(backup) or current_revision(backup) != revision:
                continue
            made_then, counts_then = _rows(backup)
            if made_then != made and all(counts.get(k) == n for k, n in counts_then.items()):
                return backup
    except sqlite3.Error:
        pass
    return None


def _damaged() -> DatabaseUpgradeError:
    return DatabaseUpgradeError(
        "The database is damaged, so it was left as it is. `agentos doctor` says how to go on.",
        reason_code="DATABASE_DAMAGED",
    )


def upgrade_database(url: str, path: Path, *, app_paths: AppPaths | None = None) -> (
    DatabaseUpgradeResult
):
    """Bring exactly the database at ``path`` to the current schema, backing it up first."""
    from alembic.config import Config

    from alembic import command

    paths = app_paths or resolve_app_paths()
    paths.ensure_directories()
    config_path = migration_config_path()
    try:
        lock = DatabaseAccessLock.acquire_exclusive(path)
    except DatabaseLockError as exc:
        raise DatabaseUpgradeError(str(exc), reason_code=exc.reason_code) from exc
    backup_path: Path | None = None
    kept_aside: Path | None = None
    try:
        if (cut_off := cut_off_upgrade(path)) is not None:
            kept_aside = _undo_half(path, cut_off, paths)
        previous = current_revision(path)
        if path.is_file() and path.stat().st_size > 0:
            backup_path = DatabaseBackupService(paths).backup_with_held_lock(path, lock=lock).path
        ensure_private_db_file(path, mode=0o600)
        config = Config(str(config_path))
        config.set_main_option("script_location", str(config_path.parent / "alembic"))
        # Named explicitly, so the migration can never run on a different database.
        config.attributes["agentos_database_url"] = url
        _note_begin(path, backup_path)
        old_umask = os.umask(0o077)
        try:
            command.upgrade(config, "head")
        except BaseException:
            # Also on Ctrl+C. SQLite keeps the steps that already ran, so go back to the state
            # before them.
            if backup_path is not None:
                _put_back(backup_path, path)
            else:
                for suffix in ("", "-wal", "-shm"):
                    Path(f"{path}{suffix}").unlink(missing_ok=True)
            _note_of(path).unlink(missing_ok=True)
            raise
        else:
            _note_of(path).unlink(missing_ok=True)
        finally:
            os.umask(old_umask)
            if path.exists():
                enforce_db_file_permissions(path, mode=0o600)
        return DatabaseUpgradeResult(
            path, previous, current_revision(path) or "", backup_path, kept_aside
        )
    except (DatabaseBackupError, DatabasePermissionError) as exc:
        if isinstance(exc, DatabaseBackupError) and is_damaged(path):
            raise _damaged() from exc
        code = exc.reason_code
        if isinstance(exc, DatabaseBackupError):
            code = f"UPGRADE_BACKUP_FAILED: {code}"
        raise DatabaseUpgradeError(str(exc), reason_code=code) from exc
    except DatabaseUpgradeError:
        raise
    except Exception as exc:
        if backup_path is None and path.is_file() and is_damaged(path):
            raise _damaged() from exc
        half_new = any(sign in str(exc) for sign in ("duplicate column name", "already exists"))
        if half_new and (before := _backup_before(path, paths)) is not None:
            raise DatabaseUpgradeError(
                "An earlier upgrade was stopped in the middle, so the database is half new. "
                "Nothing is lost: the backup from before it holds the same. Go back to it and "
                f"upgrade again: {_back_and_again(before, path, paths)}",
                reason_code="UPGRADE_WAS_INTERRUPTED",
            ) from exc
        raise DatabaseUpgradeError(
            f"The migration stopped ({type(exc).__name__}). "
            + (
                f"The database is as it was before; the backup is {backup_path}."
                if backup_path is not None
                else "Nothing was lost: the database was new."
            ),
            reason_code="DATABASE_UPGRADE_FAILED",
        ) from exc
    finally:
        lock.release()
