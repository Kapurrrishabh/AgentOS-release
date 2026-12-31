"""python -m app.evaluation freeze|verify|run|exclude|report : for whoever develops AgentOS."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.evaluation.dataset import Dataset, DatasetError
from app.evaluation.report import evidence_from, write
from app.evaluation.runner import Program, RunError, run_once
from app.evaluation.schemas import Exclusion
from app.evaluation.store import RunStore, StoreError


def _arguments(argv: list[str]) -> argparse.Namespace:
    whole = argparse.ArgumentParser(prog="python -m app.evaluation", description=__doc__)
    what = whole.add_subparsers(dest="what", required=True)
    for name in ("freeze", "verify"):
        what.add_parser(name).add_argument("dataset", type=Path)
    run = what.add_parser("run", help="one task, once: ... run <dataset> <task> -- <command>")
    run.add_argument("dataset", type=Path)
    run.add_argument("task")
    run.add_argument("--runs", type=Path, required=True)
    run.add_argument("--way", required=True)
    run.add_argument("--build", required=True)
    run.add_argument("--repeat", type=int, default=1)
    run.add_argument("--seconds", type=float, default=3600)
    run.add_argument("--by", default="runner")
    run.add_argument("--final", action="store_true", help="opens a sealed task. Once and for all")
    run.add_argument("command", nargs="+")
    out = what.add_parser("exclude")
    out.add_argument("run_id")
    out.add_argument("reason")
    out.add_argument("--by", required=True)
    out.add_argument("--runs", type=Path, required=True)
    said = what.add_parser("report")
    said.add_argument("--runs", type=Path, required=True)
    said.add_argument("--build", required=True)
    said.add_argument("--way", default="agentos")
    said.add_argument("--tests", type=Path, nargs="*", default=[], help="JUnit files of that build")
    return whole.parse_args(argv)


def main(argv: list[str]) -> int:
    ask = _arguments(argv)
    if ask.what in {"freeze", "verify"}:
        data = Dataset(ask.dataset)
        if ask.what == "freeze":
            print(f"frozen: {data.freeze()}")
            return 0
        wrong = data.verify()
        print("\n".join(wrong) or f"as frozen: {data.version}")
        return 1 if wrong else 0
    store = RunStore(ask.runs / "runs.jsonl")
    if ask.what == "exclude":
        store.exclude(Exclusion(run_id=ask.run_id, reason=ask.reason, by=ask.by))
        return 0
    if ask.what == "run":
        way = Program(ask.way, ask.build, ask.command)
        done = run_once(
            Dataset(ask.dataset), ask.task, way, store, ask.runs, repeat=ask.repeat, by=ask.by,
            final=ask.final, seconds=ask.seconds,
        )  # fmt: skip
        # How many, and never which: whoever reads this may work on AgentOS tomorrow.
        print(f"{done.run_id}: {done.passed} of {done.checks_total}, accepted: {done.accepted}")
        return 0
    report, text = write(
        store, ask.runs, evidence_from(ask.tests, ask.build), build=ask.build, way=ask.way
    )
    print(text)
    return 0 if not report.open_gates() else 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (DatasetError, RunError, StoreError) as exc:
        sys.exit(f"{type(exc).__name__}: {exc}")
