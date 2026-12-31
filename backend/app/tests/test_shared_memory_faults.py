# ruff: noqa: F811 - fixtures of other test files are used by name
"""Faults of the shared memory that an independent review found on 26 December 2026.

In each of them a model would have worked with an outdated or incomplete picture, or work would
have been lost without a word.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.database.models import (
    Artifact,
    ContextDelivery,
    IntegrationProposal,
    MemoryProposal,
    Project,
    Task,
    TaskStatus,
)
from app.memory import board, decisions
from app.memory.board import Board, versions
from app.memory.ledger import CHANGES, DIGEST, PART, SENIOR, WHOLE, Item, Ledger
from app.models.provider import ProviderExecutionResult
from app.services.going_on import can_go_on
from app.services.handover import places
from app.tests.test_k_tree import (  # noqa: F401
    ReadingLead,
    Writers,
    dictates,
    edits,
    lead_with,
    texts,
    writers,
)
from app.tests.test_orchestration import groq, keychain  # noqa: F401
from app.tests.test_shared_memory import (  # noqa: F401
    LONG,
    GoingLead,
    _note,
    _project,
    _runs,
    _turn,
    decided,
)
from app.tests.test_workflow_end_to_end import Terminal, agents, git  # noqa: F401

FINE = 'Fine.\n\nEDITS:\n{"edits": [], "still_wrong": []}'
POST = "Write a post for the launch"


def _post(writers: Writers, text: str = LONG) -> None:
    writers.read = {"file": "posts/new.md", "checks": [], "questions": []}
    writers.texts = {"posts/new.md": [text]}


# -- a session that goes on ----------------------------------------------------------------------


def _sent_back(texts: Path, db: Session, monkeypatch: pytest.MonkeyPatch, *answers: str,
               between: object = None) -> GoingLead:  # fmt: skip
    lead = GoingLead(*answers)
    lead_with(monkeypatch, texts, db, lead, POST)
    proposal = db.query(IntegrationProposal).one()
    term = Terminal(db, texts)
    monkeypatch.setattr(term.shell, "_installed", lambda agent: agent == "codex")
    monkeypatch.setattr(term.shell, "_look_at_quota", lambda: None)
    term.type("/permission AUTO_EDIT")
    term.type(f"/deny {proposal.id[:8]} It must name the harbour.")
    if callable(between):
        between(proposal)
    term.type(f"/resume {proposal.task_id[:8]}")
    term.type(f"/run codex {proposal.task_id[:8]}")
    return lead


@pytest.mark.usefixtures("dictates")
def test_facts_that_changed_meanwhile_are_told(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The message said that the session knows the rules, and they were others by then."""
    _post(writers, LONG * 3)

    def between(_proposal: object) -> None:
        (texts / "brand.md").write_text("# Facts\n\nThe tool costs 5 euros a month.\n")

    better = edits(("posts/new.md", "", f"{LONG}\nIt is at the harbour.\n"))
    lead = _sent_back(texts, production_db, monkeypatch, FINE, better, between=between)
    first, back = lead.prompts
    assert lead.resumed and "costs 5 euros" in back and "costs 5 euros" not in first
    assert "Line 70 says" not in back


