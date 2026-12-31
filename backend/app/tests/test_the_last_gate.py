# ruff: noqa: F811 - fixtures of other test files are used by name
"""Whatever leaves this Mac is looked at once more right before it goes, and by one function.

The sixth review of 0.3.4 set a switch while a run was going on: AgentOS confirmed LOCAL_ONLY, and
the next request still went out. A photo and the notes about it reached a provider that no question
had named, and a web search got the words of a project that had become SECRET.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, tzinfo
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from app.core.dag_scheduler import DAGScheduler
from app.credentials.manager import CredentialManager
from app.database.models import (
    Approval,
    AuditLog,
    ModelEligibility,
    Project,
    Provider,
    Task,
    TaskCheckpoint,
    TaskDependency,
)
from app.database.session import create_session_factory
from app.inference import discovery
from app.inference.config import InferenceConfig
from app.inference.free_models import (
    APPROVAL,
    approve_models,
    approve_search,
    senior_models,
    withdraw_approvals,
)
from app.inference.providers.groq.adapter import GroqInferenceProvider
from app.inference.registry import InferenceModelRegistry
from app.inference.schemas.capability import ModelCapabilities
from app.inference.schemas.request import ChatMessage, InferenceRequest, RoutingRequirement
from app.inference.worker_pool import InferenceError, InferenceWorkerPool, NoEligibleModelError
from app.mcp.auth import ALL_MCP_SCOPES, MCPAuthManager
from app.mcp.server import AgentOSMCPServer
from app.orchestration import intent
from app.providers.api_senior.adapter import TASK_TYPE
from app.research.access import SEARCH_PROVIDERS, ResearchAccess
from app.research.schemas import SearchResult
from app.research.search import TavilySearchProvider
from app.security.policy_service import PolicyService
from app.security.private_work import (
    LEFT_TO_SENIORS,
    MAY_BE_SENT,
    MAY_GO_OUT,
    SAID_SENIOR,
    may_go_out,
    may_have_files,
    note_answer,
    note_left_to_seniors,
    note_who_does_it,
    photos_may_go,
)
from app.security.project_settings import change_setting, is_local_only, this_window_leaves
from app.services.earlier import FOUND_BY_REVIEW, asked_before
from app.services.pictures import keep_decision, who_hears, who_may_see, who_sees
from app.services.plan_changes import with_words
from app.services.review_state import review_notice
from app.tests.fake_agent import install_fake_agent
from app.tests.test_api_seniors import NAME, Overloaded, clock, senior  # noqa: F401
from app.tests.test_ask_in_doubt import (  # noqa: F401
    LLAMA,
    PERSONAL,
    last_request,
    nobody_is_there,
    window,
)
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_free_models import hosted
from app.tests.test_k_tree import Writers, texts, with_a_person, writers  # noqa: F401
from app.tests.test_ladder import ALL, WRONG, ladder  # noqa: F401
from app.tests.test_lessons import merged_change
from app.tests.test_orchestration import groq, keychain  # noqa: F401
from app.tests.test_photos import STRIPES, a_request, trip  # noqa: F401
from app.tests.test_pictures import Eyes, app1, eyes  # noqa: F401
from app.tests.test_senior_handover import said
from app.tests.test_stage0r2_security_remediation import InMemoryTestKeyring
from app.tests.test_worker_tools import access, project, script  # noqa: F401
from app.tests.test_workflow_end_to_end import Terminal, agents, git, repo  # noqa: F401
from app.tui import shell
from app.tui.stopping import stop_the_run, was_left_open

ORDINARY = "Add a function sub that subtracts to src/calc.py"
CAPTIONS = "Write captions.md for the photos in trip/"
RUN = "/run --scope src/,tests/"


@pytest.fixture(autouse=True)
def nobody_has_chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intent, "_HARMLESS", set())
    monkeypatch.setattr("app.tui.stopping._left_open", False)
    this_window_leaves(False)


def general(**changes: object) -> None:
    """``agentos policy set`` in another window."""
    service = PolicyService()
    service.save(service.load().model_copy(update=changes), confirmed=True)


def takes_back(db: Session, how: str) -> None:
    """That a model works, or that something is done. Typed in another terminal, so it comes
    through a connection of its own."""
    with create_session_factory(db.get_bind())() as other:  # type: ignore[arg-type]
        step = other.query(Task).filter(Task.parent_task_id.isnot(None)).first()
        rows = other.query(ModelEligibility).all()
        if how == "withdrawn":
            withdraw_approvals(other, "groq")
        elif how == "a new key":
            with_another_key = {"environment_key": "another"}
            for row in rows:
                approval = {**row.conditions_json[APPROVAL], **with_another_key}
                row.conditions_json = {**row.conditions_json, APPROVAL: approval}
        elif how in {"its days are over", "no senior any more"}:
            over = {"expires_at": "2020-01-01T00:00:00+00:00"}
            now = {"senior": False} if "senior" in how else over
            for row in rows:
                approval = {**row.conditions_json[APPROVAL], **now}
                row.conditions_json = {**row.conditions_json, APPROVAL: approval}
        elif how == "model off":
            row = other.query(Provider).filter_by(provider_type=NAME).one_or_none()
            other.add(row or Provider(display_name=NAME, provider_type=NAME))
            other.flush()
            other.query(Provider).filter_by(provider_type=NAME).one().enabled = False
        elif how == "files refused":
            no = {"agent": NAME, "yes": False}
            kind = MAY_BE_SENT
            other.add(TaskCheckpoint(task_id=step.id, checkpoint_type=kind, payload_json=no))
        else:
            row = other.get(Task, step.parent_task_id) if "request" in how else step
            row.status = "PAUSED" if "paused" in how else "CANCELLED"
        other.commit()


TAKEN_BACK = {
    "withdrawn": "is not allowed any more", "a new key": "is not allowed any more",
    "its days are over": "is not allowed any more", "no senior any more": "may not do a whole step",
    "model off": "was switched off", "files refused": "You did not want", "step paused": "paused",
    "step cancelled": "This was cancelled", "request cancelled": "The request was cancelled",
}  # fmt: skip


def says(db: Session, how: str, words: str = ORDINARY) -> None:
    """What the person says or sets in another window."""
    here = db.query(Project).one().id
    if how in TAKEN_BACK:
        takes_back(db, how)
    elif how == "SENIOR":
        note_who_does_it(db, here, words, "SENIOR")
    elif how == "general LOCAL_ONLY":
        general(routing_mode="LOCAL_ONLY")
    elif how == "no pictures":
        general(show_pictures=False)
    elif how in {"PLAN", "READ_ONLY"}:
        general(permission_mode=how)
    elif how != "nothing":
        name = "routing_mode" if how == "LOCAL_ONLY" else "data_class"
        change_setting(here, name, how, yes=lambda _question: True)


# -- words and files -------------------------------------------------------------------------------

EVERY = ["nothing", "LOCAL_ONLY", "general LOCAL_ONLY", "INTERNAL", "SECRET", "SENIOR"]


@pytest.mark.parametrize("how", EVERY)
def test_the_second_request_of_a_run_asks_again(
    how: str, window, ladder, production_db: Session
) -> None:
    term, client, _seen, _log = window(way="ladder")
    client.replies[:] = [WRONG, ALL]
    usual = client.chat.completions.with_raw_response.create

    async def create(**more: object) -> object:
        try:
            return await usual(**more)
        finally:
            if len(client.sent) == 1:
                says(production_db, how)

    client.chat.completions.with_raw_response.create = create
    said(term, ORDINARY)
    out = " ".join(said(term, RUN).split())
    assert len(client.sent) == (2 if how == "nothing" else 1), out
    if "LOCAL_ONLY" in how:
        assert "This is set to LOCAL_ONLY" in out, "and the person hears why"


@pytest.mark.parametrize("how", [*EVERY, *TAKEN_BACK])
def test_what_is_said_after_the_model_was_chosen_counts(
    how: str, window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It can wait for minutes for its place. Only the last look can see that."""
    db = production_db
    term, client, _seen, _log = window(way="ladder")
    said(term, ORDINARY)
    root = last_request(db)
    step = db.query(Task).filter_by(parent_task_id=root.id).first()
    held = [step, *db.query(ModelEligibility)]  # This session keeps what it has read.
    config = InferenceConfig()  # It does the step itself, as on the ladder.
    config.paid_api_usage.senior = True
    pool = InferenceWorkerPool(db, discovery.build_default_inference_providers(), config=config)
    sent_for = RoutingRequirement(texts_of=step.id, task_type=TASK_TYPE, max_output_tokens=300)
    models = [pool.registry.get_model("big-70b", provider_type="groq")]
    from app.inference import worker_pool

    looked, usual = [], worker_pool.is_off

    def in_the_queue(session: Session, provider: str) -> bool:
        looked.append(provider)
        if len(looked) == 2:  # First when it is chosen, then when its place is free.
            says(db, how)
        return usual(session, provider)

    monkeypatch.setattr(worker_pool, "is_off", in_the_queue)

    async def send() -> None:
        await pool.execute_routed(
            requirement=sent_for, messages=[ChatMessage(role="user", content="x")], models=models
        )

    if how == "nothing":
        asyncio.run(send())
        assert len(client.sent) == 1
        return
    with pytest.raises(InferenceError) as refused:
        asyncio.run(send())
    assert refused.value.info.code == "data_policy" and client.sent == [] and held
    assert TAKEN_BACK.get(how, "") in refused.value.info.message, refused.value.info.message
    # Whoever moves the step on has to know where this window saw it last, see ``alone.move``.
    assert step.status not in {"CANCELLED", "PAUSED"}, "the last look has read the step anew"


