"""What the person has reported reaches no free model on the internet, whoever repeats it.

"Members can see the loans of all the others" is said to AgentOS while a change is sent back, or it
is typed as a request.
Seniors have to know it. They can write it into a plan, a job, an answer, a note, or as a comment
into the program, and from each of these it went on to a free model. To close every such way by
itself was tried twice in December 2026, and each time another one was left. So the finished message
is compared with all reports of the project, right before it is sent (``worker_pool.py``).

Words are compared, no meaning: a senior who says the same in words of its own is not noticed.
"""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from collections.abc import Iterable
from itertools import takewhile
from pathlib import Path

from sqlalchemy.orm import Session

from app.core.photo_notes import top_of
from app.database.models import (
    Finding,
    Lesson,
    Message,
    Project,
    ProjectIssue,
    Provider,
    Task,
    TaskCheckpoint,
)
from app.database.models import Session as SessionRow
from app.security.private_work import (
    CORRECTION,
    STAYS,
    answers_of,
    corrections_of,
    may_go_out,
    reason_left_to_seniors_at,
    reason_stays,
    reasons_that_stay,
    requests_left_to_seniors,
    sounds_like_it,
    stays_here,
    tells_of_somebody,
    was_called_harmless,
)

KEPT = "No free model on the internet gets these words."  # The detail of such an issue.
ORDINARY = "Judged as a whole: an ordinary reason."  # The detail of one with a cut-off title.
WHY_REPORT = "It would repeat what you have reported, so no free model on the internet gets it."
A_REPORT = "your report of a problem, or in a request that you left to a senior"
SAME_WORDS = 6  # In a row. Whoever has that many of a report has taken them from it.
LEAST_SAID = 5  # Words. "Login page" stands in many requests and tells of nothing.
MOST_OF_A_FILE = 1_000_000  # Bytes. In a larger one nobody looks.

_WORD = re.compile(r"[^\W_]+")
_IN_JSON = re.compile(r"\\+(?:u([0-9a-fA-F]{4})|[nrt])")
_NOT_SEEN = re.compile(r"[\u00ad\u200b-\u200d\u2060\ufeff]")  # Soft hyphens, marks without width.
_NUMBER_OF_A_LINE = re.compile(r"^[^\w\n]*\d+\b", re.M)


def _written_out(text: str, unseen: str = "") -> str:
    """In a message, code can stand inside of JSON, where the end of a line is two characters and
    a letter can be a number. JSON inside of JSON has more than one backslash there."""
    text = _IN_JSON.sub(lambda hit: chr(int(hit[1], 16)) if hit[1] else "\n", text)
    text = _NOT_SEEN.sub(unseen, unicodedata.normalize("NFKC", html.unescape(text)))
    return text.casefold()


def _words(text: str) -> list[str]:
    return _WORD.findall(_written_out(text))


def _runs(words: list[str], size: int) -> set[str]:
    return {" ".join(words[at : at + size]) for at in range(len(words) - size + 1)}


def _forms(text: str) -> list[list[str]]:
    """The words of a text in each way that it can be read: a mark without width inside of a word
    or between two of them, and with or without the numbers in front of its lines."""
    ways = [_written_out(text), _written_out(text, " ")]
    ways += [_NUMBER_OF_A_LINE.sub(" ", way) for way in ways]
    return [_WORD.findall(way) for way in dict.fromkeys(ways)]


def is_kept(title: str, detail: str = "") -> bool:
    """Whether an issue is nothing for a free model, whatever was answered about it."""
    from app.memory.issues import MOST_OF_A_TITLE

    # The word that says it may stand in what was cut off.
    cut_off = len(title) >= MOST_OF_A_TITLE and detail != ORDINARY
    return detail == KEPT or cut_off or sounds_like_it(title)


def _parts_of(text: str) -> dict[int, set[str]]:
    """What stands for a text in a comparison: a few of its words in a row each, by length."""
    parts: dict[int, set[str]] = {}
    for words in _forms(text):
        if (size := min(SAME_WORDS, len(words))) > 1:
            parts.setdefault(size, set()).update(_runs(words, size))
    return parts


def _begins_alike(wish: str, now: list[str]) -> list[str]:
    """The words with which both requests begin, if they tell of nothing by themselves."""
    alike = takewhile(lambda pair: pair[0] == pair[1], zip(_words(wish), now, strict=False))
    words = [word for word, _same in alike]
    as_written = " ".join(re.findall(r"\w+", wish)[: len(words)])  # Names have a capital there.
    told = sounds_like_it(as_written) or tells_of_somebody(as_written, "")
    return [] if told else words


