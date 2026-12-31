"""What a person types while an agent works. It is shown, it is kept, and it answers no question."""

from __future__ import annotations

import codecs
import os
import re
import select
import sys
import termios
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy.exc import SQLAlchemyError

from app.core.alone import BusyError
from app.database.session import create_session_factory
from app.services.message_service import MessageService
from app.services.plan_changes import add_to_request
from app.services.private_files import PrivateFiles
from app.tui import menu
from app.tui.prompt import PromptResult

if TYPE_CHECKING:
    from app.database.models import Task

# An arrow key, or the answer of the terminal to "where is the cursor?".
_KEYS = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|O.)")
_PASTED = 0.05  # Seconds. Lines that come faster than anybody types belong together.
_QUIET = 0.2


@dataclass
class TypedLines:
    """For the whole session of a terminal: the next requests, and a line that has no Enter yet."""

    following: list[str] = field(default_factory=list)
    begun: str = ""

    def for_the_box(self) -> str:
        """Text without an Enter goes back into the input box, where it can be finished."""
        text, self.begun = self.begun, ""
        return text

    def stopped(self) -> None:
        """The person stopped the work. What was to follow is offered again, and not started."""
        self.begun = "\n".join([*self.following, *filter(None, [self.begun])])
        self.following = []


class KeyReader:
    """Reads the keyboard while a picture is drawn. Ctrl+C stays with the one who stops the run."""

    def __init__(self, lines: TypedLines, on_line: Callable[[str], None]) -> None:
        self._lines = lines
        self._on_line = on_line
        self._thread: threading.Thread | None = None
        self._over = threading.Event()
        self._before: list[Any] = []
        self._keyboard = self._wake = -1

    @property
    def begun(self) -> str:
        return self._lines.begun

    def start(self) -> None:
        if self._thread is not None:
            return
        try:
            self._keyboard = sys.stdin.fileno()
            if not os.isatty(self._keyboard):
                return  # No keyboard, so nobody types.
            self._before = menu.each_key_at_once(self._keyboard)
        except (OSError, ValueError, termios.error):
            return
        woken, self._wake = os.pipe()
        self._over = threading.Event()
        self._thread = threading.Thread(
            target=self._read, args=(woken, self._over), name="typed-ahead", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Give the keyboard back, before a question needs it."""
        if self._thread is None:
            return
        thread, self._thread = self._thread, None
        self._over.set()  # Also for one that is busy: it must not take a key from a question.
        try:
            os.close(self._wake)  # This wakes it up.
            thread.join(timeout=2.0)
        finally:
            menu.put_back(self._keyboard, self._before)

    def _read(self, woken: int, over: threading.Event) -> None:
        try:
            self._read_until(woken, over)
        finally:
            os.close(woken)

    def _read_until(self, woken: int, over: threading.Event) -> None:
        from prompt_toolkit.input.vt100_parser import Vt100Parser

        ended: list[bool] = []

        def key(press: Any) -> None:
            name, text = str(getattr(press.key, "value", press.key)), press.data
            if name in {"c-m", "c-j"}:
                self._lines.begun += "\n"
                ended.append(True)
            elif name == "c-h":
                self._lines.begun = self._lines.begun[:-1]
            elif name == "c-u":
                self._lines.begun = ""
            elif name == "<bracketed-paste>":
                self._lines.begun += text.replace("\r\n", "\n").replace("\r", "\n")
            elif len(name) == 1 and name.isprintable():
                self._lines.begun += text

        parser = Vt100Parser(key)
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        while True:
            ready, _, _ = select.select(
                [self._keyboard, woken], [], [], _PASTED if ended else _QUIET
            )
            if self._keyboard in ready and not over.is_set():
                try:
                    data = os.read(self._keyboard, 4096)
                except OSError:
                    return
                if not data:
                    return  # The window is gone.
                parser.feed(decoder.decode(data))
            elif not ready:
                parser.flush()  # A lone Esc must not swallow the next letter.
            if ended and (self._keyboard not in ready or over.is_set()):
                # Nothing came after the Enter. What stands behind it has an Enter still to come.
                whole, _, self._lines.begun = self._lines.begun.rpartition("\n")
                ended.clear()
                if whole.strip():
                    self._on_line(whole.strip())
            if over.is_set():
                return


# Typed out of impatience, or as an answer to a question that has not been asked.
NOT_A_REQUEST = frozenset(
    "y n yes no ok okay q quit exit help continue next go run stop cancel thanks".split()
)


def _says_something(text: str) -> bool:
    return any(
        len(line) > 2 and line.lower().rstrip(".!?") not in NOT_A_REQUEST
        for line in map(str.strip, text.splitlines())
    )


def _short(text: str) -> str:
    text = " ".join(text.split())
    return f"{text[:60]}…" if len(text) > 60 else text


class TypingAhead:
    """Part of ``AgentOSTerminal``: where typed lines go, and that the person hears of it."""

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

    def _listen_from_now_on(self) -> None:
        self._typed = TypedLines()
        menu.left_over = self._keep_left_over

    def _keep_left_over(self, text: str) -> None:
        """Typed during a check, where no picture shows it. It waits in the input box."""
        text = _KEYS.sub("", text)
        if self._typed is not None and _says_something(text):
            before = f"{self._typed.begun}\n" if self._typed.begun else ""
            self._typed.begun = before + text.replace("\r", "\n").strip()

    def _keys_for(self, task: Task | None = None, agent: str = "") -> KeyReader | None:
        """A reader for one picture. ``task`` is the step whose agent can be told something."""
        if self._typed is None:
            return None
        key = task.id if task is not None else None
        return KeyReader(self._typed, lambda text: self._keep_typed(text, key, agent))

    def _keep_typed(self, text: str, task_id: str | None, agent: str) -> None:
        """Called beside the run, so it must not touch the database session of the terminal."""
        text = self._without_keys(text)
        short = _short(text)
        if not _says_something(text):
            self._say(f'"{short}" is no request, so it was not kept. Ctrl+C stops the work.',
                      style="dim")  # fmt: skip
        elif not text.startswith("/") and task_id is not None and self._was_told(task_id, text):
            self._say(f'Kept for {agent}, which gets it after its answer: "{short}"')
        else:
            self._typed.following.append(text)
            self._say(f'Kept. It comes next, when this is done: "{short}"')

    def _was_told(self, task_id: str, text: str) -> bool:
        try:
            with create_session_factory(self.db.get_bind())() as session:
                return MessageService(session).tell(task_id, text) is not None
        except (SQLAlchemyError, ValueError, OSError):
            return False  # Then it becomes the next request, which needs no database.

    def _what_nobody_heard(self, task: Task) -> None:
        """The step has ended before its agent could take in what the person wrote."""
        said = MessageService(self.db).take_back(task.id) if self._typed is not None else []
        if said and task.status not in {"COMPLETED", "VERIFYING"}:
            try:
                self._say_left_out(add_to_request(self.db, task, "; ".join(said)))
            except BusyError:
                self._typed.following += said
                self._typed_stopped()
                return
            self._say("What you wrote belongs to this request now. Whoever goes on with it knows.")
            return
        private = PrivateFiles.of(self.db, task, self.project_root) if said else None
        for text in said:
            # Not only what a model was to get and did not: often nobody has looked at it yet.
            if text in self._held_back or (private and private.in_remark(text) is not None):
                # Sent on by itself, a free model would get after all what had just been held back.
                self._keep_left_over(text)
                self._say(f'"{_short(text)}" is held back, because it may tell of something '
                          "private. It stands in the input box. As a request of its own, a hosted "
                          "free model may get it: to rule that out, name a senior or use "
                          "/strategy senior.", style="yellow")  # fmt: skip
                continue
            self._typed.following.append(text)
            self._say("The step was done before it could hear you. A request of its own: "
                      f'"{_short(text)}"')  # fmt: skip

    def _typed_before(self) -> PromptResult | None:
        """The next request, if it was typed while the one before was at work."""
        if self._typed is None or not self._typed.following:
            return None
        text = self._typed.following.pop(0)
        self._say(f"> {text}", style="bold")
        return PromptResult(text=text, backend="typed_ahead")

    def _typed_begun(self) -> str:
        return self._typed.for_the_box() if self._typed is not None else ""

    def _typed_stopped(self) -> None:
        """The work did not end well, so nothing else begins without another Enter."""
        if self._typed is not None and self._typed.following:
            self._typed.stopped()
            self._say("What you typed meanwhile stands in the input box.", style="dim")

    _typed: TypedLines | None = None
