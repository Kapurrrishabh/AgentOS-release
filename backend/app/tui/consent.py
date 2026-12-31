"""One yes of a person, for the commands that change something outside a task."""

from __future__ import annotations

import sys

from app.security.person_only import inside_an_agent
from app.tui.prompt import TerminalPromptDriver


class NobodyToAskError(RuntimeError):
    """No person can answer here, so the answer is no."""


def person_says_yes(question: str, *, yes: bool = False, what: str = "do") -> bool:
    """Ask at the terminal. ``yes`` is a ``--yes`` that was typed with the command.

    ``what`` completes "Add --yes to ... it".
    """
    if inside_an_agent():  # A hurdle and no wall: an agent with a shell has ``git``.
        raise NobodyToAskError("Only a person can do this, not an agent.")
    if yes:
        return True
    driver = TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout)
    if not driver.is_interactive():
        raise NobodyToAskError(
            f"Nobody can confirm this without a terminal. Add --yes to {what} it."
        )
    return driver.confirm_ask(question)
