"""What happens when a free provider fails: it is recorded, the right one rests, another one works.

The providers are played by a real HTTP server on this Mac, so every failure is one that the real
clients see: a closed port, a connection that breaks off, silence, or an answer that is none.
"""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from app.database.models import (
    ModelUsageSnapshot,
    Provider,
    RateLimitEvent,
    RoutingDecision,
    WorkerRun,
)
from app.delegation.service import DelegationService
from app.inference import worker_pool
from app.inference.base import InferenceError, InferenceProvider
from app.inference.failures import refuses_the_key, transport_failure
from app.inference.free_models import approved_models
from app.inference.limit_times import seconds_until, until_the_next_day
from app.inference.provider_health import pauses
from app.inference.providers.cloudflare.adapter import CloudflareWorkersAIProvider
from app.inference.providers.gemini.adapter import GeminiInferenceProvider
from app.inference.providers.groq.adapter import GroqInferenceProvider
from app.inference.providers.nvidia_nim.adapter import NvidiaNIMInferenceProvider
from app.inference.providers.ollama.adapter import OllamaInferenceProvider
from app.inference.providers.openrouter.adapter import OpenRouterInferenceProvider
from app.inference.providers.sambanova.adapter import SambaNovaInferenceProvider
from app.inference.rate_limiter import LONGEST_PAUSE, RateLimiter
from app.inference.registry import InferenceModelRegistry
from app.inference.schemas.capability import BudgetPolicy, RoutingMode
from app.inference.schemas.request import ChatMessage, InferenceRequest, RoutingRequirement
from app.inference.schemas.response import InferenceResponse
from app.inference.schemas.usage import RateLimitSnapshot
from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError
from app.tests.test_free_models import allow, hosted
from app.tests.test_workflow_end_to_end import Terminal

ANSWER = {
    "choices": [
        {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "Yes."}}
    ],
    "usage": {
        "prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17,
        "prompt_tokens_details": {"cached_tokens": 8},
    },
}  # fmt: skip
GOOGLE_REFUSES = {
    "error": {
        "code": 400,
        "message": "API key not valid. Please pass a valid API key.",
        "status": "INVALID_ARGUMENT",
        "details": [{"reason": "API_KEY_INVALID", "domain": "googleapis.com"}],
    }
}
# The first one has the best models, so it is asked first.
FIRST, SECOND = "sambanova", "openrouter"
KINDS = {
    "sambanova": SambaNovaInferenceProvider,
    "openrouter": OpenRouterInferenceProvider,
    "nvidia_nim": NvidiaNIMInferenceProvider,
}


class Providers:
    """All providers behind one address. ``says`` holds what each of them does next."""

    def __init__(self) -> None:
        self.says: dict[str, object] = {}
        self.asked: list[tuple[str, str]] = []
        self.over = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: object) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                name = self.path.split("/")[1]
                outer.asked.append((name, body.get("model", "")))
                said = outer.says.get(name, ANSWER)
                if said == "silence":
                    outer.over.wait(20)
                    return
                status, headers, sent = said if isinstance(said, tuple) else (200, {}, said)
                data = sent if isinstance(sent, bytes) else json.dumps(sent).encode()
                self.send_response(status)
                for key, value in {"Content-Length": str(len(data)), **headers}.items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(data)
                self.close_connection = True

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def names(self) -> list[str]:
        """Who was asked since the last look."""
        found, self.asked = [name for name, _model in self.asked], []
        return found


@pytest.fixture
def there() -> Iterator[Providers]:
    providers = Providers()
    yield providers
    providers.over.set()
    providers.server.shutdown()
    providers.server.server_close()


def nobody_listens() -> str:
    """An address where no program answers."""
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{taken.getsockname()[1]}"


def adapter(name: str, url: str) -> InferenceProvider:
    client = httpx.AsyncClient(base_url=f"{url}/{name}")
    if name == "cloudflare":
        return CloudflareWorkersAIProvider(api_token="t", account_id="a", client=client)
    return KINDS[name](api_key="made-up", client=client)


QUESTION = [ChatMessage(role="user", content="Is it so?")]


def wish(seconds: float = 5.0) -> RoutingRequirement:
    return RoutingRequirement(
        task_type="general_reasoning", max_output_tokens=512, timeout_seconds=seconds,
        complexity="high",  # So that how good a model is decides who is asked first.
        budget_policy=BudgetPolicy.FREE_ONLY, mode=RoutingMode.FREE_ONLY,
    )  # fmt: skip


