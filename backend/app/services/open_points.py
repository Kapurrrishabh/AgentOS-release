"""What a senior has called unfinished in a change that is there."""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.database.models import TaskCheckpoint

UNFINISHED = "unfinished"
TAKES_IN = "takes_in_data"


def nobody_else_read(db: Session, task_id: str) -> str | None:
    """That a change takes in data from outside, and no second agent has read it.

    If somebody has read the three lines of a later correction, the rest is still unread.
    """
    rows = (
        db.query(TaskCheckpoint.payload_json)
        .filter_by(task_id=task_id, checkpoint_type=TAKES_IN)
        .order_by(TaskCheckpoint.created_at.desc())
    )
    unread = (facts for (facts,) in rows if facts and not facts.get("read_by"))
    return next((str(facts.get("why") or "") for facts in unread), None)


def open_points(db: Session, task_id: str) -> tuple[str, list[str]]:
    """Who said it last, and what is open. The newest turn of a senior counts."""
    row = (
        db.query(TaskCheckpoint)
        .filter_by(task_id=task_id, checkpoint_type=UNFINISHED)
        .order_by(TaskCheckpoint.created_at.desc())
        .first()
    )
    facts = (row.payload_json or {}) if row is not None else {}
    return str(facts.get("by") or ""), [str(point) for point in facts.get("points") or []]
