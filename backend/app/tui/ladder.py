"""The ladder at the terminal: who goes first, and what the person decides if that did not do.

A strong free model tries the whole task first, for no senior credit. Nothing costs credit after
that without a yes: the person sees why it did not work, and what a senior would cost.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.photo_notes import top_of
from app.core.switched_off import is_off
from app.database.models import (
    Project,
    Provider,
    ProviderTurn,
    Task,
)
from app.database.models import Session as SessionRow
from app.inference.free_models import is_api_senior
from app.inference.requests_left import in_order, is_small, left_today
from app.orchestration.contract import contract_of
from app.orchestration.outcome import is_media
from app.routing.evidence import Strategy
from app.routing.senior_pool import SeniorPool
from app.routing.strategy import DOES_IT_ALONE, choice_of, strategy_of, strong_free_models
from app.security.data_policy import DataClass, class_of_project, may_get, trust_of_agent
from app.security.private_work import (
    WHY,
    may_go_out,
    reasons_that_stay,
    was_left_to_seniors,
    why_with_seniors,
)
from app.services.coding_run_service import is_read_only_task, sent_before
from app.services.earlier import wish_of
from app.services.private_files import never_for_free
from app.services.senior_yes import left_to_senior
from app.services.surroundings import project_files
from app.services.whole_task import MOST_FILE_BYTES

AGAIN, LATER, SENIOR, STOP = "again", "later", "senior", "stop"
# Longer than that nobody sits and waits. A used-up day ends the next day.
WORTH_WAITING = timedelta(minutes=30)


def senior_needs_a_yes(db: Session, task: Task) -> bool:
    """Whether the person has set the ladder and has not yet let a senior work on this request.

    It holds for every step: also one that only reads, and what is never for a free model.
    """
    return is_on_the_ladder(db, task) and not left_to_senior(db, task)


def on_first_step(db: Session, task: Task) -> bool:
    """Whether a strong free model comes first here. Never for access or secrets."""
    if is_read_only_task(task) or strategy_of(db, task) is not Strategy.LADDER:
        return False
    if contract_of(task).risk == "high" or left_to_senior(db, task) or _kept_from_free(db, task):
        return False
    last = (
        db.query(Provider.provider_type)
        .join(SessionRow, SessionRow.provider_id == Provider.id)
        .join(ProviderTurn, ProviderTurn.session_id == SessionRow.id)
        .filter(SessionRow.task_id == task.id, ProviderTurn.status == "completed")
        .order_by(ProviderTurn.started_at.desc())
        .first()
    )
    # A free model corrects its own work, not that of a senior whom the person has named.
    return last is None or is_api_senior(last[0])


def is_on_the_ladder(db: Session, task: Task) -> bool:
    """Whether this request goes the way of the ladder, whatever this window is set to."""
    choice = choice_of(db, task)
    return choice is not None and choice.on_the_ladder


def _kept_from_free(db: Session, task: Task) -> bool:
    """Whether the person left the request to a senior after it was planned, or sent the change
    back for a reason that no free model may read."""
    kept = was_left_to_seniors(db, top_of(db, task)) or bool(
        reasons_that_stay(db, task, last_only=True)
    )
    return kept and not any(
        may_go_out(db, task, name, senior=True) for name in strong_free_models(db)
    )


def why_not_free(db: Session, task: Task) -> str:
    """Why a step of the ladder is not for the strong free model."""
    if contract_of(task).risk == "high" or strategy_of(db, task) is Strategy.SENIOR:
        return WHY
    if _kept_from_free(db, task):
        if not reasons_that_stay(db, task, last_only=True):
            why = why_with_seniors(db, top_of(db, task))
            return f"{why} To let one do it anyway, name it: /run <model>"
        why = f"You sent the change back with words that sound like it. {WHY}"
        reasons = reasons_that_stay(db, task, last_only=True)
        if any(never_for_free(db, task, reason) for reason, _at in reasons):
            return why  # Such words are kept back in other places as well, whatever is answered.
        return f"{why} To let one do it anyway, name it: /run <model>"
    return "No free model has done this step."


def short_request(wish: str, root: Path) -> bool:
    """Whether a request and the files that go with it are short. Then others go first."""
    size = 0
    try:
        for name in project_files(root):
            bytes_ = 0 if is_media(name) else (root / name).lstat().st_size
            size += bytes_ if bytes_ <= MOST_FILE_BYTES else 0  # A larger one is only named.
            if not is_small(wish, size):
                return False
    except OSError:
        return False  # Then the best one goes first, as before.
    return is_small(wish, size)


def small_task(db: Session, task: Task) -> bool:
    project = db.get(Project, task.project_id)
    if project is None:
        return False
    return short_request(wish_of(top_of(db, task)), Path(project.root_path))


def first_in_line(
    db: Session, capable: list[str], project_id: str, *, small: bool = False
) -> tuple[str | None, str]:
    """The strong free model for the first step, or why none can work now."""
    allowed = in_order(db, strong_free_models(db), small=small)
    if not allowed:
        name = DOES_IT_ALONE[0]
        return None, (
            f"No free model that can do a whole task alone is allowed yet. For {name}: "
            f"/allow {name.replace(':', ' ')} --senior"
        )
    why = []
    for name in allowed:
        until = SeniorPool(db).unavailable_until(name)
        if sent_before(db, project_id, name) is False:
            why.append(f"You did not want {name} to get files of this project (/run {name} asks "
                       "you again)")  # fmt: skip
        elif (kept := class_of_project(project_id)) is not DataClass.PUBLIC and name not in capable:
            why.append(f"{name} may not read this project, which is {kept.value}")
        elif is_off(db, name) or name not in capable:
            why.append(f"{name} may not be used now")
        elif until is not None:
            why.append(f"{name} can work again at {until.astimezone():%d %b %H:%M}")
        else:
            return name, ""
    return None, f"{'; '.join(why)}."


def free_again_at(
    db: Session, task: Task, *, without: Collection[str] = ()
) -> datetime | None:
    """When the first strong free model can be asked again, if that is soon.

    ``None`` as well if the work is not for one: waiting would change nothing about that.
    ``without``: who did not want to do this request. Asked again, it would say the same.
    """
    if not on_first_step(db, task):
        return None
    pool, now = SeniorPool(db), datetime.now(UTC)
    # Whoever may not read this will not be allowed to in a minute either. One that does not rest
    # any more can be asked now: the second was silent for 90 seconds, and nobody looked back.
    times = [
        pool.unavailable_until(name) or now
        for name in strong_free_models(db)
        if name not in without
        and not is_off(db, name) and sent_before(db, task.project_id, name) is not False
        and may_get(db, task.id, trust_of_agent(name), name, senior=True).allowed
    ]
    return min((at for at in times if at - now <= WORTH_WAITING), default=None)


def tries_left(db: Session, name: str) -> str:
    """How much one more try of this model takes from its day, in words."""
    left = left_today(db, name)
    return f"about {left.left} of {left.most} requests left today" if left else "free"


def price_of_senior(db: Session, task: Task) -> str:
    """What a senior would probably cost for this, as the person is told before they decide."""
    choice = choice_of(db, task)
    if choice is None:
        return "of its credit"
    it = choice.of(Strategy.SENIOR)

    def plain(units: int) -> int:
        step = 10 ** max(0, len(str(units)) - 2)
        return round(units / step) * step

    return (
        f"about {plain(it.low):,} to {plain(it.high):,} units of its credit "
        f"({it.share_of_month:.1f}% of a month of Codex)"
    )
