"""Read the audit log back in plain words, for ``agentos audit``. It only reads."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.database.models import (
    Approval,
    AuditLog,
    FileOwnership,
    IntegrationProposal,
    MemoryProposal,
    Task,
    VerificationCommandApproval,
    Workspace,
)
from app.database.models import Session as SessionRow
from app.here import as_said_here
from app.security.audit_trail import (
    AGAIN,
    AGENT_PERMISSION,
    AGENT_RIGHTS,
    MCP_REFUSED,
    MODE_CHANGED,
    NOT_A_PERSON,
    POLICY_CHANGED,
)
from app.security.private_work import NO_PROJECT

# What each kind covers: the whole name of an action, or its beginning with a star.
KINDS: dict[str, tuple[str, ...]] = {
    "permissions": (AGENT_PERMISSION, AGENT_RIGHTS, NOT_A_PERSON, "permission_rule_*"),
    "settings": (
        MODE_CHANGED, "routing_mode_changed", POLICY_CHANGED, "project_setting_changed",
        "project_relinked", "project_classified", "hook_*",
    ),
    "approvals": ("approval_*", "integration_proposal_*", "verification_*"),
    "mcp": ("mcp_*",),
    "models": (
        "free_model_*", "senior_model_*", "provider_*", "credential_*", "pictures_*",
        "data_policy_*", "private_work_*", "senior_allowed",
    ),
    "files": ("files_*",),
    "tools": ("tool_invoked", "inference_tool_*"),
}
REFUSED = "refused"
EVERYTHING = "all"
_LESS_WANTED = "tools"  # Many rows, and no decision about rights.
_NO = ("refused", "denied", "blocked", "rejected")
_OWNERS = {
    "task": Task,
    "approval": Approval,
    "integration_proposal": IntegrationProposal,
    "verification_command_approval": VerificationCommandApproval,
    "memory_proposal": MemoryProposal,
    "session": SessionRow,
    "workspace": Workspace,
    "file_ownership": FileOwnership,
}
_SINCE = re.compile(r"(\d{1,5})\s*(m|h|d|w)", re.I)
_UNITS = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


@dataclass
class Entry:
    row: AuditLog
    kind: str
    project_id: str | None
    times: int = 1

    @property
    def at(self) -> datetime:
        """When it was, by the clock of this Mac."""
        return _utc(self.row.created_at).astimezone()

    @property
    def about(self) -> dict[str, object]:
        return dict(self.row.metadata_json or {})

    def as_data(self) -> dict[str, object]:
        about = self.about
        about.pop(AGAIN, None)
        return {
            "id": self.row.id,
            "at": _utc(self.row.created_at).isoformat(),
            "kind": self.kind,
            "action": self.row.action,
            "result": self.row.result,
            "decided_by": self.row.actor_type,
            "times": self.times,
            "project_id": self.project_id,
            "about": f"{self.row.resource_type}:{self.row.resource_id}",
            "in_words": in_words(self),
            "details": about,
        }


def _utc(at: datetime) -> datetime:
    return at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)


def moment(text: str) -> datetime:
    """``2h``, ``3d`` or a day such as ``2026-12-25``, which begins at midnight on this Mac."""
    if found := _SINCE.fullmatch(text.strip()):
        ago = timedelta(**{_UNITS[found[2].lower()]: int(found[1])})
        return datetime.now(UTC) - ago
    try:
        return datetime.fromisoformat(text.strip()).astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise ValueError(
            f"'{text}' is no time AgentOS knows. Say for example 2h, 3d or 2026-12-25."
        ) from exc


def kind_of(action: str) -> str:
    for kind, names in KINDS.items():
        if any(action == n or (n[-1] == "*" and action.startswith(n[:-1])) for n in names):
            return kind
    return "other"


def _named(kind: str):  # noqa: ANN202 - an SQL expression
    return or_(
        *(
            AuditLog.action.startswith(name[:-1], autoescape=True)
            if name[-1] == "*"
            else AuditLog.action == name
            for name in KINDS[kind]
        )
    )


def entries(
    db: Session,
    *,
    kind: str | None = None,
    task: Task | None = None,
    since: datetime | None = None,
    project_id: str | None = None,
    everywhere: bool = False,
    limit: int = 50,
) -> list[Entry]:
    """The newest ``limit`` entries, the oldest of them first."""
    query = db.query(AuditLog)
    if kind == REFUSED:
        query = query.filter(func.lower(AuditLog.result).in_(_NO))
    elif kind is None:
        query = query.filter(or_(*(_named(name) for name in KINDS if name != _LESS_WANTED)))
    elif kind != EVERYTHING:
        query = query.filter(_named(kind))
    if since is not None:
        # SQLite keeps the times without a zone. They are all UTC.
        query = query.filter(AuditLog.created_at >= since.astimezone(UTC).replace(tzinfo=None))
    if task is not None:
        steps = [task.id, *(key for (key,) in db.query(Task.id).filter_by(parent_task_id=task.id))]
        query = query.filter(
            or_(
                AuditLog.resource_id.in_([*steps, *_records_of(db, steps)]),
                AuditLog.metadata_json["task_id"].as_string().in_(steps),
            )
        )
    counted: dict[str, Entry] = {}
    found: list[Entry] = []
    newest_first = query.order_by(AuditLog.created_at.desc(), AuditLog.id)
    for row in newest_first.yield_per(200):
        about = row.metadata_json or {}
        owner = _project_of(db, row)
        if not everywhere and owner is not None and owner != project_id:
            continue
        again = about.get(AGAIN)
        entry = Entry(row, kind_of(row.action), owner)
        if isinstance(again, int):
            # The first of its kind comes later here. Both together are one entry. Two programs
            # that ran at the same time can have counted the same, each for itself.
            entry.times = again
            if (other := counted.get(_same(row))) is not None:
                entry.times += other.times
            counted[_same(row)] = entry
            continue
        if len(found) == limit:
            break
        if (later := counted.pop(_same(row), None)) is not None:
            entry.times += later.times
        found.append(entry)
    else:
        found += counted.values()  # Their first row is older than what was asked for.
    return sorted(found, key=lambda entry: _utc(entry.row.created_at))[-limit:]


def _same(row: AuditLog) -> str:
    about = {key: value for key, value in (row.metadata_json or {}).items() if key != AGAIN}
    key = [row.action, row.result, row.actor_id, row.resource_id, about]
    return json.dumps(key, sort_keys=True)


def _records_of(db: Session, steps: list[str]) -> Iterator[str]:
    proposals = [
        key
        for (key,) in db.query(IntegrationProposal.id).filter(
            IntegrationProposal.task_id.in_(steps)
        )
    ]
    yield from proposals
    for model, where in (
        (Approval, Approval.task_id.in_(steps)),
        (VerificationCommandApproval, VerificationCommandApproval.proposal_id.in_(proposals)),
        (SessionRow, SessionRow.task_id.in_(steps)),
    ):
        yield from (key for (key,) in db.query(model.id).filter(where))


def _project_of(db: Session, row: AuditLog) -> str | None:
    """The project a row is about. ``None`` if it holds for all of them, as a setting does."""
    about = row.metadata_json or {}
    if about.get("project_id"):
        return str(about["project_id"])
    if row.resource_type == "project":
        return None if row.resource_id == NO_PROJECT else str(row.resource_id)
    model = _OWNERS.get(row.resource_type)
    record = db.get(model, row.resource_id) if model is not None else None
    for name, other in (("task_id", Task), ("proposal_id", IntegrationProposal)):
        if record is None or getattr(record, "project_id", None):
            break
        if key := getattr(record, name, None):
            record = db.get(other, key)
    if record is None and about.get("task_id"):
        record = db.get(Task, str(about["task_id"]))
    return getattr(record, "project_id", None)


# -- in plain words -------------------------------------------------------------------------

_WANTED = {
    "file_read": ("read", "to read"),
    "file_write": ("changed", "to change"),
    "patch_apply": ("changed", "to change"),
    "shell_exec": ("ran a command", "to run a command"),
    "plan": ("thought about its work", "to think about its work"),
    "free_model_job": ("gave a job to a free model", "to give a job to a free model"),
}
_WHY = {
    "SENSITIVE_FILE_DENIED": "it can hold keys or passwords",
    "GIT_IGNORED": "Git does not list it, or it is private",
    "OUTSIDE_OWNED_SCOPE": "it is not released for this step",
    "SETS_UP_TOOLS": "other programs obey this file, so you have to name it under Files",
    "MISSING_WRITE_SCOPE": "no files are released for this step",
    "MISSING_TARGET_PATH": "the request did not say which file",
    "FORBIDDEN_WRITE_ARTIFACT": "nobody may change files of that kind",
    "DENIED_PLAN_MODE": "this step only reads",
    "DENIED_READ_ONLY": "the mode READ_ONLY changes nothing",
    "ONLY_READS": "this step only reads",
    "CONFIRMATION_REQUIRED": "nobody was there to say yes",
    "SAVED_RULE": "you saved that for this project",
    "EXPLICIT_APPROVAL_REQUIRED": "nobody was there to say yes",
    "REFUSED": "the agent gave no way to allow it only once",
    "UNCLEAR_REQUEST": "it was not clear what would happen",
    "UNREADABLE_REQUEST": "the request could not be read",
    "MCP_SCOPE_DENIED": "its access does not cover that",
    "MCP_NOT_FOR_A_RUN": "agents at work may not use that tool",
    "MCP_CROSS_PROJECT_DENIED": "it belongs to another project",
    "MCP_TASK_DENIED": "it belongs to another step",
    "MCP_CREDENTIAL_REVOKED": "its access was ended",
    "MCP_CREDENTIAL_EXPIRED": "its access has run out",
    "MCP_UNAUTHENTICATED": "it did not show who it is",
    "MCP_UNKNOWN_TOOL": "there is no such tool",
    "MCP_PROJECT_STAYS_HERE": as_said_here(
        "the project is SECRET, so nothing of it leaves this Mac"
    ),
    "MCP_NOT_PERMITTED": "that is not released for it",
}
_OUTSIDE = re.compile(r"ESCAPE|TRAVERSAL|OUTSIDE_(?:PROJECT_)?ROOT")
_SETTINGS = {
    "permission_mode": "permission mode",
    "routing_mode": "routing mode",
    "senior_daily_tokens": "tokens a day for each API model at senior level",
    "whole_task_tokens": "tokens in one request when an API model does a whole task",
    "show_pictures": "free models may look at pictures",
    "open_pages": "pages may be opened in a browser",
    "sandbox_checks": "checks run in the sandbox",
}


def in_words(entry: Entry) -> str:
    """One line. A file name with a line break or many spaces could look like an entry itself."""
    text = " ".join(_sentence(entry.row, entry.about).split())
    return f"{text} {entry.times} times." if entry.times > 1 else text


def _sentence(row: AuditLog, about: dict[str, object]) -> str:
    yes = row.result.lower() not in _NO
    who = str(about.get("agent") or about.get("client") or "Somebody")
    whose = "You" if row.actor_type == "user" else "An agent or a check"
    if row.action == AGENT_PERMISSION:
        return _request(who, about, yes, by_person=row.actor_type == "user")
    if row.action == AGENT_RIGHTS:
        may = about.get("may_change")
        files = _list(may) if row.result in {"ASK", "AUTO_EDIT"} else ""
        what = f"It may change {files}" if files else "It may only read"
        return f"{who} began to work in the mode {row.result}. {what}."
    if row.action == MCP_REFUSED:
        who = who if about.get("client") else "A program without access"
        return f"{who} wanted to use {about.get('tool') or 'other tools'}. {_no(about)}"
    if row.action == NOT_A_PERSON:
        return f"An agent or a check wanted to {about.get('what')}. Only a person can do that."
    if row.action == MODE_CHANGED:
        return f"{whose} changed the permission mode from {about.get('before')} to {row.result}."
    if row.action == POLICY_CHANGED:
        changed = about.get("changed")
        parts = [
            f"{_SETTINGS.get(name, name)}: {_plain(pair[0])} → {_plain(pair[1])}"
            for name, pair in (changed.items() if isinstance(changed, dict) else ())
        ]
        more = " Agents may do more now." if row.result == "allows_more" else ""
        return f"{whose} changed the settings. {'; '.join(parts)}.{more}"
    return _other(row, about)


def _request(who: str, about: dict[str, object], yes: bool, *, by_person: bool) -> str:
    done, wanted = _WANTED.get(str(about.get("kind")), ("did something", "to do something"))
    what = _list(about.get("paths"))
    if program := about.get("program"):
        what = f"with {program}" + (f" in {what}" if what else "")
    if about.get("many_others") and about.get("kind") in {"file_read", "file_write"}:
        what = "many other files"
    subject = f" {what}" if what else ""
    if by_person:
        return f"{who} wanted {wanted}{subject}. You said {'yes' if yes else 'no'}."
    return f"{who} {done}{subject}." if yes else f"{who} wanted {wanted}{subject}. {_no(about)}"


def _no(about: dict[str, object]) -> str:
    return f"Refused: {_why(about)}."


def _why(about: dict[str, object]) -> str:
    code = str(about.get("reason_code") or "")
    if _OUTSIDE.search(code):
        return "it is outside of the project"
    other = "its access is not valid" if code.startswith("MCP_") else "a rule of AgentOS forbids it"
    return _WHY.get(code) or (f"{other} ({code})" if code else "no reason was noted")


def _plain(value: object) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _list(names: object) -> str:
    items = [str(name) for name in names] if isinstance(names, list) else []
    more = f" and {len(items) - 3} more" if len(items) > 3 else ""
    return ", ".join(items[:3]) + more


_PLAIN = {
    "approval_resolved": "You answered a request: {result}.",
    "approval_expired": "A request ran out without an answer.",
    "integration_proposal_requested": "A change was put forward for review.",
    "integration_proposal_approved": "You approved a change.",
    "integration_proposal_rejected": "You rejected a change.",
    "integration_proposal_applied": "A change was merged into {target_branch}.",
    "integration_proposal_cancelled": "A change was given up.",
    "integration_proposal_taken_back": "You took a merged change back.",
    "integration_proposal_brought_back": "You brought back a change that was taken back.",
    "integration_proposal_merge_failed": "A change could not be merged.",
    "integration_proposal_merge_interrupted": "A merge was cut off. Nothing was left half done.",
    "integration_proposal_checks_interrupted": "The checks of a change were cut off.",
    "integration_proposal_preflight_failed": "A change did not fit any more, so it was not merged.",
    "integration_proposal_merge_undone": "A merged change was taken back.",
    "integration_proposal_merge_restored": "A change that was taken back was brought back.",
    "permission_rule_added": "You saved an answer for this project ({result}): {rule}",
    "permission_rule_removed": "You took back a saved answer ({result}): {rule}",
    "permission_rule_used": "A saved answer was used ({result}): {rule}",
    "hook_added": "You added a command of your own, {result}: {command}",
    "hook_confirmed": "You confirmed a command of your own again, {result}: {command}",
    "hook_removed": "You removed a command of your own, {result}: {command}",
    "project_setting_changed": "You set {setting} for this project: {value}",
    "project_relinked": "You told AgentOS that the project has moved to {to}.",
    "integration_proposal_invalidated": "An approval ended, because the change is another one now.",
    "integration_proposal_approval_withdrawn": "An approval was taken back.",
    "verification_approval_requested": "A check asked to be allowed: {argv_redacted_preview}",
    "verification_approval_granted": "You allowed a check: {argv_redacted_preview}",
    "verification_approval_denied": "You did not allow a check.",
    "verification_approval_revoked": "The permission for a check was taken back.",
    "verification_approval_expired": "The permission for a check ran out.",
    "verification_command_executed": "A check ran: {result}.",
    "mcp_capability_issued": "{client_id} got access to AgentOS for this project.",
    "mcp_capability_revoked": "The access of {client_id} was ended.",
    "private_work_question": "You said who does a request that sounded private: {result}.",
    "senior_allowed": "You let {who} work on this request ({how}): {result}.",
    "project_classified": "You said who may read this project: {data_class}.",
    "data_policy_refused": "{receiver} did not get it ({class}). {why}",
    "private_work_to_free_model": "You were asked whether {model} may get this: {result}.",
    "free_model_allowed": "You allowed the model {model_id}.",
    "senior_model_allowed": "You allowed the model {model_id} at senior level.",
    "free_model_withdrawn": "The model {model_id} is not allowed any more.",
    "provider_enabled": "You switched {provider} on.",
    "provider_disabled": "{provider} was switched off.",
    "credential_revoked": "The key of {provider_type} was removed.",
    "routing_mode_changed": "{whose} changed the routing mode to {result}.",
    "tool_invoked": "The tool {tool_name} was used: {result}.",
    "files_moved": "You let AgentOS move {moved} files.",
    "files_brought_back": "You had {moved} files brought back.",
    "pictures_may_be_shown": "Free models may look at pictures of this step.",
    "pictures_stay_here": as_said_here("Pictures of this step stay on this Mac."),
    "pictures_shown": "Pictures of this step were shown to a free model.",
}


class _Known(dict[str, object]):
    def __missing__(self, key: str) -> str:
        return "(unknown)"


def _other(row: AuditLog, about: dict[str, object]) -> str:
    if row.action == "verification_command_executed" and row.result in {"blocked", "skipped"}:
        why = str(about.get("reason_code") or "nobody allowed it").lower().replace("_", " ")
        return f"A check did not run: {why}."
    said = _PLAIN.get(row.action)
    if said is None:
        return f"{row.action.replace('_', ' ').capitalize()}: {row.result}."
    whose = "You" if row.actor_type == "user" else "An agent or a check"
    if row.action == "project_setting_changed":
        name, value = about.get("setting"), about.get("value")
        if value in (None, []):
            return f"{whose} took {name} away for this project. The general setting holds again."
        about = {**about, "value": _list(value) if isinstance(value, list) else _plain(value)}
    known = _Known({**about, "result": row.result.lower(), "whose": whose})
    return said.format_map(known)
