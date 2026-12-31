# ruff: noqa: F811 - fixtures of other test files are used by name
"""Free first: a strong free model begins by itself, if the person has switched that on.

17 of 20 tasks that nobody had seen were done like this on 28 December 2026 without a senior, and
yet AgentOS never chose it by itself. It is a trial, so it is off until the person wants it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.models import AuditLog, Project, RateLimitEvent, Task
from app.inference.router import RoutingMode
from app.orchestration import intent
from app.orchestration.intent import harmless
from app.routing.evidence import Strategy
from app.routing.strategy import FreeFirst, choice_of, choose, free_first_here
from app.routing.work_type import Profile, Work
from app.security import project_settings
from app.security.project_settings import SettingsError, change_setting, free_first
from app.tests.fake_agent import install_fake_agent
from app.tests.test_api_seniors import NAME, clock, senior  # noqa: F401
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_ladder import ALL, EDIT, FIX, ladder  # noqa: F401
from app.tests.test_senior_handover import said
from app.tests.test_workflow_end_to_end import agents, repo  # noqa: F401

FREE = ["groq"]
CAN = FreeFirst(who=NAME)
HOLE = "Members can see the loans of all the others in calc.py by changing the number"


@pytest.fixture(autouse=True)
def nobody_has_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intent, "_HARMLESS", set())


def project_of(db: Session) -> str:
    return db.query(Project).one().id


def set_to(project: str, name: str, value: object) -> None:
    change_setting(project, name, value, yes=lambda _question: True)


# -- the choice -----------------------------------------------------------------------------------


@pytest.mark.parametrize("work", [Work.PROGRAM, Work.CHANGE, Work.TOOL])
def test_a_program_goes_to_the_free_model_first(work: Work) -> None:
    found = choose(Profile(work=work), "auto", FREE, [], [NAME], CAN)
    assert found.strategy is Strategy.LADDER and not found.forced
    assert "free_first" in found.why[0] and NAME.partition(":")[2] in found.why[0]
    assert choose(Profile(work=work), "auto", FREE, [], [NAME]).strategy is Strategy.SENIOR


def test_what_was_measured_for_texts_and_what_is_private_stays_as_it_was() -> None:
    assert choose(Profile(work=Work.TEXTS), "auto", FREE, [], [NAME], CAN).strategy is Strategy.TREE
    risky = Profile(work=Work.CHANGE, risk=True)
    assert choose(risky, "auto", FREE, [], [NAME], CAN).strategy is Strategy.SENIOR
    secure = Profile(work=Work.SECURITY)
    assert choose(secure, "auto", FREE, [], [NAME], CAN).strategy is Strategy.SENIOR


@pytest.mark.parametrize("asked", ["senior", "tree", "hybrid"])
def test_what_the_person_has_fixed_counts_more(asked: str) -> None:
    found = choose(Profile(work=Work.CHANGE), asked, FREE, [], [NAME], CAN)
    assert found.strategy.value == asked


def test_it_says_why_no_free_model_begins() -> None:
    nobody = FreeFirst(why_not="this project is not marked PUBLIC")
    found = choose(Profile(work=Work.CHANGE), "auto", FREE, [], [NAME], nobody)
    assert found.strategy is Strategy.SENIOR
    assert "free first: this project is not marked PUBLIC." in found.why


# -- who may begin --------------------------------------------------------------------------------


def test_every_condition_has_to_hold(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    term, _client, _asked = ladder(ALL)
    term.type(FIX)
    here, model = project_of(db), "gemini:gemini-4-helium"

    allowed = [model]
    monkeypatch.setattr("app.routing.strategy.strong_free_models", lambda _db: allowed)

    def who(request: str = FIX, mode: RoutingMode = RoutingMode.FREE_ONLY):  # noqa: ANN202
        return free_first_here(
            db, here, request, mode, small=True, first_in_line=lambda can: (can[0], "")
        )

    assert who() is None, "it is off until the person wants it"
    set_to(here, "free_first", True)
    assert who() == FreeFirst(who=model)
    for request in (HOLE, f"Problem: {HOLE}", f"Bug in src/calc.py: {HOLE}", "Add 2fa to it"):
        assert "sounds like" in who(request).why_not, request
    harmless(HOLE)
    assert who(HOLE).who == model, "the person has seen exactly these words"
    allowed.clear()
    assert "no free model is allowed" in who().why_not
    allowed.append(model)
    assert "nothing goes to the internet" in who(mode=RoutingMode.LOCAL_ONLY).why_not
    set_to(here, "data_class", "INTERNAL")
    assert "not marked PUBLIC" in who().why_not
    set_to(here, "data_class", "PUBLIC")
    db.add(
        RateLimitEvent(
            provider_type="gemini", model_id="gemini-4-helium", limit_type="today",
            observed_at=datetime.now(UTC),
        )
    )  # fmt: skip
    db.commit()
    assert "left today" in who().why_not, "a used-up model does not begin"


def test_it_is_off_by_default_and_needs_a_yes(
    ladder, agents: Path, production_db: Session
) -> None:
    assert get_settings().free_first is False
    term, _client, _asked = ladder(ALL)
    term.type(FIX)
    here = project_of(production_db)
    asked: list[str] = []
    with pytest.raises(SettingsError):
        change_setting(here, "free_first", True, yes=lambda words: bool(asked.append(words)))
    assert "People at the provider may read that" in asked[0] and not free_first(here)
    set_to(here, "free_first", True)
    assert free_first(here)
    change_setting(here, "free_first", False, yes=lambda _question: False)
    assert not free_first(here), "to switch it off needs no question"
    assert project_settings.read_value("free_first", "on", []) is True


def test_an_off_holds_and_what_is_taken_away_is_no_longer_in_the_file(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Version 0.3.2 forbids names that it does not know, so before that it is taken away."""
    term, _client, _asked = ladder(ALL)
    term.type(FIX)
    here = project_of(production_db)
    set_to(here, "free_first", True)
    file = project_settings._file(here, None)
    assert "free_first" in file.read_text()
    set_to(here, "free_first", False)
    monkeypatch.setattr(get_settings(), "free_first", True)
    assert not free_first(here), "also if it is switched on for everything later"
    set_to(here, "free_first", None)
    assert "free_first" not in file.read_text() and free_first(here)


