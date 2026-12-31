"""Who may receive what. The one place that decides it, for every way on which text leaves a task.

Two things are compared. The class of the data belongs to the project, and a request can only raise
it. The trust belongs to who would receive them, and never to the part that somebody plays: a model
at senior level on a free plan is still a model on a free plan.

    class          models on this Mac   accounts of the person   free plans, web searches
    PUBLIC         yes                  yes                      yes
    INTERNAL       yes                  yes                      a model after a yes for this
                                                                 request, a search never
    CONFIDENTIAL   yes                  yes                      no
    SECRET         yes                  no                       no

Nobody has to classify a project. Then it is treated as INTERNAL. A request in a PUBLIC project that
sounds private (``private_work``) is CONFIDENTIAL, until the person says at the terminal that it is
not, for one model and this request. Whoever asks has to follow the answer: the pool of the hosted
models, the start of every coding agent, and the web search do.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy.orm import Session

from app.core.photo_notes import top_of
from app.database.models import AuditLog, Task
from app.here import as_said_here
from app.security.private_work import (
    NO_PROJECT,
    WHY,
    may_go_out,
    sounds_private,
    stays_here,
    why_with_seniors,
)
from app.security.project_settings import load_settings


class DataClass(StrEnum):
    PUBLIC = "PUBLIC"
    INTERNAL = "INTERNAL"
    CONFIDENTIAL = "CONFIDENTIAL"
    SECRET = "SECRET"


class Trust(StrEnum):
    HERE = as_said_here("this Mac")
    ACCOUNT = "an account of the person"  # Codex, Copilot, Antigravity.
    FREE = "a free plan or a search on the internet"


# What a project is as long as the person has not said it.
UNCLASSIFIED = DataClass.INTERNAL
_ORDER = tuple(DataClass)
_MOST = {Trust.HERE: DataClass.SECRET, Trust.ACCOUNT: DataClass.CONFIDENTIAL,
         Trust.FREE: DataClass.PUBLIC}  # fmt: skip
REFUSED = "data_policy_refused"
HOW = "To change that: agentos config set data_class PUBLIC"
_BECAUSE = {
    DataClass.INTERNAL: "You have not said that this project may be read by free models. " + HOW,
    DataClass.CONFIDENTIAL: "This project is CONFIDENTIAL, so no free model on the internet does "
    "it.",
    DataClass.SECRET: as_said_here("This project is SECRET, so nothing of it leaves this Mac."),
}


@dataclass(frozen=True)
class Decision:
    allowed: bool
    data_class: DataClass
    why: str = ""
    # Whether the person could allow it for this one request and this one model.
    may_ask: bool = False


def trust_of_agent(name: str) -> Trust:
    """``gemini:some-model`` is a hosted model, whatever level it has. The others are accounts."""
    return Trust.FREE if ":" in name else Trust.ACCOUNT


def trust_of_model(execution_location: str) -> Trust:
    return Trust.HERE if execution_location == "local" else Trust.FREE


def class_of_project(project_id: str | None) -> DataClass:
    """What the person has said, or the careful guess. Read anew each time."""
    said = load_settings(project_id)[0].data_class
    return DataClass(said) if said is not None else UNCLASSIFIED


def _why(project_id: str | None, data: DataClass) -> str:
    if data is DataClass.SECRET and not load_settings(project_id)[1]:
        return (
            as_said_here(
                "The settings of this project cannot be read, so nothing of it leaves this Mac. To "
                "begin anew: agentos config unset all"
            )
        )
    return _BECAUSE[data]


def is_classified(project_id: str | None) -> bool:
    return load_settings(project_id)[0].data_class is not None


def _compare(data: DataClass, trust: Trust) -> bool:
    return _ORDER.index(data) <= _ORDER.index(_MOST[trust])


def is_stricter(now: DataClass, then: str) -> bool:
    """Whether a project is marked for fewer readers than when the person said yes.

    Until version 0.3.3 nobody wrote that down. Such a yes counts as one for a public project.
    """
    known = {item.value: item for item in DataClass}
    return _ORDER.index(now) > _ORDER.index(known.get(then, DataClass.PUBLIC))


def may_get(
    db: Session, task_id: str, trust: Trust, model: str = "", *, senior: bool = False,
    raised: bool | None = None,
) -> Decision:  # fmt: skip
    """Whether ``model`` may get what this task is about.

    ``raised`` is the answer of ``stays_here``, if somebody asks about many models at once.
    """
    task = db.get(Task, task_id)
    if task is None:  # Nobody can say what it is about.
        return Decision(trust is Trust.HERE, DataClass.SECRET, "Its task is not known.")
    project = class_of_project(task.project_id)
    if trust is not Trust.FREE:
        allowed = _compare(project, trust)
        return Decision(allowed, project, "" if allowed else _why(task.project_id, project))
    if project in {DataClass.CONFIDENTIAL, DataClass.SECRET}:
        # No single yes changes the project.
        return Decision(False, project, _why(task.project_id, project))
    raised = stays_here(db, task_id, senior=senior) if raised is None else raised
    if project is DataClass.PUBLIC and not raised:
        return Decision(True, project)
    if model and may_go_out(db, task, model, senior=senior):
        return Decision(True, project, "You have allowed it for this request.")
    if not raised:
        return Decision(False, project, _why(task.project_id, project), may_ask=True)
    why = why_with_seniors(db, top_of(db, task))
    if project is not DataClass.PUBLIC:
        why = f"{why} {_why(task.project_id, project)}"
    return Decision(False, DataClass.CONFIDENTIAL, why, may_ask=True)


def may_get_words(project_id: str | None, words: str, trust: Trust) -> Decision:
    """The same for words that belong to no task yet, such as a request that was just typed."""
    project = class_of_project(project_id)
    if _compare(project, trust) and not (trust is Trust.FREE and sounds_private(words)):
        return Decision(True, project)
    raised = _compare(project, trust)
    return Decision(
        False,
        DataClass.CONFIDENTIAL if raised else project,
        WHY if raised else _why(project_id, project),
        may_ask=project in {DataClass.PUBLIC, DataClass.INTERNAL},
    )


def note_refusal(
    db: Session, task_id: str | None, receiver: str, decision: Decision,
    *, project_id: str | None = None,
) -> None:  # fmt: skip
    """Keep that somebody did not get it. Once for each request, receiver and class."""
    task = db.get(Task, task_id) if task_id else None
    about = top_of(db, task).id if task is not None else project_id or NO_PROJECT
    facts = {"receiver": receiver, "class": decision.data_class.value, "why": decision.why[:200]}
    rows = db.query(AuditLog.metadata_json).filter_by(action=REFUSED, resource_id=about).all()
    if any((row[0] or {}) == facts for row in rows):
        return
    db.add(
        AuditLog(
            actor_type="system", actor_id="data_policy", action=REFUSED, resource_id=about,
            resource_type="task" if task is not None else "project", result="refused",
            metadata_json=facts,
        )
    )  # fmt: skip
    db.commit()
