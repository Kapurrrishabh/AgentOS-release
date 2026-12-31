"""Small files of AgentOS that only this person may read or change, such as project settings.

They lie below the app data folder and never in a project, which can come from a stranger.
"""

from __future__ import annotations

import fcntl
import json
import os
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from app.here import as_said_here
from app.paths import ProjectStatePathError, resolve_project_state_dir
from app.security.person_only import inside_an_agent

MAX_BYTES = 1_000_000


class ControlError(ValueError):
    """Nothing was changed. The text says why and what to do."""


class UnreadableError(ValueError):
    """There is a file, but it cannot be trusted or understood. It never counts as empty."""


def refuse_agents() -> None:
    """Settings, rules and hooks decide what agents may do, so no agent changes them.

    A hurdle and no wall: an agent whose command the person allowed has the rights of the person.
    """
    if inside_an_agent():
        raise ControlError("Only a person can change this, not an agent.")


def read_private(path: Path) -> dict[str, Any] | None:
    """The object in the file, or ``None`` if there is no such file."""
    try:
        found = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise UnreadableError(f"{path} cannot be opened") from exc
    if not stat.S_ISREG(found.st_mode) or found.st_uid != os.getuid():
        raise UnreadableError(f"{path} is no ordinary file of yours")
    if found.st_mode & 0o022:
        raise UnreadableError(as_said_here(f"{path} can be changed by others on this Mac"))
    if found.st_size > MAX_BYTES:
        raise UnreadableError(f"{path} is too large")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise UnreadableError(f"{path} is damaged") from exc
    if not isinstance(data, dict):
        raise UnreadableError(f"{path} is damaged")
    return data


def write_private(path: Path, data: dict[str, Any]) -> None:
    """Replace the file as a whole, so that nobody ever reads half of it."""
    refuse_agents()
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")  # Mode 0600.
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(temporary)
        raise


@contextmanager
def one_at_a_time(path: Path) -> Iterator[None]:
    """Two windows that change the same file do not lose what the other one has added."""
    handle = os.open(path.with_name(f".{path.name}.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)


class ProjectList[T: BaseModel]:
    """What the person has added for one project: a list in a file of the app data."""

    def __init__(self, project_id: str, filename: str, key: str, model: type[T], what: str) -> None:
        self.project_id, self.filename, self.key = project_id, filename, key
        self.model, self.what = model, what

    def _file(self, *, create: bool = False) -> Path:
        return resolve_project_state_dir(self.project_id, create=create) / self.filename

    def read(self) -> list[T]:
        """Raises ``UnreadableError`` if nobody can read them. That never counts as none."""
        try:
            file = self._file()
        except ProjectStatePathError as exc:
            raise UnreadableError(str(exc)) from exc
        try:
            data = read_private(file)
            if data is None:
                return []
            if data["project_id"] != self.project_id:
                raise UnreadableError("they belong to another project")
            return [self.model.model_validate(item) for item in data[self.key]]
        except (UnreadableError, ValidationError, KeyError, TypeError) as exc:
            raise UnreadableError(
                f"{self.what} of this project cannot be read. To begin anew, delete {file}"
            ) from exc

    def change(self, change: Callable[[list[T]], list[T]], *, note: Callable[[], None]) -> None:
        """``note`` writes down what the person did. If that fails, nothing is changed: they are
        told so, and a rule that is there all the same would answer for them.
        """
        refuse_agents()
        file = self._file(create=True)
        with one_at_a_time(file):
            rows = [item.model_dump(mode="json") for item in change(self.read())]
            note()
            write_private(file, {"project_id": self.project_id, self.key: rows})
