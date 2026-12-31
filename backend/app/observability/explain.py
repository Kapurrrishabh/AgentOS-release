"""What happened with a task, told from what was written down while it ran.

One objective with all its steps, in order: who worked and why, what each one was given, what came
out, what was checked, what failed, what was tried again, and what it cost. It only reads. What
nobody recorded is called that, and never guessed.
"""

from __future__ import annotations

import hashlib
import json
import re
import textwrap
from collections import Counter
from collections.abc import Collection, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.dag_scheduler import OBJECTIVE_ROLE
from app.core.dependents import STEP_FAILED, failures_before, short_reason, step_name
from app.database.models import (
    Artifact,
    ContextDelivery,
    ContextRecord,
    IntegrationCheck,
    IntegrationProposal,
    ModelUsageSnapshot,
    Project,
    Provider,
    ProviderTurn,
    RoutingDecision,
    Task,
    TaskCheckpoint,
    TaskStatus,
    WorkerRun,
)
from app.database.models import Session as SessionRow
from app.inference.config import SENIOR_REQUESTS
from app.memory.ledger import PART, SAME_READER, WHOLE, size
from app.memory.ledger import deliveries as ledger_rows
from app.memory.ledger import in_words as delivery_in_words
from app.memory.packet import packet_tokens
from app.models.provider import INCOMPLETE, quota_units
from app.observability.reasons import (
    BY_SENIOR_ROUTER,
    model_name,
    ruled_out,
    what_went_wrong,
    why_chosen,
)
from app.paths import resolve_app_paths
from app.security.redaction import SecretRedactor
from app.services.companion_steps import COVERED_CHECKPOINT
from app.services.correction import CORRECTION_CHECKPOINT
from app.services.delegated_step_service import FOLDED_CHECKPOINT
from app.services.earlier import ASKED_AGAIN
from app.services.id_lookup import short_id
from app.services.quality import RECORD

_LARGEST_FILE = 50_000_000

_IN_WORDS = {
    TaskStatus.COMPLETED.value: "done",
    TaskStatus.VERIFYING.value: "waits for your decision",
    TaskStatus.RUNNING.value: "at work",
    TaskStatus.FAILED.value: "failed",
    TaskStatus.BLOCKED.value: "blocked",
    TaskStatus.CANCELLED.value: "cancelled",
    TaskStatus.PAUSED.value: "paused",
    TaskStatus.INTERRUPTED.value: "interrupted",
}
_WAITING = "waiting"
_HAS_A_RESULT = {TaskStatus.COMPLETED.value, TaskStatus.VERIFYING.value}

Turn = tuple[ProviderTurn, str]  # A turn of a senior, and which one it is.


class _Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Choice(_Record):
    """Somebody was chosen for a piece of work, or nobody could be."""

    at: datetime
    level: Literal["senior", "free model"]
    who: str | None
    part: str | None = None  # A smaller piece of the step, if it was one.
    why: list[str] = Field(default_factory=list)
    ruled_out: list[str] = Field(default_factory=list)
    score: float | None = None
    result: str = ""
    problem: str | None = None
    # Why the same request had to be sent again, before it worked.
    failed_before: list[str] = Field(default_factory=list)
    only_a_check: bool = False  # It judged the answer of another model.


class Given(_Record):
    """The project context that a worker got. What it was asked is not kept."""

    at: datetime
    worker: str
    parts: list[str]
    bytes: int
    estimated_tokens: int
    all_files_tokens: int
    left_out: list[str]
    limited: bool
    same_as_before: bool


class Made(_Record):
    at: datetime
    kind: str
    by: str | None
    bytes: int | None
    checksum: str | None
    path: str | None = None
    note: str | None = None
    artifact_id: str


class Check(_Record):
    what: str
    kind: str
    result: Literal["passed", "failed", "did not run"]
    why: str | None = None
    seconds: float | None = None


class Change(_Record):
    at: datetime
    proposal_id: str
    files: list[str]
    added: int
    removed: int
    status: str
    target: str
    approved_by: str | None = None
    merge_commit: str | None = None
    problem: str | None = None
    checks: list[Check] = Field(default_factory=list)
    check_runs: int = 0


class Failure(_Record):
    at: datetime
    who: str
    kind: str
    what: str


class SeniorCost(_Record):
    """Tokens as the agent reported them. ``None``: it did not say."""

    agent: str
    turns: int = 0
    new_input: int | None = None
    cached_input: int | None = None
    output: int | None = None
    quota_units: int | None = None
    seconds: float = 0.0
    silent_turns: int = 0  # They told nothing.
    partial_turns: int = 0  # They were cut off, so the numbers are a lower bound.


class FreeCost(_Record):
    requests: int = 0
    failed: int = 0
    input: int = 0
    cached_input: int | None = None
    output: int = 0
    tokens: int = 0
    silent: int = 0
    seconds: float = 0.0
    by_model: dict[str, int] = Field(default_factory=dict)


class Cost(_Record):
    seniors: list[SeniorCost] = Field(default_factory=list)
    free: FreeCost = Field(default_factory=FreeCost)


