"""How many requests of the day the strong free models have left, and which of them answer now.

Google gives each of them 20 a day, and says so only when it refuses the 21st. So AgentOS counts.
On 28 December 2026, in 20 real tasks, two of six used up their day without a single answer, and
the best one was used up by small tasks when the large ones came: three of the last four were lost.

The count is a guess that is too kind: whoever uses the same key elsewhere is not seen here. What a
provider says itself always counts more.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database.models import RateLimitEvent, WorkerRun
from app.inference.free_models import DOES_IT_ALONE
from app.inference.limit_times import day_began, until_the_next_day
from app.inference.rate_limiter import ODD, UPSTREAM

# Requests a day, until a refusal has named another number. OpenRouter counts all its free models
# together, Google each one by itself.
_A_DAY = {"gemini": 20, "openrouter": 50}
_TOGETHER = frozenset({"openrouter"})
LOOK_BACK = timedelta(hours=3)  # An overload of this morning says nothing about the evening.
IN_VAIN = 2  # So many tries without an answer, and another model is asked first.
# For small tasks others go before the best one, whose requests the large ones need.
SMALL_FIRST = (
    "gemini:gemini-3.6-flash", "gemini:gemini-4-helium", "gemini:gemini-3.8-flash",
    "gemini:gemini-3.7-flash", "gemini:gemini-4-hydrogen", "gemini:gemini-3.5-flash",
)  # fmt: skip
SMALL_TASK = 15_000  # Bytes of the request and of all files: about 4,000 tokens.
SMALL_WISH = 4_000  # Bytes. A long request for an empty folder is a large task.
NEEDS = {True: 2, False: 4}  # Requests that a task takes if something goes wrong. True: small.


def _parts(name: str) -> tuple[str, str]:
    provider, _, model = name.partition(":")
    return provider, model


def tries_in_vain(db: Session, provider: str, model: str, *, now: datetime | None = None) -> int:
    """How often it was asked in a row lately and gave no answer: too busy, or silent.

    From what is kept about pauses, so that a request that the provider will not do, or a wrong
    key, does not count. Those say nothing about the next one.
    """
    since = (now or datetime.now(UTC)) - LOOK_BACK
    answered = (
        db.query(func.max(WorkerRun.completed_at))
        .filter(
            WorkerRun.provider_type == provider,
            WorkerRun.model_id == model,
            WorkerRun.execution_status == "completed",
        )
        .scalar()
    )
    if answered is not None:
        since = max(since, answered.replace(tzinfo=answered.tzinfo or UTC))
    return (
        db.query(RateLimitEvent.id)
        .filter(
            RateLimitEvent.provider_type == provider,
            RateLimitEvent.model_id == model,
            RateLimitEvent.limit_type.in_(("overloaded", ODD, UPSTREAM)),
            RateLimitEvent.observed_at > since,
        )
        .count()
    )


def in_order(db: Session, names: Iterable[str], *, small: bool = False) -> list[str]:
    """Who is asked first. Nobody is left out: the last one may be the only one that works."""
    line = SMALL_FIRST if small else DOES_IT_ALONE
    place = {name: number for number, name in enumerate(line)}

    def key(name: str) -> tuple[bool, int, int]:
        tries = tries_in_vain(db, *_parts(name))
        done = _refused_today(db, *_parts(name), None)  # Its pause can be shorter than the day.
        return done, tries if tries >= IN_VAIN else 0, place.get(name, len(place))

    return sorted(names, key=key)


def _limit_of(db: Session, provider: str, model: str) -> int | None:
    """What the newest refusal named, or what is known about this provider."""
    rows = (
        db.query(RateLimitEvent.snapshot_json)
        .filter(
            RateLimitEvent.provider_type == provider,
            RateLimitEvent.model_id == model,
            RateLimitEvent.limit_type == "today",
        )
        .order_by(RateLimitEvent.observed_at.desc())
        .limit(1)
    )
    for (said,) in rows:
        most = (said or {}).get("rpd_limit")
        if isinstance(most, int) and most > 0:
            return most
    return _A_DAY.get(provider)


@dataclass(frozen=True)
class Left:
    """What is left of the day of one model."""

    name: str
    left: int
    most: int

    def text(self) -> str:
        return f"{self.name.partition(':')[2]} {self.left} of {self.most}"


def _refused_today(db: Session, provider: str, model: str, now: datetime | None) -> bool:
    """Whether the provider itself has said that the day of this model is used up."""
    if (began := day_began(provider, now)) is None:
        return False
    said = db.query(RateLimitEvent.id).filter(
        RateLimitEvent.provider_type == provider,
        RateLimitEvent.model_id == model,
        RateLimitEvent.limit_type == "today",
        RateLimitEvent.observed_at >= began,
    )
    return said.first() is not None


def left_today(db: Session, name: str, *, now: datetime | None = None) -> Left | None:
    """``None`` if nobody knows how many it has in a day."""
    provider, model = _parts(name)
    began = day_began(provider, now)
    most = _limit_of(db, provider, model)
    if most is None or began is None:
        return None
    if _refused_today(db, provider, model, now):
        return Left(name, 0, most)
    asked = db.query(WorkerRun.id).filter(
        WorkerRun.provider_type == provider, WorkerRun.created_at >= began
    )
    asked = (
        asked.filter(WorkerRun.model_id.like("%:free"))
        if provider in _TOGETHER
        else asked.filter(WorkerRun.model_id == model)
    )
    return Left(name, max(0, most - asked.count()), most)


def told_before_the_start(
    db: Session, names: Iterable[str], *, small: bool = False, now: datetime | None = None
) -> tuple[str, str | None]:
    """What is left for today, and a warning if that may not be enough for this task."""
    names = list(names)
    known = [left for name in names if (left := left_today(db, name, now=now)) is not None]
    if not known:
        return "", None
    line = (
        "Free requests left today, as far as AgentOS can count them: "
        f"{', '.join(item.text() for item in known)}."
    )
    if len(known) < len(names):
        return line, None  # Nobody knows how many the others have.
    needs = NEEDS[small]
    here = now or datetime.now(UTC)
    provider = known[0].name.partition(":")[0]
    renewed = (here + timedelta(seconds=until_the_next_day(provider, here))).astimezone()
    new = f"New ones come at {renewed:%H:%M}."
    if (total := _together(known)) < needs:
        return line, (
            f"Only about {total} free request{'' if total == 1 else 's'} left today, and a task "
            f"like this can take {needs}. It may not be finished without a senior. {new}"
        )
    silent = [item for item in known if tries_in_vain(db, *_parts(item.name)) >= IN_VAIN]
    if _together(item for item in known if item not in silent) < needs:
        busy = [item.name.partition(":")[2] for item in silent if item.left]
        gone = [item for item in known if not item.left]
        return line, (
            f"{', '.join(busy)} did not answer lately"
            + (f", and {len(gone)} of {len(known)} models are used up. {new}" if gone else ".")
            + " It can take long, or not be finished without a senior."
        )
    return line, None


def _together(items: Iterable[Left]) -> int:
    """All that is left. A provider that has one limit for all its models counts once."""
    left = {
        provider if (provider := item.name.partition(":")[0]) in _TOGETHER else item.name: item.left
        for item in items
    }
    return sum(left.values())


def is_small(wish: str, size_of_files: int) -> bool:
    asked = len(wish.encode())
    return asked <= SMALL_WISH and asked + size_of_files <= SMALL_TASK
