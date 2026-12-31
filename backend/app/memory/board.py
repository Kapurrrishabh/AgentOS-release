"""Working memory: what was found out while the work goes on, for whoever works there next.

A finding is tied to the versions of the files it speaks of. As soon as one of them changes, it is
not given out any more: outdated facts mislead more than missing ones. AgentOS writes it, from
checks, notes and failed attempts. What a free model says of itself stays a claim until a check
confirms it.

A finding is data. It releases no file and grants nothing.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.models import Finding, new_uuid
from app.memory.markdown_store import sha256_text
from app.observability.logger import log_event
from app.security.redaction import SecretRedactor

ATTEMPT, FACT, QUESTION, CONFLICT = "attempt", "fact", "question", "conflict"
CLAIMED, VERIFIED = "CLAIMED", "VERIFIED"
REFUTED, SUPERSEDED = "REFUTED", "SUPERSEDED"
PERSON, CHECK, SENIOR, FREE_MODEL = "person", "check", "senior", "free_model"
# The channel decides how far something is trusted, not how sure it sounds.
_TRUST = (PERSON, CHECK, SENIOR, FREE_MODEL)
DAYS = 14
LONGEST = 500  # Characters of one finding.
ABSENT = "absent"  # The version of a file that is not there.

_TOLD_AS = {
    ATTEMPT: "Tried, and it did not work",
    FACT: "Known",
    QUESTION: "Open question",
    CONFLICT: "Contradiction",
}


def versions(root: Path, names: Iterable[str]) -> dict[str, str]:
    """The hash of each file as it is now. A link, which could lead anywhere, counts as absent."""
    found = {}
    for name in names:
        path = root / name
        try:
            plain = path.is_file() and not path.is_symlink()
            # As text, like everything that models see: Windows line ends are no other version.
            said = path.read_text(encoding="utf-8", errors="replace") if plain else ""
            found[name] = sha256_text(said) if plain else ABSENT
        except OSError:
            found[name] = ABSENT
    return found


def keep(
    db: Session, project_id: str, kind: str, text: str, files: dict[str, str], **about: Any
) -> None:
    """``Board.add`` for the middle of other work, which a locked database must not end."""
    try:
        Board(db, project_id).add(kind, text, files, **about)
    except SQLAlchemyError as exc:
        db.rollback()
        log_event(
            "finding_not_kept",
            component="memory",
            level="WARNING",
            fields={"project_id": project_id, "error": type(exc).__name__},
        )


class Board:
    def __init__(self, db: Session, project_id: str) -> None:
        self.db = db
        self.project_id = project_id

    def add(
        self,
        kind: str,
        text: str,
        files: dict[str, str],
        *,
        source: str,
        author: str,
        task_id: str | None = None,
        evidence: str = "",
        verified: bool = False,
    ) -> str:
        """Keep a finding, and return its id. The same one again becomes its next version.

        About the same versions of the files, a less trusted voice changes nothing, and what was
        refuted stays so.
        """
        clean = SecretRedactor().redact_text
        said = " ".join(clean(text).split())
        same = "\0".join([kind, said.casefold(), *sorted(files)])
        key = hashlib.sha256(same.encode()).hexdigest()
        now = datetime.now(UTC)
        new: dict[str, Any] = {
            "task_id": task_id,
            "text": said[:LONGEST],
            "files_json": files,
            "state": VERIFIED if verified and source != FREE_MODEL else CLAIMED,
            "source": source,
            "author": author[:200],
            "evidence": clean(evidence)[:1000],
            "superseded_by": None,
            "updated_at": now,
            "expires_at": now + timedelta(days=DAYS),
        }
        first = insert(Finding).values(
            id=new_uuid(), project_id=self.project_id, kind=kind, finding_key=key, version=1,
            created_at=now, **new,
        )  # fmt: skip
        fresh = first.on_conflict_do_nothing(index_elements=["project_id", "finding_key"])
        saved = self.db.execute(fresh.returning(Finding.id)).scalar_one_or_none()
        while saved is None:
            self.db.commit()  # Then the next look sees what other windows have written.
            same_one = {"project_id": self.project_id, "finding_key": key}
            row = self.db.query(Finding).filter_by(**same_one).one()
            self.db.refresh(row)
            kept = row.files_json == files and (
                row.state == REFUTED
                or _TRUST.index(row.source) < _TRUST.index(source)
                or (row.state == VERIFIED and new["state"] == CLAIMED)
            )
            if kept or self._write(row.id, row.version, new):
                saved = row.id
        self.db.commit()
        return str(saved)

    def _write(self, finding_id: str, version: int, new: dict[str, Any]) -> bool:
        """Only if nobody has written it since ``version``."""
        done = self.db.execute(
            update(Finding)
            .where(
                Finding.id == finding_id,
                Finding.project_id == self.project_id,
                Finding.version == version,
            )
            .values(version=version + 1, **new)
        )
        self.db.commit()
        return isinstance(done, CursorResult) and done.rowcount == 1

    def settle(self, finding_id: str, version: int, state: str, evidence: str) -> bool:
        """Confirm, refute or replace it. ``False`` if somebody else has changed it meanwhile."""
        assert state in (VERIFIED, REFUTED, SUPERSEDED)
        said = SecretRedactor().redact_text(evidence)[:1000]
        now = datetime.now(UTC)
        return self._write(finding_id, version, {"state": state, "evidence": said,
                                                 "updated_at": now})  # fmt: skip

    def for_versions(self, files: dict[str, str], *, kinds: tuple[str, ...]) -> list[Finding]:
        """What was found about exactly these texts, wherever they lie."""
        return [row for row in self._open(files, kinds) if row.files_json == files]

    def _open(self, names: Iterable[str], kinds: tuple[str, ...]) -> list[Finding]:
        """What is neither refuted nor over, about any of these files, the newest first."""
        file = func.json_each(Finding.files_json).table_valued("key")
        return (
            self.db.query(Finding)
            .filter(
                Finding.project_id == self.project_id,
                Finding.kind.in_(kinds),
                Finding.state.in_((CLAIMED, VERIFIED)),
                Finding.expires_at > datetime.now(UTC),
                # Here, not afterwards: 200 newer ones about other files hid the one that counts.
                select(1).select_from(file).where(file.c.key.in_(list(names))).exists(),
            )
            .order_by(Finding.updated_at.desc())
            .limit(500)
            .all()
        )

    def about(
        self,
        root: Path,
        names: Iterable[str],
        *,
        kinds: tuple[str, ...] = (ATTEMPT, FACT, QUESTION, CONFLICT),
        stays: Callable[[str], bool] | None = None,
        most: int = 6,
    ) -> list[Finding]:
        """What still holds for these files as they are now, the most trusted and newest first.

        ``stays`` names files that this reader may not see. It does not hear of them either.
        """
        rows = [
            row
            for row in self._open(set(names), kinds)
            if stays is None or not any(stays(name) for name in row.files_json)
        ]
        now = versions(root, {name for row in rows for name in row.files_json})
        valid = [r for r in rows if all(now[name] == was for name, was in r.files_json.items())]
        valid.sort(key=lambda row: (row.state != VERIFIED, _TRUST.index(row.source)))
        return valid[:most]


def as_lines(findings: list[Finding]) -> str:
    """The findings for a model, one on each line, with how far they can be trusted."""
    return "\n".join(
        f"- {_TOLD_AS[row.kind]} ({', '.join(sorted(row.files_json))}): {row.text}"
        + ("" if row.state == VERIFIED else " [not checked]")
        for row in findings
    )