def _asked_elsewhere(wish: str, own: str) -> dict[int, set[str]]:
    """The parts of another request, without what an ordinary one of now (``own``) has in common.

    "Write a page that lists the loans" begins many requests, and "Add tests" ends them. A sentence
    that tells of something is kept, and so are the one before and after it, because a dot can stand
    in the middle of one.
    """
    parts, now = _parts_of(wish), _words(own)
    sentences = [one for one in re.split(r"(?<=[.?!;:])\s+|\n+", wish) if one.strip()]
    told = {at for at, one in enumerate(sentences) if sounds_like_it(one)}
    near = [one for at, one in enumerate(sentences) if told & {at - 1, at, at + 1}] or [wish]
    begins = _begins_alike(wish, now)
    kept_words = _words(" ".join(near))
    for size, runs in parts.items():
        runs -= _runs(begins, size) | (_runs(now, size) - _runs(kept_words, size))
    return parts


def _wish(root: Task) -> str:
    """All that the person has typed as this request. What was added later is judged on its own."""
    from app.services.earlier import remarks_apart

    return remarks_apart(root.description or "")[0]


def _added(description: str) -> list[str]:
    """What the person has said about a request later, as far as it tells of something."""
    from app.services.earlier import FOUND_BY_REVIEW, remarks_apart

    later = remarks_apart(description)[1].split("\n")
    return [words for words in later if not words.startswith(FOUND_BY_REVIEW) and _tells(words)]


def _tells(words: str) -> bool:
    return len(words.split()) >= LEAST_SAID and sounds_like_it(words)


def _reported(db: Session, project_id: str) -> list[str]:
    """Why the person has sent changes back."""
    issues = db.query(ProjectIssue.title, ProjectIssue.detail).filter_by(
        project_id=project_id, source="person"
    )
    told = [str(title) for title, detail in issues if is_kept(str(title), str(detail or ""))]
    rows = (  # The title of an issue is cut off, the reason of a correction is not.
        db.query(TaskCheckpoint.payload_json)
        .join(Task, Task.id == TaskCheckpoint.task_id)
        .filter(Task.project_id == project_id, TaskCheckpoint.checkpoint_type == CORRECTION)
    )
    answers = answers_of(db, project_id)
    return told + [
        str(row[0].get("reason") or "") for row in rows
        if (row[0] or {}).get(STAYS)
        or reason_left_to_seniors_at(db, project_id, row[0] or {}, answers) is not None
    ]


def _said_elsewhere(
    db: Session, project_id: str, own: Task | None
) -> tuple[list[str], list[str]]:
    """Other requests of this project that tell of something, and what was said about them later.

    Whatever was answered about one of them was said for that request only. So the one that is
    worked on (``own``) is left out, also if it was typed before, see ``_repeated``.
    """
    from app.services.message_service import FROM_PERSON

    now = _words(_wish(own)) if own is not None else []
    asked: list[str] = []
    added: list[str] = []
    rows = db.query(Task).filter_by(project_id=project_id, parent_task_id=None)
    for root in rows.filter(Task.id != own.id) if own is not None else rows:
        if _tells(wish := _wish(root)) and not (now and _words(wish) == now):
            asked.append(wish)
        added += _added(root.description or "")
    # Typed while an agent worked. During a review it stands in no request.
    typed = db.query(Message.payload_json).filter_by(
        project_id=project_id, message_type=FROM_PERSON
    )
    said = [str((row[0] or {}).get("said") or "") for row in typed]
    # What was typed ahead can have become the request of now.
    return asked, added + [one for one in said if _tells(one) and not (now and _words(one) == now)]


