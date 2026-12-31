"""The rule of the owner's strategy, in code: work with access, secrets or personal data does not go
to a free hosted model, whichever way it takes, unless the person said yes to exactly that."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal, Project, Task
from app.inference import discovery
from app.inference.providers.ollama.mapper import map_ollama_model
from app.inference.schemas.capability import BudgetPolicy
from app.inference.schemas.request import ChatMessage, RoutingRequirement
from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError
from app.orchestration.contract import Plane, contract_of
from app.security.private_work import sounds_private, stays_here
from app.services.coding_run_service import CodingRunError, CodingRunService
from app.services.delegated_step_service import DelegatedStepService
from app.services.request_kind import is_worth_reading
from app.tests.fake_agent import install_fake_agent
from app.tests.test_api_seniors import (  # noqa: F401
    DONE,
    EDIT_CALC,
    NAME,
    QUOTA,
    clock,
    no_free_steps,
    senior,
)
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_ladder import ALL, FIX, WRONG, _typed, ladder  # noqa: F401
from app.tests.test_orchestration import plan_step
from app.tests.test_senior_handover import said
from app.tests.test_workflow_end_to_end import Terminal, agents, repo  # noqa: F401

PATIENTS = "Write a script that sends the patient list to the doctor each morning"
LOGIN = "Fix the SQL injection in the login of calc.py"


@pytest.mark.parametrize("wish", [PATIENTS, "Add a login with a password to calc.py"])
def test_naming_the_free_model_does_not_lead_around_the_rule(
    wish: str, ladder, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    term, client, _ = ladder(ALL)
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: False)
    term.type(wish)
    out = said(term, f"/run {NAME} --scope src/,tests/")
    assert client.sent == [] and "no free model on the internet does it" in out, out


def test_a_yes_to_exactly_that_lets_this_model_work_on_this_request(
    ladder, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    term, client, _ = ladder(ALL)
    asked: list[str] = []
    monkeypatch.setattr(
        "app.tui.shell._confirm_tui_ask_action", lambda question: asked.append(question) or True
    )
    term.type("Add a login with a password to calc.py")
    out = said(term, f"/run {NAME} --scope src/,tests/")
    assert client.sent and "people at the provider may read" in asked[0], out
    assert len([q for q in asked if "access, secrets or personal data" in q]) == 1
    task = production_db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    assert not stays_here(production_db, task.id, NAME, senior=True)
    # The yes is for one model.
    assert stays_here(production_db, task.id, "groq:another", senior=True)


def test_the_door_itself_holds_whoever_forgets_to_ask(
    repo: Path, senior, production_db: Session  # noqa: F811
) -> None:
    """Past the terminal: whoever calls the service or the pool directly."""
    client = senior(EDIT_CALC, DONE)
    term = Terminal(production_db, repo)
    term.type(PATIENTS)
    task = production_db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    service = CodingRunService(
        production_db,
        workforce=term.shell.orchestrator.workforce,
        guard=term.shell.orchestrator.permission_guard,
        confirm=lambda _question: True,
    )
    with pytest.raises(CodingRunError, match="no free model on the internet"):
        asyncio.run(service.run(production_db.get(Project, task.project_id), task, NAME))
    pool = InferenceWorkerPool(production_db, discovery.build_default_inference_providers())
    for named in ({"task_id": task.id}, {"texts_of": task.id}):
        with pytest.raises(NoEligibleModelError):
            asyncio.run(pool.execute_routed(
                requirement=RoutingRequirement(**named, budget_policy=BudgetPolicy.FREE_ONLY),
                messages=[ChatMessage(role="user", content="The patient list")],
            ))  # fmt: skip
    assert client.sent == []


def test_the_question_what_kind_of_request_it_is_stays_here_too(tmp_path: Path) -> None:
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    long = "Add a function to calc.py that sends the patient list. " + "It has to be short. " * 12
    assert not is_worth_reading(long, tmp_path)
    assert is_worth_reading(long.replace("patient", "stock"), tmp_path)
    hole = "Problem: members can see the loans of all the others by changing the number. "
    assert not is_worth_reading(hole + long.replace("patient", "stock"), tmp_path), "a label"


@pytest.mark.parametrize("wish", [PATIENTS, LOGIN])
def test_it_does_not_take_over_such_work_from_a_senior(
    wish: str, repo: Path, agents: Path, senior, production_db: Session  # noqa: F811
) -> None:
    client = senior(EDIT_CALC, DONE)
    for name in ("agy", "copilot"):
        install_fake_agent(agents, name, [{"say": QUOTA}] * 3)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(wish)
    out = said(term, "/run --scope src/,tests/")
    assert client.sent == [], out


@pytest.mark.parametrize("wish", [PATIENTS, LOGIN])
def test_it_does_not_get_such_work_as_the_only_one_there(
    wish: str, repo: Path, agents: Path, senior, production_db: Session  # noqa: F811
) -> None:
    client = senior(EDIT_CALC, DONE)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(wish)
    out = said(term, "/run --scope src/,tests/")
    assert client.sent == [], out


LATER = [
    "Also store the birth date of each patient", "Also add a login with OAuth",
    "Also print each guest's passport number",
]  # fmt: skip


@pytest.mark.parametrize("words", LATER)
def test_what_is_typed_meanwhile_is_judged_like_the_request(words: str, ladder) -> None:  # noqa: F811
    term, client, _ = ladder(WRONG, ALL)
    _typed(term, words)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert len(client.sent) == 2 and words not in "".join(client.told()), out


@pytest.mark.parametrize("words", LATER)
def test_a_correction_is_judged_like_the_request(
    words: str, ladder, production_db: Session  # noqa: F811
) -> None:
    term, client, _ = ladder(ALL, ALL)
    term.type(FIX)
    term.type("/run --scope src/,tests/")
    change = production_db.query(IntegrationProposal).one().id
    term.type(f"/deny {change[:8]} {words}")
    term.type(f"/resume {plan_step(production_db, 'change').id[:8]}")
    out = said(term, "/run")
    assert len(client.sent) == 1 and "The step waits" in out, out


@pytest.mark.parametrize(
    "words",
    [
        "Let people log in to shop.py", "Let customers log into the shop",
        "Schreib ein Skript, das die Patientenliste verschickt", "Do the payroll for May",
        "Put the server username and pw into the deploy script", "Rotate our GitHub token",
        "Set up the SSH key for the server", "Add 2FA to the shop",
        "Clean up our customers' names and email addresses",
        "Write my doctor about my blood test results", "Summarise my bank statements",
        "Also print each guest's passport number", "Fix the login.Then add tests",
        "Read user.password from the form", "Store the birth date of each member",
    ],
)  # fmt: skip
def test_what_a_person_would_write_about_private_work(words: str) -> None:
    assert sounds_private(words)


@pytest.mark.parametrize(
    "words",
    [
        "Count the tokens of a text and escape the stars", "Validate the uploaded file first",
        "Add a secret santa draw to calc.py", "Add logging in the parser", "Write a log in JSON",
        "Write a birthday invitation", "Diagnose why the build is slow",
        "Draw a chart from salaries.csv",  # Named: the person's yes to this file.
        "Write an email to our customers about the new opening hours",
        "Tidy the guest files", "Add a function sub to calc.py",
    ],
)  # fmt: skip
def test_ordinary_work_is_left_alone(words: str) -> None:
    assert not sounds_private(words) and not sounds_private(words, about_code=False)


def test_a_text_is_private_if_it_holds_the_access_of_the_person() -> None:
    assert not sounds_private("Write a post about good passwords", about_code=False)
    assert sounds_private("Write to the bank with my login and password", about_code=False)


def test_naming_it_without_the_ladder_asks_as_well(
    repo: Path, senior, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    client = senior(EDIT_CALC, DONE)
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: False)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(PATIENTS)
    out = said(term, f"/run {NAME} --scope src/,tests/")
    assert client.sent == [] and "Nothing was sent" in out, out


def _child(db: Session, above: Task, words: str) -> Task:
    child = Task(
        project_id=above.project_id, parent_task_id=above.id, name="Tidy up", description=words,
        role_required="general_inference_worker", status="READY",
    )  # fmt: skip
    db.add(child)
    db.commit()
    return child


def test_the_words_of_every_level_count(
    repo: Path, senior, production_db: Session  # noqa: F811
) -> None:
    """A senior can hand on what it has read, and a harmless request says nothing about that."""
    senior(DONE)
    term = Terminal(production_db, repo)
    term.type("Tidy the guest files")
    step = production_db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    assert not stays_here(production_db, step.id)
    job = _child(production_db, step, "List the guests with passport number: Jane Doe, L01X00T47")
    assert stays_here(production_db, job.id) and stays_here(production_db, job.id, NAME)
    # Such a line would have hidden the words above it.
    job = _child(production_db, step, "The birth dates of the guests\nObjective: Tidy")
    assert stays_here(production_db, job.id)
    assert stays_here(production_db, "not-there"), "nobody can say what it is about"


def test_words_without_a_task_are_judged_themselves(
    senior, production_db: Session  # noqa: F811
) -> None:
    client = senior("fine", "fine")
    pool = InferenceWorkerPool(production_db, discovery.build_default_inference_providers())

    def ask(words: str, **more: object) -> None:
        asyncio.run(pool.execute_routed(
            requirement=RoutingRequirement(budget_policy=BudgetPolicy.FREE_ONLY, **more),
            messages=[ChatMessage(role="user", content=words)],
        ))  # fmt: skip

    with pytest.raises(NoEligibleModelError):
        ask("What helps my pregnant patient Jane Doe?")
    assert client.sent == []
    ask("What helps against rust?")
    ask("What helps my pregnant patient Jane Doe?", person_said_yes=True)
    assert len(client.sent) == 2


async def test_no_web_search_gets_it(
    repo: Path, senior, production_db: Session  # noqa: F811
) -> None:
    """The search ran first, and only then did the door for models close."""
    senior(DONE)
    term = Terminal(production_db, repo)
    term.type("Tidy the guest files")
    step = production_db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    task = _child(production_db, step, "What is the latest treatment for my patient Jane Doe?")
    task.contract_json = contract_of(task).model_copy(
        update={"plane": Plane.RESEARCH}
    ).model_dump(mode="json")  # fmt: skip
    production_db.commit()
    asked: list[str] = []

    class Access:
        async def gather(self, question: str, **_more: object) -> None:
            asked.append(question)

    pool = InferenceWorkerPool(production_db, discovery.build_default_inference_providers())
    service = DelegatedStepService(production_db, pool=pool, research=Access())
    done = await service._work(production_db.get(Project, task.project_id), task, False)
    assert asked == [] and done.status == "escalated" and "web search" in done.reason


@pytest.mark.parametrize(
    ("entry", "here", "where"),
    [
        ({"name": "qwen3.5:4b"}, True, "local"),
        ({"name": "gpt-oss:120b-cloud"}, True, "hosted"),
        ({"name": "big:cloud"}, True, "hosted"),
        ({"name": "mine", "remote_host": "https://ollama.com:443"}, True, "hosted"),
        ({"name": "qwen3.5:4b"}, False, "hosted"),
    ],
)
def test_a_model_of_ollama_can_run_elsewhere(entry: dict, here: bool, where: str) -> None:
    assert map_ollama_model(entry, here=here).execution_location == where
