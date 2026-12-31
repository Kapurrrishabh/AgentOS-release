"""The daily limits for small jobs of free models, as the person types and reads them."""

from __future__ import annotations

import re
from collections.abc import Sequence

from app.inference.free_models import HOSTED_PROVIDERS
from app.security.policy_config import FREE_DAILY_REQUESTS, FREE_DAILY_TOKENS, PolicyConfig


def with_limits(
    known: dict[str, int], typed: Sequence[str], between: tuple[int, int]
) -> dict[str, int]:
    """``known`` with "groq=400000" added. "groq=default" goes back to the usual limit."""
    limits = dict(known)
    for item in typed:
        # AgentOS itself writes 400,000, so that may be typed as well.
        name, _, number = re.sub(r"[\s,]", "", item.lower()).partition("=")
        if name not in HOSTED_PROVIDERS:
            raise ValueError(
                f"There is no daily limit for '{name}'. Write it as groq=400000, with one of: "
                f"{', '.join(sorted(HOSTED_PROVIDERS))}."
            )
        if number == "default":
            limits.pop(name, None)
        elif number.isdecimal() and between[0] <= int(number) <= between[1]:
            limits[name] = int(number)
        else:
            raise ValueError(
                f"'{item}' cannot be set. Write {name}= and a number from {between[0]:,} to "
                f"{between[1]:,}, or {name}=default."
            )
    return limits


def limits_text(policy: PolicyConfig) -> str:
    """What the person has set, and what counts for all others."""
    said = [
        f"{name} {limits[name]:,} {what}"
        for limits, what in (
            (policy.free_daily_tokens, "tokens"),
            (policy.free_daily_requests, "requests"),
        )
        for name in sorted(limits)
    ]
    usual = f"{FREE_DAILY_TOKENS:,} tokens and {FREE_DAILY_REQUESTS} requests each"
    return f"{', '.join(said)}, otherwise {usual}" if said else usual
