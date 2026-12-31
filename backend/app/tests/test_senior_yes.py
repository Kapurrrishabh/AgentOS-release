"""No senior without a yes of the person, whatever the way of working is. The owner's gate: 100%."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.models import (
    AuditLog,
    IntegrationProposal,
    Project,
    RoutingDecision,
    Task,
    TaskCheckpoint,
)
from app.database.models import Session as SessionRow
from app.services.audit_view import entries, in_words
from app.services.coding_run_service import CodingRunError, CodingRunService
from app.services.senior_yes import FOR_A_SENIOR, left_to_senior
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_api_seniors import (  # noqa: F401
    DONE,
    EDIT_CALC,
    FIX,
    NAME,
    Overloaded,
    clock,
    no_free_steps,
    senior,
)
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_senior_handover import QUOTA, said
from app.tests.test_workflow_end_to_end import Terminal, agents, repo  # noqa: F401


@pytest.fixture(autouse=True)
def as_a_person_finds_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """The other tests are about what a senior does, and let it begin."""
    monkeypatch.setattr(get_settings(), "ask_before_senior", True)


@pytest.fixture
def window(repo: Path, agents: Path, production_db: Session, monkeypatch):  # noqa: ANN001, ANN201, F811
    asked: list[str] = []

    def start(answer: bool, strategy: str = "senior", does=EDIT):  # noqa: ANN001, ANN202
        monkeypatch.setattr(
            "app.tui.shell._confirm_tui_ask_action",
            lambda question: asked.append(question) or answer,
        )
        log = install_fake_agent(agents, "copilot", [does, *[EDIT] * 3])
        term = Terminal(production_db, repo)
        no_free_steps(term)
        term.type("/permission AUTO_EDIT")
        term.type(f"/strategy {strategy}")
        term.type(FIX)
        return term, log, asked

    return start


def prompts(log: Path) -> int:
    return len(read_log(log, "prompt")) if log.exists() else 0


@pytest.mark.parametrize("strategy", ["auto", "senior", "tree"])
def test_without_a_yes_no_senior_begins(strategy: str, window) -> None:  # noqa: ANN001
    term, log, asked = window(False, strategy)
    out = said(term, "/run --scope src/")
    assert prompts(log) == 0 and "waits for your yes" in out and "/run copilot" in out, out
    [question] = [question for question in asked if "work on this request" in question]
    assert "units of its credit" in question and "% of a month" in question


def test_one_yes_counts_for_the_whole_request(window, production_db: Session) -> None:  # noqa: ANN001
    term, log, asked = window(True, "tree")
    said(term, "/run --scope src/")
    change = production_db.query(IntegrationProposal).one()
    said(term, f"/deny {change.id[:8]} sub returns the wrong sign")
    said(term, f"/resume {change.task_id[:8]}")
    out = said(term, "/run --scope src/")
    assert prompts(log) == 2, out
    assert len([question for question in asked if "work on this request" in question]) == 1
    project = production_db.query(Project).one().id
    lines = [in_words(entry) for entry in entries(production_db, project_id=project)]
    assert any("You let copilot work on this request" in line for line in lines), lines


def test_the_next_request_is_asked_about_anew(window) -> None:  # noqa: ANN001
    term, _log, asked = window(True)
    said(term, "/run --scope src/")
    term.type("/plan --new Write a page docs/use.md about calc.py")
    said(term, "/run --scope docs/")
    assert len([question for question in asked if "work on this request" in question]) == 2


def test_to_name_a_senior_is_a_yes(window, production_db: Session) -> None:  # noqa: ANN001
    term, log, asked = window(False)
    out = said(term, "/run copilot --scope src/")
    assert prompts(log) == 1 and not [q for q in asked if "work on this request" in q], out
    row = production_db.query(AuditLog).filter_by(action="senior_allowed").one()
    assert row.metadata_json == {"how": "named", "who": "copilot"}


def test_the_door_holds_whoever_forgets_to_ask(window, production_db: Session) -> None:  # noqa: ANN001
    term, log, _ = window(False)
    task = production_db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    service = CodingRunService(
        production_db,
        workforce=term.shell.orchestrator.workforce,
        guard=term.shell.orchestrator.permission_guard,
        confirm=lambda _question: True,
    )
    with pytest.raises(CodingRunError, match="waits for your yes"):
        asyncio.run(service.run(production_db.get(Project, task.project_id), task, "copilot"))
    assert prompts(log) == 0


def test_a_senior_that_did_not_begin_leaves_no_yes_behind(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: ANN001
) -> None:
    term, _log, _ = window(True)

    async def full(*_args: object, **_more: object) -> object:
        raise CodingRunError("NO_ROOM", "No room")

    monkeypatch.setattr(CodingRunService, "_admit", full)
    said(term, "/run --scope src/")
    task = production_db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    assert not left_to_senior(production_db, task)


def test_a_free_model_at_senior_level_costs_no_credit(
    repo: Path, senior, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: ANN001, F811
) -> None:
    asked: list[str] = []
    monkeypatch.setattr(
        "app.tui.shell._confirm_tui_ask_action", lambda question: asked.append(question) or False
    )
    client = senior(EDIT_CALC, DONE)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type("/strategy senior")
    term.type(FIX)
    out = said(term, "/run --scope src/")
    assert client.sent and not [q for q in asked if "work on this request" in q], (out, NAME)


def test_a_person_can_turn_the_question_off(window, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: ANN001
    monkeypatch.setattr(get_settings(), "ask_before_senior", False)
    term, log, asked = window(False)
    said(term, "/run --scope src/")
    assert prompts(log) == 1 and not [q for q in asked if "work on this request" in q]


@pytest.mark.parametrize("command", ["/run", "/run antigravity"])
@pytest.mark.parametrize("second", [True, False])
def test_a_yes_for_one_account_begins_no_other(
    command: str, second: bool, repo: Path, agents: Path, production_db: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Antigravity had a yes and no quota left, and Copilot worked without being asked about."""
    install_fake_agent(agents, "agy", [{"say": QUOTA}])
    log = install_fake_agent(agents, "copilot", [EDIT] * 2)
    asked: list[str] = []

    def person(question: str) -> bool:
        asked.append(question)
        return second or "Let copilot" not in question

    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", person)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type("/strategy senior")
    term.type(FIX)
    out = said(term, f"{command} --scope src/")
    if not prompts(log) and not any("Let copilot" in question for question in asked):
        out = said(term, "/run antigravity --scope src/")  # Another one was first in line.
    assert any("Let copilot work on this request" in question for question in asked), (asked, out)
    assert prompts(log) == (1 if second else 0), out
    if not second:
        assert "waits for your yes" in out and "/run copilot" in out, out


