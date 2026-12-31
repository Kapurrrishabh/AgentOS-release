"""Waiting twenty seconds for a fast model, instead of a minute for a slow one."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.resources import AdaptiveResourceManager, ExecutionCategory
from app.database.models import RateLimitEvent, RoutingDecision, WorkerRun
from app.inference.capacity import places_of
from app.inference.config import OllamaConfig
from app.inference.patience import usual_seconds, worth_waiting
from app.inference.rate_limiter import UPSTREAM, RateLimiter
from app.inference.router import InferenceRouter
from app.inference.schemas.capability import CostClassification
from app.inference.schemas.model import ModelProfileInfo
from app.inference.schemas.request import ChatMessage, RoutingRequirement, ToolDefinition
from app.inference.worker_pool import InferenceWorkerPool, _time_for

SLOW, FAST = ("cloudflare", "big"), ("groq", "quick")


def _runs(db: Session, who: tuple[str, str], seconds: list[float], tokens: int = 900) -> None:
    for number, took in enumerate(seconds):
        db.add(
            WorkerRun(
                provider_type=who[0], model_id=who[1], request_id=f"{who[0]}-{number}-{took}",
                routing_mode="free_only", execution_status="completed", duration_seconds=took,
                completion_tokens=tokens,
            )
        )  # fmt: skip
    db.commit()


def _rests(seconds: float, who: tuple[str, str] = FAST) -> dict[str, object]:
    until = datetime.now(UTC) + timedelta(seconds=seconds)
    return {"provider": who[0], "model": who[1], "reason": f"cooldown_until:{until.isoformat()}"}


@pytest.fixture
def measured(production_db: Session) -> Session:
    _runs(production_db, SLOW, [55.0, 57.0, 61.0])
    _runs(production_db, FAST, [1.5, 2.0, 2.5])
    return production_db


def test_the_fast_one_is_waited_for_if_it_is_still_done_first(measured: Session) -> None:
    assert usual_seconds(measured, *SLOW) == 57.0
    wait = worth_waiting(measured, SLOW, [_rests(12)])
    assert wait is not None and 11 < wait[0] < 13.5 and wait[1] == FAST


@pytest.mark.parametrize(
    "resting",
    [
        lambda: [],
        lambda: [_rests(40)],  # Too long. Whoever is there works meanwhile.
        lambda: [_rests(3600)],
        lambda: [_rests(10, ("openrouter", "never seen"))],  # Nobody knows whether it is fast.
        lambda: [{"provider": "groq", "model": "quick", "reason": "context_limit:8192"}],
        lambda: [{"provider": "groq", "model": "quick", "reason": "cooldown_until:soon"}],
    ],
)
def test_otherwise_the_one_that_is_there_is_asked(
    measured: Session, resting: Callable[[], list]
) -> None:
    assert worth_waiting(measured, SLOW, resting()) is None


def test_nobody_waits_beside_a_fast_one(measured: Session) -> None:
    assert worth_waiting(measured, FAST, [_rests(5, SLOW)]) is None
    assert worth_waiting(measured, ("groq", "new"), [_rests(5)]) is None, "too little is known"


def test_short_answers_say_nothing_about_long_ones(production_db: Session) -> None:
    _runs(production_db, SLOW, [1.0, 1.0, 1.0], tokens=20)
    _runs(production_db, ("openrouter", SLOW[1]), [1.0, 1.0, 1.0], tokens=20)
    assert usual_seconds(production_db, "openrouter", SLOW[1]) is None
    assert usual_seconds(production_db, *SLOW) == 57.0, "what was measured before it was built in"


@pytest.mark.parametrize(
    ("tokens", "fast", "asked"),
    [
        (3000, "qwen/qwen3.8-27b", "groq"),
        (200, "qwen/qwen3.8-27b", "cloudflare"),  # A short answer is there in a moment.
        (3000, "openai/gpt-oss-120b", "cloudflare"),  # It would not get this job anyway.
    ],
)
def test_the_pool_waits_once_and_only_for_one_that_would_get_the_job(
    production_db: Session, monkeypatch: pytest.MonkeyPatch, tokens: int, fast: str, asked: str
) -> None:
    pool = InferenceWorkerPool(production_db, {"cloudflare": "cloudflare", "groq": "groq"})
    pauses: list[float] = []
    sent: list[str] = []
    limiter = pool.rate_limiter
    limiter.record_rate_limit(provider_type="groq", model_id=fast, retry_after_seconds=12.0)

    async def sleep(seconds: float) -> None:
        pauses.append(seconds)
        limiter._cooldowns.clear()
        production_db.query(RateLimitEvent).delete()

    async def execute(self: object, *, adapter: str, **_rest: object) -> object:
        sent.append(adapter)
        return SimpleNamespace(usage=SimpleNamespace(total_tokens=1), duration_seconds=1.0)

    monkeypatch.setattr("app.inference.worker_pool.asyncio.sleep", sleep)
    monkeypatch.setattr(InferenceWorkerPool, "_execute_single", execute)
    asyncio.run(pool.execute_routed(
        requirement=RoutingRequirement(task_type="code_generation", max_output_tokens=tokens),
        messages=[ChatMessage(role="user", content="Write it.")],
        models=[_hosted("cloudflare", "@cf/qwen/qwen3.8-27b"), _hosted("groq", fast)],
    ))  # fmt: skip
    assert sent == [asked] and len(pauses) == (asked == "groq")
    assert production_db.query(RoutingDecision).count() == 1, "the first choice was none"


def _refused(
    db: Session, model: str, kind: str, ago: list[float], provider: str = "openrouter"
) -> None:
    for seconds in ago:
        db.add(
            RateLimitEvent(
                provider_type=provider, model_id=model, limit_type=kind, response_code=429,
                retry_after_seconds=5.0, snapshot_json={},
                observed_at=datetime.now(UTC) - timedelta(seconds=seconds),
            )
        )  # fmt: skip
    db.commit()


def _pause(db: Session, model: str) -> float:
    until = RateLimiter(db).cooldown_until("openrouter", model)
    return 0.0 if until is None else (until - datetime.now(UTC)).total_seconds()


def test_who_refuses_again_and_again_is_asked_less_and_less(production_db: Session) -> None:
    # Six refusals in five minutes, each with "try again in 5 seconds". A free plan counts them.
    _refused(production_db, "full", UPSTREAM, [300, 200, 120, 60, 30, 1])
    assert 150 < _pause(production_db, "full") < 160
    assert _pause(production_db, "another") == 0, "whoever else runs models there is not full"


@pytest.mark.parametrize("before", [120, 7])
def test_an_answer_in_between_begins_anew(production_db: Session, before: int) -> None:
    """Whoever waits exactly until the pause is over gets an answer, and then the next limit."""
    _refused(production_db, "full", UPSTREAM, [300, 200, before, 1])
    production_db.add(
        WorkerRun(
            provider_type="openrouter", model_id="full", request_id="well",
            routing_mode="free_only", execution_status="completed", duration_seconds=2.0,
            completion_tokens=50, completed_at=datetime.now(UTC) - timedelta(seconds=before - 5),
        )
    )  # fmt: skip
    production_db.commit()
    assert 0 < _pause(production_db, "full") < 5.1


@pytest.mark.parametrize(
    ("provider", "third_rests"), [("gemini", False), ("openrouter", True)]
)
@pytest.mark.parametrize("kind", ["today", "429"])
def test_two_used_up_models_say_nothing_about_a_third_with_its_own_limit(
    provider: str, third_rests: bool, kind: str, production_db: Session
) -> None:
    """Two of six models of Google were used up, and the work stopped for an hour with four free."""
    limits = RateLimiter(production_db)
    for model in ("one", "two"):
        limits.record_rate_limit(
            provider_type=provider, model_id=model, limit_type=kind, response_code=429,
            retry_after_seconds=3000.0,
        )  # fmt: skip
    for rate_limiter in (limits, RateLimiter(production_db)):  # Another window reads it, too.
        assert rate_limiter.cooldown_until(provider, "one") is not None
        assert (rate_limiter.cooldown_until(provider, "three") is not None) is third_rests


def test_what_is_about_the_whole_provider_still_holds_for_each_model(
    production_db: Session,
) -> None:
    limits = RateLimiter(production_db)
    limits.record_rate_limit(
        provider_type="gemini", model_id=None, limit_type="refused", response_code=403,
        retry_after_seconds=900.0,
    )  # fmt: skip
    assert RateLimiter(production_db).cooldown_until("gemini", "three") is not None


def test_two_models_at_the_limit_of_the_account_rest_all(production_db: Session) -> None:
    _refused(production_db, "one", "429", [1])
    _refused(production_db, "two", "429", [1])
    assert _pause(production_db, "third") > 0


def test_the_grown_pause_of_one_is_not_the_pause_of_all(production_db: Session) -> None:
    _refused(production_db, "full", "429", [64, 58, 47, 26])  # Each right after its pause.
    _refused(production_db, "two", "429", [1])
    assert _pause(production_db, "full") > 10
    assert _pause(production_db, "third") == 0, "nobody has asked that one"


def _hosted(provider: str, model: str) -> ModelProfileInfo:
    return ModelProfileInfo(
        provider_type=provider, model_id=model, display_name=model, context_limit=128_000,
        execution_location="hosted", cost_classification=CostClassification.FREE_TIER_VERIFIED,
        privacy_tier="hosted",
    )  # fmt: skip


def test_the_small_ration_of_a_day_is_kept_for_writing(production_db: Session) -> None:
    router = InferenceRouter(production_db)
    both = [_hosted("cloudflare", "@cf/qwen/qwen3.8-27b"), _hosted("groq", "openai/gpt-oss-120b")]

    def chosen(task_type: str) -> str:
        plan = router.route(
            RoutingRequirement(task_type=task_type, max_output_tokens=500), models=both
        )
        assert plan.selected is not None
        return plan.selected.provider_type

    assert chosen("repository_analysis") == "groq"
    assert chosen("code_generation") == "cloudflare"


def test_tools_on_top_do_not_make_a_change_too_large_for_everybody(
    production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The answer was promised all the room up to the limit. Then came the tools on top."""
    pool = InferenceWorkerPool(production_db, {"groq": object()}, tokens_per_byte=0.4)
    sent, words = [], 1500
    most = pool.config.paid_api_usage.per_request_max_tokens

    async def execute(self: object, *, request: object, **_rest: object) -> object:
        sent.append(request.max_output_tokens)
        return SimpleNamespace(usage=SimpleNamespace(total_tokens=1), duration_seconds=1.0)

    monkeypatch.setattr(InferenceWorkerPool, "_execute_single", execute)
    tool = ToolDefinition(name="look", description="Read it. " * 60)
    _response, plan = asyncio.run(pool.execute_routed(
        requirement=RoutingRequirement(
            task_type="code_generation", input_tokens_estimate=3000, whole_files=True,
            max_output_tokens=most - 3000, least_output_tokens=1500,
        ),
        messages=[ChatMessage(role="user", content="word " * words)],
        models=[_hosted("groq", "qwen/qwen3.8-27b")],
        tools=[tool],
    ))  # fmt: skip
    assert plan.selected is not None and 1500 < sent[0] < 5000


