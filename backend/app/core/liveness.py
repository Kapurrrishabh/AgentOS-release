"""Tell whether the AgentOS process that started some work is still running."""

from __future__ import annotations

import os
import subprocess
from contextlib import suppress

from app.here import MAC

_MINE: dict[int, str] = {}  # Of this process. It never changes, and is needed often.


def ask_ps(pid: int, *fields: str) -> str | None:
    """What ``ps`` says about a process: nothing if it is gone, ``None`` if it did not answer."""
    if not MAC:
        return _ask_linux(pid, *fields)
    wanted = [word for field in fields for word in ("-o", field)]
    try:
        proc = subprocess.run(
            ["/bin/ps", *wanted, "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
            env={"LC_ALL": "C", "TZ": "UTC"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode < 0:
        return None  # It was ended itself, for example by Ctrl+C.
    return " ".join(proc.stdout.split()) if proc.returncode == 0 else ""


def _ask_linux(pid: int, *fields: str) -> str | None:
    """The same from Linux itself.

    ``ps`` works out there when a process began from the clock, and that is set right again and
    again, in WSL after each sleep of Windows. The same process then seemed to be another one. What
    Linux counts since it was started never changes, and its number tells one start from the next.
    """
    try:
        with open(f"/proc/{pid}/stat", "rb") as file:
            # The name of the program stands in brackets and can hold anything, also brackets.
            told = file.read().rpartition(b")")[2].split()
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as file:
            since = file.read().strip()
        owner = os.stat(f"/proc/{pid}").st_uid if "uid=" in fields else 0
    except (FileNotFoundError, ProcessLookupError):
        return ""
    except OSError:
        return None
    if len(told) < 20:
        return None
    state, parent, group, begun = (told[at].decode("ascii", "replace") for at in (0, 1, 2, 19))
    known = {
        "lstart=": f"{since}-{begun}", "ppid=": parent, "pgid=": group, "uid=": str(owner),
        "stat=": state,
    }  # fmt: skip
    return " ".join(known[field] for field in fields)


def name_of(pid: int) -> str:
    """The name of a program on Linux, as far as it is known."""
    with suppress(OSError), open(f"/proc/{pid}/comm", encoding="utf-8", errors="replace") as file:
        return file.read().strip()
    return ""


def process_token(pid: int | None = None) -> str | None:
    """Return ``"<pid>@<start time>"`` for a live process, or ``None`` if it is gone.

    The start time is included because the system reuses process IDs.
    """
    target = os.getpid() if pid is None else pid
    if target in _MINE:
        return _MINE[target]
    if target <= 0:
        return None
    started = ask_ps(target, "lstart=")
    token = f"{target}@{started}" if started else None
    if token is not None and target == os.getpid():
        _MINE[target] = token
    return token


def is_owner_alive(token: object) -> bool:
    """Return True only if the exact process that wrote ``token`` still runs."""
    if not isinstance(token, str) or "@" not in token:
        return False
    pid_text = token.split("@", 1)[0]
    if not pid_text.isdigit():
        return False
    now = process_token(int(pid_text))
    # Without an answer nobody knows which process it is. Then it counts as the one.
    return now == token if now is not None else _exists(int(pid_text))


def _exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True  # It runs as somebody else.
    return True
