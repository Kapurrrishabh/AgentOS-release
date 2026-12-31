"""Whoever sends a change back can report a hole with it, or tell of somebody.

Until version 0.3.0 only requests were looked at for holes. The reason went to the free model that
had made the change. The person decides about it as about a request: they see all of it.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import (
    IntegrationProposal,
    Project,
    Task,
    TaskCheckpoint,
    TaskDependency,
)
from app.database.models import Session as SessionRow
from app.memory.packet import PacketBuilder
from app.orchestration import intent
from app.orchestration.intent import harmless
from app.security.private_work import (
    may_go_out,
    note_answer,
    reasons_that_stay,
    stays_here,
    stays_with_seniors,
)
from app.services.earlier import asked_before
from app.services.senior_yes import leave_to_senior
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_api_seniors import NAME, clock, senior  # noqa: F401
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_ladder import ALL, EDIT, FIX, begun, files, ladder  # noqa: F401
from app.tests.test_orchestration import plan_step
from app.tests.test_senior_handover import said
from app.tests.test_workflow_end_to_end import agents, repo  # noqa: F401
from app.tui import shell

RUN = "/run --scope src/,tests/"
HOLE = "Members can see the loans of all the others by changing the number"
PRIVATE = "Our patients have to be sorted by their birth dates"
LOGIN = "The login link belongs at the top"
# The word that says it comes after the 300th character.
LONG = (
    "I have tried it with two accounts. " + "First I opened the list of my own loans. " * 8
    + "In the end this is a security vulnerability"
)
ORDINARY = "The second number should be 1 if nobody gives one"
BETTER = files(
    src__calc_py="def add(a, b):\n    return a + b\n\n\ndef sub(a, b=1):\n    return a - b"
)


@pytest.fixture(autouse=True)
def nobody_has_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intent, "_HARMLESS", set())


@pytest.fixture
def sent_back(ladder, agents: Path, production_db: Session, monkeypatch):  # noqa: ANN001, ANN201, F811
    """A finished change that the person sends back with these words."""
    log = install_fake_agent(agents, "copilot", [EDIT] * 3)

    def start(reason: str, answer: str | None = None):  # noqa: ANN202
        term, client, _asked = ladder(ALL, BETTER, picks="stop")
        seen: list[str] = []
        usual = shell.choose

        def person(question: str, choices: object, **more: object) -> str | None:
            if "Who should do it?" in question:
                seen.append(question)
                return answer
            return usual(question, choices, **more)

        monkeypatch.setattr("app.tui.shell.choose", person)
        term.type(FIX)
        said(term, RUN)
        assert len(client.sent) == 1, "the change itself was made by the free model"
        change = production_db.query(IntegrationProposal).one()
        start.term = term
        if start.left_to:
            leave_to_senior(production_db, plan_step(production_db, "change"), start.left_to)
        if start.before_deny:
            term.type(start.before_deny)
        shown = said(term, f"/deny {change.id[:8]} {reason}")
        said(term, f"/resume {change.task_id[:8]}")
        out = said(term, RUN)
        return client, seen, log, shown, out

    start.before_deny = start.left_to = ""
    return start


def test_an_ordinary_reason_goes_to_the_free_model_as_before(sent_back) -> None:
    client, seen, log, _shown, out = sent_back(ORDINARY)
    assert not seen and len(client.sent) == 2 and begun(log) == 0, out
    assert ORDINARY in json.dumps(client.sent[1], default=str)


@pytest.mark.parametrize(
    ("reason", "answer"), [(HOLE, None), (HOLE, "SENIOR"), (PRIVATE, "FREE"), (LOGIN, "FREE")]
)
def test_a_hole_or_private_words_stay_with_the_seniors(
    reason: str, answer: str | None, sent_back, production_db: Session
) -> None:
    client, seen, log, shown, out = sent_back(reason, answer)
    if reason == HOLE:
        assert len(seen) == 1 and reason in " ".join(shown.replace("|", " ").split()), shown
    else:  # Such words are kept back elsewhere, too. A question would promise what is not kept.
        assert not seen and "no free model on the internet gets these words" in shown, shown
    assert len(client.sent) == 1, "no free model gets a word of it"
    assert begun(log) == 0, "and no senior begins without a yes"
    assert "You sent the change back" in out, out
    row = production_db.query(TaskCheckpoint).filter_by(checkpoint_type="correction").one()
    assert row.payload_json["stays_here"] is True


def test_the_person_can_call_it_harmless(sent_back) -> None:
    client, seen, _log, _shown, out = sent_back(HOLE, "FREE")
    assert len(seen) == 1 and len(client.sent) == 2, out
    assert HOLE in json.dumps(client.sent[1], default=str)


def test_an_earlier_yes_does_not_cover_what_is_said_later(
    sent_back, production_db: Session
) -> None:
    client, _seen, _log, _shown, _out = sent_back(HOLE)
    step = plan_step(production_db, "change")
    row = production_db.query(TaskCheckpoint).filter_by(checkpoint_type="correction").one()
    note_answer(production_db, step, NAME, True)
    yes = (
        production_db.query(TaskCheckpoint)
        .filter_by(checkpoint_type="private_work_may_go_out")
        .order_by(TaskCheckpoint.created_at.desc())
        .first()
    )
    assert yes is not None
    assert not stays_here(production_db, step.id, NAME, senior=True), "asked after it, a yes counts"
    yes.created_at = row.created_at.replace(year=row.created_at.year - 1)
    production_db.commit()
    assert stays_here(production_db, step.id, NAME, senior=True), "a yes from before does not"
    assert len(client.sent) == 1


def test_it_is_not_told_to_free_models_as_a_known_problem(
    sent_back, production_db: Session
) -> None:
    sent_back(HOLE)
    project = production_db.query(Project).first()
    step = plan_step(production_db, "change")
    assert project is not None
    about = PacketBuilder(production_db, project)
    assert HOLE in about._issues(step, ["src/calc.py"])
    assert HOLE not in about._issues(step, ["src/calc.py"], for_free=True)


@pytest.mark.parametrize("reason", [LONG, PRIVATE])
def test_nor_the_beginning_of_a_long_one_or_private_words(
    reason: str, sent_back, production_db: Session
) -> None:
    client, _seen, _log, _shown, _out = sent_back(reason)
    project, step = production_db.query(Project).first(), plan_step(production_db, "change")
    assert project is not None and len(client.sent) == 1
    about = PacketBuilder(production_db, project)
    assert reason[:40] in about._issues(step, ["src/calc.py"])
    assert reason[:40] not in about._issues(step, ["src/calc.py"], for_free=True)


def test_a_reason_that_an_older_version_kept_is_judged_now(
    sent_back, production_db: Session
) -> None:
    sent_back(HOLE)
    step = plan_step(production_db, "change")
    row = production_db.query(TaskCheckpoint).filter_by(checkpoint_type="correction").one()
    row.payload_json = {k: v for k, v in row.payload_json.items() if k != "stays_here"}
    production_db.commit()
    assert stays_here(production_db, step.id, senior=True)
    row.payload_json = {**row.payload_json, "said_by": "checks"}
    production_db.commit()
    assert not stays_here(production_db, step.id, senior=True), "what a check says is no report"


def test_whoever_names_a_model_sees_what_it_would_get(
    sent_back, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _seen, _log, _shown, out = sent_back(HOLE)
    assert "/run <model>" in out, out
    term = sent_back.term
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: False)
    out = said(term, f"/run {NAME} --scope src/,tests/")
    assert HOLE in " ".join(out.replace("|", " ").split()) and len(client.sent) == 1, out


def test_a_model_is_not_offered_for_words_that_it_may_not_get_anyway(
    sent_back, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _seen, _log, _shown, out = sent_back(LOGIN)
    assert "You sent the change back" in out and "/run <model>" not in out, out
    asked: list[str] = []
    monkeypatch.setattr(
        "app.tui.shell._confirm_tui_ask_action", lambda question: not asked.append(question)
    )
    out = said(sent_back.term, f"/run {NAME} --scope src/,tests/")
    assert "No free model on the internet gets them" in " ".join(out.split()), out
    assert not asked and len(client.sent) == 1, out


PATIENTS = "The patients who came twice are counted twice"
DIARY = "Everybody can read the diary of the others"


def _said_later(db: Session, step: Task, reason: str, *, by: str = "person") -> None:
    first = db.query(TaskCheckpoint).filter_by(checkpoint_type="correction").first()
    assert first is not None
    db.add(
        TaskCheckpoint(
            task_id=step.id, checkpoint_type="correction",
            payload_json={"said_by": by, "reason": reason, "stays_here": False},
            created_at=first.created_at + timedelta(seconds=5),
        )
    )  # fmt: skip
    db.commit()


@pytest.mark.parametrize(("later", "by"), [(ORDINARY, "person"), ("unit tests failed", "checks")])
def test_whoever_corrects_gets_the_last_reason_and_nothing_else_opens(
    later: str, by: str, sent_back, production_db: Session
) -> None:
    """The one before it is not sent to the model that corrects. But a senior is told of it, and
    AgentOS learns from it, so no small job, no note and no lesson of the request goes out."""
    sent_back(HOLE)
    step = plan_step(production_db, "change")
    _said_later(production_db, step, later, by=by)
    assert reasons_that_stay(production_db, step, last_only=True) == []
    assert not stays_here(production_db, step.id, senior=True)
    assert [reason for reason, _at in reasons_that_stay(production_db, step)] == [HOLE]
    assert stays_here(production_db, step.id), "for everything else, each reason counts"


def test_a_yes_for_the_correction_opens_no_small_job(sent_back, production_db: Session) -> None:
    """The question shows what the model gets. What a senior writes into a job is not in it."""
    sent_back(HOLE)
    step = plan_step(production_db, "change")
    note_answer(production_db, step, NAME, True)
    assert may_go_out(production_db, step, NAME, senior=True)
    assert not may_go_out(production_db, step, NAME)
    assert stays_here(production_db, step.id, NAME)


def test_an_older_private_reason_is_never_learned_from(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """At the terminal, from the first change to the next request. The request names a file with
    patients, so its words sound private to nobody, and no question was ever asked."""
    wish = "Fix the crash in subtraction in calc.py, as patients.py needs it"
    install_fake_agent(agents, "copilot", [EDIT] * 4)
    term, client, _asked = ladder(ALL, BETTER, *[{"lessons": []}] * 5, picks="stop")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    term.type(wish)
    said(term, RUN)
    for reason, who in ((PATIENTS, "copilot"), (ORDINARY, NAME)):
        change = production_db.query(IntegrationProposal).order_by(
            IntegrationProposal.created_at.desc()
        ).first()  # fmt: skip
        assert change is not None
        said(term, f"/deny {change.id[:8]} {reason}")
        said(term, f"/resume {change.task_id[:8]}")
        said(term, f"/run {who} --scope src/,tests/")
    change = production_db.query(IntegrationProposal).order_by(
        IntegrationProposal.created_at.desc()
    ).first()  # fmt: skip
    assert change is not None
    said(term, f"/approve {change.id[:8]}")
    said(term, f"/apply {change.id[:8]} --allow-protected")
    assert ORDINARY in json.dumps(client.sent, default=str), "the harmless one was corrected"
    monkeypatch.setattr("app.inference.free_models.ONLY_WHOLE_TASKS", ())
    said(term, "/strategy tree")
    term.type("Explain what src/calc.py does")
    said(term, "/run")
    assert PATIENTS not in json.dumps(client.sent, default=str)
    kept = production_db.query(TaskCheckpoint.payload_json).filter(
        TaskCheckpoint.checkpoint_type.notin_(["correction"])
    )
    assert PATIENTS not in json.dumps([row[0] for row in kept], default=str), "nor kept for later"


@pytest.mark.parametrize("answer", [None, "FREE"])
def test_no_question_is_asked_whose_answer_does_not_count(
    answer: str | None, sent_back, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run itself knows more private words than the first look, such as a diary."""
    client, seen, _log, shown, out = sent_back(DIARY, answer)
    assert not seen and "no free model on the internet gets these words" in shown, shown
    assert "/run <model>" not in out, out
    asked: list[str] = []
    monkeypatch.setattr(
        "app.tui.shell._confirm_tui_ask_action", lambda question: bool(asked.append(question))
    )
    said(sent_back.term, f"/run {NAME} --scope src/,tests/")
    assert not [question for question in asked if "may " + NAME in question]
    assert len(client.sent) == 1


