"""Persistence helper for WorkerRun records and ModelUsageSnapshot summaries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.database.models import ModelProfile, ModelUsageSnapshot, Provider, WorkerRun
from app.inference.schemas.response import InferenceErrorInfo, InferenceResponse
from app.inference.schemas.usage import ModelUsage


def _took(run: WorkerRun, now: datetime, seconds: float | None) -> float | None:
    """How long a run took that gave no answer. ``seconds`` is without the wait for its turn."""
    if seconds is None and run.started_at is not None:
        began = run.started_at if run.started_at.tzinfo else run.started_at.replace(tzinfo=UTC)
        seconds = (now - began).total_seconds()
    return round(max(0.0, seconds), 4) if seconds is not None else None


class UsageTracker:
    def __init__(self, db: Session) -> None:
        self.db = db

    def _resolve_refs(self, provider_type: str, model_id: str) -> tuple[str | None, str | None]:
        provider = (
            self.db.query(Provider).filter(Provider.provider_type == provider_type).one_or_none()
        )
        if provider is None:
            return None, None
        profile = (
            self.db.query(ModelProfile)
            .filter(
                ModelProfile.provider_id == provider.id,
                ModelProfile.model_id == model_id,
            )
            .one_or_none()
        )
        return provider.id, (profile.id if profile else None)

    def start_run(
        self,
        *,
        request_id: str,
        provider_type: str,
        model_id: str,
        routing_mode: str,
        task_id: str | None = None,
        retry_count: int = 0,
    ) -> WorkerRun:
        provider_id, profile_id = self._resolve_refs(provider_type, model_id)
        existing = self.db.query(WorkerRun).filter(WorkerRun.request_id == request_id).one_or_none()
        now = datetime.now(UTC)
        if existing is not None:
            existing.provider_type = provider_type
            existing.model_id = model_id
            existing.provider_id = provider_id
            existing.model_profile_id = profile_id
            existing.execution_status = "running"
            existing.retry_count = retry_count
            existing.started_at = existing.started_at or now
            self.db.add(existing)
            self.db.commit()
            self.db.refresh(existing)
            return existing

        run = WorkerRun(
            task_id=task_id,
            model_profile_id=profile_id,
            provider_id=provider_id,
            provider_type=provider_type,
            model_id=model_id,
            request_id=request_id,
            routing_mode=routing_mode,
            execution_status="running",
            retry_count=retry_count,
            started_at=now,
            created_at=now,
        )
        self.db.add(run)
        self.db.commit()
        self.db.refresh(run)
        return run

    def complete_run(self, run: WorkerRun, response: InferenceResponse) -> WorkerRun:
        usage: ModelUsage = response.usage
        now = datetime.now(UTC)
        run.execution_status = "completed"
        run.prompt_tokens = usage.prompt_tokens
        run.completion_tokens = usage.completion_tokens
        run.total_tokens = usage.total_tokens
        run.estimated_cost = usage.estimated_cost_usd
        run.actual_cost = usage.actual_cost_usd
        run.usage_confidence = usage.confidence.value
        run.duration_seconds = response.duration_seconds
        run.error_code = run.error_message = None  # Those of an earlier try.
        run.completed_at = now
        self.db.add(run)

        self.db.add(
            ModelUsageSnapshot(
                provider_id=run.provider_id,
                model_profile_id=run.model_profile_id,
                provider_type=run.provider_type,
                model_id=run.model_id,
                usage_source=usage.usage_source,
                confidence=usage.confidence.value,
                usage_json=usage.model_dump(mode="json"),
                observed_at=now,
            )
        )
        self.db.commit()
        self.db.refresh(run)
        return run

    def fail_run(
        self, run: WorkerRun, error: InferenceErrorInfo | str, *, seconds: float | None = None
    ) -> WorkerRun:
        now = datetime.now(UTC)
        run.duration_seconds = _took(run, now, seconds)
        if isinstance(error, InferenceErrorInfo):
            run.execution_status = "rate_limited" if error.rate_limited else "failed"
            run.error_code = error.code
            run.error_message = error.message
            run.actual_cost = error.actual_cost_usd
        else:
            run.execution_status = "failed"
            run.error_code = "error"
            run.error_message = error
        run.completed_at = now
        self.db.add(run)
        self.db.commit()
        self.db.refresh(run)
        return run

    def cancel_run(self, run: WorkerRun, *, seconds: float | None = None) -> WorkerRun:
        run.execution_status = "cancelled"
        run.completed_at = datetime.now(UTC)
        run.duration_seconds = _took(run, run.completed_at, seconds)
        self.db.add(run)
        self.db.commit()
        return run

    def summary(self) -> dict[str, object]:
        totals = self.db.query(
            func.count(WorkerRun.id),
            func.coalesce(func.sum(WorkerRun.prompt_tokens), 0),
            func.coalesce(func.sum(WorkerRun.completion_tokens), 0),
            func.coalesce(func.sum(WorkerRun.total_tokens), 0),
        ).one()
        by_provider_rows = (
            self.db.query(
                WorkerRun.provider_type,
                func.count(WorkerRun.id),
                func.coalesce(func.sum(WorkerRun.total_tokens), 0),
                # Failures have a time, too, and are often quick.
                func.avg(
                    case((WorkerRun.execution_status == "completed", WorkerRun.duration_seconds))
                ),
            )
            .group_by(WorkerRun.provider_type)
            .all()
        )
        return {
            "total_requests": int(totals[0] or 0),
            "prompt_tokens": int(totals[1] or 0),
            "completion_tokens": int(totals[2] or 0),
            "total_tokens": int(totals[3] or 0),
            "providers": [
                {
                    "provider_type": row[0],
                    "requests": int(row[1] or 0),
                    "total_tokens": int(row[2] or 0),
                    "avg_duration_seconds": round(float(row[3]), 4) if row[3] is not None else None,
                }
                for row in by_provider_rows
            ],
        }


@dataclass(frozen=True)
class SeniorUsage:
    turns: int
    tokens: int
    unreported: int
