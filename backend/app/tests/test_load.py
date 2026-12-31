"""Several windows at once on one database, for long, with providers that fail: nothing gets lost,
mixed up, locked, or left behind. Real processes, pretend models, no request leaves this Mac."""

from __future__ import annotations

import gc
import json
import os
import resource
import signal
import sqlite3
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.database.models import ModelUsageSnapshot, Project, Task
from app.evaluation.simulate import ScriptedProvider
from app.inference.free_models import approve_models
from app.inference.registry import InferenceModelRegistry
from app.tests import load_window

SCRIPT = Path(load_window.__file__)
BACKEND = SCRIPT.parents[2]
AT_ONCE = 3  # As many free workers as AgentOS lets work at the same time.


@pytest.fixture
def plans(production_db: Session, production_engine: Engine, tmp_path: Path):  # noqa: ANN201
    registry = InferenceModelRegistry(production_db)
    for provider, model in (("groq", "a-70b"), ("gemini", "b-70b")):
        registry.upsert_model(ScriptedProvider(provider, [model]).profile(model))
    known = [registry.get_model("a-70b", provider_type="groq"),
             registry.get_model("b-70b", provider_type="gemini")]  # fmt: skip
    approve_models(production_db, known, terms_url="https://example.com")

    def make(count: int, jobs: int, **more: object) -> list[dict[str, object]]:
        found = []
        for number in range(count):
            folder = tmp_path / f"project-{number}"
            folder.mkdir(exist_ok=True)
            project = Project(name=f"project-{number}", root_path=str(folder))
            production_db.add(project)
            production_db.commit()
            found.append({"database": production_engine.url.database, "project": project.id,
                          "name": f"window-{number}", "jobs": jobs, **more})  # fmt: skip
        return found

    return make


def begin(plan: dict[str, object]) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, str(SCRIPT), json.dumps(plan)], cwd=BACKEND, text=True,
        env={**os.environ, "PYTHONPATH": str(BACKEND)}, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )  # fmt: skip


def result(process: subprocess.Popen[str]) -> dict[str, object]:
    out, err = process.communicate(timeout=100)
    assert process.returncode == 0, err[-2000:]
    return json.loads(out)


def is_sound(engine: Engine) -> bool:
    with sqlite3.connect(str(engine.url.database)) as plain:
        return plain.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_windows_at_the_same_time_lose_and_mix_up_nothing(
    plans, production_db: Session, production_engine: Engine
) -> None:
    jobs = 25
    said = [result(p) for p in [begin(plan) for plan in plans(AT_ONCE, jobs)]]
    assert [item["done"] for item in said] == [jobs] * AT_ONCE, said
    assert not any(item["failed"] or item["wrong"] for item in said), said
    production_db.expire_all()
    assert production_db.query(Task).count() == jobs * AT_ONCE
    counted = production_db.query(ModelUsageSnapshot).count()
    assert counted >= jobs * AT_ONCE, "each answer is on the bill of the free models"
    assert is_sound(production_engine)


def test_a_window_that_is_killed_harms_nobody_else(
    plans, production_db: Session, production_engine: Engine
) -> None:
    jobs = 20
    mine, *others = plans(AT_ONCE, jobs)
    victim, rest = begin(mine), [begin(plan) for plan in others]
    assert victim.stderr is not None
    for _job in range(5):
        victim.stderr.readline()
    victim.send_signal(signal.SIGKILL)
    victim.communicate(timeout=20)
    said = [result(p) for p in rest]
    assert [item["done"] for item in said] == [jobs] * len(rest), said
    assert is_sound(production_engine)
    again = result(begin({**mine, "jobs": 3, "name": "window-again"}))
    assert again["done"] == 3, "its place is free again, and the next window works"


def test_when_nobody_can_answer_nobody_is_stormed(plans) -> None:  # noqa: ANN001
    jobs = 10
    windows = plans(AT_ONCE, jobs, acts=["overloaded"], second="overloaded")
    said = [result(p) for p in [begin(plan) for plan in windows]]
    asked = sum(sum(item["asked"].values()) for item in said)
    # Refused requests count for the day, too. At worst all windows ask at the same moment: the
    # first model once, the last one a second time. These were 18, and 60 without any rest.
    assert asked <= 3 * AT_ONCE, said
    assert all(len(item["failed"]) == jobs for item in said), "each one says so, none hangs"


def test_a_long_day_in_one_window_does_not_grow(plans, capsys: pytest.CaptureFixture) -> None:  # noqa: ANN001
    """Files, threads and memory after 300 jobs are what they were after 60."""
    [plan] = plans(1, 60)

    def now() -> tuple[int, int, int]:
        gc.collect()
        return (len(os.listdir("/dev/fd")), threading.active_count(),
                resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1_048_576)  # fmt: skip

    load_window.main(plan)
    files, threads, memory = now()
    for _part in range(4):
        said = load_window.main(plan)
        assert said["done"] == 60, said
    later = now()
    assert later[0] <= files + 2 and later[1] <= threads + 1, (files, threads, later)
    assert later[2] - memory < 60, f"{memory} MB became {later[2]} MB"
