#!/usr/bin/env python3
"""Count all numbers in docs/STATUS.md again from the raw files, and check that nobody changed those.

    python3 docs/evaluation/proof/recompute.py            the tables
    python3 docs/evaluation/proof/recompute.py --seal     keep the fingerprint of each raw file
    python3 docs/evaluation/proof/recompute.py --check    compare the raw files with these

It only reads. It never prints which hidden check failed.
"""

from __future__ import annotations

import collections
import hashlib
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

LIVE = Path.home() / "agentos-live"
SEAL = Path(__file__).with_name("raw-files.sha256")
RUNS = LIVE / "bench/runs/unseen/runs.jsonl"
RAW = (
    "hardening-m2/suite-rc*/**/j*.xml", "hardening-m2/report-*.md", "bench/runs/unseen/runs.jsonl",
    "bench/team.jsonl", "bench/tickets.jsonl", "bench/free_solo.jsonl", "bench/notes/tickets.txt",
    "evidence/reviews/*.md", "evidence/live-yes-0.3.2/*", "hardening-m2/review-0.3.*-probes/test_*.py",
)  # fmt: skip
OWN = {".agentos.json"}  # Who has only saved the settings of AgentOS has delivered nothing.
GROWS = {"bench/team.jsonl", "bench/notes/tickets.txt"}  # New lines come, old ones stay.
# Which tests stand for which part. A file counts as a whole.
PARTS = {
    "chooses who does the work": "test_strategy test_orchestration test_requests_left test_capacity",
    "a strong free model first": "test_ladder test_ladder_failures test_first_sign test_overloads "
    "test_patience",
    "a senior only after a yes": "test_senior_yes test_permissions_are_recorded",
    "private work stays away": "test_reports_stay test_reason_of_a_rejection test_words_of_jobs "
    "test_who_does_private_work test_private_files test_private_work_on_every_way "
    "test_never_for_a_free_model test_data_policy test_canaries_at_every_door test_nothing_planted",
    "a manager splits the work": "test_k_tree test_free_team test_between_the_parts",
}


def suites() -> dict[str, tuple[str, collections.Counter, collections.Counter]]:
    found = {}
    for folder in sorted((LIVE / "hardening-m2").glob("suite-rc*")):
        total, by_file, began = collections.Counter(), collections.Counter(), []
        for path in folder.rglob("j*.xml"):
            for suite in ET.parse(path).getroot().iter("testsuite"):
                began.append(suite.get("timestamp", "")[:16])
                for case in suite.iter("testcase"):
                    kinds = {part.tag for part in case}
                    how = "failed" if kinds & {"failure", "error"} else "skipped" if "skipped" in kinds else "passed"
                    total[how] += 1
                    if how == "passed":
                        name = next((p for p in case.get("classname", "").split(".") if p.startswith("test_")), "")
                        by_file[name] += 1
        if began:
            found[folder.name.removeprefix("suite-")] = (min(began), total, by_file)
    return found


def chained(path: Path) -> list[dict]:
    """The real runs. Each line holds the fingerprint of the one before."""
    rows, before = [], None
    for number, line in enumerate(path.read_text().splitlines(), 1):
        row = json.loads(line)
        if before is not None and row["before"] != before:
            raise SystemExit(f"{path.name}: line {number} does not follow the one before.")
        before = row["hash"]
        run = json.loads(row["body"]) if isinstance(row["body"], str) else row["body"]
        if run["delivered"] and run["files_changed"] is not None and not set(run["files_changed"]) - OWN:
            run |= {"delivered": False, "accepted": False, "passed": 0}  # As in app/evaluation.
        rows.append(run)
    return rows


