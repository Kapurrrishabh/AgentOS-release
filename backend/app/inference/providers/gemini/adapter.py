"""Gemini API inference adapter using the official Google Gen AI SDK (`google-genai`)."""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import json
import os
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from types import SimpleNamespace

from app.inference.base import InferenceError, InferenceProvider
from app.inference.failures import (
    KEY_REFUSED,
    TIMEOUT,
    odd_answer,
    refuses_the_key,
    transport_failure,
)
from app.inference.providers.gemini.mapper import (
    map_gemini_finish,
    map_gemini_usage,
    read_gemini_limit,
    requests_a_day,
)
from app.inference.schemas.capability import (
    BillingStatus,
    CostClassification,
    ModelCapabilities,
    TaskProfile,
)
from app.inference.schemas.model import InferenceHealth, ModelProfileInfo
from app.inference.schemas.request import InferenceRequest, ToolCallProposal
from app.inference.schemas.response import (
    InferenceErrorInfo,
    InferenceResponse,
    InferenceStreamChunk,
)
from app.inference.schemas.usage import ModelUsage, RateLimitSnapshot
from app.security.plain_error import plain_error

# Between two pieces of an answer that has begun. A model at work was once quiet for 54 seconds.
MOST_QUIET = 120.0


def _genai_sdk_installed() -> bool:
    try:
        return importlib.util.find_spec("google.genai") is not None
    except ModuleNotFoundError:
        return False


