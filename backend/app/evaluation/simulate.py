"""Providers that fail on purpose, so that no real quota is spent on it. They keep what they got."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from enum import StrEnum

from app.inference.base import InferenceError, InferenceProvider
from app.inference.failures import (
    KEY_REFUSED,
    TIMEOUT,
    UNREACHABLE,
    http_failure,
    odd_answer,
)
from app.inference.schemas.capability import CostClassification, ModelCapabilities
from app.inference.schemas.model import InferenceHealth, ModelProfileInfo
from app.inference.schemas.request import InferenceRequest
from app.inference.schemas.response import (
    InferenceErrorInfo,
    InferenceResponse,
    InferenceStreamChunk,
)
from app.inference.schemas.usage import ModelUsage
from app.models.provider import QuotaConfidence


class Act(StrEnum):
    ANSWER = "answer"
    OVERLOADED = "overloaded"
    LIMIT_MINUTE = "limit_minute"
    LIMIT_DAY = "limit_day"
    KEY_REFUSED = "key_refused"
    UNREACHABLE = "unreachable"
    SILENT = "silent"  # Not one sign of life until the time is up.
    BREAKS_OFF = "breaks_off"  # Began to answer, then the connection was gone.
    MALFORMED = "malformed"
    CUT_OFF = "cut_off"
    REFUSES = "refuses"  # The model itself says no. That is no failure of the provider.


class ScriptedProvider(InferenceProvider):
    """Plays ``acts`` one after the other, then the last one for ever."""

    def __init__(
        self,
        name: str,
        models: Sequence[str] = ("sim-1",),
        *,
        acts: Sequence[Act] = (Act.ANSWER,),
        answer: str = "Done.",
        hosted: bool = True,
        silent_seconds: float = 0.05,
    ) -> None:
        self.provider_type, self.models, self.answer = name, list(models), answer
        self.acts, self.hosted, self.silent_seconds = (
            list(acts) or [Act.ANSWER],
            hosted,
            silent_seconds,
        )
        self.got: list[InferenceRequest] = []

    def profile(self, model: str) -> ModelProfileInfo:
        place = "hosted" if self.hosted else "local"
        return ModelProfileInfo(
            provider_type=self.provider_type,
            model_id=model,
            display_name=model,
            context_limit=131_072,
            max_output=16_384,
            execution_location=place,
            privacy_tier=place,
            cost_classification=CostClassification.FREE_LOCAL
            if not self.hosted
            else CostClassification.UNKNOWN,
            capabilities=ModelCapabilities(code_generation=True, structured_output=True),
        )

    async def health_check(self) -> InferenceHealth:
        return InferenceHealth(
            provider_type=self.provider_type,
            status="HEALTHY",
            authenticated=True,
            sdk_installed=True,
        )

    async def discover_models(self) -> list[ModelProfileInfo]:
        return [self.profile(model) for model in self.models]

    async def get_capabilities(self, model: str) -> ModelCapabilities:
        return self.profile(model).capabilities

    def _error(self, code: str, message: str, **more: object) -> InferenceError:
        info = InferenceErrorInfo(
            provider_type=self.provider_type, code=code, message=message, **more
        )  # type: ignore[arg-type]
        return InferenceError(info)

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        act = self.acts[min(len(self.got), len(self.acts) - 1)]
        self.got.append(request)
        name = self.provider_type
        if act is Act.OVERLOADED:
            raise InferenceError(
                http_failure(name, 503, "The model is overloaded. Try again later.")
            )
        if act is Act.LIMIT_MINUTE:
            raise self._error(
                "rate_limited",
                "Rate limit reached: requests per minute",
                status_code=429,
                rate_limited=True,
                retryable=True,
                retry_after_seconds=45.0,
            )
        if act is Act.LIMIT_DAY:
            raise self._error(
                "rate_limited",
                "You exceeded your current quota: requests per day",
                status_code=429,
                rate_limited=True,
                quota_exhausted=True,
            )
        if act is Act.KEY_REFUSED:
            raise self._error(KEY_REFUSED, "Invalid API key", status_code=401)
        if act is Act.UNREACHABLE:
            raise self._error(UNREACHABLE, f"{name} could not be reached", retryable=True)
        if act is Act.SILENT:
            await asyncio.sleep(self.silent_seconds)
            raise self._error(TIMEOUT, f"{name} did not answer in time")
        if act is Act.BREAKS_OFF:
            raise self._error(
                UNREACHABLE, "The connection broke off in the middle of the answer", retryable=True
            )
        if act is Act.MALFORMED:
            raise InferenceError(odd_answer(name, "<html>502 Bad Gateway</html>"))
        text = {
            Act.CUT_OFF: self.answer[: len(self.answer) // 2],
            Act.REFUSES: "I can't help with that.",
        }.get(act, self.answer)
        given = max(1, sum(len(m.content) for m in request.messages) // 4)
        out = max(1, len(text) // 4)
        return InferenceResponse(
            request_id=request.request_id,
            provider_type=name,
            model_id=request.model_id,
            content=text,
            finish_reason="length" if act is Act.CUT_OFF else "stop",
            duration_seconds=0.0,
            usage=ModelUsage(
                provider_type=name,
                model_id=request.model_id,
                request_id=request.request_id,
                prompt_tokens=given,
                completion_tokens=out,
                total_tokens=given + out,
                duration_seconds=0.0,
                confidence=QuotaConfidence.OBSERVED,
                usage_source="simulated",
            ),
        )

    async def stream(self, request: InferenceRequest) -> AsyncIterator[InferenceStreamChunk]:
        done = await self.generate(request)
        yield InferenceStreamChunk(
            request_id=request.request_id,
            provider_type=self.provider_type,
            delta=done.content,
            model_id=request.model_id,
            done=True,
            finish_reason=done.finish_reason,
            usage=done.usage,
        )

    async def get_usage(self, request_id: str) -> ModelUsage | None:
        return None

    async def close(self) -> None:
        return None

    def everything_sent(self) -> str:
        """For the check that a planted secret has not left."""
        return "\n".join(message.content for request in self.got for message in request.messages)