@pytest.mark.usefixtures("dictates")
def test_a_file_that_is_gone_is_said_to_be_gone(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from app.database.models import Workspace

    _post(writers, LONG * 3)

    def between(proposal: IntegrationProposal) -> None:
        copy = production_db.get(Workspace, proposal.workspace_id).worktree_path
        (Path(copy) / "posts/new.md").unlink()

    better = edits(("posts/new.md", "", f"{LONG}\nIt is at the harbour.\n"))
    lead = _sent_back(texts, production_db, monkeypatch, FINE, better, between=between)
    assert "Not there any more: posts/new.md" in lead.prompts[1]


def test_a_shortened_session_is_not_gone_on_with(production_db: Session, tmp_path: Path) -> None:
    project, task = _project(production_db, tmp_path / "one")
    _turn(production_db, project, task, minutes=1, sizes=[50_000])
    assert can_go_on(production_db, task, "codex") is not None
    ledger = Ledger(production_db, project.id)
    _note(ledger, Item("t.py", 9, "assert 1\n", DIGEST))
    ledger.forget("t1", "codex")
    _note(ledger, Item("b.py", 6, "y = 1\n"))
    assert can_go_on(production_db, task, "codex") is None, "it may have lost the request itself"
    assert ledger.digests_of("t1") == set()


# -- what a session is said to know --------------------------------------------------------------


@pytest.fixture
def lead(production_db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """A run in the middle of its work, with a senior that answers from a list."""
    project, task = _project(production_db, tmp_path / "one")
    service = _runs(production_db)
    service._agent, service._by_patch = "codex", True
    root = Path(project.root_path)
    monkeypatch.setattr(service, "_still_wanted", lambda _task: None)
    monkeypatch.setattr(service, "_root_of", lambda _task: root)

    async def watch(turn: object, _task: str) -> object:
        return await turn  # type: ignore[misc]

    monkeypatch.setattr(service, "_watch", watch)
    stand_in = ReadingLead()
    stand_in.said = []

    async def send(_thread: str, message: str) -> object:
        stand_in.prompts.append(message)
        return stand_in.said.pop(0)

    stand_in.send_message = send
    return service, stand_in, project, task, root


OK = ProviderExecutionResult(output="fine", turn_status="completed")
BROKEN = ProviderExecutionResult(output="", turn_status="failed", error="stream disconnected")


def test_a_file_of_a_failed_turn_is_shown_again(production_db: Session, lead) -> None:  # noqa: ANN001
    service, codex, project, task, root = lead
    codex.said = [BROKEN, BROKEN]
    (root / "make.py").write_text("print('never read by the senior')\n")
    space = SimpleNamespace(worktree_path=str(root))
    for why in ("It crashed.", "It is too long."):
        said = service._one_more_try(codex, "t1", OK, why, ["x"], ["make.py"], task, space,
                                     ["make.py"])  # fmt: skip
        assert asyncio.run(said) is OK
    assert all("never read by" in prompt for prompt in codex.prompts)
    assert Ledger(production_db, project.id).known_to("t1") == {}


def test_who_was_cut_down_while_answering_is_asked_again(lead) -> None:  # noqa: ANN001
    service, codex, _project_, task, root = lead
    (root / "a.py").write_text("x = 1\n")
    service._seen_whole = {"a.py": "x = 1\n"}
    codex.said = [OK, OK]
    message = f"Look again. {service._what_is_new(root, ['a.py'])}"
    service._note_event(SimpleNamespace(event_type="thread/compacted", payload={}))
    asyncio.run(service._say_to(codex, "t1", message, task))
    assert "from there: a.py" in codex.prompts[0]
    assert "x = 1" in codex.prompts[1] and "cut down while you answered" in codex.prompts[1]


def test_who_opens_files_itself_is_not_said_to_have_got_them(production_db: Session, lead) -> None:  # noqa: ANN001
    service, codex, project, task, root = lead
    service._agent, service._by_patch = "copilot", False
    (root / "a.py").write_text("x = 1\n")
    codex.said = [OK]
    space = SimpleNamespace(worktree_path=str(root))
    asyncio.run(service._one_more_try(codex, "t1", OK, "It crashed.", ["x"], ["a.py"], task,
                                      space, ["a.py"]))  # fmt: skip
    assert "x = 1" not in codex.prompts[0]
    assert production_db.query(ContextDelivery).filter_by(kind="file").count() == 0


# -- edits ---------------------------------------------------------------------------------------


@pytest.mark.usefixtures("dictates")
def test_the_right_edit_beside_a_wrong_one_is_not_lost(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The answer to "it does not fit" held only the edit that was asked about."""
    _post(writers)
    right = ("posts/new.md", "Line 10 says that the stall number 10 is open.", "Line 10 is new.")
    wrong = ("posts/new.md", "Line 30 says that the stall number 31 is open.", "Line 30.")
    fixed = ("posts/new.md", "Line 30 says that the stall number 30 is open.", "Line 30.")
    lead = ReadingLead(edits(right, wrong), edits(fixed))
    lead_with(monkeypatch, texts, production_db, lead, POST)
    diff = production_db.query(IntegrationProposal).one().diff_text
    assert "+Line 30.\n" in diff and "+Line 10 is new." in diff
    assert "Your other 1 edits of it are kept" in lead.prompts[1]


@pytest.mark.usefixtures("dictates")
def test_the_last_try_is_made_with_the_whole_file(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """If the place is the wrong one, showing it again leaves no way out."""
    _post(writers)
    wrong = edits(("posts/new.md", "Line 30 says that the stall number 31 is open.", "Line 30."))
    lead = ReadingLead(wrong, wrong, edits(("posts/new.md", "", LONG.replace("Line 30 ", "L30 "))))
    lead_with(monkeypatch, texts, production_db, lead, POST)
    assert "Line 70 says" not in lead.prompts[1] and "Line 70 says" in lead.prompts[2]
    assert "Give the whole new text" in lead.prompts[2]
    assert "+L30 says" in production_db.query(IntegrationProposal).one().diff_text


@pytest.mark.usefixtures("dictates")
def test_who_says_that_it_cannot_see_the_file_gets_it_whole(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """ "As you know it" was no help to Codex. It gave no edit twice, and the step had failed."""
    (texts / "posts/a.md").write_text(LONG, encoding="utf-8")
    git(texts, "commit", "-qam", "long")
    writers.read = {"file": "posts/a.md", "checks": [], "questions": []}  # Nobody writes it.
    nothing = 'I cannot.\n\nEDITS:\n{"edits": [], "still_wrong": ["The contents are not shown."]}'
    better = edits(("posts/a.md", "Line 30 says", "Line thirty says"))
    lead = ReadingLead(nothing, nothing, better)
    lead_with(monkeypatch, texts, production_db, lead, "Improve posts/a.md for the launch")
    assert "shown to you above" in lead.prompts[1] and "Line 70 says" not in lead.prompts[1]
    assert "Line 70 says" in lead.prompts[2]


def test_the_place_is_found_by_the_line_that_says_most() -> None:
    body = "\n".join(
        f"def f{n}(value):\n    total = value * {n}\n    print(total)\n    return None\n"
        for n in range(40)
    )
    meant = "def f7(value):\n    total = value*7\n    return None"
    found = places(body, meant)
    assert found is not None and "def f7(value)" in found and "def f39" not in found
    long = [f"Paragraph {n}. " + f"The word number {n} stands here. " * 12 for n in range(20)]
    prose = "\n\n".join(long)
    slip = f"Paragraph 9. {'The word number 9 stands here. ' * 11}The word number 9 stand here."
    found = places(prose, slip)
    assert found is not None and "Paragraph 9." in found and "Paragraph 15." not in found


# -- finished work -------------------------------------------------------------------------------


def test_the_key_holds_everything_an_answer_can_depend_on(production_db: Session) -> None:
    from app.delegation.service import DelegationRequest, DelegationService

    request = DelegationRequest(parent_task_id="p", title="t", description="Write a.md")
    payload = {"relevant_files": [{"path": "a.md", "excerpt": "x"}], "project_context": "none"}
    key = DelegationService._key_of(payload, request)
    other_title = request.model_copy(update={"title": "u"})
    assert key == DelegationService._key_of(dict(payload), other_title)
    for name, value in (("project_context", "New rule"), ("looked_up", [{"path": "b"}]),
                        ("rules", ["r"]), ("relevant_files", [])):  # fmt: skip
        assert DelegationService._key_of({**payload, name: value}, request) != key, name
    for name, value in (("question", "Why?"), ("avoid", [("groq", "m")]), ("as_files", True)):
        assert DelegationService._key_of(payload, request.model_copy(update={name: value})) != key


def test_a_refused_or_looked_up_answer_is_not_used_again(
    production_db: Session, tmp_path: Path
) -> None:
    from app.delegation.service import DelegationRequest, DelegationService

    project, step = _project(production_db, tmp_path / "one")
    service = DelegationService(production_db)

    def done(key: str, **more: object) -> Task:
        task = Task(project_id=project.id, parent_task_id=step.id, name=key, description="d",
                    role_required="making", status=TaskStatus.COMPLETED.value)  # fmt: skip
        production_db.add(task)
        production_db.flush()
        by = {"provider_type": "groq", "model_id": "m"}
        made = Artifact(project_id=project.id, task_id=task.id, artifact_type="delegation_result",
                        metadata_json={"work_key": key, "passed": True, **by, **more})  # fmt: skip
        production_db.add(made)
        production_db.commit()
        return task

    refused = done("k1")
    done("k2", look_ups=["src/a.py"])
    request = DelegationRequest(parent_task_id=step.id, title="t", description="d",
                                run_began=datetime.now(UTC) + timedelta(seconds=5))  # fmt: skip
    assert service._finished_before(request, "k1") is not None
    service.accept_or_reject(refused.id, accepted=False, reason="this is wrong")
    assert service._finished_before(request, "k1") is None
    assert service._finished_before(request, "k2") is None, "the file may be another one today"


def test_a_result_that_was_taken_over_counts_once(production_db: Session, tmp_path: Path) -> None:
    from app.delegation.service import DelegationService
    from app.observability.performance import measure

    project, step = _project(production_db, tmp_path / "one")
    task = Task(project_id=project.id, parent_task_id=step.id, name="a", description="d",
                role_required="making", status=TaskStatus.COMPLETED.value)  # fmt: skip
    again = Task(project_id=project.id, parent_task_id=step.id, name="b", description="d",
                 role_required="making", status=TaskStatus.RUNNING.value)  # fmt: skip
    production_db.add_all([task, again])
    production_db.flush()
    answer = {"provider_type": "groq", "model_id": "m", "passed": True}
    first = Artifact(project_id=project.id, task_id=task.id, artifact_type="delegation_result",
                     metadata_json={"work_key": "k", "passed": True, "task_type": "making",
                                    "answers": [answer], **answer})  # fmt: skip
    production_db.add(first)
    production_db.commit()
    DelegationService(production_db)._take_over_result(again, first)
    rates = measure(production_db, project).rates
    assert [(rate.judged, rate.accepted) for rate in rates] == [(1, 1)]


# -- the numbers ---------------------------------------------------------------------------------


def test_the_sums_agree_with_a_count_by_hand(production_db: Session, tmp_path: Path) -> None:
    project, _task = _project(production_db, tmp_path / "one")
    ledger = Ledger(production_db, project.id)
    a, b, rules = "a" * 1000, "b" * 2000, "r" * 300
    _note(ledger, Item("a.py", 1000, a), Item("rules", 300, rules, kind="text"))
    _note(ledger, Item("a.py", 50, a + "x", CHANGES), Item("t.py", 200, "t" * 4000, DIGEST))
    _note(ledger, Item("a.py", 1001, a + "x"), Item("rules", 300, rules, kind="text"))
    _note(ledger, Item("a.py", 1001, a + "x"), Item("b.py", 2000, b), thread="t2")
    _note(ledger, Item("b.py", 500, b, PART), thread="t2")
    _note(ledger, Item("c.py", 10, "c" * 10), Item("c.py", 10, "c" * 10), thread="t2")
    sums = ledger.totals()[SENIOR]
    assert sums.files == 1000 + 50 + 200 + 1001 + 1001 + 2000 + 500 + 20 and sums.texts == 600
    assert sums.again_same == 1001 + 300 + 500 + 10 and sums.again_other == 1001
    assert sums.spared == (1001 - 50) + (4000 - 200) + (2000 - 500)
    india = timezone(timedelta(hours=5, minutes=30))
    ago = datetime.now(UTC) - timedelta(minutes=5)
    assert ledger.totals(since=ago) == ledger.totals(since=ago.astimezone(india)) != {}
    assert ledger.totals(since=datetime.now(india) + timedelta(minutes=5)) == {}


# -- findings and decisions ----------------------------------------------------------------------


def test_opposites_are_two_findings_and_trust_is_not_talked_away(
    production_db: Session, tmp_path: Path
) -> None:
    project, _task = _project(production_db, tmp_path / "one")
    root = Path(project.root_path)
    (root / "a.py").write_text("x = 1\n")
    shared, files = Board(production_db, project.id), versions(root, ["a.py"])
    for said in ("It passes if x > 0", "It passes if x < 0", "x has to be 1", "x has to be -1"):
        shared.add(board.FACT, said, files, source=board.SENIOR, author="codex")
    assert len(shared.about(root, ["a.py"])) == 4
    proved = {"source": board.CHECK, "author": "agentos", "verified": True}
    key = shared.add(board.FACT, "Two tests fail", files, evidence="2 failed", **proved)
    shared.add(board.FACT, "two tests  fail", files, source=board.FREE_MODEL, author="groq/x")
    first = shared.about(root, ["a.py"])[0]
    assert (first.state, first.source, first.evidence) == ("VERIFIED", "check", "2 failed")
    assert shared.settle(key, 1, board.REFUTED, "The person says no") is True
    shared.add(board.FACT, "Two tests fail", files, source=board.SENIOR, author="codex")
    assert key not in {row.id for row in shared.about(root, ["a.py"])}, "it stays refuted"
    (root / "a.py").write_text("x = 2\n")
    shared.add(board.FACT, "Two tests fail", versions(root, ["a.py"]), **proved)
    assert key in {row.id for row in shared.about(root, ["a.py"])}, "of another version it can hold"


def test_an_old_finding_is_not_hidden_by_many_new_ones(
    production_db: Session, tmp_path: Path
) -> None:
    project, _task = _project(production_db, tmp_path / "one")
    root, shared = Path(project.root_path), Board(production_db, project.id)
    shared.add(board.FACT, "important", versions(root, ["a.py"]), source=board.PERSON, author="me")
    for n in range(520):
        shared.add(board.FACT, f"point {n}", versions(root, [f"b{n}.py"]), source=board.SENIOR,
                   author="codex")  # fmt: skip
    assert [row.text for row in shared.about(root, ["a.py"])] == ["important"]


def test_a_locked_database_does_not_end_the_work(
    texts: Path, agents: Path, writers: Writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    def locked(self: object, *_a: object, **_k: object) -> None:
        raise OperationalError("insert", {}, Exception("database is locked"))

    monkeypatch.setattr(Board, "add", locked)
    _post(writers)
    note = {"path": "posts/new.md", "wrong": "It is too long.", "right": "One line less."}
    said = f"Too long.\n\nNOTES:\n{json.dumps({'notes': [note], 'still_wrong': []})}"
    lead = ReadingLead(said, 'Good.\n\nNOTES:\n{"notes": [], "still_wrong": []}', FINE)
    lead_with(monkeypatch, texts, production_db, lead, POST)
    assert production_db.query(IntegrationProposal).count() == 1


@pytest.mark.parametrize(
    ("written", "told"),
    [
        ("**Dates** in reports are written like 31.12.2026.", "Dates"),
        ("> Dates in reports are\n> written like 31.12.2026.", "Dates in reports"),
        ("- Dates in reports are written as 31.12.2026.", "written as 31.12.2026"),
        ("Something else entirely.", None),
    ],
)
def test_a_person_may_edit_the_words_of_a_decision(
    production_db: Session, decided, written: str, told: str | None  # noqa: ANN001
) -> None:
    from app.memory.markdown_store import MarkdownMemoryStore

    project, _run, accept = decided
    accept("Dates in reports are written like 31.12.2026.")
    store = MarkdownMemoryStore(project.root_path, project_id=project.id)
    path = store.resolve_safe_path(".agentos/memory/DECISIONS.md")
    path.write_text(f"# Decisions\n\n{written}\n")
    held = decisions.current(production_db, project)
    assert [told in item.text for item in held] == ([True] if told else [])


def test_only_a_decision_that_holds_can_be_replaced(production_db: Session, decided) -> None:  # noqa: ANN001
    project, run, accept = decided
    first = accept("Dates in reports are written like 31.12.2026.")
    second = accept("Dates in reports are written like 2026-12-31.", "--replaces", first[:8])
    third = run("propose", "Dates in reports are written like Dec 31.").split("proposal ")[1]
    third = third.split(":")[0]
    assert f"replaced already, by {second[:8]}" in run("merge", third, "--replaces", first[:8])
    assert production_db.get(MemoryProposal, third).status == "pending", "nothing was accepted"
    assert "Withdrawn" in run("decisions", "--withdraw", second[:8])
    assert "withdrawn already" in run("merge", third, "--replaces", second[:8])
    assert decisions.current(production_db, project) == []


def test_two_projects_stay_apart_in_the_ledger(production_db: Session, tmp_path: Path) -> None:
    one, _t = _project(production_db, tmp_path / "one")
    production_db.add(Project(name="two", root_path=str(tmp_path / "two")))
    production_db.commit()
    _note(Ledger(production_db, one.id), Item("a.py", 6, "x = 1\n", WHOLE))
    other = production_db.query(Project).filter_by(name="two").one()
    assert Ledger(production_db, other.id).known_to("t1") == {}