class Team:
    """Two providers with three models each, and a new pool for each step, as in real work."""

    def __init__(self, db: Session, there: Providers) -> None:
        self.db, self.there = db, there
        registry = InferenceModelRegistry(db)
        for name, size in ((FIRST, "405b"), (SECOND, "1b")):
            for number in range(3):
                price = "free_tier_unverified" if name == SECOND else "unknown"
                info = hosted(
                    name, f"m{number}-{size}", parameter_size=size.upper(),
                    cost_classification=price,
                )  # fmt: skip
                registry.upsert_model(info)
            allow(db, name, *(f"m{number}-{size}" for number in range(3)))
        self.urls = {FIRST: there.url, SECOND: there.url}
        self.adapters: dict[str, InferenceProvider] = {}

    def pool(self) -> InferenceWorkerPool:
        adapters = {n: self.adapters.get(n) or adapter(n, url) for n, url in self.urls.items()}
        return InferenceWorkerPool(self.db, adapters)

    async def step(self, seconds: float = 5.0, **more: object) -> InferenceResponse:
        reply, _plan = await self.pool().execute_routed(
            requirement=wish(seconds), messages=QUESTION, **more
        )
        return reply

    def later(self, seconds: float) -> None:
        """As if all of it had happened so much earlier."""
        for row in self.db.query(RateLimitEvent):
            row.observed_at -= timedelta(seconds=seconds)
        for run in self.db.query(WorkerRun):
            run.created_at -= timedelta(seconds=seconds)
            if run.completed_at is not None:
                run.completed_at -= timedelta(seconds=seconds)
        self.db.commit()

    def failed(self) -> list[tuple[str, str | None]]:
        runs = self.db.query(WorkerRun).order_by(WorkerRun.created_at)
        return [
            (r.provider_type, r.error_code) for r in runs if r.execution_status != "completed"
        ]

    def rests(self) -> list[tuple[str, str | None, int]]:
        """Who rests, and for how many seconds."""
        now = datetime.now(UTC)
        return [
            (p.provider_type, p.model_id, round((p.until - now).total_seconds()))
            for p in pauses(self.db)
        ]

    def health(self, name: str) -> tuple[str, str]:
        self.db.expire_all()
        row = self.db.query(Provider).filter_by(provider_type=name).one()
        return row.health_status, row.authentication_status


@pytest.fixture
def team(production_db: Session, there: Providers) -> Team:
    return Team(production_db, there)


# -- the eight cases of "Provider failures" --------------------------------------------------------


async def test_a_provider_that_is_not_there(team: Team, there: Providers) -> None:
    team.urls[FIRST] = nobody_listens()
    reply = await team.step(max_fallbacks=1)
    assert reply.provider_type == SECOND, "also if there is only one try"
    assert team.failed() == [(FIRST, "connection_error")], "its other models are not asked"
    [(name, model, seconds)] = team.rests()
    assert (name, model) == (FIRST, None) and 25 <= seconds <= 30
    assert team.health(FIRST)[0] == "OFFLINE"
    outcomes = [row.outcome_json for row in team.db.query(RoutingDecision)]
    assert {"connection_error"} == {item["error"] for item in outcomes if "error" in item}

    await team.step()
    assert len(team.failed()) == 1, "the next step does not try it again"
    longer = []
    for wait in (31, 121, 301):  # Asked again after each pause, and still not there.
        team.later(wait)
        await team.step()
        longer.append(team.rests()[0][2])
    assert [round(seconds, -1) for seconds in longer] == [120, 300, 300], longer

    team.later(301)
    team.urls[FIRST] = there.url
    assert (await team.step()).provider_type == FIRST, "it is back, and nobody has to tell"
    assert team.health(FIRST) == ("HEALTHY", "AUTHENTICATED") and team.rests() == []


async def test_a_provider_whose_models_all_fail_does_not_use_up_the_tries(
    team: Team, there: Providers
) -> None:
    there.says[FIRST] = (503, {}, {"error": {"message": "Service unavailable"}})
    reply = await team.step()
    assert reply.provider_type == SECOND
    assert len({model for name, model in there.asked if name == FIRST}) == 2, "not all three"
    assert {name for name, _model, _seconds in team.rests()} == {FIRST}


