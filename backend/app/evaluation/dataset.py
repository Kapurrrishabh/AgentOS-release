"""The tasks: frozen before the first run, checked before each one, sealed ones kept sealed."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from app.evaluation.schemas import Category, Split, TaskSpec

FROZEN = "frozen.json"
OPENED = "opened.jsonl"
SHOWN = ("prompt.md", "start")  # What the one who does the task may see.
KEPT_BACK = ("hidden", "solution")
_NOT_PART = frozenset({"__pycache__", ".DS_Store", ".pytest_cache", ".git"})
WANTED = {
    Category.BUG_FIX: 8, Category.FEATURE: 8, Category.MULTI_FILE: 8, Category.REFACTORING: 5,
    Category.INTEGRATION: 5, Category.RECOVERY: 5, Category.UNFAMILIAR: 5,
}  # fmt: skip


class DatasetError(ValueError):
    pass


def fingerprint(*paths: Path) -> str:
    """Over names, contents and the right to run. The order of the disk does not matter."""
    whole = hashlib.sha256()
    for root in paths:
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
        for file in files:
            inner = file.relative_to(root.parent)
            if _NOT_PART.isdisjoint(inner.parts):
                runs = "x" if file.stat().st_mode & 0o100 else "-"
                body = hashlib.sha256(file.read_bytes()).hexdigest()
                whole.update(f"{inner.as_posix()}\0{runs}\0{body}\n".encode())
    return whole.hexdigest()


class Dataset:
    def __init__(self, root: Path) -> None:
        self.root = root

    def tasks(self) -> list[TaskSpec]:
        found = [self.task(p.parent.name) for p in sorted(self.root.glob("*/task.json"))]
        if not found:
            raise DatasetError(f"no tasks in {self.root}")
        return found

    def task(self, name: str) -> TaskSpec:
        file = self.root / name / "task.json"
        try:
            spec = TaskSpec.model_validate_json(file.read_text())
        except FileNotFoundError:
            raise DatasetError(f"no such task: {name}") from None
        if spec.id != name:
            raise DatasetError(f"{name} calls itself {spec.id}")
        return spec

    def path(self, name: str, part: str) -> Path:
        return self.root / name / part

    def _state(self, spec: TaskSpec) -> dict[str, str]:
        folder = self.root / spec.id
        if lacking := [p for p in (*SHOWN, *KEPT_BACK) if not (folder / p).exists()]:
            raise DatasetError(f"{spec.id} lacks {', '.join(lacking)}")
        return {part: fingerprint(folder / part) for part in ("task.json", *SHOWN, *KEPT_BACK)}

    def freeze(self) -> str:
        """Once. A new task makes a new dataset, an old one is never written over."""
        file = self.root / FROZEN
        if file.exists():
            raise DatasetError("already frozen. Put new tasks into a dataset of their own")
        specs = self.tasks()
        if unread := [s.id for s in specs if not s.reviewer or s.reviewer == s.author]:
            raise DatasetError(f"nobody else has looked at the checks of {', '.join(unread)}")
        state = {spec.id: self._state(spec) for spec in specs}
        file.write_text(json.dumps(
            {"frozen_at": datetime.now(UTC).isoformat(), "tasks": state}, indent=1, sort_keys=True
        ))  # fmt: skip
        return self.version

    @property
    def version(self) -> str:
        """Of the tasks alone, so that the time of freezing says nothing."""
        kept = json.loads((self.root / FROZEN).read_text())["tasks"]
        return hashlib.sha256(json.dumps(kept, sort_keys=True).encode()).hexdigest()[:16]

    def verify(self) -> list[str]:
        """What is not as it was frozen. Empty: everything is."""
        file = self.root / FROZEN
        if not file.exists():
            return ["the dataset is not frozen"]
        kept = json.loads(file.read_text())["tasks"]
        there = {spec.id: spec for spec in self.tasks()}
        wrong = [f"{name}: is gone" for name in kept.keys() - there.keys()]
        wrong += [f"{name}: was added after freezing" for name in there.keys() - kept.keys()]
        for name in sorted(kept.keys() & there.keys()):
            now = self._state(there[name])
            wrong += [
                f"{name}: {part} has changed"
                for part in kept[name]
                if now[part] != kept[name][part]
            ]
        return sorted(wrong)

    def open(self, name: str, *, by: str, final: bool = False) -> TaskSpec:
        """The only way to a task for a run. Each look at a sealed one is written down."""
        if wrong := self.verify():
            raise DatasetError("not as frozen: " + "; ".join(wrong))
        spec = self.task(name)
        if spec.split is Split.HOLDOUT:
            if not final:
                raise DatasetError(f"{name} is sealed until the final evaluation")
            entry = {"task": name, "by": by, "at": datetime.now(UTC).isoformat()}
            with (self.root / OPENED).open("a") as log:
                log.write(json.dumps(entry) + "\n")
        return spec

    def coverage(self) -> dict[Category, tuple[int, int]]:
        """For each kind of work: how many tasks there are, and how many are wanted."""
        return cover(self.tasks())


def cover(specs: Iterable[TaskSpec]) -> dict[Category, tuple[int, int]]:
    kinds = [spec.category for spec in specs]
    return {kind: (kinds.count(kind), wanted) for kind, wanted in WANTED.items()}
