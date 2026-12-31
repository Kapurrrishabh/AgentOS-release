"""Which kind of computer this is, and what things are called there.

AgentOS began on the Mac. On Windows it runs in WSL 2, the Linux that Microsoft ships with Windows,
so there are two systems to know and not three. A sentence for a person is written as it is said on
a Mac, and ``as_said_here`` says it for the computer in front of them.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

MAC = sys.platform == "darwin"


def _in_wsl() -> bool:
    try:
        with open("/proc/sys/kernel/osrelease", encoding="ascii", errors="replace") as file:
            return "microsoft" in file.read().casefold()
    except OSError:
        return False


# Linux inside of Windows.
WSL = not MAC and _in_wsl()

# Longer words first: they contain the shorter ones.
_ELSEWHERE = (
    ("the sandbox of macOS", "the sandbox"),
    ("start servers on this Mac and reach them", "start servers and reach them"),
    ("servers on this Mac", "servers that it starts itself"),
    ("the Keychain of macOS", "the key store"),
    ("Secure OS Keychain", "Secure key store"),
    ("Secure Keychain", "Secure key store"),
    ("macOS Keychain", "the key store"),
    ("OS Keychain", "the key store"),
    ("In Keychain", "In key store"),
    ("Keychain", "key store"),
    ("macOS", "Linux"),
    ("this Mac", "this computer"),
    ("a Mac", "a computer"),
)
_words = () if MAC else _ELSEWHERE


def as_said_here(text: str) -> str:
    """A sentence written for the Mac, as it is said on this computer."""
    for on_a_mac, elsewhere in _words:
        text = text.replace(on_a_mac, elsewhere)
    return text


def windows_disks() -> Iterator[Path]:
    """Where drives of Windows are. Not from PATH, which anybody can change."""
    with suppress(OSError), open("/proc/mounts", encoding="utf-8", errors="replace") as file:
        for line in file:
            where, place, kind = line.split(" ")[:3]
            if kind in {"9p", "drvfs", "virtiofs"} and re.match(r"(?i)^(?:[a-z]:|drvfs)", where):
                yield Path(place.replace("\\040", " "))


def seen_from_windows(place: Path) -> str:
    """Where this is for the programs of Windows, such as its Explorer."""
    if not WSL:
        return str(place)
    for disk in windows_disks():
        if len(disk.name) == 1 and place.is_relative_to(disk):
            return f"{disk.name.upper()}:\\" + "\\".join(place.relative_to(disk).parts)
    if not (linux := os.environ.get("WSL_DISTRO_NAME")):
        return str(place)
    return f"\\\\wsl.localhost\\{linux}" + str(place).replace("/", "\\")


def _real(folder: str) -> Path:
    with suppress(OSError, RuntimeError):
        return Path(folder).resolve()
    return Path(folder)


def without_windows(folders: str) -> str:
    """The places for programs without those of Windows, which WSL adds by itself.

    A ``node`` or ``codex`` of Windows would run outside of Linux, and so outside of the closed
    rooms, and it knows no path of Linux.
    """
    disks = list(windows_disks())
    kept = [
        folder
        for folder in folders.split(":")
        if folder
        and not any(
            place.is_relative_to(disk) for disk in disks for place in (Path(folder), _real(folder))
        )
    ]
    return ":".join(kept)


def in_linux(line: str) -> str:
    """A line for the shell of Linux. In WSL the person may have PowerShell in front of them."""
    if not WSL:
        return line
    name = os.environ.get("WSL_DISTRO_NAME") or "Ubuntu-24.04"
    return f"{line} (in Ubuntu, which you open with: wsl -d {name})"


# The Python of Debian and Ubuntu lets nobody install a package with ``pip``. Not into ``.venv`` of
# the project either: on a disk of Windows that is often the one of Windows, and would break.
GET_PYTEST = (
    "python3 -m pip install pytest" if MAC else in_linux("sudo apt install python3-pytest")
)
# In WSL for this project only: there Git for Windows and Git in Ubuntu read the same settings, and
# both lines work in PowerShell as well.
SAY_WHO_YOU_ARE = (
    "Type both lines in the folder of the project:\n"
    '  git config user.name "Your Name"\n'
    '  git config user.email "you@example.com"'
    if WSL
    else "Run: git config --global user.name 'Your Name' && "
    "git config --global user.email 'you@example.com'"
)