def tables() -> None:
    print("## Full test runs\n\n| Run | Began | Passed | Failed | Skipped |\n|---|---|---|---|---|")
    kept = suites()
    for name, (began, total, _files) in sorted(kept.items(), key=lambda item: item[1][0]):
        print(f"| {name} | {began} | {total['passed']:,} | {total['failed']} | {total['skipped']} |")
    newest = max(kept, key=lambda name: kept[name][0])
    print(f"\n## Tests that stand for each part, in {newest}\n\n| Part | Passed |\n|---|---|")
    for part, files in PARTS.items():
        print(f"| {part} | {sum(kept[newest][2][name] for name in files.split())} |")
    runs = collections.defaultdict(dict)
    for row in chained(RUNS):
        runs[row["version"]][row["run_id"]] = row  # The last line of a run counts.
    print("\n## Real runs with unseen tasks (the chain of the records is whole)\n")
    print("| Version | Tasks | Accepted | Hidden checks | Free requests | Senior units | Files outside |")
    print("|---|---|---|---|---|---|---|")
    for version, by_id in sorted(runs.items(), key=lambda item: min(r["started_at"] for r in item[1].values())):
        rows = list(by_id.values())
        print(
            f"| {version} | {len(rows)} | {sum(r['accepted'] for r in rows)} | "
            f"{sum(r['passed'] for r in rows)} of {sum(r['checks_total'] for r in rows)} | "
            f"{sum(r['free_requests'] or 0 for r in rows)} | {sum(r['senior_units'] or 0 for r in rows):g} | "
            f"{sum(len(r['files_outside'] or []) for r in rows)} |"
        )
    print("\n## Manager and employees\n\n| Trial | Task | Result |\n|---|---|---|")
    for line in (LIVE / "bench/tickets.jsonl").read_text().splitlines():
        row = json.loads(line)
        done = [(s["passed"], s["checks"]) for s in row["stages"] if s.get("passed") is not None]
        said = f"{done[-1][0]} of {done[-1][1]}" if done else "no result"
        print(f"| tickets {row['label']} | {row['case'].split('/')[-1]} | {said} |")
    for line in (LIVE / "bench/team.jsonl").read_text().splitlines():
        row, said = json.loads(line), ""
        if row["mode"] == "compete":
            whole = f"six whole attempts {row['singles']}, chosen {row['score']} of {row['checks']}"
            said = whole if row.get("complete") else "void, not all attempts"
        elif row["mode"] == "judge":
            said = f"attempts {row['singles']}, end {row['score'][0]} of {row['score'][1]}"
        elif row["mode"] == "repair":
            said = " then ".join(str(n) for n in (row["start"], *(r["score"] for r in row["rounds"])))
        elif row["mode"] == "think":
            last = next((s["score"] for s in reversed(row["stages"]) if s.get("score")), None)
            said = f"{last[0]} of {last[1]}" if last else "no result"
        elif row["mode"] == "supervised":
            said = "stopped, repeated below"
            if "alone" in row:
                three = f"alone {row['alone']}, with manager {row['managed']}, control {row['control']}"
                said = f"{three} of {row['checks']}"
        elif row["mode"] == "notice":
            said = "; ".join(f"{k} {v}" for k, v in sorted(row["tally"].items()))
        print(f"| {row['mode']} {row['label']} | {(row.get('case') or 'orders').split('/')[-1]} | {said} |")


def raw_files() -> list[Path]:
    return sorted({path for one in RAW for path in LIVE.glob(one) if path.is_file()})


def main() -> int:
    if "--seal" in sys.argv:
        lines = []
        for path in raw_files():
            data = path.read_bytes()
            lines.append(f"{hashlib.sha256(data).hexdigest()} {len(data)} {path.relative_to(LIVE)}")
        SEAL.write_text("\n".join(lines) + "\n")
        print(f"{len(lines)} raw files sealed in {SEAL.name}")
        return 0
    if "--check" in sys.argv:
        wrong = 0
        for line in SEAL.read_text().splitlines():
            digest, size, name = line.split(" ", 2)
            path = LIVE / name
            data = path.read_bytes() if path.is_file() else b""
            data = data[: int(size)] if name in GROWS else data
            if hashlib.sha256(data).hexdigest() != digest:
                wrong += 1
                print(f"changed or missing: {name}")
        print("All raw files are as they were." if not wrong else f"{wrong} differ.")
        return 1 if wrong else 0
    tables()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
