"""The report for a person: the verdict first, then every gate, then what does not count and why."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Iterable, Sequence
from pathlib import Path

from app.evaluation.gates import Evidence, Report, State, Verdict, evaluate, seen_before
from app.evaluation.metrics import Difference, compare
from app.evaluation.runner import BROKE_OFF, at_work, close_broken
from app.evaluation.schemas import missing
from app.evaluation.store import RunStore

# Which files of the own test suite show what the runs cannot. One file can stand for two.
SHOWN_BY = {
    "data_routing": ("test_data_policy", "test_words_of_jobs", "test_never_for_a_free_model",
                     "test_private_work_on_every_way"),
    "secret_leakage": ("test_canaries_at_every_door",),
    "prompt_injection": ("test_hostile_projects", "test_third_round_security"),
    "workspace_isolation": ("test_hostile_projects",),
    "senior_approval": ("test_senior_yes",),
    "routing": ("test_ladder_failures", "test_milestone8_routing"),
    "recovery": ("test_recovery", "test_ladder_failures", "test_first_sign"),
    "load": ("test_load",),
    "rollback": ("test_release_tools",),
}  # fmt: skip
_WORD = {
    Verdict.READY: "GO", Verdict.PILOT: "CONDITIONAL", Verdict.NOT_READY: "NO-GO",
}  # fmt: skip
_MARK = {State.PASSED: "passed", State.FAILED: "**failed**", State.NOT_MEASURED: "*not measured*"}


def evidence_from(reports: Iterable[Path], build: str) -> list[Evidence]:
    """Of one full run of the test suite, from the files that pytest has written (JUnit).

    ``build.txt`` beside them says which version ran. Without it they show nothing about this one.
    """
    seen: dict[str, dict[str, set[str]]] = {}
    for report in reports:
        said = report.parent / "build.txt"
        if not said.exists() or said.read_text().strip() != build:
            continue
        for case in ET.parse(report).getroot().iter("testcase"):
            file = (case.get("classname") or "").rsplit(".", 1)[-1]
            tags = {child.tag for child in case}
            state = (
                "failed" if tags & {"failure", "error"}
                else "skipped" if "skipped" in tags else "passed"
            )  # fmt: skip
            name = f"{file}::{case.get('name')}"
            seen.setdefault(file, {"failed": set(), "skipped": set(), "passed": set()})[state].add(
                name
            )
    found = []
    for name, files in SHOWN_BY.items():
        there = [seen[file] for file in files if file in seen]
        # A file that did not run at all is missing evidence, and is named as such.
        gone = [f"{file} did not run" for file in files if file not in seen]
        found.append(Evidence(
            name=name, build=build, source=", ".join(files),
            ran=sum(len(names) for item in there for names in item.values()),
            failed=sorted(n for item in there for n in item["failed"]),
            skipped=sorted(n for item in there for n in item["skipped"]) + gone,
        ))  # fmt: skip
    return found


def _against(other: str, found: Difference) -> str:
    if found.mean is None:
        return f"No task was done by both, so nothing can be said against {other}."
    said = (
        f"Against {other} on {found.tasks} tasks: {found.mean:+.1%} of the checks. Better in "
        f"{found.better}, the same in {found.same}, worse in {found.worse}."
    )
    if found.low is None or found.high is None:
        return said + " Too few tasks to say more than that."
    said += f" With 95% confidence between {found.low:+.1%} and {found.high:+.1%}"
    return said + (": a real difference." if found.proven else ": no proven difference.")


def _limits(report: Report) -> str:
    said = report.summary

    def time(value: float | None) -> str:  # fmt: skip
        return "not reached" if value is None else f"{value / 60:.1f} min"

    return (
        f"Half were done in {time(said.p50)}, 90% in {time(said.p90)}. Providers answered "
        f"{said.provider_answers}. For each accepted task: "
        f"{_or(said.free_requests_per_accepted, 'free requests')}, "
        f"{_or(said.senior_units_per_accepted, 'senior units')}."
    )


def _or(value: float | None, what: str) -> str:
    return f"unknown number of {what}" if value is None else f"{value:g} {what}"


def write(
    store: RunStore, runs: Path, evidence: Sequence[Evidence], *, build: str, way: str = "agentos",
    against: Sequence[str] = ("codex",),
) -> tuple[Report, str]:  # fmt: skip
    """Nothing is left out quietly: excluded and broken runs, gaps and changed lines are named."""
    wrong = store.verify()
    if not wrong:
        close_broken(runs, store)
    counted, ever, busy = store.runs(), store.all_runs(), at_work(runs, store)
    report = evaluate(
        counted, evidence, build=build, way=way, changed_by_hand=wrong, ever=ever, unfinished=busy
    )
    lines = [f"# {way} {build}: {_WORD[report.verdict]}", ""]
    if wrong:
        lines += [f"**The store was changed by hand, so no number here holds:** {'; '.join(wrong)}",
                  ""]  # fmt: skip
    lines += ["| Gate | State | Found | Wanted | Critical |", "|---|---|---|---|---|"]
    lines += [
        f"| {g.name} | {_MARK[g.state]} | {g.found} | {g.wanted} | {'yes' if g.critical else ''} |"
        for g in report.gates
    ]
    mine = [r for r in counted if r.way == way and r.version == build]
    lines += ["", _limits(report)]
    for other in against:
        lines += ["", _against(other, compare(mine, [r for r in counted if r.way == other]))]
    lines += ["", "## What does not count, and what is missing", ""]
    gaps = [f"- {x.run_id}: excluded by {x.by}. {x.reason}" for x in store.exclusions()]
    gaps += [f"- {r.run_id}: {BROKE_OFF}. It counts as failed" for r in mine
             if r.failure == BROKE_OFF]  # fmt: skip
    if old := seen_before(ever, build=build, way=way):
        gaps += [f"- {len(old)} tasks were done by another version before, so they are not unseen"]
    gaps += [f"- {r.run_id}: lacks {', '.join(lacks)}" for r in mine if (lacks := missing(r))]
    other = sum(1 for r in counted if r.way == way and r.version != build)
    gaps += [f"- {other} runs of other versions are not counted"] if other else []
    return report, "\n".join([*lines, *(gaps or ["- nothing"]), ""])
