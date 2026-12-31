"""Who worked how much in the last days, how often it failed and why, and which sessions there were.

Over all projects, because a quota belongs to an account and not to a project.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.dependents import STEP_FAILED, step_name
from app.database.models import (
    ModelUsageSnapshot,
    Provider,
    ProviderTurn,
    Task,
    TaskCheckpoint,
    WorkerRun,
)
from app.database.models import Session as SessionRow
from app.inference.config import SENIOR_REQUESTS
from app.observability.explain import (
    cost_of_seniors,
    objective_of,
    output_of,
    seconds_of,
    took,
)
from app.observability.reasons import what_went_wrong
from app.services.id_lookup import short_id

USUAL_DAYS = 7
_JUST_AFTER = timedelta(seconds=5)  # The reason is written down while the turn is closed.


class WorkerUsage(BaseModel):
    """One senior or one free provider. ``None`` means that it did not say."""

    model_config = ConfigDict(extra="forbid")

    who: str
    senior: bool
    calls: int = 0
    failed: dict[str, int] = Field(default_factory=dict)  # By kind.
    stopped: int = 0  # By a person, or together with the step.
    new_input: int | None = None
    cached_input: int | None = None
    output: int | None = None
    average_seconds: float | None = None
    slowest_seconds: float | None = None

    @property
    def failures(self) -> int:
        return sum(self.failed.values())


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def usage_since(db: Session, since: datetime) -> list[WorkerUsage]:
    """Seniors first, then the free providers, each by how often it was asked."""
    seniors, free = _seniors(db, since), _free_providers(db, since)
    return [
        *sorted(seniors, key=lambda one: (-one.calls, one.who)),
        *sorted(free, key=lambda one: (-one.calls, one.who)),
    ]


def _with_times(usage: WorkerUsage, seconds: list[float]) -> WorkerUsage:
    """Only of answers. Being refused at once would make a provider look fast."""
    if seconds:
        usage.average_seconds = round(sum(seconds) / len(seconds), 2)
        usage.slowest_seconds = round(max(seconds), 2)
    return usage


def _seniors(db: Session, since: datetime) -> list[WorkerUsage]:
    rows = (
        db.query(ProviderTurn, Provider.provider_type, SessionRow.task_id)
        .join(SessionRow, ProviderTurn.session_id == SessionRow.id)
        .join(Provider, SessionRow.provider_id == Provider.id)
        .filter(ProviderTurn.started_at >= since)
        .order_by(ProviderTurn.started_at)
        .all()
    )
    reasons = _reasons(db, {task_id for _turn, _agent, task_id in rows if task_id})
    found = []
    for cost in cost_of_seniors((turn, agent) for turn, agent, _task in rows):
        mine = [(turn, task_id) for turn, agent, task_id in rows if agent == cost.agent]
        failed = Counter(
            _why_it_failed(turn, reasons.get((str(task_id), cost.agent), []))
            for turn, task_id in mine
            if turn.status == "failed"
        )
        seconds = [seconds_of(turn) for turn, _task in mine if turn.status == "completed"]
        usage = WorkerUsage(
            who=cost.agent,
            senior=True,
            calls=len(mine),
            failed=dict(failed.most_common()),
            stopped=sum(turn.status in {"cancelled", "interrupted"} for turn, _task in mine),
            new_input=cost.new_input,
            cached_input=cost.cached_input,
            output=cost.output,
        )
        found.append(_with_times(usage, [item for item in seconds if item is not None]))
    return found


_Reason = tuple[datetime, dict[str, Any]]


def _reasons(db: Session, task_ids: set[str]) -> dict[tuple[str, str], list[_Reason]]:
    """Why steps failed, by step and agent. A turn itself only keeps that it did."""
    found: dict[tuple[str, str], list[_Reason]] = {}
    rows = (
        db.query(TaskCheckpoint)
        .filter(TaskCheckpoint.checkpoint_type == STEP_FAILED)
        .order_by(TaskCheckpoint.created_at)
    )
    for row in rows:
        facts = row.payload_json or {}
        if row.task_id in task_ids and facts.get("agent"):
            key = (row.task_id, str(facts["agent"]))
            found.setdefault(key, []).append((_utc(row.created_at), facts))
    return found


def _why_it_failed(turn: ProviderTurn, reasons: list[_Reason]) -> str:
    begun, ended = _utc(turn.started_at), _utc(turn.completed_at or turn.started_at)
    for at, facts in reasons:
        if begun <= at <= ended + _JUST_AFTER:
            code = facts.get("code")
            return what_went_wrong(str(code) if code else None, str(facts.get("error") or ""))
    return what_went_wrong(None)


def _free_providers(db: Session, since: datetime) -> list[WorkerUsage]:
    """Without the requests of API models at senior level, which are counted as seniors."""
    runs: dict[str, list[WorkerRun]] = {}
    for run in db.query(WorkerRun).filter(
        WorkerRun.created_at >= since, ~WorkerRun.request_id.startswith(SENIOR_REQUESTS)
    ):
        runs.setdefault(run.provider_type, []).append(run)
    cached: Counter[str] = Counter()
    for provider, usage in db.query(
        ModelUsageSnapshot.provider_type, ModelUsageSnapshot.usage_json
    ).filter(ModelUsageSnapshot.observed_at >= since):
        known = (usage or {}).get("cached_input_tokens")
        if isinstance(known, int) and not str(usage.get("request_id")).startswith(SENIOR_REQUESTS):
            cached[provider] += known
    found = []
    for provider, mine in runs.items():
        answers = [run for run in mine if run.execution_status == "completed"]
        failed = Counter(
            what_went_wrong(run.error_code, run.error_message)
            for run in mine
            if run.execution_status in {"failed", "rate_limited"}
        )
        given = [run.prompt_tokens for run in answers if run.prompt_tokens is not None]
        seen = cached[provider] if provider in cached else None
        usage = WorkerUsage(
            who=provider,
            senior=False,
            calls=len(mine),
            failed=dict(failed.most_common()),
            stopped=sum(run.execution_status == "cancelled" for run in mine),
            new_input=max(0, sum(given) - (seen or 0)) if given else None,
            cached_input=seen,
            output=sum(output_of(run) for run in answers) if given else None,
        )
        found.append(
            _with_times(
                usage, [run.duration_seconds for run in answers if run.duration_seconds is not None]
            )
        )
    return found


USAGE_COLUMNS = ("Who", "Calls", "Failed", "New", "Cached", "Out", "Average", "Slowest")
UNKNOWN_CACHE = "- means: not reported. New can then contain input that was cached."


def usage_cells(usage: WorkerUsage) -> tuple[str, ...]:
    def tokens(count: int | None) -> str:
        return "-" if count is None else f"{count:,}"

    def time(seconds: float | None) -> str:
        return "-" if seconds is None else took(seconds)

    return (
        usage.who, str(usage.calls), str(usage.failures), tokens(usage.new_input),
        tokens(usage.cached_input), tokens(usage.output), time(usage.average_seconds),
        time(usage.slowest_seconds),
    )  # fmt: skip


def failures_in_words(usage: WorkerUsage) -> str | None:
    """Such as ``groq failed 3 times: 2 at a limit, 1 no answer in time``."""
    told = []
    if usage.failed:
        times = "once" if usage.failures == 1 else f"{usage.failures} times"
        kinds = ", ".join(f"{count} {kind}" for kind, count in usage.failed.items())
        told.append(f"failed {times}: {kinds}")
    if usage.stopped:
        told.append(f"was stopped {'once' if usage.stopped == 1 else f'{usage.stopped} times'}")
    return f"{usage.who} {'; '.join(told)}" if told else None


# -- sessions --------------------------------------------------------------------------------------

SESSION_COLUMNS = ("Session", "Agent", "Step and objective", "Began, took", "Status")


def session_cells(db: Session, rows: Iterable[SessionRow]) -> list[tuple[str, ...]]:
    """One row for each session: who, for which step of which objective, when and how long."""
    agents = {row.id: row.provider_type for row in db.query(Provider)}
    found = []
    for row in rows:
        task = db.get(Task, row.task_id) if row.task_id else None
        about = "no step"
        if task is not None:
            root = objective_of(db, task)
            request = " ".join(root.description.split())
            about = f"{step_name(task)} [{short_id(task.id)}]"
            if root.id != task.id:
                about += f"\nof: {request[:80].rstrip()}{'...' if len(request) > 80 else ''}"
        begun = _utc(row.created_at)
        ended = _utc(row.closed_at) if row.closed_at is not None else datetime.now(UTC)
        long = took(max(0.0, (ended - begun).total_seconds()))
        # A session that a crash left open has no end, and nobody knows it.
        lost = row.closed_at is None and row.status not in {"created", "running"}
        when = f"{begun.astimezone():%d %b %H:%M}\n{'unknown' if lost else long}"
        found.append(
            (short_id(row.id), agents.get(row.provider_id, "unknown"), about, when, row.status)
        )
    return found
