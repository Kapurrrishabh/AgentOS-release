"""Checks that the person lets run outside of the sandbox, one by one and for one project.

Some test suites cannot work closed in. The only other way was to switch the sandbox off for all
checks of all projects. The list lies in the app data: neither the project nor an agent can add to
it. It names whole commands, so a command that changes is closed in again.
"""

from __future__ import annotations

import hashlib
import shlex
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database.models import AuditLog, IntegrationProposal, Project
from app.security.git import run_git
from app.security.private_json import ControlError, ProjectList, UnreadableError


class OpenCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    argv: list[str] = Field(min_length=1, max_length=200)
    added_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class OpenChecks:
    def __init__(self, db: Session, project_id: str) -> None:
        self.db, self.project_id = db, project_id
        self._kept = ProjectList(
            project_id, "open_checks.json", "checks", OpenCheck, "The checks outside of the sandbox"
        )

    def has(self, argv: Sequence[str]) -> bool:
        """If nobody can read the list, no check is on it."""
        try:
            return any(item.argv == list(argv) for item in self._kept.read())
        except UnreadableError:
            return False

    def change(self, argv: Sequence[str], *, outside: bool) -> None:
        """Whoever calls this with ``outside`` has asked the person."""
        words = list(argv)

        def now(checks: list[OpenCheck]) -> list[OpenCheck]:
            rest = [item for item in checks if item.argv != words]
            if len(rest) >= 50:
                raise ControlError("That are too many checks outside of the sandbox.")
            return [*rest, OpenCheck(argv=words)] if outside else rest

        self._kept.change(now, note=lambda: self._note(shlex.join(words), outside))

    def _note(self, command: str, outside: bool) -> None:
        self.db.add(
            AuditLog(
                actor_type="user", actor_id=None, action="check_sandbox", resource_type="check",
                resource_id=self.project_id, result="outside" if outside else "inside",
                metadata_json={"project_id": self.project_id, "command": command[:500]},
            )
        )  # fmt: skip
        self.db.commit()


def may_run_open(
    db: Session, proposal_id: str | None, root: Path, argv: Sequence[str]
) -> bool:
    """Whether the person lets exactly this command of this project out of the sandbox."""
    if proposal_id is not None:
        found = db.query(IntegrationProposal.project_id).filter_by(id=proposal_id).first()
    else:
        found = db.query(Project.id).filter_by(root_path=str(root)).first()
    return found is not None and OpenChecks(db, found[0]).has(argv)


def state_of(root: Path) -> str:
    """What stands in this copy, without what Git ignores. An agent changes it with every line."""
    head = run_git(root, "rev-parse", "HEAD", check=False).stdout.strip()
    whole = hashlib.sha256(head.encode())
    whole.update(run_git(root, "diff", "--binary", "HEAD", "--", check=False).stdout.encode())
    new = run_git(root, "ls-files", "--others", "--exclude-standard", "-z", check=False).stdout
    for name in sorted(filter(None, new.split("\0"))):
        file = root / name
        if "__pycache__" in name or file.is_symlink() or not file.is_file():
            continue
        whole.update(f"{name}\0{hashlib.sha256(file.read_bytes()).hexdigest()}\0".encode())
    return whole.hexdigest()[:24]
