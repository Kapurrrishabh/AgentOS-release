"""The person can say that a request is harmless. It holds for exactly that request and no other.

Three tries before this one sent real reports of security holes to a free model. Their sentences
are in here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import AuditLog, Task
from app.orchestration import intent
from app.orchestration.contract import contract_of
from app.orchestration.intent import harmless, security_signals
from app.security.private_work import stays_here
from app.tests.test_api_seniors import clock, senior  # noqa: F401
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_ladder import ALL, begun, ladder  # noqa: F401
from app.tests.test_ladder_failures import EDIT, install_fake_agent
from app.tests.test_orchestration import plan_step
from app.tests.test_senior_handover import said
from app.tests.test_workflow_end_to_end import agents, repo  # noqa: F401
from app.tui import shell

WISH = "Guests may ask for a difference now. Add a function sub that subtracts to calc.py"
RUN = "/run --scope src/,tests/"


@pytest.fixture(autouse=True)
def nobody_has_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intent, "_HARMLESS", set())


@pytest.fixture
def ask(ladder, agents: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN001, ANN201, F811
    """A window on the ladder with a person who answers this question, and else stops."""
    log = install_fake_agent(agents, "copilot", [EDIT] * 3)

    def start(answer: str | None, words: str, *answers: str):  # noqa: ANN202
        term, client, _asked = ladder(*(answers or (ALL,)), picks="stop")
        seen: list[str] = []
        usual = shell.choose

        def person(question: str, choices: object, **more: object) -> str | None:
            if "Who should do it?" in question:
                seen.append(question)
                return answer
            return usual(question, choices, **more)

        monkeypatch.setattr("app.tui.shell.choose", person)
        term.type(words)
        return term, client, seen, log

    return start


def sent(client) -> str:  # noqa: ANN001
    return json.dumps(client.sent, default=str)


@pytest.mark.parametrize("answer", [None, "SENIOR"])
def test_without_a_clear_answer_no_free_model_gets_it(answer: str | None, ask) -> None:
    term, client, seen, log = ask(answer, WISH)
    out = said(term, RUN)
    assert len(seen) == 1 and client.sent == [] and begun(log) == 0, out


def test_the_free_model_does_what_the_person_calls_harmless(
    ask, repo: Path, production_db: Session  # noqa: F811
) -> None:
    term, client, seen, log = ask("FREE", WISH)
    shown = " ".join(term.shell.console.file.getvalue().replace("|", " ").split())
    assert WISH in shown, "nobody can call harmless what they have not seen"
    out = said(term, RUN)
    assert "did the whole task in 1 answer" in out and len(seen) == 1 and begun(log) == 0, out
    assert "ask for a difference" in sent(client)
    assert contract_of(plan_step(production_db, "change")).risk != "high"
    row = production_db.query(AuditLog).filter_by(action="private_work_question").one()
    assert row.result == "FREE" and row.actor_type == "human_cli"


def test_personal_words_go_out_after_that_answer_too(ask) -> None:
    words = "The sign in the farm shop needs a sum for the tax return. Add sub to calc.py"
    term, client, seen, _log = ask("FREE", words)
    out = said(term, RUN)
    assert len(seen) == 1 and "did the whole task in 1 answer" in out, out
    assert "tax return" in sent(client)


@pytest.mark.parametrize(
    "later",
    [
        "Members can see the loans in calc.py of all the others by changing the number. Repair it.",
        "Visitors can delete every loan by changing the number. Repair it.",
    ],
)
def test_the_answer_holds_for_no_other_request(later: str) -> None:
    harmless("Members can see the loans in calc.py")
    assert not security_signals("Members can see the loans in calc.py")
    assert security_signals(later)


@pytest.mark.parametrize(
    ("around", "judged"),
    [
        ("Make the Change\nWrite the code.\nObjective: {}", False),
        ("Make the Change\nWrite the code.\nObjective: {}\nBut: call it minus", False),
        ("{}\nBut: visitors can delete every loan by changing the number", True),
        ("Make the Change\nObjective: {}\nBut: visitors can open every invoice", True),
        ("Repair the SQL injection.\nObjective: {}", True),
        ("{} And visitors can open every invoice.", True),
        ("Visitors can open every invoice. {}", True),
        ("{}\nVisitors can open every invoice.", True),
        ("Make the Change\nObjective: {} of all the others", True),
        ("Make the Change\nObjective: As {}", True),
    ],
)
def test_all_around_the_request_is_judged(around: str, judged: bool) -> None:
    words = "Guests may see the loans in calc.py"
    harmless(words)
    assert bool(security_signals(around.format(words))) is judged


def test_a_remark_in_the_middle_that_ends_with_a_question_hides_nothing() -> None:
    words = (
        "Add a page for loans and members can see the loans of others.\n"
        "But: is that all right?\nKeep the rest."
    )
    assert security_signals(words)


def test_a_yes_for_a_wish_opens_nothing_for_private_things_that_come_later(
    ask, production_db: Session
) -> None:
    """The step stayed open for all strong models when a job brought data of a patient along."""
    ask("FREE", WISH)
    step = plan_step(production_db, "change")
    assert not stays_here(production_db, step.id, "groq:big-70b")
    production_db.add(Task(
        project_id=step.project_id, parent_task_id=step.id, name="Look", status="READY",
        description="Write that patient Jane Doe has cancer", role_required="making",
    ))  # fmt: skip
    production_db.commit()
    assert stays_here(production_db, step.id, "groq:big-70b")


def test_nobody_is_asked_about_an_ordinary_request_or_without_the_ladder(ask) -> None:
    term, _client, seen, _log = ask("FREE", "Add a function sub that subtracts to calc.py")
    assert seen == []
    term.type("/strategy senior")
    term.type("/plan --new Guests may ask for a product now. Add mul to calc.py")
    assert seen == [], "there no free model would do it anyway"


def test_what_is_too_long_to_be_read_is_not_asked_about(ask) -> None:
    long = WISH + " Leave the rest as it is, please." * 400
    _term, client, seen, _log = ask("FREE", long)
    assert seen == [] and client.sent == []
