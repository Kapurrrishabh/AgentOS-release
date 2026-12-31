"""Whether the person has let a senior work on a request. Its credit is theirs, and there is little.

The ladder has always asked. Everywhere else a senior began by itself, because the rule was one
senior alone. The owner's order of 27 December 2026 says: a senior only after an explicit yes.
It is asked in the window, and held where every run of an agent begins (``CodingRunService.run``).

A yes counts for the agent that was named in the question. Else a yes for Antigravity, whose quota
was used up, began Copilot.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.photo_notes import top_of
from app.database.models import AuditLog, Provider, ProviderTurn, Task, TaskCheckpoint
from app.database.models import Session as SessionRow

FOR_A_SENIOR = "ladder_senior"  # The person has let a senior do this request.
ANY = "any of your agents"  # The question said so: whichever of them has room.
NO_YES = (
    "A senior uses up credit of your account, so it waits for your yes. To give it, name the "
    "senior"
)


def request_of(db: Session, task: Task) -> str:
    return top_of(db, task).id


def _answers(db: Session, task: Task) -> dict[str, TaskCheckpoint]:
    """The newest answer for each agent. One that names nobody counts for all of them."""
    rows = (
        db.query(TaskCheckpoint)
        .filter_by(task_id=request_of(db, task), checkpoint_type=FOR_A_SENIOR)
        .order_by(TaskCheckpoint.created_at, TaskCheckpoint.id)
    )
    return {str((row.payload_json or {}).get("who") or ANY): row for row in rows}


def left_to_senior(db: Session, task: Task, who: str | None = None) -> bool:
    """One yes counts for the whole request, with its reviews and corrections.

    ``who`` asks about one agent. Without it: whether any senior may work on the request at all.
    """
    answers = _answers(db, task).items()
    given = {name for name, row in answers if (row.payload_json or {}).get("yes")}
    return bool(given) if who is None else bool(given & {who.lower(), ANY})


def leave_to_senior(
    db: Session, task: Task, who: str = ANY, yes: bool = True, *, how: str = "asked at the terminal"
) -> bool:
    """Keep the answer. Returns whether it is new. ``yes=False`` takes it back."""
    who = who if who == ANY else who.lower()
    if yes and left_to_senior(db, task, who):
        return False
    root = request_of(db, task)
    db.add(TaskCheckpoint(
        task_id=root, checkpoint_type=FOR_A_SENIOR, payload_json={"yes": yes, "who": who}
    ))  # fmt: skip
    db.add(
        AuditLog(
            actor_type="human_cli", action="senior_allowed", resource_type="task",
            resource_id=root, result="allowed" if yes else "taken back",
            metadata_json={"how": how, "who": who},
        )
    )  # fmt: skip
    db.commit()
    return True


def take_back_unused(db: Session, task: Task, names: Iterable[str]) -> None:
    """A senior that did not even begin after the yes is asked about anew."""
    answers = _answers(db, task)
    for who in names:
        row = answers.get(who if who == ANY else who.lower())
        if row is None or not (row.payload_json or {}).get("yes"):
            continue
        began = (
            db.query(ProviderTurn.id)
            .join(SessionRow, ProviderTurn.session_id == SessionRow.id)
            .join(Provider, SessionRow.provider_id == Provider.id)
            .filter(SessionRow.task_id == task.id, ProviderTurn.started_at >= row.created_at)
        )
        if who != ANY:
            began = began.filter(Provider.provider_type == who.lower())
        if began.first() is None:
            leave_to_senior(db, task, who, yes=False)


def waits_for_a_yes(db: Session, task: Task, who: str) -> bool:
    """Whether this account of the person may not work on this request yet."""
    return get_settings().ask_before_senior and not left_to_senior(db, task, who)
