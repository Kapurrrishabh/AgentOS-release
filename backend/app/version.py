"""Which AgentOS this is: the version, a mark of its source code, and the database it needs."""

from __future__ import annotations

import hashlib
from importlib import metadata
from pathlib import Path

from app.database.schema import SCHEMA_REVISION
from app.security.git import run_git

PACKAGE = "agentos"


def version() -> str:
    try:
        return metadata.version(PACKAGE)
    except metadata.PackageNotFoundError:
        return "not installed as a package"


def build(folder: Path | None = None) -> str:
    """A mark that is the same for the same source code, installed or not.

    The version stays the same for months, so it cannot tell two installations apart. By hand, in
    ``backend``: ``find app -name "*.py" -not -path "app/tests/*" | LC_ALL=C sort | xargs shasum |
    shasum | cut -c1-16``. Tests do not count, because an installation has none.
    """
    folder = folder or Path(__file__).resolve().parent
    names = sorted(
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*.py")
        if path.relative_to(folder).parts[0] != "tests"
    )
    lines = [
        f"{hashlib.sha1((folder / name).read_bytes(), usedforsecurity=False).hexdigest()}"
        f"  app/{name}\n"
        for name in names
    ]
    return hashlib.sha1("".join(lines).encode(), usedforsecurity=False).hexdigest()[:16]


def _commit() -> str:
    """The commit, if AgentOS runs from its own repository and not from an installation."""
    root = Path(__file__).resolve().parents[2]
    if not (root / ".git").exists() or not (root / "backend" / "pyproject.toml").is_file():
        return ""
    head = run_git(root, "rev-parse", "--short=12", "HEAD", check=False).stdout.strip()
    changed = run_git(root, "status", "--porcelain", "--", "backend", check=False).stdout.strip()
    return f", commit {head}{' with changes' if changed else ''}" if head else ""


def describe() -> list[str]:
    return [
        f"AgentOS {version()}",
        f"Build {build()}{_commit()}",
        f"Database schema {SCHEMA_REVISION}",
    ]