async def test_a_request_that_gets_no_answer_in_time(
    team: Team, there: Providers, monkeypatch: pytest.MonkeyPatch
) -> None:
    there.says[FIRST] = "silence"
    began = time.monotonic()
    reply = await team.step(seconds=0.4)
    assert reply.provider_type == SECOND and time.monotonic() - began < 5
    assert team.failed() == [(FIRST, "timeout")] * 2, "after two models another one is asked"
    assert [(name, seconds > 50) for name, _model, seconds in team.rests()] == [(FIRST, True)] * 2
    run = team.db.query(WorkerRun).filter_by(error_code="timeout").first()
    assert "did not answer within" in run.error_message


@pytest.mark.parametrize("sent", [b"<html>Sign in to the network</html>", b'{"choices": [', b""])
async def test_an_answer_that_cannot_be_read(sent: bytes, team: Team, there: Providers) -> None:
    there.says[FIRST] = (200, {}, sent)
    reply = await team.step()
    assert reply.provider_type == SECOND
    assert team.failed() == [(FIRST, "bad_response")] * 2
    assert [name for name, _model, _seconds in team.rests()] == [FIRST, FIRST]
    there.names()
    await team.step()
    assert there.names().count(FIRST) == 1, "only the model that was not asked yet"


async def test_an_answer_that_breaks_off(team: Team, there: Providers) -> None:
    whole = json.dumps(ANSWER).encode()
    there.says[FIRST] = (200, {"Content-Length": str(len(whole))}, whole[:60])
    reply = await team.step()
    assert reply.provider_type == SECOND and reply.content == "Yes."
    assert team.failed() == [(FIRST, "connection_error")]
    assert team.rests()[0][:2] == (FIRST, None)

    # Cut off by the room for the answer: that is no failure of the provider, but it is told.
    cut_off = {**ANSWER["choices"][0], "finish_reason": "length"}
    there.says[SECOND] = {**ANSWER, "choices": [cut_off]}
    assert (await team.step()).finish_reason == "length"


async def test_a_limit_of_the_minute(team: Team, there: Providers) -> None:
    there.says[FIRST] = (429, {"Retry-After": "20"}, {"error": {"message": "Too many requests"}})
    reply = await team.step()
    assert reply.provider_type == SECOND
    assert {code for _name, code in team.failed()} == {"rate_limited"}
    assert all(name == FIRST and 15 <= seconds <= 20 for name, _model, seconds in team.rests())
    there.names()
    await team.step()
    assert there.names() == [SECOND]
    there.says.pop(FIRST)
    team.later(41)
    assert (await team.step()).provider_type == FIRST


async def test_the_quota_of_the_day_is_used_up(team: Team, there: Providers) -> None:
    team.urls[FIRST] = nobody_listens()  # So that OpenRouter is asked.
    ends = datetime.now(UTC) + timedelta(hours=5)
    headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(ends.timestamp() * 1000))}
    said = {"message": "Rate limit exceeded: free-models-per-day.", "code": 429}
    there.says[SECOND] = (429, {}, {"error": {**said, "metadata": {"headers": headers}}})
    with pytest.raises(InferenceError, match="free-models-per-day"):
        await team.step()
    assert there.names() == [SECOND], "one limit for all of its free models"
    rests = {name: seconds for name, _model, seconds in team.rests()}
    assert rests[SECOND] == pytest.approx(LONGEST_PAUSE, abs=5)
    team.later(301)
    team.urls[FIRST] = there.url
    assert (await team.step()).provider_type == FIRST
    assert there.names() == [FIRST], "not asked in vain"


async def test_the_last_request_of_the_day_is_believed(team: Team, there: Providers) -> None:
    """The answer itself says that none is left. The next request would only be refused."""
    left = {"x-ratelimit-limit-requests-day": "50", "x-ratelimit-remaining-requests-day": "0"}
    there.says[FIRST] = (200, left, ANSWER)
    assert (await team.step()).model_id != (await team.step()).model_id
    used = {model for _name, model in there.asked}
    assert len(used) == 2 and {model for _n, model, _s in team.rests()} in (used, {None})


