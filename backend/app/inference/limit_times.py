"""When a limit is over that a provider reports in the headers of its answers."""

from __future__ import annotations

import math
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.inference.schemas.usage import RateLimitSnapshot

A_MINUTE = 60.0
AN_HOUR = 3600.0
# When a new day begins for these providers, from their documentation. Google counts by the clock of
# California: at half past one in India, an hour of rest was too long by 55 minutes.
_DAY_OF = {
    "gemini": "America/Los_Angeles", "cloudflare": "UTC", "openrouter": "UTC",
}  # fmt: skip
_UNIT = {"d": 86_400.0, "h": 3600.0, "m": 60.0, "s": 1.0, "ms": 0.001}
_PART = re.compile(r"(\d+(?:\.\d+)?)(ms|d|h|m|s)")
_PARTS = re.compile(rf"(?:{_PART.pattern})+")


def seconds_until(text: str | None) -> float | None:
    """Read "7.66s", "2m59.56s", a number of seconds, or a time as a number."""
    said = (text or "").strip().lower()
    if _PARTS.fullmatch(said):
        return sum(float(count) * _UNIT[unit] for count, unit in _PART.findall(said))
    try:
        value = float(said)
    except ValueError:
        return None
    if not math.isfinite(value) or value < 0:
        return None
    if value > 1e11:
        value /= 1000  # OpenRouter counts in milliseconds.
    return max(0.0, value - time.time()) if value > 1e9 else value


def minute_is_over_in(limits: RateLimitSnapshot | None) -> float | None:
    """Seconds until a used-up minute is over. ``None`` if something is left of it."""
    if limits is None:
        return None
    waits = []
    if 0 in (limits.tpm_remaining, limits.itpm_remaining, limits.otpm_remaining):
        waits.append(seconds_until(limits.reset_tokens))
    if limits.rpm_remaining == 0:
        waits.append(seconds_until(limits.reset_requests))
    # Whatever stands there, a minute lasts no longer than that.
    return max((A_MINUTE if wait is None else min(A_MINUTE, wait) for wait in waits), default=None)


def day_is_over_in(limits: RateLimitSnapshot | None, unknown: float) -> float | None:
    """Seconds until requests of the day are left again. ``None`` if some are left now."""
    if limits is None or 0 not in (limits.rpd_remaining, limits.tpd_remaining):
        return None
    wait = seconds_until(limits.reset_requests_day)
    return unknown if wait is None else wait


def until_the_next_day(provider_type: str, now: datetime | None = None) -> float:
    """Seconds until a used-up limit of the day is new again. An hour if nobody knows."""
    zone = _DAY_OF.get(provider_type)
    if zone is None:
        return AN_HOUR
    here = (now or datetime.now(ZoneInfo("UTC"))).astimezone(ZoneInfo(zone))
    begins = (here + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    # Both in UTC: on two days of a year, a day has 23 or 25 hours. A minute more, as clocks differ.
    utc = ZoneInfo("UTC")
    return (begins.astimezone(utc) - here.astimezone(utc)).total_seconds() + A_MINUTE


def day_began(provider_type: str, now: datetime | None = None) -> datetime | None:
    """When the day began that this provider is counting now. ``None`` if nobody knows."""
    zone = _DAY_OF.get(provider_type)
    if zone is None:
        return None
    here = (now or datetime.now(ZoneInfo("UTC"))).astimezone(ZoneInfo(zone))
    return here.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(ZoneInfo("UTC"))