class Step(_Record):
    task_id: str
    name: str
    status: str
    state: str
    done_in: str | None = None  # The step that did the work of this one as well.
    asked: list[str] = Field(default_factory=list)  # Whoever began to work on it, in order.
    worked: list[str] = Field(default_factory=list)  # Whose work it is, the last one last.
    # Free models whose work was accepted, while a senior has the lead or the step is not done.
    helped: list[str] = Field(default_factory=list)
    choices: list[Choice] = Field(default_factory=list)
    given: list[Given] = Field(default_factory=list)
    deliveries: list[dict[str, Any]] = Field(default_factory=list)
    looked_up: list[str] = Field(default_factory=list)
    made: list[Made] = Field(default_factory=list)
    changes: list[Change] = Field(default_factory=list)
    # What was found out about single sentences and conditions of the newest result: ok, open, ...
    looked_at: dict[str, int] = Field(default_factory=dict)
    failures: list[Failure] = Field(default_factory=list)
    tried_again: list[str] = Field(default_factory=list)
    cost: Cost = Field(default_factory=Cost)


class Story(_Record):
    objective_id: str
    objective: str
    status: str
    state: str
    steps: list[Step]
    made: list[Made]  # What belongs to no single step, such as notes about photos.
    failed_before: list[str]  # In earlier plans for the same request.
    cost: Cost


# -- place for the table ``context_deliveries`` ----------------------------------------------------


def context_deliveries(db: Session, task_ids: Collection[str]) -> list[dict[str, Any]]:
    """What went to the models of these tasks: each message, and each file or text in it."""
    names = [column.name for column in ContextDelivery.__table__.columns]
    return [
        {name: _readable(getattr(row, name)) for name in names}
        | {"in_words": delivery_in_words(row)}
        for row in ledger_rows(db, task_ids)
    ]


def _readable(value: Any) -> Any:
    return value.isoformat(sep=" ", timespec="seconds") if isinstance(value, datetime) else value


# -- reading ---------------------------------------------------------------------------------------


def _aware(moment: datetime | None) -> datetime | None:
    return moment.replace(tzinfo=UTC) if moment is not None and moment.tzinfo is None else moment


def _at(moment: datetime | None) -> datetime:
    return _aware(moment) or datetime.fromtimestamp(0, UTC)


