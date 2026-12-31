"""The question about a finished plan: begin with it, change it in words, or stop."""

from __future__ import annotations

import json
import os
import re
import select
import sys
import termios
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TextIO

from app.config import get_settings
from app.core.alone import BusyError
from app.security.display import rows
from app.services.coding_run_service import plain_step_name
from app.services.plan_changes import PlanInUseError, accept_plan, change_plan
from app.tui.menu import Choice, choose, each_key_at_once, forget_typed_keys, put_back
from app.tui.prompt import TerminalPromptDriver
from app.workforce.permissions import PermissionMode

if TYPE_CHECKING:
    from app.database.models import Task

Decision = Literal["begin", "again", "stop"]
AT_ONCE = "at once"
ASK = "ask"
_LARGEST = 256 * 1024  # Bytes of a settings file. A larger one is something else.
# A terminal answers "where is the cursor?" like a key that nobody has pressed.
_CURSOR = re.compile(rb"\x1b\[\d+;\d+R")
CHANGES_IT = "/replan <what should be different> changes the plan"


def plan_setting(root: Path) -> tuple[str | None, str | None]:
    """What ``"plan"`` says in the project's .agentos.json, and what is wrong with it."""
    path = root / ".agentos.json"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > _LARGEST:
            return None, None
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None  # Whoever runs the checks says that the file cannot be read.
    said = found.get("plan") if isinstance(found, dict) else None
    if said is None:
        return None, None
    word = re.sub(r"[\s_-]+", " ", str(said)).strip().lower()
    if word in {AT_ONCE, ASK}:
        return word, None
    return None, f'"plan" in .agentos.json can be "{ASK}" or "{AT_ONCE}". It is left out for now.'


def count_down(seconds: int, width: int, *, out: TextIO | None = None) -> bool:
    """Show the seconds that are left. False as soon as somebody presses a key."""
    out = out or sys.stdout
    keyboard = sys.stdin.fileno()
    forget_typed_keys()
    try:
        before = each_key_at_once(keyboard)
    except termios.error:
        return False  # On Linux a window that is gone cannot even be asked.
    room = max(10, width - 1)
    try:
        for left in range(seconds, 0, -1):
            text = f"Goes on with this plan in {left} s. Any key stops that."
            out.write("\r" + rows(text, room)[0].ljust(min(room, len(text) + 1)))
            out.flush()
            if select.select([keyboard], [], [], 1.0)[0]:
                typed = os.read(keyboard, 1024)
                if not typed or _CURSOR.sub(b"", typed):
                    return False  # Nothing at all means that the window is gone.
        return True
    finally:
        put_back(keyboard, before)
        out.write("\r" + " " * room + "\r")
        out.flush()


class PlanDecision:
    """Part of ``AgentOSTerminal``."""

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

    def _about_the_plan(self, plan: Task) -> Decision:
        """Let the person decide about ``plan``, which is on the screen already."""
        settings = get_settings()
        if not settings.plan_question or not TerminalPromptDriver().can_show_menu():
            accept_plan(self.db, plan, "setting")
            return "begin"
        wanted, wrong = plan_setting(self.project_root)
        if wrong:
            self._say(wrong, style="yellow")
        # A file of the project may only shorten the wait where edits need no yes anyway.
        by_itself = self.orchestrator.permission_guard.mode is PermissionMode.AUTO_EDIT
        if by_itself and wanted != ASK:
            seconds = 0 if wanted == AT_ONCE else settings.plan_countdown_seconds
            try:
                goes_on = seconds == 0 or count_down(seconds, self.console.width)
            except KeyboardInterrupt:
                return self._stop_at_the_plan()
            if goes_on:
                accept_plan(self.db, plan, "setting" if seconds == 0 else "time")
                self._say("Goes on with this plan.", style="dim")
                return "begin"
        while True:
            answer = choose(
                "Should the work begin with this plan?",
                [
                    Choice("begin", "Yes, begin"),
                    Choice("change", "Say what should be different", "one more turn of a senior"),
                    Choice("stop", "Stop here", "/run goes on later"),
                ],
            )
            if answer == "begin":
                accept_plan(self.db, plan, "person")
                return "begin"
            if answer != "change":
                return self._stop_at_the_plan()
            words = TerminalPromptDriver().ask_line("What should be different? ")
            if words is not None:
                return "again" if self._plan_again(plan, words) else "stop"

    def _stop_at_the_plan(self) -> Decision:
        self._say(f"Stopped. Nothing was changed. /run begins with this plan, and {CHANGES_IT}.")
        return "stop"

    def _say_left_out(self, steps: list[Task]) -> None:
        for step in steps:
            self._say(f"Left out: {plain_step_name(step)}.")

    def _plan_again(self, plan: Task, words: str) -> bool:
        """Send the plan back to the one who plans, with what the person said."""
        words = self._without_keys(words)
        try:
            left_out = change_plan(self.db, plan, words)
        except (PlanInUseError, BusyError) as exc:
            self._error(f"The plan was not changed. {exc} See /status.")
            return False
        self._say_left_out(left_out)
        self._say("The plan is made again with that. It takes one more turn of a senior.")
        return True
