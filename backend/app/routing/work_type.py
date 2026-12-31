"""What kind of work a request is, before anybody begins. Rules and counts only, no model is asked.

The size of a task says little about who should do it. A change of two documents was the dearest of
five small tasks for the tree, and a small tool the cheapest. What it is about says more: a page and
a post can be written apart, eleven files that call each other cannot.
"""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, ConfigDict, Field

from app.orchestration.intent import ObjectiveKind, classify_objective, security_signals
from app.orchestration.outcome import CODE_SUFFIXES
from app.orchestration.subject import begins_from_nothing, is_code_work
from app.services.surroundings import project_files


class Work(StrEnum):
    TEXTS = "texts"  # Posts, pages, letters: nothing in them has to run.
    DATA = "data"  # Tables or records taken from sources that have to agree with each other.
    TOOL = "single tool"  # One program in one file.
    PROGRAM = "new program"  # Several files that work together, nothing there yet.
    CHANGE = "change of a program"
    RESTRUCTURE = "restructuring"
    TESTS = "tests for a program"
    DOCS = "documentation of a program"
    SECURITY = "security"
    OTHER = "other"  # Questions, reviews, research. One step each, nothing to choose.


class Profile(BaseModel):
    """What is known about a task before it begins, and where that comes from."""

    model_config = ConfigDict(extra="forbid")

    work: Work
    words: int = 0
    # Files that the request names or that are there, as far as they matter for it.
    named: list[str] = Field(default_factory=list)
    code_files: int = 0
    code_bytes: int = 0
    # Results that can be made without waiting for another one.
    apart: int = 1
    # How many results have to agree with each other: a program and its tests are two.
    depth: int = 1
    risk: bool = False
    because: list[str] = Field(default_factory=list)

    @property
    def is_code(self) -> bool:
        return self.work not in {Work.TEXTS, Work.DATA, Work.OTHER}


_FILE = re.compile(r"(?<![\w./-])[\w./-]*\w\.[A-Za-z][A-Za-z0-9]{0,5}\b")
_ONE_FILE = re.compile(
    r"\b(?:single|one)[ -]file\b|\b(?:in|as) (?:one|a single) file\b|\bone script\b", re.I
)
_KEEPS_ALL = re.compile(
    r"\b(?:refactor|restructur|reorgani[sz]|clean(?:ing)? up|split(?:ting)? (?:up )?|untangle|"
    r"tidy)\w*\b",
    re.I,
)
_SAME = re.compile(
    r"\b(?:behavio(?:u)?r|output|results?|everything|interface|commands?|api)\b[^.\n]{0,60}"
    r"\b(?:stays?|remains?|unchanged|the same|identical|byte for byte)\b|"
    r"\bwithout (?:changing|any change (?:in|of|to)) (?:the |its |what )",
    re.I,
)
_TESTS = re.compile(
    r"\b(?:write|add|create|need|want|generate|missing)\b[^.\n]{0,60}\btests?\b", re.I
)
_LEAVES_CODE = re.compile(
    r"\b(?:do not|don['\u2019]t|must not|without|never|leave|no) (?:change|chang\w+|touch|edit|"
    r"modif\w+|the (?:code|program|module))\b[^.\n]{0,80}",
    re.I,
)
_DOCS = re.compile(r"\b(?:documentation|docs?|readme|manual|guide|changelog)\b", re.I)
_DOCS_WRONG = re.compile(
    r"\b(?:documentation|docs|readme|manual|guide)\b[^.\n]{0,80}\b(?:out of date|outdated|wrong|"
    r"behind|old|stale|no longer|match\w*|in line|up to date|describes?)\b|"
    r"\b(?:update|bring|correct|fix|rewrite|write)\b[^.\n]{0,60}\b(?:documentation|docs|readme|"
    r"manual)\b",
    re.I,
)
_ONLY = re.compile(r"\b(?:change|edit|touch|update|rewrite) only\b(?P<files>[^\n]*)", re.I)
_DATA_KINDS = frozenset(".csv .tsv .json .xlsx .jsonl .yaml .yml".split())
_TEXT_KINDS = frozenset(".md .txt .html .htm .rst .srt".split())
_KINDS_OF_INTENT = {
    ObjectiveKind.QUESTION: Work.OTHER,
    ObjectiveKind.REVIEW: Work.OTHER,
    ObjectiveKind.RESEARCH: Work.OTHER,
    ObjectiveKind.RELEASE: Work.OTHER,
    ObjectiveKind.SECURITY: Work.SECURITY,
}
_WAYS = {
    # What a free model or the person has said about the kind counts more than single words.
    "large_refactoring": Work.RESTRUCTURE,
    "test_generation_coverage": Work.TESTS,
    "documentation_generation": Work.DOCS,
    "security_remediation": Work.SECURITY,
}
# The person has said that it is about the program, or a free model has read that.
_FOR_A_PROGRAM = frozenset({"feature_development", "bug_investigation_repair"})
BEING_ONE_STEP = frozenset({"general_question", "general_review", "code_question", "code_review"})


