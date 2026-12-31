"""A person reads the plan before anything is built on it, and may want it another way.

The one who planned is asked once more, with the plan as it was and the words of the person. What
follows waits for the new plan. Work that has begun is never touched here.
"""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.core.alone import alone
from app.core.task_state import transition_task
from app.database.models import (
    Artifact,
    ProviderTurn,
    Task,
    TaskCheckpoint,
    TaskDependency,
    TaskStatus,
    WorkerRun,
)
from app.database.models import Session as SessionRow
from app.orchestration.contract import contract_of, store_contract
from app.security.redaction import SecretRedactor
from app.services.earlier import BUT, is_a_job

PLANNER = "senior_architect"
ACCEPTED = "plan_accepted"
CHANGED = "plan_changed"
LEFT_OUT = "Left out, as you asked"  # At a step that the person does not want.
_NOT_BEGUN = frozenset(
    {TaskStatus.CREATED.value, TaskStatus.PLANNED.value, TaskStatus.READY.value}
)
_OVER = frozenset({TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value})

_THING = r"(?:tests?|docs?|documentation)"
_THINGS = rf"{_THING}(?:(?:\s*,\s*|\s+(?:and|or)\s+)(?:the\s+|any\s+|all\s+)?{_THING})*"
# "Leave out the tests for the web page" and "tests.py" are about less than the whole step.
_ALL_OF_IT = (
    r"(?=\s*(?:$|[,;:!?)]|\.(?!\w)|(?:and|but|then|please|for now|this time|completely|at all|"
    r"needed)\b))"
)
_LEAVES_OUT = re.compile(
    r"(?:^|[,.;:]\s*|\b(?:and|but|then|please|do it)\s+)"
    r"(?:(?:leave out|skip|omit|drop|do without|without|no)\s+"
    rf"(?:(?:the|any|all|writing)\s+)*({_THINGS}){_ALL_OF_IT}"
    rf"|leave\s+(?:(?:the|any|all)\s+)*({_THINGS})\s+out\b)",
    re.I | re.M,
)
# "It has one file and no docs. Add them." says what is missing, and not what to leave out.
_COMPLAINS = re.compile(
    r"\?|\bmiss(?:es|ing)?\b|\bwhy\b|\b(?:add|write|include)\s+(?:them|those|some|it|both)\b|"
    r"\b(?:has|have|had|see|contains?|there(?:'s|\s+is|\s+are))\b(?!\s+to\b)[^.;:!?]*"
    r"\b(?:no|without)\b",
    re.I,
)


class PlanInUseError(ValueError):
    """Somebody has begun to work with this plan, so it cannot change under their hands."""


def _after(db: Session, plan: Task) -> list[Task]:
    """The steps that work with the result of ``plan``."""
    return (
        db.query(Task)
        .join(TaskDependency, TaskDependency.task_id == Task.id)
        .filter(TaskDependency.depends_on_task_id == plan.id)
        .populate_existing()
        .all()
    )


def _has_begun(db: Session, step: Task) -> bool:
    """Whether an agent or a free model has worked on it. A step that was stopped is ready again.

    A session alone says nothing: the person can have refused before its agent got a word.
    """
    turns = db.query(ProviderTurn.id).join(SessionRow, ProviderTurn.session_id == SessionRow.id)
    return (
        step.status not in _NOT_BEGUN
        or turns.filter(SessionRow.task_id == step.id).first() is not None
        or any(
            db.query(kind.id).filter_by(task_id=step.id).first() is not None
            for kind in (WorkerRun, Artifact)
        )
    )


def _newest_plan(db: Session, objective_id: str, status: TaskStatus | None = None) -> Task | None:
    """The step that plans. Version 0.3.2 let an agent put a job of that name beside the steps."""
    plans = db.query(Task).filter_by(parent_task_id=objective_id, role_required=PLANNER)
    if status is not None:
        plans = plans.filter(Task.status == status.value)
    found = plans.order_by(Task.created_at.desc())
    return next((plan for plan in found if not is_a_job(db, plan)), None)


def plan_that_waits(db: Session, objective_id: str | None) -> Task | None:
    """The newest finished plan of this request, as long as nothing is built on it."""
    if objective_id is None:
        return None
    plan = _newest_plan(db, objective_id, TaskStatus.COMPLETED)
    steps = _after(db, plan) if plan is not None else []
    return plan if steps and not any(_has_begun(db, step) for step in steps) else None


def plan_not_begun(db: Session, objective_id: str | None) -> Task | None:
    """The step of this request that will make its plan, if nobody has worked on it yet."""
    plan = _newest_plan(db, objective_id) if objective_id is not None else None
    return plan if plan is not None and not _has_begun(db, plan) else None


def plan_to_decide(db: Session, objective_id: str | None) -> Task | None:
    """The same, but only if nobody has decided about it yet."""
    plan = plan_that_waits(db, objective_id)
    if plan is None:
        return None
    known = db.query(TaskCheckpoint.id).filter_by(task_id=plan.id, checkpoint_type=ACCEPTED)
    return plan if known.first() is None else None


def accept_plan(db: Session, plan: Task, how: str) -> None:
    """Keep that, and who decided it: the person, the time that ran out, or a setting."""
    db.add(TaskCheckpoint(task_id=plan.id, checkpoint_type=ACCEPTED, payload_json={"by": how}))
    db.commit()