def _dict(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _plus(one: int | None, other: int | None) -> int | None:
    """A sum of what is known. ``None`` only if neither is."""
    return other if one is None else one if other is None else one + other


def objective_of(db: Session, task: Task) -> Task:
    """The objective that ``task`` belongs to, or the topmost task above it."""
    for _level in range(8):
        above = db.get(Task, task.parent_task_id) if task.parent_task_id else None
        if above is None or task.role_required == OBJECTIVE_ROLE:
            return task
        task = above
    return task


def _parts_below(db: Session, step: Task) -> dict[str, Task]:
    """A step and the smaller jobs that were made of it."""
    found, level = {step.id: step}, [step.id]
    while level:
        below = db.query(Task).filter(Task.parent_task_id.in_(level)).all()
        level = [task.id for task in below if task.id not in found]
        found |= {task.id: task for task in below}
    return found


class _Teller:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.redactor = SecretRedactor()

    def _safe(self, text: object, limit: int = 2000) -> str:
        """Errors of a provider can repeat the key. Half of one would not be recognised."""
        return short_reason(self.redactor.redact_text(str(text or "")), limit)

    def story(self, task: Task) -> Story:
        root = objective_of(self.db, task)
        rows = (
            self.db.query(Task)
            .filter(Task.parent_task_id == root.id)
            .order_by(Task.created_at, Task.id)
            .all()
        )
        steps = rows or [root]
        parts = {step.id: _parts_below(self.db, step) for step in steps}
        chosen = steps
        if task.id != root.id:
            # Only this step. A smaller job is told with the step that it is a part of.
            chosen = [step for step in steps if task.id in parts[step.id]]
        told = [self._step(step, parts[step.id], steps) for step in chosen]
        everything = {key for step in chosen for key in parts[step.id]}
        if task.id == root.id:
            everything.add(root.id)
        request = root.description if root.role_required == OBJECTIVE_ROLE else step_name(root)
        return Story(
            objective_id=root.id,
            objective=self._safe(request),
            status=root.status,
            state=_state_of_all(root, steps),
            steps=told,
            made=self._made([root.id]) if rows and task.id == root.id else [],
            failed_before=[self._safe(said) for said in failures_before(self.db, root.id)],
            cost=self._cost(self._turns(everything), self._runs(everything)),
        )

    def _step(self, step: Task, parts: dict[str, Task], steps: list[Task]) -> Step:
        ids = list(parts)
        runs = self._runs(ids)
        decisions = (
            self.db.query(RoutingDecision)
            .filter(RoutingDecision.task_id.in_(ids))
            .order_by(RoutingDecision.created_at)
            .all()
        )
        choices = [self._choice(row, step, parts) for row in decisions]
        changes, turns = self._changes(step), self._turns(ids)
        seniors, models = _finished(turns), self._models(ids)
        # A draft is not the work itself. It waits for a senior, or the senior could not finish.
        models_did_it = not seniors and step.status in _HAS_A_RESULT
        failures = self._failures(ids, decisions, runs, changes)
        return Step(
            task_id=step.id,
            name=step_name(step),
            status=step.status,
            state=_state(step),
            # A step that is covered by a change only counts as done once that is merged.
            done_in=None
            if seniors or step.status != TaskStatus.COMPLETED.value
            else self._done_in(step, steps),
            asked=_who_began(turns, runs),
            worked=models if models_did_it else seniors,
            helped=[] if models_did_it else models,
            choices=choices,
            given=self._given(ids),
            deliveries=[self.redactor.redact_mapping(r) for r in context_deliveries(self.db, ids)],
            looked_up=self._looked_up(ids),
            made=self._made(ids),
            changes=changes,
            looked_at=self._looked_at(step),
            failures=failures,
            tried_again=self._tried_again(step, turns, choices, runs, changes),
            cost=self._cost(turns, runs),
        )

    # -- who -----------------------------------------------------------------------------------

    def _runs(self, ids: Collection[str]) -> list[WorkerRun]:
        rows = self.db.query(WorkerRun).filter(WorkerRun.task_id.in_(ids))
        return rows.order_by(WorkerRun.created_at).all()

    def _turns(self, ids: Collection[str]) -> list[Turn]:
        """What seniors really began. A choice alone can still be stopped by a question."""
        rows = (
            self.db.query(ProviderTurn, Provider.provider_type)
            .join(SessionRow, ProviderTurn.session_id == SessionRow.id)
            .join(Provider, SessionRow.provider_id == Provider.id)
            .filter(SessionRow.task_id.in_(ids))
            .order_by(ProviderTurn.started_at)
        )
        return [(turn, agent) for turn, agent in rows]

    def _choice(self, row: RoutingDecision, step: Task, parts: dict[str, Task]) -> Choice:
        facts = _dict(row.outcome_json)
        senior = row.routing_mode == BY_SENIOR_ROUTER
        who = row.selected_provider or (str(facts["named"]) if facts.get("named") else None)
        if who is not None and row.selected_model:
            who = model_name(who, row.selected_model)
        issues = facts.get("issues") or facts.get("error")
        problem = " ".join(map(str, issues)) if isinstance(issues, list) else issues
        if problem and not isinstance(issues, list):
            problem = what_went_wrong(str(problem))
        part = parts.get(row.task_id or "")
        named = step_name(part) if part is not None and part.id != step.id else None
        first = (row.ranking_json or [{}])[0]
        before = facts.get("failed_before")
        return Choice(
            at=_at(row.created_at),
            level="senior" if senior else "free model",
            who=who,
            part=named if named != step_name(step) else None,
            why=why_chosen(row),
            ruled_out=ruled_out(row),
            score=_dict(first).get("score"),
            result=str(facts.get("status") or ""),
            problem=self._safe(problem) if problem else None,
            failed_before=[what_went_wrong(str(code)) for code in before or []],
            only_a_check=facts.get("gate") == "topic_check",
        )

    def _models(self, ids: Collection[str]) -> list[str]:
        """The free models whose answers were accepted."""
        rows = (
            self.db.query(Artifact.metadata_json)
            .filter(
                Artifact.task_id.in_(ids),
                Artifact.artifact_type.in_(("worker_result", "delegation_result")),
            )
            .order_by(Artifact.created_at)
        )
        answers = [_dict(about) for (about,) in rows]
        return _last_ones(
            [
                model_name(about.get("provider_type"), about["model_id"])
                for about in answers
                if about.get("model_id") and about.get("outcome") in {None, "ACCEPTED"}
            ]
        )

    def _done_in(self, step: Task, steps: list[Task]) -> str | None:
        """The step in which this one was done as well, so that it cost no turn of its own."""
        names = {other.id: step_name(other) for other in steps}
        rows = self.db.query(TaskCheckpoint).filter(
            TaskCheckpoint.task_id.in_(names),
            TaskCheckpoint.checkpoint_type.in_((FOLDED_CHECKPOINT, COVERED_CHECKPOINT)),
        )
        for row in rows:
            others = _dict(row.payload_json).get("task_ids") or []
            if row.checkpoint_type == FOLDED_CHECKPOINT and row.task_id == step.id:
                return ", ".join(names[key] for key in others if key in names) or None
            if row.checkpoint_type == COVERED_CHECKPOINT and step.id in others:
                return names[row.task_id]
        return None

    # -- what went in and out --------------------------------------------------------------------

    def _given(self, ids: list[str]) -> list[Given]:
        rows = (
            self.db.query(ContextRecord)
            .filter(ContextRecord.task_id.in_(ids))
            .order_by(ContextRecord.created_at)
        )
        found = []
        for row in rows:
            tokens, all_files = packet_tokens(row)
            found.append(
                Given(
                    at=_at(row.created_at),
                    worker="free model" if row.worker == "inference" else row.worker,
                    parts=[str(item.get("name")) for item in (row.sources_json or [])[1:]],
                    bytes=row.bytes_loaded,
                    estimated_tokens=tokens,
                    all_files_tokens=all_files,
                    left_out=[str(item) for item in row.omitted_json or []],
                    limited=row.state != "current",
                    same_as_before=bool(row.cache_hit),
                )
            )
        return found

    def _looked_up(self, ids: list[str]) -> list[str]:
        """What free models looked up. What a senior opens in its own copy is not recorded."""
        rows = (
            self.db.query(Artifact.metadata_json)
            .filter(Artifact.task_id.in_(ids), Artifact.artifact_type == "delegation_result")
            .order_by(Artifact.created_at)
        )
        found = [str(item) for (about,) in rows for item in _dict(about).get("look_ups") or []]
        return list(dict.fromkeys(found))

    def _made(self, ids: list[str]) -> list[Made]:
        rows = (
            self.db.query(Artifact)
            .filter(Artifact.task_id.in_(ids))
            .order_by(Artifact.created_at, Artifact.id)
        )
        return [self._artifact(row) for row in rows]

    def _artifact(self, row: Artifact) -> Made:
        facts = _dict(row.metadata_json)
        by = None
        if facts.get("model_id"):
            by = model_name(facts.get("provider_type"), facts["model_id"])
        elif row.session_id and (session := self.db.get(SessionRow, row.session_id)) is not None:
            provider = self.db.get(Provider, session.provider_id)
            by = provider.provider_type if provider is not None else None
        made = Made(
            at=_at(row.created_at), kind=row.artifact_type, by=by, bytes=None,
            checksum=row.checksum, artifact_id=row.id,
        )  # fmt: skip
        if row.artifact_type == "integration_diff":
            # Its path is the copy in which the agent worked, and that is gone after the merge.
            change = self.db.get(IntegrationProposal, str(facts.get("proposal_id")))
            if change is not None and change.diff_hash == row.checksum:
                made.bytes = len((change.diff_text or "").encode())
        elif row.file_path and "path" not in facts:
            made.path = row.file_path
            self._look_at_file(made, row)
        else:
            content = facts.get("patch", facts.get("content"))
            whole = content if isinstance(content, str) else json.dumps(facts, sort_keys=True)
            data = whole.encode()
            made.bytes = len(data)
            # What a delegation keeps as its checksum belongs to the context that it was given.
            made.checksum = hashlib.sha256(data).hexdigest()
        return made

    def _look_at_file(self, made: Made, row: Artifact) -> None:
        path = Path(row.file_path or "")
        try:
            real = path.resolve(strict=True)
            known = [resolve_app_paths().root_dir.resolve()]
            project = self.db.get(Project, row.project_id)
            known += [Path(project.root_path).resolve()] if project is not None else []
            # A path from the database is not followed to just anywhere.
            if not real.is_file() or not any(real.is_relative_to(place) for place in known):
                made.note = "not a file of AgentOS or of this project"
                return
            made.bytes = real.stat().st_size
            if made.bytes > _LARGEST_FILE:
                made.note = "too large to compare" if made.checksum else "too large for a checksum"
                return
            now = hashlib.sha256(real.read_bytes()).hexdigest()
        except OSError:
            made.note = "the file is gone"
            return
        if made.checksum is not None and made.checksum != now:
            made.note = "the file was changed or written again since"
        else:
            made.checksum = now

    def _changes(self, step: Task) -> list[Change]:
        rows = (
            self.db.query(IntegrationProposal)
            .filter_by(task_id=step.id)
            .order_by(IntegrationProposal.created_at)
        )
        found = []
        for row in rows:
            added, removed = _lines_changed(row.diff_text or "")
            facts = _dict(row.verification_json)
            checks = [self._check(item) for item in facts.get("checks") or [] if _dict(item)]
            problem = row.rejected_reason or row.error_message
            found.append(
                Change(
                    at=_at(row.created_at),
                    proposal_id=row.id,
                    files=[str(name) for name in row.changed_files_json or []],
                    added=added,
                    removed=removed,
                    status=row.status,
                    target=row.target_branch,
                    approved_by=row.approved_by,
                    merge_commit=row.merge_commit,
                    problem=self._safe(problem) if problem else None,
                    checks=checks,
                    check_runs=self._check_runs(row.id),
                )
            )
        return found

    def _check(self, item: dict[str, Any]) -> Check:
        result = {"PASSED": "passed", "FAILED": "failed"}.get(str(item.get("status")))
        code = item.get("exit_code")
        why = item.get("found") or item.get("reason_code")
        if not why and result == "failed" and code is not None:
            why = f"exit code {code}"
        return Check(
            what=self._safe(item.get("command") or item.get("check_type")),
            kind=str(item.get("check_type")),
            result=result or "did not run",  # type: ignore[arg-type]
            why=self._safe(why) if why else None,
            seconds=item.get("duration_seconds"),
        )

    def _looked_at(self, step: Task) -> dict[str, int]:
        row = (
            self.db.query(Artifact.metadata_json)
            .filter_by(task_id=step.id, artifact_type=RECORD)
            .order_by(Artifact.created_at.desc(), Artifact.id.desc())
            .first()
        )
        entries = _dict(row[0]).get("entries") if row is not None else None
        return dict(Counter(str(_dict(item).get("result")) for item in entries or []))

    def _check_runs(self, proposal_id: str) -> int:
        """How often the same checks ran for this change."""
        rows = self.db.query(IntegrationCheck.check_type, IntegrationCheck.command).filter_by(
            proposal_id=proposal_id
        )
        return max(Counter(tuple(row) for row in rows).values(), default=0)

    # -- what went wrong ---------------------------------------------------------------------------

    def _failures(
        self,
        ids: list[str],
        decisions: list[RoutingDecision],
        runs: list[WorkerRun],
        changes: list[Change],
    ) -> list[Failure]:
        found = []
        for row in self.db.query(TaskCheckpoint).filter(
            TaskCheckpoint.task_id.in_(ids), TaskCheckpoint.checkpoint_type == STEP_FAILED
        ):
            facts = _dict(row.payload_json)
            code, said = facts.get("code"), str(facts.get("error") or "")
            found.append(
                Failure(
                    at=_at(row.created_at),
                    who=str(facts.get("agent") or "a senior"),
                    kind=what_went_wrong(str(code) if code else None, said),
                    what=self._safe(said),
                )
            )
        told: set[tuple[str, str, str]] = set()
        for run in runs:
            if run.execution_status not in {"failed", "rate_limited"}:
                continue
            told.add((_without_try(run.request_id), run.provider_type, run.model_id))
            found.append(
                Failure(
                    at=_at(run.completed_at or run.created_at),
                    who=model_name(run.provider_type, run.model_id),
                    kind=what_went_wrong(run.error_code, run.error_message),
                    what=self._safe(run.error_message or run.error_code),
                )
            )
        for decision in decisions:
            facts = _dict(decision.outcome_json)
            status, senior = facts.get("status"), decision.routing_mode == BY_SENIOR_ROUTER
            if senior or status not in {"rejected", "failed"}:
                continue  # A senior leaves its own record above.
            request = _without_try(decision.request_id or "")
            asked = (request, decision.selected_provider or "", decision.selected_model or "")
            if status == "failed" and asked in told:
                continue
            issues = facts.get("issues") or []
            code = str(facts.get("error") or "") or None
            found.append(
                Failure(
                    at=_at(decision.created_at),
                    who=model_name(decision.selected_provider, decision.selected_model),
                    kind="answer not accepted" if status == "rejected" else what_went_wrong(code),
                    what=self._safe(" ".join(map(str, issues)) or what_went_wrong(code)),
                )
            )
        found += [
            Failure(at=change.at, who="the checks", kind="check failed", what=self._safe(
                f"{check.what}: {check.why}" if check.why else check.what
            ))
            for change in changes
            for check in change.checks
            if check.result == "failed"
        ]  # fmt: skip
        return sorted(found, key=lambda one: one.at)

    def _tried_again(
        self,
        step: Task,
        turns: list[Turn],
        choices: list[Choice],
        runs: list[WorkerRun],
        changes: list[Change],
    ) -> list[str]:
        found = []
        if self.db.query(TaskCheckpoint).filter_by(
            task_id=step.id, checkpoint_type=ASKED_AGAIN
        ).count():
            found.append("you asked for another answer to this step")
        seniors = [agent for _turn, agent in turns]
        for before, after in zip(seniors, seniors[1:], strict=False):
            how = "was asked again" if before == after else f"took over from {before}"
            found.append(f"{after} {how}")
        parts: dict[str | None, list[Choice]] = {}
        for choice in choices:
            if choice.level == "free model" and choice.who and not choice.only_a_check:
                parts.setdefault(choice.part, []).append(choice)
        for part, asked in parts.items():
            # Many jobs of a step are no second try. Only what follows a failure is one.
            failed = [at for at, one in enumerate(asked) if one.result in {"rejected", "failed"}]
            tries = [asked[at] for at in failed] + (asked[failed[-1] + 1 :][:1] if failed else [])
            if len(tries) > 1:
                about = f" for {part}" if part else ""
                names = dict.fromkeys(str(one.who) for one in tries)
                found.append(f"free models tried {len(tries)} times{about}: {', '.join(names)}")
        for run in runs:
            if run.retry_count:
                name = model_name(run.provider_type, run.model_id)
                found.append(f"{name} was sent the same request {run.retry_count + 1} times")
        rows = (
            self.db.query(TaskCheckpoint.payload_json)
            .filter_by(task_id=step.id, checkpoint_type=CORRECTION_CHECKPOINT)
            .order_by(TaskCheckpoint.created_at)
        )
        for (payload,) in rows:
            facts = _dict(payload)
            by = "you" if facts.get("said_by") == "person" else "the checks"
            why = self._safe(facts.get("reason"), 200)
            found.append(f"sent back for correction by {by}: {why}")
        found += [
            f"the checks ran {change.check_runs} times for {short_id(change.proposal_id)}"
            for change in changes
            if change.check_runs > 1
        ]
        return list(dict.fromkeys(found))

    # -- what it cost ------------------------------------------------------------------------------

    def _cost(self, turns: list[Turn], runs: list[WorkerRun]) -> Cost:
        return Cost(seniors=cost_of_seniors(turns), free=cost_of_free_models(self.db, runs))


def _finished(turns: list[Turn]) -> list[str]:
    return _last_ones([agent for turn, agent in turns if turn.status == "completed"])


def _who_began(turns: list[Turn], runs: list[WorkerRun]) -> list[str]:
    """Without the requests of API models at senior level, which are parts of a turn."""
    began = [(_at(turn.started_at), agent) for turn, agent in turns] + [
        (_at(run.created_at), model_name(run.provider_type, run.model_id))
        for run in runs
        if not run.request_id.startswith(SENIOR_REQUESTS)
    ]
    return _last_ones([who for _when, who in sorted(began)])


def cost_of_seniors(turns: Iterable[Turn]) -> list[SeniorCost]:
    """For each agent, what its turns took. An unknown part makes no zero of the whole."""
    found: dict[str, SeniorCost] = {}
    for turn, agent in turns:
        cost = found.setdefault(agent, SeniorCost(agent=agent))
        usage = _dict(turn.usage_json)
        tokens = _dict(usage.get("tokens"))
        given = _count(tokens.get("input_tokens"))
        cached = _count(tokens.get("cached_input_tokens"))
        units = quota_units(agent, tokens)
        # Only if it is known of all of them. A part would look like the whole.
        cost.quota_units = units if not cost.turns else (
            cost.quota_units + units if units is not None and cost.quota_units is not None else None
        )  # fmt: skip
        cost.turns += 1
        if given is not None:
            cost.new_input = _plus(cost.new_input, _new_part(given, cached or 0, tokens))
        cost.cached_input = _plus(cost.cached_input, cached)
        cost.output = _plus(cost.output, _count(tokens.get("output_tokens")))
        cost.silent_turns += _count(tokens.get("total_tokens")) is None and given is None
        cost.partial_turns += usage.get("quota_status") == INCOMPLETE
        cost.seconds += seconds_of(turn) or 0.0
    for cost in found.values():
        cost.seconds = round(cost.seconds, 1)
    return list(found.values())


def _new_part(given: int, cached: int, tokens: dict[str, Any]) -> int:
    """Codex counts cached input as a part of the input. Others can name it beside the input,
    and then the total has room for both."""
    all_apart = given + cached + (_count(tokens.get("output_tokens")) or 0)
    beside = cached > given or (_count(tokens.get("total_tokens")) or 0) >= all_apart
    return given if beside else given - cached


def seconds_of(turn: ProviderTurn) -> float | None:
    if turn.started_at is None or turn.completed_at is None:
        return None
    return max(0.0, (_at(turn.completed_at) - _at(turn.started_at)).total_seconds())


def output_of(run: WorkerRun) -> int:
    """Thoughts count as output. Some providers name them only in the total."""
    thought = (run.total_tokens or 0) - (run.prompt_tokens or 0) if run.prompt_tokens else 0
    return max(run.completion_tokens or 0, thought)


def cached_by_request(db: Session, requests: Collection[str]) -> dict[str, int]:
    """The input that a provider had seen before, for the requests of which it said so."""
    wanted, found = list(requests), {}
    name = ModelUsageSnapshot.usage_json["request_id"].as_string()
    for start in range(0, len(wanted), 500):
        rows = db.query(ModelUsageSnapshot.usage_json).filter(name.in_(wanted[start : start + 500]))
        for (usage,) in rows:
            cached = _count(_dict(usage).get("cached_input_tokens"))
            if cached is not None:
                found[str(usage["request_id"])] = cached
    return found


def cost_of_free_models(db: Session, runs: list[WorkerRun]) -> FreeCost:
    """Requests of an API model at senior level are left out: they are counted with its turns."""
    cost = FreeCost()
    runs = [run for run in runs if not run.request_id.startswith(SENIOR_REQUESTS)]
    for run in runs:
        cost.requests += 1
        cost.seconds += run.duration_seconds or 0.0
        if run.execution_status in {"failed", "rate_limited"}:
            cost.failed += 1
        elif run.execution_status == "completed":
            cost.silent += run.total_tokens is None
            cost.input += run.prompt_tokens or 0
            cost.output += output_of(run)
            cost.tokens += run.total_tokens or 0
            name = model_name(run.provider_type, run.model_id)
            cost.by_model[name] = cost.by_model.get(name, 0) + (run.total_tokens or 0)
    known = cached_by_request(db, [run.request_id for run in runs])
    cost.cached_input = sum(known.values()) if known else None
    cost.seconds = round(cost.seconds, 1)
    return cost


def _last_ones(names: list[str]) -> list[str]:
    """Each name once, in the order in which it came last."""
    return list(dict.fromkeys(reversed(names)))[::-1]


def _state(task: Task) -> str:
    return _IN_WORDS.get(task.status, _WAITING)


def _state_of_all(root: Task, steps: list[Task]) -> str:
    """An objective keeps its first status until everything is done, so its steps are counted."""
    state = _state(root)
    if steps == [root] or root.status == TaskStatus.COMPLETED.value:
        return state
    done = sum(step.status == TaskStatus.COMPLETED.value for step in steps)
    counted = f"{done} of {len(steps)} steps done"
    return counted if state == _WAITING else f"{state}, {counted}"


def _lines_changed(diff: str) -> tuple[int, int]:
    """Only inside of a hunk: a line of the file itself can begin with ++ or --."""
    counts, in_hunk = Counter[str](), False
    for line in diff.split("\n"):
        if line.startswith(("diff --git ", "@@")):
            in_hunk = line.startswith("@@")
        elif in_hunk:
            counts[line[:1]] += 1
    return counts["+"], counts["-"]


def _without_try(request: str) -> str:
    """The worker pool adds a number if another model gets the same request."""
    return re.sub(r"-\d{1,2}$", "", request)


def explain(db: Session, task: Task) -> Story:
    """The story of an objective, or of one step of it."""
    return _Teller(db).story(task)


def who_worked(db: Session, task: Task) -> list[str]:
    """Whose work a task, its steps and their parts are."""
    teller, ids = _Teller(db), _parts_below(db, task)
    return [*_finished(teller._turns(ids)), *teller._models(ids)]


# -- in words --------------------------------------------------------------------------------------

Line = tuple[str, str]  # The text and its style.


def took(seconds: float | None) -> str:
    if seconds is None:
        return "unknown"
    if seconds < 10:
        return f"{seconds:.1f}s"
    minutes, rest = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m {rest:02d}s" if minutes else (
        f"{rest}s"
    )  # fmt: skip


