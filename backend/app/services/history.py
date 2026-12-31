"""Give a folder a history, so that a person who never used Git can undo everything too."""

from __future__ import annotations

import getpass
from pathlib import Path

from app.core.media import MEDIA_SUFFIXES
from app.here import windows_disks
from app.security.file_policy import is_sensitive_name
from app.security.git import run_git

MAX_FILES = 3000
MAX_BYTES = 400_000_000
LARGE_FILE = 5_000_000
_JUNK = (".DS_Store", "__pycache__/", "node_modules/", ".venv/", "venv/")


def can_start(root: Path) -> bool:
    """Whether it makes sense here: a folder for one project, not everything a person owns."""
    root = root.resolve()
    home = Path.home().resolve()
    special = {home, *(home / name for name in ("Desktop", "Documents", "Downloads", "Library"))}
    mine = root.is_relative_to(home) or _is_mine_on_windows(root)
    if root in special or root.parent == root or not mine:
        return False
    if any((folder / ".git").exists() for folder in root.parents):
        return False  # It is a part of another project already.
    count = size = 0
    for path in root.rglob("*"):
        if any(part in {"node_modules", ".venv", "venv", ".git"} for part in path.parts):
            continue
        if path.is_file() and not path.is_symlink():
            count += 1
            size += path.stat().st_size if path.suffix.lower() not in MEDIA_SUFFIXES else 0
        if count > MAX_FILES or size > MAX_BYTES:
            return False
    return True


# Folders of a person in Windows that hold more than one project, and those of Windows itself.
_MANY_THINGS = frozenset({"desktop", "documents", "downloads", "onedrive"})
_OF_WINDOWS = frozenset(
    "windows,program files,program files (x86),programdata,recovery,$recycle.bin,"
    "system volume information,perflogs".split(",")
)


def _is_mine_on_windows(root: Path) -> bool:
    """In WSL, whether this is a folder for a project on a disk of Windows."""
    disk = next((disk for disk in windows_disks() if root.is_relative_to(disk)), None)
    parts = [part.casefold() for part in root.relative_to(disk).parts] if disk else []
    if not parts or parts[0] in _OF_WINDOWS:
        return False
    if parts[0] != "users":
        return True
    below = parts[2:]  # Without "Users" and the name of the person.
    return bool(below) and below[0] != "appdata" and not _MANY_THINGS.issuperset(below)


def start_history(root: Path) -> list[str]:
    """Record the folder as it is. Returns what is left out: large files, media, private ones."""
    left_out = []
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if name.startswith(".git/") or not path.is_file() or path.is_symlink():
            continue
        if is_sensitive_name(name) or path.stat().st_size > LARGE_FILE:
            if not name.isprintable():
                raise ValueError(f"Rename this file first, Git cannot leave it out: {name!r}")
            left_out.append(name)
    patterns = [
        *_JUNK,
        *(f"*{suffix}" for suffix in sorted(MEDIA_SUFFIXES)),
        *map(_escaped, left_out),
    ]
    if not (root / ".git").exists():
        run_git(root, "init", "--quiet", "--initial-branch=main")
    # In the folder of Git itself, so that no file of the person is changed.
    exclude = root / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    known = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    exclude.write_text(f"{known.rstrip()}\n" + "\n".join(patterns) + "\n", encoding="utf-8")
    if run_git(root, "var", "GIT_COMMITTER_IDENT", check=False).returncode != 0:
        name = getpass.getuser()
        run_git(root, "config", "user.name", name)
        run_git(root, "config", "user.email", f"{name}@localhost")
    run_git(root, "add", "--all")
    run_git(root, "commit", "--quiet", "--allow-empty", "--message", "Start")
    return left_out


def _escaped(name: str) -> str:
    return "/" + "".join(f"\\{ch}" if ch in "\\*?[!# " else ch for ch in name)
