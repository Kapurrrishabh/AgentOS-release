"""The first steps in a folder: a history, checks that are there already, and what comes next."""

from __future__ import annotations

import shlex
from collections.abc import Callable
from pathlib import Path

from sqlalchemy.orm import Session

from app.database.models import Project
from app.here import as_said_here
from app.security.display import on_one_line
from app.services import known_checks
from app.services.history import can_start, start_history
from app.services.known_checks import SETTINGS, ChecksNotSavedError, Recognised
from app.services.open_checks import may_run_open
from app.services.project_service import (
    canonical_project_root,
    ensure_project,
    find_project,
    repository_problem,
)
from app.tui.consent import NobodyToAskError, person_says_yes
from app.workspaces.verification import (
    MAX_TIMEOUT_SECONDS,
    VerificationRunner,
    about_long_limits,
)

Say = Callable[[str], None]


class FirstStepsError(RuntimeError):
    """The folder is not ready. The message says what to do."""


def begin(db: Session, folder: Path, say: Say, *, yes: bool = False) -> Project:
    """Make a folder ready for AgentOS. Each change in it needs a yes."""
    if not folder.expanduser().is_dir():
        raise FirstStepsError(f"{folder} is not a folder. Create it first, or name another one.")
    root = canonical_project_root(folder)
    if root != folder.expanduser().resolve():
        say(f"This folder is a part of the project {root}, so AgentOS works there.")
    _history(root, say, yes=yes)
    if (problem := repository_problem(root)) is not None:
        raise FirstStepsError(problem)
    known = find_project(db, root)
    project = known or ensure_project(db, root)
    say(f"{project.name} is {'known already' if known else 'ready'}: {root}")
    if known_checks.has_settings(db, root):
        show_checks(db, root, say)
    else:
        try:
            offer_checks(db, project, say, yes=yes)
        except NobodyToAskError:
            say("They were not saved, because nobody can say yes here: agentos checks setup --yes")
        except ChecksNotSavedError as exc:
            say(str(exc))
    say('Next: open this folder and type `agentos`, or: agentos run "<what you want>"')
    return project


def _history(root: Path, say: Say, *, yes: bool) -> None:
    problem = repository_problem(root)
    new = not (root / ".git").exists() or "no commits" in (problem or "")
    if problem is None or not new:
        return
    if not can_start(root):
        raise FirstStepsError(
            f"{problem}\nAgentOS does not do that here by itself: this is no folder for one "
            "project, or it holds too much."
        )
    if not person_says_yes(
        as_said_here(
            f"{root} has no history yet. AgentOS needs one, so that you can see and undo every "
            "change. It stays on this Mac. Start one with Git now? It records the files as they "
            "are."
        ),
        yes=yes,
        what="start",
    ):
        raise FirstStepsError("Nothing was started and nothing was changed.")
    try:
        left_out = start_history(root)
    except ValueError as exc:
        raise FirstStepsError(str(exc)) from exc
    say("The history is started. Clips, pictures and large files are not copied into it.")
    if left_out:
        say(f"Also left out: {', '.join(left_out[:5])}")


# -- checks ------------------------------------------------------------------------------------


def show_checks(db: Session, root: Path, say: Say) -> bool:
    """The checks that the project has set up, with their time limits. False if not valid."""
    commands, sources, _digest, problem = VerificationRunner(db).discover_commands_with_digest(root)
    place = ", ".join(sources) or SETTINGS
    if problem is not None:
        say(
            f"The checks in {place} are not valid ({problem}). Give each one a command, and a "
            f"timeout_seconds from 1 to {MAX_TIMEOUT_SECONDS} if it needs one."
        )
        return False
    if not commands:
        say(f"No checks are set up in {place}.")
        return True
    say(f"Checks of this project, from {place}:")
    for item in commands:
        shown = item.command or shlex.join(item.argv or [])
        limit = f"(at most {item.timeout_seconds:,} seconds)"
        argv = item.argv or shlex.split(item.command or "")
        out = "  OUTSIDE of the sandbox" if may_run_open(db, None, root, argv) else ""
        say(on_one_line(f"  {item.check_type}: {shown}  {limit}{out}"))
    if notice := about_long_limits(commands):
        say(notice)
    return True


def say_what_was_found(found: Recognised, say: Say) -> None:
    if found.checks:
        say("AgentOS recognises these checks:")
        for check in found.checks:
            say(on_one_line(f"  {check.name}: {check.command}  ({check.why})"))
    for note in found.notes:
        say(on_one_line(note))


def offer_checks(db: Session, project: Project, say: Say, *, yes: bool = False) -> bool:
    """Propose the checks that this project has already. Saved only after a yes."""
    root = Path(project.root_path)
    found = known_checks.recognise(root)
    say_what_was_found(found, say)
    if not found.checks:
        say(
            "No tests or build that AgentOS can run by itself were found. You can name your own in "
            f"{SETTINGS}: "
            '{"verification": {"tests": "<command>"}}'
        )
        return False
    if not person_says_yes(
        f"Save them in {SETTINGS} and record only this file in Git? AgentOS then runs them on "
        "each new change, and asks you before a command runs.",
        yes=yes,
        what="save",
    ):
        say("Nothing was saved. You can do it later: agentos checks setup")
        return False
    known_checks.save(root, found.checks)
    say(f"Saved in {SETTINGS}. They count for changes that are made from now on.")
    return True