def _suffix(name: str) -> str:
    return PurePosixPath(name).suffix.lower()


def profile_of(request: str, root: Path, workflow_id: str | None = None) -> Profile:
    """Describe ``request`` in the project at ``root``. ``workflow_id``: what was chosen for it."""
    intent = classify_objective(request)
    there = project_files(root)
    code = [name for name in there if _suffix(name) in CODE_SUFFIXES]
    named = list(dict.fromkeys(_FILE.findall(re.sub(r"https?://\S+", " ", request))))
    new = [name for name in named if name not in there]
    known: dict[str, object] = {
        "words": len(request.split()),
        "named": named[:20],
        "code_files": len(code),
        "code_bytes": sum(_size(root / name) for name in code),
        "risk": bool(security_signals(request)),
    }
    work, because = _work(request, root, workflow_id, intent.kind, code, new)
    apart, depth = _shape(work, new, len(code))
    return Profile.model_validate(
        {**known, "work": work, "because": because, "apart": apart, "depth": depth}
    )


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _work(
    request: str,
    root: Path,
    way: str | None,
    kind: ObjectiveKind,
    code: list[str],
    new: list[str],
) -> tuple[Work, list[str]]:
    if way in BEING_ONE_STEP or (way is None and kind in _KINDS_OF_INTENT):
        found = _KINDS_OF_INTENT.get(kind, Work.OTHER)
        return found, [f"it is a {kind.value}"]
    if way in _WAYS:
        return _WAYS[way], [f"this way of working was chosen for it: {way}"]
    leaves = _LEAVES_CODE.search(request) is not None or _only_documents(request)
    if code and leaves and _DOCS_WRONG.search(request):
        return Work.DOCS, ["documents are wanted, and the program stays as it is"]
    if way not in _FOR_A_PROGRAM and not is_code_work(request, root):
        data = [name for name in new if _suffix(name) in _DATA_KINDS]
        texts = [name for name in new if _suffix(name) in _TEXT_KINDS]
        if len(data) > len(texts):
            return Work.DATA, [f"the results are data: {', '.join(data[:4])}"]
        return Work.TEXTS, ["the results are texts, and nothing in them has to run"]
    if begins_from_nothing(root):
        if _ONE_FILE.search(request):
            return Work.TOOL, ["one program in one file", "no program is there yet"]
        return Work.PROGRAM, ["no program is there yet"]
    repairs = re.match(r"\W*(?:please\W+)?fix\b", request, re.I) is not None
    if _KEEPS_ALL.search(request) and _SAME.search(request) and not repairs:
        return Work.RESTRUCTURE, ["the code is reordered, and what it does stays the same"]
    if _TESTS.search(request) and leaves and kind is ObjectiveKind.TESTS:
        return Work.TESTS, ["only tests are wanted, and the program stays as it is"]
    return Work.CHANGE, [f"{len(code)} files of a program are there already"]


def _only_documents(request: str) -> bool:
    """ "So change only README.md and docs/commands.md." """
    said = _ONLY.search(request)
    names = _FILE.findall(said["files"]) if said is not None else []
    return bool(names) and all(_suffix(name) in _TEXT_KINDS for name in names)


def _shape(work: Work, new: list[str], code_files: int) -> tuple[int, int]:
    """How many results can be made apart, and how many have to agree with each other."""
    if work is Work.TEXTS:
        return max(1, len(new)), 1
    if work is Work.DATA:
        return 1, 1 + (len(new) > 1)  # Tables from the same sources have to agree.
    if work is Work.TOOL:
        return 1, 2
    if work is Work.PROGRAM:
        return 2, 3  # The parts of the program, its tests, its description.
    return 1, 2 + (code_files > 8)
