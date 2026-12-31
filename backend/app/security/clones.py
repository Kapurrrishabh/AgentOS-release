"""The same files again, for a program that nobody trusts, and gone when it has ended."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import uuid
from contextlib import suppress
from pathlib import Path
from typing import ClassVar

from app.here import MAC

_NAME = "agentos-check-"


def _place() -> Path:
    """The temporary folder of the person, whose names are short and have no spaces.

    On some Linux it lies in memory, and a project can be larger than that.
    """
    usual = Path(tempfile.gettempdir()).resolve()
    on_disk = Path("/var/tmp")  # noqa: S108
    return on_disk if not MAC and usual == Path("/tmp") and on_disk.is_dir() else usual  # noqa: S108


def clone_to(source: Path, target: Path) -> bool:
    """The same files again. On the disk of a Mac that takes no room and hardly any time.

    Returns whether it could be cloned. On another kind of disk every file is copied.
    """
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # On Linux only some kinds of disks can clone. ``always`` fails on the others.
    clone = ["-cR"] if MAC else ["-a", "--reflink=always"]
    done = subprocess.run(  # noqa: S603 - fixed program, no shell, both are folders of AgentOS
        ["/bin/cp", *clone, str(source), str(target)], capture_output=True, check=False
    )
    if done.returncode != 0:
        sweep(target)
        shutil.copytree(source, target, symlinks=True)
    return done.returncode == 0


def sweep(clone: Path) -> None:
    """Remove a clone, also if a program took away the rights to do so."""
    if clone.is_symlink() or not clone.is_dir():
        clone.unlink(missing_ok=True)
        return
    # First, or nothing in a closed folder is reached. ``chmod`` of Linux follows no link in there.
    opened = ["/bin/chmod", "-RP" if MAC else "-R", "u+rwx"]
    # On a Mac a file can also be locked with a flag. On Linux only an administrator can do that.
    for fixed in (opened, ["/usr/bin/chflags", "-RP", "nouchg"], opened) if MAC else (opened,):
        subprocess.run(  # noqa: S603 - fixed programs, no shell, a folder of AgentOS
            [*fixed, str(clone)], capture_output=True, check=False
        )
    for path, folders, _files in os.walk(clone):
        for name in folders:
            place = Path(path) / name
            if not place.is_symlink():
                with suppress(OSError):
                    place.chmod(0o700)
    shutil.rmtree(clone, ignore_errors=True)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class ThrownAway:
    """Clones for one row of checks. Each folder is cloned once, when a check first needs it."""

    _in_use: ClassVar[set[Path]] = set()

    def __init__(self) -> None:
        self._made: dict[Path, Path] = {}
        self.slow = False  # The disk could not clone.

    def __enter__(self) -> ThrownAway:
        return self

    def of(self, folder: Path) -> Path:
        if folder not in self._made:
            self._take_away_old()
            home = Path(tempfile.mkdtemp(prefix=f"{_NAME}{os.getpid()}-", dir=_place())).resolve()
            self._in_use.add(home)
            self._made[folder] = clone = home / f"{uuid.uuid4().hex[:8]}" / folder.name
            self.slow = not clone_to(folder, clone)
        return self._made[folder]

    def __exit__(self, *_exc: object) -> None:
        for clone in self._made.values():
            sweep(clone.parent.parent)
            self._in_use.discard(clone.parent.parent)
        self._made.clear()

    @classmethod
    def _take_away_old(cls) -> None:
        """What a window left that was killed, or a program that went on writing after its check."""
        for folder in _place().glob(f"{_NAME}*"):
            pid = folder.name.removeprefix(_NAME).partition("-")[0]
            mine = pid == str(os.getpid())
            if pid.isdigit() and folder not in cls._in_use and (mine or not _alive(int(pid))):
                sweep(folder)
