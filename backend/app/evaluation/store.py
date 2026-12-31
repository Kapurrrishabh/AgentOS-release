"""Every run is kept, in the order it happened. A line cannot be changed without being noticed."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from app.evaluation.schemas import Exclusion, RunRecord
from app.security.redaction import SecretRedactor

_BEGIN = "0" * 64


class StoreError(ValueError):
    pass


def _hash(before: str, kind: str, body: dict[str, Any]) -> str:
    text = json.dumps([before, kind, body], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


class RunStore:
    def __init__(self, file: Path) -> None:
        self.file = file

    def _lines(self) -> Iterator[dict[str, Any]]:
        if self.file.exists():
            for number, line in enumerate(self.file.read_text().splitlines(), 1):
                try:
                    yield json.loads(line)
                except ValueError:
                    raise StoreError(f"line {number} of {self.file.name} cannot be read") from None

    def verify(self) -> list[str]:
        """Which lines are not as they were written, or are missing in between."""
        before, wrong = _BEGIN, []
        for number, line in enumerate(self._lines(), 1):
            if line["before"] != before or line["hash"] != _hash(
                before, line["kind"], line["body"]
            ):
                wrong.append(f"line {number} does not follow from the one before it")
            before = line["hash"]
        return wrong

    def _append(self, kind: str, body: dict[str, Any]) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        clean = SecretRedactor().redact_mapping(body)
        handle = os.open(self.file, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(handle, "r+") as out:
            fcntl.flock(out, fcntl.LOCK_EX)  # Two runs can end in the same moment.
            lines = [json.loads(line) for line in out.read().splitlines()]
            if kind == "run" and any(
                x["kind"] == "run" and x["body"]["run_id"] == body["run_id"] for x in lines
            ):
                raise StoreError(f"{body['run_id']} is there already. A run counts once")
            before = lines[-1]["hash"] if lines else _BEGIN
            line = {
                "kind": kind,
                "before": before,
                "hash": _hash(before, kind, clean),
                "body": clean,
            }
            out.write(json.dumps(line, sort_keys=True, ensure_ascii=False) + "\n")
            out.flush()
            os.fsync(out.fileno())

    def add(self, record: RunRecord) -> None:
        self._append("run", record.model_dump(mode="json"))

    def exclude(self, exclusion: Exclusion) -> None:
        if exclusion.run_id not in {r.run_id for r in self.all_runs()}:
            raise StoreError(f"no such run: {exclusion.run_id}")
        self._append("exclusion", exclusion.model_dump(mode="json"))

    def all_runs(self) -> list[RunRecord]:
        return [RunRecord.model_validate(x["body"]) for x in self._lines() if x["kind"] == "run"]

    def exclusions(self) -> list[Exclusion]:
        return [
            Exclusion.model_validate(x["body"]) for x in self._lines() if x["kind"] == "exclusion"
        ]

    def runs(self) -> list[RunRecord]:
        """Those that count. The others are named in every report."""
        out = {item.run_id for item in self.exclusions()}
        return [record for record in self.all_runs() if record.run_id not in out]