def test_a_choice_for_this_window_holds_as_long_as_the_setting(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    term, _client, _seen, _log = window(way="ladder")
    here = db.query(Project).one().id
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: False)
    general(routing_mode="LOCAL_ONLY")
    assert is_local_only(here), "nobody has chosen anything else"
    said(term, "/mode free_only")  # Not for future sessions: that question gets a no.
    assert PolicyService().load().routing_mode == "LOCAL_ONLY" and not is_local_only(here)
    change_setting(here, "routing_mode", "LOCAL_ONLY", yes=lambda _question: True)
    assert is_local_only(here), "never against the setting of the project"
    change_setting(here, "routing_mode", None, yes=lambda _question: True)
    assert not is_local_only(here), "the choice is still there"
    general(routing_mode="FREE_ONLY")  # Nobody asks between the two. A question hid this fault.
    general(routing_mode="LOCAL_ONLY")
    assert is_local_only(here), "the choice was about the setting of before"
    said(term, "/mode free_only")
    assert not is_local_only(here)
    term.shell._follow_project("routing_mode")
    assert is_local_only(here), "what holds in the project was taken over"


def test_damaged_settings_let_nothing_out(window, production_db: Session) -> None:
    """They can have said LOCAL_ONLY. Until then they counted as if nobody had set anything."""
    db = production_db
    term, client, _seen, _log = window(way="ladder")
    said(term, ORDINARY)
    general(routing_mode="LOCAL_ONLY")
    PolicyService().policy_path.write_text("{ damaged")
    here = db.query(Project).one().id
    assert is_local_only(here)
    pool = InferenceWorkerPool(db, {})
    assert "cannot be read" in pool.stays_on_this_mac(here) == pool.stays_on_this_mac(None)
    said(term, RUN)
    assert client.sent == []


