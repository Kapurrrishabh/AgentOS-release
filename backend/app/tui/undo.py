"""What stands behind ``/undo`` and ``agentos integration undo``: show it, ask, and do it."""

from __future__ import annotations

import re
from collections.abc import Callable

from rich.console import Console
from sqlalchemy.orm import Session

from app.core.dependents import step_name
from app.database.models import IntegrationProposal, Project, Task
from app.tui.consent import person_says_yes
from app.tui.render import print_change
from app.workspaces.undo import ChangeUndo, UndoError, merged_on

SHOWN_LINES = 40
Say = Callable[[str], None]
_WISH = re.compile(
    r"undo(?:\s+(?:it|that|this|(?:the |my )?(?:last )?(?:change|merge)))?|"
    r"take\s+(?:it|that|this|the (?:last )?change)\s+back",
    re.I,
)


def wants_undo(line: str) -> bool:
    """Whether a line says no more than that the last change should go."""
    return _WISH.fullmatch(line.strip(" .!")) is not None


def undo_change(
    db: Session,
    project: Project,
    proposal: IntegrationProposal | None,
    *,
    console: Console,
    say: Say,
    actor: str,
    again: str,
    yes: bool = False,
    allow_protected: bool = False,
) -> bool:
    """Take a merged change back after a yes, or bring one back. Returns whether it was done.

    ``again`` is the command that does the opposite, with ``{id}`` for the change.
    """
    undo = ChangeUndo(db)
    if proposal is None and (proposal := undo.newest(project)) is None:
        raise UndoError("No merged change of AgentOS is in this project, so nothing can go back.")
    plan = undo.plan(project, proposal)
    task = db.get(Task, proposal.task_id)
    what = f"{proposal.id[:8]} ({step_name(task)})" if task is not None else proposal.id[:8]
    when = f", merged {when}" if (when := merged_on(proposal)) else ""
    if plan.back:
        say(f"Change {what}{when}, was taken back. This would bring it back:")
    else:
        say(f"Change {what}{when}. Taking it back would change this:")
    print_change(console, plan.diff, limit=SHOWN_LINES)
    if plan.stays and not plan.back:
        say(f"These results stay in your folder, because Git does not know them: "
            f"{', '.join(plan.stays[:5])}")  # fmt: skip
    verb = "Bring it back" if plan.back else "Take it back"
    # The question names the branch, so a yes to it is also the consent a protected one needs.
    answer = person_says_yes(
        f"{verb} in {plan.branch} with a new commit? Nothing is pushed, and you can undo this too.",
        yes=yes,
        what="undo",
    )
    if not answer:
        say("Nothing was changed.")
        return False
    commit = undo.carry_out(
        project, plan, actor=actor, allow_protected=allow_protected or not yes
    )
    say(
        f"{'Brought back' if plan.back else 'Taken back'} in {plan.branch} as {commit[:12]}. "
        f"Nothing was pushed. To {'take it back again' if plan.back else 'bring it back'}: "
        + again.format(id=proposal.id[:8])
    )
    return True
