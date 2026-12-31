"""Per-provider/model rate-limit tracking, cooldowns, and SQLite event persistence."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database.models import ModelProfile, Provider, RateLimitEvent, WorkerRun
from app.inference.limit_times import day_is_over_in, minute_is_over_in
from app.inference.schemas.usage import RateLimitSnapshot

UPSTREAM = "upstream"  # Whoever runs this model for the provider is full. Others are not.
_AGAIN, _QUIET = timedelta(minutes=10), timedelta(seconds=5)
NOT_THERE = "not_found"  # The provider does not know the model any more.
NOT_THERE_SECONDS = 86_400.0
QUICK_PAUSE = 60.0
LONGEST_PAUSE = 3600.0  # Seconds. It may be the only free model, so it is asked again some time.
# About everything of a provider: no connection to it. Often it is the network of this Mac, and
# then all of them pause. So this ends soon.
NOT_REACHED = "unreachable"
NOT_REACHED_SECONDS = 30.0
ODD = "odd_answer"
ODD_SECONDS = 60.0
# Here each model has limits of its own, for the minute and for the day. On 28 December 2026 two of
# six were used up, and the four that were not paused for an hour with them.
LIMITS_OF_EACH_MODEL = frozenset({"gemini"})
# These get longer each time, up to so many seconds.
_GROWS = {"overloaded": LONGEST_PAUSE, ODD: LONGEST_PAUSE, NOT_REACHED: 300.0}


def _ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class RateLimiter:
    def __init__(
        self,
        db: Session | None = None,
        *,
        default_cooldown_seconds: float = 30.0,
        double_repeats: bool = True,
    ) -> None:
        self.db = db
        # Small jobs can go to another model. A senior in the middle of a step waits as long as
        # the provider says, and spreads its requests after that.
        self.double_repeats = double_repeats
        self.default_cooldown_seconds = max(1.0, default_cooldown_seconds)
        self._cooldowns: dict[tuple[str, str | None], datetime] = {}

    def record_snapshot(
        self,
        provider_type: str,
        snapshot: RateLimitSnapshot | None,
        *,
        model_id: str | None = None,
    ) -> None:
        """An answer can say that it was the last one for this minute, or for today.

        The next request would be refused, so the model rests until then, and no longer.
        """
        if (left := day_is_over_in(snapshot, LONGEST_PAUSE)) is not None:
            self.record_rate_limit(
                provider_type=provider_type,
                model_id=model_id,
                limit_type="today",
                response_code=None,
                retry_after_seconds=min(max(1.0, left), LONGEST_PAUSE),
                snapshot=snapshot,
            )
        elif (left := minute_is_over_in(snapshot)) is not None:
            key, until = (provider_type, model_id), datetime.now(UTC) + timedelta(seconds=left)
            self._cooldowns[key] = max(until, self._cooldowns.get(key, until))

    def record_rate_limit(
        self,
        *,
        provider_type: str,
        model_id: str | None = None,
        limit_type: str = "429",
        response_code: int | None = 429,
        retry_after_seconds: float | None = None,
        snapshot: RateLimitSnapshot | None = None,
    ) -> datetime:
        cooldown_secs = (
            retry_after_seconds
            if retry_after_seconds is not None and retry_after_seconds > 0
            else minute_is_over_in(snapshot) or self.default_cooldown_seconds
        )
        if limit_type in _GROWS and self.double_repeats:
            # Each try costs the person up to two minutes, and it seldom recovers in five.
            before = self._failed_in_a_row(provider_type, model_id, limit_type)
            cooldown_secs = min(cooldown_secs * 4 ** min(before, 4), _GROWS[limit_type])
        if limit_type == "overloaded" and self.double_repeats:
            # Whoever says at once that it is overloaded costs nothing to ask again. The best free
            # writer of the day was left out for an hour, and answered all that time.
            quick = response_code is not None and response_code >= 500 and response_code != 504
            cooldown_secs = min(cooldown_secs, QUICK_PAUSE if quick else LONGEST_PAUSE)
        # Retries already failed, so asking again within a second would only fail again.
        cooldown_secs = max(1.0, cooldown_secs)
        until = datetime.now(UTC) + timedelta(seconds=cooldown_secs)
        self._cooldowns[(provider_type, model_id)] = until

        if self.db is not None:
            provider = (
                self.db.query(Provider)
                .filter(Provider.provider_type == provider_type)
                .one_or_none()
            )
            profile = None
            if provider is not None and model_id is not None:
                profile = (
                    self.db.query(ModelProfile)
                    .filter(
                        ModelProfile.provider_id == provider.id,
                        ModelProfile.model_id == model_id,
                    )
                    .one_or_none()
                )
            self.db.add(
                RateLimitEvent(
                    provider_id=provider.id if provider else None,
                    model_profile_id=profile.id if profile else None,
                    provider_type=provider_type,
                    model_id=model_id,
                    limit_type=limit_type,
                    response_code=response_code,
                    retry_after_seconds=cooldown_secs,
                    snapshot_json=snapshot.model_dump(mode="json") if snapshot else {},
                    observed_at=datetime.now(UTC),
                )
            )
            self.db.commit()
        return until

    def _failed_in_a_row(self, provider_type: str, model_id: str | None, limit_type: str) -> int:
        """How often a model, or its provider, failed in this way today since it last answered."""
        if self.db is None:
            return 0
        since = datetime.now(UTC) - timedelta(days=1)
        answered = (
            self.db.query(func.max(WorkerRun.completed_at))
            .filter(
                WorkerRun.provider_type == provider_type,
                *([] if model_id is None else [WorkerRun.model_id == model_id]),
                WorkerRun.execution_status == "completed",
            )
            .scalar()
        )
        rows = (
            self.db.query(RateLimitEvent.observed_at, RateLimitEvent.retry_after_seconds)
            .filter(
                RateLimitEvent.provider_type == provider_type,
                RateLimitEvent.model_id == model_id,
                RateLimitEvent.limit_type == limit_type,
                RateLimitEvent.observed_at > max(since, _ensure_utc(answered) or since),
            )
            .order_by(RateLimitEvent.observed_at)
        )
        # Three workers that hang at the same moment are one failure of the model, not three.
        failures, rests_until = 0, since
        for observed, pause in rows:
            at = _ensure_utc(observed) or since
            if at > rests_until:
                failures += 1
            rests_until = max(rests_until, at + timedelta(seconds=pause or 0.0))
        return failures - (failures > 0 and datetime.now(UTC) <= rests_until)

    def _recorded(self, provider_type: str, model_id: str | None) -> datetime | None:
        """The pause that earlier steps and other windows wrote down.

        Two models of one provider at their limit mean that the account is, so all of its models
        pause, unless each has a limit of its own. A limit that is there again doubles the pause,
        unless the model has answered meanwhile: free plans count failed requests too, and one of
        them allows 50 a day.
        """
        if self.db is None:
            return None
        now = datetime.now(UTC)
        rows = (
            self.db.query(RateLimitEvent)
            .filter(
                RateLimitEvent.provider_type == provider_type,
                RateLimitEvent.observed_at > now - timedelta(hours=1),
                RateLimitEvent.limit_type != NOT_THERE,  # About one model, and for a day.
            )
            .order_by(RateLimitEvent.observed_at)
            .all()
        )
        limits = {row.model_id for row in rows if row.limit_type in {"429", UPSTREAM}}
        answered = {
            model: _ensure_utc(at)
            for model, at in self.db.query(WorkerRun.model_id, func.max(WorkerRun.completed_at))
            .filter(
                WorkerRun.provider_type == provider_type,
                WorkerRun.model_id.in_([model for model in limits if model]),
                WorkerRun.execution_status == "completed",
                WorkerRun.completed_at > now - timedelta(hours=1),
            )
            .group_by(WorkerRun.model_id)
        }
        ends: dict[str | None, datetime] = {}
        begun: dict[str | None, datetime] = {}
        said: dict[str | None, datetime] = {}  # What the provider said, without doubling.
        seen: dict[str | None, int] = {}
        at_limit: set[str | None] = set()
        for_today: set[str | None] = set()
        for row in rows:
            # A limit that comes back after a time without one is a new one, not a repeated one.
            last, at = ends.get(row.model_id), _ensure_utc(row.observed_at) or now
            well = answered.get(row.model_id)
            # An answer since the last refusal means that this is a new limit, not the old one.
            answered_since = well is not None and well > begun.get(row.model_id, now)
            # The limit of an account is over with its pause. Whoever is full stays so for longer.
            quiet = _AGAIN if row.limit_type == UPSTREAM else _QUIET
            fresh = last is None or answered_since or at > last + quiet
            begun[row.model_id] = at
            seen[row.model_id] = 1 if fresh else seen[row.model_id] + 1
            limited = row.limit_type == "429"
            grows = self.double_repeats and (limited or row.limit_type == UPSTREAM)
            again = min(seen[row.model_id] - 1, 6) if grows else 0
            wait = (row.retry_after_seconds or 0.0) * 2**again
            observed = _ensure_utc(row.observed_at) or now
            ends[row.model_id] = observed + timedelta(seconds=min(wait, LONGEST_PAUSE))
            said[row.model_id] = observed + timedelta(seconds=row.retry_after_seconds or 0.0)
            (at_limit.add if limited else at_limit.discard)(row.model_id)
            (for_today.add if row.limit_type == "today" else for_today.discard)(row.model_id)
        active = {model: end for model, end in ends.items() if end > now}
        # Two slow models say nothing about the account. Two models at their limit do.
        # Only what the provider said counts for all: the pause of one that refuses again and
        # again shut out others for a quarter of an hour that nobody had asked.
        mine = active.get(model_id)
        if provider_type in LIMITS_OF_EACH_MODEL and None not in active:
            return mine
        account = [
            said[model] for model in active
            if (model is None or model in at_limit) and said[model] > now
        ]  # fmt: skip
        if None in active:
            account.append(active[None])
        if None in active or len(account) > 1:
            return max([*account, *([mine] if mine is not None else [])])
        # The same for the limit of a day: with some providers it is one for the whole account.
        used_up = [end for model, end in active.items() if model in for_today]
        return max(used_up) if len(used_up) > 1 else active.get(model_id)

    def not_there_until(self, provider_type: str, model_id: str | None) -> datetime | None:
        if self.db is None or model_id is None:
            return None
        last = (
            self.db.query(func.max(RateLimitEvent.observed_at))
            .filter(
                RateLimitEvent.provider_type == provider_type,
                RateLimitEvent.model_id == model_id,
                RateLimitEvent.limit_type == NOT_THERE,
            )
            .scalar()
        )
        since = _ensure_utc(last)
        if since is None:
            return None
        listed = (
            self.db.query(ModelProfile.updated_at)
            .join(Provider, ModelProfile.provider_id == Provider.id)
            .filter(Provider.provider_type == provider_type, ModelProfile.model_id == model_id)
            .scalar()
        )
        if (again := _ensure_utc(listed)) is not None and again > since:
            return None  # The provider lists it again, for example after "ollama pull".
        # A model on this Mac can be loaded at any moment.
        seconds = 300.0 if provider_type == "ollama" else NOT_THERE_SECONDS
        return since + timedelta(seconds=seconds)

    def cooldown_until(self, provider_type: str, model_id: str | None = None) -> datetime | None:
        now = datetime.now(UTC)
        candidates = [
            _ensure_utc(self._cooldowns.get((provider_type, model_id))),
            _ensure_utc(self._cooldowns.get((provider_type, None))),
            self._recorded(provider_type, model_id),
            self.not_there_until(provider_type, model_id),
        ]
        active = [dt for dt in candidates if dt is not None and dt > now]
        return max(active) if active else None

    def is_available(
        self, provider_type: str, model_id: str | None = None
    ) -> tuple[bool, str | None]:
        until = self.cooldown_until(provider_type, model_id)
        if until is not None:
            return False, f"cooldown_until:{until.isoformat()}"
        return True, None