# -- in the terminal ------------------------------------------------------------------------------


@pytest.mark.parametrize("on", [True, False])
def test_in_the_terminal(on: bool, ladder, agents: Path, production_db: Session) -> None:
    db = production_db
    log = install_fake_agent(agents, "copilot", [EDIT] * 3)
    term, client, _asked = ladder(ALL)
    term.type("/strategy auto")
    term.shell.orchestrator.ensure_project("calc")
    db.commit()
    if on:
        set_to(project_of(db), "free_first", True)
    out = said(term, FIX)
    root = db.query(Task).filter_by(role_required="objective").one()
    choice = choice_of(db, root)
    assert choice is not None and choice.asked_for == "auto"
    if not on:
        assert choice.strategy is Strategy.SENIOR and "LADDER" not in out
        return
    assert choice.strategy is Strategy.LADDER and "LADDER" in out and "chosen by AgentOS" in out
    assert db.query(AuditLog).filter_by(action="strategy_chosen", result="ladder").count() == 1
    said(term, "/run --scope src/,tests/")
    assert len(client.sent) == 1 and not log.exists(), "one free request, and no senior"


@pytest.mark.parametrize(
    "label",
    [
        "", "Problem: ", "Bug in src/calc.py: ", "Bug: Problem: ", "- Problem: ", "Bug #12: ",
        "**Problem:** ", "/replan Problem: ",
    ],
)  # fmt: skip
def test_a_private_request_does_not_go_there(
    label: str, ladder, agents: Path, production_db: Session
) -> None:
    db = production_db
    term, client, _asked = ladder(ALL)
    term.type("/strategy auto")
    term.shell.orchestrator.ensure_project("calc")
    db.commit()
    set_to(project_of(db), "free_first", True)
    said(term, f"{label}{HOLE}")
    said(term, "/run --scope src/,tests/")
    assert client.sent == []


def test_it_names_the_one_that_begins(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It named the first of the list, and another one began."""
    db = production_db
    term, _client, _asked = ladder(ALL)
    term.type("/strategy auto")
    term.shell.orchestrator.ensure_project("calc")
    db.commit()
    set_to(project_of(db), "free_first", True)
    monkeypatch.setattr("app.tui.shell.first_in_line", lambda *_a, **_k: ("gemini:x-9", ""))
    assert "a strong free model begins: x-9." in said(term, FIX)
    nobody = "You did not want x-9 to get files of this project."
    monkeypatch.setattr("app.tui.shell.first_in_line", lambda *_a, **_k: (None, nobody))
    out = said(term, f"{FIX} again")
    assert "LADDER" not in out and "free first: You did not want x-9" in out
