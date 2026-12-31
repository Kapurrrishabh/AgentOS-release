"""Why a worker was chosen, why others were not, and what went wrong, in words for a person.

A routing decision keeps everything that was compared. The score alone does not explain it: for
seniors it is nearly the last thing that counts.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from app.database.models import RoutingDecision
from app.here import as_said_here
from app.inference.free_models import is_api_senior

BY_SENIOR_ROUTER = "coding_agent"
_FREE = {"free_local", "free_tier_verified"}

# -- why this one ----------------------------------------------------------------------------------

# One thing that seniors are compared by: its value (the smaller one goes first), and the words.
_Compared = tuple[Callable[[dict[str, Any]], Any], Callable[[dict[str, Any], dict[str, Any]], str]]


def _name(item: dict[str, Any]) -> str:
    return str(item.get("provider_type") or "nobody")


def _number(value: object) -> str:
    return f"{value:g}" if isinstance(value, (int, float)) else "unknown"


def _order_of_seniors(ranking: list[dict[str, Any]], made_by: str | None) -> list[_Compared]:
    """The same order as in ``CodingAgentRouter.route``, which sorted ``ranking`` by it."""
    agents = [item for item in ranking if not is_api_senior(_name(item))]
    known = all(item.get("turns_a_day") is not None for item in agents)
    quota: _Compared = (
        lambda c: -(c.get("turns_a_day") or 0.0),
        lambda a, b: "its quota is good for more turns a day than that of "
        f"{_name(b)} ({_number(a.get('turns_a_day'))} to {_number(b.get('turns_a_day'))})",
    )
    at_work: _Compared = (
        lambda c: c.get("active_sessions") or 0,
        lambda a, b: f"it had less other work open than {_name(b)} "
        f"({a.get('active_sessions') or 0} to {b.get('active_sessions') or 0})",
    )
    return [
        (
            lambda c: made_by is not None and _name(c) != made_by,
            lambda a, b: f"it made what is corrected here, and {_name(b)} would have to read "
            "everything first",
        ),
        (
            lambda c: bool(c.get("wrote_what_is_reviewed")),
            lambda a, b: f"{_name(b)} wrote what is reviewed here, and nobody reviews their own "
            "work if another one can",
        ),
        (
            lambda c: is_api_senior(_name(c)),
            lambda a, b: f"coding agents go before API models such as {_name(b)}",
        ),
        (
            lambda c: bool(c.get("runs_low")),
            lambda a, b: f"little is left of the quota of {_name(b)}",
        ),
        (
            lambda c: bool(c.get("needed_for_changes")),
            lambda a, b: f"this step only reads, and {_name(b)} is kept for steps that change "
            "files",
        ),
        quota if known else at_work,
        (
            lambda c: c.get("recent_turns") or 0,
            lambda a, b: f"it had fewer turns in the last day than {_name(b)} "
            f"({a.get('recent_turns') or 0} to {b.get('recent_turns') or 0})",
        ),
        (
            lambda c: -(c.get("score") or 0.0),
            lambda a, b: f"all else was equal, and its score is higher than that of {_name(b)} "
            f"({_number(a.get('score'))} to {_number(b.get('score'))})",
        ),
    ]


def _why_senior(decision: RoutingDecision) -> list[str]:
    ranking = [item for item in decision.ranking_json or [] if isinstance(item, dict)]
    facts = decision.outcome_json or {}
    if facts.get("named"):
        return ["you asked for it by name"]
    if len(ranking) < 2:
        others = "; ".join(ruled_out(decision))
        only = "it was the only senior that could do it then" + (f" ({others})" if others else "")
        return [only] if ranking else []
    made_by = facts.get("made_by")
    chosen, order = ranking[0], _order_of_seniors(ranking, str(made_by) if made_by else None)
    found = []
    for other in ranking[1:]:
        for position, (value, words) in enumerate(order):
            mine, its = value(chosen), value(other)
            if mine == its:
                continue
            if mine > its:
                # Nothing but having made it can outweigh that. Older records do not name it.
                position, words = 0, order[0][1]
            found.append((position, words(chosen, other)))
            break
        else:
            found.append((len(order), f"it was as good as {_name(other)} in all that counts"))
    # What counts most comes first.
    return list(dict.fromkeys(text for _position, text in sorted(found, key=lambda one: one[0])))


_RATED = {
    "quality": "quality",
    "capability": "fitting this kind of work",
    "speed": "speed",
    "cost": "cost",
    "privacy_bonus": as_said_here("staying on this Mac"),
    "reliability_bonus": "reliability",
}


def model_name(provider: object, model: object) -> str:
    """``a-8b (groq)``: the model first, since one provider has many."""
    if not model:
        return str(provider or "nobody")
    names = ", ".join(name.rsplit("/", 1)[-1] for name in str(model).split(", "))
    return names if provider == "several" else f"{names} ({provider})"


def _why_free(decision: RoutingDecision) -> list[str]:
    ranking = [item for item in decision.ranking_json or [] if isinstance(item, dict)]
    if not ranking:
        return []
    chosen = ranking[0]
    free = " free" if chosen.get("cost_classification") in _FREE else ""
    if len(ranking) == 1:
        return [f"it was the only{free} model that could do it then"]
    other = ranking[1]
    mine, its = chosen.get("breakdown") or {}, other.get("breakdown") or {}
    # What counted most comes first. Records from before 26 December 2026 do not name the weights.
    weights = (decision.outcome_json or {}).get("weights") or {}
    better = sorted(
        (((mine.get(key) or 0.0) - (its.get(key) or 0.0)) * weights.get(key, 1.0), key)
        for key in _RATED
        if key in mine
    )[::-1]
    told = [
        f"{_RATED[key]} ({_number(mine.get(key))} to {_number(its.get(key))})"
        for ahead, key in better
        if ahead > 0
    ][:2]
    rival = model_name(_name(other), other.get("model_id"))
    if not told or chosen.get("score") == other.get("score"):
        return [f"it was rated best of {len(ranking)}{free} models, together with {rival}"]
    return [
        f"it was rated best of {len(ranking)}{free} models, ahead of {rival} in "
        f"{' and '.join(told)}"
    ]


def why_chosen(decision: RoutingDecision) -> list[str]:
    """The reasons that decided, the most important one first. Empty if nobody was chosen."""
    by_seniors = decision.routing_mode == BY_SENIOR_ROUTER
    return _why_senior(decision) if by_seniors else _why_free(decision)


def because(decision: RoutingDecision) -> list[str]:
    """What decided, as a line below the choice. The score in it seldom does."""
    reasons = why_chosen(decision)
    return [f"Because {'; '.join(reasons)}."] if reasons else []


# -- why not the others ----------------------------------------------------------------------------

_RULED_OUT = {
    "already_tried": "had been asked already",
    "left_out": "asked already, busy, or not allowed for this request",
    "switched_off": "switched off by you",
    "concurrency_limit_full": "at work in another window",
    "not_a_chat_model": "not made for text",
    "privacy_local_only": as_said_here("only models on this Mac may see this"),
    "local_mode_only": as_said_here("you allowed only models on this Mac"),
    "hosted_mode_only": "you allowed only hosted models",
    "CONTEXT_LIMIT_UNKNOWN": "nobody knows how much it can read at once",
    "context_limit": "too much to read at once",
    "kept_for_whole_tasks": "its few requests a day are kept for whole tasks",
    "max_output_limit": "its answers are too short for this",
    "strict_free_only_blocks": "not allowed as free",
    "free_only_policy_blocks_unverified_or_paid_model": "not allowed as free",
    "zero_cost_cap_blocks_unverified_or_paid_model": "not allowed as free",
    "paid_api_usage_disabled": "it costs money",
    "free_conditions_unverified": "not allowed as free",
    "too_weak_for": "too small for this kind of work",
    "l4_task_exceeds_small_local_model_capability": "too small for this kind of work",
    "measured_quality_too_low": "failed too often at this kind of work",
    "exceeds_local_memory_limit": "needs too much memory",
    "LOCAL_MEMORY_UNKNOWN": "nobody knows how much memory it needs",
    "daily_request_limit_reached": "its limit of the day is used up",
    "daily_token_limit_reached": "its limit of the day is used up",
    "rpm_exhausted": "its limit of the minute was used up",
    "tpm_exhausted": "its limit of the minute was used up",
    "rpd_exhausted": "its limit of the day is used up",
    "tpd_exhausted": "its limit of the day is used up",
    "cooldown_until": "it had to rest after a limit or an error",
    "quota_or_sign_in_until": "no quota, or not signed in",
    "memory_headroom_low": "too little memory was free",
    "context_window_too_small": "too much to read at once",
}
# Says nothing about this choice: such a provider never does the work of a senior.
_NOT_ASKED = "inference_only_provider"


def _plain(code: str) -> str:
    return " ".join(code.replace("_", " ").split()).lower()


def _ruled_out_in_words(reason: str) -> str:
    code, _, detail = reason.partition(":")
    words = _RULED_OUT.get(code)
    if words is None:
        return f"{_plain(code)} ({detail})" if detail else _plain(code)
    if code == "quota_or_sign_in_until":
        return f"{words}, until {detail[:16].replace('T', ' ')} UTC"
    return words


def ruled_out(decision: RoutingDecision) -> list[str]:
    """Who could not do it, those with the same reason together."""
    found: dict[str, list[str]] = {}
    by_seniors = decision.routing_mode == BY_SENIOR_ROUTER
    for item in decision.excluded_json or []:
        reason = str(item.get("reason") or "no reason noted")
        if reason == "already_tried" and not by_seniors:
            reason = "left_out"  # The worker pool gives every model it leaves out this reason.
        if reason != _NOT_ASKED:
            name = model_name(item.get("provider"), item.get("model"))
            found.setdefault(_ruled_out_in_words(reason), []).append(name)
    return [f"{', '.join(names)}: {words}" for words, names in found.items()]


# -- what went wrong -------------------------------------------------------------------------------

_WRONG = {
    "rate_limited": "at a limit",
    "quota_exhausted": "at a limit",
    "timeout": "no answer in time",
    "connection_error": "not reachable",
    "overloaded": "overloaded",
    "missing_api_key": "no key",
    "missing_credentials": "no key",
    "authentication_failed": "key refused",
    "invalid_api_key": "key refused",
    "invalid_credentials": "key refused",
    "invalid_key": "key refused",
    "billing_required": "asks for payment",
    "sdk_missing": "its package is not installed",
    "insufficient_memory": "too little memory",
    "prompt_too_large": "request too large",
    "model_not_found": "model is gone",
    "switched_off": "switched off by you",
    "AGENT_UNAVAILABLE": "at a limit or signed out",
    "AGENT_ERROR": "crashed",
    "AGENT_FAILED": "ended with an error",
    "AGENT_NOT_ALLOWED": "may not see a private file",
    "AGENT_SWITCHED_OFF": "switched off by you",
    "WEAK_ANSWER": "answer could not be used",
    "NO_OUTPUT": "no result",
    "NO_CHANGES": "changed nothing",
}
_OF_THE_PROVIDER = {"api_error", "http_error", "adapter_error", "stream_error", "error"}
_TOO_LATE = re.compile(r"\b(?:no answer within|did not answer within|timed? ?out)\b", re.I)


def what_went_wrong(code: str | None, text: str | None = None) -> str:
    """The kind of a failure in a few words, so that many of them can be counted."""
    if _TOO_LATE.search(text or "") and code in {None, "AGENT_ERROR", *_OF_THE_PROVIDER}:
        return _WRONG["timeout"]
    if code in _OF_THE_PROVIDER:
        return "error of the provider"
    return _WRONG.get(code or "", _plain(code) if code else "unknown reason")
