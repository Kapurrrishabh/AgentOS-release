"""Coding agents in process groups of their own, which still end together with this window.

In a group of its own, an agent can be ended with everything it has started. But when a terminal
closes, macOS tells only the group of AgentOS. So the signal is passed on.
"""

from __future__ import annotations

import os
import signal
import threading
from contextlib import suppress
from types import FrameType

_ENDS_A_WINDOW = (signal.SIGHUP, signal.SIGTERM, signal.SIGQUIT)
_groups: set[int] = set()


def begun(pid: int) -> None:
    """Remember a program that was started with ``start_new_session=True``."""
    _groups.add(pid)
    if threading.current_thread() is not threading.main_thread():
        return  # Only the main thread may set what a signal does.
    for number in _ENDS_A_WINDOW:
        if signal.getsignal(number) is signal.SIG_DFL:
            signal.signal(number, _pass_on)


def over(pid: int) -> None:
    _groups.discard(pid)
    if _groups or threading.current_thread() is not threading.main_thread():
        return
    for number in _ENDS_A_WINDOW:
        if signal.getsignal(number) is _pass_on:
            signal.signal(number, signal.SIG_DFL)


def send(pid: int, number: int) -> bool:
    """Send a signal to the whole group that ``pid`` leads. ``False`` if nobody is left in it."""
    try:
        os.killpg(pid, number)
    except (ProcessLookupError, PermissionError):  # The second one if all have ended just now.
        return False
    return True


def _pass_on(number: int, _frame: FrameType | None) -> None:
    for pid in tuple(_groups):
        send(pid, number)
    signal.signal(number, signal.SIG_DFL)
    with suppress(ProcessLookupError):
        os.kill(os.getpid(), number)  # And then what the signal does by itself.