def test_a_named_repair_goes_to_a_model_that_may_not_write_whole_programs(
    production_db: Session
) -> None:
    router = InferenceRouter(production_db)
    good, usual = _hosted("groq", "qwen/qwen3.8-27b"), _hosted("groq", "openai/gpt-oss-120b")

    def chosen(models: list[ModelProfileInfo], *, repairs: bool) -> str | None:
        wish = RoutingRequirement(task_type="code_generation", max_output_tokens=500,
                                  repairs=repairs)  # fmt: skip
        plan = router.route(wish, models=models)
        return plan.selected.model_id if plan.selected is not None else None

    assert chosen([usual], repairs=False) is None
    assert chosen([usual], repairs=True) == usual.model_id
    assert chosen([usual, good], repairs=True) == good.model_id, "the better one comes first"
    small = _hosted("groq", "openai/gpt-oss-20b")
    assert chosen([small], repairs=True) is None


def _local(model: str, size: str) -> ModelProfileInfo:
    return ModelProfileInfo(
        provider_type="ollama", model_id=model, display_name=model, context_limit=128_000,
        execution_location="local", cost_classification=CostClassification.FREE_LOCAL,
        privacy_tier="local", parameter_size=size, size_bytes=2_648_593_216,
    )  # fmt: skip


@pytest.fixture
def three_sessions(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("AGENTOS_LOCAL_SESSIONS", "3")
    monkeypatch.setenv("AGENTOS_LOCAL_MODEL", "qwen3.5-text:4b")
    monkeypatch.setenv("AGENTOS_LOCAL_MODEL_GB", "3.6")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _who(db: Session, **wish: object) -> str:
    models = [_hosted("groq", "openai/gpt-oss-120b"), _hosted("groq", "qwen/qwen3.8-27b"),
              _local("qwen3.5-text:4b", "4.2B")]  # fmt: skip
    plan = InferenceRouter(db).route(
        RoutingRequirement(**{"max_output_tokens": 500, **wish}), models=models
    )
    assert plan.selected is not None
    return plan.selected.provider_type


def test_with_local_sessions_small_jobs_stay_on_this_mac(
    production_db: Session, three_sessions: None
) -> None:
    assert _who(production_db, task_type="repository_analysis") == "ollama"
    assert _who(production_db, task_type="general_reasoning", timeout_seconds=12.0) == "groq"
    assert _who(production_db, task_type="code_generation") == "groq", "it writes no programs"
    assert _who(production_db, task_type="making", whole_files=True) == "groq"
    assert places_of(production_db, "ollama") == 3
    limits = AdaptiveResourceManager(memory_probe=lambda: 8000.0)
    held = [
        limits.admit(ExecutionCategory.LOCAL_OLLAMA, provider_type="ollama", model_id="m").admitted
        for _ in range(4)
    ]
    assert held == [True, True, True, False]


def test_another_local_model_does_not_take_its_place(
    production_db: Session, three_sessions: None
) -> None:
    """The good one had no room for a moment, and an old one of 2 billion did its jobs."""
    models = [_hosted("groq", "openai/gpt-oss-120b"), _local("gemma:2b", "3B")]
    wish = RoutingRequirement(task_type="repository_analysis", max_output_tokens=500)
    chosen = InferenceRouter(production_db).route(wish, models=models).selected
    assert chosen is not None and chosen.provider_type == "groq"


def test_the_named_local_model_gets_more_time(three_sessions: None) -> None:
    wish = RoutingRequirement(timeout_seconds=60.0)
    assert _time_for(wish, "qwen3.5-text:4b") == 150.0 and _time_for(wish, "gemma3:1b") == 60.0


def test_without_that_setting_nothing_changes(production_db: Session) -> None:
    assert _who(production_db, task_type="repository_analysis") == "groq"
    assert places_of(production_db, "ollama") == 1
    assert OllamaConfig().max_model_bytes == 1_610_612_736 and OllamaConfig().max_concurrency == 1
