"""Verified, permission-restricted SQLite online backup and explicit restore."""

from __future__ import annotations

import glob
import hashlib
import os
import re
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from app.database.import_service import (
    CORE_REQUIRED_COLUMNS,
    _inspect_sqlite_schema,
    _is_sqlite_file,
)
from app.database.locking import DatabaseAccessLock, DatabaseLockError, lock_file_for_db
from app.database.session import DatabasePermissionError, enforce_db_file_permissions
from app.paths import AppPaths, resolve_app_paths
from app.security.person_only import only_a_person

# What SQLite says about a file that cannot be read right now. It does not mean it is damaged.
_ONLY_OUT_OF_REACH = frozenset(
    {
        sqlite3.SQLITE_BUSY,
        sqlite3.SQLITE_LOCKED,
        sqlite3.SQLITE_CANTOPEN,
        sqlite3.SQLITE_PERM,
        sqlite3.SQLITE_AUTH,
        sqlite3.SQLITE_READONLY,
        sqlite3.SQLITE_FULL,
        sqlite3.SQLITE_NOMEM,
        sqlite3.SQLITE_INTERRUPT,
    }
)
_SIDECARS = ("-wal", "-shm")
_WHEN = re.compile(r"\d{8}T[\d.]+Z")  # In the name of a backup.


class DatabaseBackupError(RuntimeError):
    def __init__(self, message: str, *, reason_code: str) -> None:
        super().__init__(message)
        self.reason_code = reason_code


@dataclass(frozen=True)
class DatabaseBackupResult:
    path: Path
    sha256: str
    integrity_check: str
    tables: int
    rows: int
    # Where the damaged database is now that was there before a restore.
    kept_aside: Path | None = None
    previous: Path | None = None  # After a restore: where the database before it is kept.


def _integrity(path: Path) -> tuple[str, int, int]:
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            result = str(con.execute("PRAGMA integrity_check").fetchone()[0])
            tables = int(
                con.execute(
                    "SELECT count(*) FROM sqlite_master "
                    "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchone()[0]
            )
            rows = 0
            for (name,) in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            ):
                safe_name = str(name).replace('"', '""')
                rows += int(con.execute(f'SELECT count(*) FROM "{safe_name}"').fetchone()[0])
            return result, tables, rows
        finally:
            con.close()
    except sqlite3.Error as exc:
        raise DatabaseBackupError(
            f"Database integrity check failed ({type(exc).__name__}).",
            reason_code="DATABASE_INTEGRITY_CHECK_FAILED",
        ) from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _remove_sidecars(path: Path) -> None:
    for suffix in _SIDECARS:
        Path(f"{path}{suffix}").unlink(missing_ok=True)


def _remove_with_sidecars(path: Path) -> None:
    _remove_sidecars(path)
    path.unlink(missing_ok=True)


def out_of_reach(error: BaseException | None) -> bool:
    """Whether SQLite could only not get at the file right now, which says nothing about it."""
    code = getattr(error, "sqlite_errorcode", None)
    return code is not None and code & 0xFF in _ONLY_OUT_OF_REACH


def is_damaged(path: Path) -> bool:
    """Whether SQLite can read the file and finds it broken."""
    try:
        return _integrity(path)[0] != "ok"
    except DatabaseBackupError as exc:
        return not out_of_reach(exc.__cause__)


def is_agentos_database(path: Path) -> bool:
    """Whether this version or an earlier one made it, going by its tables."""
    try:
        if not _is_sqlite_file(path):
            return False
        _integrity_result, _count, revision, tables = _inspect_sqlite_schema(path)
    except (OSError, sqlite3.Error):
        return False
    return revision is not None and all(
        columns <= tables.get(name, set()) for name, columns in CORE_REQUIRED_COLUMNS.items()
    )


def _backup_name(path: Path, paths: AppPaths) -> str:
    """How the backups of a database begin. Those of all databases are in one folder."""
    path = path.resolve()
    if path == paths.database_path.resolve():
        return "agentos"
    return f"{path.stem}-{hashlib.sha256(str(path).encode()).hexdigest()[:8]}"


