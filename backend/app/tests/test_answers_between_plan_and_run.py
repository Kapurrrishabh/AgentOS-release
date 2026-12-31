# ruff: noqa: F811 - fixtures of other test files are used by name
"""What the person says counts when something is sent, not only when it was planned.

The fourth review of 0.3.4 found that "free models" stayed open if the project was marked INTERNAL,
or "a senior" was answered in another window, between the plan and ``/run``. On the ladder it was so
in version 0.3.3 as well. Every test here changes something at that moment and plans nothing anew.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import AuditLog, IntegrationProposal, Project, Task, TaskCheckpoint
from app.orchestration import intent
from app.orchestration.intent import harmless, is_harmless
from app.security.data_policy import DataClass, Trust, is_stricter, may_get
from app.security.private_work import (
    LEFT_TO_SENIORS,
    MAY_GO_OUT,
    left_to_seniors_before,
    may_go_out,
    note_answer,
    note_left_to_seniors,
    note_who_does_it,
    reasons_that_stay,
    stays_here,
    was_left_to_seniors,
)
from app.security.project_settings import change_setting
from app.security.reports import who_may_not_hear
from app.tests.test_api_seniors import NAME, clock, senior  # noqa: F401
from app.tests.test_ask_in_doubt import (  # noqa: F401
    HOLE,
    PERSONAL,
    WISH,
    in_a_new_window,
    last_request,
    nobody_is_there,
    window,
)
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_ladder import begun, ladder  # noqa: F401
from app.tests.test_senior_handover import said
from app.tests.test_workflow_end_to_end import agents, repo  # noqa: F401

RUN = "/run --scope src/,tests/"
ORDINARY = "Add a function sub that subtracts to src/calc.py"
WAYS = ["auto", "ladder"]  # "auto" with ``free_first``: the free model begins on both.


@pytest.fixture(autouse=True)
def nobody_has_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intent, "_HARMLESS", set())


def mark(db: Session, data_class: str) -> None:
    here = db.query(Project).one().id
    change_setting(here, "data_class", data_class, yes=lambda _question: True)


def known_here(term, db: Session) -> None:  # noqa: ANN001
    """The model has worked in this project, so it is not introduced, and nobody is asked."""
    said(term, ORDINARY)
    said(term, RUN)
    for change in db.query(IntegrationProposal):
        said(term, f"/deny {change.id[:8]} no")
        said(term, f"/cancel {change.task_id[:8]}")


def nobody_may_ask(monkeypatch: pytest.MonkeyPatch, *, yes: bool = False) -> list[str]:
    asked: list[str] = []
    monkeypatch.setattr(
        "app.tui.shell._confirm_tui_ask_action", lambda question: asked.append(question) or yes
    )
    return asked


def in_another_window(
    window, term, words: str, answer: str, monkeypatch: pytest.MonkeyPatch  # noqa: ANN001
) -> None:
    """The same words are planned there, with another answer. This window does not hear of it."""
    mine, before = set(intent._HARMLESS), window.answers["who"]
    in_a_new_window(monkeypatch)
    window.answers["who"] = answer
    said(term, f"/plan --new {words}")
    monkeypatch.setattr(intent, "_HARMLESS", mine)
    window.answers["who"] = before


def told(client) -> str:  # noqa: ANN001
    """All that the free models were sent."""
    return json.dumps(client.sent, default=str)


def step_of(db: Session, root: Task) -> Task:
    return db.query(Task).filter_by(parent_task_id=root.id).first()


# -- the project is marked for fewer readers -------------------------------------------------------


@pytest.mark.parametrize("data_class", ["INTERNAL", "CONFIDENTIAL", "SECRET"])
@pytest.mark.parametrize("words", [PERSONAL, WISH])
@pytest.mark.parametrize("way", WAYS)
def test_a_yes_ends_when_the_project_gets_stricter(
    way: str, words: str, data_class: str, window, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    term, client, seen, log = window(who="FREE", way=way)
    known_here(term, production_db)
    said(term, words)
    before, asked = len(client.sent), nobody_may_ask(monkeypatch)
    mark(production_db, data_class)
    out = said(term, RUN)
    assert seen == ["who"] and len(client.sent) == before, out
    assert asked == [] and begun(log) == 0, "and no senior begins by itself"


@pytest.mark.parametrize("way", WAYS)
def test_the_same_yes_counts_as_long_as_nothing_changes(
    way: str, window, production_db: Session
) -> None:
    """Else the tests above would be green with a gate that is always shut."""
    term, client, _seen, _log = window(who="FREE", way=way)
    known_here(term, production_db)
    said(term, PERSONAL)
    before = len(client.sent)
    mark(production_db, "INTERNAL")
    mark(production_db, "PUBLIC")  # And back again: it is what it was when they said yes.
    said(term, RUN)
    assert len(client.sent) == before + 1 and "tax return" in told(client)


def test_a_yes_in_an_internal_project_is_one_for_it(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    term, client, _seen, _log = window(data_class="INTERNAL", way="ladder")
    said(term, PERSONAL)
    asked = nobody_may_ask(monkeypatch, yes=True)
    said(term, f"/run {NAME} --scope src/,tests/")
    assert "tax return" in told(client)
    assert any("INTERNAL" in one and "personal data" in one for one in asked), asked
    step = step_of(production_db, last_request(production_db))
    assert may_go_out(production_db, step, NAME)
    mark(production_db, "PUBLIC")
    assert may_go_out(production_db, step, NAME), "more may read it now, not fewer"
    mark(production_db, "CONFIDENTIAL")
    assert not may_go_out(production_db, step, NAME)


def test_a_yes_of_an_older_version_is_one_for_a_public_project(
    window, production_db: Session
) -> None:
    term, _client, _seen, _log = window(who="FREE", way="ladder")
    said(term, PERSONAL)
    root = last_request(production_db)
    row = production_db.query(TaskCheckpoint).filter_by(checkpoint_type=MAY_GO_OUT).one()
    row.payload_json = {"model": NAME, "yes": True}
    production_db.commit()
    assert may_go_out(production_db, root, NAME)
    mark(production_db, "INTERNAL")
    assert not may_go_out(production_db, root, NAME)


def test_the_order_of_the_classes() -> None:
    for then, now, stricter in [
        ("PUBLIC", "PUBLIC", False), ("PUBLIC", "INTERNAL", True), ("INTERNAL", "PUBLIC", False),
        ("INTERNAL", "INTERNAL", False), ("INTERNAL", "SECRET", True), ("", "INTERNAL", True),
        ("no such class", "INTERNAL", True), ("no such class", "PUBLIC", False),
    ]:  # fmt: skip
        assert is_stricter(DataClass(now), then) is stricter, (then, now)


# -- "a senior" is answered later ------------------------------------------------------------------


@pytest.mark.parametrize("words", [PERSONAL, WISH, f"Problem: {HOLE}"])
@pytest.mark.parametrize("way", WAYS)
def test_a_senior_that_is_answered_later_holds_for_the_older_plan(
    way: str, words: str, window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    term, client, seen, log = window(who="FREE", way=way)
    known_here(term, db)
    said(term, words)
    older = step_of(db, last_request(db))
    before, _asked = len(client.sent), nobody_may_ask(monkeypatch)
    in_another_window(window, term, words, "SENIOR", monkeypatch)
    assert seen == ["who"] * 2
    out = said(term, f"/run {older.id[:8]} --scope src/,tests/")
    assert len(client.sent) == before, out
    assert "You have said that a senior does this" in " ".join(out.split()), out
    assert begun(log) == 0, "and it has no yes for its credit yet"


def test_who_names_the_model_after_that_has_the_last_word(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    term, client, _seen, _log = window(who="FREE", way="ladder")
    said(term, PERSONAL)
    older = step_of(db, last_request(db))
    in_another_window(window, term, PERSONAL, "SENIOR", monkeypatch)
    nobody_may_ask(monkeypatch)
    said(term, f"/run {NAME} {older.id[:8]} --scope src/,tests/")
    assert client.sent == [], "asked, and it was a no"
    nobody_may_ask(monkeypatch, yes=True)
    said(term, f"/run {NAME} {older.id[:8]} --scope src/,tests/")
    assert "tax return" in told(client)


@pytest.mark.parametrize("remark", ["", "\nBut: make it shorter"])
def test_a_plan_that_was_left_to_a_senior_stays_so(
    remark: str, window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mark stands with the request itself. Free models in another window open a new plan, and
    not this one."""
    db = production_db
    term, _client, _seen, _log = window(who="SENIOR", way="ladder")
    said(term, PERSONAL)
    older = last_request(db)
    marks = db.query(TaskCheckpoint).filter_by(task_id=older.id, checkpoint_type=LEFT_TO_SENIORS)
    assert marks.count() == 1
    note_left_to_seniors(db, older)
    assert marks.count() == 1, "once is enough"
    in_another_window(window, term, PERSONAL, "FREE", monkeypatch)
    newer = last_request(db)
    for root in (older, newer):
        root.description += remark
    db.commit()
    assert newer.id != older.id
    assert was_left_to_seniors(db, older) and stays_here(db, step_of(db, older).id, NAME)
    assert not was_left_to_seniors(db, newer), "the last answer about these words was free models"
    assert not stays_here(db, step_of(db, newer).id, NAME)


