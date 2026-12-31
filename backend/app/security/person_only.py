"""What only a person may decide, whatever a process says and whatever options it gives.

AgentOS marks every process that it starts for an agent or for a check, and what that process
starts gets the mark as well. There, nobody approves or merges a change, lets agents do more,
allows a model, or restores or deletes something. A command that was started without the mark is
known by the processes above it. It is a hurdle and no wall: a program with a shell of its own can
begin one that has nothing above it any more. The walls are the file scope, the copy of the
project and the questions to the person.
"""

from __future__ import annotations

import ctypes
import os
from functools import cache

from app.core.liveness import ask_ps
from app.here import MAC
from app.security.env_policy import INSIDE_AN_AGENT

ONLY_A_PERSON = "ONLY_A_PERSON"
_MOST_ABOVE = 64


class OnlyAPersonError(PermissionError):
    """An agent or a check asked for something that only a person may decide."""

    reason_code = ONLY_A_PERSON


def inside_an_agent() -> bool:
    """Whether AgentOS started this process, or one above it, for an agent or a check."""
    return bool(os.environ.get(INSIDE_AN_AGENT)) or _marked_above()


@cache
def _marked_above() -> bool:
    """Whether a process above this one has the mark, or is AgentOS itself.

    ``env -u`` takes the mark from a command, but not from the agent that gave it. macOS hides the
    environment of its own programs, such as ``make``. Then AgentOS above them says enough: it
    starts nothing in which a person types.
    """
    pid = os.getppid()
    for _ in range(_MOST_ABOVE):
        if pid <= 1:
            break
        words = _started_with(pid)
        if any(word.startswith(f"{INSIDE_AN_AGENT}=".encode()) for word in words):
            return True
        # The program, its first word, and the script: ``python3 /somewhere/bin/agentos``.
        if b"python" in words[0].lower() and os.path.basename(b"".join(words[2:3])) == b"agentos":
            return True
        pid = _parent_of(pid)
    return False


def _started_with(pid: int) -> list[bytes]:
    """The program of a process, its words and its environment, as far as the system shows them."""
    if not MAC:
        return _started_on_linux(pid)
    system, name = ctypes.CDLL(None), (ctypes.c_int * 3)(1, 49, pid)  # KERN_PROCARGS2
    size = ctypes.c_size_t(0)
    if system.sysctl(name, 3, None, ctypes.byref(size), None, 0):
        return [b""]
    raw = ctypes.create_string_buffer(size.value)
    if system.sysctl(name, 3, raw, ctypes.byref(size), None, 0):
        return [b""]
    # The number of words comes first.
    return [word for word in raw.raw[4 : size.value].split(b"\0") if word] or [b""]


def _started_on_linux(pid: int) -> list[bytes]:
    words = []
    for name in ("cmdline", "environ"):
        try:
            with open(f"/proc/{pid}/{name}", "rb") as file:
                words += [word for word in file.read().split(b"\0") if word]
        except OSError:
            continue  # It belongs to somebody else, or it has ended.
    # A Mac names the program first, and then its words. The first word is the program here.
    return words[:1] + words if words else [b""]


def _parent_of(pid: int) -> int:
    if not MAC:
        said = ask_ps(pid, "ppid=") or ""
        return int(said) if said.isdigit() else 0
    about = (ctypes.c_uint32 * 16)()
    size = ctypes.sizeof(about)
    # PROC_PIDT_SHORTBSDINFO also tells about the processes of others, such as ``login``.
    told = ctypes.CDLL(None).proc_pidinfo(pid, 13, ctypes.c_uint64(0), about, size)
    return about[1] if told == size else 0


def only_a_person(what: str) -> None:
    """Refuse ``what``, such as "approve a change", in a process of an agent or a check."""
    if inside_an_agent():
        raise OnlyAPersonError(
            f"Only a person can {what}. An agent or a check started this command, so nothing "
            "was done. Give the command yourself, in a terminal of your own."
        )