async def test_a_key_that_ends_during_the_work(team: Team, there: Providers) -> None:
    assert (await team.step()).provider_type == FIRST
    there.says[FIRST] = (401, {}, {"error": {"message": "Unauthorized"}})
    there.names()
    reply = await team.step(max_fallbacks=1)
    assert reply.provider_type == SECOND and there.names() == [FIRST, SECOND]
    assert team.failed() == [(FIRST, "invalid_api_key")]
    [(name, model, seconds)] = team.rests()
    assert (name, model) == (FIRST, None) and seconds > 800, "the whole provider, and not a model"
    assert team.health(FIRST) == ("DEGRADED", "UNAUTHENTICATED")
    await team.step()
    assert there.names() == [SECOND]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"error": {"code": 502, "message": "Upstream failed"}}, "api_error"),
        ({"error": "something went wrong"}, "bad_response"),
        ({"success": False, "errors": [{"code": 7003, "message": "No route"}]}, "bad_response"),
        ({"choices": [{"error": {"code": 502, "message": "x"}, "message": {"content": "Y"}}]},
         "api_error"),
        ({"choices": [{"text": "Yes."}]}, "bad_response"),
        ({"choices": []}, "bad_response"),
        ({"result": "Yes."}, "bad_response"),
        (["Yes."], "bad_response"),
    ],
)  # fmt: skip
async def test_an_error_that_comes_as_a_success(
    body: object, code: str, team: Team, there: Providers
) -> None:
    there.says[FIRST] = body
    reply = await team.step()
    assert reply.provider_type == SECOND and reply.content == "Yes."
    assert team.failed() == [(FIRST, code)] * 2, "no run counts as a completed, empty answer"
    assert [name for name, _model, _seconds in team.rests()] == [FIRST, FIRST]


@pytest.mark.parametrize("error", [{"code": 502, "message": "x"}, {"message": "x"}])
async def test_a_failed_answer_that_costs_something_ends_the_approval(
    error: dict, team: Team, there: Providers
) -> None:
    """It was allowed as free. That it broke off does not make it so."""
    broken = {"error": error, "message": {"content": "Yes, bec"}}
    there.says[SECOND] = {"choices": [broken], "usage": {"cost": 0.002}}
    team.urls[FIRST] = nobody_listens()
    before = len(approved_models(team.db))
    with pytest.raises(InferenceError):
        await team.step(max_fallbacks=1)
    assert there.names() == [SECOND], "it is not tried again, which would cost more"
    assert len(approved_models(team.db)) == before - 1
    run = team.db.query(WorkerRun).filter_by(provider_type=SECOND).one()
    assert run.actual_cost == 0.002 and run.execution_status == "failed"


@pytest.mark.parametrize("trouble", [{"error": "something went wrong"}, (503, {}, {})])
async def test_who_wrote_it_corrects_it_if_all_others_fail(
    trouble: object, team: Team, there: Providers
) -> None:
    """Nobody else can put its mistake right now. Without this a senior does all of it."""
    there.says[FIRST] = trouble
    wrong = [{"provider_type": SECOND, "model_id": f"m{number}-1b"} for number in range(3)]
    reply, _plan = await DelegationService._ask(team.pool(), wrong, wish(), QUESTION, None, "again")
    assert reply.provider_type == SECOND
    assert set(there.names()) == {FIRST, SECOND}, "the others were asked before"


# -- every adapter gives a failure the same name ---------------------------------------------------


def question(model: str = "m", seconds: float = 0.4) -> InferenceRequest:
    return InferenceRequest(
        model_id=model, messages=[ChatMessage(role="user", content="x")], timeout_seconds=seconds
    )


@pytest.mark.parametrize("name", [*KINDS, "cloudflare"])
async def test_all_http_adapters_name_a_failure_alike(name: str, there: Providers) -> None:
    async def code(said: object, url: str = there.url) -> str:
        there.says[name] = said
        with pytest.raises(InferenceError) as failed:
            await adapter(name, url).generate(question())
        return failed.value.info.code

    assert await code(None, nobody_listens()) == "connection_error"
    assert await code("silence") == "timeout"
    assert await code((401, {}, {})) == "invalid_api_key"
    assert await code((400, {}, GOOGLE_REFUSES)) == "invalid_api_key"
    assert await code((400, {}, {"error": {"message": "max_tokens is too large"}})) == "api_error"
    assert await code({"error": {"type": "rate_limit_exceeded"}}) == "rate_limited"
    assert await code({"error": {"message": "?"}}) == "bad_response"
    assert await code((200, {"Content-Encoding": "gzip"}, b"no gzip")) == "bad_response"
    assert await code((500, {}, {"success": False, "errors": []})) == "api_error"
    there.says[name] = {**ANSWER, "success": True, "errors": []}  # An empty list is no error.
    usage = (await adapter(name, there.url).generate(question())).usage
    assert usage.prompt_tokens == 12 and usage.cached_input_tokens == 8


