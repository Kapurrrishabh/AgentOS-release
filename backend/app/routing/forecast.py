"""What a task will probably cost in each way of working, and how sure that is.

Costs are compared as ratios to one senior alone, on a logarithmic scale: twice as dear and half as
dear are then equally far from "the same". With few runs of a kind the forecast leans on all runs of
its family, programs or texts and data, and its range is wide. Nothing here is a promise: the range
says where four of five runs should end.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict

from app.routing.evidence import MEASURED, Run, Strategy
from app.routing.work_type import Work

UNITS_OF_A_MONTH = 10_000_000  # Codex, free plan, measured on 26 December 2026: 1% is 100,000.
# As much weight as this many runs has what is known about all kinds of the same family.
_LEANS = {"cost": 2.0, "quality": 1.0}
# How far single runs of the same way differ. With one task left out at a time, 13 and 12 of 15 runs
# end inside the range that these give.
_SPREAD = {
    Strategy.SENIOR: 0.25, Strategy.TREE: 0.6, Strategy.HYBRID: 0.7, Strategy.LADDER: 0.25,
}  # fmt: skip
SPREAD_FROM = 4  # With fewer runs, how far they differ says nothing.
ROBUST_FROM = 6  # So many runs of a kind, and a single bad one does not decide.
_EIGHTY = 1.28  # Four of five values of a normal distribution lie within this many spreads.
# For a way that nobody has measured: as dear as a senior alone, and no better than it.
_UNKNOWN_QUALITY = 0.85


class Forecast(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy: Strategy
    units: int
    low: int
    high: int
    quality: float  # Share of the checks of a stranger that will probably pass.
    minutes: float
    corrections: float
    runs: int  # How many runs of this kind of work it rests on.
    tasks: int = 0  # And how many different tasks these were.

    @property
    def per_accepted(self) -> int:
        """Units for each result that can be used. Failed work costs, too."""
        return round(self.units / max(self.quality, 0.05))

    @property
    def share_of_month(self) -> float:
        return 100 * self.units / UNITS_OF_A_MONTH


_NO_PROGRAM = frozenset({Work.TEXTS, Work.DATA})


def _mean(values: list[float]) -> float:
    return sum(values) / len(values)


def _family(work: Work, runs: list[Run]) -> list[Run]:
    """What is known about programs says nothing about a greeting, and the other way round."""
    return [run for run in runs if (run.work in _NO_PROGRAM) is (work in _NO_PROGRAM)]


def _alone(work: Work, runs: list[Run]) -> tuple[float, float, int]:
    """The usual cost of one senior alone for this kind, as a logarithm, how far the tasks of this
    kind differ, and from how many runs that is known."""
    runs = _family(work, runs)
    every = [math.log(run.units) for run in runs if run.strategy is Strategy.SENIOR and run.units]
    mine = [
        math.log(run.units)
        for run in runs
        if run.strategy is Strategy.SENIOR and run.work is work and run.units
    ]
    if not mine:
        return _mean(every), max(statistics.pstdev(every), _SPREAD[Strategy.SENIOR]), 0
    lean = _LEANS["cost"] / 2  # The kinds differ a lot here, so all together say less.
    middle = (lean * _mean(every) + sum(mine)) / (lean + len(mine))
    # A greeting and a set of three texts are both texts, and cost 2,000 and 20,000 units.
    # Two runs do not show how far a kind reaches, so the family says it.
    spread = statistics.stdev(mine if len(mine) >= SPREAD_FROM else every)
    return middle, max(spread, _SPREAD[Strategy.SENIOR]), len(mine)


def _against_alone(run: Run, runs: list[Run]) -> float:
    """How much dearer than one senior a run was, as a logarithm. Below zero it was cheaper."""
    alone = math.log(run.alone) if run.alone else _alone(run.work, runs)[0]
    return math.log(run.units) - alone


def _quality(work: Work, strategy: Strategy, runs: list[Run]) -> float:
    runs = _family(work, runs)
    every = [run.quality for run in runs if run.strategy is strategy]
    mine = sorted(run.quality for run in runs if run.strategy is strategy and run.work is work)
    if len(mine) >= ROBUST_FROM:
        # The worst one is left out. One dropped text would have closed a way for good that was
        # right nine times, because a way that is not taken gets no new runs.
        mine = mine[1:]
    usual = _mean(every) if every else _UNKNOWN_QUALITY
    lean = _LEANS["quality"]
    return (lean * usual + sum(mine)) / (lean + len(mine))


def forecast(work: Work, strategy: Strategy, own: Iterable[Run] = ()) -> Forecast:
    runs = [*MEASURED, *own]
    base, differ, known = _alone(work, runs)
    spread = differ
    mine = [run for run in runs if run.strategy is strategy and run.work is work and run.units]
    if strategy is Strategy.SENIOR:
        middle, many = base, known
    else:
        every = [
            _against_alone(run, runs)
            for run in _family(work, runs)
            if run.strategy is strategy and run.units
        ]
        usual = _mean(every) if every else 0.0
        lean, many = _LEANS["cost"], len(mine)
        shown = sum(_against_alone(run, runs) for run in mine)
        middle = base + (lean * usual + shown) / (lean + many)
        # How far tasks of the kind differ comes on top of how far this way differs.
        spread = math.hypot(_SPREAD[strategy], math.sqrt(differ**2 - _SPREAD[Strategy.SENIOR] ** 2))
    wide = _EIGHTY * spread * math.sqrt(1 + 1 / (many + 1))
    timed = [run.minutes for run in mine if run.minutes] or [
        run.minutes for run in runs if run.strategy is strategy and run.minutes
    ]
    return Forecast(
        strategy=strategy,
        units=round(math.exp(middle)),
        low=round(math.exp(middle - wide)),
        high=round(math.exp(middle + wide)),
        quality=round(_quality(work, strategy, runs), 3),
        minutes=round(_mean(timed), 1) if timed else 5.0,
        corrections=round(_mean([float(run.corrections) for run in mine]), 1) if mine else 0.0,
        runs=len(mine),
        tasks=len({run.task or str(number) for number, run in enumerate(mine)}),
    )