class GeminiInferenceProvider(InferenceProvider):
    provider_type = "gemini"

    def __init__(
        self,
        *,
        api_key: str | None = None,
        client: object | None = None,
        paid_usage_authorized: bool = False,
    ) -> None:
        self._api_key = (
            api_key
            if api_key is not None
            else (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY"))
        )
        self._client = client
        self._paid_usage_authorized = paid_usage_authorized
        self._usage_cache: dict[str, ModelUsage] = {}
        self._discovered: dict[str, ModelProfileInfo] = {}

    def _ensure_client(self) -> object:
        if self._client is not None:
            return self._client
        if not _genai_sdk_installed():
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="sdk_missing",
                    message=(
                        "The `google-genai` package is missing. Install AgentOS with "
                        "backend/requirements-extras.lock, as README.md shows."
                    ),
                    retryable=False,
                )
            )
        if not self._api_key:
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code="missing_api_key",
                    message="GEMINI_API_KEY (or GOOGLE_API_KEY) is not configured.",
                    retryable=False,
                )
            )
        from google import genai  # type: ignore[import-not-found]

        self._client = genai.Client(api_key=self._api_key)
        return self._client

    def _billing_status(self, model_available: bool | None = None) -> BillingStatus:
        configured = bool(self._api_key) or self._client is not None
        return BillingStatus(
            api_access_configured=configured,
            model_available=model_available,
            # API billing is separate from consumer Gemini subscriptions
            free_tier_eligibility_known=False,
            paid_usage_authorized=self._paid_usage_authorized,
            remaining_quota_known=False,
        )

    async def health_check(self) -> InferenceHealth:
        sdk_ok = _genai_sdk_installed() or self._client is not None
        if not sdk_ok:
            return InferenceHealth(
                provider_type=self.provider_type,
                status="UNCONFIGURED",
                authenticated=False,
                sdk_installed=False,
                message="Official `google-genai` Python SDK not installed.",
                billing=self._billing_status(),
            )
        if not self._api_key and self._client is None:
            return InferenceHealth(
                provider_type=self.provider_type,
                status="UNCONFIGURED",
                authenticated=False,
                sdk_installed=True,
                message="GEMINI_API_KEY / GOOGLE_API_KEY is not set.",
                billing=self._billing_status(),
            )
        try:
            models = await self.discover_models()
            return InferenceHealth(
                provider_type=self.provider_type,
                status="HEALTHY",
                authenticated=True,
                sdk_installed=True,
                message=(
                    f"Gemini API reachable ({len(models)} models). "
                    "Billing status unverified; consumer subscriptions do not imply API quota."
                ),
                billing=self._billing_status(model_available=bool(models)),
            )
        except Exception as exc:
            return InferenceHealth(
                provider_type=self.provider_type,
                status="DEGRADED",
                authenticated=False,
                sdk_installed=True,
                message=f"Gemini health check failed: {plain_error(str(exc))}",
                billing=self._billing_status(model_available=False),
            )

    async def discover_models(self) -> list[ModelProfileInfo]:
        client = self._ensure_client()
        pager = await client.aio.models.list()  # type: ignore[attr-defined]
        models: list[ModelProfileInfo] = []
        async for entry in pager:
            raw_name = str(getattr(entry, "name", "") or "")
            if not raw_name:
                continue
            model_id = raw_name.removeprefix("models/")
            input_limit = getattr(entry, "input_token_limit", None)
            output_limit = getattr(entry, "output_token_limit", None)
            supported_actions = tuple(
                str(a) for a in (getattr(entry, "supported_actions", None) or ())
            )
            caps = ModelCapabilities(
                tool_calling=None,
                structured_output=None,
                streaming=True
                if "generateContent" in supported_actions or not supported_actions
                else None,
                reasoning=None,
                code_generation=True,
                raw_capabilities=supported_actions,
                supported_profiles=(
                    TaskProfile.SMALL_WORKER,
                    TaskProfile.CODE_GENERATION,
                    TaskProfile.TEST_GENERATION,
                    TaskProfile.CODE_REVIEW,
                    TaskProfile.DOCUMENTATION,
                    TaskProfile.GENERAL_REASONING,
                ),
            )
            profile = ModelProfileInfo(
                provider_type=self.provider_type,
                model_id=model_id,
                display_name=str(getattr(entry, "display_name", None) or model_id),
                context_limit=int(input_limit) if isinstance(input_limit, int) else None,
                max_output=int(output_limit) if isinstance(output_limit, int) else None,
                capabilities=caps,
                execution_location="hosted",
                cost_classification=CostClassification.UNKNOWN,
                privacy_tier="hosted",
                usage_tracking_available=True,
                billing=self._billing_status(model_available=True),
                verified_at=datetime.now(UTC),
            )
            self._discovered[model_id] = profile
            models.append(profile)
        return models

    async def get_capabilities(self, model: str) -> ModelCapabilities:
        if model in self._discovered:
            return self._discovered[model].capabilities
        return ModelCapabilities(streaming=True)

    def _build_contents_and_config(
        self, request: InferenceRequest
    ) -> tuple[object, dict[str, object]]:
        system_parts = [m.content for m in request.messages if m.role == "system"]
        contents = [
            {"role": "model" if m.role == "assistant" else "user", "parts": [{"text": m.content}]}
            for m in request.messages
            if m.role != "system"
        ]
        config: dict[str, object] = {
            "max_output_tokens": request.max_output_tokens,
            "temperature": request.temperature,
        }
        whole_task = request.max_output_tokens > 8192  # No small job may ask for so much.
        if request.think_little and whole_task and request.model_id.startswith("gemini-4"):
            # Thoughts count as output. Long ones once used up all the room of a whole answer.
            config["thinking_config"] = {"thinking_level": "LOW"}
        if system_parts:
            config["system_instruction"] = "\n\n".join(system_parts)
        if request.response_format is not None:
            config["response_mime_type"] = "application/json"
            if isinstance(request.response_format, dict):
                config["response_schema"] = request.response_format
        if request.tools:
            config["tools"] = [
                {
                    "function_declarations": [
                        {
                            "name": t.name,
                            "description": t.description,
                            "parameters": t.parameters_schema,
                        }
                        for t in request.tools
                    ]
                }
            ]
        return contents, config

    def _convert_error(self, exc: Exception, seconds: float = 60.0) -> InferenceError:
        message = str(exc)
        code_attr = getattr(exc, "code", None)
        if code_attr is None and (
            info := transport_failure(self.provider_type, exc, seconds)
        ) is not None:
            return InferenceError(info)
        # Its other value errors are about our request, and are raised before anything is sent.
        if type(exc).__name__ in {"UnknownApiResponseError", "JSONDecodeError"}:
            return InferenceError(odd_answer(self.provider_type, message))
        is_rate_limit = code_attr == 429 or "429" in message or "RESOURCE_EXHAUSTED" in message
        said = f"{message} {getattr(exc, 'details', '')}"
        wait, daily = read_gemini_limit(said)
        # Google answers a wrong or expired key with 400, not with 401.
        refused = code_attr == 401 or (
            code_attr in {400, 403} and refuses_the_key(getattr(exc, "details", None))
        )
        named = "QUOTA" in message.upper() or "RESOURCE_EXHAUSTED" in message.upper()
        return InferenceError(
            InferenceErrorInfo(
                provider_type=self.provider_type,
                code="rate_limited" if is_rate_limit else KEY_REFUSED if refused else "api_error",
                message=message,
                status_code=code_attr
                if isinstance(code_attr, int)
                else (429 if is_rate_limit else None),
                retryable=is_rate_limit or (isinstance(code_attr, int) and code_attr >= 500),
                rate_limited=is_rate_limit,
                # A limit per minute passes soon, and says when. A daily one does not.
                quota_exhausted=daily or (named and wait is None),
                retry_after_seconds=max(wait or 0.0, 3600.0) if daily else wait,
                # Only the number. Whether something is left is not said by it.
                rate_limit=RateLimitSnapshot(rpd_limit=most)
                if daily and (most := requests_a_day(said)) is not None
                else None,
            )
        )

    async def generate(self, request: InferenceRequest) -> InferenceResponse:
        request = await self._checked(request)
        client = self._ensure_client()
        contents, config = self._build_contents_and_config(request)
        started = time.monotonic()
        try:
            if request.first_sign_seconds is not None:
                response = await self._piece_by_piece(client, request, contents, config)
            else:
                response = await client.aio.models.generate_content(  # type: ignore[attr-defined]
                    model=request.model_id,
                    contents=contents,
                    config=config,
                )
        except InferenceError:
            raise
        except Exception as exc:
            raise self._convert_error(exc, request.timeout_seconds) from exc

        duration = time.monotonic() - started
        content = str(getattr(response, "text", None) or "")
        tool_calls: list[ToolCallProposal] = []
        for fn_call in getattr(response, "function_calls", None) or []:
            name = str(getattr(fn_call, "name", "") or "")
            args = getattr(fn_call, "args", {})
            if name:
                tool_calls.append(
                    ToolCallProposal(
                        name=name,
                        arguments=dict(args) if isinstance(args, dict) else {"value": args},
                    )
                )

        if not (content or tool_calls or getattr(response, "candidates", None)):
            blocked = getattr(getattr(response, "prompt_feedback", None), "block_reason", None)
            info = odd_answer(self.provider_type, str(response))
            if blocked is not None:  # About this one request, and not about the model.
                why = f"{self.provider_type} did not take this request: {blocked}"
                info = info.model_copy(update={"code": "blocked", "message": why})
            raise InferenceError(info)

        structured: dict[str, object] | list[object] | None = None
        if request.response_format is not None and content:
            try:
                decoded = json.loads(content)
                if isinstance(decoded, (dict, list)):
                    structured = decoded
            except ValueError:
                structured = None

        usage = map_gemini_usage(
            model_id=request.model_id,
            request_id=request.request_id,
            usage_meta=getattr(response, "usage_metadata", None),
            duration_seconds=duration,
        )
        usage = usage.model_copy(
            update={"first_sign_seconds": getattr(response, "first_sign", None)}
        )
        self._usage_cache[request.request_id] = usage
        return InferenceResponse(
            request_id=request.request_id,
            provider_type=self.provider_type,
            model_id=request.model_id,
            content=content,
            finish_reason=map_gemini_finish(response),
            structured_output=structured,
            tool_calls=tool_calls,
            usage=usage,
            duration_seconds=round(duration, 4),
        )

    async def _piece_by_piece(
        self, client: object, request: InferenceRequest, contents: object,
        config: dict[str, object],
    ) -> object:
        """The same answer, but whoever is overloaded is found out early.

        An answer in one piece says nothing for minutes, whether the model thinks or waits for a
        place. Its thoughts come as soon as it has begun. They only show that, and are not kept.
        """
        thinking = {**dict(config.get("thinking_config") or {}), "include_thoughts": True}  # type: ignore[call-overload]
        began = time.monotonic()
        first_sign: float | None = None
        text, reason, usage, feedback, last = "", None, None, None, None
        pieces = None
        try:
            async with asyncio.timeout(request.first_sign_seconds) as limit:
                pieces = await client.aio.models.generate_content_stream(  # type: ignore[attr-defined]
                    model=request.model_id,
                    contents=contents,
                    config={**config, "thinking_config": thinking},
                )
                async for piece in pieces:
                    if first_sign is None:
                        first_sign = round(time.monotonic() - began, 2)
                    limit.reschedule(asyncio.get_running_loop().time() + MOST_QUIET)
                    last = piece
                    usage = getattr(piece, "usage_metadata", None) or usage
                    feedback = getattr(piece, "prompt_feedback", None) or feedback
                    for candidate in (getattr(piece, "candidates", None) or [])[:1]:
                        reason = getattr(candidate, "finish_reason", None) or reason
                        inside = getattr(candidate, "content", None)
                        for part in getattr(inside, "parts", None) or []:
                            if not getattr(part, "thought", None):
                                text += getattr(part, "text", None) or ""
        except TimeoutError as exc:
            waited = f"{time.monotonic() - began:.0f} seconds"
            quiet = (
                f"gave no sign of life in {waited}"
                if first_sign is None
                else f"stopped in the middle of its answer, after {waited}"
            )
            raise InferenceError(
                InferenceErrorInfo(
                    provider_type=self.provider_type,
                    code=TIMEOUT,
                    message=quiet,
                )
            ) from exc
        finally:
            if hasattr(pieces, "aclose"):
                await pieces.aclose()
        there = last is not None and (text or reason is not None)
        return SimpleNamespace(
            text=text,
            candidates=[SimpleNamespace(finish_reason=reason)] if there else [],
            function_calls=[],
            prompt_feedback=feedback,
            usage_metadata=usage,
            first_sign=first_sign,
        )

    async def stream(self, request: InferenceRequest) -> AsyncIterator[InferenceStreamChunk]:
        request = await self._checked(request)
        client = self._ensure_client()
        contents, config = self._build_contents_and_config(request)
        try:
            stream_resp = await client.aio.models.generate_content_stream(  # type: ignore[attr-defined]
                model=request.model_id,
                contents=contents,
                config=config,
            )
            async for chunk in stream_resp:
                text = str(getattr(chunk, "text", None) or "")
                yield InferenceStreamChunk(
                    request_id=request.request_id,
                    provider_type=self.provider_type,
                    model_id=request.model_id,
                    delta=text,
                    done=False,
                )
            yield InferenceStreamChunk(
                request_id=request.request_id,
                provider_type=self.provider_type,
                model_id=request.model_id,
                delta="",
                done=True,
                finish_reason="stop",
            )
        except Exception as exc:
            raise self._convert_error(exc, request.timeout_seconds) from exc

    async def get_usage(self, request_id: str) -> ModelUsage | None:
        return self._usage_cache.get(request_id)

    async def close(self) -> None:
        """Close the connections now. Left to Python, they are closed when their loop is gone."""
        client, self._client = self._client, None
        for part, name in ((getattr(client, "aio", None), "aclose"), (client, "close")):
            closed = getattr(part, name)() if hasattr(part, name) else None
            if inspect.isawaitable(closed):
                await closed