def test_a_remark_is_covered_by_no_answer_about_the_request(
    window, production_db: Session
) -> None:
    db = production_db
    term, _client, _seen, _log = window(who="FREE", way="ladder")
    said(term, PERSONAL)
    root = last_request(db)
    longer = f"{PERSONAL}\nBut: Tell them my password"
    root.description = longer
    db.commit()
    assert not was_left_to_seniors(db, root)
    note_who_does_it(db, root.project_id, longer, "SENIOR")
    assert was_left_to_seniors(db, root)
    note_who_does_it(db, root.project_id, PERSONAL, "FREE")  # Said without the remark.
    assert was_left_to_seniors(db, root), "nobody has taken back what was said about all of it"
    note_who_does_it(db, root.project_id, longer, "FREE")
    assert not was_left_to_seniors(db, root)


def test_a_senior_for_the_words_with_a_remark_holds_without_it(
    window, production_db: Session
) -> None:
    db = production_db
    term, _client, _seen, _log = window(who="FREE", way="ladder")
    said(term, PERSONAL)
    root = last_request(db)
    note_who_does_it(db, root.project_id, f"{PERSONAL}\nBut: make it shorter", "SENIOR")
    assert was_left_to_seniors(db, root) and not may_go_out(db, root, NAME)


def test_one_sentence_alone_does_not_stop_what_is_at_work(window, production_db: Session) -> None:
    """It asks when the next request is planned."""
    db = production_db
    term, _client, _seen, _log = window(who="FREE", way="ladder")
    said(term, PERSONAL)
    root = last_request(db)
    other = f"Add mul to src/calc.py. {PERSONAL.partition('. ')[0]}."
    note_who_does_it(db, root.project_id, other, "SENIOR")
    assert left_to_seniors_before(db, root.project_id, PERSONAL)
    assert not was_left_to_seniors(db, root) and may_go_out(db, root, NAME)


