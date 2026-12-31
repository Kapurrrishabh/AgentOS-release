"""Plans, results and drafts of earlier steps are kept as files. One of them can be gone."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from sqlalchemy.orm import Session

from app.database.models import Artifact, Task, TaskDependency
from app.observability.logger import log_event
from app.services.correction import WORKER_PATCH, newest_patch, requested_correction

GONE = (
    "The result of an earlier step was saved, but its file is gone. Work out from the task and the "
    "files of the project what you need of it."
)


def read_saved(artifact: Artifact | None) -> str | None:
    """The text of a saved result, or ``None`` if there is none that can be read."""
    if artifact is None or not artifact.file_path:
        return None
    try:
        return Path(artifact.file_path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def newest_result(db: Session, task_id: str, kind: str = "worker_result") -> Artifact | None:
    return (
        db.query(Artifact)
        .filter(Artifact.task_id == task_id, Artifact.artifact_type == kind)
        .order_by(Artifact.created_at.desc())
        .first()
    )


def is_lost(artifact: Artifact | None) -> bool:
    return artifact is not None and bool(artifact.file_path) and read_saved(artifact) is None


def lost_for(db: Session, task: Task) -> list[Artifact]:
    """What ``task`` builds on and what cannot be read any more."""
    rows = db.query(TaskDependency.depends_on_task_id).filter_by(task_id=task.id)
    needed = [newest_result(db, key) for (key,) in rows]
    if task.role_required == "maker":  # Whoever writes gets what the first step has found.
        looks = db.query(Task.id).filter(
            Task.parent_task_id == task.parent_task_id, Task.name.like("%:look]%")
        )
        needed += [newest_result(db, key) for (key,) in looks]
    review = str((requested_correction(db, task) or {}).get("review_task_id") or "")
    needed += [newest_result(db, review) if review else None, _draft(db, task)]
    return [row for row in {item.id: item for item in needed if item}.values() if is_lost(row)]


def _draft(db: Session, task: Task) -> Artifact | None:
    """The change of a free model that no senior has looked at yet."""
    draft = newest_patch(db, task)
    return None if draft is None or (draft.metadata_json or {}).get("applied") else draft


def say_what_is_lost(
    db: Session, task: Task, say: Callable[[str], None], told: set[str]
) -> None:
    """Tell the person and the log, once for each. The work goes on without it."""
    from app.services.coding_run_service import plain_step_name  # It reads saved results itself.

    for row in lost_for(db, task):
        if row.id in told:
            continue
        told.add(row.id)
        step = db.get(Task, row.task_id) if row.task_id else None
        name = plain_step_name(step) if step is not None else "an earlier step"
        log_event(
            "saved_result_missing",
            level="ERROR",
            component="recovery",
            fields={"task_id": task.id, "of_task": row.task_id, "path": row.file_path},
        )
        if row.artifact_type == WORKER_PATCH:
            say(f"The draft of a free model for '{name}' is gone, so this work is done again.")
        else:
            say(
                f"The saved result of '{name}' is gone or cannot be read ({row.file_path}). The "
                "next step works without it. To have it made again, plan the request once more: "
                "/plan --new <request>"
            )
