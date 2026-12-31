"""Decisions of a project: which hold now, what replaced them, and who accepted them.

Nothing is erased. A decision ends because a person replaces or withdraws it, because its time is
over, or because the person has taken its lines out of the file. Until 26 December an accepted
decision went to every worker for ever, also next to a newer one that said the opposite.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.database.models import AuditLog, MemoryProposal, Project
from app.memory.markdown_store import MarkdownMemoryStore
from app.security.typed_secrets import without_typed_secrets

_WORDS = re.compile(r"[^\W\d_]{4,}|[\w./-]+\.\w{1,5}")
# Words that nearly every rule has say nothing about its subject.
_EVERYWHERE = frozenset(
    "always never must shall should have with that this from them they only when where which will "
    "their there every each into than then also more most other after before because".split()
)


class Held(NamedTuple):
    """A decision that holds, in the words that stand in the file now."""

    row: MemoryProposal
    text: str


def current(db: Session, project: Project) -> list[Held]:
    """What was accepted and still holds, the newest first."""
    rows = (
        db.query(MemoryProposal)
        .filter(
            MemoryProposal.project_id == project.id,
            MemoryProposal.status == "merged",
            MemoryProposal.superseded_by.is_(None),
            or_(
                MemoryProposal.valid_until.is_(None),
                MemoryProposal.valid_until > datetime.now(UTC),
            ),
        )
        .order_by(MemoryProposal.resolved_at.desc())
        .limit(100)
        .all()
    )
    files: dict[str, str | None] = {}
    for row in rows:
        if row.target_file not in files:
            files[row.target_file] = _file(project, row.target_file)
    held = [(row, _as_written(row.proposed_content, files[row.target_file])) for row in rows]
    return [Held(row, text) for row, text in held if text is not None]


def _file(project: Project, name: str) -> str | None:
    """The file as the person left it, or ``None`` if it is lost. That is no decision of anybody."""
    if not Path(project.root_path).is_dir():
        return None
    store = MarkdownMemoryStore(project.root_path, project_id=project.id)
    try:
        text, digest = store.read_with_hash(name)
    except (OSError, ValueError, PermissionError):
        return None
    return text if digest is not None and text.strip() else None


def _as_written(said: str, file: str | None) -> str | None:
    """The decision in the words of the file, or ``None`` if a person has taken it out.

    A person who puts a word in bold or corrects a slip has not ended it. Their words count then.
    """
    if file is None or _letters(said) in _letters(file):
        return said
    mine = _words(said)
    best, share = "", 0.0
    for passage in re.split(r"\n\s*\n|\n(?=\s*[-*+] )", file):
        shared = mine & _words(passage)
        if mine and len(shared) / len(mine) > share:
            best, share = passage, len(shared) / len(mine)
    return " ".join(best.split()).lstrip("-*+> ") if share >= 0.7 else None


def _letters(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.casefold())


def _words(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", text.casefold()))


def _subject(text: str) -> set[str]:
    return {word.lower() for word in _WORDS.findall(text)} - _EVERYWHERE


def about_the_same(
    db: Session, project: Project, text: str, *, but: str | None = None
) -> list[MemoryProposal]:
    """Decisions that a new one may contradict. A person says whether it takes their place."""
    mine = _subject(text)
    found = []
    for row, said in current(db, project):
        theirs = _subject(said)
        shared = mine & theirs
        if row.id != but and len(shared) >= 2 and len(shared) >= 0.5 * min(len(mine), len(theirs)):
            found.append(row)
    return found


def replace(db: Session, old: MemoryProposal, new: MemoryProposal) -> None:
    """``new`` takes the place of ``old``. Both stay on record."""
    if old.project_id != new.project_id:
        raise ValueError("A decision of another project cannot be replaced.")
    refuse_old(db, old, new)
    old.superseded_by = new.id
    _record(db, old, "decision_replaced", {"by": new.id})


def refuse_old(db: Session, old: MemoryProposal, new: MemoryProposal) -> None:
    """Else two decisions would hold side by side, and nobody would have said so."""
    if old.id == new.id:
        raise ValueError("A decision cannot replace itself.")
    if old.superseded_by is not None:
        raise ValueError(
            f"That one was replaced already, by {old.superseded_by[:8]}. Name that one instead."
        )
    if old.valid_until is not None and old.valid_until.replace(tzinfo=UTC) <= datetime.now(UTC):
        raise ValueError("That one was withdrawn already, so there is nothing to replace.")


def withdraw(db: Session, row: MemoryProposal, reason: str) -> None:
    reason = without_typed_secrets(reason)[0]
    row.valid_until, row.rejection_reason = datetime.now(UTC), reason[:1000] or None
    _record(db, row, "decision_withdrawn", {"reason": reason[:300]})


def reject(db: Session, row: MemoryProposal, reason: str) -> None:
    """Refuse a proposal that nobody has accepted yet."""
    reason = without_typed_secrets(reason)[0]
    if row.status not in {"pending", "conflict"}:
        raise ValueError(f"It is {row.status} already.")
    row.status, row.resolved_at = "rejected", datetime.now(UTC)
    row.rejection_reason = reason[:1000] or None
    _record(db, row, "memory_proposal_rejected", {"reason": reason[:300]})


def _record(db: Session, row: MemoryProposal, action: str, facts: dict[str, object]) -> None:
    db.add(
        AuditLog(
            actor_type="user",
            action=action,
            resource_type="memory_proposal",
            resource_id=row.id,
            result="done",
            metadata_json=facts,
        )
    )
    db.commit()


def as_line(held: Held, most: int = 400) -> str:
    """One decision for a model: since when, and through whom."""
    row, text = held
    day = f"{row.resolved_at:%Y-%m-%d}" if row.resolved_at is not None else "no date"
    by = f", from {row.author}" if row.author and row.author != "person" else ""
    return f"- [{day}{by}] {' '.join(text.split())[:most]}"
