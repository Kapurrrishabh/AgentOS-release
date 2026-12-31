"""Shared HTTP wire helpers for OpenAI-compatible inference endpoints (no assumed semantics)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import httpx

from app.inference.base import InferenceError
from app.inference.failures import http_failure, odd_answer, timeouts, transport_failure
from app.inference.limit_times import seconds_until
from app.inference.schemas.request import ChatMessage, InferenceRequest, ToolCallProposal
from app.inference.schemas.usage import ModelUsage, RateLimitSnapshot
from app.models.provider import QuotaConfidence


def _parse_int(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value.strip())
    except ValueError:
        return None


def _parse_float(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(value.strip())
    except ValueError:
        return None


def parse_rate_limit_headers(headers: Mapping[str, str] | None) -> RateLimitSnapshot | None:
    if not headers:
        return None
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    relevant = {
        k: v for k, v in lowered.items() if "ratelimit" in k or k in {"retry-after", "cf-ray"}
    }
    if not relevant:
        return None
    return RateLimitSnapshot(
        rpm_limit=_parse_int(lowered.get("x-ratelimit-limit-requests")),
        rpm_remaining=_parse_int(lowered.get("x-ratelimit-remaining-requests")),
        rpd_limit=_parse_int(lowered.get("x-ratelimit-limit-requests-day")),
        rpd_remaining=_parse_int(lowered.get("x-ratelimit-remaining-requests-day")),
        tpm_limit=_parse_int(lowered.get("x-ratelimit-limit-tokens")),
        tpm_remaining=_parse_int(lowered.get("x-ratelimit-remaining-tokens")),
        reset_requests=lowered.get("x-ratelimit-reset-requests"),
        reset_requests_day=lowered.get("x-ratelimit-reset-requests-day"),
        reset_tokens=lowered.get("x-ratelimit-reset-tokens"),
        # OpenRouter says when its limit ends, and not how long that takes.
        retry_after_seconds=_parse_float(lowered.get("retry-after"))
        or seconds_until(lowered.get("x-ratelimit-reset")),
        raw_headers=relevant,
    )


# An error that comes with HTTP 200 says in words what others say with the number.
_STATUS_OF = {
    "rate_limit_exceeded": 429,
    "insufficient_quota": 429,
    "server_error": 500,
    "internal_error": 500,
    "internal_server_error": 500,
    "overloaded": 503,
    "service_unavailable": 503,
    "invalid_api_key": 401,
    "authentication_error": 401,
    "model_not_found": 404,
    "invalid_request_error": 400,
    "context_length_exceeded": 400,
}


def _error_in(part: object) -> object:
    """The error in a body or in its first choice. Cloudflare sends a list, also an empty one."""
    if not isinstance(part, dict):
        return None
    found = part.get("error") or part.get("errors")
    return next(iter(found), None) if isinstance(found, list) else found


def _status_of(error: object) -> int | None:
    if not isinstance(error, dict):
        return None
    for name in ("code", "status", "type"):
        said = str(error.get(name) or "").lower()
        if said.isdecimal() and 400 <= int(said) <= 599:
            return int(said)
        if said in _STATUS_OF:
            return _STATUS_OF[said]
    return None


def _with_named_limits(headers: Mapping[str, str], error: object) -> dict[str, str]:
    """OpenRouter puts the headers about a limit into the error itself."""
    more = error.get("metadata") if isinstance(error, dict) else None
    named = more.get("headers") if isinstance(more, dict) else None
    return {**headers, **(named if isinstance(named, dict) else {})}


def read_answer(
    provider_type: str, response: httpx.Response
) -> tuple[dict[str, Any], RateLimitSnapshot | None]:
    """The body, if it holds an answer. Everything else is raised as what it is."""
    text = response.text
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    choices = body.get("choices") if isinstance(body, dict) else None
    first = choices[0] if isinstance(choices, list) and choices else None
    error = _error_in(body) or _error_in(first)
    limits = parse_rate_limit_headers(_with_named_limits(response.headers, error))
    if response.status_code >= 400:
        raise InferenceError(http_failure(provider_type, response.status_code, text, limits))
    if not error and isinstance(first, dict) and isinstance(first.get("message"), dict):
        return body, limits
    status = _status_of(error)
    info = (
        odd_answer(provider_type, text)
        if status is None
        else http_failure(provider_type, status, text, limits)
    )
    usage = body.get("usage") if isinstance(body, dict) else None
    cost = usage.get("cost") if isinstance(usage, dict) else None
    if isinstance(cost, (int, float)):
        info = info.model_copy(update={"actual_cost_usd": float(cost)})
    raise InferenceError(info)


async def post_chat(
    client: httpx.AsyncClient,
    path: str,
    *,
    provider_type: str,
    headers: dict[str, str],
    payload: dict[str, object],
    seconds: float,
) -> tuple[dict[str, Any], RateLimitSnapshot | None]:
    """Send one request and read the answer."""
    try:
        response = await client.post(
            path, headers=headers, json=payload, timeout=timeouts(seconds)
        )
    except httpx.HTTPError as exc:
        # Else it was there, and what it sent cannot be unpacked or only leads elsewhere.
        info = transport_failure(provider_type, exc, seconds) or odd_answer(provider_type, str(exc))
        raise InferenceError(info) from exc
    return read_answer(provider_type, response)


def content_of(message: ChatMessage) -> str | list[dict[str, object]]:
    """A message as these endpoints take it: a text, or a text and the pictures it is about."""
    if not message.pictures:
        return message.content
    shown = [{"type": "image_url", "image_url": {"url": p.as_url()}} for p in message.pictures]
    return [{"type": "text", "text": message.content}, *shown]


def build_chat_payload(request: InferenceRequest, *, stream: bool) -> dict[str, object]:
    payload: dict[str, object] = {
        "model": request.model_id,
        "messages": [{"role": m.role, "content": content_of(m)} for m in request.messages],
        "max_tokens": request.max_output_tokens,
        "temperature": request.temperature,
        "stream": stream,
    }
    if request.think_little and "gpt-oss" in request.model_id:
        payload["reasoning_effort"] = "low"
    if request.response_format is not None:
        if request.response_format == "json":
            payload["response_format"] = {"type": "json_object"}
        else:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "response", "schema": request.response_format},
            }
    if request.tools:
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": t.description,
                    "parameters": t.parameters_schema,
                },
            }
            for t in request.tools
        ]
    return payload


def extract_tool_calls(message: dict[str, object]) -> list[ToolCallProposal]:
    raw_calls = message.get("tool_calls")
    if not isinstance(raw_calls, list):
        return []
    proposals: list[ToolCallProposal] = []
    for item in raw_calls:
        if not isinstance(item, dict):
            continue
        fn = item.get("function")
        if not isinstance(fn, dict):
            continue
        name = str(fn.get("name") or "")
        if not name:
            continue
        raw_args = fn.get("arguments", "{}")
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args)
            except ValueError:
                args = {"raw": raw_args}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {"value": raw_args}
        proposals.append(
            ToolCallProposal(
                call_id=str(item.get("id") or "tc"),
                name=name,
                arguments=args if isinstance(args, dict) else {"value": args},
            )
        )
    return proposals


def cached_tokens(usage: object) -> int | None:
    """How much of the input the provider still knew, as OpenAI and those after it report it."""
    details = usage.get("prompt_tokens_details") if isinstance(usage, dict) else None
    known = details.get("cached_tokens") if isinstance(details, dict) else None
    return known if isinstance(known, int) and known >= 0 else None


def extract_usage(
    *,
    provider_type: str,
    model_id: str,
    request_id: str,
    usage_source: str,
    usage_dict: dict[str, object] | None,
    duration_seconds: float,
    rate_limit: RateLimitSnapshot | None,
    actual_cost_usd: float | None = None,
) -> ModelUsage:
    p_tok = usage_dict.get("prompt_tokens") if isinstance(usage_dict, dict) else None
    c_tok = usage_dict.get("completion_tokens") if isinstance(usage_dict, dict) else None
    t_tok = usage_dict.get("total_tokens") if isinstance(usage_dict, dict) else None
    p_int = int(p_tok) if isinstance(p_tok, int) else None
    c_int = int(c_tok) if isinstance(c_tok, int) else None
    t_int = int(t_tok) if isinstance(t_tok, int) else None
    return ModelUsage(
        provider_type=provider_type,
        model_id=model_id,
        request_id=request_id,
        prompt_tokens=p_int,
        cached_input_tokens=cached_tokens(usage_dict),
        completion_tokens=c_int,
        total_tokens=t_int,
        estimated_cost_usd=None,
        actual_cost_usd=actual_cost_usd,
        duration_seconds=round(duration_seconds, 4),
        confidence=QuotaConfidence.OBSERVED if t_int is not None else QuotaConfidence.UNKNOWN,
        usage_source=usage_source,
        rate_limit=rate_limit,
    )