def with_words(text: str, words: str) -> str:
    """A request with what the person said about it later."""
    said = SecretRedactor().redact_text(" ".join(words.split()))
    return f"{text.rstrip()}{BUT}{said}"


def leave_out(db: Session, objective_id: str | None, words: str) -> list[Task]:
    """Take out the steps that ``words`` do not want. Nobody else may write meanwhile."""
    steps = db.query(Task).filter_by(parent_task_id=objective_id).populate_existing().all()
    found = [step for step in steps if _is_left_out(db, step, words)]
    for step in found:
        _take_out(db, step)
    return found


def _add(db: Session, objective_id: str, words: str) -> list[Task]:
    left_out = leave_out(db, objective_id, words)
    # Whoever makes or reviews it later would else miss what the person said.
    for step in db.query(Task).filter(or_(Task.id == objective_id,
                                          Task.parent_task_id == objective_id)):  # fmt: skip
        if step.status not in _OVER:
            step.description = with_words(step.description, words)
    return left_out


def add_to_request(db: Session, step: Task, words: str) -> list[Task]:
    """What the person said about ``step`` belongs to its request. Returns the steps left out."""
    if step.parent_task_id is None:
        return []
    with alone(db):
        return _add(db, step.parent_task_id, words)


def change_plan(db: Session, plan: Task, words: str) -> list[Task]:
    """Have it planned once more with ``words`` in mind. The steps that follow wait for that.

    Returns the steps that are left out.
    """
    with alone(db):  # Another window could begin with the next step right now.
        db.refresh(plan)
        steps = _after(db, plan)
        if plan.status != TaskStatus.COMPLETED.value or any(_has_begun(db, s) for s in steps):
            raise PlanInUseError("The work with this plan has begun.")
        left_out = _add(db, str(plan.parent_task_id), words)
        again = Task(
            project_id=plan.project_id,
            parent_task_id=plan.parent_task_id,
            name=plan.name,
            description=with_words(plan.description, words),
            role_required=plan.role_required,
            priority=plan.priority,
            status=TaskStatus.READY.value,
            acceptance_criteria=list(plan.acceptance_criteria or []),
            # Steps are listed by their age. The new plan belongs before those that wait for it.
            created_at=plan.created_at + timedelta(microseconds=1),
        )
        db.add(again)
        db.flush()
        store_contract(db, again, contract_of(plan))
        for need in db.query(TaskDependency).filter_by(task_id=plan.id).all():
            db.add(
                TaskDependency(
                    task_id=again.id,
                    depends_on_task_id=need.depends_on_task_id,
                    dependency_type=need.dependency_type,
                )
            )
        for row in db.query(TaskDependency).filter_by(depends_on_task_id=plan.id).all():
            row.depends_on_task_id = again.id
        for step in steps:
            if step.status == TaskStatus.READY.value:
                transition_task(step.status, TaskStatus.PLANNED)
                step.status = TaskStatus.PLANNED.value
        said = again.description.rpartition(BUT)[2]
        db.add(
            TaskCheckpoint(
                task_id=again.id,
                checkpoint_type=CHANGED,
                payload_json={"plan_task_id": plan.id, "said": said},
            )
        )
    return left_out


def _is_left_out(db: Session, step: Task, words: str) -> bool:
    """ "Leave out the tests" is about a whole step, and no agent should be asked for it then."""
    said = "\n".join(line for line in words.splitlines() if not _COMPLAINS.search(line))
    named = " ".join(part for hit in _LEAVES_OUT.findall(said) for part in hit)
    kinds = {"test_engineer": "test", "documentation_writer": "doc"}
    word = kinds.get(step.role_required)
    return word is not None and word in named.lower() and not _has_begun(db, step)


def _take_out(db: Session, step: Task) -> None:
    """Cancel ``step``. Whoever waited for it now waits for what it had waited for."""
    needs = {row.depends_on_task_id for row in db.query(TaskDependency).filter_by(task_id=step.id)}
    for row in db.query(TaskDependency).filter_by(depends_on_task_id=step.id).all():
        known = {
            other.depends_on_task_id
            for other in db.query(TaskDependency).filter_by(task_id=row.task_id)
        }
        for need in needs - known:
            db.add(
                TaskDependency(
                    task_id=row.task_id,
                    depends_on_task_id=need,
                    dependency_type=row.dependency_type,
                )
            )
        db.delete(row)
        db.flush()
    transition_task(step.status, TaskStatus.CANCELLED)
    step.status, step.error_message = TaskStatus.CANCELLED.value, LEFT_OUT


def change_of(db: Session, task: Task) -> tuple[str, str] | None:
    """What the person said about the plan before this one, and that plan."""
    row = (
        db.query(TaskCheckpoint)
        .filter_by(task_id=task.id, checkpoint_type=CHANGED)
        .order_by(TaskCheckpoint.created_at.desc())
        .first()
    )
    if row is None:
        return None
    facts = row.payload_json or {}
    made = (
        db.query(Artifact.file_path)
        .filter_by(task_id=str(facts.get("plan_task_id")), artifact_type="worker_result")
        .order_by(Artifact.created_at.desc())
        .first()
    )
    try:
        before = Path(made[0]).read_text(encoding="utf-8") if made and made[0] else ""
    except (OSError, UnicodeDecodeError):
        before = ""
    return str(facts.get("said") or ""), before