def _about_left_requests(db: Session, project_id: str, own: Task | None) -> dict[int, set[str]]:
    """What stands for everything that belongs to requests that were left to a senior: their words,
    what the person said about them later, why their changes were sent back, what was found in them.

    Whatever it sounds like. Not what the person has said elsewhere as well: in an ordinary request,
    about the one of now (``own``), in a decision or in a rule. Many begin and end alike, and a
    decision goes into each message, so nothing would be left for free models. But also what a
    senior has written about ordinary work: it is told of the refused one, and can quote it there.
    """
    from app.memory import decisions
    from app.memory.board import SENIOR
    from app.services.earlier import FOUND_BY_REVIEW
    from app.services.message_service import FROM_PERSON

    left = requests_left_to_seniors(db, project_id) - ({own.id} if own is not None else set())
    if not left:
        return {}
    tasks = db.query(Task.id, Task.parent_task_id, Task.description).filter_by(
        project_id=project_id
    )
    rows = {task_id: (above, words or "") for task_id, above, words in tasks}

    def request_of(task_id: str | None) -> str | None:
        while task_id in rows and rows[task_id][0] is not None:
            task_id = rows[task_id][0]
        return task_id

    corrections = db.query(TaskCheckpoint.task_id, TaskCheckpoint.payload_json).join(Task).filter(
        Task.project_id == project_id, TaskCheckpoint.checkpoint_type == CORRECTION
    )  # fmt: skip
    typed = db.query(Message.task_id, Message.payload_json).filter_by(
        project_id=project_id, message_type=FROM_PERSON
    )
    # Not what a check prints: the same words come for each request.
    issues = db.query(ProjectIssue.task_id, ProjectIssue.title).filter(
        ProjectIssue.project_id == project_id, ProjectIssue.source != "checks"
    )
    noted = db.query(Finding.task_id, Finding.text).filter_by(
        project_id=project_id, source=SENIOR
    )
    said = [(task_id, words) for task_id, (above, words) in rows.items() if above is None]
    # Not what AgentOS says if checks fail or something is in the way: the same words each time.
    said += [(task_id, str((row or {}).get("reason") or "")) for task_id, row in corrections
             if (row or {}).get("said_by") == "person"]  # fmt: skip
    said += [(task_id, str((row or {}).get("said") or "")) for task_id, row in typed]
    project = db.get(Project, project_id)
    if project is not None:  # Only what holds now.
        said += [(None, held.text) for held in decisions.current(db, project)]
    rules = db.query(Lesson.rule).filter_by(project_id=project_id, task_id=None, state="KEPT")
    said += [(None, str(rule)) for (rule,) in rules]
    parts: dict[int, set[str]] = {}
    for task_id, words in [*said, *((key, str(one)) for key, one in (*issues, *noted))]:
        if request_of(task_id) in left and len(words.split()) >= LEAST_SAID:
            for size, runs in _parts_of(words).items():
                parts.setdefault(size, set()).update(runs)
    for task_id, words in said:
        if request_of(task_id) not in left:
            # A late finding of a review is planned as a request, in the words of a senior.
            typed_words = [line for line in words.split("\n") if FOUND_BY_REVIEW not in line]
            for size, runs in parts.items():
                runs -= _runs(_words("\n".join(typed_words)), size)
    return parts


def _is_a_risk(db: Session, task: Task) -> bool:
    """Whether a request that sounds like it is about a program, or was planned as security work.

    A text about guests who can bring a dish is neither. "Problem: Members can see ..." was planned
    as an ordinary change, because the plan does not look behind a label.
    """
    from app.orchestration.contract import contract_of

    root = top_of(db, task)
    planned = [step for step in db.query(Task).filter_by(parent_task_id=root.id)
               if step.contract_json]  # fmt: skip
    contracts = [contract_of(step) for step in planned or [root]]
    return any(item.risk == "high" or item.about_code for item in contracts)


def _repeated(
    db: Session, project_id: str, text: str, task: Task | None, *, senior: bool
) -> tuple[set[str], set[str]]:
    """What ``text`` repeats of all that the person has reported in this project, and what only of
    requests."""
    own = top_of(db, task) if task is not None else None
    said = _forms(text)
    asked, added = _said_elsewhere(db, project_id, own)
    in_said: dict[int, set[str]] = {}

    def found(parts_of_all: Iterable[dict[int, set[str]]]) -> set[str]:
        same: set[str] = set()
        for parts in parts_of_all:
            for size, runs in parts.items():
                if size not in in_said:
                    in_said[size] = {run for form in said for run in _runs(form, size)}
                same |= runs & in_said[size]
        return same

    reports = found(_parts_of(words) for words in (*_reported(db, project_id), *added))
    reports |= found([_about_left_requests(db, project_id, own)])
    same = found(map(_parts_of, asked))
    if task is None or own is None or senior:  # What a senior may read is looked at for each model.
        return reports, same - reports
    now = _wish(own)
    its = found([_parts_of(now)]) if sounds_like_it(now) else set()
    later = found(map(_parts_of, _added(own.description or "")))
    if (its or later) and (stays_here(db, task.id) or _is_a_risk(db, task)):
        reports |= later  # A yes, or "harmless", was said before that.
        if stays_here(db, task.id) or not was_called_harmless(db, own):
            return reports, (same | its) - reports
    if same:
        same = found(_asked_elsewhere(wish, now) for wish in asked)
    return reports, same - reports


# What was left over for the files as they are now. To read thousands of them takes seconds, and
# each request is looked at twice.
_LEFT: dict[str, frozenset[str]] = {}
MOST_LEFT = 64


