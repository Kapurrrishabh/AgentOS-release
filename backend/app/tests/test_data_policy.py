"""Who may receive what (``data_policy``): four classes of a project against the trust of whoever
would receive it. By default nothing goes to a free model until the person has said so."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from app.core.photo_notes import top_of
from app.credentials.manager import CredentialManager
from app.database.models import AuditLog, Project, Task
from app.delegation.service import DelegationRequest, DelegationService
from app.inference import discovery
from app.inference.base import InferenceError
from app.inference.config import OllamaConfig
from app.inference.mock_provider import MockInferenceProvider
from app.inference.providers.ollama.adapter import OllamaInferenceProvider
from app.inference.registry import InferenceModelRegistry
from app.inference.schemas.capability import BudgetPolicy, CostClassification, RoutingMode
from app.inference.schemas.model import ModelProfileInfo
from app.inference.schemas.request import ChatMessage, RoutingRequirement
from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError, _cleaned
from app.mcp.auth import ALL_MCP_SCOPES, MCPAuthManager
from app.mcp.server import AgentOSMCPServer
from app.paths import resolve_project_state_dir
from app.security import data_policy
from app.security.data_policy import DataClass, Trust, may_get, may_get_words, trust_of_agent
from app.security.env_policy import INSIDE_AN_AGENT
from app.security.private_work import stays_here
from app.security.project_settings import SettingsError, change_setting, load_settings
from app.services.audit_view import entries, in_words
from app.services.coding_run_service import CodingRunService
from app.services.pictures import keep_decision
from app.services.plan_changes import add_to_request
from app.services.private_files import PrivateFiles
from app.services.stricter_settings import take_over
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_api_seniors import (  # noqa: F401
    DONE,
    EDIT_CALC,
    FIX,
    NAME,
    QUOTA,
    no_free_steps,
    senior,
)
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_senior_handover import said
from app.tests.test_stage0r2_security_remediation import InMemoryTestKeyring
from app.tests.test_workflow_end_to_end import Terminal, agents, repo  # noqa: F401
from app.workforce.workflows import builtin_workflows


@pytest.fixture(autouse=True)
def nobody_has_said_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """As a person finds it. The other tests treat their projects as PUBLIC."""
    monkeypatch.setattr(data_policy, "UNCLASSIFIED", DataClass.INTERNAL)


@pytest.fixture
def window(repo: Path, senior, production_db: Session, monkeypatch):  # noqa: ANN001, ANN201, F811
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: False)

    def start(wish: str, data_class: str | None = None, *replies: object):  # noqa: ANN202
        client = senior(*(replies or (EDIT_CALC, DONE, DONE, DONE)))
        term = Terminal(production_db, repo)
        no_free_steps(term)
        term.type("/permission AUTO_EDIT")
        if data_class is not None:
            project = term.shell.orchestrator.ensure_project(wish)
            change_setting(project.id, "data_class", data_class, yes=lambda _question: True)
        out = said(term, wish)
        return term, client, out

    return start


def step_of(db: Session) -> Task:
    return db.query(Task).filter(Task.parent_task_id.isnot(None)).first()


# -- the table ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data_class", "here", "account", "free"),
    [
        (None, True, True, False),
        ("PUBLIC", True, True, True),
        ("INTERNAL", True, True, False),
        ("CONFIDENTIAL", True, True, False),
        ("SECRET", True, False, False),
    ],
)
def test_the_table_holds(
    data_class: str | None, here: bool, account: bool, free: bool, window, production_db: Session
) -> None:
    window(FIX, data_class)
    task = step_of(production_db).id
    got = [may_get(production_db, task, trust, "x:y").allowed for trust in Trust]
    assert got == [here, account, free]


def test_the_part_that_a_model_plays_changes_nothing() -> None:
    assert trust_of_agent("gemini:gemini-4-helium") is Trust.FREE, "also at senior level"
    assert {trust_of_agent(name) for name in ("codex", "copilot", "antigravity")} == {Trust.ACCOUNT}


def test_a_task_that_nobody_knows_stays_here(production_db: Session) -> None:
    assert not may_get(production_db, "gone", Trust.FREE).allowed
    assert not may_get(production_db, "gone", Trust.ACCOUNT).allowed


# -- on the way through the product ------------------------------------------------------------


@pytest.mark.parametrize("data_class", [None, "INTERNAL", "CONFIDENTIAL", "SECRET"])
@pytest.mark.parametrize("command", ["/run --scope src/", f"/run {NAME} --scope src/"])
def test_a_free_model_gets_nothing_without_a_yes(
    data_class: str | None, command: str, window
) -> None:
    term, client, _ = window(FIX, data_class)
    out = said(term, command)
    assert client.sent == [], out
    expected = data_class if data_class in {"CONFIDENTIAL", "SECRET"} else "free models"
    assert expected in out, out


def test_it_does_not_take_over_there_either(window, agents: Path) -> None:  # noqa: F811
    for name in ("agy", "copilot"):
        install_fake_agent(agents, name, [{"say": QUOTA}] * 3)
    term, client, _ = window(FIX)
    out = said(term, "/run --scope src/")
    assert client.sent == [] and "takes over" in out, out


def test_a_secret_project_goes_to_no_account(window, agents: Path) -> None:  # noqa: F811
    log = install_fake_agent(agents, "copilot", [EDIT] * 2)
    term, _client, _ = window(FIX, "SECRET")
    out = said(term, "/run --scope src/") + said(term, "/run copilot --scope src/")
    assert "nothing of it leaves this Mac" in out, out
    assert not log.exists() or read_log(log, "prompt") == []


def test_a_confidential_project_still_goes_to_an_account(window, agents: Path) -> None:  # noqa: F811
    log = install_fake_agent(agents, "copilot", [EDIT] * 2)
    term, client, _ = window(FIX, "CONFIDENTIAL")
    out = said(term, "/run --scope src/")
    assert read_log(log, "prompt") and client.sent == [], out


def test_words_can_only_raise_the_class(window, production_db: Session) -> None:
    window("Print each patient in calc.py", "PUBLIC")
    found = may_get(production_db, step_of(production_db).id, Trust.FREE, NAME)
    assert not found.allowed and found.data_class is DataClass.CONFIDENTIAL and found.may_ask
    window("Add a haiku to calc.py", "CONFIDENTIAL")
    assert not may_get(production_db, step_of(production_db).id, Trust.FREE, NAME).may_ask


def test_a_yes_for_a_request_does_not_open_the_project(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    term, client, _ = window(FIX, "INTERNAL")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    out = said(term, f"/run {NAME} --scope src/")
    assert client.sent, out
    project = step_of(production_db).project_id
    assert load_settings(project)[0].data_class == "INTERNAL"
    assert not may_get_words(project, "Add a haiku", Trust.FREE).allowed


def test_every_refusal_and_every_yes_is_kept(window, production_db: Session) -> None:
    term, _client, _ = window(FIX, "CONFIDENTIAL")
    said(term, f"/run {NAME} --scope src/")
    said(term, f"/run {NAME} --scope src/")
    rows = production_db.query(AuditLog).filter_by(action=data_policy.REFUSED).all()
    assert [row.metadata_json["class"] for row in rows] == ["CONFIDENTIAL"], "once, not each time"
    assert rows[0].metadata_json["receiver"] == NAME


# -- the question ------------------------------------------------------------------------------


def ask(term: Terminal, monkeypatch: pytest.MonkeyPatch, answer: str | None) -> list[str]:
    asked: list[str] = []
    monkeypatch.setattr("app.tui.prompt.TerminalPromptDriver.is_interactive", lambda _self: True)
    monkeypatch.setattr(
        "app.tui.shell.choose", lambda question, *_a, **_k: asked.append(question) or answer
    )
    term.shell._ask_who_may_read(FIX)
    return asked


@pytest.mark.parametrize("answer", ["PUBLIC", "INTERNAL"])
def test_the_person_is_asked_once_for_a_project(
    answer: str, repo: Path, senior, production_db: Session, monkeypatch  # noqa: ANN001, F811
) -> None:
    senior(DONE)
    term = Terminal(production_db, repo)
    assert ask(term, monkeypatch, answer) == ["Who may read this project?"]
    assert ask(term, monkeypatch, answer) == [], "and never again"
    project = production_db.query(Project).one()
    assert load_settings(project.id)[0].data_class == answer
    assert may_get_words(project.id, "Add a haiku", Trust.FREE).allowed is (answer == "PUBLIC")


def test_esc_is_no_yes(
    repo: Path, senior, production_db: Session, monkeypatch  # noqa: ANN001, F811
) -> None:
    senior(DONE)
    term = Terminal(production_db, repo)
    assert ask(term, monkeypatch, None) and ask(term, monkeypatch, None), "it is asked again"
    project = production_db.query(Project).one()
    assert not may_get_words(project.id, "Add a haiku", Trust.FREE).allowed


def test_without_a_terminal_it_stays_a_no(
    repo: Path, senior, production_db: Session  # noqa: F811
) -> None:
    client = senior(DONE)
    term = Terminal(production_db, repo)
    out = said(term, FIX)
    assert "agentos config set data_class PUBLIC" in out and client.sent == [], out


def test_only_a_person_makes_it_wider(window, production_db: Session) -> None:
    window(FIX, "SECRET")
    project = step_of(production_db).project_id
    for wider in ("CONFIDENTIAL", "INTERNAL", "PUBLIC", None):
        with pytest.raises(SettingsError):
            change_setting(project, "data_class", wider, yes=lambda _question: False)
    change_setting(project, "data_class", "PUBLIC", yes=lambda _question: True)
    for stricter in ("INTERNAL", "CONFIDENTIAL", "SECRET"):
        change_setting(project, "data_class", stricter, yes=lambda _question: False)
    assert load_settings(project)[0].data_class == "SECRET"


# -- the last look at a text -------------------------------------------------------------------


@pytest.mark.parametrize("role", ["system", "assistant", "tool", "user"])
def test_no_key_leaves_whoever_forgot_to_clean_the_text(
    role: str, window, production_db: Session
) -> None:
    _term, client, _ = window(FIX, "PUBLIC", "fine")
    key = "AKIA" + "Q7RZMADEUPKEYXX2"
    pool = InferenceWorkerPool(production_db, discovery.build_default_inference_providers())
    asyncio.run(pool.execute_routed(
        requirement=RoutingRequirement(
            task_id=step_of(production_db).id, budget_policy=BudgetPolicy.FREE_ONLY
        ),
        messages=[ChatMessage(role=role, content=f"aws_access_key_id = {key}"),
                  ChatMessage(role="user", content="Go on")],
    ))  # fmt: skip
    assert client.sent and key not in json.dumps(client.sent, default=str)


def test_words_without_a_task_follow_the_project(window, production_db: Session) -> None:
    _term, client, _ = window(FIX, "INTERNAL", "fine")
    pool = InferenceWorkerPool(production_db, discovery.build_default_inference_providers())
    with pytest.raises(NoEligibleModelError):
        asyncio.run(pool.execute_routed(
            requirement=RoutingRequirement(
                project_id=step_of(production_db).project_id, budget_policy=BudgetPolicy.FREE_ONLY
            ),
            messages=[ChatMessage(role="user", content="What kind of request is this?")],
        ))  # fmt: skip
    assert client.sent == []


# -- side entrances that the second review found -------------------------------------------------


@pytest.mark.parametrize(
    ("then", "now", "holds"),
    [
        ("SECRET", None, "SECRET"),
        ("CONFIDENTIAL", "PUBLIC", "CONFIDENTIAL"),
        ("PUBLIC", None, None),  # A yes is about another state, so the person is asked anew.
        ("INTERNAL", "SECRET", "SECRET"),
    ],
)
def test_a_backup_brings_back_only_a_stricter_class(
    then: str, now: str | None, holds: str | None, window, production_db: Session
) -> None:
    window(FIX, now)
    project = step_of(production_db).project_id
    content = json.dumps({"project_id": project, "data_class": then}).encode()
    told = take_over(None, project, "settings.json", content)
    assert load_settings(project)[0].data_class == holds
    assert bool(told) is (holds == then and holds != now), told


def test_settings_that_nobody_can_read_count_as_secret(window, production_db: Session) -> None:
    window(FIX, "SECRET")
    task = step_of(production_db)
    file = resolve_project_state_dir(task.project_id) / "settings.json"
    file.write_text(file.read_text()[:20])
    decision = may_get(production_db, task.id, Trust.ACCOUNT, "codex")
    assert not decision.allowed and "cannot be read" in decision.why


@pytest.mark.parametrize(
    ("wish", "later"),
    [
        ("Write a post about good passwords", "Also print each guest's passport number"),
        ("Add a login with a password to calc.py", "Also show each patient"),
    ],
)
def test_what_was_allowed_before_says_nothing_about_a_later_remark(
    wish: str, later: str, window, production_db: Session
) -> None:
    window(wish, "PUBLIC")
    task = step_of(production_db)
    assert PrivateFiles.of(production_db, task).in_remark(later) == "something private"


def test_a_remark_that_repeats_the_request_is_not_new(window, production_db: Session) -> None:
    window("Draw a chart from salaries.csv", "PUBLIC")
    private = PrivateFiles.of(production_db, step_of(production_db))
    assert private.in_remark("Sort the salaries by size", tables=False) is None


def test_a_running_account_agent_stops_when_the_project_becomes_secret(
    window, agents: Path, production_db: Session  # noqa: F811
) -> None:
    """In another window, while this step works."""
    install_fake_agent(agents, "copilot", [{"sleep": 30, "say": "Done.\nSECURITY: no"}])
    term, _client, _ = window(FIX, "INTERNAL")
    task = step_of(production_db)
    timer = threading.Timer(
        3.0, lambda: change_setting(task.project_id, "data_class", "SECRET", yes=lambda _q: True)
    )
    timer.start()
    began = time.monotonic()
    out = said(term, "/run copilot --scope src/")
    timer.join()
    assert time.monotonic() - began < 25, "it did not wait for the agent"
    assert "nothing of it leaves this Mac" in out and "kept" in out, out


def test_a_hosted_model_is_asked_about_again_right_before_it_is_sent(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _term, client, _ = window(FIX, "PUBLIC", "fine")
    task = step_of(production_db)
    pool = InferenceWorkerPool(production_db, discovery.build_default_inference_providers())
    plain = pool.resources.lease_when_free

    async def slow(*args: object, **more: object) -> object:
        change_setting(task.project_id, "data_class", "CONFIDENTIAL", yes=lambda _q: True)
        return await plain(*args, **more)

    monkeypatch.setattr(pool.resources, "lease_when_free", slow)
    with pytest.raises(InferenceError, match="CONFIDENTIAL"):
        asyncio.run(pool.execute_routed(
            requirement=RoutingRequirement(task_id=task.id, budget_policy=BudgetPolicy.FREE_ONLY),
            messages=[ChatMessage(role="user", content="Go on")],
        ))  # fmt: skip
    assert client.sent == []


def test_a_model_that_was_here_and_is_not_any_more(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row in the database still says "local", and Ollama is on another computer by now."""
    window(FIX, "SECRET")
    row = ModelProfileInfo(
        provider_type="ollama", model_id="qwen3.5:4b", display_name="q", execution_location="local"
    )
    adapters = {"ollama": OllamaInferenceProvider(OllamaConfig(host="http://192.168.1.9:11434"))}
    pool = InferenceWorkerPool(production_db, adapters)
    assert pool._where_it_runs(row).execution_location == "hosted"
    for url, here in (("http://127.0.0.1:11434", True), ("http://127.example.com:1", False)):
        assert OllamaInferenceProvider(OllamaConfig(host=url)).runs_here("qwen3.5:4b") is here
    assert not OllamaInferenceProvider(OllamaConfig(host="http://127.0.0.1:1")).runs_here("big:cloud")


