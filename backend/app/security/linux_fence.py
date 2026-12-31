"""The sandbox on Linux: a program sees only the folders that it is given, and no network.

A Mac forbids what is not allowed. Here the program gets a small world of its own instead: the
system to read, its own folders to write, and nothing else is there at all. No other files, no
other programs, no internet, and a network in which only its own servers are. When the program
ends, all that it has started ends with it. ``bwrap`` (bubblewrap) makes that world; Flatpak locks
its apps in with the same program.

It differs from the Mac in one point. Linux cannot forbid a name that does not exist yet, such as
``.vscode`` in a copy. What is there already cannot be changed. What is new is taken away when the
program has ended: see ``nothing_planted``.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager, suppress
from functools import cache
from pathlib import Path

from app.here import MAC
from app.paths import resolve_app_paths
from app.security.file_policy import behind_links, sets_up_tools

BWRAP = "/usr/bin/bwrap"
_BEGINS = Path(__file__).with_name("fence_run.py")
# Nothing in here belongs to one person. ``/etc`` has files that only an administrator can read,
# and those stay closed in here as well.
_SYSTEM = ("/usr", "/etc", "/opt")
_OFTEN_LINKS = ("/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32")
# In here lies what others made. Their editors and agents do not obey a file in it.
_OF_OTHERS = frozenset({"node_modules", "site-packages", ".venv", "venv"})
_MOST_KEPT = 400
_TRIES = 10


def _nothing(_place: str) -> bool:
    return False


class CannotFenceError(OSError):
    """This program cannot be closed in as it has to be, so it does not start."""


@cache
def works() -> bool:
    """Whether a program can be closed in here. That is tried once, with one that does nothing.

    ``bwrap`` can be there and still not be allowed to do it: some systems forbid it to everybody
    but an administrator.
    """
    if MAC or not os.access(BWRAP, os.X_OK):
        return False
    try:
        done = subprocess.run(  # noqa: S603 - fixed programs, no shell
            fenced(["/usr/bin/true"], reads=[], writes=[]), capture_output=True, check=False,
            timeout=_TRIES, stdin=subprocess.DEVNULL, env={"PATH": "/usr/bin:/bin"},
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def fenced(
    argv: Sequence[str], *, reads: Iterable[Path], writes: Iterable[Path],
    keeps: Iterable[Path] = (),
) -> list[str]:  # fmt: skip
    """``argv`` in a world of its own. ``keeps`` lies in ``writes`` and can only be read."""
    words = [
        # Its own users, processes, network, messages and name. Without its parent it ends.
        "--unshare-all", "--die-with-parent", "--new-session", "--cap-drop", "ALL",
    ]  # fmt: skip
    for place in _SYSTEM:
        words += ["--ro-bind-try", place, place]
    for place in _OFTEN_LINKS:
        if os.path.islink(place):
            words += ["--symlink", os.readlink(place), place]
        elif os.path.isdir(place):
            words += ["--ro-bind", place, place]
    # An empty folder for whoever insists on it. It lies in memory and is gone afterwards.
    words += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]  # noqa: S108
    there = [Path(place) for place in (*_SYSTEM, *_OFTEN_LINKS)]
    for how, places in (("--ro-bind", reads), ("--bind", writes), ("--ro-bind", keeps)):
        for place in dict.fromkeys(places):
            real = place.resolve()
            if not real.exists():
                continue
            if any(precious.is_relative_to(real) for precious in _not_with_all_in_it()):
                raise CannotFenceError(f"{real} holds more than a program may see.")
            if how == "--bind" or not any(real.is_relative_to(known) for known in there[:3]):
                words += [how, str(real), str(real)]
            named = Path(os.path.abspath(place))
            if named != real and not any(named.is_relative_to(known) for known in there):
                words += ["--symlink", str(real), str(named)]  # It is called by this name.
                there.append(named)
            there.append(real)
    # The folders in which all this hangs are not to write in.
    words += ["--remount-ro", "/", "--"]
    return [sys.executable, "-I", "-S", str(_BEGINS), json.dumps([BWRAP, *words]), *argv]


def _not_with_all_in_it() -> tuple[Path, ...]:
    """Folders of which a program can get a part, but never the whole."""
    return Path.home().resolve(), resolve_app_paths().root_dir


def _marked(folder: Path, *, open_up: bool = False) -> Iterator[Path]:
    """What another program obeys in this folder, without what lies in there.

    ``open_up``: a program may have shut a folder, so that nobody sees what it has put there.
    """

    def shut(problem: OSError) -> None:
        if open_up:
            raise CannotFenceError(f"{problem.filename} cannot be looked into.") from problem

    for path, folders, files in os.walk(folder, onerror=shut):
        inside = Path(path)
        for name in folders if open_up else ():
            if not (inside / name).is_symlink() and not os.access(inside / name, os.R_OK | os.X_OK):
                with suppress(OSError):
                    (inside / name).chmod(0o700)
        for name in [*folders, *files]:
            if sets_up_tools(str((inside / name).relative_to(folder))):
                yield inside / name
                if name in folders:
                    folders.remove(name)


def _of_others(folder: Path, place: Path) -> bool:
    return not _OF_OTHERS.isdisjoint(place.relative_to(folder).parts)


def kept_as_it_is(
    folder: Path, *, check: bool, released: Callable[[str], bool] = _nothing
) -> list[Path]:
    """What a program that may write in ``folder`` may not touch there.

    Always the file that says where the history of a copy is. An agent, or a program of the person
    that works on a copy, also leaves alone what an editor or an agent obeys later, except for
    what the person ``released``.
    """
    if not check:
        return [git] if os.path.lexists(git := folder / ".git") else []
    found = [
        place
        for place in _marked(folder)
        if not place.is_symlink()
        and not _of_others(folder, place)
        and not released(str(place.relative_to(folder)))
    ]
    if len(found) > _MOST_KEPT:
        raise CannotFenceError(f"{folder} has too many settings files to protect each of them.")
    return [*found, *behind_links(folder)]


class Planted:
    """What was there before a program began that writes in ``folders``, to know what is new."""

    def __init__(
        self, folders: Sequence[Path], *, check: bool, released: Callable[[str], bool] = _nothing
    ) -> None:
        self._check, self._released = check, released
        self._before = {
            folder: {_known_by(folder, place) for place in _wanted(folder, check)}
            for folder in folders
        }

    def take_away(self) -> None:
        for folder, known in self._before.items():
            for place in _wanted(folder, self._check, open_up=True):
                if _known_by(folder, place) not in known and not self._released(
                    str(place.relative_to(folder))
                ):
                    _take_away(place)


@contextmanager
def nothing_planted(folders: Sequence[Path], *, check: bool) -> Iterator[None]:
    """Around a program that writes in ``folders``. On a Mac the sandbox itself does this."""
    if MAC:
        yield
        return
    planted = Planted(folders, check=check)
    try:
        yield
    finally:
        planted.take_away()


def _known_by(folder: Path, place: Path) -> tuple[int, int, int, bool]:
    """A file that was there before, also if a folder above it was moved. A new one can get the
    number of one that was deleted, but not its time. What others made was not protected, so it is
    known only for as long as it lies among the things of others."""
    facts = place.lstat()
    return facts.st_dev, facts.st_ino, facts.st_ctime_ns, _of_others(folder, place)


def _wanted(folder: Path, check: bool, *, open_up: bool = False) -> list[Path]:
    if check:
        # Settings can be links. Then the place behind one is a setting as well, whatever its name.
        links = [place for place in behind_links(folder) if os.path.lexists(place)]
        return [*_marked(folder, open_up=open_up), *links]
    return [git] if os.path.lexists(git := folder / ".git") else []


def _take_away(place: Path) -> None:
    if place.is_dir() and not place.is_symlink():
        shutil.rmtree(place, ignore_errors=True)
    else:
        with suppress(OSError):
            place.unlink()
    if os.path.lexists(place):  # The program took away the right to do so.
        with suppress(OSError):
            for path, _folders, _files in os.walk(place):
                os.chmod(path, 0o700)
            os.chmod(place.parent, 0o700)
            shutil.rmtree(place) if place.is_dir() else place.unlink()
    if os.path.lexists(place):
        raise CannotFenceError(f"{place} was made by a program that may not, and cannot be deleted")
