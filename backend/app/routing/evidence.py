"""What is known about the cost and the quality of each way of working, by kind of work.

Two sources. The benchmark of 26 December 2026: 15 tasks, each done by the tree and by one senior
alone, judged by checks that neither of them saw. And what this installation has measured itself
since then. Only numbers are used, never a word of a request, so projects can learn from each other.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.core.roles import REVIEWER_ROLES
from app.database.models import (
    IntegrationApprovalHistory,
    IntegrationProposal,
    ProjectIssue,
    ProviderTurn,
    Task,
    TaskCheckpoint,
    TaskStatus,
)
from app.database.models import Session as SessionRow
from app.observability.performance import senior_tokens
from app.routing.work_type import Work


class Strategy(StrEnum):
    TREE = "tree"  # A senior plans, free models make it, the senior judges.
    HYBRID = "hybrid"  # A senior plans and writes the core. Free models draft what stands apart.
    SENIOR = "senior"  # One senior does it from beginning to end.
    # One strong free model does the whole task. If it cannot, one senior starts afresh.
    LADDER = "ladder"


# One author does everything. Nobody drafts for them, and no second one reads it as a rule.
ONE_AUTHOR = frozenset({Strategy.SENIOR, Strategy.LADDER})


# One step for a senior, or what it is for the sake of security. There is nothing to choose.
ONE_STEP = frozenset({Work.OTHER, Work.SECURITY})
CHOSEN = "strategy"  # The kind of record in which the choice for a request is kept.


class Run(BaseModel):
    """One finished piece of work, or the mean of several with the same way of working."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    work: Work
    strategy: Strategy
    units: int  # Senior credit: new input 1, cached 0.1, output 5.
    # What one senior alone needed for the very same task. Without it, only the kind is known.
    alone: int | None = None
    quality: float  # Share of unseen checks that passed, or 1 if a person took it as it was.
    minutes: float = 0.0
    corrections: int = 0
    measured_here: bool = False
    # Which task it was. Nine runs of one task say less than nine tasks.
    task: str = ""


def _alone(task: str, work: Work, units: int, quality: float, minutes: float) -> Run:
    return Run(
        work=work, strategy=Strategy.SENIOR, units=units, quality=quality, minutes=minutes,
        task=task,
    )  # fmt: skip


def _tree(
    task: str, work: Work, units: int, alone: int, quality: float, minutes: float,
    corrections: int = 0,
) -> Run:  # fmt: skip
    return Run(
        work=work, strategy=Strategy.TREE, units=units, alone=alone, quality=quality,
        minutes=minutes, corrections=corrections, task=task,
    )  # fmt: skip


# docs/evaluation/data/results.csv: Codex alone (means of one or two runs), and the last version of
# the tree that was measured (C4, one run each). A failure is in it with its cost.
BENCHMARK: tuple[Run, ...] = (
    _alone("s9", Work.TEXTS, 17_919, 1.0, 0.6),
    _alone("h1", Work.DATA, 20_851, 0.95, 0.7),
    _alone("h2", Work.TOOL, 36_179, 0.96, 1.2),
    _alone("k1", Work.TOOL, 30_568, 1.0, 1.1),
    _alone("h3", Work.PROGRAM, 55_527, 0.95, 1.9),
    _alone("h8", Work.PROGRAM, 42_283, 0.97, 1.4),
    _alone("h9", Work.PROGRAM, 44_774, 0.38, 1.4),
    _alone("m9", Work.PROGRAM, 53_872, 0.97, 1.9),
    _alone("p5", Work.PROGRAM, 51_948, 1.0, 2.0),
    _alone("k2", Work.CHANGE, 53_856, 0.93, 1.6),
    _alone("k3", Work.CHANGE, 40_260, 0.83, 1.1),
    _alone("k4", Work.CHANGE, 57_172, 0.89, 1.6),
    _alone("h4", Work.CHANGE, 46_813, 1.0, 1.0),
    _alone("h5", Work.RESTRUCTURE, 52_186, 0.95, 1.2),
    _alone("h6", Work.TESTS, 43_924, 0.95, 1.4),
    _alone("h7", Work.DOCS, 52_074, 0.97, 1.4),
    _tree("s9", Work.TEXTS, 9_220, 17_919, 1.0, 5.6),
    _tree("h1", Work.DATA, 27_568, 20_851, 0.83, 7.7),
    _tree("h2", Work.TOOL, 28_974, 36_179, 0.96, 5.2),
    _tree("k1", Work.TOOL, 12_760, 30_568, 1.0, 3.5),
    _tree("h3", Work.PROGRAM, 96_830, 55_527, 0.87, 9.6, 1),
    _tree("h8", Work.PROGRAM, 67_791, 42_283, 1.0, 5.4),
    _tree("h9", Work.PROGRAM, 155_214, 44_774, 0.0, 11.9),
    _tree("m9", Work.PROGRAM, 133_978, 53_872, 0.0, 6.7, 2),
    _tree("k2", Work.CHANGE, 75_772, 53_856, 0.93, 10.6),
    _tree("k3", Work.CHANGE, 44_373, 40_260, 0.72, 6.6),
    _tree("k4", Work.CHANGE, 84_696, 57_172, 0.86, 9.6),
    _tree("h4", Work.CHANGE, 49_674, 46_813, 0.92, 7.5),
    _tree("h5", Work.RESTRUCTURE, 59_538, 52_186, 0.36, 8.6),
    _tree("h6", Work.TESTS, 37_596, 43_924, 0.05, 5.3),
    _tree("h7", Work.DOCS, 79_146, 52_074, 0.93, 4.5),
)
# From the experiments of 24 and 25 December, with versions before (docs/STATUS.md).
EARLIER: tuple[Run, ...] = (
    # Ten smaller tasks by one senior alone, once each. All ten, also where they do not help.
    _alone("x0", Work.TEXTS, 8_034, 1.0, 0.5),
    _alone("x1", Work.TEXTS, 4_072, 1.0, 0.5),
    _alone("x2", Work.TEXTS, 7_485, 1.0, 0.5),
    _alone("x3", Work.DATA, 10_340, 1.0, 0.5),
    _alone("x4", Work.TEXTS, 9_562, 1.0, 0.5),
    _alone("x5", Work.TEXTS, 2_162, 0.83, 0.5),
    _alone("x6", Work.TEXTS, 11_805, 1.0, 0.5),
    _alone("x7", Work.TEXTS, 4_248, 1.0, 0.5),
    _alone("x8", Work.TEXTS, 11_528, 1.0, 0.5),
    _alone("x9", Work.CHANGE, 26_031, 1.0, 1.0),
    # Four of these texts by the tree, two runs each. One had 111 words instead of at most 110.
    _tree("x0", Work.TEXTS, 4_383, 8_034, 1.0, 2.0),
    _tree("x0", Work.TEXTS, 2_348, 8_034, 1.0, 2.0),
    _tree("x2", Work.TEXTS, 2_588, 7_485, 1.0, 2.0),
    _tree("x2", Work.TEXTS, 2_561, 7_485, 1.0, 2.0),
    _tree("x4", Work.TEXTS, 2_304, 9_562, 1.0, 2.0),
    _tree("x4", Work.TEXTS, 2_398, 9_562, 1.0, 2.0),
    _tree("x6", Work.TEXTS, 3_562, 11_805, 1.0, 2.0),
    _tree("x6", Work.TEXTS, 7_971, 11_805, 0.75, 2.0),
    # The page, post and table of the benchmark: eight more rounds of this one task.
    _alone("s9", Work.TEXTS, 21_508, 1.0, 0.8),
    *(
        _tree("s9", Work.TEXTS, units, 21_508, 1.0, 5.0)
        for units in (14_566, 12_787, 9_534, 12_987, 10_520, 9_010, 9_581, 9_984)
    ),
)
MEASURED = BENCHMARK + EARLIER
MOST_OWN = 200  # The newest requests of this installation that count.


