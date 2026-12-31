# ruff: noqa: F811 - fixtures of other test files are used by name
"""Free models on the internet hear nothing of a request that was left to a senior, also later.

The eleventh review of 0.3.4: a request was left to a senior, and its change was sent back with
ordinary words. The next question about the same file told them to two free models as an open issue.
Each source of older things was judged by its sound, and none by where it comes from.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import (
    Agent,
    Lesson,
    MemoryProposal,
    Message,
    Project,
    ProjectIssue,
    Provider,
    Task,
    TaskCheckpoint,
)
from app.database.models import Session as SessionRow
from app.inference.schemas.request import ChatMessage, RoutingRequirement
from app.inference.worker_pool import InferenceWorkerPool
from app.memory import board
from app.memory.decisions import withdraw
from app.memory.issues import issue_from_person, report_issue
from app.memory.packet import PacketBuilder
from app.security.private_work import (
    note_answer,
    note_left_to_seniors,
    note_who_does_it,
    requests_left_to_seniors,
    top_of,
)
from app.security.reports import ORDINARY
from app.services.coding_run_service import CodingRunService
from app.services.correction import CORRECTION
from app.services.delegated_step_service import DelegatedStepService
from app.services.earlier import FOUND_BY_REVIEW, asked_before
from app.services.lessons import KEPT, in_use, known_to
from app.services.message_service import FROM_PERSON
from app.services.plan_changes import with_words
from app.tests.test_api_seniors import NAME, clock, senior  # noqa: F401
from app.tests.test_ask_in_doubt import LLAMA, last_request, window  # noqa: F401
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_ladder import ladder  # noqa: F401
from app.tests.test_lessons import merged_change
from app.tests.test_senior_handover import said
from app.tests.test_workflow_end_to_end import agents, repo  # noqa: F401

FIRST = "Add a function sub that subtracts to src/calc.py"
WHY = "The discount for the northern shop has to be twelve percent and not ten"
FOUND = "The new function gives back the wrong sign for two equal numbers"
NOTED = "The rounding in there follows an agreement with the tax office of Lower Saxony"
LEARNED = "Prices of the northern shop are always given with two places after the point"
TYPED = "And the shop in the north must never see the prices of the south"
OWN = "Change the label of the button there to a dark green"
SHORT = "Rebate missing"  # Too short for a comparison of words.
TRIED = "It broke the till of the shop at the harbour again"
ALL = {"reason": WHY, "finding": FOUND, "note": NOTED, "tried": TRIED, "lesson": LEARNED,
       "typed": TYPED, "wish": FIRST}  # fmt: skip


@pytest.fixture
def two(window, repo: Path, production_db: Session):  # noqa: ANN201
    """A merged request with all that was said about it, and a second one about the same file."""
    db = production_db

    def start(left: str | None) -> tuple[Project, Task, Task]:
        term, _client, _seen, _log = window(on=False, way="senior", who="SENIOR")
        said(term, FIRST)
        first = db.query(Task).filter(Task.parent_task_id.isnot(None)).one()
        project = db.query(Project).one()
        change = merged_change(db, project, first)
        change.changed_files_json = ["src/calc.py"]
        db.add(change)
        issue_from_person(db, change, WHY)
        report_issue(db, project_id=project.id, key="r", source="security_reviewer", title=FOUND,
                     severity="high", task_id=first.id, files=["src/calc.py"],
                     fact_kind="reviewer-verified", revision="1")  # fmt: skip
        report_issue(db, project_id=project.id, key="s", source="security_reviewer", title=SHORT,
                     severity="high", task_id=first.id, files=["src/calc.py"],
                     fact_kind="reviewer-verified", revision="1")  # fmt: skip
        texts = board.versions(repo, ["src/calc.py"])
        about = {"author": "copilot", "task_id": first.id}
        board.keep(db, project.id, board.FACT, NOTED, texts, source=board.SENIOR, **about)
        board.keep(db, project.id, board.ATTEMPT, TRIED, texts, source=board.CHECK,
                   verified=True, **about)  # fmt: skip
        db.add(Lesson(project_id=project.id, work="code", rule=LEARNED, task_id=first.id,
                      state=KEPT))  # fmt: skip
        company = Provider(display_name="c", provider_type="made-up")
        db.add(company)
        db.flush()
        agent = Agent(logical_role="maker", display_name="c", provider_preference="made-up",
                      capability_profile="x")  # fmt: skip
        db.add(agent)
        db.flush()
        row = SessionRow(agent_id=agent.id, provider_id=company.id, project_id=project.id,
                         task_id=first.id, status="CLOSED")  # fmt: skip
        db.add(row)
        db.flush()
        db.add(Message(project_id=project.id, task_id=first.id, from_session_id=row.id,
                       to_session_id=row.id, message_type=FROM_PERSON, delivery_status="read",
                       payload_json={"said": TYPED}))  # fmt: skip
        db.commit()
        said(term, "/plan --new Explain how src/calc.py works")
        second = db.query(Task).filter_by(parent_task_id=last_request(db).id).first()
        if left == "A senior":
            note_who_does_it(db, project.id, FIRST, "SENIOR")
        elif left is not None:
            note_left_to_seniors(db, top_of(db, first))
        return project, first, second

    return start


def told(db: Session, project: Project, task: Task, worker: str, repo: Path) -> dict[str, bool]:
    """What a model hears while it works on ``task``."""
    packet = PacketBuilder(db, project).build(
        task, worker=worker, relevant_files=["src/calc.py"]
    ).text
    step = object.__new__(DelegatedStepService)
    step.db = db
    tried = step._failed_with(task, "src/calc.py", (repo / "src/calc.py").read_text())
    wishes = asked_before(db, task, for_free=worker == "inference")
    return {
        "reason": WHY in packet, "finding": FOUND in packet, "short": SHORT in packet,
        "tried": TRIED in str(tried),
        "lesson": LEARNED in {row.rule for row in in_use(db, project.id)}, "wish": FIRST in wishes,
        "known": LEARNED in {row.rule for row in known_to(db, project.id, ["src/calc.py"])},
    }  # fmt: skip


@pytest.mark.parametrize("left", [None, "A senior", "No"])
def test_no_source_tells_free_models_of_it(
    left: str | None, two, repo: Path, production_db: Session
) -> None:
    db = production_db
    project, first, second = two(left)
    heard = told(db, project, second, "inference", repo)
    assert heard == dict.fromkeys(heard, left is None)
    assert told(db, project, second, "codex", repo)["reason"], "a senior hears of it"
    pool = InferenceWorkerPool(db, {})
    models = [pool.registry.get_model(name, provider_type="groq") for name in ("big-70b", LLAMA)]
    sent_for = RoutingRequirement(task_id=second.id)
    for what, words in ALL.items():  # Also if a senior writes it into a plan or a small job.
        message = [ChatMessage(role="user", content=f"Explain it. By the way: {words}.")]
        kept = left is not None and what not in {"tried", "lesson"}  # Those are about any request.
        assert (len(pool._refused(sent_for, message, models)) == 2) is kept, what
    ordinary = [ChatMessage(role="user", content="Explain how src/calc.py works, step by step")]
    assert pool._refused(sent_for, ordinary, models) == {}, "the other request goes on as ever"
    assert requests_left_to_seniors(db, project.id) == ({first.parent_task_id} if left else set())


@pytest.mark.parametrize("left", [None, "A senior", "No"])
def test_a_free_model_that_works_as_a_senior_reads_no_note_of_it(
    left: str | None, two, repo: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    _project, _first, second = two(left)
    second.role_required = "implementer"
    monkeypatch.setattr(CodingRunService, "_root_of", lambda *_args: repo)
    step = object.__new__(CodingRunService)
    step.db, step._agent = db, NAME
    monkeypatch.setattr(CodingRunService, "_reported", lambda *_args: False)  # Only by its origin.
    step._proposed = None
    assert (NOTED in step._found_before(second, ["src/calc.py"])) is (left is None)
    step._agent = "copilot"
    assert NOTED in step._found_before(second, ["src/calc.py"])


@pytest.mark.parametrize("words", [FIRST, f"{FIRST}\nBut: keep it short"])
@pytest.mark.parametrize("left", ["A senior", "No"])
def test_free_models_afterwards_takes_it_back(
    left: str, words: str, two, repo: Path, production_db: Session
) -> None:
    """For the same words in a new plan, also with ``/replan <words>``. Else each later text about
    it stayed with a senior, and the free model was not told why the first version came back."""
    db = production_db
    project, first, second = two(left)
    note_who_does_it(db, project.id, words, "FREE")
    heard = told(db, project, second, "inference", repo)
    assert heard == dict.fromkeys(heard, True)
    pool = InferenceWorkerPool(db, {})
    models = [pool.registry.get_model("big-70b", provider_type="groq")]
    message = [ChatMessage(role="user", content=f"They wanted: {FIRST}. {WHY}.")]
    assert pool._refused(RoutingRequirement(task_id=second.id), message, models) == {}
    closed = pool._refused(RoutingRequirement(task_id=first.id), message, models)
    kept = left == "No" or words != FIRST
    assert bool(closed) is kept, "the plan that was refused stays closed"
    note_who_does_it(db, project.id, FIRST, "SENIOR")
    assert requests_left_to_seniors(db, project.id) == {first.parent_task_id}, "the last answer"


def test_free_models_before_a_no_opens_nothing(two, production_db: Session) -> None:
    db = production_db
    project, first, _second = two(None)
    note_who_does_it(db, project.id, FIRST, "FREE")
    note_left_to_seniors(db, top_of(db, first))
    assert requests_left_to_seniors(db, project.id) == {first.parent_task_id}


@pytest.mark.parametrize("quotes", [True, False])
def test_a_senior_that_quotes_it_elsewhere_opens_nothing(
    quotes: bool, two, repo: Path, production_db: Session
) -> None:
    """The check of a repair: a senior is told of the open issues, and named one as a finding of
    other work. That took the words out of the net, and free models got them again."""
    db = production_db
    project, first, second = two("A senior")
    ours = WHY if quotes else "Two numbers with different signs are added in the wrong order"
    both = {"severity": "high", "task_id": second.id, "files": ["src/calc.py"],
            "source": "code_reviewer", "fact_kind": "reviewer-verified", "revision": "1"}
    report_issue(db, project_id=project.id, key="own", title=ours, **both)
    report_issue(db, project_id=project.id, key="other", title="The name of b says nothing", **both)
    board.keep(db, project.id, board.FACT, ours, board.versions(repo, ["src/calc.py"]),
               source=board.SENIOR, author="copilot", task_id=second.id)  # fmt: skip
    late = with_words("Make it blue", f"{FOUND_BY_REVIEW} src/calc.py: {ours}")
    db.add(Task(project_id=project.id, name="x", description=late, role_required="objective"))
    db.commit()
    text = PacketBuilder(db, project).build(
        second, worker="inference", relevant_files=["src/calc.py"]
    ).text
    assert (ours in text) is not quotes and "The name of b says nothing" in text
    pool = InferenceWorkerPool(db, {})
    models = [pool.registry.get_model(LLAMA, provider_type="groq")]
    sent_for = RoutingRequirement(task_id=second.id)
    message = [ChatMessage(role="user", content=f"Explain it.\n{text}")]
    assert pool._refused(sent_for, message, models) == {}, "the message goes out without it"
    message = [ChatMessage(role="user", content=f"Explain it. {ours}")]
    assert bool(pool._refused(sent_for, message, models)) is quotes


@pytest.mark.parametrize(
    "where", ["nowhere", "a decision", "withdrawn", "a rule", "a dropped rule", "AgentOS says it"]
)
def test_what_every_model_is_told_is_not_held_back(
    where: str, two, production_db: Session
) -> None:
    """The twelfth review: a decision goes into each message. With the words of a refused request
    in it, no free model got anything of the whole project any more."""
    db = production_db
    project, first, second = two("A senior")
    about = {"reason": WHY, "said_by": "agentos" if "AgentOS" in where else "person"}
    db.query(ProjectIssue).delete()
    db.add(TaskCheckpoint(task_id=first.id, checkpoint_type=CORRECTION, payload_json=about))
    if where in {"a decision", "withdrawn"}:
        row = MemoryProposal(project_id=project.id, target_file="DECISIONS.md", status="merged",
                             proposed_content=f"- {WHY}")  # fmt: skip
        db.add(row)
        db.flush()
        if where == "withdrawn":
            withdraw(db, row, "It was wrong.")
    elif "rule" in where:
        state = "REMOVED" if "dropped" in where else KEPT
        db.add(Lesson(project_id=project.id, work="code", rule=WHY, state=state))
    db.commit()
    pool = InferenceWorkerPool(db, {})
    models = [pool.registry.get_model(LLAMA, provider_type="groq")]
    message = [ChatMessage(role="user", content=f"Explain it. {WHY}")]
    refused = pool._refused(RoutingRequirement(task_id=second.id), message, models)
    assert bool(refused) is (where in {"nowhere", "withdrawn", "a dropped rule"})


def test_whoever_may_do_it_hears_what_belongs_to_it(
    two, repo: Path, production_db: Session
) -> None:
    """No to free models, and then yes to one for this very request: it corrects its change.

    Another request was refused as well, so the net is there. A finding of its own can repeat what
    the person asked for, and that sounds private here.
    """
    db = production_db
    project, first, second = two("No")
    note_left_to_seniors(db, top_of(db, second))
    top = top_of(db, first)
    top.description = f"Guests may bring a friend. {OWN}"
    report_issue(db, project_id=project.id, key="p", source="code_reviewer", title=OWN,
                 severity="high", task_id=first.id, files=["src/calc.py"], detail=ORDINARY,
                 fact_kind="reviewer-verified", revision="1")  # fmt: skip
    db.commit()
    note_answer(db, first, NAME, True)
    assert told(db, project, first, NAME, repo)["reason"]
    packet = PacketBuilder(db, project).build(first, worker=NAME, relevant_files=["src/calc.py"])
    assert OWN in packet.text, "only a model without that yes does not hear it"
    pool = InferenceWorkerPool(db, {})
    models = [pool.registry.get_model("big-70b", provider_type="groq")]
    message = [ChatMessage(role="user", content=f"{FIRST}\nCorrect this: {FOUND}")]
    assert pool._refused(RoutingRequirement(texts_of=first.id), message, models) == {}


@pytest.mark.parametrize("where", ["a request", "a reason", "typed"])
def test_words_that_were_said_elsewhere_too_are_not_held_back(
    where: str, two, production_db: Session
) -> None:
    """Requests, and reasons to send something back, begin and end alike."""
    db, alike = production_db, "please add a test for the empty case as well"
    project, first, second = two("A senior")
    for task in (first, second) if where == "a reason" else (first,):
        about = {"reason": f"Good, but {alike}", "said_by": "person"}
        db.add(TaskCheckpoint(task_id=task.id, checkpoint_type=CORRECTION, payload_json=about))
    if where == "a request":
        db.add(Task(project_id=project.id, name="x", description=f"Make it blue and {alike}",
                    role_required="objective"))  # fmt: skip
    elif where == "typed":
        old = db.query(Message).one()
        db.add(Message(
            project_id=project.id, task_id=second.id, from_session_id=old.from_session_id,
            to_session_id=old.to_session_id, message_type=FROM_PERSON, delivery_status="read",
            payload_json={"said": f"Also {alike}"},
        ))  # fmt: skip
    db.commit()
    pool = InferenceWorkerPool(db, {})
    models = [pool.registry.get_model(LLAMA, provider_type="groq")]
    sent_for = RoutingRequirement(task_id=second.id)
    message = [ChatMessage(role="user", content=f"Explain it, and {alike}")]
    assert pool._refused(sent_for, message, models) == {}
    db.query(ProjectIssue).delete()  # The reason stands in the correction as well.
    db.add(TaskCheckpoint(task_id=first.id, checkpoint_type=CORRECTION,
                          payload_json={"reason": WHY, "said_by": "person"}))  # fmt: skip
    report_issue(db, project_id=project.id, key="c", source="checks", severity="high",
                 title="unit_tests fails: python3 -m unittest discover -s tests", detail="",
                 task_id=first.id, files=[], fact_kind="verified", revision="1")  # fmt: skip
    db.commit()
    message = [ChatMessage(role="user", content=f"Explain it. {WHY}")]
    assert pool._refused(sent_for, message, models)
    fails = "The check unit_tests fails: python3 -m unittest discover -s tests"
    message = [ChatMessage(role="user", content=fails)]
    assert pool._refused(sent_for, message, models) == {}, "a check says that of every request"