def _many(count: int, one: str, more: str | None = None) -> str:
    return f"{count:,} {one if count == 1 else more or one + 's'}"


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[:limit].rstrip()}..."


def _files(names: list[str], limit: int) -> str:
    more = f" and {len(names) - limit} more" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more if names else "no file"


def senior_cost_in_words(cost: SeniorCost, *, short: bool = False) -> str:
    turns = _many(cost.turns, "turn")
    least = "at least " if cost.partial_turns or 0 < cost.silent_turns < cost.turns else ""
    if cost.new_input is None and cost.output is None:
        return f"{cost.agent}: {turns}, tokens not reported, {took(cost.seconds)}"
    given, out = (cost.new_input or 0) + (cost.cached_input or 0), cost.output or 0
    if short:
        return f"{cost.agent}: {turns}, {least}{given + out:,} tokens, {took(cost.seconds)}"
    # Without a word about the cache nobody knows how much of the input was really new.
    known = cost.cached_input is not None
    told = f"{cost.new_input or 0:,} new, {cost.cached_input:,} cached" if known else (
        f"{given:,} in (cached part not reported)"
    )  # fmt: skip
    units = "not known" if cost.quota_units is None else f"{cost.quota_units:,}"
    return (
        f"{cost.agent}: {turns}, {least}{told}, {out:,} out, quota units {units}, "
        f"{took(cost.seconds)}"
    )


