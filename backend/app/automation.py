"""``--json``: commands for scripts. One JSON object on standard output, and a clear exit code.

The form is described in docs/USER_GUIDE.md and does not change without a note in CHANGELOG.md.
Nothing here can say yes for a person: whatever needs one ends with exit code 2 or 3.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import re
import sys
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import IntEnum
from pathlib import Path
from typing import Any, TextIO

import typer
from rich.console import Console
from sqlalchemy.orm import Session, object_session

from app.core.dag_scheduler import OBJECTIVE_ROLE
from app.core.provider_registry import ProviderRegistry
from app.core.switched_off import is_off
from app.database.models import (
    Artifact,
    IntegrationProposal,
    Project,
    Provider,
    ProviderTurn,
    Task,
    TaskCheckpoint,
    TaskDependency,
    TaskStatus,
)
from app.database.models import Session as SessionRow
from app.inference.usage_tracker import UsageTracker
from app.observability.logger import log_event
from app.observability.performance import Tokens, measure
from app.providers.discovery import discover_providers
from app.routing.quota import quota_of
from app.routing.senior_pool import SeniorPool
from app.security.redaction import SecretRedactor
from app.services.coding_run_service import is_read_only_task, plain_step_name
from app.services.id_lookup import short_id
from app.services.mock_run import rehearse
from app.services.new_packages import install_scripts, new_packages
from app.services.open_points import nobody_else_read, open_points
from app.services.project_service import find_project
from app.services.review_state import latest_proposal
from app.tui.shell import AgentOSTerminal
from app.workspaces.proposals import checks_wait_for_person


class ExitCode(IntEnum):
    DONE = 0
    FAILED = 1
    NEEDS_PERSON = 2  # Or the command was used wrongly.
    WAITS = 3  # Work is done and saved. Somebody has to decide about it.
    NO_MODEL = 4  # No agent or model can work now. Later the same command can succeed.
    STOPPED = 130  # Ctrl+C, as for every program.


# What an error is called if it has no name of its own.
_PLAIN_CODES = {
    ExitCode.FAILED: "FAILED",
    ExitCode.NEEDS_PERSON: "WRONG_USE",
    ExitCode.WAITS: "WAITS_FOR_DECISION",
    ExitCode.NO_MODEL: "NO_MODEL_AVAILABLE",
    ExitCode.STOPPED: "STOPPED",
}
_NOBODY_CAN_WORK = frozenset(
    {
        "AGENT_SWITCHED_OFF",
        "AGENT_UNAVAILABLE",
        "ALL_AGENTS_UNAVAILABLE",
        "NOT_IN_THIS_MODE",
        "NO_CODING_AGENT",
        "RESOURCES_BUSY",
    }
)
# The person named something that is not there. Trying again does not help.
_WRONG_NAME = frozenset({"NOT_FOUND", "NO_PROJECT", "OTHER_PROJECT"})
_STOPPED = frozenset(
    {TaskStatus.FAILED.value, TaskStatus.INTERRUPTED.value, TaskStatus.PAUSED.value}
)
_SAVED = "Stopped. What was finished until then is saved."
_FIRST_WORD = re.compile(r"\s*([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+):\s*")
_IN_BRACKETS = re.compile(r"\(([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)\):")
_COLOURS = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


@dataclass(frozen=True)
class Reply:
    body: dict[str, object]
    exit_code: int = ExitCode.DONE


class Refusal(typer.Exit):
    """An end with a name, so that ``--json`` can say which one it was."""

    def __init__(self, code: int, reason: str = "", said: str = "") -> None:
        super().__init__(code=code)
        self.reason = reason
        self.said = said


class _Aside(io.TextIOBase):
    """Takes what is written for people to standard error, and keeps it for an error message.

    It is no terminal, whatever is behind it. So nobody is ever asked anything with ``--json``.
    """

    def __init__(self, to: TextIO) -> None:
        self._to = to
        self._kept: list[str] = []

    def write(self, text: str) -> int:
        self._kept.append(text)
        with contextlib.suppress(OSError, ValueError):  # Nobody has to read along.
            self._to.write(text)
            self._to.flush()
        return len(text)

    def isatty(self) -> bool:
        return False

    def writable(self) -> bool:
        return True

    def text(self) -> str:
        return " ".join(_COLOURS.sub("", "".join(self._kept)).split())


def _print(body: dict[str, object], to: TextIO | None = None) -> None:
    # Only ASCII, so that it can be read whatever the language of the window or the text is.
    print(json.dumps(body, indent=2), file=to, flush=True)


def refused(code: str, message: str, exit_code: int, **more: object) -> Reply:
    clean = SecretRedactor().redact_text(" ".join(message.split()))
    return Reply({"ok": False, "code": code, "message": clean, **more}, exit_code)


def _named(text: str) -> tuple[str, str]:
    """The name of an error, if its text begins with one or holds it, and the text without it."""
    if found := _FIRST_WORD.match(text):
        return found[1], text[found.end() :]
    inside = _IN_BRACKETS.search(text)
    return (inside[1] if inside else ""), text


def answer(build: Callable[[], Reply | dict[str, object]]) -> None:
    """Run ``build`` and print what it returns, or why it could not, as one JSON object."""
    out, aside = sys.stdout, _Aside(sys.stderr)
    try:
        with contextlib.redirect_stdout(aside):
            found = build()
        reply = found if isinstance(found, Reply) else Reply({"ok": True, **found})
    except typer.Exit as exc:
        name, text = _named(getattr(exc, "said", "") or aside.text())
        name = getattr(exc, "reason", "") or name
        code = ExitCode.NEEDS_PERSON if name in _WRONG_NAME else exc.exit_code
        plain = _PLAIN_CODES.get(code, "FAILED")  # type: ignore[call-overload]
        reply = refused(name or plain, text or "It stopped without a reason.", code)
    except (KeyboardInterrupt, EOFError):
        reply = refused("STOPPED", _SAVED, ExitCode.STOPPED)
    except Exception as exc:
        kept = {"error": str(exc), "traceback": traceback.format_exc()[-4000:]}
        log_event("command_failed", level="ERROR", component="cli", fields=kept)
        said = f"Something went wrong: {type(exc).__name__}: {exc}. See: agentos logs"
        reply = refused("UNEXPECTED_ERROR", said, ExitCode.FAILED)
    _print(reply.body, out)
    if reply.exit_code:
        raise typer.Exit(code=reply.exit_code)


def wants_json(arguments: list[str]) -> bool:
    before = arguments[: arguments.index("--")] if "--" in arguments else arguments
    return "--json" in before


def call(app: Callable[..., Any]) -> int:
    """Run the program for a script. Also a mistyped option is then answered with an object."""
    try:
        return int(app(standalone_mode=False) or 0)
    except Exception as exc:
        # The library that reads the command line has its own copy of these errors.
        explain = getattr(exc, "format_message", None)
        if explain is None:
            raise
        said = f"{explain()} Add --help to the command to see how it is used."
        reply = refused("WRONG_USE", said, ExitCode.NEEDS_PERSON)
        _print(reply.body)
        return int(reply.exit_code)


def only_behind(ctx: typer.Context, as_json: bool) -> bool:
    """Whether another command follows. Then ``--json`` in front of it would be forgotten."""
    if ctx.invoked_subcommand is not None and as_json:
        name = ctx.invoked_subcommand
        raise typer.BadParameter(f"Put --json behind '{name}', not in front of it.")
    return ctx.invoked_subcommand is not None


# -- how things look ---------------------------------------------------------------------------


def _when(value: datetime | None) -> str | None:
    if value is None:
        return None
    # SQLite gives back times without a zone. AgentOS stores all of them in UTC.
    whole = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return whole.isoformat(timespec="seconds").replace("+00:00", "Z")


def _clean(text: str | None) -> str | None:
    return SecretRedactor().redact_text(text) if text else None


def _about_project(project: Project | None) -> dict[str, object] | None:
    if project is None:
        return None
    return {"id": project.id, "name": project.name, "folder": project.root_path}


def _about_step(task: Task) -> dict[str, object]:
    return {
        "id": task.id,
        "name": _clean(plain_step_name(task)),
        "status": task.status,
        "role": task.role_required,
        "error": _clean(task.error_message),
    }


def _about_task(task: Task) -> dict[str, object]:
    is_request = task.role_required == OBJECTIVE_ROLE
    return {
        **_about_step(task),
        "kind": "request" if is_request else "step",
        "request_id": task.parent_task_id,
        "project_id": task.project_id,
        "created_at": _when(task.created_at),
        "completed_at": _when(task.completed_at),
    }


def _about_change(change: IntegrationProposal) -> dict[str, object]:
    db = object_session(change)
    unfinished = open_points(db, change.task_id)[1] if db is not None else []
    checked = change.verification_json or {}
    listed = checked.get("checks")
    return {
        "id": change.id,
        "status": change.status,
        "task_id": change.task_id,
        "project_id": change.project_id,
        "into": change.target_branch,
        "files": list(change.changed_files_json or []),
        "diff_hash": change.diff_hash,
        "merge_commit": change.merge_commit,
        "error": _clean(change.error_message),
        "unfinished": unfinished,
        "new_packages": new_packages(change.diff_text or ""),
        "runs_when_installed": install_scripts(change.diff_text or ""),
        # What its author says about data from outside, if no second agent has read the change.
        "not_read_by_others": nobody_else_read(db, change.task_id) if db is not None else None,
        "checks": {
            "status": checked.get("status") or "NOT_RUN",
            "passed": checked.get("all_passed") is True,
            "commands": [
                {
                    "type": item.get("check_type"),
                    "command": item.get("command"),
                    "status": item.get("status"),
                    "reason": item.get("reason_code"),
                    "approval_id": item.get("approval_id"),
                }
                for item in (listed if isinstance(listed, list) else [])
            ],
        },
        "created_at": _when(change.created_at),
    }


def _answer_of(db: Session, task: Task) -> str | None:
    """What a step that only reads has found out. For all others, the change is the answer."""
    if not is_read_only_task(task):
        return None
    turn = (
        db.query(ProviderTurn)
        .join(SessionRow, ProviderTurn.session_id == SessionRow.id)
        .filter(SessionRow.task_id == task.id, ProviderTurn.status == "completed")
        .order_by(ProviderTurn.started_at.desc())
        .first()
    )
    if turn is not None and turn.final_output:
        return _clean(turn.final_output)
    row = (
        db.query(Artifact)
        .filter_by(task_id=task.id, artifact_type="worker_result")
        .order_by(Artifact.created_at.desc())
        .first()
    )
    try:
        text = Path(row.file_path).read_text("utf-8") if row and row.file_path else ""
    except (OSError, UnicodeDecodeError):
        return None
    return _clean(text)


def _agent_of(db: Session, task: Task) -> str | None:
    """Who worked on it last, or who was chosen for it. Free models are no agents."""
    last = (
        db.query(SessionRow.provider_id)
        .filter(SessionRow.task_id == task.id)
        .order_by(SessionRow.created_at.desc())
        .first()
    )
    key = last[0] if last is not None else task.assigned_provider_id
    agent = db.get(Provider, key) if key else None
    return agent.provider_type if agent is not None else None


def _about_tokens(used: Tokens) -> dict[str, object]:
    return {
        "turns": used.turns,
        "tokens": used.tokens,
        "turns_without_a_number": used.silent,
        "source": used.source,
    }


# -- commands that only look -------------------------------------------------------------------


def status(db: Session, root: Path) -> dict[str, object]:
    project = find_project(db, root)
    return {
        "projects": db.query(Project).count(),
        "tasks": db.query(Task).count(),
        "sessions": db.query(SessionRow).count(),
        "providers": db.query(Provider).count(),
        "project": _about_project(project),
        "changes_to_decide": (
            [row.id for row in _changes(db, project) if _waits(row)] if project is not None else []
        ),
    }


def tasks(db: Session, root: Path, *, everywhere: bool = False) -> dict[str, object]:
    project = find_project(db, root)
    rows = db.query(Task).order_by(Task.created_at.asc())
    if not everywhere:
        rows = rows.filter(Task.project_id == (project.id if project is not None else None))
    return {"project": _about_project(project), "tasks": [_about_task(task) for task in rows]}


def one_task(db: Session, task: Task) -> dict[str, object]:
    waits = db.query(TaskDependency.depends_on_task_id).filter_by(task_id=task.id)
    history = db.query(TaskCheckpoint).filter_by(task_id=task.id)
    change = latest_proposal(db, task)
    return {
        "task": {
            **_about_task(task),
            "wish": _clean(task.description),
            "agent": _agent_of(db, task),
            "retries": task.retry_count,
            "waits_for": [key for (key,) in waits],
            "answer": _answer_of(db, task),
        },
        "history": [
            {"at": _when(row.created_at), "what": row.checkpoint_type}
            for row in history.order_by(TaskCheckpoint.created_at.asc())
        ],
        "change": _about_change(change) if change is not None else None,
    }


def _changes(db: Session, project: Project | None) -> Any:
    rows = db.query(IntegrationProposal).order_by(IntegrationProposal.created_at.desc())
    return rows if project is None else rows.filter_by(project_id=project.id)


def changes(
    db: Session,
    root: Path,
    *,
    project_id: str | None = None,
    status: str | None = None,
    everywhere: bool = False,
) -> dict[str, object]:
    project = db.get(Project, project_id) if project_id else find_project(db, root)
    if project_id and project is None:
        raise Refusal(ExitCode.NEEDS_PERSON, "NO_PROJECT", f"No project has the ID {project_id}.")
    if project is None and not everywhere:
        return {"project": None, "changes": []}
    rows = _changes(db, None if everywhere else project)
    if status is not None:
        rows = rows.filter(IntegrationProposal.status == status)
    return {"project": _about_project(project), "changes": [_about_change(row) for row in rows]}


def usage(db: Session, root: Path) -> dict[str, object]:
    project = find_project(db, root)
    here: dict[str, object] | None = None
    if project is not None:
        found = measure(db, project)
        here = {
            "senior_agents": _about_tokens(found.senior),
            "api_models_at_senior_level": _about_tokens(found.api_seniors),
            "free_models": _about_tokens(found.inference),
            "subtasks_for_free_models": found.delegated,
            "subtasks_given_back": sum(found.escalations.values()),
            "handed_to_another_senior": found.handovers,
            "changes": found.changes,
            "changes_corrected": found.corrected,
        }
    total = UsageTracker(db).summary()
    listed = total["providers"]
    return {
        "project": _about_project(project),
        "used_here": here,
        "free_models_everywhere": {
            "requests": total["total_requests"],
            "tokens": total["total_tokens"],
            "providers": [
                {"id": row["provider_type"], "requests": row["requests"],
                 "tokens": row["total_tokens"]}
                for row in (listed if isinstance(listed, list) else [])
            ],
        },
    }  # fmt: skip


def providers(db: Session) -> dict[str, object]:
    """The coding agents on this Mac. It looks at the programs, not at the accounts."""
    registry = ProviderRegistry(db)
    looked = [(item, registry.upsert_discovered(item)) for item in _look_for_agents()]
    db.commit()
    return {
        "providers": [
            {
                "id": item.provider_type,
                "name": item.display_name,
                "installed": item.executable_path is not None,
                "version": item.version,
                "health": row.health_status,
                "sign_in": row.authentication_status,
                "switched_off": is_off(db, item.provider_type),
                "quota": _about_quota(db, item.provider_type),
            }
            for item, row in looked
        ]
    }


def _look_for_agents() -> list[Any]:
    return list(asyncio.run(discover_providers()))


def _about_quota(db: Session, agent: str) -> dict[str, object]:
    quota = quota_of(db, agent)
    return {
        "state": quota.state,
        "share_left": quota.share,
        "renewed_at": _when(quota.renewed),
        "known_since": _when(quota.at),
    }


# -- commands that work ------------------------------------------------------------------------


class ScriptTerminal(AgentOSTerminal):
    """The same work as in the terminal. It remembers what went wrong, to give it a name."""

    def __init__(self, db: Session, *, console: Console, project_root: Path) -> None:
        self.errors: list[str] = []
        super().__init__(db, console=console, project_root=project_root)

    def _error(self, message: object) -> None:
        self.errors.append(str(message))
        super()._error(message)

    def nobody_can_work(self) -> bool:
        """Whether every agent for changes is out of quota or signed out for now."""
        pool = SeniorPool(self.db)
        agents = self._capable_agents(read_only=False)
        return all(pool.unavailable_until(agent) is not None for agent in agents)

    def request(self) -> Task | None:
        return self.db.get(Task, self._objective_id) if self._objective_id else None


def run(
    db: Session,
    console: Console,
    root: Path,
    wish: str | None,
    *,
    agent: str | None = None,
    scope: str | None = None,
    workflow: str | None = None,
    senior_only: bool = False,
    mock: bool = False,
    strategy: str | None = None,
) -> Reply:
    """Work on ``wish`` as far as the permissions allow, and say where it ended."""
    if not wish or not wish.strip():
        said = 'Say what to do: agentos run "<what you want>" --json'
        return refused("WRONG_USE", said, ExitCode.NEEDS_PERSON)
    if mock:
        try:
            return Reply({"ok": True, "only_shown": list(rehearse(wish, workflow))})
        except ValueError as exc:
            return refused("UNKNOWN_WORKFLOW", str(exc), ExitCode.NEEDS_PERSON)
    terminal = ScriptTerminal(db, console=console, project_root=root)
    code = terminal.run_objective(
        wish, agent=agent, scope=scope, workflow_id=workflow, senior_only=senior_only,
        strategy=strategy,
    )  # fmt: skip
    return _where_it_ended(terminal, code)


def _where_it_ended(terminal: ScriptTerminal, code: int) -> Reply:
    db = terminal.db
    db.expire_all()
    name, text = _named(terminal.errors[-1] if terminal.errors else "")
    request = terminal.request()
    if request is None:
        if not code:
            said = "That is no task. Say what should be done, for example: Add a test for add()."
            return refused("NOT_A_TASK", said, ExitCode.NEEDS_PERSON)
        end = ExitCode.NO_MODEL if name in _NOBODY_CAN_WORK else code
        return refused(name or "WRONG_USE", text, end)
    steps = db.query(Task).filter_by(parent_task_id=request.id).order_by(Task.created_at).all()
    made = [found for step in steps if (found := latest_proposal(db, step)) is not None]
    waiting = [row for row in made if _waits(row)]
    change = (waiting or made or [None])[-1]
    facts: dict[str, object] = {
        "request": {"id": request.id, "wish": _clean(request.description)},
        "steps": [{**_about_step(step), "answer": _answer_of(db, step)} for step in steps],
        "change": _about_change(change) if change is not None else None,
    }
    stopped = [step for step in steps if step.status in _STOPPED]
    again = [f"agentos tasks execute {short_id(stopped[0].id)}"] if stopped else []
    if code == ExitCode.NEEDS_PERSON and not terminal.errors:
        # Whatever cannot begin says why. Only Ctrl+C ends a step without an error.
        return refused("STOPPED", _SAVED, ExitCode.STOPPED, **facts, next=again)
    if waiting:
        return _decision(waiting[-1], facts)
    if change is not None and change.status == "CHECKS_FAILED":
        said = change.error_message or "The checks of this change have failed."
        repair = [f"agentos tasks execute {short_id(change.task_id)}"]
        return refused("CHECKS_FAILED", said, ExitCode.FAILED, **facts, next=repair)
    ended = {TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value}
    if not code and all(step.status in ended for step in steps):
        return Reply({"ok": True, **facts, "next": []})
    if not code:
        said = "Some steps are still open. The same command goes on with them."
        return refused("NOT_FINISHED", said, ExitCode.FAILED, **facts, next=[])
    if name in _NOBODY_CAN_WORK or (not stopped and terminal.nobody_can_work()):
        name = name or "ALL_AGENTS_UNAVAILABLE"
        return refused(name, text, ExitCode.NO_MODEL, **facts, next=[])
    if name == "CONFIRMATION_DENIED":
        text = (
            "A person has to allow an agent to change these files. Run the same command without "
            "--json in a terminal, or let agents change the files that you name: "
            "agentos policy set --permission-mode AUTO_EDIT --confirm"
        )
    name = name or _PLAIN_CODES.get(ExitCode(code), "FAILED")
    return refused(name, text or "The run failed.", code, **facts, next=again)


def _waits(change: IntegrationProposal) -> bool:
    return change.status in {"READY_FOR_REVIEW", "APPROVED"} or (
        change.status == "CHECKS_FAILED" and checks_wait_for_person(change)
    )


def _decision(change: IntegrationProposal, facts: dict[str, object]) -> Reply:
    """A finished change. What to do with it is up to a person, so the commands are only named."""
    own = short_id(change.id)
    merge = f"agentos integration apply {own}"
    if change.status == "APPROVED":
        said, following = "The change is approved but not merged yet.", [merge]
        return refused("WAITS_FOR_MERGE", said, ExitCode.WAITS, **facts, next=following)
    if change.status == "CHECKS_FAILED":
        said = (
            "The change is made. A person has to allow its checks: the first command asks and runs "
            "them at a terminal. A permission holds for 15 minutes and this one working copy."
        )
        following = [f"agentos integration verify {own}"]
        return refused("CHECKS_WAIT_FOR_PERSON", said, ExitCode.WAITS, **facts, next=following)
    unchecked = "" if (change.verification_json or {}).get("all_passed") else " --accept-unverified"
    said = "The change is ready. A person decides whether it is merged."
    following = [
        f"agentos integration diff {own}",
        f"agentos integration approve {own}{unchecked}",
        merge,
    ]
    return refused("WAITS_FOR_DECISION", said, ExitCode.WAITS, **facts, next=following)


def verified(change: IntegrationProposal) -> Reply:
    """Where a change stands after ``agentos integration verify``."""
    facts: dict[str, object] = {"change": _about_change(change)}
    if change.status == "CHECKS_FAILED" and checks_wait_for_person(change):
        return _decision(change, facts)
    if change.error_message:
        return refused("CHECKS_FAILED", change.error_message, ExitCode.FAILED, **facts, next=[])
    return Reply({"ok": True, **facts})