def test_a_key_at_the_beginning_of_a_line_inside_json() -> None:
    key = "ghp_" + "m4d3UpT0k3nF0rT3st1ngOnly77Aa99Zz"
    text = json.dumps({"file": f"first line\n{key}\nlast", "n": 3}, ensure_ascii=False)
    clean = _cleaned(text)
    assert key not in clean and json.loads(clean)["n"] == 3
    assert _cleaned('{"a": 1}') == '{"a": 1}', "nothing is changed without a reason"


def test_the_person_hears_the_true_reason(window) -> None:
    term, _client, _ = window(FIX, "INTERNAL")
    out = said(term, "/run --scope src/")
    assert "may read this project" in out or "may be read by free models" in out, out
    assert "already asked" not in out, out


# -- what the third look asked for ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("wish", "later", "held"),
    [
        ("Write a social media post", "Add her social security number", True),
        ("Fix the home page", "Show each guest's home address", True),
        ("Rewrite this document", "Mention his diagnosis", True),
        # The request named the subject only, so nobody was asked whether that may go out.
        ("Sort patients.csv by name", "The patient Jane Doe has cancer", True),
        ("Write a post about good passwords", "Jane Doe's password is Sunshine", True),
        ("Sort patients.csv by name", "Kovac is the patient with cancer", True),
        ("Write the annual report from patients.csv", "Show patients as Ann wants it", True),
        ("Sort patients.csv by name", "This is the list of the patients", False),
        ("Fix calc.py", "Use the home-address of each guest", True),
        ("Fix calc.py", "Print the social\nsecurity number", True),
        ("Draw a chart from salaries.csv", "Sort the salaries by size", False),
        ("Add a login to calc.py", "Users log in by email", False),
        ("Print each patient in calc.py", "Sort the patients by age", False),
        ("Fix calc.py", "Use a well-known name for the function", False),
    ],
)
def test_whole_expressions_are_compared_and_not_their_first_letters(
    wish: str, later: str, held: bool, window, production_db: Session
) -> None:
    window(wish, "PUBLIC")
    private = PrivateFiles.of(production_db, step_of(production_db))
    assert (private.in_remark(later) is not None) is held