class APIConnectionError(Exception):
    """As the package of Groq names it. It has no status code."""


class APITimeoutError(APIConnectionError):
    pass


def like_groq(outcome: object) -> GroqInferenceProvider:
    async def create(**_kwargs: object) -> object:
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(headers={}, parse=lambda: outcome)

    raw = SimpleNamespace(create=create)
    completions = SimpleNamespace(with_raw_response=raw)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return GroqInferenceProvider(api_key="made-up", client=client)


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        (APITimeoutError("Request timed out."), "timeout"),
        (APIConnectionError("Connection error."), "connection_error"),
        (SimpleNamespace(choices=None, error={"message": "x"}), "bad_response"),
        (SimpleNamespace(choices=[]), "bad_response"),
    ],
)
async def test_groq_is_understood_without_its_package(
    outcome: object, code: str, team: Team
) -> None:
    InferenceModelRegistry(team.db).upsert_model(hosted("groq", "best-700b", parameter_size="700B"))
    allow(team.db, "groq", "best-700b")
    team.urls["groq"], team.adapters["groq"] = "", like_groq(outcome)
    assert (await team.step()).provider_type == FIRST
    assert team.failed() == [("groq", code)]
    assert [(name, model) for name, model, _seconds in team.rests()] == [
        ("groq", None if code == "connection_error" else "best-700b")
    ], "without a pause it is the first one again at every step"


class ClientError(Exception):
    """As the package of Google writes it."""

    def __init__(self, code: int, details: dict) -> None:
        super().__init__(f"{code} {details['error']['status']}. {details}")
        self.code, self.details = code, details


async def test_google_refuses_a_key_with_http_400(team: Team) -> None:
    asked: list[str] = []

    async def generate_content(*, model: str, **_kwargs: object) -> object:
        asked.append(model)
        raise ClientError(400, GOOGLE_REFUSES)

    models = SimpleNamespace(generate_content=generate_content)
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    registry = InferenceModelRegistry(team.db)
    for name in ("one-700b", "two-700b"):
        registry.upsert_model(hosted("gemini", name, parameter_size="700B"))
    allow(team.db, "gemini", "one-700b", "two-700b")
    team.urls["gemini"] = ""
    team.adapters["gemini"] = GeminiInferenceProvider(api_key="made-up", client=client)
    assert (await team.step()).provider_type == FIRST
    assert len(asked) == 1 and team.failed() == [("gemini", "invalid_api_key")]
    assert team.rests()[0][:2] == ("gemini", None)
    await team.step()
    assert len(asked) == 1, "no other model of it, and not again"


class UnknownApiResponseError(ValueError):
    """As the package of Google names an answer that is no JSON."""


@pytest.mark.parametrize(
    ("error", "code"),
    [(ValueError("1 validation error for Schema"), "api_error"),
     (UnknownApiResponseError("Failed to parse response as JSON"), "bad_response")],
)  # fmt: skip
async def test_a_request_that_the_google_package_refuses_is_our_own_fault(
    error: Exception, code: str, team: Team
) -> None:
    """It checks a request before it sends it. The model rested up to an hour for that."""

    async def generate_content(**_kwargs: object) -> object:
        raise error

    client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
    )
    InferenceModelRegistry(team.db).upsert_model(hosted("gemini", "a-700b", parameter_size="700B"))
    allow(team.db, "gemini", "a-700b")
    team.urls["gemini"] = ""
    team.adapters["gemini"] = GeminiInferenceProvider(api_key="made-up", client=client)
    assert (await team.step()).provider_type == FIRST
    assert team.failed() == [("gemini", code)]
    assert [name for name, *_ in team.rests()] == ([] if code == "api_error" else ["gemini"])