def free_cost_in_words(cost: FreeCost) -> str:
    failed = f" ({cost.failed} failed)" if cost.failed else ""
    return (
        f"free models: {_many(cost.requests, 'request')}{failed}, {cost.tokens:,} tokens, "
        f"{took(cost.seconds)}"
    )


def _cost_lines(cost: Cost, *, short: bool = False) -> list[str]:
    told = [senior_cost_in_words(item, short=short) for item in cost.seniors]
    return [*told, free_cost_in_words(cost.free)] if cost.free.requests else told


def _checks_in_words(change: Change) -> str:
    if not change.checks:
        return "no checks ran"
    counts = Counter(check.result for check in change.checks)
    return "checks: " + ", ".join(f"{count} {result}" for result, count in counts.items())


def _looked_at_in_words(step: Step) -> str:
    counts = ", ".join(f"{count} {result}" for result, count in step.looked_at.items())
    return f"single statements: {counts}" if counts else ""


def _change_in_words(change: Change, files: int) -> str:
    where = f", merged as {change.merge_commit[:12]}" if change.merge_commit else (
        f", {change.status.replace('_', ' ').lower()}"
    )  # fmt: skip
    return (
        f"{_files(change.files, files)} (+{change.added} -{change.removed}), proposal "
        f"{short_id(change.proposal_id)}{where}; {_checks_in_words(change)}"
    )


