"""One strong free model does a whole task in one answer. The first step of the ladder.

Measured on 27 December 2026 with the best free model of that month, against checks that it had not
seen: whole programs of up to 18 files in one answer, in one to seven minutes, for no senior credit.
The words of the two messages are those that were measured. Whoever changes them has to measure
again (docs/STATUS.md).

A dialogue is what made free models fail here: each step of it sent everything again, and the free
plans count that. So there is none. AgentOS shows the files, writes the answer into the copy, runs
the tests, and sends their output back once.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from pathlib import Path

from app.delegation.patch import (
    FILES_CONTRACT,
    PatchProposal,
    as_edit,
    files_reply,
    read_patch,
    whole_files,
)

MOST_REQUESTS = 3  # For one task: the answer, once more if it cannot be used, and one repair.
ROOMY_TASK = 100_000  # Tokens for one request with which the largest measured task went through.
MOST_FILE_BYTES = 60_000  # A larger file is data, and is named instead of shown.
MOST_OF_TESTS = 6000  # Characters from the end of what the tests said.
MOST_NAMED = 80  # Names of files that are there and were not shown.
_WRITER = (
    "You are an experienced engineer and editor. You do the whole task alone and hand it in under "
    "your own name. Go through the request sentence by sentence: every rule, every edge case, "
    "every file and every exact wording counts. If the request wants tests, write them so that "
    "they pass on your own code. "
)
_BEGIN = re.compile(r"^[#* \t]*FILE:[ \t]*[`*]*([^\s`*]+)[`*]*[ \t]*$", re.I | re.M)
_END = re.compile(r"^[#*` \t]*END[ _]FILE[`* \t]*$", re.M)
_FORM = f"Answer with {FILES_CONTRACT[0].lower()}{FILES_CONTRACT[1:]}"


def shown(files: Iterable[tuple[str, str]]) -> str:
    return "\n\n".join(f"--- {name} ---\n{text}" for name, text in files) or "(no files yet)"


def _others(names: list[str]) -> str:
    """Files that did not fit. Unknown, the model would write them a second time."""
    if not names:
        return ""
    more = f" and {len(names) - MOST_NAMED} more" if len(names) > MOST_NAMED else ""
    return (
        "\n\nAlso there, and too large to be shown. Do not write them anew: "
        f"{', '.join(names[:MOST_NAMED])}{more}"
    )


def first_message(request: str, files: list[tuple[str, str]], others: list[str]) -> str:
    return (
        f"{_WRITER}\n\nThe request:\n{request.strip()}\n\nThe files of the project now:\n"
        f"{shown(files)}{_others(others)}\n\n{_FORM} Only files that are new or that change."
    )


def once_more(message: str, why: str | None) -> str:
    """The same again after an answer that could not be used, with the reason if it has one."""
    if why is None:
        return message
    return f"{message}\n\nYour last answer could not be used, so nothing of it is there: {why}"


def repair_message(
    request: str, files: list[tuple[str, str]], others: list[str], tests: str
) -> str:
    """The version of the model once more, with what the tests said about it."""
    return (
        f"{_WRITER}\n\nThe request:\n{request.strip()}\n\nYour version of the project now:\n"
        f"{shown(files)}{_others(others)}\n\nThe tests were run on it:\n{tests[-MOST_OF_TESTS:]}"
        "\n\nFind out whether the code or a test is wrong; the request decides. Repair it. "
        f"{_FORM} Only the files that change."
    )


def what_tests_said(said: str) -> str:
    return f"The tests were run on it:\n{said[-MOST_OF_TESTS:]}"


def to_put_right(wanted: str, printed: str) -> str:
    said = f"\n\nThis was printed:\n{printed[-MOST_OF_TESTS:]}" if printed.strip() else ""
    return f"It was looked at, and this has to be put right:\n{wanted.strip()}{said}"


def rest_message(
    request: str,
    files: list[tuple[str, str]],
    others: list[str],
    stopped_in: str | None,
    to_do: str = "",
) -> str:
    """After an answer that was cut off. What came whole is there and is not paid for twice."""
    where = f" in the middle of {stopped_in}" if stopped_in else ""
    return (
        f"{_WRITER}\n\nThe request:\n{request.strip()}\n\nYour version of the project now:\n"
        f"{shown(files)}{_others(others)}\n\n{to_do}{'\n\n' if to_do else ''}"
        f"Your last answer {'to that ' if to_do else ''}was cut off{where}, so what was to "
        "come from there on is missing. Everything shown above is there. Give what is missing for "
        f"the whole request, and nothing else. {_FORM}"
    )


def correction_message(
    request: str, files: list[tuple[str, str]], others: list[str], to_do: str
) -> str:
    """For a version that a person sent back, or that failed the checks before the merge."""
    return (
        f"{_WRITER}\n\nThe request:\n{request.strip()}\n\nYour version of the project now:\n"
        f"{shown(files)}{_others(others)}\n\n{to_do}"
        "\n\nPut exactly that right, and keep everything else. "
        f"{_FORM} Only the files that change."
    )


def that_fit(
    names: Iterable[str], text_of: Callable[[str], str | None], room: int
) -> tuple[list[tuple[str, str]], list[str]]:
    """The files that go into the message, whole or not at all, and the names of the others.

    ``names`` come in the order of their weight. Half a file is worse than none: the model has to
    give back whole files, and would lose what it did not see.
    """
    files: list[tuple[str, str]] = []
    others: list[str] = []
    for name in names:
        text = text_of(name)
        if text is None:
            others.append(name)  # A picture, or something else that is no text.
            continue
        size = len(text.encode()) + len(name) + 12
        if size > min(room, MOST_FILE_BYTES):
            others.append(name)
            continue
        files.append((name, text))
        room -= size
    return files, others


def _read(said: str, root: Path, *, cut: bool) -> PatchProposal | None:
    """The files of an answer. Of one that was ``cut`` off only those with an end of their own."""
    if not cut:
        return read_patch(files_reply(said, root, []))
    edits = [as_edit(root, name, text) for name, text in whole_files(said, [], cut=True)]
    return read_patch({"summary": "", "edits": edits})


def stopped_in(said: str, root: Path, *, cut: bool = False) -> str | None:
    """The last file, if the answer stops in the middle of it.

    The largest measured program came without its last test file, and nobody had noticed.
    """
    proposal = _read(said, root, cut=cut)
    whole = {edit.path for edit in proposal.edits} if proposal is not None else set()
    ends = list(_END.finditer(said))
    after = said[ends[-1].end() :] if ends else said
    begun = [match[1] for match in _BEGIN.finditer(after)]
    return begun[-1] if begun and begun[-1] not in whole else None


def files_of_answer(
    said: str, root: Path, seen: dict[str, str], *, cut: bool = False
) -> tuple[PatchProposal | None, str | None]:
    """The files of an answer, or why it cannot be used.

    A file that exists and was not shown is not replaced: the model does not know what it holds.
    """
    proposal = _read(said, root, cut=cut)
    if proposal is None:
        return None, "it names no file in the form that was asked for."
    written = {edit.path for edit in proposal.edits}
    blind = sorted(name for name in written - set(seen) if (root / name).exists())
    if blind:
        return None, f"it replaces files that you have not seen: {', '.join(blind[:6])}."
    return proposal, None
