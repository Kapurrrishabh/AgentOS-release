"""What the person asked for before about the same files, so that a follow-up does not undo it."""

from __future__ import annotations

import re

from sqlalchemy.orm import Session

from app.core.photo_notes import top_of
from app.database.models import IntegrationProposal, ProposalStatus, Task, TaskCheckpoint
from app.security.private_work import requests_left_to_seniors, sounds_like_it
from app.security.redaction import SecretRedactor

MAX_LOOKED_AT = 30
MAX_WISHES = 3  # The first one, which has the most in it, and the newest.
MAX_CHARS = 700
STILL_HOLDS = (
    "What the person asked for about these files before, the oldest first. A later wish counts "
    "more than an earlier one, and the new request counts most. The rest still holds"
)
# What the person says about a request later stands behind it, so whoever reads it knows it too.
BUT = "\nBut: "
HANDED_OUT = "delegation_created"  # A job that somebody gave to a worker, under a step.
ASKED_AGAIN = "asks_again"  # A copy of a finished step, so that a senior answers it instead.
# Written by AgentOS, with what a senior has found. Nothing of it was reported by the person.
FOUND_BY_REVIEW = "All of this is done. Correct only what a review found wrong in it:"


def wish_of(task: Task) -> str:
    """The words of the person, without what the step adds to them."""
    return task.description.rpartition("\nObjective:")[2].strip()


def is_a_job(db: Session, task: Task) -> bool:
    """Whether a program or a plan wrote its words: handed out under a step, or a copy of that."""
    for _level in range(8):
        marks = {
            row.checkpoint_type: row.payload_json or {}
            for row in db.query(TaskCheckpoint).filter(
                TaskCheckpoint.task_id == task.id,
                TaskCheckpoint.checkpoint_type.in_((HANDED_OUT, ASKED_AGAIN)),
            )
        }
        if HANDED_OUT in marks or ASKED_AGAIN not in marks:
            return HANDED_OUT in marks
        if (first := db.get(Task, str(marks[ASKED_AGAIN].get("task_id")))) is None:
            return True  # Nobody can tell any more who wrote it.
        task = first
    return True


def asked_in(db: Session, task: Task) -> Task:
    """The step or request with the words of the person that ``task`` belongs to.

    A step of AgentOS says "its words, Objective: the request". A job can say "Objective:" as well,
    and yet nobody asked the person. So only a step speaks for them, and never a job.
    """
    while task.parent_task_id and ("\nObjective:" not in task.description or is_a_job(db, task)):
        if (above := db.get(Task, task.parent_task_id)) is None:
            break
        task = above
    return task


def words_of_the_person(db: Session, task: Task) -> str:
    """What they asked for, now and before for the same files. Only that releases a private file."""
    own = asked_in(db, task)
    return f"{wish_of(own)}\n{asked_before(db, own)}"


def remarks_apart(words: str) -> tuple[str, str]:
    """A request, and what the person said about it later. A remark releases no private file."""
    mark, lines = BUT.lstrip(), words.split("\n")
    later = [line.removeprefix(mark) for line in lines if line.startswith(mark)]
    return "\n".join(line for line in lines if not line.startswith(mark)), "\n".join(later)


def _is_named(name: str, words: str) -> bool:
    """The whole path or the whole name. "brand-new.md" is not "new.md"."""
    either = "|".join(re.escape(item) for item in (name, name.rsplit("/", 1)[-1]))
    return re.search(rf"(?<![\w./-])(?:{either})(?![\w-])", words) is not None


def asked_before(db: Session, task: Task, *, for_free: bool = False) -> str:
    """The last merged requests that made or changed a file which this request names.

    ``for_free``: for a model on the internet. An earlier request can be about something private,
    although this one is not.
    """
    task = asked_in(db, task)
    now, own = wish_of(task), top_of(db, task).id
    merged = (
        db.query(IntegrationProposal)
        .filter_by(project_id=task.project_id, status=ProposalStatus.MERGED.value)
        .order_by(IntegrationProposal.created_at.desc())
        .limit(MAX_LOOKED_AT)
    )
    found: list[str] = []
    left = requests_left_to_seniors(db, task.project_id) if for_free else set()
    for change in merged:
        delivered = (change.verification_json or {}).get("delivered")
        names = [*(change.changed_files_json or []), *(delivered or [])]
        if not any(_is_named(str(name), now) for name in names):
            continue
        step = db.get(Task, change.task_id)
        # The request at the very top. A change can be bound to a job, and nobody asked for that.
        root = top_of(db, step) if step is not None else None
        if root is None or root.id == own:
            continue
        # Both before it is cut: the beginning of a key would be left over, and the word that tells
        # of a hole can stand at the end.
        # Whoever called it harmless has said so for that request, and not for this one.
        # And what they left to a senior stays there, whatever it sounds like.
        if for_free and (sounds_like_it(root.description or "") or root.id in left):
            continue
        wish = SecretRedactor().redact_text(wish_of(root))[:MAX_CHARS]
        if wish and wish != now and wish not in found:
            found.append(wish)
    if len(found) > MAX_WISHES:
        found = [*found[: MAX_WISHES - 1], found[-1]]
    return "\n".join(f"- {wish}" for wish in reversed(found))
