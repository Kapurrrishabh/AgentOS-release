"""An overloaded model is left soon, and one that has begun may take its time. Before, an answer in
one piece said nothing for minutes: one refusal took 280 seconds, one good answer 480."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.inference.base import InferenceError
from app.inference.providers.gemini import adapter as gemini
from app.inference.providers.groq.adapter import GroqInferenceProvider
from app.inference.schemas.request import ChatMessage, InferenceRequest
from app.inference.worker_pool import is_overloaded
from app.tests.test_api_seniors import NAME, clock, senior  # noqa: F401
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_ladder import ALL, FIX, ladder  # noqa: F401
from app.tests.test_senior_handover import said
from app.tests.test_workflow_end_to_end import agents, repo  # noqa: F401


class ServerError(Exception):
    code = 503


def piece(text: str = "", thought: bool = False, end: str | None = None, **more: object) -> object:
    part = SimpleNamespace(text=text, thought=thought)
    content = SimpleNamespace(parts=[part] if text else None)
    return SimpleNamespace(
        candidates=[SimpleNamespace(content=content, finish_reason=end)], **more
    )


def google(*steps: object) -> tuple[gemini.GeminiInferenceProvider, dict]:
    """Numbers are seconds of silence, errors are raised, and all else is a piece of the answer."""
    seen: dict = {"closed": False}

    async def pieces() -> AsyncIterator[object]:
        try:
            for step in steps:
                if isinstance(step, (int, float)):
                    await asyncio.sleep(step)
                elif isinstance(step, Exception):
                    raise step
                else:
                    yield step
        finally:
            seen["closed"] = True

    async def generate_content_stream(**kwargs: object) -> AsyncIterator[object]:
        seen.update(kwargs)
        return pieces()

    models = SimpleNamespace(generate_content_stream=generate_content_stream)
    client = SimpleNamespace(aio=SimpleNamespace(models=models))
    return gemini.GeminiInferenceProvider(api_key="made-up", client=client), seen


def whole_task(first: float = 0.2) -> InferenceRequest:
    return InferenceRequest(
        model_id="gemini-4-x", messages=[ChatMessage(role="user", content="Do it")],
        max_output_tokens=65_000, first_sign_seconds=first, timeout_seconds=600,
    )  # fmt: skip


async def test_without_a_sign_of_life_it_is_left() -> None:
    provider, seen = google(5, piece("late"))
    began = time.monotonic()
    with pytest.raises(InferenceError) as failed:
        await provider.generate(whole_task())
    assert time.monotonic() - began < 2 and seen["closed"], "and the request is ended"
    assert is_overloaded(failed.value.info) and "no sign of life" in failed.value.info.message


async def test_who_has_begun_to_think_may_take_longer() -> None:
    usage = SimpleNamespace(
        prompt_token_count=10, candidates_token_count=5, total_token_count=40,
        cached_content_token_count=None,
    )  # fmt: skip
    provider, seen = google(
        piece("Let me see.", thought=True), 0.3, piece("FILE: a.py"), 0.3,
        piece("\nx = 1", end="STOP", usage_metadata=usage),
    )  # fmt: skip
    answer = await provider.generate(whole_task())
    assert answer.content == "FILE: a.py\nx = 1", "thoughts are no part of the answer"
    assert answer.finish_reason == "stop" and answer.usage.total_tokens == 40
    assert answer.usage.first_sign_seconds is not None and answer.usage.first_sign_seconds < 0.2
    assert seen["config"]["thinking_config"]["include_thoughts"] is True


async def test_who_stops_in_the_middle_is_left(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gemini, "MOST_QUIET", 0.2)
    provider, _ = google(piece("FILE: a.py"), 5, piece("never"))
    with pytest.raises(InferenceError) as failed:
        await provider.generate(whole_task())
    assert is_overloaded(failed.value.info) and "in the middle" in failed.value.info.message


async def test_a_refusal_and_a_cut_are_still_told_apart() -> None:
    provider, _ = google(ServerError("503 UNAVAILABLE. high demand"))
    with pytest.raises(InferenceError) as failed:
        await provider.generate(whole_task())
    assert failed.value.info.status_code == 503 and is_overloaded(failed.value.info)
    provider, _ = google(piece("FILE: a.py", end="MAX_TOKENS"))
    assert (await provider.generate(whole_task())).finish_reason == "length"
    blocked = SimpleNamespace(candidates=None, prompt_feedback=SimpleNamespace(block_reason="X"))
    provider, _ = google(blocked)
    with pytest.raises(InferenceError) as failed:
        await provider.generate(whole_task())
    assert failed.value.info.code == "blocked" and not is_overloaded(failed.value.info)


def test_only_a_whole_task_has_a_limit_for_the_first_sign(
    ladder, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    asked: list[tuple[int, float | None]] = []
    plain = GroqInferenceProvider.generate

    async def generate(self: GroqInferenceProvider, request: InferenceRequest) -> object:
        asked.append((request.max_output_tokens, request.first_sign_seconds))
        return await plain(self, request)

    monkeypatch.setattr(GroqInferenceProvider, "generate", generate)
    term, _client, _ = ladder(ALL)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert [first for room, first in asked if room > 8192] == [60.0], out