def backups_of(path: Path, paths: AppPaths) -> list[Path]:
    """The backups of exactly this database, the newest first.

    By the time in the name: an import calls its own ones "agentos.backup.<time>.db".
    """
    found = paths.backups_dir.glob(f"{glob.escape(_backup_name(path, paths))}.*.db")
    times = {one: when.group() for one in found if (when := _WHEN.search(one.name))}
    return sorted(times, key=times.__getitem__, reverse=True)


def newest_good_backup(path: Path, paths: AppPaths) -> Path | None:
    for backup in backups_of(path, paths):
        if not is_damaged(backup) and is_agentos_database(backup):
            return backup
    return None


def keep_aside(path: Path, why: str) -> Path:
    """Give a database that nobody can use a second name of its own, byte for byte.

    ``path`` stays until something takes its place, so a stop in between loses nothing.
    """
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    aside = path.with_name(f"{path.stem}.{why}-{stamp}{path.suffix}")
    for suffix in ("", *_SIDECARS):
        there, copy = Path(f"{path}{suffix}"), Path(f"{aside}{suffix}")
        if not there.exists():
            continue
        try:
            os.link(there, copy)
        except OSError:  # Not every disk can give a file two names.
            shutil.copy2(there, copy)
    return aside


def standalone_copy(source: sqlite3.Connection, target: Path) -> None:
    """Copy a database into one self-contained private file, without -wal or -shm files."""
    old_umask = os.umask(0o077)
    try:
        destination = sqlite3.connect(str(target), timeout=5)
        try:
            source.backup(destination)
            destination.commit()
            destination.execute("PRAGMA journal_mode=DELETE")
        finally:
            destination.close()
    finally:
        os.umask(old_umask)


