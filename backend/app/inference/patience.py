"""Whether it is quicker to wait a moment for a fast free model than to ask a slow one now.

Groq answers in two seconds and rests after a few requests until the minute is over. The next one in
the list then wrote for a minute, and half of these answers came too late for whoever waited.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.models import ModelUsageSnapshot, WorkerRun

LONGEST_WAIT = 25.0  # Seconds. Limits by the minute end within that in most cases.
LONG_ANSWER = 1_000  # Tokens. A short one is there in a moment from anybody.
SLOW = 20.0  # Seconds. Below that nobody needs to wait for a quicker one.
_COOLDOWN = "cooldown_until:"
# Medians of long answers on 26 December 2026. Only until this Mac has seen three of its own.
_AT_FIRST = {"cloudflare": 57.0, "gemini": 8.0, "groq": 3.0}


def usual_seconds(db: Session, provider: str, model: str) -> float | None:
    """How long its last answers of some length took. ``None`` if nobody knows."""
    rows = (
        db.query(WorkerRun.duration_seconds)
        .filter(
            WorkerRun.provider_type == provider,
            WorkerRun.model_id == model,
            WorkerRun.execution_status == "completed",
            WorkerRun.completion_tokens >= 200,
        )
        .order_by(WorkerRun.created_at.desc())
        .limit(12)
    )
    found = [float(seconds) for (seconds,) in rows if seconds]
    return statistics.median(found) if len(found) >= 3 else _AT_FIRST.get(provider)


# The first sign of life of a model that thinks. The limit is learned from its own answers. Until
# then it is a minute, as the release gate wants it: 54 of 56 answers had begun by then, the others
# after 62 and 69 seconds. A model that always needs longer is given up each time, and nothing is
# learned from that. For such a one the person sets AGENTOS_FIRST_SIGN_SECONDS.
ENOUGH_ANSWERS = 5
MARGIN = 1.5
LONGEST = 180.0


def first_sign_limit(db: Session, provider: str, model: str) -> float:
    """How long to wait until a model shows that it is at work.

    A number that the person has set counts as it is. Else it is what 95 of 100 answers of this
    model needed, and half as much again. Until there are enough of them, the default holds.
    """
    settings = get_settings()
    usual = float(settings.first_sign_seconds)
    if "first_sign_seconds" in settings.model_fields_set:
        return usual
    rows = (
        db.query(ModelUsageSnapshot.usage_json)
        .filter_by(provider_type=provider, model_id=model)
        .order_by(ModelUsageSnapshot.observed_at.desc())
        .limit(60)
    )
    found = [(row[0] or {}).get("first_sign_seconds") for row in rows]
    seen = sorted(float(value) for value in found if isinstance(value, (int, float)))
    if len(seen) < ENOUGH_ANSWERS:
        return usual
    late = seen[min(len(seen) - 1, round(0.95 * (len(seen) - 1)))]
    # Never less than the default. A model that is slower one day would be given up every time, and
    # a silent one leaves no number behind from which that could be seen.
    return max(usual, min(LONGEST, late * MARGIN))


def worth_waiting(
    db: Session, chosen: tuple[str, str], resting: Iterable[Mapping[str, object]]
) -> tuple[float, tuple[str, str]] | None:
    """After how many seconds which faster model is back that will still be done first.

    ``resting`` are the models that the router left out, each with its reason. Whether it would
    take that one is for the router to say.
    """
    now = datetime.now(UTC)
    soon: list[tuple[str, str, float]] = []
    for item in resting:
        reason = str(item.get("reason") or "")
        if not reason.startswith(_COOLDOWN):
            continue
        try:
            until = datetime.fromisoformat(reason.removeprefix(_COOLDOWN).split()[0])
        except ValueError:
            continue
        wait = max(0.0, (until - now).total_seconds()) + 0.5
        if wait <= LONGEST_WAIT:
            soon.append((str(item.get("provider")), str(item.get("model")), wait))
    if not soon:
        return None
    slow = usual_seconds(db, *chosen)
    if slow is None or slow < SLOW:
        return None
    waits: list[tuple[float, tuple[str, str]]] = []
    for provider, model, wait in soon:
        quick = usual_seconds(db, provider, model)
        if quick is not None and wait + quick < slow * 0.6:
            waits.append((wait, (provider, model)))
    return min(waits, default=None)
