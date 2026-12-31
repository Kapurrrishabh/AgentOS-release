# ruff: noqa: F811 - fixtures of other test files are used by name
"""What the person has reported reaches no free model on the internet, whoever repeats it.

Two reviews on 29 December 2026 found a way around each check that stood at one place: a comment
in the program, an answer of a senior, a plan, a question, a note, and what AgentOS learns. So these
tests look at what was sent, not at what a function says.
"""

from __future__ import annotations

import asyncio
import json
import time
import unicodedata
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import (
    Agent,
    IntegrationProposal,
    Project,
    ProjectIssue,
    Provider,
    Task,
    TaskCheckpoint,
    TaskDependency,
    Workspace,
)
from app.database.models import Session as SessionRow
from app.memory import board
from app.memory.issues import report_issue
from app.memory.packet import PacketBuilder
from app.orchestration import intent
from app.orchestration.intent import harmless
from app.security import reports
from app.security.private_work import note_answer, sounds_like_it, stays_here
from app.security.reports import KEPT, is_kept, repeats_a_report, who_may_not_hear
from app.security.reports import ORDINARY as JUDGED
from app.services.coding_run_service import CodingRunService
from app.services.delegated_step_service import DelegatedStepService
from app.services.earlier import FOUND_BY_REVIEW, asked_before
from app.services.message_service import MessageService
from app.services.plan_changes import add_to_request
from app.tests.fake_agent import install_fake_agent
from app.tests.test_api_seniors import NAME, clock, senior  # noqa: F401
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_data_policy import (  # noqa: F401
    step_of,
    window,
)
from app.tests.test_ladder import ALL, EDIT, FIX, files, ladder  # noqa: F401
from app.tests.test_orchestration import plan_step
from app.tests.test_senior_handover import said
from app.tests.test_words_of_jobs import (  # noqa: F401
    _ask_a_worker,
    out_there,
    pool_of,
    step_of,
)
from app.tests.test_workflow_end_to_end import agents, repo  # noqa: F401

RUN = "/run --scope src/,tests/"
HOLE = "Members can see the loans of all the others by changing the number"
ORDINARY = "The second number should be 1 if nobody gives one"
DIARY = "The diary of our grandmother has to begin with the first entry"


@pytest.fixture(autouse=True)
def nobody_has_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intent, "_HARMLESS", set())


def newest(db: Session) -> IntegrationProposal:
    change = db.query(IntegrationProposal).order_by(IntegrationProposal.created_at.desc()).first()
    assert change is not None
    return change


def report(db: Session, project: str, title: str = HOLE, **more: object) -> None:
    report_issue(
        db, project_id=project, key="person:1", source="person", title=title, severity="high",
        files=["src/calc.py"], **more,  # type: ignore[arg-type]
    )  # fmt: skip
    db.commit()


def sent_with(sent: list[object], words: str = HOLE) -> bool:
    return words.casefold() in json.dumps(sent, default=str).casefold()


def send_back(term: object, db: Session, reason: str, who: str = "") -> str:
    change = newest(db)
    said(term, f"/deny {change.id[:8]} {reason}")
    said(term, f"/resume {change.task_id[:8]}")
    return said(term, f"/run {who} --scope src/,tests/") if who else ""


# -- through what a senior writes ---------------------------------------------------------------


