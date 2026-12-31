"""What a job, a step or a remark tells of somebody stays here, wherever it was written.

The holes a reviewer found on 27 December 2026 after the rule had been loosened: each was shown
with the words in a request to the internet.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.credentials.manager import CredentialManager
from app.database.models import Lesson, Project, Task, TaskCheckpoint, TaskDependency
from app.delegation.service import DelegationRequest, DelegationService
from app.inference import discovery
from app.inference.mock_provider import MockInferenceProvider
from app.inference.registry import InferenceModelRegistry
from app.inference.schemas.capability import BudgetPolicy, RoutingMode
from app.inference.schemas.request import ChatMessage, RoutingRequirement
from app.inference.worker_pool import InferenceWorkerPool
from app.mcp.auth import ALL_MCP_SCOPES, MCPAuthManager
from app.mcp.server import AgentOSMCPServer
from app.memory.issues import report_issue
from app.security.private_work import sounds_private, stays_here
from app.services.delegated_step_service import DelegatedStepService
from app.services.lessons import learn, lessons_for
from app.services.private_files import PrivateFiles
from app.tests.test_data_policy import (  # noqa: F401
    FIX,
    agents,
    home,
    nobody_has_said_it,
    prepared_home,
    repo,
    senior,
    step_of,
    window,
)
from app.tests.test_stage0r2_security_remediation import InMemoryTestKeyring
from app.workforce.workflows import WorkflowEngine, builtin_workflows

ANSWER = json.dumps({"summary": "ok", "answer": "calc.py adds two numbers with add"})


@pytest.fixture
def out_there(window, production_db: Session):  # noqa: ANN001, ANN201, F811
    """A public project, and everything that a pretend provider on the internet was sent."""
    _term, client, _ = window(FIX, "PUBLIC", *[ANSWER] * 12)
    client.sent.clear()
    return lambda: json.dumps(client.sent, default=str)


def pool_of(db: Session, here: MockInferenceProvider | None = None) -> InferenceWorkerPool:
    adapters = discovery.build_default_inference_providers()
    registry = InferenceModelRegistry(db)
    if here is not None:
        for model in asyncio.run(here.discover_models()):
            registry.upsert_model(model)
        adapters = {**adapters, "ollama": here}
    return InferenceWorkerPool(db, adapters, registry=registry)


def server_of(db: Session, pool: InferenceWorkerPool) -> AgentOSMCPServer:
    keys = CredentialManager(db, keyring_backend=InMemoryTestKeyring(), allow_test_backend=True)
    context = MCPAuthManager(db, credential_manager=keys).issue_capability(
        client_id="codex", project_id=step_of(db).project_id, scopes=set(ALL_MCP_SCOPES),
        ttl_seconds=600,
    )  # fmt: skip
    return AgentOSMCPServer(db, auth_context=context, credential_manager=keys, worker_pool=pool)


def text_step(db: Session, wish: str = "Write a page for guests") -> Task:
    step = step_of(db)
    root = db.get(Task, step.parent_task_id)
    root.description, step.description = wish, f"Make the result.\nObjective: {wish}"
    step.contract_json = {**(step.contract_json or {}), "about_code": False}
    db.commit()
    return step


def job(db: Session, above: Task, words: str) -> str:
    row = Task(
        project_id=above.project_id, parent_task_id=above.id, name="Write", description=words,
        role_required="making", status="READY",
    )  # fmt: skip
    db.add(row)
    db.commit()
    return row.id


def test_a_workflow_of_the_person_can_tell_of_somebody(
    out_there, repo: Path, production_db: Session  # noqa: F811
) -> None:
    engine = WorkflowEngine(production_db, repo)
    draft = engine.propose_custom_workflow(
        "Read src/calc.py and explain it for the patient Jane Doe who was diagnosed with cancer"
    )
    engine.save_custom_workflow(draft, approved=True)
    project = production_db.query(Project).one()
    first = engine.instantiate_workflow(project.id, draft.id, "Explain what add does in calc.py")[0]
    assert stays_here(production_db, first.id)
    asyncio.run(DelegatedStepService(production_db, pool_of(production_db)).run(project, first))
    assert "Jane Doe" not in out_there() and "cancer" not in out_there()


def test_what_an_agent_said_in_the_step_above_does_not_go_along(
    out_there, production_db: Session
) -> None:
    step = step_of(production_db)
    step.description = (
        "Review the whole change. The agent that did the work said: it prints the diagnosis of "
        f"patient Jane Doe\nObjective: {FIX}"
    )
    production_db.commit()
    service = DelegationService(production_db, worker_pool=pool_of(production_db))
    asyncio.run(service.delegate_and_execute(DelegationRequest(
        parent_task_id=step.id, title="Look at calc.py", description="What does add do?",
        task_type="code_explanation", relevant_files=["src/calc.py"],
    )))  # fmt: skip
    assert "Jane Doe" not in out_there()


@pytest.mark.parametrize("about_code", [False, True])
def test_below_a_job_that_was_done_here_nothing_goes_out(
    about_code: bool, out_there, production_db: Session
) -> None:
    step = step_of(production_db)
    step.contract_json = {**(step.contract_json or {}), "about_code": about_code}
    production_db.commit()
    here = MockInferenceProvider("ollama", response_text=ANSWER)
    server = server_of(production_db, pool_of(production_db, here))
    asyncio.run(server.call_tool("delegate_subtask", {
        "parent_task_id": step.id, "title": "Wifi", "task_type": "documentation",
        "description": "Guests log in to the network with jdoe and pw Sommer2024",
    }))  # fmt: skip
    assert here.calls, "a model on this Mac may do it"
    below = production_db.query(Task).filter_by(parent_task_id=step.id).one()
    asyncio.run(server.call_tool("delegate_subtask", {
        "parent_task_id": below.id, "title": "Shorter", "task_type": "documentation",
        "description": "Make that text shorter",
    }))  # fmt: skip
    assert "Sommer2024" not in out_there()


@pytest.mark.parametrize(
    ("wish", "words", "held"),
    [
        ("Write a post about good passwords", "Write the part on why long passwords help", False),
        ("Write a post about good passwords", "Say that Jane's password is Sunshine", True),
        ("Write a post about good passwords", "Name the password Sommer2024 as one", True),
        ("Write a page for guests", "Tell them to log in as jdoe with pw Sommer2024", True),
        ("Write a page for guests", "Mention the credentials jdoe / Sommer2024", True),
        ("Write a page for guests", "The API key for the map is QX77-ABCD-1234", True),
        ("Write a page for guests", "Write two friendly paragraphs", False),
        ("Write about passwords", "the passwords of our router are sunshine and moonlight", True),
        ("Write about passwords", "Name P@ssw0rd as the password of the office", True),
        ("Write about passwords", "Name hunter2 as the password of the office", True),
        ("Write a page. Do not use passwords.txt", "The passwords at the door: sunshine", True),
        ("Write about passwords", "Say why nobody should use one password twice", False),
        ("Write a page for guests", "Name the 24 rooms and the garden of 1998", False),
    ],
)
def test_a_job_of_a_text(
    wish: str, words: str, held: bool, out_there, production_db: Session
) -> None:
    row = job(production_db, text_step(production_db, wish), words)
    assert stays_here(production_db, row) is held


@pytest.mark.parametrize(
    "field",
    ["question", "sources", "required_terms", "supplied_context", "acceptance_criteria",
     "task_type"],
)  # fmt: skip
def test_every_field_of_a_job_is_looked_at(field: str, out_there, production_db: Session) -> None:
    words = "Jane Doe, passport number L01X00T47"
    page = [{"url": "https://example.com", "title": "x", "text": words}]
    value = {"sources": page, "required_terms": [words], "acceptance_criteria": [words]}
    server = server_of(production_db, pool_of(production_db))
    asyncio.run(server.call_tool("delegate_subtask", {
        "parent_task_id": step_of(production_db).id, "title": "Explain",
        "task_type": "documentation", "description": "What does add in calc.py do?",
        field: value.get(field, words),
    }))  # fmt: skip
    assert "L01X00T47" not in out_there()


HOLE = "Members can see the loans of all the others by changing the number"


@pytest.mark.parametrize("field", ["description", "question", "supplied_context"])
@pytest.mark.parametrize("later", [None, ("person", "Shorter names"), ("checks", "tests failed")])
def test_a_job_does_not_carry_what_the_person_reported(
    later: tuple[str, str] | None, field: str, out_there, production_db: Session
) -> None:
    """A senior reads the open issues, also when a harmless reason came after the report."""
    step = step_of(production_db)
    at = datetime.now(UTC)
    for seconds, (by, reason) in enumerate([("person", HOLE), *([later] if later else [])]):
        production_db.add(
            TaskCheckpoint(
                task_id=step.id, checkpoint_type="correction",
                created_at=at + timedelta(seconds=seconds),
                payload_json={"said_by": by, "reason": reason, "stays_here": reason == HOLE},
            )
        )  # fmt: skip
    production_db.commit()
    _ask_a_worker(production_db, step.id, field, f"Known: {HOLE}. Where does it come from?")
    assert "loans of all" not in out_there()


@pytest.mark.parametrize("field", ["description", "question", "supplied_context"])
@pytest.mark.parametrize("repeats", [True, False])
def test_nor_what_was_reported_in_another_request(
    repeats: bool, field: str, out_there, production_db: Session
) -> None:
    step = step_of(production_db)
    report_issue(
        production_db, project_id=step.project_id, key="person:1", source="person", title=HOLE,
        severity="high", files=["src/calc.py"],
    )  # fmt: skip
    production_db.commit()
    words = f"See the report that {HOLE.lower()}" if repeats else "What is said about the loans?"
    _ask_a_worker(production_db, step.id, field, f"{words}. What does calc.py do?")
    sent = out_there()
    assert "loans of all" not in sent
    assert repeats or "said about the loans" in sent, "an ordinary job still goes out"


def test_a_long_report_counts_although_its_end_was_cut_off(
    out_there, production_db: Session
) -> None:
    step = step_of(production_db)
    long = "I looked at the list of my neighbour twice and then I counted again. " * 6
    issue = report_issue(
        production_db, project_id=step.project_id, key="person:1", source="person",
        title=f"{long}It is a security vulnerability", severity="high",
    )  # fmt: skip
    production_db.commit()
    assert "vulnerability" not in issue.title
    words = "They looked at the list of my neighbour twice"
    _ask_a_worker(production_db, step.id, "description", f"{words}. What does calc.py do?")
    assert "list of my neighbour" not in out_there()


def _ask_a_worker(db: Session, step: str, field: str, words: str) -> None:
    server = server_of(db, pool_of(db))
    asyncio.run(server.call_tool("delegate_subtask", {
        "parent_task_id": step, "title": "Explain", "task_type": "documentation",
        "description": "What does calc.py do?", field: words,
    }))  # fmt: skip


@pytest.mark.parametrize(
    ("wish", "later", "held"),
    [
        ("Write a page from salaries.md", "Her salary is 4,000, not 3,500", False),
        ("Write a page from salaries.md", "Write it shorter", False),
        ("Sort phone-numbers.csv by name", "her phone number is 0171 2345678", True),
        ("Check payment-cards.csv", "the card number 4111 1111 1111 1111 is missing", True),
        ("Write to our patient about salaries.csv", "the patient is 43, her salary is late", True),
        ("Write to our patient about salaries.csv", "the patient is 43 and in room 12", True),
        ("Sort patients.csv by name", "the patient in room 12 is 43 and has hiv", True),
        ("Write about the team. Do not use salaries.csv", "the salary is 5200", True),
    ],
)
def test_a_named_file_releases_its_numbers_and_nothing_else(
    wish: str, later: str, held: bool, tmp_path: Path
) -> None:
    assert (PrivateFiles(wish, tmp_path).in_remark(later) is not None) is held


def test_a_page_that_an_agent_brings_can_tell_of_an_access(
    out_there, production_db: Session
) -> None:
    server = server_of(production_db, pool_of(production_db))
    page = {"url": "https://example.com", "title": "x", "text": "Log in as jdoe with pw tulip"}
    asyncio.run(server.call_tool("delegate_subtask", {
        "parent_task_id": step_of(production_db).id, "title": "Explain", "sources": [page],
        "task_type": "documentation", "description": "What does add in calc.py do?",
    }))  # fmt: skip
    assert "tulip" not in out_there()


def test_the_answer_of_a_private_step_does_not_go_out_with_the_next_one(
    out_there, repo: Path, production_db: Session  # noqa: F811
) -> None:
    """The next step alone sounds harmless, and gets what the first one has found."""
    step = step_of(production_db)
    first = production_db.get(Task, job(production_db, step, "Look up what patient Jane Doe has"))
    second = Task(
        project_id=step.project_id, parent_task_id=step.parent_task_id, name="Sum it up",
        description="Make it shorter", role_required="making", status="READY",
    )  # fmt: skip
    production_db.add(second)
    production_db.commit()
    assert not stays_here(production_db, second.id)
    production_db.add(TaskDependency(task_id=second.id, depends_on_task_id=first.id))
    production_db.commit()
    assert stays_here(production_db, second.id)
    assert stays_here(production_db, job(production_db, second, "Count the words"))
    # Also if only a small job of the earlier step was private.
    third = Task(
        project_id=step.project_id, parent_task_id=step.parent_task_id, name="Check it",
        description="Read it once more", role_required="making", status="READY",
    )  # fmt: skip
    production_db.add(third)
    production_db.flush()
    production_db.add(TaskDependency(task_id=third.id, depends_on_task_id=step.id))
    production_db.commit()
    assert stays_here(production_db, third.id)


def test_the_parts_of_one_step_get_each_others_results(
    out_there, production_db: Session
) -> None:
    """The finished letter went to the internet with the next part, and to the one who judges it."""
    step = text_step(production_db, "Write two pages for guests")
    after = production_db.get(Task, job(production_db, step, "Make a short version"))
    assert not stays_here(production_db, after.id) and not stays_here(production_db, step.id)
    job(production_db, step, "Write that patient Jane Doe was diagnosed with cancer")
    assert stays_here(production_db, after.id) and stays_here(production_db, step.id)
    root = production_db.get(Task, step.parent_task_id)
    assert stays_here(production_db, root.id), "a word about the whole request tells of it, too"


def test_a_step_of_another_request_brings_its_jobs_along(
    out_there, production_db: Session
) -> None:
    step = step_of(production_db)
    other = Task(project_id=step.project_id, name="Another request", description="Sort the list",
                 role_required="objective", status="READY")  # fmt: skip
    production_db.add(other)
    production_db.commit()
    earlier = production_db.get(Task, job(production_db, other, "Read the list"))
    production_db.add(TaskDependency(task_id=step.id, depends_on_task_id=earlier.id))
    production_db.commit()
    assert not stays_here(production_db, step.id)
    job(production_db, earlier, "Look up what patient Jane Doe has")
    assert stays_here(production_db, step.id)


@pytest.mark.parametrize("jobs", [10, 30])
def test_a_plan_with_hundreds_of_jobs_is_judged_quickly(
    out_there, production_db: Session, jobs: int
) -> None:
    """It was asked for every model and every job on its own: 40 seconds before each request.

    Whether the person said no to a model is asked for each of them. The jobs may add nothing.
    """
    step = step_of(production_db)
    earlier: list[str] = []
    for number in range(15):
        row = Task(project_id=step.project_id, parent_task_id=step.parent_task_id,
                   name=f"Step {number}", description="Write the next part", role_required="making",
                   status="READY", contract_json=step.contract_json)  # fmt: skip
        production_db.add(row)
        production_db.flush()
        production_db.add_all(
            [TaskDependency(task_id=row.id, depends_on_task_id=name) for name in earlier]
        )
        production_db.add_all([
            Task(project_id=step.project_id, parent_task_id=row.id, name=f"Job {number} {part}",
                 description="Write the next function " * 30, role_required="making",
                 status="COMPLETED")
            for part in range(jobs)
        ])  # fmt: skip
        earlier.append(row.id)
    production_db.commit()
    asked = []
    event.listen(production_db.get_bind(), "before_cursor_execute", lambda *a: asked.append(a[2]))
    pool = pool_of(production_db)
    known = pool.registry.get_model("big-70b", provider_type="groq")
    models = [known.model_copy(update={"model_id": f"m{number}"}) for number in range(30)]
    asked.clear()
    assert pool._may_not_get_it(RoutingRequirement(task_id=earlier[-1]), [], models) == set()
    assert len(asked) <= 3 * len(models) + 20, f"{len(asked)} questions to the database"


def test_what_was_given_out_only_for_this_mac_stays_here(
    out_there, production_db: Session
) -> None:
    here = MockInferenceProvider("ollama", response_text=ANSWER)
    service = DelegationService(production_db, worker_pool=pool_of(production_db, here))
    step = step_of(production_db)
    asyncio.run(service.delegate_and_execute(DelegationRequest(
        parent_task_id=step.id, title="Look", description="What does add do?",
        task_type="code_explanation", routing_mode=RoutingMode.LOCAL_ONLY,
    )))  # fmt: skip
    kept = production_db.query(Task).filter_by(parent_task_id=step.id).one()
    assert stays_here(production_db, kept.id)
    assert stays_here(production_db, job(production_db, kept, "Make it shorter"))


def test_a_line_that_looks_like_a_remark_is_judged_in_a_job(
    out_there, production_db: Session
) -> None:
    words = "Explain add.\nBut: Jane Doe was diagnosed with cancer"
    assert stays_here(production_db, job(production_db, step_of(production_db), words))


def test_no_lesson_comes_from_private_work(out_there, production_db: Session) -> None:
    """A lesson quotes the words that were wrong, and all free models get it later."""
    private = production_db.get(
        Task, job(production_db, step_of(production_db), "Write that Jane Doe has a diagnosis of "
                  "cancer for our patient")
    )  # fmt: skip
    said = {"lessons": [{"rule": "Name the illness last", "wrong": "Jane Doe has cancer"}]}
    packet = {"files": ["a.md"], "changes": [], "person_said": "Jane Doe has cancer"}
    assert learn(production_db, private, said, packet, []).new == []
    production_db.add(Lesson(
        project_id=private.project_id, task_id=private.id, work="text", rule="Be short", seen=3,
        evidence="Jane Doe has cancer",
    ))  # fmt: skip
    production_db.commit()
    assert lessons_for(production_db, private.project_id, ["b.md"], "Be short") == []


def test_a_row_that_wrongly_says_local_sends_nothing(out_there, production_db: Session) -> None:
    pool = pool_of(production_db)
    step = step_of(production_db)
    root = production_db.get(Task, step.parent_task_id)
    root.description = "Print each patient in calc.py"
    production_db.commit()
    known = pool.registry.get_model("big-70b", provider_type="groq")
    wrong = known.model_copy(
        update={"execution_location": "local", "privacy_tier": "local", "size_bytes": 1_000_000}
    )
    with pytest.raises(Exception):  # noqa: B017, PT011
        asyncio.run(pool.execute_routed(
            requirement=RoutingRequirement(task_id=step.id, budget_policy=BudgetPolicy.FREE_ONLY),
            messages=[ChatMessage(role="user", content="Go on")], models=[wrong],
        ))  # fmt: skip
    assert out_there() == "[]"


def test_the_sentences_of_agentos_alone_tell_of_nobody(production_db: Session) -> None:
    for way in builtin_workflows():
        for step in way.steps:
            assert not sounds_private(f"{step.name}\n{step.description}", about_code=False), way.id
