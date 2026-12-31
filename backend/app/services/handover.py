"""What a senior gets to read of a draft, and of the repairs after its notes.

Program code is shown from the first to the last line. Of tests that passed on exactly this version
it gets the lines with which they check something, word for word, and not how each one builds its
files. Nothing here says whether a test is good. An attempt to find weak ones by their form grew to
1,700 lines, was still wrong in many cases, and would have hidden what a senior sees at a glance.
"""

from __future__ import annotations

import ast
import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import NamedTuple

from app.delegation.patch import as_diff
from app.orchestration.rule_tests import is_rule_test, numbers_of
from app.services.outcomes import Tried
from app.services.surroundings import text_of

LONGEST = 200  # Characters of one check. A whole file can stand in an assert.
WORTH_IT = 3000  # Characters. Below that, the file itself is short enough.
AROUND = 6  # Lines before and after a place that an edit can have meant.
MOST_PLACES = 4
LONGEST_LINE = 1_000  # Characters. Comparing takes as long as both lines multiplied.
ALIKE = 0.6


class Handover(NamedTuple):
    text: str  # What the tests check, or nothing.
    whole: list[str]  # Files that are shown as they are, the code first.
    in_short: list[str]


def hand_over(root: Path, names: list[str], *, tried: Tried | None) -> Handover:
    """``tried`` is what the tests did with exactly these files, or ``None``."""
    all_passed = tried is not None and tried.checks and tried.passed and not tried.problems
    # One failed test in one of four files led to all four from the first to the last line.
    failed = frozenset() if all_passed else tried.failed_in if tried is not None else None
    told: dict[str, str] = {}
    for name in names if failed is not None else []:
        text = text_of(root, name) if is_rule_test(name) and name not in failed else None
        if text is not None and len(text) >= WORTH_IT and (checks := what_is_checked(text)):
            told[name] = checks
    whole = sorted((n for n in names if n not in told), key=lambda n: not n.endswith(".py"))
    return Handover("\n\n".join(f"--- {n} ---\n{t}" for n, t in told.items()), whole, [*told])


def what_is_checked(text: str) -> str:
    """Each test with the number of its rule and its own checks. Empty if it cannot be told."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return ""
    numbers, lines = dict(numbers_of(text)), []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        # A helper can hold the checks of all tests, so it is shown as well.
        checks = [_in_one_line(text, part) for part in ast.walk(node) if _checks(part)]
        marks = [_in_one_line(text, mark) for mark in node.decorator_list]
        if node.name.startswith("test_") or checks:
            head = f"{numbers.get(node.name, '')} {node.name}".strip()
            head += f" [{', '.join(marks)}]" if marks else ""
            lines.append(f"{head}: {'; '.join(checks) or 'checks nothing itself'}")
    return "\n".join(lines)


def _checks(part: ast.AST) -> bool:
    if isinstance(part, ast.Assert):
        return True
    return isinstance(part, ast.With) and any("raises" in ast.dump(i) for i in part.items)


def _in_one_line(text: str, part: ast.AST) -> str:
    said = ast.get_source_segment(text, part) or ""
    if isinstance(part, ast.With):
        said = said.partition("\n")[0]
    said = re.sub(r"^assert ", "", " ".join(said.split()))
    return said if len(said) <= LONGEST else f"{said[:LONGEST]} ..."


def repairs(before: dict[str, str | None], after: dict[str, str]) -> str:
    """What changed since the senior looked. A file that is nearly new is shown as it is."""
    parts = []
    for name, text in after.items():
        diff = as_diff({name: (before.get(name), text)})
        if before.get(name) is None or len(diff) >= len(text):
            parts.append(f"--- {name}, the whole file, since most of it changed ---\n{text}")
        else:
            parts.append(diff)
    return "\n".join(parts)


def lines_changed(before: str | None, after: str) -> int:
    """How many lines are new, changed or gone. In a new file that is each of them."""
    was, now = (before or "").splitlines(), after.splitlines()
    steps = SequenceMatcher(None, was, now, autojunk=False).get_opcodes()
    return sum(max(b - a, d - c) for kind, a, b, c, d in steps if kind != "equal")


def places(text: str, old: str) -> str | None:
    """The lines that an edit can have meant which fits nowhere or in several places.

    ``None`` if nothing in the file is like it. One line that was not copied exactly had led to
    the whole file once more, 20,000 characters for a slip of three.
    """
    lines, wanted = text.split("\n"), old.strip("\n").split("\n")
    if not old.strip():
        return None
    starts = [at for at in range(len(lines)) if text_at(lines, at, wanted)]
    if not starts:
        starts = _most_alike(lines, wanted)
    if not starts or len(starts) > MOST_PLACES:
        return None
    spans: list[list[int]] = []
    for at in starts:
        first, last = max(0, at - AROUND), min(len(lines), at + len(wanted) + AROUND)
        if spans and first <= spans[-1][1]:
            spans[-1][1] = last
        else:
            spans.append([first, last])
    shown = [f"(lines {a + 1} to {b})\n" + "\n".join(lines[a:b]) for a, b in spans]
    said = "\n...\n".join(shown)
    return said if len(said) < len(text) * 0.7 else None


def text_at(lines: list[str], at: int, wanted: list[str]) -> bool:
    """Whether ``wanted`` stands there. Its first and last line can be parts of a line."""
    there = lines[at : at + len(wanted)]
    if len(there) < len(wanted):
        return False
    if len(wanted) == 1:
        return wanted[0] in there[0]
    inside = there[1:-1] == wanted[1:-1]
    return inside and there[0].endswith(wanted[0]) and there[-1].startswith(wanted[-1])


def _most_alike(lines: list[str], wanted: list[str]) -> list[int]:
    """Where its longest line stands, nearly, and the most of the others with it.

    The same short line in many places, such as ``return None``, says nothing about the place.
    """
    plain = [" ".join(line.split())[:LONGEST_LINE] for line in lines]
    sought = [" ".join(line.split())[:LONGEST_LINE] for line in wanted]
    longest = max(range(len(sought)), key=lambda n: len(sought[n]))
    compare = SequenceMatcher(None, autojunk=False)
    compare.set_seq2(sought[longest])
    found: dict[int, float] = {}
    for at, line in enumerate(plain):
        first = at - longest
        if first < 0:
            continue
        compare.set_seq1(line)
        if compare.real_quick_ratio() < ALIKE or compare.quick_ratio() < ALIKE:
            continue
        if (alike := compare.ratio()) >= ALIKE:
            beside = zip(sought, plain[first:], strict=False)
            same = sum(len(want) for want, there in beside if want == there)
            found[first] = alike * len(sought[longest]) + same
    best = max(found.values(), default=0.0)
    return [at for at, score in found.items() if score >= best - 0.01]
