"""What a failed request says about its cause, under one name for all providers.

Each of them tells it in its own way: Google refuses a key with HTTP 400, and some send an error
with HTTP 200. The name decides who rests: a model, or everything of that provider.
"""

from __future__ import annotations

import json
import re

import httpx

from app.inference.schemas.response import InferenceErrorInfo
from app.inference.schemas.usage import RateLimitSnapshot

TIMEOUT = "timeout"
UNREACHABLE = "connection_error"
KEY_REFUSED = "invalid_api_key"
ODD_ANSWER = "bad_response"  # HTTP 200, and yet no answer.

# A provider that is there takes a connection at once. The answer itself may take minutes.
CONNECT_SECONDS = 10.0

# As the packages of Groq and Google name it. They may not be installed, so only the name counts.
_LATE = frozenset({"APITimeoutError", "ServerTimeoutError"})
_NO_CONNECTION = frozenset({"APIConnectionError", "ClientConnectionError"})

_REFUSED = frozenset({"api_key_invalid", "invalid_api_key", "authentication_error"})
_KEY_IS_REFUSED = re.compile(
    r"\W*(?:API key (?:not valid|expired|is invalid|not found)|"
    r"(?:invalid|incorrect|expired) API key|your API key was reported)",
    re.I,
)
_ONE_MODEL = re.compile(r"\bmodels?\b|model_", re.I)


def timeouts(seconds: float) -> httpx.Timeout:
    """The time of a request, with a short one for the connection."""
    return httpx.Timeout(seconds, connect=min(seconds, CONNECT_SECONDS))


def refuses_the_key(error: object) -> bool:
    """Whether an error, as text or already read, is about the key.

    Only what the error says itself counts. A provider can repeat a part of what it was sent, or
    what the model wrote, and a task may well be about keys.
    """
    if isinstance(error, str):
        try:
            error = json.loads(error)
        except ValueError:
            return _KEY_IS_REFUSED.match(error) is not None
    if isinstance(error, list):
        return any(refuses_the_key(item) for item in error)
    if not isinstance(error, dict):
        return False
    names = {str(error.get(name)).lower() for name in ("reason", "code", "type", "status")}
    return (
        not names.isdisjoint(_REFUSED)
        or _KEY_IS_REFUSED.match(str(error.get("message"))) is not None
        or any(refuses_the_key(error.get(name)) for name in ("error", "errors", "details"))
    )


def concerns_one_model(info: InferenceErrorInfo) -> bool:
    """HTTP 403 can also mean that this account may not use this one model."""
    return info.status_code == 403 and _ONE_MODEL.search(info.message) is not None


def transport_failure(
    provider_type: str, exc: BaseException, seconds: float
) -> InferenceErrorInfo | None:
    """Name what went wrong with the connection. ``None`` if ``exc`` is about something else."""
    chain = [item for item in (exc, exc.__cause__) if item is not None]
    names = {kind.__name__ for item in chain for kind in type(item).__mro__}
    not_there = any(isinstance(i, (httpx.ConnectError, httpx.ConnectTimeout)) for i in chain)
    late = any(isinstance(i, (TimeoutError, httpx.TimeoutException)) for i in chain)
    if (late or names & _LATE) and not not_there:
        return InferenceErrorInfo(
            provider_type=provider_type,
            code=TIMEOUT,
            message=f"{provider_type} did not answer within {seconds:.0f} seconds.",
        )
    broken = any(isinstance(i, (httpx.TransportError, ConnectionError)) for i in chain)
    if not_there or broken or names & _NO_CONNECTION:
        why = str(chain[-1]) or type(chain[-1]).__name__
        return InferenceErrorInfo(
            provider_type=provider_type,
            code=UNREACHABLE,
            message=f"{provider_type} could not be reached: {why}",
            retryable=True,  # Within seconds. A connection can break once.
        )
    return None


def http_failure(
    provider_type: str, status: int, text: str, limits: RateLimitSnapshot | None = None
) -> InferenceErrorInfo:
    limited = status == 429
    refused = status == 401 or (status in {400, 403} and refuses_the_key(text))
    return InferenceErrorInfo(
        provider_type=provider_type,
        code="rate_limited" if limited else KEY_REFUSED if refused else "api_error",
        status_code=status,
        message=text[:300],
        retryable=limited or status >= 500,
        rate_limited=limited,
        retry_after_seconds=limits.retry_after_seconds if limited and limits else None,
        rate_limit=limits,
    )


def odd_answer(provider_type: str, text: str) -> InferenceErrorInfo:
    said = " ".join(text.split())[:150] or "nothing"
    return InferenceErrorInfo(
        provider_type=provider_type,
        code=ODD_ANSWER,
        message=f"{provider_type} sent something that is not an answer: {said}",
    )