def _not_in_the_project(db: Session, task: Task, found: set[str]) -> set[str]:
    """Without what stands in the files of the project itself, as far as those may be read.

    The person has merged it, and whoever may read the project reads it there. The work of an agent
    that waits for a yes is in a folder of its own, so it does not count.
    """
    from app.services.private_files import PrivateFiles
    from app.services.surroundings import project_files

    project = db.get(Project, task.project_id)
    if not found or project is None or not project.root_path:
        return found
    root, left = Path(project.root_path), set(found)
    private = PrivateFiles.of(db, task, root)
    files: list[Path] = []
    now = hashlib.sha256("\n".join(sorted(found)).encode())
    for name in project_files(root):
        path = root / name
        if private.stays(name) or path.is_symlink() or not path.is_file():
            continue
        try:
            state = path.stat()
        except OSError:
            continue
        if state.st_size <= MOST_OF_A_FILE:
            files.append(path)
            as_it_is = (path, state.st_size, state.st_mtime_ns, state.st_ctime_ns)
            now.update(repr(as_it_is).encode())
    if (known := _LEFT.get(now.hexdigest())) is not None:
        return set(known)
    for path in files:
        try:
            words = _words(path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:
            continue  # It is gone meanwhile. The next look sees another project.
        for size in {len(run.split()) for run in left}:
            left -= _runs(words, size)
        if not left:
            break
    if len(_LEFT) >= MOST_LEFT:
        _LEFT.clear()
    _LEFT[now.hexdigest()] = frozenset(left)
    return left


def _typed_to(db: Session, root: Task, model: str) -> list[str]:
    """What the person has typed to this very model while it worked on this request. Another one
    that takes over has not been told: they said it to somebody else."""
    from app.services.message_service import FROM_PERSON

    rows = (
        db.query(Message.payload_json, Message.task_id)
        .join(SessionRow, SessionRow.id == Message.to_session_id)
        .join(Provider, Provider.id == SessionRow.provider_id)
        .filter(
            Message.project_id == root.project_id, Message.message_type == FROM_PERSON,
            Provider.provider_type == model,
        )
    )  # fmt: skip
    return [
        str((payload or {}).get("said") or "") for payload, task_id in rows
        if (about := db.get(Task, task_id or "")) is not None and top_of(db, about).id == root.id
    ]


def _allowed_words(db: Session, task: Task, model: str) -> str:
    """What the person lets this model read, which does the step itself: their request, what they
    have typed to it, reasons that they have called harmless, and those that a yes for this very
    model has shown them."""
    from app.services.earlier import remarks_apart

    root = top_of(db, task)
    answers = answers_of(db, root.project_id)
    said = [root.name, remarks_apart(root.description or "")[0], *_typed_to(db, root, model)]
    said += [
        str(payload.get("reason") or "")
        for payload, _at, _step in corrections_of(db, task)
        if payload.get("said_by") == "person"
        and not reason_stays(db, root.project_id, payload, answers)
    ]
    if model and may_go_out(db, task, model, senior=True):
        said += [reason for reason, _at in reasons_that_stay(db, task, last_only=True)]
    return "\n".join(said)


def who_may_not_hear(
    db: Session, project_id: str, text: str, models: Iterable[str], *, task: Task | None = None,
    senior: bool = False,
) -> set[str]:  # fmt: skip
    """The ones of these free models that would hear of a report with ``text``."""
    models = list(models)
    reports, asked = _repeated(db, project_id, text, task, senior=senior)
    if task is not None and (reports or asked):
        left = _not_in_the_project(db, task, reports | asked)
        reports, asked = reports & left, asked & left
    if not (found := reports | asked):
        return set()
    if task is None:
        return set(models)
    if not senior:  # A yes and "harmless" are for whoever does the step, not for jobs.
        own = _words(_wish(top_of(db, task)))
        if reports or any(run not in _runs(own, len(run.split())) for run in asked):
            return set(models)
        # It is what the request of now says itself. A model with a yes for it may be told.
        return {model for model in models if not may_go_out(db, task, model)}
    kept = set()
    for model in models:
        allowed = _words(_allowed_words(db, task, model))
        if any(run not in _runs(allowed, len(run.split())) for run in found):
            kept.add(model)
    return kept


def repeats_a_report(
    db: Session, project_id: str, text: str, *, task: Task | None = None, model: str = "",
    senior: bool = False,
) -> bool:  # fmt: skip
    """Whether ``text`` repeats what the person has reported and ``model`` may not hear."""
    return bool(who_may_not_hear(db, project_id, text, [model], task=task, senior=senior))