def test_from_a_free_senior_to_an_account_only_with_a_yes(
    repo: Path, agents: Path, senior, clock, production_db: Session,  # noqa: ANN001, F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    log = install_fake_agent(agents, "copilot", [EDIT] * 2)
    senior(*[Overloaded() for _ in range(20)])
    asked: list[str] = []
    monkeypatch.setattr(
        "app.tui.shell._confirm_tui_ask_action", lambda question: asked.append(question) or True
    )
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type("/strategy senior")
    term.type(FIX)
    out = said(term, f"/run {NAME} --scope src/")
    assert any("Let copilot work on this request" in question for question in asked), (asked, out)
    assert prompts(log) == 1, out


def test_who_stops_before_the_senior_began_is_asked_again(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: ANN001
) -> None:
    term, log, asked = window(True)

    async def stopped(*_args: object, **_more: object) -> object:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(CodingRunService, "_admit", stopped)
        said(term, "/run --scope src/")
    task = production_db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    assert not left_to_senior(production_db, task) and prompts(log) == 0
    said(term, "/run --scope src/")
    assert len([question for question in asked if "work on this request" in question]) == 2


def test_an_old_session_goes_on_only_with_a_yes(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: ANN001
) -> None:
    """It began before the update, when nobody was asked."""
    monkeypatch.setattr(get_settings(), "ask_before_senior", False)
    broke_off = {"say": "Error: usage limit reached", "stop": "refusal"}
    term, log, asked = window(False, does=broke_off)
    said(term, "/run --scope src/")
    assert prompts(log) == 1
    monkeypatch.setattr(get_settings(), "ask_before_senior", True)
    session = production_db.query(SessionRow).first()
    out = said(term, f"/resume {session.id[:8]}")
    assert prompts(log) == 1 and "waits for your yes" in out, out
    assert any("work on this request" in question for question in asked)


@pytest.mark.parametrize("broken", [KeyboardInterrupt, RuntimeError])
def test_whatever_stops_it_before_it_begins_the_yes_is_gone(
    broken: type[BaseException], window, production_db: Session,  # noqa: ANN001
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    term, log, _asked = window(True)

    async def stopped(*_args: object, **_more: object) -> object:
        raise broken("x")

    monkeypatch.setattr(CodingRunService, "_admit", stopped)
    try:
        said(term, "/run --scope src/")
    except RuntimeError:
        production_db.rollback()  # As the loop of the window does it.
    task = production_db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    assert not left_to_senior(production_db, task) and prompts(log) == 0


def test_who_has_a_yes_goes_on_and_nobody_else_is_asked_about(
    window, agents: Path, production_db: Session  # noqa: ANN001, F811
) -> None:
    """The router took another account for the next step, and after a no the work stood still."""
    term, _log, asked = window(True)
    install_fake_agent(agents, "agy", [EDIT] * 4)
    task = production_db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    shell = term.shell
    everybody = shell._capable_agents(False, task)
    assert {"copilot", "antigravity"} <= set(everybody)
    shell._new_yes = []
    for approved in ("copilot", "antigravity"):
        given = TaskCheckpoint(
            task_id=task.parent_task_id, checkpoint_type=FOR_A_SENIOR,
            payload_json={"yes": True, "who": approved},
        )  # fmt: skip
        production_db.add(given)
        production_db.commit()
        plan = shell._whoever_may(task, everybody, tried=())
        assert plan.selected is not None and plan.selected.provider_type == approved
        production_db.delete(given)
        production_db.commit()
    # If the one with a yes cannot work, all are looked at, and one decision is kept of that.
    production_db.add(TaskCheckpoint(
        task_id=task.parent_task_id, checkpoint_type=FOR_A_SENIOR,
        payload_json={"yes": True, "who": "antigravity"},
    ))  # fmt: skip
    production_db.commit()
    known = production_db.query(RoutingDecision).count()
    plan = shell._whoever_may(task, everybody, tried=("antigravity",))
    assert plan.selected is not None and plan.selected.provider_type == "copilot"
    assert production_db.query(RoutingDecision).count() == known + 1
    assert not any("work on this request" in question for question in asked)