def _who_in_words(step: Step) -> str:
    """The last worker and the reason for it, in one sentence."""
    if step.done_in:
        return f"Done together with {step.done_in}, which saved a turn"
    if not step.worked:
        if not step.asked:
            nobody = step.choices and step.choices[-1].who is None
            return "Nobody could do it then" if nobody else "Nobody has worked on it"
        so_far = f"; accepted so far: work of {', '.join(step.helped)}" if step.helped else ""
        return f"Nobody has finished it; {step.asked[-1]} was asked last{so_far}"
    last = step.worked[-1]
    picked = [
        choice
        for choice in step.choices
        if choice.who == last and choice.why and not choice.only_a_check
    ]
    why = f", because {picked[-1].why[0]}" if picked else ""
    others = f"; before it {', '.join(step.worked[:-1])}" if step.worked[:-1] else ""
    if not step.helped:
        if step.status in _HAS_A_RESULT:
            return f"{last} did it{why}{others}"
        return f"It is not done; {last} worked on it{why}{others}"
    return f"{last} had the lead{why}{others}; it had accepted work of {', '.join(step.helped)}"


def _short(step: Step) -> list[str]:
    told = [_who_in_words(step)]
    if step.changes:
        looked_at = _looked_at_in_words(step)
        told.append(
            f"Changed: {_change_in_words(step.changes[-1], 3)}"
            + (f"; {looked_at}" if looked_at else "")
        )
    in_out = []
    if known := [given for given in step.given if given.bytes]:
        newest = known[-1]
        in_out.append(
            f"Given: {newest.bytes:,} bytes of project notes, about {newest.estimated_tokens:,} "
            "tokens"
        )
    if sent := [row for row in step.deliveries if row["kind"] == "message"]:
        again = sum(
            int(row["bytes"])
            for row in step.deliveries
            if row["known_before"] == SAME_READER and row["form"] in (WHOLE, PART)
        )
        told_twice = f", {size(again)} of it a second time" if again else ""
        whole = size(sum(int(row["bytes"]) for row in sent))
        in_out.append(f"{_many(len(sent), 'message')} to models, {whole}{told_twice}")
    if step.made:
        in_out.append(f"{'made' if in_out else 'Made'}: {_many(len(step.made), 'artifact')}")
    if in_out:
        told.append("; ".join(in_out))
    if step.failures:
        first = step.failures[-1]
        more = f" ({len(step.failures)} failures in all)" if len(step.failures) > 1 else ""
        told.append(f"Failed: {first.who}: {_cut(first.what or first.kind, 120)}{more}")
    if step.tried_again:
        told.append(f"Again: {_cut('; '.join(step.tried_again), 160)}")
    if costs := _cost_lines(step.cost, short=True):
        told.append(f"Cost: {'; '.join(costs)}")
    return told


