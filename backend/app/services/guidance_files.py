"""Texts that tell a model how to work: rules of a project, skills and profiles.

Some come with a cloned project, so a stranger can have written them. A model gets such a text
only after the person has said yes to exactly this version. The answers are kept beside the
project's memory in the app data, never in the project, where the same stranger could write them.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from app.observability.logger import log_event
from app.paths import resolve_project_state_dir
from app.security.private_json import refuse_agents

MAX_BYTES = 100_000  # Of one such text. A longer one is no set of rules any more.
KEPT_VERSIONS = 40  # Of one text. Whoever goes back to an earlier branch is not asked again.
_HEADING = re.compile(r"#{1,6}\s+\S")
_FENCE = re.compile(r"\s*(?:```|~~~)")


def size(text: str) -> int:
    return len(text.encode())


def read_once(root: Path, name: str) -> tuple[str, str] | None:
    """The text and the hash of the same bytes. Nothing for links, secrets and what is no text."""
    from app.services.surroundings import readable  # It leads to modules that need this one.

    path = readable(root, name)
    if path is None:
        return None
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(handle, "rb") as file:
            data = file.read(MAX_BYTES + 1)
        text = data.decode("utf-8-sig")
    except (OSError, UnicodeDecodeError):
        return None
    if len(data) > MAX_BYTES or "\0" in text or not text.strip():
        return None
    return text, hashlib.sha256(data).hexdigest()


def front_matter(text: str) -> tuple[dict[str, str], str]:
    """The fields between two lines of ``---`` at the top, and the text below them.

    Only ``name: value``, also over several lines. A package for all of YAML is not needed here.
    """
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end = next((n for n, line in enumerate(lines[1:], 1) if line.strip() in {"---", "..."}), None)
    if end is None:
        return {}, text
    found: dict[str, str] = {}
    key = ""
    for line in lines[1:end]:
        if key and (line[:1].isspace() or line.startswith("- ")):
            found[key] = f"{found[key]} {line.strip()}".strip()
            continue
        name, colon, value = line.partition(":")
        key = name.strip().casefold() if colon and not line.startswith("#") else ""
        if key:
            value = value.strip()
            found[key] = "" if re.fullmatch(r"[>|][+-]?", value) else value
    for name, value in found.items():
        if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
            found[name] = value[1:-1]
    return found, "\n".join(lines[end + 1 :]).strip()


def _sections(text: str) -> list[str]:
    """The text cut before each heading. A ``#`` inside a code block is a comment."""
    parts: list[list[str]] = [[]]
    code = False
    for line in text.strip().splitlines():
        if _FENCE.match(line):
            code = not code
        if not code and _HEADING.match(line) and any(item.strip() for item in parts[-1]):
            parts.append([])
        parts[-1].append(line)
    return ["\n".join(part).strip() for part in parts]


def that_fit(text: str, room: int) -> tuple[str, list[str]]:
    """Whole sections in their order as far as ``room`` bytes go, and what the others are called.

    Half a rule can say the opposite. Only a section that is larger than all of the room is taken
    apart, and then into whole paragraphs.
    """
    if size(text.strip()) <= room:
        return text.strip(), []
    kept: list[str] = []
    left_out: list[str] = []
    left = room
    for section in _sections(text):
        title = section.splitlines()[0].lstrip("# ").strip()[:60]
        if size(section) <= left:
            kept.append(section)
            left -= size(section) + 2
            continue
        left_out.append(title)
        if size(section) <= room:
            continue
        begin = []
        for paragraph in re.split(r"\n\s*\n", section):
            if size(paragraph) > left:
                break
            begin.append(paragraph)
            left -= size(paragraph) + 2
        if len(begin) > 1 or (begin and not _HEADING.match(begin[0])):
            kept.append("\n\n".join(begin))
    return "\n\n".join(kept), left_out


def marked(label: str, text: str) -> str:
    """The text with a clear beginning and end, which nothing inside of it can imitate."""
    text = "\n".join(text.splitlines())  # Some models take every kind of line end for one.
    text = re.sub(r"^([ \t]*)(<<<|>>>)", r"\1\\\2", text, flags=re.M)
    # A line like "--- src/a.py ---" says in a message that another file begins there.
    text = re.sub(r"^([ \t]*)(--- .+ ---[ \t]*)$", r"\1\\\2", text, flags=re.M)
    # With these two words AgentOS says that an agent has to open files, and gives it the tools.
    text = text.replace("NOT SHOWN", "not shown")
    return f"[{label}]\n<<<\n{text}\n>>>"


# -- what the person has said ---------------------------------------------------------------------


@contextmanager
def _alone(path: Path) -> Iterator[None]:
    """Two windows can be answered at the same time, and neither answer may be lost."""
    handle = os.open(path.with_name(f".{path.name}.lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        os.close(handle)


def load_private(path: Path) -> dict[str, object]:
    """What a file of AgentOS holds. Broken or missing, it holds nothing, so nothing is allowed."""
    try:
        if path.is_symlink():
            return {}
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def save_private(path: Path, content: dict[str, object]) -> None:
    """All of it or nothing, and only for the person (0600)."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")  # Made with 0600.
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(content, file, ensure_ascii=False, indent=2)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


class Answers:
    """Which versions of the texts of one project models may follow, and which not."""

    def __init__(self, project_id: str) -> None:
        self.project_id = project_id
        self.path = resolve_project_state_dir(project_id) / "followed_texts.json"

    def _all(self) -> dict[str, object]:
        answers = load_private(self.path).get("answers")
        return answers if isinstance(answers, dict) else {}

    def of(self, name: str, version: str) -> bool | None:
        """``None`` if the person was not asked about this version yet."""
        versions = self._all().get(name)
        found = versions.get(version) if isinstance(versions, dict) else None
        allowed = found.get("allowed") if isinstance(found, dict) else None
        return allowed if isinstance(allowed, bool) else None

    def keep(self, name: str, version: str, allowed: bool) -> None:
        refuse_agents()
        resolve_project_state_dir(self.project_id, create=True)
        with _alone(self.path):
            answers = self._all()
            versions = answers.get(name)
            versions = dict(versions) if isinstance(versions, dict) else {}
            versions.pop(version, None)
            now = datetime.now(UTC).isoformat(timespec="seconds")
            versions[version] = {"allowed": allowed, "at": now}
            answers[name] = dict(list(versions.items())[-KEPT_VERSIONS:])
            save_private(self.path, {"version": 1, "answers": answers})
        log_event(
            "text_for_models_decided",
            component="memory",
            fields={
                "project_id": self.project_id, "name": name, "version": version, "allowed": allowed
            },
        )  # fmt: skip
