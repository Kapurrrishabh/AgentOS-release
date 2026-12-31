"""What kind of work a long request is about, read by a free model.

Single words decide it otherwise, and they mislead in a long text: "it ends with an error if a page
is missing" describes a new program, and was planned as the repair of one. A wrong way cost a senior
two and three times as much, or lost the work. Whatever the model says, security stays security, and
without an answer the words decide as before.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from app.delegation.quality import extract_json_object
from app.inference.base import InferenceError
from app.inference.schemas.capability import BudgetPolicy, PrivacyPolicy, RoutingMode
from app.inference.schemas.request import ChatMessage, RoutingRequirement
from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError
from app.observability.logger import log_event
from app.orchestration.intent import ObjectiveKind, classify_objective
from app.orchestration.subject import begins_from_nothing, is_code_work
from app.security.private_work import sounds_like_it
from app.security.redaction import SecretRedactor
from app.services.earlier import remarks_apart
from app.services.surroundings import may_be_shown, project_files

LONG = 45  # Words. A short request says what it is about with its verb.
SECONDS = 15.0
_KINDS = {
    "new_program": "The program or library that is asked for is not there yet.",
    "files_only": "The result is data or texts, and no program is wanted.",
    "feature": "A program that is there gets something new, or is to behave differently.",
    "bug": "Something in a program that is there works wrong, and is to be repaired.",
    "restructure": "The code of a program is to be reordered. What it does stays the same.",
    "tests": "Only tests for code that is there are wanted.",
    "documentation": "Mainly documents are to be written, or brought in line with the program.",
}
_WAYS = {
    "new_program": "general_task",
    "files_only": "general_task",
    "feature": "feature_development",
    "bug": "bug_investigation_repair",
    "restructure": "large_refactoring",
    "tests": "test_generation_coverage",
    "documentation": "documentation_generation",
}
_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"kind": {"type": "string", "enum": [*_KINDS]}},
    "required": ["kind"],
}


def is_worth_reading(request: str, root: Path) -> bool:
    intent = classify_objective(request)
    return (
        len(request.split()) >= LONG
        and intent.changes_code
        and intent.kind not in {ObjectiveKind.SECURITY, ObjectiveKind.RELEASE}
        and is_code_work(request, root)
        # Before this no yes was given, so "harmless" does not count here.
        and not sounds_like_it(request)
    )


async def read_kind(
    pool: InferenceWorkerPool, mode: RoutingMode, request: str, root: Path,
    *, project_id: str | None = None,
) -> str | None:  # fmt: skip
    """The workflow for ``request``, or ``None`` if nobody could say."""
    request = remarks_apart(request)[0]  # What was added later is only for seniors.
    packet = {
        "request": SecretRedactor().redact_text(request)[:6000],
        "files_there": [name for name in project_files(root) if may_be_shown(name, request)][:60],
        "kinds": _KINDS,
        "task": "Which one kind is the main result of this request? Do not do the request.",
        "reply_with_json_like": {"kind": "feature"},
    }
    asked = pool.execute_routed(
        requirement=RoutingRequirement(
            task_type="general_reasoning",
            max_output_tokens=200,
            think_little=True,
            timeout_seconds=SECONDS,
            privacy=PrivacyPolicy.LOCAL_PREFERRED,
            budget_policy=BudgetPolicy.FREE_ONLY,
            project_id=project_id,
            mode=mode,
        ),
        messages=[
            ChatMessage(role="system", content="You sort requests. Reply with JSON only."),
            ChatMessage(role="user", content=json.dumps(packet, ensure_ascii=False)),
        ],
        response_format=_SCHEMA,
        request_id=f"kind-{abs(hash(request)) % 10**12:012d}",
    )
    try:
        reply, _plan = await asyncio.wait_for(asked, SECONDS)
    except (NoEligibleModelError, InferenceError, TimeoutError) as exc:
        log_event("kind_not_read", component="delegation", fields={"error": str(exc)[:200]})
        return None
    found = extract_json_object(reply.content, existing=reply.structured_output) or {}
    kind = str(found.get("kind") or "")
    if kind == "new_program" and not begins_from_nothing(root):
        kind = "feature"  # The ways for code know the tests and the parts that are there.
    if kind == "bug" and begins_from_nothing(root):
        kind = "new_program"  # Nothing is there that could be broken.
    return _WAYS.get(kind)
