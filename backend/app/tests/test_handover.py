"""What a senior reads of a draft: the code in full, of passed tests only what they check."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.handover import hand_over, repairs, what_is_checked
from app.services.outcomes import Tried

PASSED = Tried(checks=True, passed=True, facts=["python -m pytest -q: passed"])
TESTS = '''import subprocess
from pathlib import Path


def ok(result):
    assert result.returncode == 0


# R1: a card has a front, and much more is said about that here
def test_front(tmp_path):
    result = run("add")
    ok(result)
    assert "front" in result.stdout


# R2: an unknown id is refused
@pytest.mark.skip
def test_unknown():
    with pytest.raises(KeyError):
        get(9)


def test_nothing():
    run("list")
'''


def test_a_test_is_told_by_what_it_checks_word_for_word() -> None:
    assert what_is_checked(TESTS).splitlines() == [
        "ok: result.returncode == 0",
        'R1 test_front: "front" in result.stdout',
        "R2 test_unknown [pytest.mark.skip]: with pytest.raises(KeyError):",
        "R2 test_nothing: checks nothing itself",
    ]
    assert what_is_checked("def test_x(:") == "", "then the file itself is shown"
    long = f"def test_x():\n    assert {'a + ' * 200}b\n"
    assert len(what_is_checked(long)) < 240


@pytest.mark.parametrize(
    ("tried", "short"),
    [
        (PASSED, True),
        (None, False),
        (Tried(checks=True, passed=True, problems=["1 failed"]), False),
        (Tried(checks=True, facts=["pytest: did not get to an end in the closed copy"]), False),
        (Tried(checks=True, facts=["ruff check: passed"]), False),
        (Tried(facts=["a program ran"]), False),
    ],
)
def test_only_tests_that_passed_come_in_short(
    tmp_path: Path, tried: Tried | None, short: bool
) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_rules_1.py").write_text(TESTS + "#" * 3000)
    (tmp_path / "tests/test_other.py").write_text(TESTS + "#" * 3000)
    (tmp_path / "app.py").write_text("x = 1\n")
    names = ["README.md", "tests/test_rules_1.py", "tests/test_other.py", "app.py"]
    handed = hand_over(tmp_path, names, tried=tried)
    assert handed.in_short == (["tests/test_rules_1.py"] if short else [])
    assert bool(handed.text) is short and sorted(handed.whole + handed.in_short) == sorted(names)
    assert handed.whole[-1] == "README.md", "the code comes first"


def test_a_small_file_is_shown_as_it_is(tmp_path: Path) -> None:
    (tmp_path / "test_rules_1.py").write_text(TESTS)
    assert hand_over(tmp_path, ["test_rules_1.py"], tried=PASSED).in_short == []


def test_repairs_show_what_changed_and_never_more_than_the_file() -> None:
    old = "".join(f"line {n}\n" for n in range(50))
    small = repairs({"a.py": old}, {"a.py": old.replace("line 7\n", "line seven\n")})
    assert "+line seven" in small and "line 30" not in small
    assert "the whole file" in repairs({"a.py": "a\nb\n"}, {"a.py": "c\nd\n"})
    assert "the whole file" in repairs({}, {"new.py": "x = 1\n"})
    table = "a;0;0\n" * 400  # Python's own comparison takes lines that repeat for noise.
    assert len(repairs({"t.csv": table}, {"t.csv": table.replace("a;0;0", "b;0;0", 1)})) < 3000


@pytest.mark.parametrize(
    ("said", "failed"),
    [
        (
            "FAILED tests/test_rules_1.py::test_a - assert 1 == 2\n"
            "FAILED tests/test_rules_1.py::test_b\n2 failed, 30 passed in 1.20s",
            {"tests/test_rules_1.py"},
        ),
        ("FAILED tests/a.py::test_a\n===== 1 failed, 3 passed, 1 skipped in 61.20s (0:01:01) =====",
         {"tests/a.py"}),
        # Not all failures are named, or not all tests ran: then nothing is known of the others.
        ("FAILED tests/a.py::test_a\n2 failed, 30 passed in 1.20s", None),
        ("ERROR tests/a.py\n1 failed, 3 passed, 1 error in 0.2s", None),
        ("FAILED tests/a.py::test_a\n!!!! stopping after 1 failures !!!!\n1 failed in 0.2s", None),
        ("Interrupted: 1 error during collection\n1 error in 0.2s", None),
        ("30 passed in 1.20s", None),
        ("Traceback (most recent call last)", None),
    ],
)
def test_which_files_failed_is_only_said_if_it_is_sure(said: str, failed: set | None) -> None:
    from app.services.outcomes import failed_files

    assert failed_files(said) == failed


def test_the_files_whose_tests_passed_come_in_short_beside_one_that_failed(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    names = [f"tests/test_rules_{n}.py" for n in (1, 2)]
    for name in names:
        (tmp_path / name).write_text(TESTS + "# " + "x" * 3000 + "\n")
    tried = Tried(checks=True, problems=["x"], failed_in=frozenset({names[0]}))
    handed = hand_over(tmp_path, names, tried=tried)
    assert handed.whole == [names[0]] and handed.in_short == [names[1]]
    unsure = Tried(checks=True, problems=["x"])
    assert hand_over(tmp_path, names, tried=unsure).whole == names


def test_a_reviewer_does_not_read_three_times_what_was_measured() -> None:
    from app.services.coding_run_service import _TO_MEASURE, _what_gates_found

    plan = "I divide it.\n\nAgentOS will measure:\n\n- a.py: is there\n- b.md: at most 9 words"
    assert _TO_MEASURE.sub("\n", f"{plan}\n\nLater stages:\n\n- more").split("\n") == [
        "I divide it.", "", "Later stages:", "", "- more"
    ]  # fmt: skip
    measured = ["a.py: is there - ok", "t.py: contains '# R1:' - ok"]
    measured += ["b.md: at most 9 words - ok (8)", "c.py: is there - NOT MET"]
    said = "\n".join(_what_gates_found({"measured": measured}))
    assert "a.py" not in said and "R1" not in said and "2 more: files that are there" in said
    assert "at most 9 words - ok (8)" in said and "c.py: is there - NOT MET" in said