async def test_google_says_nothing_because_it_did_not_take_the_request() -> None:
    async def refuse(**_kwargs: object) -> object:
        feedback = SimpleNamespace(block_reason="SAFETY")
        return SimpleNamespace(text=None, candidates=None, prompt_feedback=feedback)

    models = SimpleNamespace(generate_content=refuse)
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    with pytest.raises(InferenceError) as failed:
        await GeminiInferenceProvider(api_key="made-up", client=client).generate(question())
    assert failed.value.info.code == "blocked" and "SAFETY" in failed.value.info.message


@pytest.mark.parametrize("name", ["groq", "gemini"])
async def test_the_real_packages_are_understood(name: str, there: Providers) -> None:
    """Only where they are installed. Their own names for a failure are not made up here."""

    def real(url: str) -> InferenceProvider:
        if name == "groq":
            groq = pytest.importorskip("groq")
            client = groq.AsyncGroq(api_key="made-up", base_url=f"{url}/groq", max_retries=0)
            return GroqInferenceProvider(api_key="made-up", client=client)
        genai = pytest.importorskip("google.genai")
        client = genai.Client(api_key="made-up", http_options={"base_url": f"{url}/gemini"})
        return GeminiInferenceProvider(api_key="made-up", client=client)

    async def code(said: object, url: str = there.url) -> str:
        there.says[name] = said
        with pytest.raises(InferenceError) as failed:
            await real(url).generate(question())
        return failed.value.info.code

    assert await code(None, nobody_listens()) == "connection_error"
    assert await code((400, {}, GOOGLE_REFUSES)) == "invalid_api_key"
    assert await code((401, {}, {"error": {"message": "x", "status": "X"}})) == "invalid_api_key"
    assert await code({"error": {"message": "something went wrong"}}) == "bad_response"
    if name == "groq":  # The other package has no time limit. The pool ends it.
        assert await code("silence") == "timeout"
        there.says[name] = ANSWER
        assert (await real(there.url).generate(question())).usage.cached_input_tokens == 8
        return
    assert await code(b"<html>") == "bad_response"
    there.says[name] = {
        "candidates": [{"content": {"parts": [{"text": "Yes."}]}, "finishReason": "STOP"}],
        "usageMetadata": {
            "promptTokenCount": 9, "cachedContentTokenCount": 4, "totalTokenCount": 11,
        },
    }  # fmt: skip
    assert (await real(there.url).generate(question())).usage.cached_input_tokens == 4


async def test_ollama_that_does_not_run_costs_no_try_and_no_pause(team: Team) -> None:
    client = httpx.AsyncClient(base_url=nobody_listens())
    for name in ("tiny:1b", "other:1b"):
        small = hosted(
            "ollama", name, execution_location="local", privacy_tier="local",
            cost_classification="free_local", size_bytes=800_000_000, parameter_size="1B",
            context_limit=8192,
        )  # fmt: skip
        InferenceModelRegistry(team.db).upsert_model(small)
    team.urls = {"ollama": "", SECOND: team.there.url}
    team.adapters["ollama"] = OllamaInferenceProvider(client=client)
    models = InferenceModelRegistry(team.db).list_models()
    first = [m.model_copy(update={"quality_score": 100.0}) for m in models if m.size_bytes]
    models = first + [m for m in models if m.provider_type == SECOND]
    reply = await team.step(models=models, max_fallbacks=1)
    assert reply.provider_type == SECOND
    assert team.failed() == [("ollama", "connection_error")], "once, and not for each model"
    assert team.rests() == [], "it can be started at any moment"


class BadRequestError(Exception):
    """As the package of Groq raises it."""

    status_code = 400

    def __init__(self, body: dict) -> None:
        super().__init__(f"Error code: 400 - {body}")
        self.body = body


