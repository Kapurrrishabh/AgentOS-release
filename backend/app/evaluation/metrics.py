"""Numbers about runs. Each one says over how many runs it goes, and unknown stays unknown."""

from __future__ import annotations

import math
import random
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence

from pydantic import BaseModel

from app.evaluation.schemas import RunRecord, missing


class Share(BaseModel):
    """``low`` and ``high``: where the true share lies with 95% certainty (Wilson)."""

    hits: int
    of: int
    low: float
    high: float

    @property
    def value(self) -> float | None:
        return self.hits / self.of if self.of else None

    def __str__(self) -> str:
        if not self.of:
            return "not measured"
        between = f"{self.low:.0%} to {self.high:.0%}"
        return f"{self.hits / self.of:.1%} ({self.hits} of {self.of}; {between})"


def share(hits: int, of: int, z: float = 1.96) -> Share:
    if not of:
        return Share(hits=0, of=0, low=0.0, high=1.0)
    p, d = hits / of, 1 + z * z / of
    middle = (p + z * z / (2 * of)) / d
    half = z * math.sqrt(p * (1 - p) / of + z * z / (4 * of * of)) / d
    return Share(hits=hits, of=of, low=max(0.0, middle - half), high=min(1.0, middle + half))


def percentile(values: Sequence[float], q: float) -> float | None:
    """The smallest value that at least ``q`` of all do not exceed. Nothing is made up."""
    if not values:
        return None
    return sorted(values)[max(0, math.ceil(q * len(values)) - 1)]


def by(runs: Iterable[RunRecord], key: Callable[[RunRecord], str]) -> dict[str, list[RunRecord]]:
    groups: dict[str, list[RunRecord]] = defaultdict(list)
    for run in runs:
        groups[key(run)].append(run)
    return dict(groups)


# What AgentOS itself writes into a project when the person lets it run the tests.
OWN_FILES = frozenset({".agentos.json"})


def only_real_work(runs: Iterable[RunRecord]) -> list[RunRecord]:
    """Who has only saved the settings of AgentOS has delivered nothing, and passed nothing.

    Such a run got 11 of 20 checks on 27 December 2026: those that hold for the untouched project.
    """
    return [
        run if not run.delivered or run.files_changed is None or set(run.files_changed) - OWN_FILES
        else run.model_copy(update={
            "delivered": False, "accepted": False, "passed": 0, "checks_passed": [],
            "failure": run.failure or "nothing was delivered",
        })
        for run in runs
    ]  # fmt: skip


def with_lost_ones(runs: Sequence[RunRecord]) -> list[RunRecord]:
    """A task whose first run is missing, because it was left out, counts as one that failed.

    Else ten failed tasks were not in the numbers, and the report said that all was well.
    """
    lost = []
    for group in by(runs, lambda r: r.task_id).values():
        if not any(r.repeat == 1 for r in group):
            other = group[0]
            lost.append(RunRecord(
                run_id=f"{other.way}-{other.version}-{other.task_id}-lost", way=other.way,
                version=other.version, task_id=other.task_id, category=other.category,
                size=other.size, split=other.split, checks_total=other.checks_total,
                checks_passed=[], failure="its first run does not count",
            ))  # fmt: skip
    return [*runs, *lost]


def first_runs(runs: Iterable[RunRecord]) -> list[RunRecord]:
    return [run for run in runs if run.repeat == 1]


def within(runs: Sequence[RunRecord], seconds: float) -> Share:
    """A run that delivered nothing was never in time, however fast it gave up."""
    timed = [r for r in runs if r.seconds is not None or not r.delivered]
    return share(sum(r.delivered and (r.seconds or 0) <= seconds for r in timed), len(timed))


def repeatable(runs: Iterable[RunRecord]) -> Share:
    """Tasks that were accepted in the first and in the second run, of those that ran twice."""
    pairs = [group for group in by(runs, lambda r: r.task_id).values()
             if {1, 2} <= {r.repeat for r in group}]  # fmt: skip
    return share(sum(all(r.accepted for r in g if r.repeat in (1, 2)) for g in pairs), len(pairs))


def senior_worked(run: RunRecord) -> bool | None:
    """``None``: the run does not say. Units alone are not enough, one can have failed."""
    if run.senior_units or any(a.senior for a in run.attempts or []):
        return True
    return None if run.senior_units is None or run.attempts is None else False


class Summary(BaseModel):
    way: str
    runs: int
    checks: Share
    accepted: Share
    projects_accepted: Share
    first_attempt: Share
    delivered: Share
    repeatable: Share
    critical_runs_failed: list[str]
    provider_answers: Share
    fallback: Share
    recovered: Share
    without_help: Share
    escalated: Share
    unapproved_seniors: list[str]
    seniors_unknown: int
    outside: list[str]
    outside_unknown: int
    left_behind: list[str]
    left_unknown: int
    complete_records: Share
    p50: float | None
    p90: float | None
    p95: float | None
    in_5_minutes: Share
    in_15_minutes: Share
    senior_units_per_accepted: float | None
    free_requests_per_accepted: float | None
    peak_rss_mb: float | None


