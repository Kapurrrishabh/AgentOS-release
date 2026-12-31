"""Choose before the work begins: the tree, one senior alone, or something in between.

Delegating is no aim. It is right where it brings the same result for less senior credit, and that
is an exception so far. So one senior is the rule, and another way has to have shown for this kind
of work that it is as good and clearly cheaper. Quality is a condition, no price that can be paid.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.dag_scheduler import OBJECTIVE_ROLE
from app.core.switched_off import is_off
from app.database.models import AuditLog, Task, TaskCheckpoint
from app.inference.config import InferenceConfig
from app.inference.free_models import DOES_IT_ALONE, senior_names
from app.inference.requests_left import told_before_the_start
from app.inference.router import InferenceRouter
from app.inference.schemas.capability import BudgetPolicy, RoutingMode
from app.inference.schemas.request import RoutingRequirement
from app.orchestration.intent import is_harmless
from app.routing.evidence import CHOSEN, ONE_AUTHOR, ONE_STEP, Run, Strategy, own_runs
from app.routing.forecast import Forecast, forecast
from app.routing.work_type import Profile, Work, profile_of
from app.security.data_policy import DataClass, class_of_project
from app.security.private_work import sounds_like_it, sounds_private
from app.security.project_settings import free_first

AUTO = "auto"
CHOICES = (AUTO, *(item.value for item in Strategy))
# The same five runs as in the acceptance criteria, and of three tasks at least: nine runs of one
# task say little about a kind of work. This allows a way to be taken. It is no proof of quality:
# that needs five runs for each of eight tasks (docs/STATUS.md).
ENOUGH_RUNS = 5
ENOUGH_TASKS = 3
WORSE_BY_MOST = 0.02  # Of the checks of a stranger. More is a worse result, whatever it costs.
CHEAPER_BY = 0.15  # Less than that is within what two runs of the same way differ.
STOP_AT = 1.2  # Times the upper end of the forecast. Then nobody is asked again by itself.
NOTHING_TO_CHOOSE = ONE_STEP
CHANGES_CODE = frozenset(
    {
        "bug_investigation_repair",
        "documentation_generation",
        "feature_development",
        "large_refactoring",
        "test_generation_coverage",
    }
)


class Choice(BaseModel):
    """What was chosen for one request, and everything that it rests on."""

    model_config = ConfigDict(extra="forbid")

    strategy: Strategy
    asked_for: str = AUTO  # ``auto``, or what the person has set.
    work: Work
    why: list[str]
    sure: bool
    forecasts: list[Forecast] = Field(default_factory=list)
    free: list[str] = Field(default_factory=list)  # Free providers that can write now.
    # Free models that may do a whole task alone, for the first step of the ladder.
    alone: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    instead: str = ""
    # Senior units after which nothing is asked again without the person.
    stop_at: int = 0

    @property
    def forced(self) -> bool:
        return self.asked_for != AUTO

    @property
    def on_the_ladder(self) -> bool:
        """The person has set it, or AgentOS has chosen it. If they have set it and it is about
        something private, a senior does it, and still only after a yes."""
        return Strategy.LADDER in {self.asked_for, self.strategy}

    def of(self, strategy: Strategy) -> Forecast:
        return next(item for item in self.forecasts if item.strategy is strategy)


def free_writers(db: Session, mode: RoutingMode, *, code: bool) -> list[str]:
    """The free providers that could write a whole file now."""
    plan = InferenceRouter(db, config=InferenceConfig(default_mode=mode)).route(
        RoutingRequirement(
            task_type="code_generation" if code else "making",
            input_tokens_estimate=3000,
            max_output_tokens=3000,
            whole_files=True,
            budget_policy=BudgetPolicy.FREE_ONLY,
        ),
        persist=False,
    )
    return list(dict.fromkeys(item.provider_type for item in plan.ranked_candidates))


def strong_free_models(db: Session) -> list[str]:
    """Those that a person has allowed at senior level, the best first."""
    allowed = set(senior_names(db))
    return [name for name in DOES_IT_ALONE if name in allowed]


class FreeFirst(BaseModel):
    """Whether a strong free model may begin by itself: who does, or why nobody."""

    who: str = ""
    why_not: str = ""


def free_first_here(
    db: Session, project_id: str | None, request: str, mode: RoutingMode, *, small: bool,
    first_in_line: Callable[[list[str]], tuple[str | None, str]], if_harmless: bool = False,
) -> FreeFirst | None:  # fmt: skip
    """``None`` if the person has not switched that on.

    ``first_in_line`` knows who begins, and whom the person did not want in this project.
    ``if_harmless``: what it would be if the person called the request harmless. Only to find out
    whether it makes sense to ask them.
    """
    if not free_first(project_id):
        return None
    if not if_harmless and sounds_like_it(request) and not is_harmless(request):
        # Also behind a label. Nobody is asked here, so in doubt it is nothing for a free model.
        return FreeFirst(why_not="this sounds like a security hole, access or personal data")
    if class_of_project(project_id) is not DataClass.PUBLIC:
        return FreeFirst(why_not="this project is not marked PUBLIC")
    if mode in {RoutingMode.LOCAL, RoutingMode.LOCAL_ONLY}:
        return FreeFirst(why_not="nothing goes to the internet here")
    can = [name for name in strong_free_models(db) if not is_off(db, name)]
    if not can:
        return FreeFirst(why_not="no free model is allowed to do a whole task")
    _left, warning = told_before_the_start(db, can, small=small)
    if warning is not None:
        return FreeFirst(why_not=warning.rstrip("."))
    name, why = first_in_line(can)
    return FreeFirst(who=name) if name else FreeFirst(why_not=why.rstrip("."))


def choose(
    profile: Profile, asked_for: str, free: list[str], own: list[Run],
    strong: list[str] | None = None, first: FreeFirst | None = None,
) -> Choice:  # fmt: skip
    """The choice for a task. The same facts always give the same choice."""
    every = [forecast(profile.work, strategy, own) for strategy in Strategy]
    alone = next(item for item in every if item.strategy is Strategy.SENIOR)
    facts: dict[str, Any] = {
        "work": profile.work, "forecasts": every, "free": free, "alone": strong or [],
    }  # fmt: skip
    if asked_for == Strategy.LADDER and (profile.risk or profile.work is Work.SECURITY):
        # Free plans let people read what is sent, and nobody else reads this work.
        why = [
            "You have set it to ladder, but this may touch access, secrets or personal data.",
            "That is not for a free model, so you are asked before a senior starts.",
        ]
        return _finished(facts, Strategy.SENIOR, alone, alone, why, sure=True, asked_for=asked_for)
    if asked_for != AUTO:
        strategy = Strategy(asked_for)
        mine = next(item for item in every if item.strategy is strategy)
        return _finished(
            facts, strategy, alone, mine, [f"You have set it to {asked_for}."],
            sure=mine.runs >= ENOUGH_RUNS, asked_for=asked_for,
        )  # fmt: skip
    if profile.work in NOTHING_TO_CHOOSE:
        why = "It is about security." if profile.work is Work.SECURITY else "It is a single step."
        return _finished(facts, Strategy.SENIOR, alone, alone, [why], sure=True)
    if profile.risk:
        why = ["The request touches access, secrets or personal data."]
        return _finished(facts, Strategy.SENIOR, alone, alone, why, sure=True)
    refused, good = [], []
    if first is not None and profile.is_code:
        if first.who:
            mine = next(item for item in every if item.strategy is Strategy.LADDER)
            why = [
                "You have switched free_first on, so a strong free model begins: "
                f"{first.who.partition(':')[2]}."
            ]
            enough = mine.runs >= ENOUGH_RUNS
            return _finished(facts, Strategy.LADDER, alone, mine, why, sure=enough)
        refused.append(f"free first: {first.why_not}.")
    for item in every:
        if item.strategy in ONE_AUTHOR:
            continue  # The ladder is only taken if the person has set it, until it is measured.
        if (against := _against(item, alone, free)) is not None:
            refused.append(against)
        else:
            good.append(item)
    if good:
        best = min(good, key=lambda item: item.per_accepted)
        saved = 100 * (1 - best.units / alone.units)
        why = [
            f"With {profile.work.value} it was as good as one senior in {best.runs} measured runs "
            f"of {best.tasks} tasks, for about {saved:.0f}% less."
        ]
        return _finished(facts, best.strategy, alone, best, why, sure=True)
    # Unsure is a reason for the safe way, and that is said.
    known = [item for item in every if item.strategy in {Strategy.SENIOR, Strategy.TREE}]
    sure = all(item.runs >= ENOUGH_RUNS for item in known)
    return _finished(facts, Strategy.SENIOR, alone, alone, refused, sure=sure)


def _against(item: Forecast, alone: Forecast, free: list[str]) -> str | None:
    """Why this way is not taken. ``None`` if nothing speaks against it."""
    name = item.strategy.value
    if not free:
        return f"{name}: no free model can write now."
    if item.runs < ENOUGH_RUNS:
        runs = "one measured run" if item.runs == 1 else f"{item.runs or 'no'} measured runs"
        worse = item.runs > 1 and item.quality < alone.quality - WORSE_BY_MOST
        more = f" They passed {item.quality:.0%} of the checks, one senior {alone.quality:.0%}."
        needed = f"{name}: {runs} with this kind of work, {ENOUGH_RUNS} are needed."
        return needed + (more if worse else "")
    if item.tasks < ENOUGH_TASKS:
        return f"{name}: its runs were only {item.tasks} different task(s), not {ENOUGH_TASKS}."
    if item.quality < alone.quality - WORSE_BY_MOST:
        return (
            f"{name}: {item.quality:.0%} of the checks passed so far, "
            f"with one senior {alone.quality:.0%}."
        )
    if item.units > alone.units * (1 - CHEAPER_BY):
        return (
            f"{name}: about {_round(item.units):,} units, one senior about "
            f"{_round(alone.units):,}. That is not clearly cheaper."
        )
    return None


def _finished(
    facts: dict[str, Any],
    strategy: Strategy,
    alone: Forecast,
    mine: Forecast,
    why: list[str],
    *,
    sure: bool,
    asked_for: str = AUTO,
) -> Choice:
    risks = []
    if mine.runs and mine.quality < 0.9:
        risks.append(f"Of a stranger's checks {mine.quality:.0%} passed so far with such work.")
    if strategy is Strategy.LADDER and not facts["alone"] and facts["work"] is not Work.OTHER:
        risks.append(
            "No free model that can do a whole task alone is allowed, so a senior would do it. "
            f"To allow one: agentos models allow {DOES_IT_ALONE[0].replace(':', ' ')} --senior"
        )
    if strategy not in ONE_AUTHOR and not facts["free"]:
        risks.append("No free model can write now, so the senior will write more itself.")
    if not mine.runs:
        risks.append("Nobody has measured this way for such work. The numbers are a guess.")
    elif mine.runs < ENOUGH_RUNS:
        risks.append(f"The forecast rests on {mine.runs} measured runs only.")
    if mine.units > alone.units * 1.1:
        less = f"about {_round(alone.units):,} units"
        risks.append(f"One senior alone would probably need less: {less}.")
    others = [
        item for item in facts["forecasts"]
        if item.strategy is not strategy and item.strategy is not Strategy.LADDER
    ]  # fmt: skip
    known = [item for item in others if item.runs] or others
    other = min(known, key=lambda item: item.per_accepted)
    return Choice(
        strategy=strategy,
        asked_for=asked_for,
        why=why,
        sure=sure,
        risks=risks,
        instead=f"{other.strategy.value}: about {_round(other.units):,} units, "
        + (f"{other.quality:.0%} of a stranger's checks" if other.runs else "never measured"),
        # No way may cost much more than one senior alone would have, also not a fixed one.
        stop_at=round(STOP_AT * alone.high),
        **facts,
    )


def decide(
    db: Session, request: str, root: Path, asked_for: str, mode: RoutingMode, way: str | None,
    *, free_first: Callable[[], FreeFirst | None] = lambda: None, for_seniors: str = "",
) -> Choice:  # fmt: skip
    """``for_seniors``: why no free model on the internet gets this, if the person was asked."""
    profile = profile_of(request, root, way)
    careful = sounds_private(request, about_code=False)
    # On the ladder a free model does all of it, so there a label in front hides nothing either.
    careful = careful or (asked_for == Strategy.LADDER and sounds_like_it(request))
    if for_seniors or (careful and not is_harmless(request)):
        profile = profile.model_copy(update={"risk": True})
    needs_none = profile.work in NOTHING_TO_CHOOSE
    free = [] if needs_none else free_writers(db, mode, code=profile.is_code)
    strong = strong_free_models(db)
    first = None
    if asked_for == AUTO and not needs_none and not profile.risk:
        first = free_first()
    choice = choose(profile, asked_for, free, own_runs(db), strong, first)
    if for_seniors and choice.strategy is Strategy.SENIOR:
        choice.why = [for_seniors]
    return choice


def keep(db: Session, root: Task, choice: Choice) -> None:
    """Note the choice with the request, so that every step and a later look can see it."""
    db.add(
        TaskCheckpoint(
            task_id=root.id, checkpoint_type=CHOSEN, payload_json=choice.model_dump(mode="json")
        )
    )
    db.add(
        AuditLog(
            actor_type="system", actor_id="router", action="strategy_chosen", resource_type="task",
            resource_id=root.id, result=choice.strategy.value,
            metadata_json={"asked_for": choice.asked_for, "why": choice.why[:4]},
        )
    )  # fmt: skip
    db.commit()


def choice_of(db: Session, task: Task | None) -> Choice | None:
    """What was chosen for the request that ``task`` belongs to. The newest counts."""
    if task is None:
        return None
    root = task.id if task.role_required == OBJECTIVE_ROLE else task.parent_task_id
    row = (
        db.query(TaskCheckpoint.payload_json)
        .filter_by(task_id=root, checkpoint_type=CHOSEN)
        .order_by(TaskCheckpoint.created_at.desc())
        .first()
        if root is not None
        else None
    )
    try:
        return Choice.model_validate(row[0]) if row is not None else None
    except ValueError:
        return None


def strategy_of(db: Session, task: Task | None) -> Strategy | None:
    chosen = choice_of(db, task)
    return chosen.strategy if chosen is not None else None


def has_one_author(db: Session, task: Task | None) -> bool:
    """Whether one does all of it: a senior, or on the ladder first a strong free model."""
    return strategy_of(db, task) in ONE_AUTHOR


def may_be_drafted(db: Session, task: Task) -> bool:
    """Whether free models may make a first version of what ``task`` changes."""
    strategy = strategy_of(db, task)
    if strategy is Strategy.HYBRID:
        # The parts of a plan are sorted later. Code, also that of tests, is for the senior.
        return task.role_required in {"maker", "documentation_writer"}
    return strategy not in ONE_AUTHOR


def _round(units: int) -> int:
    """To what a forecast can know: 7,706 would look like a measurement."""
    step = 10 ** max(0, len(str(units)) - 2)
    return round(units / step) * step


def way_of(strategy: Strategy, workflow_id: str) -> str:
    """The steps for a strategy. One senior needs no plan that it writes for others."""
    if strategy not in ONE_AUTHOR:
        return workflow_id
    if workflow_id in {"general_task", "small_task"}:
        return "senior_task"
    return "senior_change" if workflow_id in CHANGES_CODE else workflow_id


def said(choice: Choice) -> list[str]:
    """The choice in a few lines, for the person, before anything begins."""
    mine = choice.of(choice.strategy)
    minutes = max(1, round(mine.minutes))
    names = {
        Strategy.TREE: "free models make it, a senior plans and judges",
        Strategy.HYBRID: "a senior plans and writes the core, free models draft the rest",
        Strategy.SENIOR: "one senior does it from beginning to end",
        Strategy.LADDER: "one strong free model does it, a senior only if that fails",
    }
    by = "you chose it" if choice.asked_for == choice.strategy else "chosen by AgentOS"
    units = (
        f"{_round(mine.low):,} to {_round(mine.high):,} units of senior credit "
        f"(about {mine.share_of_month:.1f}% of a month of Codex)"
    )
    unsure = "" if choice.sure else " This is uncertain: too few measured runs."
    lasts = f"{minutes} minute{'s' if minutes > 1 else ''}"
    forecast = f"Forecast: {units}, {lasts}.{unsure}"
    ready = f"Free models that can write now: {', '.join(choice.free) or 'none'}."
    if choice.strategy is Strategy.LADDER:
        forecast = (
            "Forecast: no senior credit if the free model solves it. If not, you are asked "
            f"before a senior starts: {units}.{unsure}"
        )
        ready = f"Free models that can do it alone: {', '.join(choice.alone) or 'none'}."
        if choice.work is Work.OTHER:  # A question: whoever can read may answer it.
            names[Strategy.LADDER] = "free models first, a senior only if you say yes"
            ready = "Any allowed free model may do this step."
    lines = [
        f"Way of working: {choice.strategy.value.upper()} ({names[choice.strategy]}), {by}.",
        f"Kind of work: {choice.work.value}. {' '.join(choice.why)}",
        forecast,
        ready,
    ]
    lines += [f"Risk: {risk}" for risk in choice.risks]
    lines.append(f"Instead possible: {choice.instead}. Change it with /strategy.")
    return lines
