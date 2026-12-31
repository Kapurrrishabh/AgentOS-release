"""What went to which model: every file and text, in which version, whole or in part.

It answers two questions that nobody could answer before: what does this session know already, and
what was sent twice? It only takes notes. If one is missing, a file is sent whole again.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import NamedTuple

from sqlalchemy import case, func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.models import ContextDelivery, Task
from app.memory.markdown_store import sha256_text
from app.memory.snapshots import Snapshots
from app.observability.logger import log_event

WHOLE, PART, CHANGES, DIGEST, NAMED = "whole", "part", "changes", "digest", "named"
LOST = "lost"  # The turn failed. Nobody can say whether it was read.
SENIOR, FREE = "senior", "free"
NEW, SAME_READER, OTHER_READER = "new", "same_reader", "other_reader"
# After one of these a reader knows the whole of that version.
_KNOWS_ALL = (WHOLE, CHANGES)
_FORGOTTEN = "forgotten"


class Item(NamedTuple):
    """One thing in a message. ``whole`` is the text it was taken from."""

    name: str
    sent: int  # Bytes in the message.
    whole: str
    form: str = WHOLE
    kind: str = "file"


class Totals(NamedTuple):
    messages: int = 0
    bytes: int = 0
    files: int = 0  # Bytes of files among them.
    texts: int = 0  # Bytes of other texts, such as the project memory.
    again_same: int = 0  # Bytes that the same session had already.
    again_other: int = 0  # Bytes that another model had been sent before.
    spared: int = 0  # Bytes that were not sent, because the reader had them or needed less.


class Ledger:
    def __init__(self, db: Session, project_id: str) -> None:
        self.db = db
        self.project_id = project_id
        self.snapshots = Snapshots(project_id)

    def note(
        self,
        items: Iterable[Item],
        *,
        message: str | None,
        reader: str,
        reader_kind: str,
        task_id: str | None = None,
        thread: str | None = None,
        request_id: str | None = None,
        arrived: bool = True,
    ) -> None:
        """Write down one message and what it held. Never stops the work it takes notes of.

        Without ``message`` only the items are noted, because somebody else notes the message.
        """
        items = list(items)
        who = {
            "project_id": self.project_id,
            "task_id": task_id,
            "thread": thread,
            "request_id": request_id,
            "reader": reader[:200],
            "reader_kind": reader_kind,
        }
        try:
            had = self._had_before({item.name for item in items}, thread)
            rows = []
            if message is not None:
                size = len(message.encode())
                rows.append(
                    ContextDelivery(
                        **who,
                        kind="message",
                        name="message",
                        content_hash=sha256_text(message),
                        form=WHOLE,
                        bytes=size,
                        full_bytes=size,
                    )
                )
            for item in items:
                # Kept is only what this reader has seen whole. Of a private table it may have
                # been a few rows, and nobody needs the rest again.
                knows = arrived and item.form in _KNOWS_ALL
                needed = item.kind == "file" and reader_kind == SENIOR and knows
                version = self.snapshots.keep(item.whole) if needed else sha256_text(item.whole)
                rows.append(
                    ContextDelivery(
                        **who,
                        kind=item.kind,
                        name=item.name,
                        content_hash=version,
                        form=item.form if arrived else LOST,
                        bytes=item.sent,
                        full_bytes=len(item.whole.encode()),
                        known_before=had.get((item.name, version), NEW),
                    )
                )
                if knows and thread is not None:
                    had[item.name, version] = SAME_READER  # Also twice in one message.
            self.db.add_all(rows)
            self.db.commit()
        except Exception as exc:  # Whatever it is, the work itself is worth more than the note.
            self.db.rollback()
            log_event(
                "delivery_not_noted",
                component="memory",
                level="WARNING",
                fields={"task_id": task_id, "error": type(exc).__name__},
            )

    def _had_before(self, names: set[str], thread: str | None) -> dict[tuple[str, str], str]:
        if not names:
            return {}
        rows = (
            self.db.query(
                ContextDelivery.name, ContextDelivery.content_hash, ContextDelivery.thread
            )
            .filter(
                ContextDelivery.project_id == self.project_id,
                ContextDelivery.name.in_(names),
                ContextDelivery.form.in_(_KNOWS_ALL),
            )
            .distinct()
        )
        had: dict[tuple[str, str], str] = {}
        for name, version, who in rows:
            if thread is not None and who == thread:
                had[name, version] = SAME_READER
            else:
                had.setdefault((name, version), OTHER_READER)
        return had

    def shortened_at(self, thread: str) -> int:
        """The last note from before the provider cut this session down, or 0."""
        found = (
            self.db.query(func.max(ContextDelivery.id))
            .filter_by(project_id=self.project_id, thread=thread, kind=_FORGOTTEN)
            .scalar()
        )
        return int(found or 0)

    def known_to(self, thread: str) -> dict[str, str]:
        """The files that this session knows whole, with their texts as it knows them."""
        shortened = self.shortened_at(thread)
        rows = (
            self.db.query(ContextDelivery.name, ContextDelivery.content_hash)
            .filter(
                ContextDelivery.project_id == self.project_id,
                ContextDelivery.thread == thread,
                ContextDelivery.kind == "file",
                ContextDelivery.form.in_(_KNOWS_ALL),
                ContextDelivery.id > shortened,
            )
            .order_by(ContextDelivery.id)
        )
        newest = {str(name): str(version) for name, version in rows}
        texts = {name: self.snapshots.text(version) for name, version in newest.items()}
        return {name: text for name, text in texts.items() if text is not None}

    def last_told(self, thread: str, name: str) -> str | None:
        """Which version of a text that is no file this session got last."""
        row = (
            self.db.query(ContextDelivery.content_hash)
            .filter_by(project_id=self.project_id, thread=thread, name=name, kind="text")
            .order_by(ContextDelivery.id.desc())
            .first()
        )
        return str(row[0]) if row is not None else None

    def digests_of(self, thread: str) -> set[tuple[str, str]]:
        """Files of which this session got only what they check, with the versions of that time."""
        rows = (
            self.db.query(ContextDelivery.name, ContextDelivery.content_hash)
            .filter_by(project_id=self.project_id, thread=thread, form=DIGEST)
            .filter(ContextDelivery.id > self.shortened_at(thread))
        )
        return {(str(name), str(version)) for name, version in rows}

    def forget(self, thread: str, reader: str) -> None:
        """The provider shortened this session. Nobody can say what it still knows."""
        row = ContextDelivery(
            project_id=self.project_id,
            thread=thread,
            reader=reader[:200],
            reader_kind=SENIOR,
            kind=_FORGOTTEN,
            name="*",
            content_hash="",
            form=NAMED,
        )
        try:
            self.db.add(row)
            self.db.commit()
        except SQLAlchemyError:
            # Then the snapshots go, or a later run would trust what this session has lost.
            self.db.rollback()
            self.snapshots.trim(0)

    def totals(
        self, *, task_ids: Iterable[str] | None = None, since: datetime | None = None
    ) -> dict[str, Totals]:
        """Sums for seniors and for free models."""
        query = self.db.query(
            ContextDelivery.reader_kind,
            ContextDelivery.kind,
            ContextDelivery.known_before,
            ContextDelivery.form,
            func.count(ContextDelivery.id),
            func.sum(ContextDelivery.bytes),
            func.sum(
                case(
                    (
                        ContextDelivery.full_bytes > ContextDelivery.bytes,
                        ContextDelivery.full_bytes - ContextDelivery.bytes,
                    ),
                    else_=0,
                )
            ),
        ).filter(
            ContextDelivery.project_id == self.project_id, ContextDelivery.kind != _FORGOTTEN
        )
        if task_ids is not None:
            query = query.filter(ContextDelivery.task_id.in_(list(task_ids)))
        if since is not None:
            # SQLite keeps no time zone, so both have to be in the same one.
            moment = since.astimezone(UTC) if since.tzinfo is not None else since
            query = query.filter(ContextDelivery.created_at >= moment)
        sums: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        for who, kind, before, form, count, sent, less in query.group_by(
            ContextDelivery.reader_kind,
            ContextDelivery.kind,
            ContextDelivery.known_before,
            ContextDelivery.form,
        ):
            mine = sums[str(who)]
            if kind == "message":
                mine["messages"] += count
                mine["bytes"] += sent or 0
                continue
            mine["files" if kind == "file" else "texts"] += sent or 0
            mine["spared"] += (less or 0) if form in (PART, CHANGES, DIGEST, NAMED) else 0
            if form in (WHOLE, PART) and before != NEW:
                mine["again_same" if before == SAME_READER else "again_other"] += sent or 0
        return {who: Totals(**mine) for who, mine in sums.items()}


_IN_WORDS = {
    WHOLE: "whole",
    PART: "in part",
    CHANGES: "what changed",
    DIGEST: "what it checks",
    NAMED: "only named, known already",
    LOST: "sent, but the turn failed",
}
_KNOWN = {SAME_READER: ", which it had already", OTHER_READER: ", which another model had before"}


def given_to(db: Session, task: Task) -> list[str]:
    """What went to the models that worked on ``task`` and on its parts, for a person to read."""
    parts = [task.id, *(row for (row,) in db.query(Task.id).filter_by(parent_task_id=task.id))]
    return [in_words(row) for row in deliveries(db, parts)]


def deliveries(db: Session, task_ids: Iterable[str]) -> list[ContextDelivery]:
    """Everything that went out for these tasks, in the order in which it did."""
    return (
        db.query(ContextDelivery)
        .filter(ContextDelivery.task_id.in_(list(task_ids)), ContextDelivery.kind != _FORGOTTEN)
        .order_by(ContextDelivery.id)
        .all()
    )


def in_words(row: ContextDelivery) -> str:
    if row.kind == "message":
        return f"{row.created_at:%H:%M:%S} {row.reader}: a message of {size(row.bytes)}"
    repeated = _KNOWN.get(row.known_before, "") if row.form in (WHOLE, PART) else ""
    return f"    {row.name} ({_IN_WORDS[row.form]}, {size(row.bytes)}{repeated})"


def size(count: int) -> str:
    return f"{count} bytes" if count < 1000 else f"{count / 1000:.1f} KB"