async def test_a_task_about_keys_is_no_refused_key(team: Team) -> None:
    """A provider can repeat a part of what it was sent, or of what the model wrote."""
    text = "Invalid value: 'say \"API key not valid\" if the key is wrong' for messages[0]"
    assert not refuses_the_key(json.dumps({"error": {"message": text, "code": 400}}))
    for said in ("API key expired. Renew it.", '{"error": "Invalid API key"}', [GOOGLE_REFUSES]):
        assert refuses_the_key(said), said
    assert transport_failure("groq", KeyError("choices"), 5) is None

    InferenceModelRegistry(team.db).upsert_model(hosted("groq", "best-700b", parameter_size="700B"))
    allow(team.db, "groq", "best-700b")
    written = '{"error": {"code": "invalid_api_key", "message": "Invalid API key"'
    no_json = {"message": "Failed to generate JSON.", "code": "json_validate_failed"}
    failed = BadRequestError({"error": {**no_json, "failed_generation": written}})
    team.urls["groq"], team.adapters["groq"] = "", like_groq(failed)
    await team.step()
    assert team.failed() == [("groq", "api_error")] and team.rests() == []
    assert team.health("groq")[1] != "UNAUTHENTICATED"
    refused = BadRequestError({"error": {"message": "x", "code": "invalid_api_key"}})
    with pytest.raises(InferenceError) as failure:
        await like_groq(refused).generate(question())
    assert failure.value.info.code == "invalid_api_key"


# -- limits that end by themselves -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("7.66s", 7.66), ("2m59.5s", 179.5), ("120ms", 0.12), ("1h2m", 3720), ("45", 45), ("0", 0),
     ("", None), (None, None), ("soon", None), ("-3", None), ("nan", None)],
)  # fmt: skip
def test_when_a_limit_ends(text: str | None, seconds: float | None) -> None:
    assert seconds_until(text) == (None if seconds is None else pytest.approx(seconds))
    in_ten_seconds = time.time() + 10
    for said in (f"{in_ten_seconds:.0f}", f"{in_ten_seconds * 1000:.0f}"):
        assert seconds_until(said) == pytest.approx(10, abs=1.5)


@pytest.mark.parametrize(
    ("provider", "at", "minutes"),
    [
        # A quarter past one in India is 23:45 the day before in California.
        ("gemini", datetime(2026, 12, 26, 7, 45, tzinfo=UTC), 15),
        ("gemini", datetime(2026, 7, 1, 6, 0, tzinfo=UTC), 60),  # In summer an hour earlier.
        ("gemini", datetime(2026, 3, 8, 8, 30, tzinfo=UTC), 22 * 60 + 30),  # A day of 23 hours.
        ("cloudflare", datetime(2026, 12, 26, 23, 50, tzinfo=UTC), 10),
        ("groq", datetime(2026, 12, 26, 23, 50, tzinfo=UTC), 59),  # Not known: an hour.
    ],
)
def test_a_new_day_begins_where_the_provider_is(provider: str, at: datetime, minutes: int) -> None:
    assert until_the_next_day(provider, at) == (minutes + 1) * 60