def test_a_yes_shows_the_words_of_a_step_whose_result_flows_in(
    sent_back, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent_back(HOLE)
    step = plan_step(production_db, "change")
    root = Task(
        project_id=step.project_id, status="READY", name="Another", role_required="coder",
        description="Add a line to README.md", acceptance_criteria=[],
    )  # fmt: skip
    production_db.add(root)
    production_db.flush()
    later = Task(
        project_id=step.project_id, parent_task_id=root.id, status="READY", name="A step",
        description="Add a line to README.md", role_required="coder", acceptance_criteria=[],
    )  # fmt: skip
    production_db.add(later)
    production_db.flush()
    production_db.add(
        TaskDependency(task_id=later.id, depends_on_task_id=step.id, dependency_type="x")
    )
    step.status = "COMPLETED"
    production_db.commit()
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: False)
    out = said(sent_back.term, f"/run {NAME} {later.id[:8]} --scope README.md")
    assert HOLE in " ".join(out.replace("|", " ").split()), out


def test_a_senior_does_not_go_on_in_the_session_of_a_free_model(
    sent_back, production_db: Session
) -> None:
    _client, _seen, log, _shown, _out = sent_back(PRIVATE)
    session = production_db.query(SessionRow).filter(SessionRow.task_id.isnot(None)).first()
    assert session is not None
    leave_to_senior(production_db, plan_step(production_db, "change"), "copilot")
    out = said(sent_back.term, f"/resume {session.id}")
    prompts = json.dumps(read_log(log, "prompt"))
    assert begun(log) == 1 and PRIVATE in prompts, out
    assert "did the whole task" not in prompts and "was interrupted" not in prompts, prompts


