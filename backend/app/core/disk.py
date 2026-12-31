"""How much room is left on the disk, before something is begun that needs it.

Each step makes a copy of the project, and an upgrade or a restore copies the whole database. A
disk that is full in the middle of that leaves half-written files behind.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from app.here import MAC

LOW_MB = 2048.0  # Below this the person is told.
LEAST_MB = 500.0  # Below this nothing is begun.
FREE_SOME = (
    "Empty the Trash or delete large files that you do not need."
    if MAC
    else "Delete large files that you do not need."
)


def free_disk_mb(folder: Path) -> float | None:
    """The room where ``folder`` is, or will be. ``None`` if the system does not say."""
    for place in (folder, *folder.parents):
        try:
            return shutil.disk_usage(place).free / 1024**2
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return None


def tightest(*folders: Path) -> tuple[float, Path] | None:
    """The least room of all these places, which can be on several disks."""
    found = [(free, place) for place in folders if (free := free_disk_mb(place)) is not None]
    return min(found, key=lambda item: item[0]) if found else None


def in_words(megabytes: float) -> str:
    return f"{megabytes / 1024:.1f} GB" if megabytes >= 1024 else f"{megabytes:.0f} MB"


def room_to_begin(*folders: Path) -> tuple[bool, str]:
    """Whether a run may begin, and what the person should know about the disk, if anything."""
    found = tightest(*folders)
    if found is None or found[0] >= LOW_MB:
        return True, ""
    free = in_words(found[0])
    if found[0] < LEAST_MB:
        needs = f"AgentOS needs at least {in_words(LEAST_MB)}"
        return False, f"Only {free} of disk space is left, and {needs}. {FREE_SOME} Then try again."
    return True, (
        f"Only {free} of disk space is left. Every step needs some, and a full disk stops the "
        f"work in the middle. {FREE_SOME}"
    )