def _full(step: Step) -> list[str]:
    told = [f"Task {step.task_id}", _who_in_words(step)]

    def group(title: str, lines: Iterable[str]) -> None:
        if shown := list(lines):
            told.append(f"{title}:")
            told.extend(f"  {line}" for line in shown)

    group("Chosen", (line for choice in step.choices for line in _choice_lines(choice)))
    group("Given", (given_in_words(item) for item in step.given))
    group("Sent to models", (str(row["in_words"]) for row in step.deliveries))
    looked = [f"Free models looked up: {', '.join(step.looked_up)}"] if step.looked_up else []
    if step.cost.seniors:
        looked.append("What a senior opens in its own copy is not recorded")
    group("Read", looked)
    group("Made", (_made_in_words(item) for item in step.made))
    for change in step.changes:
        group("Changed", [_change_in_words(change, 1000), *_change_lines(change)])
    if step.looked_at and step.changes:
        proposal = short_id(step.changes[-1].proposal_id)
        said = f"{_looked_at_in_words(step)} (each one: agentos integration quality {proposal})"
        group("Looked at", [said])
    group("Failed", (f"{_time(one.at)}{one.who}, {one.kind}: {one.what}" for one in step.failures))
    group("Tried again", step.tried_again)
    group("Cost", [*_cost_lines(step.cost), *_by_model(step.cost.free)])
    return told