def test_a_yes_for_another_step_of_the_request_shows_the_words_too(
    sent_back, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _seen, _log, _shown, _out = sent_back(HOLE)
    step = plan_step(production_db, "change")
    other = Task(
        project_id=step.project_id, parent_task_id=step.parent_task_id, status="READY",
        name="Say it in the readme", description="Add a line to README.md", role_required="coder",
        acceptance_criteria=[],
    )  # fmt: skip
    production_db.add(other)
    production_db.commit()
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: False)
    out = said(sent_back.term, f"/run {NAME} {other.id[:8]} --scope README.md")
    assert HOLE in " ".join(out.replace("|", " ").split()) and len(client.sent) == 1, out


def test_after_a_yes_that_was_shown_the_named_model_gets_it(
    sent_back, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _seen, log, _shown, _out = sent_back(HOLE)
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    out = said(sent_back.term, f"/run {NAME} --scope src/,tests/")
    assert len(client.sent) == 2 and begun(log) == 0, out
    assert HOLE in json.dumps(client.sent[1], default=str)


def test_no_question_if_a_senior_has_the_step_already(
    sent_back, production_db: Session
) -> None:
    sent_back.left_to = "copilot"
    _client, seen, _log, _shown, _out = sent_back(HOLE, "FREE")
    assert not seen


def test_the_words_of_a_check_are_no_report(production_db: Session, sent_back) -> None:
    sent_back(ORDINARY)
    rows = production_db.query(TaskCheckpoint).filter_by(checkpoint_type="correction").all()
    assert [row.payload_json["stays_here"] for row in rows] == [False]
    row = rows[0]
    row.payload_json = {"said_by": "checks", "reason": HOLE}
    production_db.commit()
    assert reasons_that_stay(production_db, plan_step(production_db, "change")) == []


def test_a_request_that_builds_on_it_is_kept_back_and_an_older_yes_does_not_help(
    sent_back, production_db: Session
) -> None:
    sent_back(HOLE)
    step = plan_step(production_db, "change")
    root = Task(
        project_id=step.project_id, status="READY", name="Another request", role_required="coder",
        description="Add a line to README.md", acceptance_criteria=[],
    )  # fmt: skip
    production_db.add(root)
    production_db.flush()
    later = Task(
        project_id=step.project_id, parent_task_id=root.id, status="READY", name="A step",
        description="Add a line to README.md", role_required="coder", acceptance_criteria=[],
    )  # fmt: skip
    production_db.add(later)
    production_db.flush()
    assert not stays_here(production_db, later.id, senior=True)
    production_db.add(
        TaskDependency(task_id=later.id, depends_on_task_id=step.id, dependency_type="x")
    )
    note_answer(production_db, later, NAME, True)
    assert may_go_out(production_db, later, NAME, senior=True)
    assert not may_go_out(production_db, later, NAME), "it is a yes for the correction only"
    yes = (
        production_db.query(TaskCheckpoint)
        .filter_by(checkpoint_type="private_work_may_go_out", task_id=root.id)
        .one()
    )
    yes.created_at = yes.created_at.replace(year=yes.created_at.year - 1)
    production_db.commit()
    assert stays_here(production_db, later.id, NAME, senior=True)


def test_an_earlier_request_with_a_hole_is_not_told_to_free_models(
    production_db: Session, sent_back
) -> None:
    sent_back(ORDINARY)
    step = plan_step(production_db, "change")
    change = production_db.query(IntegrationProposal).first()
    root = production_db.get(Task, step.parent_task_id)
    assert change is not None and root is not None
    change.status, change.changed_files_json = "MERGED", ["src/calc.py"]
    later = Task(
        project_id=step.project_id, status="READY", name="Later", role_required="coder",
        description="Tidy up src/calc.py", acceptance_criteria=[],
    )  # fmt: skip
    production_db.add(later)
    for wish in (HOLE, f"{'Tidy up calc.py. ' * 50}{HOLE}"):  # Also behind the 700th character.
        root.description = wish
        production_db.commit()
        assert wish[:30] in asked_before(production_db, later)
        assert asked_before(production_db, later, for_free=True) == ""


def test_a_change_that_cannot_be_rejected_brings_no_question(
    sent_back, production_db: Session
) -> None:
    _client, seen, _log, _shown, _out = sent_back(HOLE)
    change = production_db.query(IntegrationProposal).one()
    change.status = "MERGED"
    production_db.commit()
    said(sent_back.term, f"/deny {change.id[:8]} {HOLE} again")
    assert len(seen) == 1


def test_the_request_and_not_the_window_says_whether_it_is_asked(
    sent_back, production_db: Session
) -> None:
    sent_back.before_deny = "/strategy senior"
    client, seen, _log, _shown, _out = sent_back(HOLE, "FREE")
    assert len(seen) == 1 and len(client.sent) == 2


def test_only_the_same_words_are_harmless() -> None:
    harmless(HOLE)
    assert not stays_with_seniors(HOLE)
    assert stays_with_seniors(f"{HOLE}. And of the staff")
    assert not stays_with_seniors(ORDINARY)
