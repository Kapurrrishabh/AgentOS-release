"""A fixed form for the answers in which a senior dictates edits.

Asked in words to say what it changed and then give the edits, Codex wrote "I fixed the rounding"
and ended there, without a single edit: in 13 of 95 measured turns. Each one had to be asked for
again, with the whole session paid for once more. With a form that the program itself enforces, the
edits come first and cannot be left out. AgentOS reads the answer as before: it is put back into the
words that every other agent uses.
"""

from __future__ import annotations

import json
import re
from typing import Any

# The order counts: what is written first is thought of first. Without the list of needs it began to
# write at once, and ended in the middle: "the source refactor remains unfinished".
EDITS_FORM: dict[str, Any] = {
    "type": "object",
    "properties": {
        "needs": {"type": "array", "items": {"type": "string"}},
        "edits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_text": {"type": "string"},
                    "new_text": {"type": "string"},
                },
                "required": ["path", "old_text", "new_text"],
                "additionalProperties": False,
            },
        },
        "still_wrong": {"type": "array", "items": {"type": "string"}},
        "finished": {"type": "boolean"},
        "said": {"type": "string"},
        "security": {"type": "string"},
    },
    "required": ["needs", "edits", "still_wrong", "finished", "said", "security"],
    "additionalProperties": False,
}
EDITS_IN_FORM = (
    "You work by dictation. AgentOS writes every edit that you give into the files, so your edits "
    "are the change, and nothing else is. A problem that you name without an edit stays in the "
    "result. Answer with one JSON object and nothing beside it:\n"
    "- needs: before you write, everything that has to be done now, one short line each with the "
    "file that it goes into. With a new request: each rule, each exact wording, each test and each "
    "document that it wants.\n"
    "- edits: the whole change, so that every line of needs is done. There is room for many long "
    "edits, and for whole files. Copy old_text exactly from the file as it is shown here, just "
    "enough lines that it occurs once, mostly one to five: what you copy there costs as much as "
    "what you write. To replace or remove a long part, nearly all of a file, or to make a new one, "
    "leave old_text empty and give the whole text of the file once. An empty list only if nothing "
    "has to change.\n"
    "- still_wrong: what is still to do or wrong after these edits, else an empty list. That you "
    "have run no tests does not belong here: AgentOS runs them on your edits.\n"
    "- finished: true only if every line of needs is done by these edits.\n"
    "- said: a few sentences for the person about what these edits change and why, in the language "
    "of the request, with everything else that you were asked to say."
)
NO_SECURITY = "- security: leave it empty."
UNFINISHED = "Its author says that it is not finished."


def in_form(message: str, edits: str, security: str, *, code: bool) -> str:
    """``message`` with its request for edits put as a form.

    ``edits`` and ``security`` are the requests in words that it may hold. Only the last one of
    each is by AgentOS: a file of the project that is shown above can hold the same words.
    ``code``: the answer can hold code, so it has to say each time whether that affects security. A
    correction of a failed test can take out a check of access.
    """
    head, asks, tail = message.rpartition(security)
    text = f"{head.rstrip()}{tail}" if asks else message
    before, found, after = text.rpartition(edits)
    if found:
        text = f"{before.rstrip()}\n\n{after.strip()}".rstrip()
    how = security.replace("End your answer with exactly one line about security.", "").strip()
    asked = f"- security: {how}" if asks or code else NO_SECURITY
    return f"{text}\n\n{EDITS_IN_FORM}\n{asked}"


def in_words(answer: str) -> str:
    """The answer as the other agents give it. What is not in the form stays as it is."""
    fenced = re.fullmatch(r"\s*```\w*\n(.*?)\n?```\s*", answer, re.S)
    try:
        raw = json.loads(fenced[1] if fenced else answer)
    except ValueError:
        return answer
    if not isinstance(raw, dict) or not isinstance(raw.get("edits"), list):
        return answer
    said = str(raw.get("said") or "").strip()
    wrong = [str(item) for item in raw.get("still_wrong") or []]
    if raw.get("finished") is False and not wrong:
        # "The remaining sections need replacement" stood only in the words, and it was merged.
        wrong = [f"{UNFINISHED}{f' {said}' if said else ''}"[:300]]
    change = {"edits": raw["edits"], "still_wrong": wrong}
    parts = [said, "EDITS:\n" + json.dumps(change, ensure_ascii=False)]
    if security := str(raw.get("security") or "").strip():
        # "Security checks for admins removed" is a warning, and no line that is complete already.
        line = re.sub(r"^\W*security\s*:\s*", "", " ".join(security.split()), flags=re.I)
        parts.append(f"SECURITY: {line}")
    return "\n\n".join(part for part in parts if part)