def test_a_used_up_minute_ends(production_db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.inference import rate_limiter

    passed = [0.0]

    class Now(datetime):
        @classmethod
        def now(cls, tz: object = None) -> datetime:
            return datetime.now(UTC) + timedelta(seconds=passed[0])

    monkeypatch.setattr(rate_limiter, "datetime", Now)
    for limits, ends in (
        ({"tpm_remaining": 0, "reset_tokens": "7.5s"}, 8),
        ({"tpm_remaining": 0}, 61),
        # Here Groq names the end of the day. A minute is over after a minute.
        ({"rpm_remaining": 0, "reset_requests": "23h"}, 61),
    ):
        passed[0] = 0.0
        limiter = RateLimiter(production_db)
        limiter.record_snapshot("groq", RateLimitSnapshot(**limits), model_id="m")
        free, why = limiter.is_available("groq", "m")
        assert not free and why.startswith("cooldown_until:"), "a word that every caller knows"
        assert limiter.is_available("groq", "other")[0], "a limit is one of a model"
        passed[0] = ends
        assert limiter.is_available("groq", "m") == (True, None), limits
    limiter.record_snapshot("groq", RateLimitSnapshot(tpm_remaining=5), model_id="m")
    assert limiter.is_available("groq", "m")[0]


# -- the daily limit of each provider --------------------------------------------------------------


@pytest.fixture
def command(production_db: Session, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    monkeypatch.setattr(cli, "db", lambda: production_db)

    async def none_here(**_kwargs: object) -> list:
        return []

    monkeypatch.setattr(cli, "discover_providers", none_here)

    def run(*words: str) -> tuple[int, str]:
        done = CliRunner().invoke(cli.app, list(words), env={"COLUMNS": "200"})
        return done.exit_code, " ".join(done.output.split())

    return run


def test_the_person_sets_the_daily_limit_of_one_provider(
    team: Team, there: Providers, command
) -> None:
    there.says[FIRST] = {**ANSWER, "usage": {"total_tokens": 5000}}
    asyncio.run(team.step())
    there.names()
    code, out = command("policy", "set", "--free-daily-tokens", f"{FIRST}=5200")
    assert code == 0 and f"{FIRST} 5,200 tokens" in out, out
    assert asyncio.run(team.step()).provider_type == SECOND and there.names() == [SECOND]
    command("policy", "set", "--free-daily-tokens", f"{FIRST}=200000", "--confirm")
    assert command("policy", "set", "--free-daily-requests", f"{FIRST}=1")[0] == 0
    assert asyncio.run(team.step()).provider_type == SECOND and there.names() == [SECOND]
    code, out = command("policy", "set", "--free-daily-requests", f"{FIRST}=1000")
    assert code == 2, "more than before needs a yes"
    code, out = command(
        "policy", "set", "--free-daily-tokens", f"{FIRST}=default",
        "--free-daily-requests", f"{FIRST}=1000", "--confirm",
    )  # fmt: skip
    assert code == 0 and f"{FIRST} 1,000 requests" in out, out
    assert asyncio.run(team.step()).provider_type == FIRST
    assert f"{FIRST} 1,000 requests" in command("policy", "show")[1]
    for wrong in ("ollama=5000", "groq", "groq=many", "groq=5"):
        code, out = command("policy", "set", "--free-daily-tokens", wrong, "--confirm")
        assert code == 2 and "groq" in out and "validation error" not in out, out
    assert "a number from 1,000 to 10,000,000, or groq=default" in out
    code, out = command("policy", "set", "--free-daily-tokens", "groq=300,000", "--confirm")
    assert code == 0 and "groq 300,000 tokens" in out, "as AgentOS writes it"


def test_the_status_says_who_rests_why_and_until_when(
    team: Team, there: Providers, command, tmp_path: Path
) -> None:
    limits = {"x-ratelimit-limit-requests-day": "1000", "x-ratelimit-remaining-requests-day": "990"}
    there.says[SECOND] = (200, limits, ANSWER)
    team.urls[FIRST] = nobody_listens()
    asyncio.run(team.step())
    code, out = command("providers", "status")
    assert code == 0 and "1 of 200" in out and "17 of 200,000" in out, out
    until = pauses(team.db)[0].until.astimezone()
    paused = f"{FIRST}, all models: paused until {until:%H:%M}, it could not be reached"
    assert paused in out and paused in Terminal(team.db, tmp_path).type("/providers")
    [row] = team.db.query(ModelUsageSnapshot)
    seen = row.observed_at.replace(tzinfo=UTC).astimezone()
    assert f"990 of 1,000 requests of the day left at {seen:%H:%M}, as it said itself" in out
    row.observed_at -= timedelta(hours=23)  # Its day may have begun anew since.
    today, seen = seen.date(), seen - timedelta(hours=23)
    # Shortly before midnight that is still the same day, and then no day is named.
    when = f"{seen:%H:%M}" if seen.date() == today else f"{seen:%d %b %H:%M}"
    assert f"left at {when}, as" in command("providers", "status")[1]
    team.later(120)
    there.says[FIRST] = (402, {}, {"error": {"message": "A payment method is required."}})
    team.urls[FIRST] = there.url
    asyncio.run(team.step())
    assert "it asks for a payment" in command("providers", "status")[1]
    models = InferenceModelRegistry(team.db).list_models(provider_type=FIRST)
    with pytest.raises(NoEligibleModelError):
        asyncio.run(team.step(models=models))


def test_the_status_without_any_free_provider(command) -> None:
    code, out = command("providers", "status")
    assert code == 0 and "No free provider is connected yet" in out
    assert "To connect one: agentos connect groq" in out, "without a name the command only fails"


async def test_cached_input_is_kept_with_the_usage(team: Team) -> None:
    await team.step()
    assert team.db.query(ModelUsageSnapshot).one().usage_json["cached_input_tokens"] == 8


def test_nothing_waits_long_for_a_connection() -> None:
    from app.inference.failures import CONNECT_SECONDS, timeouts

    assert timeouts(180).connect == CONNECT_SECONDS and timeouts(180).read == 180
    assert timeouts(2).connect == 2 and worker_pool.MOST_REFUSALS >= len(KINDS)