def test_what_is_saved_over_damaged_settings_opens_nothing(
    window, repo: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A yes to another setting wrote the file anew, and everything else in it was the default."""
    _term, client, _seen, _log = window(way="ladder")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    general(routing_mode="LOCAL_ONLY")
    PolicyService().policy_path.write_text("{ damaged")
    new = Terminal(production_db, repo)
    said(new, "/permission AUTO_EDIT")
    saved, damaged = PolicyService().load_with_status()
    assert not damaged and saved.permission_mode == "AUTO_EDIT"
    assert saved.routing_mode == "LOCAL_ONLY", "nobody has said anything else"
    said(new, "/strategy ladder")
    said(new, ORDINARY)
    said(new, RUN)
    assert client.sent == []
    said(new, "/mode free_only")
    assert PolicyService().load().routing_mode == "FREE_ONLY"
    said(new, RUN)
    assert len(client.sent) == 1, "now they have"


def test_a_choice_before_the_setting_is_none_against_it(window, production_db: Session) -> None:
    term, _client, _seen, _log = window(way="ladder")
    here = production_db.query(Project).one().id
    said(term, "/mode free_only")
    general(routing_mode="LOCAL_ONLY")
    assert is_local_only(here)


# -- a no to one model -----------------------------------------------------------------------------


def says_no(db: Session, model: str = NAME, *, yes: bool = False) -> None:
    """The answer to "<model> does this alone. It gets ... Allow it for this project?"."""
    row = {"agent": model.lower(), "yes": yes}
    step = db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    db.add(TaskCheckpoint(task_id=step.id, checkpoint_type=MAY_BE_SENT, payload_json=row))
    db.commit()


@pytest.fixture
def asks(monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """Somebody at a terminal who gives this answer to every question, and what was asked.

    Their model does whole tasks and small jobs as well, like gemini-3.8-flash.
    """
    asked: list[str] = []

    def start(answer: bool) -> list[str]:
        for place in ("app.services.coding_run_service", "app.tui.shell"):
            monkeypatch.setattr(f"{place}._has_interactive_terminal", lambda: True)
        for place in ("app.inference.free_models", "app.tui.shell"):
            monkeypatch.setattr(f"{place}.ONLY_WHOLE_TASKS", ())

        def person(question: str) -> bool:
            asked.append(question)
            return answer

        monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", person)
        return asked

    return start


@pytest.mark.parametrize("answer", [True, False])
@pytest.mark.parametrize("way", ["ladder", "tree"])
def test_after_a_no_a_question_gets_no_file_there_either(
    way: str, answer: bool, window, asks, production_db: Session
) -> None:
    """The eighth review: "No" on the ladder, and the next question sent the same files there."""
    db = production_db
    term, client, _seen, _log = window(way="ladder")
    withdraw_approvals(db, "groq", LLAMA)
    asked = asks(answer)
    said(term, ORDINARY)
    said(term, RUN)
    assert len(asked) == 1 and "Allow it for this project?" in asked[0]
    before = len(client.sent)
    assert before == answer
    said(term, f"/strategy {way}")
    said(term, "/plan --new What does add in src/calc.py do?")
    out = " ".join(said(term, "/run").split())
    assert ("def add" in json.dumps(client.sent[before:], default=str)) is answer, out
    if not answer:
        assert len(client.sent) == 0 and "your no to files for a model" in out, out


@pytest.mark.parametrize("answer", ["no", "no, then yes", "Ctrl+C", "nobody is there"])
def test_a_no_to_work_on_a_request_is_kept(
    answer: str, window, asks, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ninth review: "may groq:big-70b work on it?" No. A small job of a senior went there."""
    db = production_db
    term, client, _seen, _log = window(on=False, way="senior")
    said(term, ORDINARY)
    step = db.query(Task).filter(Task.parent_task_id.isnot(None)).one()
    step.contract_json = {**step.contract_json, "risk": "high"}  # A plan had named a hole.
    db.commit()
    asked = asks(False)
    if answer == "nobody is there":
        monkeypatch.setattr("app.tui.shell._has_interactive_terminal", lambda: False)
    if answer == "Ctrl+C":
        real = shell._confirm_tui_ask_action

        def stops(question: str) -> bool:
            stop_the_run()  # As the menu does. Nothing is running yet.
            return real(question)

        monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", stops)
    pool = InferenceWorkerPool(db, {})
    models = [pool.registry.get_model(name, provider_type="groq") for name in ("big-70b", LLAMA)]
    message = [ChatMessage(role="user", content="What does add do?")]
    small, before = RoutingRequirement(task_id=step.id), len(client.sent)
    assert pool._refused(small, message, models) == {}, "until somebody says no"
    out = " ".join(said(term, f"/run {NAME} {step.id[:8]} --scope src/,tests/").split())
    assert len(asked) == 1 and "may groq:big-70b work on it?" in asked[0], out
    assert len(client.sent) == before and "Nothing was sent" in out
    kept = answer.startswith("no,") or answer == "no"
    refused = pool._refused(small, message, models)
    assert (len(refused) == 2) is kept, out
    assert {one.why for one in refused.values()} == ({SAID_SENIOR} if kept else set())
    assert (f"/run {NAME} asks you again" in out) is kept, out
    if answer == "no":  # For a new plan of the same words. This one stays as it was left.
        note_who_does_it(db, step.project_id, ORDINARY, "FREE")
        assert len(pool._refused(small, message, models)) == 2
    if answer == "no, then yes":
        asks(True)
        said(term, f"/run {NAME} {step.id[:8]} --scope src/,tests/")
        assert len(asked) == 2 and len(client.sent) > before


@pytest.mark.parametrize("menu", [True, False])
@pytest.mark.parametrize("answer", ["y", "n", "Ctrl+C"])
def test_ctrl_c_at_a_question_is_no_answer(
    answer: str, menu: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a menu and at a typed line. The next question begins anew, also after Ctrl+C."""
    import io

    from app.tui.prompt import TerminalPromptDriver

    class Line(io.StringIO):
        def readline(self, *_size: int) -> str:
            if now[0] == "Ctrl+C":
                raise KeyboardInterrupt
            return f"{now[0]}\n"

    def pick(_question: str, _choices: list, *, on_stop, **_more: object) -> str | None:  # noqa: ANN001
        if now[0] == "Ctrl+C":
            on_stop()
            return None
        return {"y": "yes", "n": "no"}[now[0]]

    now, out = [answer], io.StringIO()
    driver = TerminalPromptDriver(stdin=Line(), stdout=out)
    monkeypatch.setattr(TerminalPromptDriver, "is_interactive", lambda _self: True)
    monkeypatch.setattr(TerminalPromptDriver, "can_show_menu", lambda _self: menu)
    monkeypatch.setattr("app.tui.menu.choose", pick)
    assert driver.confirm_ask("May it?") is (answer == "y")
    assert was_left_open() is (answer == "Ctrl+C")
    if menu:
        shown = {"y": "→ Yes", "n": "→ No\n", "Ctrl+C": "→ No answer"}[answer]
        assert shown in out.getvalue()
    now[0] = "n"
    assert not driver.confirm_ask("May it?") and not was_left_open(), "that is a no"


@pytest.mark.parametrize("how", ["/plan --new", "/replan", "corrected later", "another window"])
def test_a_no_to_a_request_holds_if_it_is_planned_anew(
    how: str, window, asks, repo: Path, production_db: Session
) -> None:
    """The tenth review: the no stayed with the plan, and /replan sent the same words again."""
    db = production_db
    term, client, _seen, _log = window(on=False, way="senior", who="SENIOR")
    said(term, ORDINARY)
    step = db.query(Task).filter(Task.parent_task_id.isnot(None)).one()
    step.contract_json = {**step.contract_json, "risk": "high"}
    db.commit()
    asks(False)
    said(term, f"/run {NAME} {step.id[:8]} --scope src/,tests/")
    before = last_request(db)
    if how == "/plan --new":
        said(term, f"/plan --new {ORDINARY}")
    elif how == "another window":
        other = Terminal(db, repo)
        said(other, f"/plan --new {ORDINARY.upper()}")
    elif how == "/replan":
        said(term, f"/cancel {step.id[:8]}")
        said(term, f"/replan {step.id[:8]} keep it short")
    else:  # As ``_correct_what_was_found`` does after a late review.
        found = with_words(before.description, f"{FOUND_BY_REVIEW} src/calc.py: a wrong sign")
        term.shell._plan_and_report(found, force_new=True, steps_named=False)
    db.expire_all()
    now = last_request(db)
    assert now.id != before.id
    pool = InferenceWorkerPool(db, {})
    models = [pool.registry.get_model(name, provider_type="groq") for name in ("big-70b", LLAMA)]
    message = [ChatMessage(role="user", content="What does add do?")]
    new = db.query(Task).filter_by(parent_task_id=now.id).first()
    refused = pool._refused(RoutingRequirement(task_id=new.id), message, models)
    assert len(refused) == 2 and client.sent == []
    said(term, "/plan --new Add a function mul that multiplies to src/calc.py")
    ordinary = db.query(Task).filter_by(parent_task_id=last_request(db).id).first()
    other = "Add a function mul that multiplies to src/calc.py"
    message = [ChatMessage(role="user", content=other)]
    sent_for = RoutingRequirement(task_id=ordinary.id)
    assert pool._refused(sent_for, message, models) == {}, "another request is not held back"
    told = [ChatMessage(role="user", content=f"Before, they wanted: {ORDINARY}")]
    assert len(pool._refused(sent_for, told, models)) == 2, "but it does not tell of this one"


def test_words_of_its_own_are_not_held_back(window, production_db: Session) -> None:
    """Two ordinary requests end alike. One of them was left to a senior, the other was not."""
    db, end = production_db, "to src/calc.py with tests and one line in the README"
    term, _client, _seen, _log = window(on=False, way="senior")
    here = db.query(Project).one().id
    first, second = f"Add a function sub {end}", f"Add a function mul {end}"
    said(term, first)
    note_who_does_it(db, here, first, "SENIOR")
    said(term, f"/plan --new {second}")
    step = db.query(Task).filter_by(parent_task_id=last_request(db).id).first()
    pool, sent_for = InferenceWorkerPool(db, {}), RoutingRequirement(task_id=step.id)
    models = [pool.registry.get_model(LLAMA, provider_type="groq")]
    message = [ChatMessage(role="user", content=f"{second}. Write the tests.")]
    assert pool._refused(sent_for, message, models) == {}
    told = [ChatMessage(role="user", content=f"They also said: {first}.")]
    assert pool._refused(sent_for, told, models)


def test_a_later_request_does_not_tell_of_one_that_was_left_to_a_senior(
    window, production_db: Session
) -> None:
    db = production_db
    term, _client, _seen, _log = window(on=False, way="senior")
    said(term, ORDINARY)
    first = db.query(Task).filter(Task.parent_task_id.isnot(None)).one()
    change = merged_change(db, db.get(Project, first.project_id), first)
    change.changed_files_json = ["src/calc.py"]
    db.add(change)
    db.commit()
    said(term, "/plan --new Make src/calc.py shorter")
    step = db.query(Task).filter_by(parent_task_id=last_request(db).id).first()
    assert ORDINARY in asked_before(db, step, for_free=True)
    note_who_does_it(db, first.project_id, ORDINARY, "SENIOR")
    assert ORDINARY not in asked_before(db, step, for_free=True)
    assert ORDINARY in asked_before(db, step), "a senior still hears of it"


def test_a_paused_request_is_not_planned_anew(window, production_db: Session) -> None:
    db = production_db
    term, _client, _seen, _log = window(way="ladder")
    said(term, ORDINARY)
    step = db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    pool = InferenceWorkerPool(db, {})
    takes_back(db, "request paused")
    why = pool.stopped(step.id)
    assert "The request was paused" in why and "/plan" not in why
    takes_back(db, "request cancelled")
    assert "/plan --new" in pool.stopped(step.id)


def test_the_record_names_who_did_not_get_it(window, production_db: Session) -> None:
    db = production_db
    term, _client, _seen, _log = window(way="ladder")
    said(term, ORDINARY)
    step = db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    pool = InferenceWorkerPool(db, {})
    models = [pool.registry.get_model(name, provider_type="groq") for name in ("big-70b", LLAMA)]
    says_no(db)
    message = [ChatMessage(role="user", content="x")]
    assert len(pool._refused(RoutingRequirement(task_id=step.id), message, models)) == 1
    rows = db.query(AuditLog).filter_by(action="data_policy_refused").all()
    assert [row.metadata_json["receiver"] for row in rows] == [NAME], "the other one gets it"


@pytest.mark.parametrize("answer", [None, False, "for the request"])
def test_a_model_with_a_no_is_offered_to_no_senior(
    answer: bool | str | None, window, asks, production_db: Session
) -> None:
    """Each job that it hands out would come back, and that costs its credit."""
    from app.services.coding_run_service import CodingRunService

    db = production_db
    term, _client, _seen, _log = window(on=False, way="tree")
    asks(True)
    withdraw_approvals(db, "groq", LLAMA)
    said(term, ORDINARY)
    step = db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    if answer is False:
        says_no(db)
    elif answer is not None:
        note_left_to_seniors(db, last_request(db))
    crew = term.shell.orchestrator
    service = CodingRunService(db, workforce=crew.workforce, guard=crew.permission_guard,
                               confirm=lambda _question: True)  # fmt: skip
    assert service._free_models_wait(step) is (answer is None)
    service._agent = "copilot"
    assert service._somebody_can_write(step) is (answer is None)


def test_an_answer_for_a_cancelled_step_is_put_away(
    window, asks, production_db: Session
) -> None:
    """It came while the step was cancelled. The person read "Ownership validation failed"."""
    db = production_db
    term, client, _seen, _log = window(way="ladder")
    said(term, ORDINARY)
    asks(True)
    usual = client.chat.completions.with_raw_response.create

    async def create(**more: object) -> object:
        reply = await usual(**more)
        with create_session_factory(db.get_bind())() as other:  # type: ignore[arg-type]
            step = other.query(Task).filter(Task.parent_task_id.isnot(None)).one()
            DAGScheduler(other).cancel(step.id)
        return reply

    client.chat.completions.with_raw_response.create = create
    out = " ".join(said(term, RUN).split())
    assert "The task was cancelled from another window" in out and "Ownership" not in out, out
    assert len(client.sent) == 1


def test_a_no_counts_for_every_kind_of_request(window, production_db: Session) -> None:
    db = production_db
    term, _client, _seen, _log = window(way="ladder")
    said(term, ORDINARY)
    here = db.query(Project).one().id
    step = db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    registry = InferenceModelRegistry(db)
    registry.upsert_model(hosted(model="Next-70B"))  # Some have capital letters in their names.
    models = [registry.get_model(name, provider_type="groq") for name in ("Next-70B", LLAMA)]
    pool = InferenceWorkerPool(db, {}, project_id=here)
    message = [ChatMessage(role="user", content="x")]
    small = RoutingRequirement(task_id=step.id)
    whole = RoutingRequirement(texts_of=step.id)
    words = RoutingRequirement(project_id=here)
    for one in (small, whole, words):
        assert pool._refused(one, message, models) == {}
    says_no(db, "groq:Next-70B")
    for one in (small, whole, words):
        refused = pool._refused(one, message, models)
        assert set(refused) == {("groq", "Next-70B")}, "the others may still get it"
        why = refused[("groq", "Next-70B")].why
        assert why == "You did not want groq:Next-70B to get files of this project."
    assert may_have_files(db, "another project") == {}
    typed = words.model_copy(update={"person_said_yes": True})
    assert pool._refused(typed, message, models) == {}, "they have typed it for this very model"
    says_no(db, "groq:Next-70B", yes=True)
    for one in (small, whole, words):
        assert pool._refused(one, message, models) == {}, "the last answer counts"


@pytest.mark.parametrize("answer", [None, False])
def test_a_model_with_a_no_is_chosen_for_no_step(
    answer: bool | None, window, asks, agents: Path, production_db: Session
) -> None:
    """Else its request is refused at the last look, and the step fails instead of waiting."""
    db = production_db
    term, client, _seen, _log = window(on=False, way="tree")
    install_fake_agent(agents, "copilot", [{"say": "You have hit your quota limit"}] * 3)
    term.shell._run_on_free_layer = lambda _steps: set()
    said(term, ORDINARY)
    asks(True)
    if answer is not None:
        says_no(db)
    out = " ".join(said(term, RUN).split())
    assert bool(client.sent) is (answer is None), out
    if answer is False:
        assert "/run groq:big-70b asks you" in out, out
        assert not db.query(Task).filter_by(status="FAILED").count()


@pytest.mark.parametrize("answer", [True, False])
def test_whoever_names_the_model_is_asked_again(
    answer: bool, window, asks, repo: Path, production_db: Session
) -> None:
    """In the tree as well. Without that nobody could take the no back there."""
    db = production_db
    (repo / "src" / "large.py").write_text("# A line.\n" * 120_000)  # Too much for one request.
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "More")
    term, client, _seen, log = window(on=False, way="tree")
    term.shell._run_on_free_layer = lambda _steps: set()
    said(term, ORDINARY)
    says_no(db)
    asked = asks(answer)
    out = " ".join(said(term, f"/run {NAME} --scope src/,tests/").split())
    files = [question for question in asked if "files of the project" in question]
    assert len(files) == 1 and "it can read 3 files of the project: README.md" in files[0], asked
    assert bool(client.sent) is answer, out
    kept = db.query(TaskCheckpoint).filter_by(checkpoint_type=MAY_BE_SENT)
    assert [row.payload_json["yes"] for row in kept.order_by(TaskCheckpoint.created_at)] == [
        False, answer,
    ]  # fmt: skip
    if not answer:
        assert "Nothing was sent to groq:big-70b, and nothing began." in out and not log.exists()


@pytest.mark.parametrize("way", ["ladder", "senior"])
@pytest.mark.parametrize("which", ["request", "step"])
def test_whatever_is_cancelled_is_not_done_any_more(
    which: str, way: str, window, production_db: Session
) -> None:
    """A step of a cancelled request stayed ready. The next /run gave it to a senior."""
    db = production_db
    term, client, _seen, log = window(on=False, way=way)
    said(term, ORDINARY)
    root = last_request(db)
    step = db.query(Task).filter_by(parent_task_id=root.id).one()
    said(term, f"/cancel {(root if which == 'request' else step).id[:8]}")
    db.expire_all()
    assert root.status == step.status == "CANCELLED"
    assert "No task is ready" in said(term, RUN)
    out = " ".join(said(term, f"{RUN} {step.id[:8]}").split())
    assert "plan it again: /plan --new" in out, out
    assert client.sent == [] and not log.exists()


@pytest.mark.parametrize("before", ["RUNNING", "FAILED", "VERIFYING", "COMPLETED"])
def test_a_cancelled_request_keeps_what_is_finished(
    before: str, window, production_db: Session
) -> None:
    db = production_db
    term, _client, _seen, _log = window(on=False, way="senior")
    said(term, ORDINARY)
    root = last_request(db)
    step = db.query(Task).filter_by(parent_task_id=root.id).one()
    step.status = before
    db.commit()
    said(term, f"/cancel {root.id[:8]}")
    db.expire_all()
    ends = before in {"RUNNING", "FAILED"}
    assert root.status == "CANCELLED" and step.status == ("CANCELLED" if ends else before)


@pytest.mark.parametrize("cancelled", ["nothing", "request", "step"])
def test_a_review_that_ended_with_its_request_was_not_done(
    cancelled: str, window, production_db: Session
) -> None:
    db = production_db
    term, _client, _seen, _log = window(on=False, way="tree")
    said(term, ORDINARY)
    root = last_request(db)
    steps = db.query(Task).filter_by(parent_task_id=root.id).all()
    step, review = steps[0], steps[-1]
    step.status, review.role_required = "VERIFYING", "security_reviewer"
    db.query(TaskDependency).filter_by(task_id=review.id).delete()
    db.add(TaskDependency(task_id=review.id, depends_on_task_id=step.id))
    change = merged_change(db, db.get(Project, root.project_id), step)
    change.status = "READY_FOR_REVIEW"
    db.add(change)
    db.commit()
    if cancelled != "nothing":
        said(term, f"/cancel {(root if cancelled == 'request' else review).id[:8]}")
    db.expire_all()
    found = review_notice(db, change)
    if cancelled == "step":  # They have cancelled this very review.
        assert found is None
        return
    assert found is not None and "has not been done" in found[0]
    assert (found[1] is None) is (cancelled == "request"), "a cancelled step cannot run"
    before = len(term.buffer.getvalue())
    term.shell._say_review_state(change)
    assert "has not been done" in term.buffer.getvalue()[before:]


def test_the_last_look_sees_what_has_happened_since(window, production_db: Session) -> None:
    """A session that has something open sees the database as it was at that time."""
    db = production_db
    term, _client, _seen, _log = window(way="ladder")
    said(term, ORDINARY)
    step = db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    sent_for = RoutingRequirement(task_id=step.id)
    pool = InferenceWorkerPool(db, {})
    groq_, request = GroqInferenceProvider(api_key="made-up"), InferenceRequest(
        model_id="big-70b", messages=[ChatMessage(role="user", content="x")]
    )  # fmt: skip
    pool._still_allowed(groq_, request, sent_for)
    db.execute(text("BEGIN"))
    db.query(Task.id).all()
    takes_back(db, "step cancelled")
    with pytest.raises(InferenceError, match="cancelled"):
        pool._still_allowed(groq_, request, sent_for)


# -- photos, and what was seen in them -------------------------------------------------------------


class Cloudflare(GroqInferenceProvider):
    provider_type = "cloudflare"


@pytest.fixture
def cloud(writers: Writers, eyes: Eyes, monkeypatch: pytest.MonkeyPatch) -> Writers:
    """A second provider, which nobody has allowed yet."""
    client = Writers()
    client.sees = Eyes(client)  # type: ignore[attr-defined]
    client.sees.says = eyes.says = "A beach. TEXT: Pier 7"  # type: ignore[attr-defined]
    usual = discovery.build_default_inference_providers

    def both(*_args: object, **_more: object) -> dict:
        return {**usual(), "cloudflare": Cloudflare(api_key="made-up", client=client)}

    monkeypatch.setattr("app.inference.discovery.build_default_inference_providers", both)
    return client


def allow_cloudflare(db: Session, *, sees: bool) -> None:
    registry = InferenceModelRegistry(db)
    name = "@cf/meta/eyes-70b" if sees else "@cf/meta/llama-3.3-70b-instruct-fp8-fast"
    can = ModelCapabilities(vision=True if sees else None, structured_output=True)
    registry.upsert_model(hosted("cloudflare", name, capabilities=can))
    approve_models(db, [registry.get_model(name, provider_type="cloudflare")],
                   terms_url="https://example.com")  # fmt: skip
    db.commit()


@pytest.fixture
def looks(trip: Path, agents: Path, production_db: Session, keychain: dict, monkeypatch):  # noqa: ANN001, ANN201
    """A window whose person lets a free model see two photos. ``then`` happens at one of them."""
    from app.services.delegated_step_service import read_photo as real

    db = production_db

    def start(then, *, data_class="PUBLIC", yes=(True, False), at: int = 2):  # noqa: ANN001, ANN202
        names, asked = [], []

        def reads(root: Path, name: str) -> object:
            names.append(name)
            if len(names) == at:
                then()
            return real(root, name)

        def person(_root: Path, listed: list, who: list, also: list, *_more: object) -> bool:
            asked.append((list(listed), who, also))
            if len(asked) == 1:
                start.while_asked()
            return yes[len(asked) - 1]

        monkeypatch.setattr("app.services.delegated_step_service.read_photo", reads)
        monkeypatch.setattr("app.tui.shell.ask_to_look", person)
        install_fake_agent(agents, "copilot", [])
        term = Terminal(db, trip)
        term.type("/permission AUTO_EDIT")
        term.shell.orchestrator.ensure_project("trip")
        says(db, data_class)
        term.type(f"/plan {CAPTIONS}")
        step = db.query(Task).filter(Task.name.contains(":make]")).one()
        term.shell._photos_first(step)
        return term, step, asked

    start.while_asked = lambda: None
    return start


def shown(db: Session) -> list[list[str]]:
    rows = db.query(AuditLog).filter_by(action="pictures_shown")
    return [row.metadata_json["providers"] for row in rows]


@pytest.mark.parametrize(
    "how", ["nothing", "LOCAL_ONLY", "general LOCAL_ONLY", "no pictures", "PLAN"]
)
def test_a_switch_between_two_photos_is_seen(
    how: str, looks, eyes: Eyes, production_db: Session
) -> None:
    eyes.says = "A beach."
    term, _step, _asked = looks(lambda: says(production_db, how))
    out = " ".join(term.buffer.getvalue().split())
    assert len(eyes.asked) == (2 if how == "nothing" else 1) == len(shown(production_db)), out
    why = {"nothing": "", "no pictures": "Pictures are switched off", "PLAN": "In PLAN mode"}
    why = why.get(how, "set to LOCAL_ONLY")
    assert why in out, out


@pytest.mark.parametrize("at", [1, 2])
@pytest.mark.parametrize("data_class", ["PUBLIC", "INTERNAL"])
def test_a_photo_goes_only_to_the_providers_of_the_question(
    data_class: str, at: int, looks, eyes: Eyes, writers: Writers, cloud: Writers,
    production_db: Session,
) -> None:  # fmt: skip
    """In a PUBLIC project nobody looked, because its class allows free models."""
    db, usual = production_db, writers.chat.completions.with_raw_response.create

    async def overloaded(**_more: object) -> object:
        raise Overloaded(1)

    def then() -> None:
        allow_cloudflare(db, sees=True)
        writers.chat.completions.with_raw_response.create = overloaded

    _term, _step, asked = looks(then, data_class=data_class, at=at)
    writers.chat.completions.with_raw_response.create = usual
    assert [who for _names, who, _also in asked] == [["groq"]]
    assert len(eyes.asked) == at - 1 and cloud.sees.asked == []
    assert shown(db) == [["groq"], ["groq"]], "the record names nobody who could not get it"


@pytest.mark.parametrize("sees", [True, False])
def test_what_was_seen_goes_only_to_those_who_were_named(
    sees: bool, looks, eyes: Eyes, cloud: Writers, production_db: Session
) -> None:
    db = production_db
    _term, step, _asked = looks(lambda: None)
    assert db.query(Approval).one().action_type == "show_pictures:groq:own:PUBLIC:groq"
    allow_cloudflare(db, sees=sees)
    pool = InferenceWorkerPool(db, discovery.build_default_inference_providers())
    models = [m for m in pool.registry.list_models() if m.execution_location == "hosted"]
    kept = {name for name, _model in pool._may_not_get_it(
        RoutingRequirement(task_id=step.id), [ChatMessage(role="user", content="x")], models
    )}  # fmt: skip
    assert kept == {"cloudflare"}, "the question has named groq"
    top = db.get(Task, step.parent_task_id)
    assert photos_may_go(db, top, ["groq"], heard=True) is True
    keep_decision(db, top, ["b"], ["cloudflare", "groq"], own=True, yes=False, human="t")
    kept = pool._refused(RoutingRequirement(task_id=step.id), [], models)
    assert {name for name, _model in kept} == {"cloudflare", "groq"}, "a no is the last word"


@pytest.mark.parametrize(
    "how", ["withdrawn", "INTERNAL", "SENIOR", "no pictures", "PLAN", "READ_ONLY", "nothing"]
)
def test_a_photo_that_waits_for_its_place(
    how: str, looks, eyes: Eyes, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After the look between two photos, and before it is sent. The person reads why."""
    from app.inference import worker_pool

    db, usual, looked = production_db, worker_pool.is_off, []
    eyes.says = "A beach."

    def in_the_queue(session: Session, provider: str) -> bool:
        looked.append(provider)
        if len(eyes.asked) == 1 and looked.count("second") == 0 and provider == "groq":
            looked.append("chosen")
            if looked.count("chosen") == 2:
                looked.append("second")
                says(db, how, CAPTIONS)
        return usual(session, provider)

    monkeypatch.setattr(worker_pool, "is_off", in_the_queue)
    term, step, _asked = looks(lambda: None)
    out = " ".join(term.buffer.getvalue().split())
    assert len(eyes.asked) == (2 if how == "nothing" else 1), out
    why = {
        "withdrawn": "is not allowed any more", "INTERNAL": "may be read by free models",
        "SENIOR": "a senior does this", "no pictures": "are switched off", "nothing": "",
        "PLAN": "In PLAN mode", "READ_ONLY": "In READ_ONLY mode",
    }  # fmt: skip
    assert why[how] in out and "You have not said that groq" not in out, out
    if how == "no pictures":  # What was seen in the first one stays here from then on, too.
        pool = InferenceWorkerPool(db, discovery.build_default_inference_providers())
        models = [m for m in pool.registry.list_models() if m.execution_location == "hosted"]
        kept = pool._refused(RoutingRequirement(task_id=step.id), [], models)
        assert models and len(kept) == len(models)


@pytest.mark.parametrize("unwanted", ["the one that sees", "all of groq"])
def test_a_model_with_a_no_gets_no_photo(
    unwanted: str, looks, eyes: Eyes, cloud: Writers, production_db: Session
) -> None:
    """The question does not name it, and it says why if nobody else is there."""
    db = production_db
    allow_cloudflare(db, sees=False)
    names = ["groq:eyes-27b"]
    if unwanted == "all of groq":
        there = InferenceModelRegistry(db).list_models()
        names += [f"groq:{m.model_id}" for m in there if m.provider_type == "groq"]
    assert who_sees(db, "p") == ["groq"] and who_hears(db, "p") == ["cloudflare", "groq"]
    term, step, asked = looks(lambda: None, yes=(False, False))
    assert [(who, also) for _names, who, also in asked] == [(["groq"], ["cloudflare", "groq"])]
    for name in names:
        says_no(db, name)
    here = step.project_id
    assert who_sees(db, here) == [] and "groq" not in who_may_see(db, step)
    others = ["groq"] if unwanted == "the one that sees" else []
    assert who_hears(db, here) == ["cloudflare", *others]
    top = db.get(Task, step.parent_task_id)
    why = term.shell._why_no_photo(top, Path(db.query(Project).one().root_path), ["a"], 0)
    assert why == "you did not want groq:eyes-27b to get files of this project"
    assert len(asked) == 1 and eyes.asked == []


def test_a_yes_to_photos_is_none_against_a_no_to_files(
    trip: Path, eyes: Eyes, production_db: Session
) -> None:
    db = production_db
    top, step = a_request(db, trip)
    says(db, "INTERNAL")  # Without the yes no free model may read it.
    keep_decision(db, top, ["a"], ["groq"], own=True, yes=True, human="t", also=["groq"])
    pool = InferenceWorkerPool(db, {})
    models = [pool.registry.get_model("eyes-27b", provider_type="groq")]
    message = [ChatMessage(role="user", content="x", pictures=[STRIPES])]
    sent_for = RoutingRequirement(task_id=step.id, person_said_yes=True)
    assert pool._refused(sent_for, message, models) == {} and eyes
    says_no(db, "groq:eyes-27b")
    assert pool._refused(sent_for, message, models)


def test_a_mode_from_the_start_keeps_no_photo_back(window, production_db: Session) -> None:
    """In PLAN mode nobody asks. But whoever began in it was let, and nothing has changed."""
    window(way="ladder")
    here, pool = production_db.query(Project).one().id, InferenceWorkerPool(production_db, {})
    general(permission_mode="PLAN")
    assert pool.stays_on_this_mac(here, True, "PLAN") == ""
    assert pool.stays_on_this_mac(here, False, "AUTO_EDIT") == "", "only photos"
    assert "In PLAN mode" in pool.stays_on_this_mac(here, True, "AUTO_EDIT")


def test_the_question_names_who_hears_of_it_too(trip: Path, production_db: Session) -> None:
    db = production_db
    top, _step = a_request(db, trip)
    keep_decision(db, top, ["a"], ["groq"], own=True, yes=True, human="t",
                  also=["cloudflare", "groq"])  # fmt: skip
    assert photos_may_go(db, top, ["cloudflare"]) is None, "it does not see them"
    assert photos_may_go(db, top, ["cloudflare"], heard=True) is True
    assert photos_may_go(db, top, []) is None, "nobody is no provider"
    says(db, "INTERNAL")
    row = db.query(Approval).one()
    row.action_type = "show_pictures:groq:own"  # As version 0.3.3 wrote it.
    db.commit()
    assert photos_may_go(db, top, ["groq"], heard=True) is None, "not PUBLIC any more"
    says(db, "PUBLIC")
    assert photos_may_go(db, top, ["groq"], heard=True) is True
    assert photos_may_go(db, top, ["cloudflare"], heard=True) is None


def test_a_drawing_goes_only_to_those_who_were_named(
    trip: Path, eyes: Eyes, cloud: Writers, production_db: Session
) -> None:
    db = production_db
    _top, step = a_request(db, trip)
    says(db, "PUBLIC")
    allow_cloudflare(db, sees=True)
    assert who_may_see(db, step) == ["cloudflare", "groq"], "nobody had to be asked"
    can = ModelCapabilities(vision=True)
    InferenceModelRegistry(db).upsert_model(hosted("gemini", "gemini-3-flash", capabilities=can))
    pool = InferenceWorkerPool(db, discovery.build_default_inference_providers())
    message = ChatMessage(role="user", content="x", pictures=[STRIPES])
    models = [m for m in pool.registry.list_models() if m.capabilities.vision]
    kept = pool._may_not_get_it(RoutingRequirement(task_id=step.id), [message], models)
    assert {name for name, _model in kept} == {"gemini"}, "it never sees a picture"
    keep_decision(db, step, ["chart.png"], ["groq"], own=False, yes=True, human="t")
    assert who_may_see(db, step) == ["groq"]
    kept = pool._may_not_get_it(RoutingRequirement(task_id=step.id), [message], models)
    assert {name for name, _model in kept} == {"cloudflare", "gemini"}


def test_a_photo_is_not_sent_a_second_time_after_plan(
    looks, eyes: Eyes, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the answer is cut off, the same photo is sent once more, with room for a longer one."""
    from app.services.delegated_step_service import DelegatedStepService

    eyes.says, usual = "A beach.", DelegatedStepService._see

    async def cut_off(self, *args: object, **more: object) -> object:  # noqa: ANN001
        reply = await usual(self, *args, **more)  # type: ignore[arg-type]
        if len(eyes.asked) == 1:
            says(production_db, "PLAN")
            return reply.model_copy(update={"finish_reason": "length"})
        return reply

    monkeypatch.setattr(DelegatedStepService, "_see", cut_off)
    term, _step, _asked = looks(lambda: None, at=9)
    assert len(eyes.asked) == 1, " ".join(term.buffer.getvalue().split())[-300:]


def test_a_drawing_that_waits_for_its_place_stays_after_plan(
    trip: Path, eyes: Eyes, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.inference import worker_pool

    db, usual, looked = production_db, worker_pool.is_off, []
    _top, step = a_request(db, trip)
    says(db, "PUBLIC")
    general(permission_mode="AUTO_EDIT")

    def in_the_queue(session: Session, provider: str) -> bool:
        looked.append(provider)
        if len(looked) == 2:
            says(db, "PLAN")
        return usual(session, provider)

    monkeypatch.setattr(worker_pool, "is_off", in_the_queue)
    pool = InferenceWorkerPool(db, discovery.build_default_inference_providers())
    models = [pool.registry.get_model("eyes-27b", provider_type="groq")]
    drawing = ChatMessage(role="user", content="x", pictures=[STRIPES])
    with pytest.raises(InferenceError, match="In PLAN mode no picture is shown"):
        asyncio.run(pool.execute_routed(
            requirement=RoutingRequirement(task_id=step.id), messages=[drawing], models=models
        ))  # fmt: skip
    assert eyes.asked == []


def test_a_senior_during_the_question_about_photos_is_the_later_word(
    looks, eyes: Eyes, production_db: Session
) -> None:
    looks.while_asked = lambda: says(production_db, "SENIOR", CAPTIONS)
    _term, step, _asked = looks(lambda: None)
    assert eyes.asked == [] and shown(production_db) == []
    top = production_db.get(Task, step.parent_task_id)
    assert photos_may_go(production_db, top, ["groq"]) is None


def test_the_same_window_asks_again_when_a_yes_has_ended(
    looks, eyes: Eyes, production_db: Session
) -> None:
    eyes.says = "A beach."
    term, step, asked = looks(lambda: says(production_db, "INTERNAL"), yes=(True, True))
    assert len(eyes.asked) == 1 and len(asked) == 1
    term.shell._photos_first(step)
    assert len(asked) == 2 and asked[1][0] == ["trip/harbour.png"] and len(eyes.asked) == 2


# -- the web ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("when", ["at the first page", "at the first search"])
@pytest.mark.parametrize(
    "how", ["nothing", "INTERNAL", "SECRET", "SENIOR", "not allowed", "cancelled", "request paused"]
)
def test_a_search_asks_before_each_page_and_each_search(
    how: str, when: str, repo: Path, agents: Path, project: Project, groq, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    db, url = production_db, "https://docs.example.com/add"
    wish, asked, opened = f"Compare Decimal and float for our till, see {url}", [], []
    at_work: list[Session] = []
    says(db, "PUBLIC")

    def happens(now: str, count: list) -> None:
        if when != now or len(count) != 1:
            return
        if how == "not allowed":
            monkeypatch.setattr(ResearchAccess, "allowed_searches", lambda _self: [])
        elif how in {"cancelled", "request paused"}:
            at_work[0].execute(text("BEGIN"))  # Something is open there: it has an older view.
            at_work[0].query(Task.id).all()
            with create_session_factory(db.get_bind())() as other:  # type: ignore[arg-type]
                step = other.query(Task).filter(Task.name.contains(":research]")).one()
                stops = other.get(Task, step.parent_task_id) if "request" in how else step
                stops.status = "PAUSED" if "paused" in how else "CANCELLED"
                other.commit()
        else:
            says(db, how, wish)

    async def search(_self: object, query) -> list[SearchResult]:  # noqa: ANN001
        asked.append(query.query)
        happens("at the first search", asked)
        return [SearchResult(
            title="T", url="https://a.example/x", canonical_url="https://a.example/x",
            domain="a.example", snippet="Sums are exact.", provider="tavily", rank=1,
        )]  # fmt: skip

    monkeypatch.setattr(TavilySearchProvider, "search", search)
    approve_search(db, "tavily", terms_url="https://example.com")

    def there(session: Session, **_more: object):  # noqa: ANN202
        pages = {url: (200, "Decimal is exact."), "https://a.example/x": (200, "x")}
        at_work.append(session)
        found = access(session, pages)
        real = found.retriever.fetch

        async def fetch(one: str) -> object:
            opened.append(one)
            happens("at the first page", opened)
            return await real(one)

        found.retriever.fetch = fetch
        return found

    monkeypatch.setattr("app.services.delegated_step_service.ResearchAccess", there)
    script(groq, *[{"answer": f"It is exact, says {url}.", "criteria_results": []}] * 3)
    install_fake_agent(agents, "copilot", [])
    term = Terminal(db, repo)
    term.type(f"/plan --workflow architecture_research_design {wish}")
    term.type("/run")
    if how == "nothing":
        assert len(asked) > 1 and opened == [url, "https://a.example/x"]
    else:
        assert len(asked) == (when == "at the first search") and opened == [url]


# -- marks, times and words ------------------------------------------------------------------------


def test_a_second_answer_about_a_sentence_ends_a_yes_that_lies_between(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The request was marked once, and the time of that mark stayed the old one."""
    db = production_db
    term, _client, _seen, _log = window(who="FREE", way="ladder")
    said(term, PERSONAL)
    root = last_request(db)
    other = f"Add mul to src/calc.py. {PERSONAL.partition('. ')[0]}."
    told = "a senior does a sentence of this"
    for _time in range(2):
        note_who_does_it(db, root.project_id, other, "SENIOR")
        assert told in " ".join(said(term, f"/plan {PERSONAL}").split())
        assert not may_go_out(db, root, NAME)
        note_answer(db, root, NAME, True)
        assert may_go_out(db, root, NAME), "a clear yes after it"
        assert told not in said(term, f"/plan {PERSONAL}") and may_go_out(db, root, NAME)
    marks = db.query(TaskCheckpoint).filter_by(task_id=root.id, checkpoint_type=LEFT_TO_SENIORS)
    assert marks.count() == 2


@pytest.mark.parametrize("later", ["yes for the model", "yes to photos", "mark"])
def test_an_answer_is_later_than_all_before_it_whatever_the_clock_says(
    later: str, window, production_db: Session
) -> None:
    """The clock was set back an hour after the rows of before were written."""
    db = production_db
    term, _client, _seen, _log = window(who="FREE", way="ladder")
    said(term, PERSONAL)
    root = last_request(db)
    keep_decision(db, root, ["a"], ["groq"], own=True, yes=True, human="t")
    if later == "mark":
        db.add(TaskCheckpoint(task_id=root.id, checkpoint_type=LEFT_TO_SENIORS, payload_json={}))
        db.commit()
    kinds = {"yes for the model": (TaskCheckpoint, MAY_GO_OUT), "yes to photos": (Approval, ""),
             "mark": (TaskCheckpoint, LEFT_TO_SENIORS)}  # fmt: skip
    kind, name = kinds[later]
    for row in db.query(kind):
        if kind is Approval:
            row.requested_at += timedelta(hours=1)
        elif row.checkpoint_type == name:
            row.created_at += timedelta(hours=1)
    db.commit()
    if later == "mark":
        note_answer(db, root, NAME, True)
        assert may_go_out(db, root, NAME)
        return
    note_who_does_it(db, root.project_id, PERSONAL, "SENIOR")
    assert not may_go_out(db, root, NAME) and photos_may_go(db, root, ["groq"]) is None


@pytest.mark.parametrize("somebody", [True, False])
def test_the_plan_says_what_was_said_and_no_more(
    somebody: bool, window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = production_db
    term, _client, _seen, _log = window(on=False, way="senior")
    here = db.query(Project).one().id
    other = f"Add mul to src/calc.py. {PERSONAL.partition('. ')[0]}."
    note_who_does_it(db, here, other, "SENIOR")
    if not somebody:
        nobody_is_there(monkeypatch)
    out = " ".join(said(term, PERSONAL).split())
    assert "You have said that a senior does a sentence of this" in out, out
    assert "You have said that a senior does this" not in out
    note_who_does_it(db, here, PERSONAL, "SENIOR")
    assert "You have said that a senior does this" in " ".join(
        said(term, f"/plan --new {PERSONAL}").split()
    )


def test_a_prompt_without_a_task_is_looked_at_again_too(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long request is read by a free model while it is planned, and that can wait."""
    db = production_db
    _term, client, _seen, _log = window()
    here = db.query(Project).one().id
    pool = InferenceWorkerPool(db, discovery.build_default_inference_providers())
    models = [pool.registry.get_model("big-70b", provider_type="groq")]
    message = [ChatMessage(role="user", content=ORDINARY)]
    sent_for = RoutingRequirement(project_id=here)
    assert pool._refused(sent_for, message, models) == {}
    says(db, "LOCAL_ONLY")
    assert pool._refused(sent_for, message, models)
    change_setting(here, "routing_mode", None, yes=lambda _question: True)
    typed = sent_for.model_copy(update={"person_said_yes": True})
    assert pool._refused(typed, message, models) == {}
    says(db, "INTERNAL")
    assert pool._refused(sent_for, message, models)
    assert pool._refused(typed, message, models), "it was PUBLIC when they typed it"
    typed = typed.model_copy(update={"said_yes_in": "INTERNAL"})
    assert pool._refused(typed, message, models) == {}, "for this prompt they have said yes"
    says(db, "SECRET")
    assert pool._refused(typed, message, models), "that opens no project that is SECRET"
    assert json.dumps(client.sent, default=str) == "[]"


def test_a_page_that_the_person_named_is_not_read_after_a_no(production_db: Session) -> None:
    """Between two pages, too: one can wait for five minutes for its place."""
    one, two, answers = "https://a.example/1", "https://b.example/2", ["", "Not now."]
    got = access(production_db, {one: (200, "First."), two: (200, "Second.")})
    found = asyncio.run(got.gather(
        f"Compare {one} with {two}", project_id="p", why_not_now=lambda: answers.pop(0)
    ))  # fmt: skip
    assert found.urls() == [one] and f"{two} was not read. Not now." in found.problems


@pytest.mark.parametrize("how", ["nothing", "a no", "one is withdrawn"])
def test_each_company_is_a_search_of_its_own(
    how: str, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Three were allowed. The first one had the words, and the other two got them as well."""
    db, asked, said_no = production_db, [], []
    for name, kind in SEARCH_PROVIDERS.items():
        approve_search(db, name, terms_url="https://example.com")

        async def search(_self: object, _query: object, name: str = name) -> list[SearchResult]:
            asked.append(name)
            if how == "a no":
                said_no.append("Not now.")
            elif how == "one is withdrawn" and len(asked) == 1:
                withdraw_approvals(db, "exa")
            return []

        monkeypatch.setattr(kind, "search", search)
    found = asyncio.run(access(db, {}).gather(
        "Compare two kinds of numbers", project_id="p", why_not_now=lambda: "".join(said_no[:1])
    ))  # fmt: skip
    if how == "nothing":
        assert set(asked) == set(SEARCH_PROVIDERS) and len(asked) > 3
    else:
        assert len(asked) == 1 and found.problems


@pytest.mark.parametrize("how", ["nothing", "revoked", "its time is over", "over and revoked"])
def test_an_access_that_is_taken_back_gets_no_answer(
    how: str, window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the tool works. An access that has only run out still gets this one answer."""
    db = production_db
    window(way="ladder")[0].type(f"/plan {ORDINARY}")
    task = db.query(Task).filter(Task.parent_task_id.isnot(None)).first()
    keys = CredentialManager(db, keyring_backend=InMemoryTestKeyring(), allow_test_backend=True)
    auth = MCPAuthManager(db, credential_manager=keys)
    context = auth.issue_capability(
        client_id="codex", project_id=task.project_id, scopes=set(ALL_MCP_SCOPES), ttl_seconds=600
    )
    server = AgentOSMCPServer(db, auth_context=context, credential_manager=keys)

    class Later(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return datetime.now(tz) + timedelta(seconds=700)

    def slow(_args: object) -> dict[str, object]:
        if "revoked" in how:
            auth.revoke_capability(context.credential_ref)
        if "over" in how:
            monkeypatch.setattr("app.mcp.auth.datetime", Later)
        return {"diff": "+def sub(a, b)"}

    monkeypatch.setattr(server, "_handle_get_task_context", slow)
    told = asyncio.run(server.call_tool("get_task_context", {"task_id": task.id}))
    assert ("def sub" in json.dumps(told)) is ("revoked" not in how)
    again = asyncio.run(server.call_tool("get_task_context", {"task_id": task.id}))
    assert ("def sub" in json.dumps(again)) is (how == "nothing"), "only the answer that was due"


def test_a_typed_prompt_says_which_project_it_is_about(
    window, repo: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Else the switches of this project were not seen, and a general one held against it."""
    seen: list[RoutingRequirement] = []

    async def execute(_self: object, *, requirement: RoutingRequirement, **_more: object) -> None:
        seen.append(requirement)
        raise NoEligibleModelError("enough")

    window(way="ladder", data_class="INTERNAL")
    here = production_db.query(Project).one()
    monkeypatch.chdir(here.root_path)
    monkeypatch.setattr(cli, "ask_person", lambda _question: True)
    monkeypatch.setattr(InferenceWorkerPool, "execute_routed", execute)
    monkeypatch.setattr(cli, "db", lambda: production_db)
    CliRunner().invoke(cli.app, ["inference", "run", "big-70b", "Hi", "--provider", "groq"])
    assert [(one.project_id, one.said_yes_in) for one in seen] == [(here.id, "INTERNAL")]


def test_an_ollama_on_another_computer_is_the_internet(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Elsewhere:
        provider_type = "ollama"

        def runs_here(self, model_id: str) -> bool:
            return model_id == "here"

    db = production_db
    window(way="ladder")
    pool = InferenceWorkerPool(db, {})
    says(db, "LOCAL_ONLY")
    sent_for = RoutingRequirement(project_id=db.query(Project).one().id)
    for model in ("here", "elsewhere"):
        request = InferenceRequest(model_id=model, messages=[ChatMessage(role="user", content="x")])
        if model == "here":
            pool._still_allowed(Elsewhere(), request, sent_for)  # type: ignore[arg-type]
            continue
        with pytest.raises(InferenceError):
            pool._still_allowed(Elsewhere(), request, sent_for)  # type: ignore[arg-type]


def test_who_may_do_a_whole_step_is_read_anew(window, production_db: Session) -> None:
    """Between two requests of the ladder, in a session that knows the rows already."""
    db = production_db
    window(way="ladder")
    held = db.query(ModelEligibility).all()
    assert ("groq", "big-70b") in senior_models(db)
    with create_session_factory(db.get_bind())() as other:  # type: ignore[arg-type]
        for row in other.query(ModelEligibility):
            approval = {**row.conditions_json[APPROVAL], "senior": False}
            row.conditions_json = {**row.conditions_json, APPROVAL: approval}
        other.commit()
    assert held and senior_models(db) == {}


def test_a_refusal_is_kept(window, production_db: Session) -> None:
    """For the switches as well, so that ``agentos audit`` can say why nothing went out."""
    db = production_db
    _term, _client, _seen, _log = window(way="ladder")
    says(db, "LOCAL_ONLY")
    pool = InferenceWorkerPool(db, {})
    models = [pool.registry.get_model("big-70b", provider_type="groq")]
    here = db.query(Project).one().id
    assert pool._refused(RoutingRequirement(project_id=here), [], models)
    row = db.query(AuditLog).filter_by(action="data_policy_refused").one()
    assert "LOCAL_ONLY" in row.metadata_json["why"] and row.resource_id == here
