"""How the free providers are doing, from what happened at work: who rests, why, and until when."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from app.core.switched_off import switched_off
from app.database.models import ModelUsageSnapshot, Provider, RateLimitEvent, WorkerRun
from app.here import as_said_here
from app.inference.budget_manager import BudgetManager
from app.inference.failures import KEY_REFUSED, UNREACHABLE
from app.inference.rate_limiter import NOT_REACHED, NOT_THERE, ODD, UPSTREAM, RateLimiter
from app.inference.registry import INFERENCE_PROVIDER_TYPES
from app.inference.schemas.response import InferenceErrorInfo

A_DAY = timedelta(days=1)
_WHY = {
    "429": "the limit of its free plan is reached",
    UPSTREAM: "whoever runs this model there is full",
    "today": "the free limit of the day is used up",
    "overloaded": "it was too busy or too slow",
    "memory": as_said_here("this Mac had too little free memory for it"),
    NOT_THERE: "the provider does not know this model any more",
    NOT_REACHED: "it could not be reached",
    ODD: "it sent something that is not an answer",
}


def note_failure(db: Session, provider_type: str, info: InferenceErrorInfo) -> None:
    """Keep what a failure says about the whole provider. One slow model says nothing about it."""
    if info.code == UNREACHABLE:
        _note(db, provider_type, "OFFLINE", None)
    elif info.code == KEY_REFUSED or info.status_code == 401:
        _note(db, provider_type, "DEGRADED", "UNAUTHENTICATED")


def note_answer(db: Session, provider_type: str) -> None:
    _note(db, provider_type, "HEALTHY", "AUTHENTICATED")


def _note(db: Session, provider_type: str, health: str, sign_in: str | None) -> None:
    row = db.query(Provider).filter(Provider.provider_type == provider_type).one_or_none()
    if row is None:
        return
    sign_in = sign_in or row.authentication_status
    if (row.health_status, row.authentication_status) != (health, sign_in):
        row.health_status, row.authentication_status = health, sign_in
        row.last_health_check = datetime.now(UTC)
        db.commit()


def _clock(at: datetime) -> str:
    """A time for a person, with the day if it is not today."""
    here = at.replace(tzinfo=at.tzinfo or UTC).astimezone()
    today = here.date() == datetime.now().astimezone().date()
    return f"{here:%H:%M}" if today else f"{here:%d %b %H:%M}"


@dataclass(frozen=True)
class Pause:
    provider_type: str
    model_id: str | None  # ``None``: all models of the provider.
    why: str
    until: datetime
    at_limit: bool  # And not because something is wrong.

    def text(self) -> str:
        who = self.model_id or "all models"
        return f"{self.provider_type}, {who}: paused until {_clock(self.until)}, {self.why}"


def _pause(model_id: str | None, event: RateLimitEvent, until: datetime) -> Pause:
    at_limit = event.limit_type in {"429", "today", "upstream"}
    return Pause(event.provider_type, model_id, _reason(event), until, at_limit)


def _reason(event: RateLimitEvent) -> str:
    if event.limit_type != "refused":
        return _WHY.get(event.limit_type, "it failed")
    if event.response_code == 402:
        return "it asks for a payment"
    if event.model_id is not None:
        return "the account may not use this model"
    return f"the key was refused. For a new key: agentos connect {event.provider_type}"


def _lasts(event: RateLimitEvent) -> bool:
    began = event.observed_at.replace(tzinfo=event.observed_at.tzinfo or UTC)
    return began + timedelta(seconds=event.retry_after_seconds or 0.0) > datetime.now(UTC)


def pauses(db: Session) -> list[Pause]:
    """Who gets no request now. The same clock decides that when a model is chosen."""
    limiter = RateLimiter(db)
    since = datetime.now(UTC) - A_DAY
    events = (
        db.query(RateLimitEvent)
        .filter(RateLimitEvent.observed_at > since)
        .order_by(RateLimitEvent.observed_at)
        .all()
    )
    newest = {(event.provider_type, event.model_id): event for event in events}
    found: list[Pause] = []
    for provider in sorted({name for name, _model in newest}):
        mine = {model: event for (name, model), event in newest.items() if name == provider}
        if (whole := limiter.cooldown_until(provider)) is not None:
            # Two models at their limit mean that the account is.
            cause = [e for e in mine.values() if e.model_id is None and _lasts(e)]
            cause = cause or [e for e in mine.values() if e.limit_type in {"429", "today"}]
            event = max(cause or mine.values(), key=lambda e: e.observed_at)
            found.append(_pause(None, event, whole))
            continue
        for model, event in mine.items():
            until = limiter.cooldown_until(provider, model) if model is not None else None
            if until is not None:
                found.append(_pause(model, event, until))
    return found


@dataclass(frozen=True)
class FreeProvider:
    provider_type: str
    state: str
    requests: str
    tokens: str
    failed: int  # Requests of the last 24 hours.


def free_providers(db: Session) -> list[FreeProvider]:
    """The state of each connected provider, and what it used of the daily limit of AgentOS."""
    resting = pauses(db)
    off, budget = switched_off(db), BudgetManager(db)
    rows = {row.provider_type: row for row in db.query(Provider)}
    found = []
    for name in INFERENCE_PROVIDER_TYPES:
        runs = _last_runs(db, name)
        if name not in rows or not (runs or rows[name].authentication_status == "AUTHENTICATED"):
            continue  # Never connected.
        mine = [pause for pause in resting if pause.provider_type == name]
        used, limits = budget.small_jobs_of_the_day(name), budget.limits_for(name)
        requests, tokens = (
            f"{count:,} of {limit:,}" if limit is not None and name != "ollama" else f"{count:,}"
            for count, limit in zip(used, limits, strict=True)
        )
        failed = sum(run.execution_status in {"failed", "rate_limited"} for run in runs)
        state = "switched off by you" if name in off else _state(rows[name], mine, runs)
        found.append(FreeProvider(name, state, requests, tokens, failed))
    return found


def _last_runs(db: Session, provider_type: str) -> list[WorkerRun]:
    return (
        db.query(WorkerRun)
        .filter(
            WorkerRun.provider_type == provider_type,
            WorkerRun.created_at > datetime.now(UTC) - A_DAY,
        )
        .order_by(WorkerRun.created_at)
        .all()
    )


def _state(row: Provider, resting: list[Pause], runs: list[WorkerRun]) -> str:
    if any(pause.model_id is None for pause in resting):
        return "paused"
    if row.authentication_status == "UNAUTHENTICATED":
        refused = bool(runs) and runs[-1].error_code == KEY_REFUSED
        return "key refused" if refused else "not connected"
    if row.health_status == "OFFLINE":
        return "could not be reached"
    if resting:
        return f"{len(resting)} model{'s' if len(resting) > 1 else ''} paused"
    return "working" if any(run.execution_status == "completed" for run in runs) else "ready"


def limits_of_the_day(db: Session) -> list[str]:
    """What the providers themselves say about the requests of the day, for each model."""
    rows = (
        db.query(ModelUsageSnapshot)
        .filter(ModelUsageSnapshot.observed_at > datetime.now(UTC) - A_DAY)
        .order_by(ModelUsageSnapshot.observed_at)
    )
    said: dict[tuple[str, str | None], str] = {}
    for row in rows:
        limits = (row.usage_json or {}).get("rate_limit")
        if not isinstance(limits, dict):
            continue
        most, left = limits.get("rpd_limit"), limits.get("rpd_remaining")
        if isinstance(most, int) and isinstance(left, int):
            said[(row.provider_type, row.model_id)] = (
                f"{row.provider_type}, {row.model_id}: {left:,} of {most:,} requests of the day "
                f"left at {_clock(row.observed_at)}, as it said itself"
            )
    return [said[key] for key in sorted(said)]
