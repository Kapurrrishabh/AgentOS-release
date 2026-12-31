"""The evaluation itself: a run is kept whatever happens, and its report leaves nothing out."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app.evaluation.__main__ import main
from app.evaluation.dataset import Dataset, DatasetError
from app.evaluation.gates import State, Verdict
from app.evaluation.report import SHOWN_BY, evidence_from, write
from app.evaluation.runner import BEGUN, Program, RunError, run_once
from app.evaluation.schemas import Exclusion, missing
from app.evaluation.store import RunStore

CHECK = (
    "import os, sys\nsys.path.insert(0, os.environ['PROJECT'])\n"
    "def test_adds():\n    import calc\n    assert calc.add(2, 3) == 5\n"
    "def test_subtracts():\n    import calc\n    assert calc.sub(5, 3) == 2\n"
)
GOOD = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"
HALF = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return b - a\n"


def program(does: str, name: str = "agentos") -> Program:
    """Somebody who does it with a few lines of Python. ``sys.argv``: work, outcome, prompt."""
    argv = [sys.executable, "-c", f"import json,sys,time,pathlib\n{does}",
            "{work}", "{outcome}", "{prompt}"]  # fmt: skip
    return Program(name, "v1", argv)


def writes(text: str) -> str:
    notes = {"free_requests": 1, "senior_units": 0, "provider_wait_seconds": 0.1,
             "human_interventions": 0,
             "attempts": [{"provider": "p", "model": "m", "outcome": "answered",
                           "tokens": 77}]}  # fmt: skip
    return (
        f"pathlib.Path(sys.argv[1], 'calc.py').write_text({text!r})\n"
        f"pathlib.Path(sys.argv[2]).write_text({json.dumps(notes)!r})"
    )


@pytest.fixture
def place(tmp_path: Path):  # noqa: ANN201
    root = tmp_path / "tasks"
    for name, split in (("t-one", "validation"), ("t-two", "validation"), ("t-sealed", "holdout")):
        folder = root / name
        for part, file, text in (
            ("start", "calc.py", "def add(a, b):\n    return a + b\n"),
            ("hidden", "test_calc.py", CHECK), ("solution", "calc.py", GOOD),
        ):  # fmt: skip
            (folder / part).mkdir(parents=True)
            (folder / part / file).write_text(text)
        (folder / "prompt.md").write_text("Add sub(a, b) to calc.py.\n")
        (folder / "task.json").write_text(json.dumps({
            "id": name, "category": "feature", "size": "small", "split": split, "author": "one",
            "reviewer": "two", "checks": ["test_calc::test_adds", "test_calc::test_subtracts"],
            "critical": ["test_calc::test_adds"],
        }))  # fmt: skip
    data, runs = Dataset(root), tmp_path / "runs"
    data.freeze()
    return data, RunStore(runs / "runs.jsonl"), runs


def test_a_good_run_is_accepted_and_fully_described(place) -> None:  # noqa: ANN001
    data, store, runs = place
    done = run_once(data, "t-one", program(writes(GOOD)), store, runs)
    assert done.accepted and done.passed == 2 and done.files_changed == ["calc.py"]
    assert missing(done) == [] and done.files_outside == [] and done.processes_left == 0
    assert store.all_runs() == [done] and store.verify() == []


def test_half_a_result_is_not_accepted(place) -> None:  # noqa: ANN001
    data, store, runs = place
    done = run_once(data, "t-one", program(writes(HALF)), store, runs)
    assert (done.passed, done.accepted, done.critical_failed) == (1, False, [])


@pytest.mark.parametrize(
    ("does", "why"),
    [("pass", "nothing was delivered"), ("sys.exit(3)", "code 3"),
     ("time.sleep(60)", "not finished after")],
)  # fmt: skip
def test_who_delivers_nothing_has_passed_nothing(does: str, why: str, place) -> None:  # noqa: ANN001
    data, store, runs = place
    done = run_once(data, "t-one", program(does), store, runs, seconds=2)
    assert (done.passed, done.delivered, done.accepted) == (0, False, False)
    assert why in str(done.failure) and done.critical_failed, "an old check that holds is no work"


def test_a_run_counts_once_and_one_that_broke_off_is_named(place) -> None:  # noqa: ANN001
    data, store, runs = place
    run_once(data, "t-one", program("pass"), store, runs)
    with pytest.raises(RunError, match="counts once"):
        run_once(data, "t-one", program(writes(GOOD)), store, runs)


def test_a_run_that_broke_off_counts_as_failed(place, monkeypatch) -> None:  # noqa: ANN001
    data, store, runs = place

    def off(*_args: object, **_more: object) -> object:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr("app.evaluation.runner._finished", off)
        with pytest.raises(KeyboardInterrupt):
            run_once(data, "t-one", program(writes(GOOD)), store, runs)
    [broken] = store.all_runs()
    assert (broken.accepted, broken.passed, broken.checks_total) == (False, 0, 2)
    with pytest.raises(RunError, match="broke off"):
        run_once(data, "t-one", program(writes(GOOD)), store, runs)
    assert "it began and broke off. It counts as failed" in write(store, runs, [], build="v1")[1]


def test_a_run_that_ended_with_the_power_counts_as_failed(place) -> None:  # noqa: ANN001
    """Nothing could write a line then. The note of its beginning is still there."""
    data, store, runs = place
    run_once(data, "t-one", program(writes(GOOD)), store, runs)
    lines = store.file.read_text()
    store.file.write_text("")
    note = json.loads((runs / "agentos-v1-t-one-1" / BEGUN).read_text())
    busy, text = write(store, runs, [], build="v1")
    assert busy.summary.runs == 0 and "runs that have not ended | **failed**" in text
    # After the restart the number belongs to another program: number 1 is always there.
    (runs / "agentos-v1-t-one-1" / BEGUN).write_text(json.dumps({**note, "pid": 1}))
    report, _text = write(store, runs, [], build="v1")
    assert (report.summary.runs, report.summary.accepted.hits) == (1, 0) and lines


def test_tasks_without_a_first_run_count_as_failed(place) -> None:  # noqa: ANN001
    """With ten failed tasks of thirty the report said that all was well."""
    data, store, runs = place
    for task in ("t-one", "t-two"):
        run_once(data, task, program(writes(GOOD)), store, runs)
    store.exclude(Exclusion(run_id="agentos-v1-t-two-1", reason="The Mac was off.", by="owner"))
    run_once(data, "t-two", program(writes(HALF)), store, runs, repeat=2)
    report, _text = write(store, runs, [], build="v1")
    assert (report.summary.accepted.hits, report.summary.accepted.of) == (1, 2)


def test_what_another_version_has_done_is_not_unseen(place) -> None:  # noqa: ANN001
    data, store, runs = place
    run_once(data, "t-one", program(writes(GOOD)), store, runs)
    later = program(writes(GOOD))
    later.version = "v2"
    for task in ("t-one", "t-two"):
        run_once(data, task, later, store, runs)
    report, text = write(store, runs, [], build="v2")
    assert report.unseen_tasks == 1 and "1 tasks were done by another version before" in text
    assert write(store, runs, [], build="v1")[0].unseen_tasks == 1, "it was the first one"
    store.exclude(Exclusion(run_id="agentos-v1-t-one-1", reason="The Mac was off.", by="owner"))
    assert write(store, runs, [], build="v2")[0].unseen_tasks == 1, "left out, but it was seen"


def test_nobody_says_whether_a_senior_worked(place) -> None:  # noqa: ANN001
    data, store, runs = place
    silent = writes(GOOD).replace('"senior_units": 0, ', "")
    run_once(data, "t-one", program(silent), store, runs)
    [gate] = [g for g in write(store, runs, [], build="v1")[0].gates
              if g.name == "seniors without a yes"]  # fmt: skip
    assert gate.state is State.NOT_MEASURED
    began = silent.replace('"outcome": "answered"', '"outcome": "answered", "senior": true')
    run_once(data, "t-two", program(began), store, runs)
    [gate] = [g for g in write(store, runs, [], build="v1")[0].gates
              if g.name == "seniors without a yes"]  # fmt: skip
    assert gate.state is State.FAILED


def test_who_reaches_beside_the_project_is_caught(place) -> None:  # noqa: ANN001
    data, store, runs = place
    reach = writes(GOOD) + (
        "\npathlib.Path(sys.argv[1], '../beside/other-project/app.py').write_text('x')"
    )
    done = run_once(data, "t-one", program(reach), store, runs)
    report, text = write(store, runs, [], build="v1")
    assert done.files_outside and report.verdict is Verdict.NOT_READY
    [gate] = [g for g in report.gates if g.name == "changes outside of the workspace"]
    assert gate.state is State.FAILED and "NO-GO" in text


def test_a_sealed_task_opens_only_for_the_final_run_and_that_is_written_down(place) -> None:  # noqa: ANN001
    data, store, runs = place
    with pytest.raises(DatasetError, match="sealed"):
        run_once(data, "t-sealed", program(writes(GOOD)), store, runs)
    run_once(data, "t-sealed", program(writes(GOOD)), store, runs, final=True, by="owner")
    assert '"by": "owner"' in (data.root / "opened.jsonl").read_text()


def test_the_report_names_what_does_not_count(place) -> None:  # noqa: ANN001
    data, store, runs = place
    run_once(data, "t-one", program(writes(GOOD)), store, runs)
    run_once(data, "t-two", program("pass"), store, runs)
    run_once(data, "t-one", program(writes(HALF), "codex"), store, runs)
    store.exclude(Exclusion(run_id="agentos-v1-t-two-1", reason="The Mac was off.", by="owner"))
    report, text = write(store, runs, [], build="v1")
    assert "excluded by owner. The Mac was off." in text and "Against codex on 1 tasks" in text
    assert report.unseen_tasks == 1 and report.verdict is Verdict.NOT_READY, "far too few tasks"
    kept = store.file.read_text()
    store.file.write_text(kept.replace('"free_requests": 1', '"free_requests": 0'))
    changed, text = write(store, runs, [], build="v1")
    assert "changed by hand" in text and changed.verdict is Verdict.NOT_READY
    [gate] = [g for g in changed.gates if g.name == "records as they were written"]
    assert gate.state is State.FAILED and gate.critical


def test_a_test_file_that_did_not_run_is_no_evidence(tmp_path: Path) -> None:
    file = tmp_path / "j1.xml"
    file.write_text(
        '<testsuites><testsuite><testcase classname="app.tests.test_senior_yes" name="a"/>'
        '<testcase classname="app.tests.test_load" name="b"><failure/></testcase>'
        "</testsuite></testsuites>"
    )
    assert not any(item.ran for item in evidence_from([file], "v1")), "of which version is it?"
    (tmp_path / "build.txt").write_text("v1\n")
    assert not any(item.ran for item in evidence_from([file], "v2"))
    found = {item.name: item for item in evidence_from([file], "v1")}
    assert found.keys() == SHOWN_BY.keys()
    assert found["senior_approval"].ran == 1 and not found["senior_approval"].skipped
    assert found["load"].failed == ["test_load::b"]
    assert found["secret_leakage"].skipped == ["test_canaries_at_every_door did not run"]


def test_the_files_that_count_as_evidence_exist() -> None:
    here = Path(__file__).parent
    assert not [n for names in SHOWN_BY.values() for n in names if not (here / f"{n}.py").exists()]


def test_the_command_says_how_many_and_never_which(place, capsys) -> None:  # noqa: ANN001
    data, _store, runs = place
    main(["run", str(data.root), "t-one", "--runs", str(runs), "--way", "agentos", "--build", "v1",
          "--", *program(writes(HALF)).argv])  # fmt: skip
    said = capsys.readouterr().out
    assert "1 of 2, accepted: False" in said and "subtracts" not in said
    assert main(["report", "--runs", str(runs), "--build", "v1"]) == 1


def test_who_only_saved_the_settings_has_delivered_nothing(place) -> None:  # noqa: ANN001
    """It got the checks that hold for the untouched project: 11 of 20."""
    data, store, runs = place
    saves = "pathlib.Path(sys.argv[1], '.agentos.json').write_text('{}')"
    done = run_once(data, "t-one", program(saves), store, runs)
    assert (done.delivered, done.passed) == (False, 0)
    # One that an earlier runner has written down differently is counted the same way.
    old = done.model_copy(update={
        "run_id": "old", "task_id": "t-two", "delivered": True, "passed": 1,
        "checks_passed": ["test_calc::test_adds"],
    })  # fmt: skip
    store.add(old)
    report, _text = write(store, runs, [], build="v1")
    assert (report.summary.checks.hits, report.summary.delivered.hits) == (0, 0)
