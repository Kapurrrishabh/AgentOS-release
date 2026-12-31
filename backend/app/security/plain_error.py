"""Turn the error of a program or service into the sentence a person can read."""

from __future__ import annotations

import re
from datetime import datetime

from app.here import as_said_here

_MESSAGE = re.compile(
    r"""['"]message['"]\s*:\s*(?:'((?:[^'\\]|\\.)+)'|"((?:[^"\\]|\\.)+)")""",
)


# OpenRouter passes on what the company behind a model said, next to a sentence that says nothing.
_PASSED_ON = re.compile(r'''"raw"\s*:\s*"((?:[^"\\]|\\.)+)''')

# What the router writes down about models it left out, in words for a person.
_NOBODY = "no eligible inference model"
_WHY = (
    ("measured_quality_too_low", "their recent results for this kind of work were too weak"),
    ("strict_free_only_blocks", "some cost money or were not allowed by you"),
    ("daily_", "the daily limit of AgentOS is reached, see `agentos providers status`"),
    ("CONTEXT", "the text is too long for some, or their limit is unknown"),
    ("privacy_local_only", as_said_here("some do not run on this Mac")),
    ("data_policy", "what you have set or said keeps it from models on the internet: the class of "
     "this project, LOCAL_ONLY, a request that sounds private, words of one that you left to a "
     "senior, or your no to files for a model "
     "(/run <model> asks you again). See /config"),
    ("already_tried", "some were already asked"),
)


def nobody_can(reason: str) -> str:
    """Say why no free model was chosen, or return ``reason`` if it is about something else."""
    if _NOBODY not in reason:
        return reason
    parts = [words for mark, words in _WHY if mark in reason]
    times = re.findall(r"cooldown_until:([\dT:.+-]+)", reason)
    if times:
        until = max(datetime.fromisoformat(item) for item in times).astimezone()
        parts.insert(0, f"busy until {until:%H:%M}")
    detail = f" ({'; '.join(parts)})" if parts else ""
    return f"none is available now{detail}. Details: agentos routing explain <task>."


BUSY = (
    "The database of AgentOS is in use: another window or program holds it. Wait a moment and "
    "type it again. What is finished is kept"
)


def failed(exc: Exception) -> str:
    """Why a command did not work, for somebody who does not know its inside."""
    if "database is locked" in str(exc):
        return BUSY + "."
    return f"That did not work: {type(exc).__name__}: {exc}"


def plain_error(text: str) -> str:
    """Return the innermost ``message`` of a JSON or Python error object, else ``text``."""
    if "database is locked" in text:
        return BUSY + "."
    if "Provider returned error" in text and (passed_on := _PASSED_ON.search(text)):
        return passed_on[1].replace('\\"', '"').replace("\\n", " ").split(", or add your own")[0]
    found = [single or double for single, double in _MESSAGE.findall(text)]
    if not found:
        return text
    said = re.sub(r"\\(['\"])", r"\1", found[-1]).replace("\\n", " ").strip()
    return said or text
