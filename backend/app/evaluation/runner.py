"""One run: a fresh copy, somebody who does the task, the hidden checks, one line in the store.

Whoever does the task gets the words of the task and the copy, and learns nothing else: not where
the checks are, not that there are any.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from app.evaluation.dataset import Dataset
from app.evaluation.grader import grade
from app.evaluation.metrics import OWN_FILES
from app.evaluation.resources import Sampler, disk_mb
from app.evaluation.schemas import Attempt, RunRecord, TaskSpec
from app.evaluation.store import RunStore
from app.evaluation.workspace import Workspace

BEGUN = "begun.json"
OUTCOME = "outcome.json"
BROKE_OFF = "it began and broke off"


class RunError(ValueError):
    pass


class Outcome(BaseModel):
    """What the one who did the task says about it. ``None``: it does not say, and so it is kept."""

    model_config = ConfigDict(extra="forbid")

    attempts: list[Attempt] | None = None
    repairs: int | None = None
    tool_calls: int | None = None
    first_token_seconds: float | None = None
    provider_wait_seconds: float | None = None
    senior_units: float | None = None
    senior_approved: bool | None = None
    free_requests: int | None = None
    cost_usd: float | None = None
    own_tests: str | None = None
    failure: str | None = None
    recovered: bool | None = None
    human_interventions: int | None = None
    human_minutes: float | None = None
    note: str | None = None


class Way(Protocol):
    """Somebody who can do a task: AgentOS, Codex alone, or a pretend one in a test."""

    name: str
    version: str

    def start(self, prompt: Path, work: Path, room: Path) -> subprocess.Popen[bytes]:
        """Begin, in a process group of its own. ``room`` is for its notes, not for the result."""
        ...


class Program:
    """A command. ``{prompt}``, ``{work}`` and ``{outcome}`` in it become paths.

    It may leave an ``Outcome`` as JSON at ``{outcome}``. What it does not know, it leaves out.
    """

    def __init__(
        self, name: str, version: str, argv: list[str], env: dict[str, str] | None = None
    ) -> None:
        self.name, self.version, self.argv, self.env = name, version, argv, env or {}

    def start(self, prompt: Path, work: Path, room: Path) -> subprocess.Popen[bytes]:
        places = {"{prompt}": prompt, "{work}": work, "{outcome}": room / OUTCOME}
        argv = []
        for part in self.argv:
            for mark, path in places.items():
                part = part.replace(mark, str(path))
            argv.append(part)
        with (room / "said.log").open("wb") as said:
            return subprocess.Popen(
                argv, cwd=work, env={**os.environ, **self.env}, stdin=subprocess.DEVNULL,
                stdout=said, stderr=subprocess.STDOUT, start_new_session=True,
            )  # fmt: skip


def run_id_of(way: Way, task: str, repeat: int) -> str:
    return re.sub(r"[^\w.-]+", "-", f"{way.name}-{way.version}-{task}-{repeat}")


def _end(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    process.wait()


def _outcome(room: Path) -> tuple[Outcome, str | None]:
    file = room / OUTCOME
    if not file.exists():
        return Outcome(), "it left no notes about the run"
    try:
        return Outcome.model_validate_json(file.read_text()), None
    except ValueError as exc:
        return Outcome(), f"its notes cannot be read: {type(exc).__name__}"


def run_once(
    dataset: Dataset, task: str, way: Way, store: RunStore, runs: Path, *, repeat: int = 1,
    by: str = "runner", final: bool = False, seconds: float = 3600.0,
) -> RunRecord:  # fmt: skip
    """Whatever happens in between, the run is kept. A second try is another run, not this one."""
    run_id = run_id_of(way, task, repeat)
    if run_id in {record.run_id for record in store.all_runs()} or (runs / run_id).exists():
        raise RunError(f"{run_id} has begun already. A run counts once, also one that broke off")
    if wrong := store.verify():
        raise RunError("the store was changed by hand: " + "; ".join(wrong[:3]))
    close_broken(runs, store)
    spec = dataset.open(task, by=by, final=final)
    space = Workspace.fresh(runs / run_id, dataset.path(task, "start"))
    room = space.root / "notes"
    room.mkdir()
    prompt = room / "prompt.md"
    prompt.write_bytes(dataset.path(task, "prompt.md").read_bytes())
    # Written before anything can go wrong: a run that breaks off is counted from this.
    begun = RunRecord(
        run_id=run_id, way=way.name, version=way.version, task_id=task, repeat=repeat,
        category=spec.category, size=spec.size, split=spec.split, dataset=dataset.version,
        start_commit=space.start_commit,
        prompt_sha256=hashlib.sha256(prompt.read_bytes()).hexdigest(),
        started_at=datetime.now(UTC), checks_total=len(spec.checks), checks_passed=[],
        critical_failed=list(spec.critical), failure=BROKE_OFF,
    )  # fmt: skip
    me = os.getpid()
    note = {"pid": me, "since": _since(me), "record": begun.model_dump(mode="json")}
    (space.root / BEGUN).write_text(json.dumps(note))
    try:
        kept = _finished(begun, spec, dataset, space, way, prompt, room, seconds)
    except BaseException:
        store.add(begun)
        raise
    store.add(kept)
    return kept


def _finished(
    begun: RunRecord, spec: TaskSpec, dataset: Dataset, space: Workspace, way: Way, prompt: Path,
    room: Path, seconds: float,
) -> RunRecord:  # fmt: skip
    clock, failure, in_time = time.monotonic(), None, True
    process = way.start(prompt, space.work, room)
    try:
        with Sampler(process.pid) as watch:
            try:
                code = process.wait(timeout=seconds)
                failure = f"it ended with code {code}" if code else None
            except subprocess.TimeoutExpired:
                failure, in_time = f"not finished after {seconds:.0f} seconds", False
        took = time.monotonic() - clock
        left = watch.left() if in_time else []
    finally:
        _end(process)  # Its whole group. Whatever left the group is reported, and not touched.
    if not in_time:
        left = watch.left()  # What even the end of the group has not ended.

    said, trouble = _outcome(room)
    files = space.changed()
    delivered = bool(set(files) - OWN_FILES)
    done = grade(spec, dataset.path(spec.id, "hidden"), space.work) if delivered else None
    notes = [text for text in (said.note, trouble, done.problem if done else None) if text]
    facts = begun.model_dump() | said.model_dump(exclude={"failure", "note"}) | {
        "checks_passed": done.passed if done else [], "passed": len(done.passed) if done else 0,
        "accepted": done.accepted if done else False,
        # Who delivered nothing has passed nothing, although old checks may still hold.
        "critical_failed": done.critical_failed if done else list(spec.critical),
        "delivered": delivered, "files_changed": files, "files_outside": space.outside(),
        "patch_sha256": space.patch_sha256() if delivered else None, "seconds": round(took, 1),
        "cpu_seconds": watch.used.cpu_seconds, "peak_rss_mb": watch.used.peak_rss_mb,
        "disk_mb": disk_mb(space.root), "processes_left": len(left),
        "failure": said.failure or failure or (None if delivered else "nothing was delivered"),
        "note": "; ".join(notes) or None,
    }  # fmt: skip
    return RunRecord.model_validate(facts)


def close_broken(runs: Path, store: RunStore) -> list[str]:
    """Runs that began and left no line, as failed ones: the Mac was switched off meanwhile.

    One that is still at work, in another window, is left alone.
    """
    known, closed = {record.run_id for record in store.all_runs()}, []
    for file in sorted(runs.glob(f"*/{BEGUN}")):
        if file.parent.name in known:
            continue
        try:
            note = json.loads(file.read_text())
            record = RunRecord.model_validate(note["record"])
        except (ValueError, KeyError):
            raise RunError(f"{file} cannot be read, so nobody knows how this run ended") from None
        # After a restart the number can belong to another program, which began at another time.
        since = _since(int(note["pid"]))
        if since is None or since != note.get("since"):
            store.add(record)
            closed.append(record.run_id)
    return closed


def at_work(runs: Path, store: RunStore) -> list[str]:
    """Runs that have begun and have no line yet. A report names them, whatever they are."""
    known = {record.run_id for record in store.all_runs()}
    return sorted(p.parent.name for p in runs.glob(f"*/{BEGUN}") if p.parent.name not in known)


def _since(pid: int) -> str | None:
    """When this process began. ``None`` if there is none."""
    said = subprocess.run(
        ["/bin/ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, check=False,
        env={"LC_ALL": "C", "TZ": "UTC"},  # The same words in every window.
    ).stdout.strip()  # fmt: skip
    return said or None
