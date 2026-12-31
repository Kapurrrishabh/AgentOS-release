"""What belongs to a backup of the database: project memory, own workflows and the settings.

They lie beside the database file, as ``agentos.<time>.files.zip``. Copies of projects, results and
logs are not in it. The knowledge graph is not either: AgentOS builds it anew.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from pydantic import ValidationError

from app.database.backup import _remove_with_sidecars, is_damaged
from app.database.import_service import (
    DatabaseImportError,
    _inspect_sqlite_schema,
    _is_sqlite_file,
    _validate_agentos_schema,
)
from app.paths import AppPaths, ProjectStatePathError, resolve_project_state_dir
from app.security.policy_config import PolicyConfig, PolicyConfigError, is_authority_widening
from app.security.policy_service import POLICY_FILENAME, PolicyService
from app.services.stricter_settings import NAMES, take_over

FILES_SUFFIX = ".files.zip"
KEPT_FOLDERS = ("memory", "rules", "context", "workflows")
POLICY_NAME = f"config/{POLICY_FILENAME}"
MAX_BYTES = 500_000_000
_BACKUP_NAME = re.compile(r"agentos\.(?:backup\.)?(\d{8}T\d{6})[.\d]*Z(?:\.\d+)?\.db")


class BackupSetError(RuntimeError):
    """The files of a backup cannot be used. Nothing was changed."""


@dataclass(frozen=True)
class KnownBackup:
    path: Path
    made: datetime
    size: int
    files: Path | None


@dataclass
class RestoredFiles:
    count: int = 0
    notes: list[str] = field(default_factory=list)


def files_beside(backup: Path) -> Path:
    return backup.with_name(backup.name.removesuffix(".db") + FILES_SUFFIX)


# -- making one --------------------------------------------------------------------------------


def _files_to_keep(paths: AppPaths) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    policy = paths.config_dir / POLICY_FILENAME
    if policy.is_file() and not policy.is_symlink():
        found.append((POLICY_NAME, policy))
    projects = paths.projects_state_dir
    if not projects.is_dir() or projects.is_symlink():
        return found
    for project in sorted(projects.iterdir()):
        for name in NAMES:
            path = project / name
            if not project.is_symlink() and path.is_file() and not path.is_symlink():
                found.append((path.relative_to(paths.root_dir).as_posix(), path))
        for name in KEPT_FOLDERS:
            place = project / name
            if project.is_symlink() or place.is_symlink() or not place.is_dir():
                continue
            for folder, folders, names in os.walk(place):  # Follows no links.
                folders.sort()
                for file in sorted(names):
                    path = Path(folder) / file
                    if path.is_file() and not path.is_symlink():
                        found.append((path.relative_to(paths.root_dir).as_posix(), path))
    return found


def save_files(paths: AppPaths, backup: Path) -> tuple[Path, int] | None:
    """Put the files that belong to ``backup`` beside it. ``None`` if there are none yet."""
    kept = _files_to_keep(paths)
    if not kept:
        return None
    target = files_beside(backup)
    handle, name = tempfile.mkstemp(prefix=".agentos-files-", suffix=".zip", dir=target.parent)
    temporary = Path(name)
    count = 0
    try:
        with (
            os.fdopen(handle, "wb") as stream,
            zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive,
        ):
            for place, path in kept:
                try:
                    content = path.read_bytes()
                except FileNotFoundError:
                    continue  # Another window has just written it anew under another name.
                archive.writestr(zipfile.ZipInfo(place, _zip_time(path)), content)
                count += 1
        with zipfile.ZipFile(temporary) as archive:
            if archive.testzip() is not None:
                raise BackupSetError("The copy of the project memory could not be read again.")
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    except (OSError, zipfile.BadZipFile) as exc:
        raise BackupSetError(f"The project memory could not be saved: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)
    return target, count


def _zip_time(path: Path) -> tuple[int, int, int, int, int, int]:
    try:
        when = datetime.fromtimestamp(path.stat().st_mtime)
    except OSError:
        when = datetime.now()
    return max(when.year, 1980), when.month, when.day, when.hour, when.minute, when.second


# -- bringing it back --------------------------------------------------------------------------


_DAMAGED = (
    "The backup {name} is damaged itself, so nothing was changed. Take another one: "
    "agentos db backups"
)


def refuse_foreign_database(backup: Path) -> None:
    """Refuse a database that is not one of AgentOS.

    Without this any SQLite file could take the place of the database, and every later command
    would only say "no such table".
    """
    if not _is_sqlite_file(backup):
        raise BackupSetError(f"{backup} is not a database, so nothing was restored.")
    try:
        integrity, _count, revision, columns = _inspect_sqlite_schema(backup)
        if integrity != "ok":
            raise BackupSetError(_DAMAGED.format(name=backup.name))
        _validate_agentos_schema(
            revision, columns, reason_code="BACKUP_NOT_AGENTOS", label="This"
        )
    except DatabaseImportError as exc:
        raise BackupSetError(
            f"{backup} is not a database of this AgentOS, so nothing was restored. {exc}"
        ) from exc
    except BackupSetError:
        raise
    except Exception as exc:
        if not is_damaged(backup):
            raise BackupSetError(f"{backup} cannot be read, so nothing was restored.") from exc
        raise BackupSetError(_DAMAGED.format(name=backup.name)) from exc
    if revision is None:
        raise BackupSetError(
            f"{backup} does not say which version of AgentOS made it, so it was not restored. "
            f"Bring it in with: agentos db import --source '{backup}' --replace"
        )


def _target_of(paths: AppPaths, name: str) -> Path:
    """Where a file of the archive belongs. Anything unusual is refused, never corrected."""
    parts = PurePosixPath(name).parts
    good = (
        len(parts) >= 4
        and parts[0] == "projects"
        and parts[2] in KEPT_FOLDERS
        and "/".join(parts) == name
        and not {"..", "."}.intersection(parts)
        and "\\" not in name
        and "\0" not in name
    )
    if not good:
        raise BackupSetError(f"The backup holds a file that does not belong there: {name[:200]!r}")
    try:
        place = resolve_project_state_dir(parts[1], app_paths=paths)
    except ProjectStatePathError as exc:
        raise BackupSetError(str(exc)) from exc
    for part in parts[2:]:
        place = place / part
        if place.is_symlink():
            raise BackupSetError(f"{place} is a link, so nothing was written there.")
    return place


def restore_files(paths: AppPaths, archive_path: Path) -> RestoredFiles:
    """Write the files of a backup back. Files that are only there now stay as they are."""
    done = RestoredFiles()
    try:
        with zipfile.ZipFile(archive_path) as archive:
            infos = [info for info in archive.infolist() if not info.is_dir()]
            if sum(info.file_size for info in infos) > MAX_BYTES:
                raise BackupSetError("The files of this backup are larger than AgentOS makes them.")
            # All of it is looked at before the first file is written.
            targets = [
                (info, _target_of(paths, info.filename))
                for info in infos
                if info.filename != POLICY_NAME and not _is_strict(info.filename)
            ]
            if archive.testzip() is not None:
                raise BackupSetError(f"{archive_path} is damaged, so its files were not restored.")
            for info, target in targets:
                _write(paths, target, archive.read(info))
                done.count += 1
            policies = [archive.read(info) for info in infos if info.filename == POLICY_NAME]
            strict = [(i.filename, archive.read(i)) for i in infos if _is_strict(i.filename)]
    # Damaged bytes fail in the unpacking, before anything is compared with their checksum.
    except (OSError, zipfile.BadZipFile, zlib.error) as exc:
        raise BackupSetError(f"The files of the backup could not be restored: {exc}") from exc
    for text in policies:
        _restore_policy(paths, text, done)
    for place, content in strict:
        _folder, project_id, name = PurePosixPath(place).parts
        try:
            told = take_over(paths, project_id, name, content)
        except ProjectStatePathError as exc:
            raise BackupSetError(str(exc)) from exc
        if told:
            done.count += 1
            done.notes.append(f"This holds again for the project {project_id[:8]}: "
                              f"{'; '.join(told)}")  # fmt: skip
    return done


def _is_strict(place: str) -> bool:
    """Settings and saved answers of one project. Of these only what forbids comes back."""
    parts = PurePosixPath(place).parts
    return len(parts) == 3 and parts[0] == "projects" and parts[2] in NAMES


def _write(paths: AppPaths, target: Path, content: bytes) -> None:
    folder = target.parent
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    while folder != paths.root_dir:
        os.chmod(folder, 0o700)
        folder = folder.parent
    handle, name = tempfile.mkstemp(prefix=".restore-", dir=target.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content)
        os.chmod(name, 0o600)
        os.replace(name, target)
    finally:
        Path(name).unlink(missing_ok=True)


def _restore_policy(paths: AppPaths, text: bytes, done: RestoredFiles) -> None:
    """Settings that allow more than the present ones stay a decision of their own."""
    service = PolicyService(app_paths=paths)
    try:
        then = PolicyConfig.model_validate(json.loads(text))
        if is_authority_widening(service.load(), then):
            done.notes.append(
                f"The settings of the backup allow more than now (permission "
                f"{then.permission_mode}, routing {then.routing_mode}), so the present ones "
                "stay. To change them: agentos policy set --help"
            )
            return
        service.save(then)
        done.count += 1
    except (ValueError, ValidationError, PolicyConfigError):
        done.notes.append("The settings of the backup are not valid, so the present ones stay.")


# -- the list ----------------------------------------------------------------------------------


def known_backups(paths: AppPaths) -> list[KnownBackup]:
    """The backups of the database, the newest first."""
    if not paths.backups_dir.is_dir():
        return []
    found = []
    for path in paths.backups_dir.iterdir():
        named = _BACKUP_NAME.fullmatch(path.name)
        if named is None or path.is_symlink() or not path.is_file():
            continue
        files = files_beside(path)
        there = files.is_file() and not files.is_symlink()
        found.append(
            KnownBackup(
                path=path,
                made=datetime.strptime(named[1], "%Y%m%dT%H%M%S").replace(tzinfo=UTC),
                size=path.stat().st_size + (files.stat().st_size if there else 0),
                files=files if there else None,
            )
        )
    return sorted(found, key=lambda item: (item.made, item.path.name), reverse=True)


def remove_backup(backup: KnownBackup) -> None:
    """Delete one backup for good. The caller has asked the person."""
    if backup.files is not None:
        backup.files.unlink(missing_ok=True)
    _remove_with_sidecars(backup.path)
