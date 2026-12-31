"""Every way in which a free model can fail on the ladder, through the product, with pretend models:
the owner's list of 27 December 2026. No request leaves this Mac."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database.models import (
    IntegrationProposal,
    ModelUsageSnapshot,
    RoutingDecision,
    Task,
    WorkerRun,
)
from app.inference import patience
from app.inference.patience import first_sign_limit
from app.security.project_settings import change_setting
from app.tests.fake_agent import install_fake_agent
from app.tests.test_api_seniors import NAME, Clock, Overloaded, clock, senior  # noqa: F401
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_ladder import (  # noqa: F401
    ADD,
    ALL,
    EDIT,
    FIX,
    WRONG,
    _second_model,
    begun,
    ladder,
)
from app.tests.test_orchestration import plan_step
from app.tests.test_senior_handover import said
from app.tests.test_workflow_end_to_end import agents, repo  # noqa: F401
from app.tui.ladder import free_again_at

RUN = "/run --scope src/,tests/"


class UsedUp(Exception):
    """The limit of the day, as a provider says it."""

    status_code = 429
    response = SimpleNamespace(headers={"retry-after": "80000"})

    def __init__(self) -> None:
        super().__init__("Rate limit reached: requests per day (RPD). Try again in 22h13m20s")


class APITimeoutError(Exception):
    """As the package of the provider calls it when nothing came in time."""


class BadRequest(Exception):
    status_code = 400
    response = None


def models_of(client) -> list[str]:  # noqa: ANN001
    return [call["model"] for call in client.sent]


@pytest.fixture
def two(ladder, clock: Clock, production_db: Session, monkeypatch, agents: Path):  # noqa: ANN001, ANN201, F811
    """Two free models, a senior that must not start, and a person who would stop."""
    log = install_fake_agent(agents, "copilot", [EDIT])

    def start(*answers: object, picks: str = "stop"):  # noqa: ANN202
        term, client, asked = ladder(*answers, picks=picks)
        other = _second_model(production_db, monkeypatch)
        return SimpleNamespace(term=term, client=client, asked=asked, other=other, log=log)

    return start


# -- the first cannot work, the next one does it ------------------------------------------------


@pytest.mark.parametrize(
    "failure", [Overloaded, UsedUp, APITimeoutError], ids=["overloaded", "used up", "silent"]
)
def test_the_next_free_model_does_it(failure: type, two, repo: Path) -> None:  # noqa: F811
    way = two(failure(), ALL)
    way.term.type(FIX)
    out = said(way.term, RUN)
    assert models_of(way.client) == ["big-70b", "other-70b"], out
    assert "did the whole task in 1 answer" in out and begun(way.log) == 0, out
    assert (repo / "src" / "calc.py").read_text() == ADD, "nothing is merged without a yes"


def test_a_used_up_model_is_not_asked_by_the_next_request(
    two, production_db: Session
) -> None:
    way = two(UsedUp(), ALL, ALL)
    way.term.type(FIX)
    way.term.type(RUN)
    way.term.type(f"/cancel {plan_step(production_db, 'change').id[:8]}")
    way.term.type("/plan --new Add a function that multiplies two numbers to calc.py")
    out = said(way.term, RUN)
    assert models_of(way.client) == ["big-70b", "other-70b", "other-70b"], out


def test_it_is_lost_between_the_answer_and_the_repair(two, repo: Path) -> None:  # noqa: F811
    way = two(WRONG, Overloaded(), ALL)
    way.term.type(FIX)
    out = said(way.term, RUN)
    first, *_, last = way.client.told()
    assert models_of(way.client)[-1] == "other-70b" and last == first, "it begins from the start"
    assert "did the whole task" in out and (repo / "src" / "calc.py").read_text() == ADD, out


def test_what_the_provider_will_not_do_is_no_overload(two, production_db: Session) -> None:
    """A refusal of this request says nothing about the next one, so nobody rests for it."""
    way = two(BadRequest("This request was blocked by our content policy"), ALL)
    way.term.type(FIX)
    out = said(way.term, RUN)
    assert "blocked" in out or "content policy" in out, out
    way.term.type(f"/cancel {plan_step(production_db, 'change').id[:8]}")
    way.term.type("/plan --new Add a function that multiplies two numbers to calc.py")
    before = len(way.client.sent)
    said(way.term, RUN)
    assert models_of(way.client)[before] == "big-70b", "it is asked first again"


# -- nobody can ---------------------------------------------------------------------------------


def test_the_person_can_wait_for_them(two, monkeypatch: pytest.MonkeyPatch) -> None:
    waited: list[float] = []
    soon = [datetime.now(UTC) + timedelta(seconds=90)]
    monkeypatch.setattr("app.tui.shell.free_again_at", lambda *_, **_k: soon[0] if soon else None)

    def wait(_self: object, _task: object) -> bool:
        waited.append(1.0)
        soon.clear()
        monkeypatch.setattr("app.tui.ladder.SeniorPool.unavailable_until", lambda *_: None)
        return True

    monkeypatch.setattr("app.tui.shell.AgentOSTerminal._wait_for_a_free_model", wait)
    way = two(Overloaded(), Overloaded(), Overloaded(), ALL, picks="later")
    way.term.type(FIX)
    out = said(way.term, RUN)
    assert len(waited) == 1 and "did the whole task" in out and begun(way.log) == 0, out
    assert any(line.startswith("later: Wait for a free model") for line in way.asked), way.asked


def test_the_waiting_ends_in_time_and_can_be_stopped(
    two, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    way = two(ALL)
    way.term.type(FIX)
    task = plan_step(production_db, "change")
    monkeypatch.setattr("app.tui.shell.free_again_at", lambda *_, **_k: None)
    assert way.term.shell._wait_for_a_free_model(task) is True, "it was over while they thought"
    at = datetime.now(UTC) + timedelta(seconds=0.3)
    monkeypatch.setattr("app.tui.shell.free_again_at", lambda *_, **_k: at)
    assert way.term.shell._wait_for_a_free_model(task) is True and datetime.now(UTC) >= at
    monkeypatch.setattr(
        "app.tui.shell.free_again_at", lambda *_, **_k: datetime.now(UTC) + timedelta(seconds=60)
    )

    def stop(_seconds: float) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("app.tui.shell.time", SimpleNamespace(sleep=stop))
    assert way.term.shell._wait_for_a_free_model(task) is False


@pytest.mark.parametrize("terminal", [True, False])
def test_it_waits_by_itself_once_before_it_asks(
    terminal: bool, two, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In four of seven real runs both models were busy, and the work stopped with a question."""
    monkeypatch.setattr(get_settings(), "wait_for_free_seconds", 120)
    # The last one that is left is asked once more after a pause of its own.
    way = two(Overloaded(), Overloaded(), Overloaded(), ALL)
    waited: list[bool] = []

    def wait(_task: Task) -> bool:
        waited.append(True)
        monkeypatch.setattr("app.tui.ladder.SeniorPool.unavailable_until", lambda *_: None)
        return True

    monkeypatch.setattr(way.term.shell, "_wait_for_a_free_model", wait)
    way.term.type(FIX)
    if not terminal:
        monkeypatch.setattr("app.tui.shell.TerminalPromptDriver.is_interactive", lambda _: False)
    out = said(way.term, RUN)
    assert waited == [True] and "AgentOS waits and tries again at" in out, out
    assert "did the whole task in 1 answer" in out and begun(way.log) == 0, out
    assert not any(line.startswith("senior") for line in way.asked), "nobody had to be asked"