def test_a_senior_in_another_project_says_nothing_about_this_one(
    window, production_db: Session
) -> None:
    db = production_db
    term, _client, _seen, _log = window(who="FREE", way="ladder")
    said(term, PERSONAL)
    note_who_does_it(db, "another project", PERSONAL, "SENIOR")
    assert may_go_out(db, last_request(db), NAME)


def test_the_same_request_again_ends_the_yes_if_a_sentence_of_it_was_left_to_a_senior(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It was marked for the seniors without a word, and with private words it went out anyway."""
    db = production_db
    term, client, _seen, _log = window(who="FREE", way="ladder")
    said(term, PERSONAL)
    root = last_request(db)
    other = f"Add mul to src/calc.py. {PERSONAL.partition('. ')[0]}."
    note_who_does_it(db, root.project_id, other, "SENIOR")
    out = " ".join(said(term, f"/plan {PERSONAL}").split())
    assert last_request(db).id == root.id and "a senior does a sentence of this" in out, out
    assert was_left_to_seniors(db, root) and not may_go_out(db, root, NAME)
    nobody_may_ask(monkeypatch)
    said(term, RUN)
    assert client.sent == []
    assert "a senior does a sentence" not in said(term, f"/plan {PERSONAL}"), "it is said once"


def test_a_clock_that_was_set_back_changes_no_order(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    term, _client, _seen, _log = window(who="FREE", way="ladder")
    said(term, PERSONAL)
    root = last_request(db)
    assert may_go_out(db, root, NAME)
    monkeypatch.setattr(
        "app.security.private_work.utc_now", lambda: datetime.now(UTC) - timedelta(hours=1)
    )
    note_who_does_it(db, root.project_id, PERSONAL, "SENIOR")
    assert not may_go_out(db, root, NAME) and was_left_to_seniors(db, root)
    note_who_does_it(db, root.project_id, PERSONAL, "FREE")
    assert not was_left_to_seniors(db, root)
    note_who_does_it(db, root.project_id, PERSONAL, "SENIOR")
    note_answer(db, root, NAME, True)
    assert may_go_out(db, root, NAME), "the yes for the model was the last word"


def test_at_the_same_moment_a_senior_counts_and_not_the_yes(
    window, production_db: Session
) -> None:
    db = production_db
    term, _client, _seen, _log = window(who="FREE", way="ladder")
    said(term, PERSONAL)
    root = last_request(db)
    note_who_does_it(db, root.project_id, PERSONAL, "SENIOR")
    moment = db.query(TaskCheckpoint).filter_by(checkpoint_type=MAY_GO_OUT).one()
    answer = db.query(AuditLog).filter_by(action="private_work_question", result="SENIOR").one()
    moment.created_at = answer.created_at
    db.commit()
    assert not may_go_out(db, root, NAME)


# -- while a question is open, or a plan is made ---------------------------------------------------


@pytest.mark.parametrize("change", ["SENIOR", "INTERNAL"])
def test_what_is_said_while_the_plan_is_made_counts(
    change: str, window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The yes was kept with the time of the finished plan, so it was the later one."""
    db = production_db
    term, client, _seen, _log = window(who="FREE", way="ladder")
    usual = term.shell.orchestrator.plan_objective

    def slow(*args: object, **more: object) -> object:
        done = usual(*args, **more)
        if change == "SENIOR":
            note_who_does_it(db, db.query(Project).one().id, PERSONAL, "SENIOR")
        else:
            mark(db, "INTERNAL")
        return done

    monkeypatch.setattr(term.shell.orchestrator, "plan_objective", slow)
    said(term, PERSONAL)
    nobody_may_ask(monkeypatch)
    assert not may_go_out(db, last_request(db), NAME)
    said(term, RUN)
    assert client.sent == []


@pytest.mark.parametrize("change", ["SENIOR", "CONFIDENTIAL", "nothing"])
def test_what_is_said_while_the_question_is_open_counts(
    change: str, window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    term, client, _seen, _log = window(who="SENIOR", way="ladder")
    said(term, PERSONAL)
    here, asked = db.query(Project).one().id, []

    def person(question: str) -> bool:
        asked.append(question)
        if len(asked) > 1:
            return True  # The model is introduced as well. Meanwhile nothing else is said.
        if change == "SENIOR":
            note_who_does_it(db, here, PERSONAL, "SENIOR")
        elif change != "nothing":
            mark(db, change)
        return True

    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", person)
    out = said(term, f"/run {NAME} --scope src/,tests/")
    assert asked and "personal data" in asked[0], out
    assert ("tax return" in told(client)) is (change == "nothing"), out


# -- the reason why a change was sent back ---------------------------------------------------------


@pytest.fixture
def sent_back(window, production_db: Session):  # noqa: ANN001, ANN201
    """A change that was sent back for a hole, which the person has called harmless."""
    term, client, seen, log = window(who="FREE", way="ladder")
    said(term, ORDINARY)
    said(term, RUN)
    change = production_db.query(IntegrationProposal).one()
    said(term, f"/deny {change.id[:8]} {HOLE}")
    assert seen == ["who"] and is_harmless(HOLE) and len(client.sent) == 1
    return term, client, seen, log, production_db.get(Task, change.task_id)


def test_a_reason_that_is_harmless_goes_to_the_free_model(sent_back) -> None:
    term, client, _seen, _log, step = sent_back
    said(term, f"/resume {step.id[:8]}")
    said(term, RUN)
    assert len(client.sent) > 1 and "loans of all the others" in told(client)


@pytest.mark.parametrize("when", ["before it is corrected", "after"])
def test_a_senior_that_is_answered_later_holds_for_a_reason(
    when: str, sent_back, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In another window. This one still has the old answer in its memory."""
    db = production_db
    term, client, _seen, log, step = sent_back
    if when == "after":
        said(term, f"/resume {step.id[:8]}")
        assert reasons_that_stay(db, step) == []
    note_who_does_it(db, step.project_id, HOLE, "SENIOR")
    if when != "after":
        said(term, f"/resume {step.id[:8]}")
    asked = nobody_may_ask(monkeypatch)
    out = said(term, RUN)
    assert is_harmless(HOLE) and [why for why, _at in reasons_that_stay(db, step)] == [HOLE]
    assert len(client.sent) == 1, "no free model gets a word of it"
    assert begun(log) == 0 and asked == [], out
    note_who_does_it(db, step.project_id, HOLE, "FREE")
    assert reasons_that_stay(db, step) == []


def test_a_reason_that_is_left_to_a_senior_later_is_a_report(
    sent_back, production_db: Session
) -> None:
    """Whatever message repeats it. Also this step, which hears of its last reason only."""
    db = production_db
    term, _client, _seen, _log, step = sent_back
    said(term, f"/resume {step.id[:8]}")
    message = f"What was said before: {HOLE}"

    def deaf() -> set[str]:
        return who_may_not_hear(db, step.project_id, message, [NAME], task=step, senior=True)

    assert deaf() == set(), "it is harmless so far"
    note_who_does_it(db, step.project_id, HOLE, "SENIOR")
    assert deaf() == {NAME}


def test_all_of_a_long_reason_is_a_report_then(sent_back, production_db: Session) -> None:
    """The list of what went wrong in a project keeps only the beginning of it."""
    db = production_db
    _term, _client, _seen, _log, step = sent_back
    end = "and then the neighbour opened the drawer of the treasurer with her own green card"
    reason = f"{'I have tried it on two days with two cards. ' * 12}{HOLE}, {end}"
    payload = {"said_by": "person", "reason": reason, "stays_here": False}
    db.add(TaskCheckpoint(task_id=step.id, checkpoint_type="correction", payload_json=payload))
    db.commit()

    def others_may_hear() -> bool:
        return who_may_not_hear(db, step.project_id, f"Note: {end}", [NAME]) == set()

    assert others_may_hear()
    note_who_does_it(db, step.project_id, reason, "SENIOR")
    assert not others_may_hear()


def test_a_yes_for_a_model_ends_when_the_reason_is_left_to_a_senior_later(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The yes was compared with the time of the rejection, and not with that of the answer."""
    db = production_db
    term, client, _seen, _log = window(who="SENIOR", way="ladder")
    said(term, ORDINARY)
    said(term, RUN)
    change = db.query(IntegrationProposal).one()
    said(term, f"/deny {change.id[:8]} {HOLE}")
    said(term, f"/resume {change.task_id[:8]}")
    step = db.get(Task, change.task_id)
    note_answer(db, step, NAME, True)
    assert may_go_out(db, step, NAME, senior=True), "a clear yes, with the reason before their eyes"
    before = len(client.sent)
    said(term, f"/plan --new {HOLE}")  # The same words as a request of their own: "a senior".
    assert not may_go_out(db, step, NAME, senior=True)
    nobody_may_ask(monkeypatch)
    said(term, f"/run {step.id[:8]} --scope src/,tests/")
    assert len(client.sent) == before
    note_answer(db, step, NAME, True)
    assert may_go_out(db, step, NAME, senior=True), "asked again, and it is a yes again"


def test_what_was_harmless_in_public_is_shown_before_a_yes_in_an_internal_project(
    sent_back, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    term, client, _seen, _log, step = sent_back
    said(term, f"/resume {step.id[:8]}")
    mark(production_db, "INTERNAL")
    before, asked = len(client.sent), nobody_may_ask(monkeypatch)
    out = " ".join(said(term, f"/run {NAME} --scope src/,tests/").replace("|", " ").split())
    assert len(asked) == 1 and HOLE in out and len(client.sent) == before, out


def test_the_same_reason_is_asked_about_again_after_a_senior(
    window, production_db: Session
) -> None:
    """The window remembers "harmless", and the later answer of another one counts."""
    db = production_db
    term, _client, seen, _log = window(who="SENIOR", way="ladder")
    said(term, ORDINARY)
    said(term, RUN)
    change = db.query(IntegrationProposal).one()
    harmless(HOLE)
    note_who_does_it(db, change.project_id, HOLE, "FREE")
    note_who_does_it(db, change.project_id, HOLE, "SENIOR")
    said(term, f"/deny {change.id[:8]} {HOLE}")
    assert seen == ["who"] and not is_harmless(HOLE)


# -- another project in the same window ------------------------------------------------------------


def test_harmless_is_no_answer_for_another_project(
    window, production_db: Session, repo: Path, tmp_path: Path
) -> None:
    db = production_db
    term, _client, _seen, _log = window(who="FREE", way="ladder")
    said(term, WISH)
    assert is_harmless(WISH)
    (tmp_path / "other").mkdir()
    db.add(Project(name="other", root_path=str(tmp_path / "other")))
    db.commit()
    said(term, "/projects other")
    assert not is_harmless(WISH)


# -- the answers themselves ------------------------------------------------------------------------


def test_the_class_and_the_time_stand_with_the_yes(window, production_db: Session) -> None:
    db = production_db
    term, _client, _seen, _log = window(who="FREE", way="ladder")
    said(term, PERSONAL)
    row = db.query(TaskCheckpoint).filter_by(checkpoint_type=MAY_GO_OUT).one()
    said_at = db.query(AuditLog.created_at).filter_by(action="private_work_question").scalar()
    assert row.payload_json == {"model": NAME, "yes": True, "class": "PUBLIC"}
    assert said_at <= row.created_at <= last_request(db).created_at + timedelta(seconds=1)


def test_nobody_is_told_that_they_said_what_they_did_not_say(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a terminal a senior does it, because nobody could be asked."""
    db = production_db
    term, _client, seen, _log = window(way="ladder")
    with monkeypatch.context() as alone:
        nobody_is_there(alone)
        said(term, PERSONAL)
    root = last_request(db)
    assert seen == [] and was_left_to_seniors(db, root)
    why = may_get(db, root.id, Trust.FREE, NAME, senior=True).why
    assert "no free model on the internet does it" in why and "You have said" not in why
    note_who_does_it(db, root.project_id, PERSONAL, "SENIOR")
    assert "You have said" in may_get(db, root.id, Trust.FREE, NAME, senior=True).why


def test_a_search_never_gets_it_whatever_was_answered(window, production_db: Session) -> None:
    db = production_db
    term, _client, _seen, _log = window(who="FREE", way="ladder")
    said(term, PERSONAL)
    step = step_of(db, last_request(db))
    note_answer(db, step, NAME, True)
    assert may_get(db, step.id, Trust.FREE, NAME).allowed
    assert not may_get(db, step.id, Trust.FREE).allowed
