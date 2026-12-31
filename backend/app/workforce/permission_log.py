"""What a coding agent asked for in one turn, and whether a rule or the person decided."""

from __future__ import annotations

import os
import re
from contextlib import suppress
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.security.audit_trail import AGENT_PERMISSION, AGENT_RIGHTS, CountedRows, write
from app.workforce.permissions import PermissionCheckResult, PermissionGuard

MAX_PATHS = 20
OWN_WORKERS = "OWN_WORKERS"  # The one request of an agent that goes to AgentOS itself.
_ALLOWED = {
    "file_read": "READ_IN_PROJECT",
    "file_write": "WRITE_IN_SCOPE",
    "plan": "ONLY_THINKS",
}
_PROGRAM = re.compile(r"[\w.+-]{1,40}\Z")


def shown_path(path: str, folder: Path) -> str:
    """``path`` as the person knows it: from the project on, or with ``~`` if it is elsewhere."""
    given = Path(path)
    with suppress(RuntimeError):  # ``~name`` of somebody who does not exist.
        given = given.expanduser()
    # Not where a link leads: the name that was asked for is what counts here.
    full = Path(os.path.normpath(given if given.is_absolute() else folder / given))
    for root in (folder, folder.resolve()):
        if full.is_relative_to(root):
            return full.relative_to(root).as_posix()[:300]
    home = Path.home()
    text = f"~/{full.relative_to(home).as_posix()}" if full.is_relative_to(home) else str(full)
    return text[:300]


class PermissionLog:
    """Keeps every yes and no of one turn in ``audit_logs``: the kind, the code and the path."""

    def __init__(
        self, db: Session, *, project_id: str, task_id: str, session_id: str | None, agent: str,
        folder: str | Path,
    ) -> None:  # fmt: skip
        self._db = db
        self._folder = Path(folder)
        self._rows = CountedRows(db)
        self._who = {"project_id": project_id, "task_id": task_id, "agent": agent}
        self._session = session_id

    def begin(self, mode: str, paths: list[str]) -> None:
        """What holds for the whole turn. An agent does not ask for all that it may do."""
        write(
            self._db,
            action=AGENT_RIGHTS,
            result=mode,
            resource_type="task",
            resource_id=self._who["task_id"],
            actor_id=self._session,
            metadata={**self._who, "mode": mode, "may_change": paths[:MAX_PATHS]},
        )

    def not_begun(self, code: str, kind: str, paths: list[str], *, by_person: bool) -> None:
        """The mode, or the person, did not let the agent begin at all."""
        write(
            self._db,
            action=AGENT_PERMISSION,
            result="refused",
            resource_type="task",
            resource_id=self._who["task_id"],
            actor_type="user" if by_person else "policy",
            metadata={**self._who, "kind": kind, "reason_code": code, "paths": paths[:MAX_PATHS]},
        )

    def decided(
        self,
        params: dict[str, Any],
        check: PermissionCheckResult,
        granted: bool,
        *,
        by_person: bool = False,
    ) -> None:
        kind, paths = PermissionGuard.what_it_asks(params)
        if check.reason_code == OWN_WORKERS:
            kind = "free_model_job"
        code = check.reason_code or (_ALLOWED.get(kind, "ALLOWED") if granted else "REFUSED")
        about: dict[str, object] = {**self._who, "kind": kind, "reason_code": code}
        if paths:
            about["paths"] = [shown_path(path, self._folder) for path in paths[:MAX_PATHS]]
        if program := _program_of(params) if kind == "shell_exec" else "":
            about["program"] = program  # Its name only. The rest of a command can hold a key.
        self._rows.add(
            action=AGENT_PERMISSION,
            result="allowed" if granted else "refused",
            metadata=about,
            resource_type="task",
            resource_id=self._who["task_id"],
            actor_type="user" if by_person else "policy",
            actor_id=self._session,
        )

    def close(self) -> None:
        self._rows.close()


def _program_of(params: dict[str, Any]) -> str:
    tool = params.get("toolCall")
    raw = tool.get("rawInput") if isinstance(tool, dict) else None
    command = raw.get("command", raw.get("cmd")) if isinstance(raw, dict) else None
    words = command.split() if isinstance(command, str) else []
    name = Path(words[0]).name if words else ""
    return name if _PROGRAM.match(name) else ""