def test_a_comment_that_a_senior_wrote_into_the_program(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = f"def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    # {HOLE}\n    return a - b\n"
    install_fake_agent(agents, "copilot", [{"write": {"src/calc.py": body}}] * 3)
    term, client, _asked = ladder(ALL, ALL, ALL, picks="stop")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    term.type(FIX)
    said(term, RUN)
    send_back(term, production_db, HOLE, "copilot")
    out = send_back(term, production_db, ORDINARY, NAME)
    assert len(client.sent) == 1 and not sent_with(client.sent), out
    assert "your report of a problem" in out, "the person is told why"


def test_the_answer_of_a_senior_that_the_next_step_gets(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    sums_up = {**EDIT, "say": f"Both points are done. 1: {HOLE}, that is closed. 2: the default."}
    install_fake_agent(agents, "copilot", [EDIT, sums_up, sums_up])
    term, client, _asked = ladder(ALL, *["FINDING: none"] * 4, picks="stop")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    term.type(FIX)
    said(term, RUN)
    for reason in (HOLE, ORDINARY):
        send_back(term, production_db, reason, "copilot")
    step = plan_step(production_db, "change")
    production_db.refresh(step)
    then = Task(
        project_id=step.project_id, parent_task_id=step.parent_task_id, status="READY",
        name="Look at it", description=f"Look at the change.\nObjective: {FIX}",
        role_required="code_reviewer", acceptance_criteria=[],
    )  # fmt: skip
    production_db.add(then)
    production_db.flush()
    production_db.add(
        TaskDependency(task_id=then.id, depends_on_task_id=step.id, dependency_type="x")
    )
    step.status = "COMPLETED"
    production_db.commit()
    monkeypatch.setattr("app.tui.shell.senior_needs_a_yes", lambda *_a: False)
    said(term, f"/run {NAME} {then.id[:8]}")
    assert not sent_with(client.sent)


@pytest.mark.parametrize("quotes", [True, False])
def test_the_plan_of_a_senior_that_a_free_step_gets(
    quotes: bool, out_there, production_db: Session
) -> None:
    db, step = production_db, step_of(production_db)
    report(db, step.project_id)
    project = db.query(Project).one()
    service = DelegatedStepService(db, pool_of(db))
    about = {"project_id": project.id, "parent_task_id": step.parent_task_id}
    first = Task(
        **about, name="[x:plan] Plan", status="COMPLETED", role_required="senior_architect",
        description="Plan it.\nObjective: Explain what add does in calc.py",
    )  # fmt: skip
    then = Task(
        **about, name="[x:explain] Explain", status="READY",
        role_required="general_inference_worker",
        description="Explain it.\nObjective: Explain what add does in src/calc.py",
    )  # fmt: skip
    db.add_all([first, then])
    db.flush()
    db.add(TaskDependency(task_id=then.id, depends_on_task_id=first.id, dependency_type="x"))
    db.commit()
    plan = f"Open in this file: {HOLE}. Look at add first." if quotes else "Look at add first."
    service._save(
        project, first, plan, "worker_result", {"provider_type": "copilot", "model_id": "copilot"}
    )
    db.commit()
    asyncio.run(service.run(project, then))
    assert "loans of all" not in out_there()
    assert quotes or "Look at add first" in out_there(), "an ordinary plan still goes along"


def test_a_note_on_the_board(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch, repo: Path
) -> None:
    db = production_db
    install_fake_agent(agents, "copilot", [EDIT] * 3)
    term, _client, _asked = ladder(ALL, picks="stop")
    term.type(FIX)
    said(term, RUN)
    said(term, f"/deny {newest(db).id[:8]} {HOLE}")
    step = plan_step(db, "change")
    for words in (f"{HOLE}. Check the owner", "add gives the sum of both"):
        board.keep(
            db, step.project_id, board.FACT, words, board.versions(repo, ["src/calc.py"]),
            source=board.SENIOR, author="codex", task_id=step.id,
        )  # fmt: skip
    db.commit()
    service = CodingRunService.__new__(CodingRunService)
    service.db, service._agent, service._proposed = db, NAME, None
    monkeypatch.setattr(service, "_root_of", lambda _task: repo, raising=False)
    told = service._found_before(step, ["src/calc.py"])
    assert HOLE not in told and "gives the sum" in told


# -- after the person has called it harmless ----------------------------------------------------


def test_harmless_is_an_answer_for_one_request(out_there, production_db: Session) -> None:
    db, step = production_db, step_of(production_db)
    wish = "Members can see the loans of all the others in calc.py by changing the number"
    root = Task(
        project_id=step.project_id, name="First", description=wish, role_required="coder",
        status="COMPLETED",
    )  # fmt: skip
    later = Task(
        project_id=step.project_id, name="Later", description="Tidy up src/calc.py",
        role_required="coder", status="READY",
    )  # fmt: skip
    db.add_all([root, later])
    db.flush()
    folder = Workspace(
        project_id=step.project_id, task_id=root.id, branch_name="b", worktree_path="/nowhere/x"
    )
    db.add(folder)
    db.flush()
    db.add(
        IntegrationProposal(
            project_id=step.project_id, task_id=root.id, workspace_id=folder.id,
            source_branch="a", target_branch="main", base_commit="1", head_commit="2",
            diff_hash="h", status="MERGED", changed_files_json=["src/calc.py"],
        )
    )  # fmt: skip
    report(db, step.project_id)
    harmless(wish)
    harmless(HOLE)
    assert sounds_like_it(HOLE)
    assert asked_before(db, later, for_free=True) == ""
    packet = PacketBuilder(db, db.query(Project).one())
    assert HOLE not in packet._issues(step, ["src/calc.py"], for_free=True)
    _ask_a_worker(db, step.id, "description", f"Known: {HOLE}. Where in calc.py is that?")
    assert "loans of all" not in out_there()


def test_the_model_that_corrects_gets_it_after_harmless_but_no_lesson_does(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    install_fake_agent(agents, "copilot", [EDIT] * 4)
    better = files(
        src__calc_py="def add(a, b):\n    return a + b\n\n\ndef sub(a, b=1):\n    return a - b"
    )
    term, client, _asked = ladder(ALL, better, *[{"lessons": []}] * 5, picks="stop")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    monkeypatch.setattr(
        "app.tui.shell.choose",
        lambda question, _choices, **_more: "FREE" if "Who should do it?" in question else "stop",
    )
    term.type(FIX)
    said(term, RUN)
    out = send_back(term, db, HOLE, NAME)
    assert len(client.sent) == 2 and sent_with(client.sent[1:]), out
    send_back(term, db, ORDINARY, "copilot")
    said(term, f"/approve {newest(db).id[:8]}")
    said(term, f"/apply {newest(db).id[:8]} --allow-protected")
    monkeypatch.setattr("app.inference.free_models.ONLY_WHOLE_TASKS", ())
    term.type("/strategy tree")
    term.type("Explain what src/calc.py does")
    said(term, "/run")
    assert not sent_with(client.sent[2:])


# -- what the terminal has promised -------------------------------------------------------------


def test_words_that_the_terminal_promised_to_keep(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    install_fake_agent(agents, "copilot", [EDIT] * 3)
    term, _client, _asked = ladder(ALL, ALL, picks="stop")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    term.type(FIX)
    said(term, RUN)
    change = newest(db)
    shown = said(term, f"/deny {change.id[:8]} {DIARY}")
    assert "no free model on the internet gets these words" in shown
    project = plan_step(db, "change").project_id
    assert repeats_a_report(db, project, f"See: {DIARY}"), "at once, not only when it is resumed"
    said(term, f"/resume {change.task_id[:8]}")
    row = db.query(TaskCheckpoint).filter_by(checkpoint_type="correction").one()
    assert row.payload_json["stays_here"] is True


# -- what may still go out ----------------------------------------------------------------------


def test_a_yes_is_for_one_model_and_for_no_small_job(out_there, production_db: Session) -> None:
    db, step = production_db, step_of(production_db)
    report(db, step.project_id)
    db.add(
        TaskCheckpoint(
            task_id=step.id, checkpoint_type="correction",
            payload_json={"said_by": "person", "reason": HOLE, "stays_here": True},
        )
    )  # fmt: skip
    db.commit()
    both = [NAME, "groq:other"]
    text = f"The change was sent back: {HOLE}."

    def deaf(*, senior: bool) -> set[str]:
        return who_may_not_hear(db, step.project_id, text, both, task=step, senior=senior)

    assert deaf(senior=True) == set(both)
    note_answer(db, step, NAME, True)
    assert deaf(senior=True) == {"groq:other"} and deaf(senior=False) == set(both)


def test_what_stands_in_the_merged_files_is_no_secret_any_more(
    out_there, production_db: Session
) -> None:
    db, step = production_db, step_of(production_db)
    title = "The sign in page has to say welcome back to all"
    report(db, step.project_id, title)
    words = f"# {title}"
    assert repeats_a_report(db, step.project_id, words, task=step)
    project = db.get(Project, step.project_id)
    assert project is not None
    root = Path(project.root_path)
    (root / "salaries.md").write_text(f"{title}\n", encoding="utf-8")
    assert repeats_a_report(db, step.project_id, words, task=step), "nobody may read that file"
    (root / "page.md").write_text("The sign in\n> page has to say *welcome back* to all\n")
    assert not repeats_a_report(db, step.project_id, words, task=step)


@pytest.mark.parametrize(
    ("said_as", "found"),
    [
        (HOLE.upper(), True),
        ("# Members can see the loans\n# of all the others", True),
        (json.dumps({"text": "members can see the\nloans of all"}), True),
        ("Members see the loans of the others", False),  # In words of its own: a known limit.
        ("The loans of all members are listed", False),
    ],
)
def test_words_are_compared_in_a_row(
    said_as: str, found: bool, out_there, production_db: Session
) -> None:
    step = step_of(production_db)
    report(production_db, step.project_id)
    assert repeats_a_report(production_db, step.project_id, said_as) is found


def test_an_ordinary_reason_and_the_finding_of_a_review_keep_nobody_away(
    out_there, production_db: Session
) -> None:
    db, step = production_db, step_of(production_db)
    report(db, step.project_id, ORDINARY)
    report_issue(db, project_id=step.project_id, key="review:1", source="review", title=HOLE)
    db.commit()
    assert not repeats_a_report(db, step.project_id, f"{ORDINARY}. {HOLE}")
    assert KEPT not in str(db.query(Project).one().name)


def test_hundreds_of_reports_are_compared_quickly(out_there, production_db: Session) -> None:
    db, step = production_db, step_of(production_db)
    for number in range(300):
        title = f"Members can see bill {number} of the others and I looked at it again and again"
        report_issue(
            db, project_id=step.project_id, key=f"person:{number}", source="person", title=title
        )
    db.commit()
    repeats_a_report(db, step.project_id, "x")  # The words of each report are judged once.
    began = time.monotonic()
    assert not repeats_a_report(db, step.project_id, "one word after the other " * 8000)
    assert time.monotonic() - began < 1.0


# -- a problem that is typed as a request -------------------------------------------------------

WISH = "Members can see the loans of all the others in calc.py by changing the number"


def request(db: Session, step: Task, words: str, **more: object) -> Task:
    row = Task(
        project_id=step.project_id, name="Another", description=words, role_required="coder",
        **{"status": "COMPLETED", **more},
    )  # fmt: skip
    db.add(row)
    db.commit()
    return row


def running(db: Session, step: Task, agent: str = "copilot") -> str:
    """A step of another request, that an agent is at right now."""
    other = request(db, step, "Make the table wider", status="READY")
    review = request(db, step, "Look at it", parent_task_id=other.id, status="RUNNING")
    db.add_all([
        maker := Provider(display_name=agent, provider_type=agent),
        reads := Agent(display_name="r", logical_role="code_reviewer"),
    ])  # fmt: skip
    db.flush()
    db.add(
        SessionRow(
            project_id=step.project_id, task_id=review.id, agent_id=reads.id,
            provider_id=maker.id, status="running",
        )
    )  # fmt: skip
    db.commit()
    return review.id


@pytest.mark.parametrize("answered", [True, False])
def test_a_job_that_quotes_another_request(
    answered: bool, out_there, production_db: Session
) -> None:
    db, step = production_db, step_of(production_db)
    request(db, step, WISH)
    if answered:  # That was said about the other request.
        harmless(WISH)
    _ask_a_worker(db, step.id, "description", f"Earlier: {WISH}. Where in calc.py is that?")
    assert "loans of all" not in out_there()


AGAIN = "Explain where src/calc.py lets through the loans of all the others by changing the number"


@pytest.mark.parametrize("way", ["tree", "auto"])
def test_a_report_whose_words_come_back_in_an_ordinary_request(
    way: str, ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first version of 0.3.2 let that out: an ordinary request released all that it says."""
    db = production_db
    install_fake_agent(agents, "copilot", [EDIT] * 6)
    term, client, _asked = ladder(ALL, *[{"lessons": []}] * 9, picks="stop")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    term.type(FIX)
    said(term, RUN)
    send_back(term, db, HOLE, "copilot")
    said(term, f"/approve {newest(db).id[:8]}")
    said(term, f"/apply {newest(db).id[:8]} --allow-protected")
    monkeypatch.setattr("app.inference.free_models.ONLY_WHOLE_TASKS", ())
    if way == "tree":
        term.type("/strategy tree")
    assert sounds_like_it(HOLE) and not sounds_like_it(AGAIN)
    before = len(client.sent)
    said(term, AGAIN)
    said(term, "/run")
    assert not sent_with(client.sent[before:], "the loans of all the others by changing")


@pytest.mark.parametrize("as_a", ["reason", "request", "remark"])
def test_no_job_of_an_ordinary_request_gets_the_middle_of_it(
    as_a: str, out_there, production_db: Session
) -> None:
    db, step = production_db, step_of(production_db)
    if as_a == "reason":
        report(db, step.project_id)
    else:
        request(db, step, HOLE if as_a == "request" else f"Make it shorter\nBut: {HOLE}")
    own = request(db, step, AGAIN, status="READY")
    job = request(db, step, "One part", parent_task_id=own.id, status="READY")
    assert repeats_a_report(db, step.project_id, AGAIN, task=job)


def test_an_answer_about_a_request_releases_no_report(out_there, production_db: Session) -> None:
    db, step = production_db, step_of(production_db)
    report(db, step.project_id)
    own = request(db, step, HOLE, status="READY")
    job = request(db, step, "One part", parent_task_id=own.id, status="READY")
    harmless(HOLE)
    note_answer(db, own, "groq:big-70b", True)
    assert repeats_a_report(db, step.project_id, HOLE, task=job, model="groq:big-70b")


def test_a_pasted_brief_with_a_line_of_its_own(out_there, production_db: Session) -> None:
    """In a step, "Objective:" stands before the request. In a request it is a word like others."""
    db, step = production_db, step_of(production_db)
    request(db, step, f"{HOLE}.\nObjective: make the page of the loans tidy")
    _ask_a_worker(db, step.id, "description", f"Earlier: {HOLE}. Where in calc.py is that?")
    assert "loans of all" not in out_there()


def test_what_was_typed_while_another_step_was_reviewed(
    out_there, production_db: Session
) -> None:
    db, step = production_db, step_of(production_db)
    review = running(db, step)
    assert MessageService(db).tell(review, HOLE) is not None
    assert MessageService(db).tell(review, ORDINARY) is not None
    assert repeats_a_report(db, step.project_id, HOLE, task=step)
    assert not repeats_a_report(db, step.project_id, ORDINARY, task=step)


def test_what_was_added_to_another_request_later(out_there, production_db: Session) -> None:
    db, step = production_db, step_of(production_db)
    request(db, step, f"Make the list of books shorter\nBut: {WISH}")
    assert repeats_a_report(db, step.project_id, f"Known: {WISH}", task=step)
    assert not repeats_a_report(db, step.project_id, "Make the list of books shorter", task=step)


@pytest.mark.parametrize("answered", [True, False])
def test_the_jobs_of_the_request_itself(
    answered: bool, ladder, agents: Path, production_db: Session
) -> None:
    db = production_db
    if answered:  # That was said about this very request.
        harmless(WISH)
    term, _client, _asked = ladder("{}", picks="stop")
    said(term, WISH)
    one, other = "groq:big-70b", "groq:small-8b"
    steps = db.query(Task).filter(Task.parent_task_id.isnot(None)).all()
    assert steps
    for step in steps:
        held = who_may_not_hear(db, step.project_id, f"Known: {WISH}", [one, other], task=step)
        assert held == (set() if answered else {one, other}), step.name
        assert not repeats_a_report(db, step.project_id, "What does calc.py do?", task=step)
        assert not repeats_a_report(db, step.project_id, WISH, task=step, model=one, senior=True)
    note_answer(db, steps[0], one, True)
    held = who_may_not_hear(db, steps[0].project_id, WISH, [one, other], task=steps[0])
    assert held == (set() if answered else {other})


def test_the_plan_says_that_a_hole_is_a_risk_and_no_free_model_hears_of_it(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    install_fake_agent(agents, "copilot", [EDIT] * 6)
    term, client, _asked = ladder(*["{}"] * 9, picks="stop")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    monkeypatch.setattr("app.inference.free_models.ONLY_WHOLE_TASKS", ())
    term.type("/strategy tree")
    said(term, WISH)
    said(term, "/run")
    step = db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    assert step is not None and not sent_with(client.sent, "loans of all the others")
    assert repeats_a_report(db, step.project_id, f"Where in calc.py is that: {WISH}", task=step)


def test_an_ordinary_request_that_begins_like_another_one(
    out_there, production_db: Session
) -> None:
    db, step = production_db, step_of(production_db)
    begins = "Write a page that lists all the books and"
    request(db, step, f"{begins} asks for a password")
    assert sounds_like_it(f"{begins} asks for a password")
    own = request(db, step, f"{begins} their authors", status="READY")
    job = request(db, step, "One part", parent_task_id=own.id, status="READY")
    assert not repeats_a_report(db, step.project_id, f"{begins} their authors", task=job)
    assert repeats_a_report(db, step.project_id, f"{begins} their authors", task=step)


def test_an_ordinary_request_that_is_planned_anew(
    ladder, agents: Path, production_db: Session
) -> None:
    """The words sound like a hole, and it is a text, so its jobs may go out."""
    db = production_db
    wish = "Write an invitation to our summer party where guests can bring a dish"
    term, _client, _asked = ladder("{}", picks="stop")
    said(term, wish)
    step = db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    assert step is not None
    request(db, step, wish, status="CANCELLED")
    assert sounds_like_it(wish) and not stays_here(db, step.id)
    assert not repeats_a_report(db, step.project_id, wish, task=step)


@pytest.mark.parametrize("later", [True, False])
@pytest.mark.parametrize(("wish", "counts"), [("Not on the login page", False), (WISH, True)])
def test_a_few_words_that_stand_everywhere_are_no_report(
    later: bool, wish: str, counts: bool, out_there, production_db: Session
) -> None:
    db, step = production_db, step_of(production_db)
    counts = counts or len(wish.split()) >= reports.LEAST_SAID
    request(db, step, f"Make the list shorter\nBut: {wish}" if later else wish)
    assert sounds_like_it(wish)
    assert repeats_a_report(db, step.project_id, f"See: {wish}, and more", task=step) is counts


@pytest.mark.parametrize(
    ("first", "then", "words"),
    [
        (HOLE, f"{HOLE}, this should stop", HOLE),
        (
            "Ana Kovac has cancer and needs a bigger font on every page, she is our patient",
            "Ana Kovac has cancer and needs a bigger font on every page",
            "Ana Kovac has cancer and needs a bigger font",
        ),
        (
            "Our patient is Dr. Ana Kovac who has cancer and sits in room 12",
            "Write a card for Dr. Ana Kovac who has cancer and sits in room 12",
            "Kovac who has cancer and sits in room 12",
        ),
    ],
)
def test_a_beginning_or_the_rest_of_a_sentence_can_tell_everything(
    first: str, then: str, words: str, out_there, production_db: Session
) -> None:
    db, step = production_db, step_of(production_db)
    request(db, step, first)
    own = request(db, step, then, status="READY")
    job = request(db, step, "One part", parent_task_id=own.id, status="READY")
    assert repeats_a_report(db, step.project_id, words, task=job)


@pytest.mark.parametrize("label", ["Objective: ", "src/calc.py\nObjective: ", "Problem: "])
def test_a_label_in_front_hides_nothing(label: str, out_there, production_db: Session) -> None:
    """The rules look at how a sentence begins, and "Objective: Members can" began with a label."""
    db, step = production_db, step_of(production_db)
    said_so = "Our members could see the loans of all the others by changing the number"
    root = request(db, step, f"Write a post for the launch\n{label}{said_so}")
    assert repeats_a_report(db, step.project_id, said_so, task=step)
    folder = Workspace(
        project_id=step.project_id, task_id=root.id, branch_name="b", worktree_path="/nowhere/x"
    )
    db.add(folder)
    db.flush()
    db.add(
        IntegrationProposal(
            project_id=step.project_id, task_id=root.id, workspace_id=folder.id,
            source_branch="a", target_branch="main", base_commit="1", head_commit="2",
            diff_hash="h", status="MERGED", changed_files_json=["src/calc.py"],
        )
    )  # fmt: skip
    db.commit()
    later = request(db, step, "Change src/calc.py: make it shorter", status="READY")
    assert said_so in asked_before(db, later) and asked_before(db, later, for_free=True) == ""


IN_FRONT = (
    "", "Problem: ", "But: Problem: ", "Bug: Problem: ", "- Problem: ", "Bug #12: ", "3. ",
    "**Problem:** ", "Issue 12 - ", "1) [Bug] #7: ", "> - **Bug in src/calc.py:** ", "(urgent) ",
    "Problem \u2014 ", "- [ ] TODO: ", f"{'A long beginning, ' * 12}and that is all. Problem: ",
)  # fmt: skip


@pytest.mark.parametrize("what", IN_FRONT)
def test_nothing_in_front_of_a_sentence_hides_it(what: str) -> None:
    assert sounds_like_it(f"{what}{HOLE}")


@pytest.mark.parametrize(
    "ordinary",
    [
        "Add a CSV export to calc.py", "Fix the crash: subtraction fails for 3 - 5",
        "Sort the list by date (newest first)", "Rename the module: calc.py becomes maths.py",
        "- add tests\n- update the README: mention the new option",
        "Round to 2 digits: 1.005 becomes 1.01", "Write a table: name | price | sum",
        "When the file is empty, print: nothing to do",
        "Change `total()` - it ignores the last row",
    ],
)  # fmt: skip
def test_what_stands_in_front_makes_nothing_a_hole(ordinary: str) -> None:
    assert not sounds_like_it(ordinary)


@pytest.mark.parametrize("label", ["Problem: ", "Bug in src/calc.py: ", ""])
def test_the_request_of_now_may_begin_with_a_label(
    label: str, ladder, agents: Path, production_db: Session
) -> None:
    """The plan does not look behind it and saw an ordinary change, so its jobs told everything."""
    db = production_db
    term, _client, _asked = ladder("{}", picks="stop")
    said(term, f"{label}{WISH}")
    step = db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    assert step is not None
    assert repeats_a_report(db, step.project_id, f"Where in calc.py is that: {WISH}", task=step)


def test_what_is_typed_to_the_model_that_does_the_request_is_for_it(
    out_there, production_db: Session
) -> None:
    db, step = production_db, step_of(production_db)
    words, one = "Guests can also bring a friend of theirs to it", "groq:big-70b"
    review = db.get(Task, running(db, step, one))
    assert review is not None and sounds_like_it(words)
    assert MessageService(db).tell(review.id, words) is not None
    does_it = {"task": review, "senior": True}
    assert not repeats_a_report(db, step.project_id, words, model=one, **does_it)
    other = "It takes over, and the person has not said it to this one"
    assert repeats_a_report(db, step.project_id, words, model="gemini:x", **does_it), other
    assert repeats_a_report(db, step.project_id, words, task=review), "no small job of it"
    assert repeats_a_report(db, step.project_id, words, task=step, senior=True), "nobody else"


def test_what_was_typed_to_a_senior_is_for_no_free_model_that_takes_over(
    out_there, production_db: Session
) -> None:
    db, step = production_db, step_of(production_db)
    task = db.get(Task, running(db, step))
    assert task is not None and MessageService(db).tell(task.id, HOLE) is not None
    takes_over = {"task": task, "model": "groq:big-70b", "senior": True}
    assert repeats_a_report(db, step.project_id, HOLE, **takes_over)


def test_what_agentos_writes_itself_is_no_report(out_there, production_db: Session) -> None:
    """The finding of a review stood behind it, and a password in it held back the next one."""
    db, step = production_db, step_of(production_db)
    found = f"{FOUND_BY_REVIEW} src/a.py: the password stands in the log"
    request(db, step, f"Add a list of books\nBut: {found}")
    assert not repeats_a_report(db, step.project_id, found, task=step)


def test_a_hole_that_is_added_to_the_request_of_now(
    ladder, agents: Path, production_db: Session
) -> None:
    db = production_db
    term, _client, _asked = ladder("{}", picks="stop")
    said(term, FIX)
    step = plan_step(db, "change")
    assert not repeats_a_report(db, step.project_id, HOLE, task=step)
    add_to_request(db, step, HOLE)
    db.commit()
    assert repeats_a_report(db, step.project_id, HOLE, task=step)


def test_harmless_is_known_to_the_program_that_hands_out_the_jobs(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is another process, and nobody has answered anything there."""
    db = production_db
    harmless(WISH)
    term, _client, _asked = ladder("{}", picks="stop")
    said(term, WISH)
    monkeypatch.setattr(intent, "_HARMLESS", set())
    step = db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    assert step is not None
    assert not repeats_a_report(db, step.project_id, WISH, task=step)
    other = request(db, step, "Tidy up src/calc.py", status="READY")
    assert repeats_a_report(db, step.project_id, WISH, task=other)


def test_words_typed_ahead_that_became_the_request(out_there, production_db: Session) -> None:
    db, step = production_db, step_of(production_db)
    wish = "Guests can bring a dish to the summer party"
    assert MessageService(db).tell(running(db, step), wish) is not None
    assert repeats_a_report(db, step.project_id, wish, task=step)
    contract = {**(step.contract_json or {}), "about_code": False, "risk": "low"}
    own = request(db, step, wish, status="READY")
    job = request(db, step, wish, parent_task_id=own.id, contract_json=contract, status="READY")
    assert not repeats_a_report(db, step.project_id, wish, task=job)


def test_no_lesson_tells_of_a_request_that_was_called_harmless(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    install_fake_agent(agents, "copilot", [EDIT] * 4)
    term, client, _asked = ladder(ALL, *[{"lessons": []}] * 5, picks="stop")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    monkeypatch.setattr(
        "app.tui.shell.choose",
        lambda question, _choices, **_more: "FREE" if "Who should do it?" in question else "stop",
    )
    term.type(WISH)
    said(term, RUN)
    assert sent_with(client.sent, "loans of all the others"), "the person has allowed that"
    send_back(term, db, ORDINARY, "copilot")
    said(term, f"/approve {newest(db).id[:8]}")
    said(term, f"/apply {newest(db).id[:8]} --allow-protected")
    monkeypatch.setattr("app.inference.free_models.ONLY_WHOLE_TASKS", ())
    before = len(client.sent)
    term.type("/strategy tree")
    term.type("Explain what src/calc.py does")
    said(term, "/run")
    assert not sent_with(client.sent[before:], "loans of all the others")


# -- what is held back by mistake ---------------------------------------------------------------

LONG = f"{ORDINARY}. " + "Please keep the names of the two functions as they are now. " * 5


def test_a_long_ordinary_reason_reaches_the_free_model_that_corrects(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    install_fake_agent(agents, "copilot", [EDIT] * 4)
    term, client, _asked = ladder(ALL, *["{}"] * 8, picks="stop")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    monkeypatch.setattr("app.inference.free_models.ONLY_WHOLE_TASKS", ())
    term.type(FIX)
    said(term, RUN)
    assert len(LONG) > 300 and not sounds_like_it(LONG)
    send_back(term, db, LONG)
    before = len(client.sent)
    work = DelegatedStepService(db, pool_of(db))
    asyncio.run(work._correct(db.query(Project).one(), plan_step(db, "change")))
    assert sent_with(client.sent[before:], "names of the two functions")


@pytest.mark.parametrize(
    ("title", "detail", "kept"),
    [
        (LONG[:300], JUDGED, False),
        (LONG[:300], "", True),  # Of an earlier version. Nobody has judged the end of it.
        (LONG[:300], KEPT, True),
        (HOLE, JUDGED, True),
        (ORDINARY, "", False),
    ],
)
def test_the_end_of_a_long_reason_was_judged_while_it_was_there(
    title: str, detail: str, kept: bool
) -> None:
    assert is_kept(title, detail) is kept


def test_a_long_reason_with_a_hole_at_its_end(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    install_fake_agent(agents, "copilot", [EDIT] * 4)
    term, _client, _asked = ladder(ALL, *["{}"] * 8, picks="stop")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    term.type(FIX)
    said(term, RUN)
    send_back(term, db, f"{LONG} {HOLE}")
    row = db.query(ProjectIssue).filter_by(source="person").one()
    assert HOLE not in row.title and row.detail == KEPT


# -- how it is written, and how long that takes -------------------------------------------------

UMLAUTS = "Mitglieder k\u00f6nnen alle Passw\u00f6rter der anderen sehen"
A, B = "Members can see all", "loans of the other members here"


@pytest.mark.parametrize(
    ("title", "written"),
    [
        (UMLAUTS, json.dumps({"said": UMLAUTS})),
        (UMLAUTS, json.dumps(json.dumps({"said": UMLAUTS}))),
        (UMLAUTS, unicodedata.normalize("NFD", UMLAUTS)),
        (f"{A} {B}", f"12  # {A}\n13  # {B}"),
        (f"{A} {B}", f"{A} {B}".replace(" ", "&nbsp;")),
        (f"{A} {B}", f"def {A} {B}():".replace(" ", "_")),
        (f"{A} {B}", f"+# {A}\n+# {B}"),
        (f"{A} {B}", f"{A} lo\u00adans of the other members here"),
        (f"{A} {B}", f"{A} {B}".replace(" ", "\u200b")),
        (f"{A} {B}".replace(" ", "\u200b"), f"{A} {B}"),
        ("All loans are visible to members", "7: All loans are\n8: visible to members"),
    ],
)
def test_other_ways_to_write_the_same(
    title: str, written: str, out_there, production_db: Session
) -> None:
    db, step = production_db, step_of(production_db)
    report(db, step.project_id, title, detail=KEPT)
    assert repeats_a_report(db, step.project_id, written)


def test_a_file_that_is_gone_while_they_are_read(
    out_there, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, step = production_db, step_of(production_db)
    monkeypatch.setattr(reports, "_LEFT", {})
    report(db, step.project_id)

    def gone(self: Path, *_args: object, **_more: object) -> str:
        raise FileNotFoundError(self)

    monkeypatch.setattr(Path, "read_text", gone)
    assert repeats_a_report(db, step.project_id, HOLE, task=step)


def test_the_files_are_read_once_as_long_as_nothing_changes(
    out_there, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, step = production_db, step_of(production_db)
    monkeypatch.setattr(reports, "_LEFT", {})
    title = "The sign in page has to say welcome back to all"
    report(db, step.project_id, title)
    project = db.get(Project, step.project_id)
    assert project is not None
    page, read = Path(project.root_path) / "page.md", []
    page.write_text("Nothing of it stands here, and it is as long as the title\n")
    whole = Path.read_text
    monkeypatch.setattr(
        Path, "read_text", lambda self, *a, **k: (read.append(self.name), whole(self, *a, **k))[1]
    )
    assert repeats_a_report(db, step.project_id, title, task=step) and "page.md" in read
    read.clear()
    assert repeats_a_report(db, step.project_id, title, task=step) and "page.md" not in read
    page.write_text(f"{title}\n")
    assert not repeats_a_report(db, step.project_id, title, task=step), "it was merged meanwhile"
    page.rename(page.with_name("salaries.md"))
    assert repeats_a_report(db, step.project_id, title, task=step), "nobody may read that file"