class DatabaseBackupService:
    def __init__(self, app_paths: AppPaths | None = None) -> None:
        self.paths = app_paths or resolve_app_paths()

    def backup_with_held_lock(
        self,
        source: str | Path,
        *,
        lock: DatabaseAccessLock,
    ) -> DatabaseBackupResult:
        """Create a verified online snapshot while the caller holds a DB lock."""
        source_path = Path(source).expanduser().resolve()
        if not lock.is_held or lock.lock_path != lock_file_for_db(source_path):
            raise DatabaseBackupError(
                "A held database lock for the source path is required for backup.",
                reason_code="DATABASE_LOCK_REQUIRED",
            )
        if not source_path.is_file():
            raise DatabaseBackupError(
                "Database file does not exist.", reason_code="DATABASE_NOT_FOUND"
            )
        self.paths.ensure_directories()
        self.paths.backups_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
        name = _backup_name(source_path, self.paths)
        target = self.paths.backups_dir / f"{name}.{stamp}.db"
        fd, temporary_name = tempfile.mkstemp(
            prefix=".agentos-backup-", suffix=".db", dir=self.paths.backups_dir
        )
        os.close(fd)
        temporary = Path(temporary_name)
        try:
            os.chmod(temporary, 0o600)
            src = sqlite3.connect(f"file:{source_path}?mode=ro", uri=True, timeout=5)
            try:
                standalone_copy(src, temporary)
            finally:
                src.close()
            integrity, tables, rows = _integrity(temporary)
            if integrity != "ok":
                raise DatabaseBackupError(
                    "Backup failed SQLite integrity_check.", reason_code="DATABASE_BACKUP_INVALID"
                )
            os.replace(temporary, target)
            _remove_sidecars(target)
            enforce_db_file_permissions(target, mode=0o600)
            return DatabaseBackupResult(target, _sha256(target), integrity, tables, rows)
        except DatabaseBackupError:
            raise
        except DatabasePermissionError as exc:
            raise DatabaseBackupError(str(exc), reason_code=exc.reason_code) from exc
        except (OSError, sqlite3.Error) as exc:
            raise DatabaseBackupError(
                f"Database backup failed ({type(exc).__name__}).",
                reason_code="DATABASE_BACKUP_FAILED",
            ) from exc
        finally:
            _remove_with_sidecars(temporary)

    def backup(self, source: str | Path | None = None) -> DatabaseBackupResult:
        source_path = Path(source or self.paths.database_path).expanduser().resolve()
        if not source_path.is_file():
            raise DatabaseBackupError(
                "Database file does not exist.", reason_code="DATABASE_NOT_FOUND"
            )
        try:
            lock = DatabaseAccessLock.acquire_shared(source_path)
        except DatabaseLockError as exc:
            raise DatabaseBackupError(str(exc), reason_code=exc.reason_code) from exc
        try:
            return self.backup_with_held_lock(source_path, lock=lock)
        finally:
            lock.release()

    def _not_ours(self, source: Path) -> DatabaseBackupError:
        return DatabaseBackupError(
            f"{source.name} is not a database of AgentOS, so nothing was changed. The backups are "
            f"in {self.paths.backups_dir}.",
            reason_code="BACKUP_NOT_AGENTOS",
        )

    def restore(
        self, backup: str | Path, *, destination: str | Path | None = None
    ) -> DatabaseBackupResult:
        only_a_person("restore the database")
        source = Path(backup).expanduser().resolve()
        target = Path(destination or self.paths.database_path).expanduser().resolve()
        if not source.is_file():
            raise DatabaseBackupError("Backup file does not exist.", reason_code="BACKUP_NOT_FOUND")
        if not _is_sqlite_file(source):
            raise self._not_ours(source)
        if is_damaged(source):
            raise DatabaseBackupError(
                f"The backup {source.name} is damaged itself, so nothing was changed. Take another "
                f"one from {self.paths.backups_dir}.",
                reason_code="BACKUP_INVALID",
            )
        if not is_agentos_database(source):
            raise self._not_ours(source)
        if source == target:
            raise DatabaseBackupError(
                "Backup and destination must be different files.",
                reason_code="RESTORE_SOURCE_EQUALS_DESTINATION",
            )
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            lock = DatabaseAccessLock.acquire_exclusive(target)
        except DatabaseLockError as exc:
            raise DatabaseBackupError(str(exc), reason_code=exc.reason_code) from exc
        temporary = target.with_name(f".{target.name}.restore-{os.getpid()}.tmp")
        try:
            damaged = False
            previous: Path | None = None
            if target.exists() and target.stat().st_size:
                # Preserve the exact latest state while holding the exclusive lock.
                try:
                    previous = self.backup_with_held_lock(target, lock=lock).path
                except DatabaseBackupError:
                    # Nobody can back up a damaged one, and only then is a restore really needed.
                    if not is_damaged(target):
                        raise
                    damaged = True
            src = sqlite3.connect(f"file:{source}?mode=ro", uri=True, timeout=5)
            try:
                standalone_copy(src, temporary)
            finally:
                src.close()
            integrity, tables, rows = _integrity(temporary)
            if integrity != "ok":
                raise DatabaseBackupError(
                    "Restored copy failed integrity_check.", reason_code="RESTORE_INVALID"
                )
            os.chmod(temporary, 0o600)
            aside = keep_aside(target, "damaged") if damaged else None
            # Remove stale WAL/SHM sidecars so old frames cannot corrupt the restored snapshot.
            # First, because a stop in between would leave them beside the new file. What was in
            # them is in the backup above, or beside the damaged one.
            _remove_sidecars(target)
            os.replace(temporary, target)
            enforce_db_file_permissions(target, mode=0o600)
            return DatabaseBackupResult(
                target, _sha256(target), integrity, tables, rows, aside, previous or aside
            )
        except DatabaseBackupError:
            raise
        except DatabasePermissionError as exc:
            raise DatabaseBackupError(str(exc), reason_code=exc.reason_code) from exc
        except (OSError, sqlite3.Error) as exc:
            raise DatabaseBackupError(
                f"Database restore failed ({type(exc).__name__}).",
                reason_code="DATABASE_RESTORE_FAILED",
            ) from exc
        finally:
            lock.release()
            _remove_with_sidecars(temporary)