def _time(moment: datetime) -> str:
    return f"{moment.astimezone():%d %b %H:%M:%S} " if moment.year > 1970 else ""


# "chosen" stays if AgentOS was stopped before the answer came.
_RESULTS = {"chosen": "none was recorded", "not_checked": "not checked"}


def _choice_lines(choice: Choice) -> list[str]:
    about = f" for {choice.part}" if choice.part else ""
    about += " to compare the answer with the question" if choice.only_a_check else ""
    reasons = "; ".join(choice.why)
    result = _RESULTS.get(choice.result, choice.result)
    result += f" ({choice.problem})" if choice.problem else ""
    lines = [
        f"{_time(choice.at)}{choice.who or 'nobody could do it then'}{about}"
        + (f": {reasons}" if reasons else "")
        + (f". Result: {result}" if result and choice.who else "")
    ]
    if choice.failed_before:
        lines.append(f"  Before that: {', '.join(choice.failed_before)}")
    return lines + [f"  Not possible: {line}" for line in choice.ruled_out]


def given_in_words(given: Given) -> str:
    if not given.bytes:
        return f"{given.worker}: nothing from the project notes"
    text = (
        f"{given.worker}: {given.bytes:,} bytes, about {given.estimated_tokens:,} tokens "
        f"(all shared files: about {given.all_files_tokens:,}): {', '.join(given.parts)}"
    )
    text += f". Left out: {', '.join(given.left_out)}" if given.left_out else ""
    return text + (". The same as before" if given.same_as_before else "")


def _made_in_words(made: Made) -> str:
    size = "size unknown" if made.bytes is None else f"{made.bytes:,} bytes"
    checksum = f", sha256 {made.checksum}" if made.checksum else ""
    by = f" by {made.by}" if made.by else ""
    note = f" ({made.note})" if made.note else ""
    return f"{made.kind}{by}: {size}{checksum}{note}" + (f", {made.path}" if made.path else "")


def _change_lines(change: Change) -> list[str]:
    person = {"tui": "you in the terminal", "cli": "you on the command line"}
    by = person.get(change.approved_by or "", change.approved_by)
    lines = [f"approved by {by}"] if by else []
    lines += [f"merge commit {change.merge_commit}"] if change.merge_commit else []
    lines += [f"problem: {change.problem}"] if change.problem else []
    for check in change.checks:
        why = f" ({check.why})" if check.why else ""
        time = f" in {took(check.seconds)}" if check.seconds else ""
        lines.append(f"{check.kind}: {check.what}: {check.result}{why}{time}")
    return lines


def _by_model(cost: FreeCost) -> list[str]:
    if not cost.requests:
        return []
    cached = "not reported" if cost.cached_input is None else f"{cost.cached_input:,}"
    lines = [f"  input {cost.input:,}, of it cached {cached}; output {cost.output:,}"]
    return lines + [f"  {name}: {tokens:,} tokens" for name, tokens in cost.by_model.items()]


def wrapped(line: str, width: int) -> str:
    """For a window: what is longer goes on below its own words, and no ID is cut in two."""
    indent = line[: len(line) - len(line.lstrip())]
    return textwrap.fill(
        line.strip(), max(40, width - 1), initial_indent=indent, subsequent_indent=f"{indent}  ",
        break_long_words=False, break_on_hyphens=False,
    )  # fmt: skip


def in_words(story: Story, *, full: bool = False) -> list[Line]:
    """Lines to print. About one screen, or everything with ``full``."""
    request = story.objective if full else _cut(story.objective, 200)
    lines: list[Line] = [
        (request, "bold"),
        (f"Objective {short_id(story.objective_id)}: {story.state}", ""),
    ]
    for said in story.failed_before:
        lines.append((f"An earlier plan failed: {said if full else _cut(said, 160)}", ""))
    for number, step in enumerate(story.steps, 1):
        lines.append((f"{number}. {step.name}: {step.state}  [{short_id(step.task_id)}]", "bold"))
        begun = step.choices or step.worked or step.done_in or step.cost.seniors or step.failures
        if not begun and not full:
            continue  # Its state says it all.
        lines += [(f"   {line}", "") for line in (_full(step) if full else _short(step))]
    if full and story.made:
        lines.append(("For the whole objective", "bold"))
        lines += [(f"   {_made_in_words(item)}", "") for item in story.made]
    if costs := _cost_lines(story.cost):
        lines.append(("What it cost", "bold"))
        lines += [(f"   {line}", "") for line in costs]
    return lines