def test_the_first_one_is_free_again_while_the_second_was_silent(
    two, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody looked back at it, and the work stopped although it could have been asked at once."""
    monkeypatch.setattr(get_settings(), "wait_for_free_seconds", 120)
    way = two(ALL)
    way.term.type(FIX)
    task = plan_step(production_db, "change")
    later = datetime.now(UTC) + timedelta(seconds=600)
    monkeypatch.setattr(
        "app.tui.ladder.SeniorPool.unavailable_until",
        lambda _self, name: later if name == way.other else None,
    )
    at = free_again_at(production_db, task)
    assert at is not None and at <= datetime.now(UTC), "now, and not in ten minutes"
    assert way.term.shell._waits_by_itself(task)


class WillNot(Exception):
    """The provider does not want to do this request."""

    status_code = 400
    response = None

    def __init__(self) -> None:
        super().__init__("Your request was blocked because of our content policy")


def test_who_refuses_the_request_is_not_asked_a_second_time(
    two, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both said no for reasons of content, and both were asked once more as if they were busy."""
    monkeypatch.setattr(get_settings(), "wait_for_free_seconds", 120)
    way = two(WillNot(), WillNot(), ALL, ALL)
    way.term.type(FIX)
    out = said(way.term, RUN)
    assert models_of(way.client) == ["big-70b", "other-70b"], out
    assert "AgentOS waits" not in out, out


def test_nobody_waits_for_a_model_that_may_not_read_the_project(
    two, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    way = two(ALL)
    way.term.type(FIX)
    task = plan_step(production_db, "change")
    change_setting(task.project_id, "data_class", "INTERNAL", yes=lambda _question: True)
    assert free_again_at(production_db, task) is None


def test_it_waits_only_once_and_only_if_it_is_soon(
    two, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "wait_for_free_seconds", 120)
    way = two(ALL)
    way.term.type(FIX)
    shell, task = way.term.shell, object()
    soon = datetime.now(UTC) + timedelta(seconds=50)
    monkeypatch.setattr("app.tui.shell.free_again_at", lambda *_, **_k: soon)
    assert shell._waits_by_itself(task) and not shell._waits_by_itself(task)
    shell._waited = False
    monkeypatch.setattr(
        "app.tui.shell.free_again_at", lambda *_, **_k: datetime.now(UTC) + timedelta(seconds=600)
    )
    assert not shell._waits_by_itself(task), "ten minutes are for the person to decide"
    monkeypatch.setattr("app.tui.shell.free_again_at", lambda *_, **_k: soon)
    monkeypatch.setattr(get_settings(), "wait_for_free_seconds", 0)
    assert not shell._waits_by_itself(task), "switched off"
    monkeypatch.setattr("app.tui.shell.free_again_at", lambda *_, **_k: datetime.now(UTC))
    assert not shell._waits_by_itself(task), "also if one is free right now"


def test_a_day_is_too_long_to_wait_for(two) -> None:
    way = two(UsedUp(), UsedUp())
    way.term.type(FIX)
    out = said(way.term, RUN)
    assert not any(line.startswith("later") for line in way.asked), way.asked
    assert any(line.startswith("senior") for line in way.asked) and begun(way.log) == 0, out


def test_every_try_is_kept_with_how_it_ended(two, production_db: Session) -> None:
    way = two(Overloaded(), ALL)
    way.term.type(FIX)
    way.term.type(RUN)
    runs = production_db.query(WorkerRun).order_by(WorkerRun.created_at).all()
    tried = [(run.model_id, run.execution_status, run.error_code) for run in runs][-2:]
    assert tried[0][:2] == ("big-70b", "failed") and tried[0][2], tried
    assert tried[1][:2] == ("other-70b", "completed"), tried
    step = production_db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    chosen = production_db.query(RoutingDecision).filter_by(task_id=step.id).all()
    ended = [(row.outcome_json or {}).get("status") for row in chosen]
    assert "failed" in ended and "answered" in ended, ended
    assert production_db.query(IntegrationProposal).count() == 1


# -- how long to wait for the first sign ---------------------------------------------------------


def seen(db: Session, *seconds: float | None) -> None:
    for value in seconds:
        db.add(ModelUsageSnapshot(
            provider_type="gemini", model_id="m", usage_source="test", confidence="OBSERVED",
            usage_json={"first_sign_seconds": value},
        ))  # fmt: skip
    db.commit()


def test_the_limit_is_learned_from_the_answers_of_the_model(production_db: Session) -> None:
    assert first_sign_limit(production_db, "gemini", "m") == 60, "nobody knows it yet"
    seen(production_db, 24.2, 20.0, 12.0, 11.0, None)
    assert first_sign_limit(production_db, "gemini", "m") == 60, "four are not enough"
    seen(production_db, 21.0)
    assert first_sign_limit(production_db, "gemini", "m") == 60, "quick answers do not lower it"
    seen(production_db, 70.0, 70.0)
    assert first_sign_limit(production_db, "gemini", "m") == pytest.approx(105)
    seen(production_db, *[400.0] * 9)
    assert first_sign_limit(production_db, "gemini", "m") == patience.LONGEST
    assert first_sign_limit(production_db, "gemini", "another") == 60


def test_a_number_of_the_person_counts_as_it_is(
    production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen(production_db, *[100.0] * 6)
    get_settings.cache_clear()
    monkeypatch.setenv("AGENTOS_FIRST_SIGN_SECONDS", "45")
    monkeypatch.setattr(patience, "get_settings", lambda: Settings())
    assert first_sign_limit(production_db, "gemini", "m") == 45
