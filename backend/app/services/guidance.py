"""What a model is told besides its task: rules of the project, skills and the person's profile.

One place for both kinds of readers, so that a free model and a senior get the same words. All of it
is text below the rules of AgentOS. Nothing here is read by the code that decides about
permissions, private files, checks or reviews.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.models import Project, Task
from app.observability.logger import log_event
from app.orchestration.contract import contract_of
from app.services import profiles, project_rules, skills
from app.services.private_files import PrivateFiles


class ForSenior(NamedTuple):
    text: str
    # Whether the agent may be started so that it reads AGENTS.md and the like by itself.
    may_read_own_rules: bool


def _not_available(task: Task, exc: Exception) -> None:
    """A step can be done without it. What is missing is logged, not hidden."""
    log_event(
        "guidance_not_available",
        level="WARNING",
        component="memory",
        fields={"task_id": task.id, "error": f"{type(exc).__name__}: {exc}"},
    )


def left_out(db: Session, task: Task) -> Callable[[str], bool]:
    """What the words of the person keep back, whatever was allowed before."""
    private = PrivateFiles.of(db, task)
    return lambda name: private.is_private(name) or project_rules.unwanted(name, private.words)


def for_senior(
    db: Session,
    project: Project,
    task: Task,
    agent: str,
    paths: Iterable[str],
    copy: Path,
    *,
    divides: bool = False,
) -> ForSenior:
    """The part of a senior's message about how to work. ``copy`` is the folder it works in.

    Only a plan that ``divides`` the work into parts can give a skill to one of them.
    """
    root = Path(project.root_path)
    try:
        found = project_rules.for_agent(
            agent, root, copy, project.id, paths, left_out(db, task)
        )
        how = (
            skills.for_planner(db, project, task)
            if divides
            else skills.for_senior(skills.for_step(db, project, task))
        )
        parts = [project_rules.for_senior(found), how, profiles.for_senior(task)]
    except (OSError, ValueError, SQLAlchemyError) as exc:
        _not_available(task, exc)
        return ForSenior("", False)  # Nobody knows what lies there, so it is not read either.
    return ForSenior("\n\n".join(part for part in parts if part), found.may_read_own)


def for_worker(
    db: Session,
    project: Project,
    task: Task,
    files: Iterable[str],
    budget: int,
    *,
    makes: bool,
    writes_only: Iterable[str] = (),
) -> dict[str, str]:
    """The fields for the packet of a free model that works for the step ``task``.

    ``budget`` is what its whole message may hold. A short job only gets the sections that fit.
    Skill and profile are for whoever makes the result (``makes``), not for a look-up on the way.
    ``writes_only`` are the files of one part, if the step is divided.
    """
    try:
        allowed, _waiting = project_rules.allowed_and_waiting(
            Path(project.root_path), project.id, files, left_out(db, task)
        )
        found = {
            "project_rules": project_rules.as_text(
                allowed, min(project_rules.MAX_ROOM, budget // 5)
            )
        }
        if makes or not contract_of(task).writes_files:
            used = skills.for_step(db, project, task, writes_only)
            found["skills"] = skills.as_text(used, min(skills.MAX_ROOM, budget // 4))
            found["profile"] = profiles.as_text(task, min(profiles.MAX_ROOM, budget // 12))
    except (OSError, ValueError, SQLAlchemyError) as exc:
        _not_available(task, exc)
        return {}
    return {name: text for name, text in found.items() if text}
