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
import stat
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
    for how, places in (("read", reads), ("write", writes), ("keep", keeps)):
        bind = "--bind" if how == "write" else "--ro-bind"
        for place in dict.fromkeys(places):
            real = place.resolve()
            if not real.exists():
                continue
            if any(precious.is_relative_to(real) for precious in _not_with_all_in_it()):
                raise CannotFenceError(f"{real} holds more than a program may see.")
            # What is only read is there already with the system. What is kept lies in a folder that
            # can be written, also if that one is a part of the system, such as ``/opt/projects``.
            if how != "read" or not any(real.is_relative_to(known) for known in there[:3]):
                words += [bind, str(real), str(real)]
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


def _marked(
    folder: Path, *, named: Sequence[str] = (), open_up: bool = False
) -> Iterator[Path]:
    """What another program obeys in this folder, without what lies in there.

    ``named``: what the person released, and all that is in it. Of a folder above it, each other
    file counts for itself. ``open_up``: a program may have shut a folder, so that nobody sees what
    it has put there.
    """
    free = [name.casefold() for name in named]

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
            place = (inside / name).relative_to(folder).as_posix()
            if not sets_up_tools(place):
                continue
            plain = place.casefold()
            on_the_way = any(one.startswith(f"{plain}/") for one in free)
            if on_the_way and name in folders and not (inside / name).is_symlink():
                continue  # The way to what was named. What else is in there comes next.
            if not any(plain == one or plain.startswith(f"{one}/") for one in free):
                yield inside / name
            if name in folders:
                folders.remove(name)


def _of_others(folder: Path, place: Path) -> bool:
    return not _OF_OTHERS.isdisjoint(place.relative_to(folder).parts)


def kept_as_it_is(folder: Path, *, check: bool, named: Sequence[str] = ()) -> list[Path]:
    """What a program that may write in ``folder`` may not touch there.

    Always the file that says where the history of a copy is. An agent, or a program of the person
    that works on a copy, also leaves alone what an editor or an agent obeys later, except for
    what the person ``named``.
    """
    if not check:
        return [git] if os.path.lexists(git := folder / ".git") else []
    found = [
        place
        for place in _marked(folder, named=named)
        if not place.is_symlink() and not _of_others(folder, place)
    ]
    if len(found) > _MOST_KEPT:
        raise CannotFenceError(f"{folder} has too many settings files to protect each of them.")
    return [*found, *behind_links(folder)]


class Planted:
    """What was there before a program began that writes in ``folders``, to know what is new.

    AgentOS takes it away with all rights of the person, and the program has chosen what lies
    there. So nothing is touched whose way leads through a link, and nothing but what was a
    setting already or has the name of one.
    """

    def __init__(
        self, folders: Sequence[Path], *, check: bool, named: Sequence[str] = ()
    ) -> None:
        self._check, self._named = check, named
        self._folders = [folder.resolve() for folder in folders]
        self._before = {
            folder: {_known_by(folder, place) for place in self._settings(folder)}
            for folder in self._folders
        }
        # Settings can be links. What lies behind one is a setting too, whatever its name. Only
        # what lay there at the start: a new link goes, and where it leads is no matter then.
        self._behind = {
            folder: {place: _seen(place) for place in behind_links(folder)} if check else {}
            for folder in self._folders
        }
        # A link itself cannot be protected as a file can: nothing can be laid over it.
        self._links = {
            place: os.readlink(place)
            for folder in self._folders if check
            for place in _marked(folder) if place.is_symlink()
        }  # fmt: skip

    def _settings(self, folder: Path, wrong: list[OSError] | None = None) -> list[Path]:
        """``wrong``: afterwards, when shut folders are opened. What was found until something went
        wrong counts all the same."""
        if not self._check:
            return [git] if os.path.lexists(git := folder / ".git") else []
        found: list[Path] = []
        try:
            for place in _marked(folder, named=self._named, open_up=wrong is not None):
                found.append(place)
        except OSError as exc:
            if wrong is None:
                raise
            wrong.append(exc)
        return found

    def take_away(self) -> None:
        """What is new of it goes, and a link that is gone or leads elsewhere comes back. If one
        thing cannot be put right, the others are, and then it is said."""
        wrong: list[OSError] = []
        for folder in self._folders:
            if not os.access(folder, os.R_OK | os.W_OK | os.X_OK):
                folder.chmod(0o700)
            # First, because it also opens what the program has shut.
            for place in self._settings(folder, wrong):
                if _known_by(folder, place) not in self._before[folder]:
                    _tried(wrong, _take_away, place)
            for place, seen in self._behind[folder].items():
                if _is_still_the_way(place) and _seen(place) not in (None, seen):
                    _tried(wrong, _take_away, place)
        for place, target in self._links.items():
            if _is_still_the_way(place):
                _tried(wrong, _put_back, place, target)
        if wrong:
            raise CannotFenceError(str(wrong[0])) from wrong[0]


def _tried(wrong: list[OSError], act: Callable[..., None], *about: object) -> None:
    try:
        act(*about)
    except OSError as exc:
        wrong.append(exc)


def _put_back(link: Path, target: str) -> None:
    if link.is_symlink() and os.readlink(link) == target:
        return
    if not os.access(link.parent, os.W_OK | os.X_OK):  # Shut by the program.
        link.parent.chmod(0o700)
    if os.path.lexists(link):  # Also if the person named it: it led somewhere for them.
        _take_away(link)
    link.symlink_to(target)


def _is_still_the_way(place: Path) -> bool:
    """Whether the folder of ``place`` is the one that it was, and no link to another one.

    ``place`` had no link on its way at the start. A program can move a folder and put a link with
    its name there, to any folder of the person.
    """
    return place.parent.is_dir() and place.parent.resolve() == place.parent


def _seen(place: Path) -> tuple[int, int, int] | None:
    try:
        facts = place.lstat()
    except OSError:
        return None
    # Somebody may work in the copy with an editor meanwhile. That changes the time of a folder, and
    # a folder that was protected could not be replaced by another one.
    when = 0 if stat.S_ISDIR(facts.st_mode) else facts.st_ctime_ns
    return facts.st_dev, facts.st_ino, when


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
    seen = _seen(place)
    assert seen is not None
    return *seen, _of_others(folder, place)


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