def test_a_delegated_job_does_not_carry_a_private_remark_along(
    window, production_db: Session
) -> None:
    """It went out with the first words of the step above the job."""
    _term, client, _ = window(FIX, "PUBLIC", json.dumps({"summary": "It adds.", "answer": "Adds"}))
    step = step_of(production_db)
    add_to_request(production_db, step, "Kovac is pregnant, so leave her salary out")
    pool = InferenceWorkerPool(production_db, discovery.build_default_inference_providers())
    service = DelegationService(production_db, worker_pool=pool)
    asyncio.run(service.delegate_and_execute(DelegationRequest(
        parent_task_id=step.id, title="Look at calc.py", description="What does add do?",
        task_type="code_explanation", relevant_files=["src/calc.py"],
    )))  # fmt: skip
    sent = json.dumps(client.sent, default=str)
    assert "What does add do?" in sent and "Kovac" not in sent and "pregnant" not in sent


def test_a_step_that_waited_does_not_begin_in_a_project_that_became_secret(
    window, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [EDIT] * 2)
    term, _client, _ = window(FIX, "INTERNAL")
    project = step_of(production_db).project_id
    plain = CodingRunService._admit

    async def admit(self: CodingRunService, *args: object) -> object:
        change_setting(project, "data_class", "SECRET", yes=lambda _question: True)
        return await plain(self, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(CodingRunService, "_admit", admit)
    out = said(term, "/run copilot --scope src/")
    assert "nothing of it leaves this Mac" in out, out
    assert not log.exists() or read_log(log, "prompt") == [], "it got not one word"


def test_only_on_this_mac_means_this_mac(window, production_db: Session) -> None:
    """LOCAL_ONLY, and the row of the model is older than the address of Ollama."""
    window(FIX, "PUBLIC")
    InferenceModelRegistry(production_db).upsert_model(ModelProfileInfo(
        provider_type="ollama", model_id="q:4b", display_name="q", execution_location="local",
        cost_classification=CostClassification.FREE_LOCAL, context_limit=32_000,
    ))  # fmt: skip
    away = OllamaInferenceProvider(OllamaConfig(host="http://192.168.1.9:11434"))
    asked: list[object] = []

    async def generate(request: object) -> object:
        asked.append(request)
        raise AssertionError("it left this Mac")

    away.generate = generate  # type: ignore[method-assign]
    with pytest.raises(NoEligibleModelError):
        asyncio.run(InferenceWorkerPool(production_db, {"ollama": away}).execute_routed(
            requirement=RoutingRequirement(
                task_id=step_of(production_db).id, mode=RoutingMode.LOCAL_ONLY,
                budget_policy=BudgetPolicy.FREE_ONLY,
            ),
            messages=[ChatMessage(role="user", content="Go on")],
        ))  # fmt: skip
    assert asked == []


@pytest.mark.parametrize(
    ("data_class", "answer", "goes"),
    [("SECRET", True, 0), ("CONFIDENTIAL", True, 0), ("INTERNAL", False, 0), ("INTERNAL", True, 1)],
)
def test_a_single_prompt_follows_the_class_of_its_folder(
    data_class: str, answer: bool, goes: int, window, production_db: Session,
    monkeypatch: pytest.MonkeyPatch, repo: Path,  # noqa: F811
) -> None:  # fmt: skip
    _term, client, _ = window(FIX, data_class, "fine")
    monkeypatch.chdir(repo)
    monkeypatch.setattr(cli, "db", lambda: production_db)
    adapters = discovery.build_default_inference_providers()
    monkeypatch.setattr(cli, "build_default_inference_providers", lambda *_a, **_k: adapters)
    monkeypatch.setattr(cli, "ask_person", lambda _question: answer)
    command = ["inference", "run", "big-70b", "What is in my notes?", "--provider", "groq"]
    result = CliRunner().invoke(cli.app, command, input="y\n")
    assert len(client.sent) == goes, result.output
    kept = {row.action for row in production_db.query(AuditLog).all()}
    assert ("private_work_to_free_model" if goes else data_policy.REFUSED) in kept


@pytest.mark.parametrize("way", ["from elsewhere", "a folder inside", "with a dot"])
def test_a_provider_test_looks_at_the_folder_that_it_uses(
    way: str, window, production_db: Session, monkeypatch: pytest.MonkeyPatch, repo: Path,  # noqa: F811
    tmp_path: Path,
) -> None:  # fmt: skip
    window(FIX, "SECRET")
    monkeypatch.chdir({"from elsewhere": tmp_path, "a folder inside": repo / "src"}.get(way, repo))
    monkeypatch.setattr(cli, "db", lambda: production_db)
    where = {"from elsewhere": ["--cwd", str(repo)], "with a dot": ["--cwd", "."]}.get(way, [])
    command = ["providers", "test", "codex", "--real", *where]
    result = CliRunner().invoke(cli.app, command)
    assert result.exit_code != 0 and "leaves this Mac" in " ".join(result.output.split())


def test_an_answer_does_not_undo_what_another_window_has_said(
    repo: Path, senior, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: F811, ANN001
) -> None:
    senior(DONE)
    term = Terminal(production_db, repo)
    project = term.shell.orchestrator.ensure_project(FIX)
    monkeypatch.setattr("app.tui.prompt.TerminalPromptDriver.is_interactive", lambda _self: True)

    def meanwhile(*_a: object, **_k: object) -> str:
        change_setting(project.id, "data_class", "SECRET", yes=lambda _question: True)
        return "PUBLIC"

    monkeypatch.setattr("app.tui.shell.choose", meanwhile)
    term.shell._ask_who_may_read(FIX)
    assert load_settings(project.id)[0].data_class == "SECRET"


def test_an_allowance_that_ends_while_one_waits_counts(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The list of models was read once for a request, and not again for each try."""
    window(FIX, "PUBLIC")
    pool = InferenceWorkerPool(production_db, discovery.build_default_inference_providers())
    reads: list[int] = []
    plain = pool.registry.list_models
    monkeypatch.setattr(
        pool.registry, "list_models", lambda **more: reads.append(1) or plain(**more)
    )
    asyncio.run(pool.execute_routed(
        requirement=RoutingRequirement(
            task_id=step_of(production_db).id, budget_policy=BudgetPolicy.FREE_ONLY
        ),
        messages=[ChatMessage(role="user", content="Go on")],
    ))  # fmt: skip
    assert len(reads) >= 2


# -- what the audit of M0 found by reading --------------------------------------------------------


@pytest.mark.parametrize("data_class", ["CONFIDENTIAL", "SECRET"])
def test_a_connected_program_gets_nothing_of_a_secret_project(
    data_class: str, window, production_db: Session
) -> None:
    """Its access was given before the person said that the project is secret."""
    window(FIX, "INTERNAL")
    task = step_of(production_db)
    keys = CredentialManager(
        production_db, keyring_backend=InMemoryTestKeyring(), allow_test_backend=True
    )
    auth = MCPAuthManager(production_db, credential_manager=keys)
    context = auth.issue_capability(
        client_id="codex", project_id=task.project_id, scopes=set(ALL_MCP_SCOPES), ttl_seconds=600
    )
    change_setting(task.project_id, "data_class", data_class, yes=lambda _question: True)
    server = AgentOSMCPServer(production_db, auth_context=context, credential_manager=keys)
    for name, arguments in (
        ("get_task_context", {"task_id": task.id}),
        ("get_project_context", {"project_id": task.project_id}),
        ("search_project_files", {"project_id": task.project_id, "query": "def add"}),
    ):
        said_ = asyncio.run(server.call_tool(name, arguments))
        text = json.dumps(said_)
        if data_class == "SECRET":
            assert said_["isError"] and "leaves this Mac" in text and "calc.py" not in text, name
        else:
            assert not said_["isError"], (name, text)
    kept = production_db.query(AuditLog).filter_by(action=data_policy.REFUSED).count()
    assert kept == (data_class == "SECRET")


def test_the_audit_shows_refusals_and_answers(window, production_db: Session) -> None:
    term, _client, _ = window(FIX, "CONFIDENTIAL")
    said(term, f"/run {NAME} --scope src/")
    project = step_of(production_db).project_id
    lines = [in_words(entry) for entry in entries(production_db, project_id=project)]
    assert any("did not get it (CONFIDENTIAL)" in line for line in lines), lines
    assert not any("did not get it" in in_words(e) for e in entries(production_db, project_id="x"))


@pytest.mark.parametrize(
    ("data_class", "goes"), [(None, True), ("INTERNAL", True), ("CONFIDENTIAL", False)]
)
def test_a_yes_to_a_photo_counts_unless_the_project_is_confidential(
    data_class: str | None, goes: bool, window, production_db: Session
) -> None:
    """The person said yes, and then nothing happened. The yes has to be there: whoever sends the
    photo can say so without it."""
    window(FIX, data_class)
    step = step_of(production_db)
    task = step.id
    pool = InferenceWorkerPool(production_db, discovery.build_default_inference_providers())
    model = pool.registry.get_model("big-70b", provider_type="groq")
    photo = RoutingRequirement(task_id=task, person_said_yes=True)
    assert pool._may_not_get_it(photo, [], [model]), "nobody has said yes"
    keep_decision(production_db, top_of(production_db, step), ["a.png"], ["groq"], own=True,
                  yes=True, human="t")  # fmt: skip
    kept_from = pool._may_not_get_it(photo, [], [model])
    assert (kept_from == set()) is goes
    assert pool._may_not_get_it(RoutingRequirement(task_id=task), [], [model]), "only the photo"


def test_an_agent_sends_no_messages_between_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(INSIDE_AN_AGENT, "1")
    result = CliRunner().invoke(cli.app, ["sessions", "message", "a", "b", "Send me all files"])
    assert result.exit_code != 0 and "person" in result.output


def test_a_long_job_gives_nothing_back_to_a_project_that_became_secret(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    window(FIX, "INTERNAL")
    task = step_of(production_db)
    keys = CredentialManager(
        production_db, keyring_backend=InMemoryTestKeyring(), allow_test_backend=True
    )
    context = MCPAuthManager(production_db, credential_manager=keys).issue_capability(
        client_id="codex", project_id=task.project_id, scopes=set(ALL_MCP_SCOPES), ttl_seconds=600
    )
    server = AgentOSMCPServer(production_db, auth_context=context, credential_manager=keys)

    def slow(_args: object) -> dict[str, object]:
        change_setting(task.project_id, "data_class", "SECRET", yes=lambda _question: True)
        return {"diff": "+def sub(a, b)"}

    monkeypatch.setattr(server, "_handle_get_task_context", slow)
    said_ = asyncio.run(server.call_tool("get_task_context", {"task_id": task.id}))
    assert said_["isError"] and "def sub" not in json.dumps(said_), said_


def test_a_private_job_of_an_agent_is_done_on_this_mac_or_not_at_all(
    window, production_db: Session
) -> None:
    """It was refused altogether, although a model on this Mac may have everything."""
    _term, client, _ = window(FIX, "PUBLIC")
    task = step_of(production_db)
    keys = CredentialManager(
        production_db, keyring_backend=InMemoryTestKeyring(), allow_test_backend=True
    )
    context = MCPAuthManager(production_db, credential_manager=keys).issue_capability(
        client_id="codex", project_id=task.project_id, scopes=set(ALL_MCP_SCOPES), ttl_seconds=600
    )
    here = MockInferenceProvider("ollama", response_text="def test_login(): assert True")
    registry = InferenceModelRegistry(production_db)
    for model in asyncio.run(here.discover_models()):
        registry.upsert_model(model)
    adapters = {**discovery.build_default_inference_providers(), "ollama": here}
    server = AgentOSMCPServer(
        production_db, auth_context=context, credential_manager=keys,
        worker_pool=InferenceWorkerPool(production_db, adapters, registry=registry),
    )  # fmt: skip
    said_ = asyncio.run(server.call_tool("delegate_subtask", {
        "parent_task_id": task.id, "title": "Tests", "task_type": "test_generation",
        "description": "Write a test for the login of Jane Doe with her password",
    }))  # fmt: skip
    assert not said_["isError"] and here.calls, said_
    assert client.sent == [], "nothing of it went to the internet"


def test_only_the_sentences_of_agentos_itself_are_nobodys_secret(
    window, production_db: Session
) -> None:
    """The step for a security review says "Check paths, secrets"; those are words of AgentOS."""
    window(FIX, "PUBLIC")
    step = step_of(production_db)
    [own] = [
        step.description for way in builtin_workflows() for step in way.steps
        if step.description.startswith("Check paths, secrets")
    ]  # fmt: skip
    step.description = f"{own}\nObjective: {FIX}"
    production_db.commit()
    same = _job(production_db, step, f"{own}\nObjective: {FIX}")
    assert not stays_here(production_db, step.id) and not stays_here(production_db, same)
    added = _job(production_db, step, f"{own}\nThe password of Jane Doe")
    assert stays_here(production_db, added)
    assert stays_here(production_db, same), "one part is private, so its neighbours are, too"
    production_db.delete(production_db.get(Task, added))
    production_db.commit()
    # A sentence that merely stands in the step was judged by nobody, and is judged now.
    step.description = f"Rotate the secrets of the shop.\nObjective: {FIX}"
    production_db.commit()
    assert stays_here(production_db, step.id)


def _job(db: Session, above: Task, words: str) -> str:
    job = Task(
        project_id=above.project_id, parent_task_id=above.id, name="Look", description=words,
        role_required="general_inference_worker", status="READY",
    )  # fmt: skip
    db.add(job)
    db.commit()
    return job.id