def own_runs(db: Session) -> list[Run]:
    """What the finished requests of this installation have cost, and whether they were taken."""
    rows = (
        db.query(Task, TaskCheckpoint.payload_json)
        .join(TaskCheckpoint, TaskCheckpoint.task_id == Task.id)
        .filter(
            TaskCheckpoint.checkpoint_type == CHOSEN,
            Task.status.in_((TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value)),
        )
        .order_by(Task.created_at.desc())
        .limit(MOST_OWN)
    )
    found: dict[str, Run] = {}
    for root, payload in rows:
        if root.id not in found and (run := _run_of(db, root, payload or {})) is not None:
            found[root.id] = run
    return list(found.values())


def _run_of(db: Session, root: Task, chosen: dict[str, object]) -> Run | None:
    steps = {key for (key,) in db.query(Task.id).filter_by(parent_task_id=root.id)}
    spent = senior_tokens(db, steps)
    stand_ins = senior_tokens(db, steps, api=True).turns  # They cost nothing of this quota.
    if stand_ins or not spent.quota_known or spent.source != "OBSERVED":
        return None  # A sum with a hole would make this way look cheap.
    try:
        work, strategy = Work(str(chosen.get("work"))), Strategy(str(chosen.get("strategy")))
    except ValueError:
        return None
    changes = (
        db.query(IntegrationProposal)
        .filter(IntegrationProposal.task_id.in_(steps))
        .order_by(IntegrationProposal.created_at)
        .all()
    )
    if not changes or work in ONE_STEP:
        return None  # An answer, or given up before anything was made. Neither tells of the way.
    corrections = (
        db.query(TaskCheckpoint)
        .filter(TaskCheckpoint.task_id.in_(steps), TaskCheckpoint.checkpoint_type == "correction")
        .count()
    )
    late = (
        db.query(ProjectIssue)
        .filter(ProjectIssue.task_id.in_(steps), ProjectIssue.source.in_(REVIEWER_ROLES))
        .count()
    )
    # A person who merges it with Git themselves has taken it as well.
    by_hand = (
        db.query(IntegrationApprovalHistory)
        .filter(
            IntegrationApprovalHistory.proposal_id.in_([change.id for change in changes]),
            IntegrationApprovalHistory.action == "found_in_target",
        )
        .count()
    )
    taken = by_hand > 0 or any(change.status == "MERGED" for change in changes)
    # A person who had to send it back did not get what they asked for the first time.
    quality = max(0.5, 1.0 - 0.1 * (corrections + late)) if taken else 0.0
    turns = (
        db.query(ProviderTurn.started_at, ProviderTurn.completed_at)
        .join(SessionRow, ProviderTurn.session_id == SessionRow.id)
        .filter(SessionRow.task_id.in_(steps), ProviderTurn.completed_at.isnot(None))
        .all()
    )
    # Only the turns: in between, a change may have waited for its person until the next day.
    minutes = sum((end - begin).total_seconds() for begin, end in turns) / 60
    return Run(
        work=work, strategy=strategy, units=spent.quota, quality=quality,
        minutes=round(minutes, 1), corrections=corrections, measured_here=True,
        task=root.id,
    )  # fmt: skip