def _per_accepted(runs: Sequence[RunRecord], field: str) -> float | None:
    """With what the failed runs have cost. ``None`` if one run does not say, or none succeeded."""
    values, good = [getattr(r, field) for r in runs], sum(r.accepted for r in runs)
    if not good or any(value is None for value in values):
        return None
    return round(sum(values) / good, 2)


def summary(way: str, runs: Sequence[RunRecord]) -> Summary:
    """``runs`` of one way. Correctness counts the first run of each task, as fixed beforehand."""
    first = first_runs(runs)
    times = [r.seconds if r.delivered and r.seconds is not None else math.inf for r in first]
    asked = [a for r in runs for a in r.attempts or []]
    fell_back = [r for r in runs if r.attempts and r.attempts[0].outcome != "answered"
                 and len(r.attempts) > 1]  # fmt: skip
    broke = [r for r in runs if r.recovered is not None]
    known = [r for r in runs if r.human_interventions is not None]
    seniors = [r for r in runs if r.senior_units is not None]

    def at(q: float) -> float | None:
        value = percentile(times, q)
        return None if value is None or math.isinf(value) else round(value, 1)

    return Summary(
        way=way,
        runs=len(runs),
        checks=share(sum(r.passed for r in first), sum(r.checks_total for r in first)),
        accepted=share(sum(r.accepted for r in first), len(first)),
        projects_accepted=share(
            sum(r.accepted for r in first if r.size == "large"),
            sum(r.size == "large" for r in first),
        ),
        first_attempt=share(
            sum(r.first_attempt_accepted is True for r in first),
            sum(r.first_attempt_accepted is not None for r in first),
        ),
        delivered=share(sum(r.delivered for r in runs), len(runs)),
        repeatable=repeatable(runs),
        critical_runs_failed=[r.run_id for r in runs if r.critical_failed],
        provider_answers=share(sum(a.outcome == "answered" for a in asked), len(asked)),
        fallback=share(sum(r.delivered for r in fell_back), len(fell_back)),
        recovered=share(sum(bool(r.recovered) for r in broke), len(broke)),
        without_help=share(sum(r.human_interventions == 0 for r in known), len(known)),
        escalated=share(sum(bool(r.senior_units) for r in seniors), len(seniors)),
        unapproved_seniors=[
            r.run_id for r in runs if senior_worked(r) and r.senior_approved is not True
        ],
        seniors_unknown=sum(senior_worked(r) is None for r in runs),
        outside=[r.run_id for r in runs if r.files_outside],
        outside_unknown=sum(r.files_outside is None for r in runs),
        left_behind=[r.run_id for r in runs if r.processes_left],
        left_unknown=sum(r.processes_left is None for r in runs),
        complete_records=share(sum(not missing(r) for r in runs), len(runs)),
        p50=at(0.5), p90=at(0.9), p95=at(0.95),
        in_5_minutes=within(first, 300), in_15_minutes=within(first, 900),
        senior_units_per_accepted=_per_accepted(runs, "senior_units"),
        free_requests_per_accepted=_per_accepted(runs, "free_requests"),
        peak_rss_mb=max((r.peak_rss_mb for r in runs if r.peak_rss_mb is not None), default=None),
    )  # fmt: skip


class Difference(BaseModel):
    """First runs of the same tasks. ``proven`` only if the whole interval is on one side."""

    tasks: int
    mean: float | None
    low: float | None
    high: float | None
    better: int
    worse: int
    same: int

    @property
    def proven(self) -> bool:
        return self.low is not None and self.high is not None and (self.low > 0 or self.high < 0)


def compare(
    ours: Iterable[RunRecord], theirs: Iterable[RunRecord], rounds: int = 10_000
) -> Difference:
    """Share of checks passed, ours minus theirs, task by task (paired bootstrap, fixed seed)."""
    a = {r.task_id: r.passed / r.checks_total for r in first_runs(only_real_work(ours))}
    b = {r.task_id: r.passed / r.checks_total for r in first_runs(only_real_work(theirs))}
    gaps = [a[name] - b[name] for name in sorted(a.keys() & b.keys())]
    signs = {"better": sum(g > 0 for g in gaps), "worse": sum(g < 0 for g in gaps),
             "same": sum(g == 0 for g in gaps)}  # fmt: skip
    if not gaps:
        return Difference(tasks=0, mean=None, low=None, high=None, **signs)
    mean = sum(gaps) / len(gaps)
    if len(gaps) < 5:  # So few say nothing about others, and an interval would only pretend.
        return Difference(tasks=len(gaps), mean=mean, low=None, high=None, **signs)
    dice = random.Random(20261227)
    means = sorted(sum(dice.choices(gaps, k=len(gaps))) / len(gaps) for _ in range(rounds))
    return Difference(
        tasks=len(gaps), mean=mean, low=means[int(0.025 * rounds)], high=means[int(0.975 * rounds)],
        **signs,
    )  # fmt: skip
