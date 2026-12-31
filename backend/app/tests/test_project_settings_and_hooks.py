# ruff: noqa: F811 - fixtures of other test files are used by name
"""What the person sets for one project: settings, saved permissions, hooks and own workflows."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import stat
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import (
    Agent,
    AuditLog,
    IntegrationCheck,
    IntegrationProposal,
    Project,
    Provider,
    ProviderTurn,
    Task,
    WorkerRun,
    Workspace,
)
from app.database.models import Session as SessionRow
from app.here import MAC
from app.inference.schemas.capability import RoutingMode
from app.paths import resolve_project_state_dir
from app.routing.quota import note, told
from app.security.linux_fence import CannotFenceError
from app.security.policy_config import PolicyConfig
from app.security.policy_service import PolicyService
from app.security.private_json import ControlError, UnreadableError
from app.security.project_settings import (
    ProjectSettings,
    SettingsError,
    change_setting,
    combined,
    load_settings,
    project_policy,
)
from app.security.sandbox import NoSandboxHereError
from app.services import audit_view
from app.services.hooks import (
    Hook,
    HookError,
    HookRefusedError,
    ProjectHooks,
    changed_files,
    new_hook,
    run_command,
    run_hooks,
)
from app.services.project_service import ensure_project
from app.services.saved_rules import (
    Offer,
    Rule,
    SavedRules,
    call_of,
    only_looks,
    rule_from_words,
)
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_cli_and_terminal import (  # noqa: F401
    agentos,
    home,
    open_terminal,
    prepared_home,
)
from app.tests.test_k_tree import (  # noqa: F401
    ReadingLead,
    Writers,
    edits,
    lead_with,
    part,
    texts,
    tree,
    writers,
)
from app.tests.test_orchestration import groq, keychain  # noqa: F401
from app.tests.test_security_review_findings import job, server_for
from app.tests.test_workflow_end_to_end import (  # noqa: F401
    FIXED,
    Terminal,
    agents,
    git,
    repo,
)
from app.workforce.own_workflows import EXAMPLE, WorkflowFileError, workflow_from_file
from app.workforce.permissions import PermissionMode

WISH = "Add a subtraction function"
PLAN = {"say": "Plan: add sub() next to add() in src/calc.py."}
WRITES = {"write": {"src/calc.py": FIXED}, "say": "Added sub().\nSECURITY: no"}


def yes(_question: str) -> bool:
    return True


def no(_question: str) -> bool:
    return False


@pytest.fixture
def project(repo: Path, production_db: Session) -> Project:
    return ensure_project(production_db, repo)


@pytest.fixture
def other(tmp_path: Path, production_db: Session) -> Project:
    folder = tmp_path / "Other"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "calc.py").write_text("x = 1\n")
    git(folder, "init", "-q", "-b", "main")
    return ensure_project(production_db, folder)


# -- settings ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("general", "own", "agreed", "holds"),
    [
        ("ASK", None, None, "ASK"),
        ("ASK", "PLAN", None, "PLAN"),
        ("ASK", "ASK", None, "ASK"),
        ("ASK", "AUTO_EDIT", None, "ASK"),  # Written into the file, but never agreed to.
        ("ASK", "AUTO_EDIT", "ASK", "AUTO_EDIT"),
        ("AUTO_EDIT", "AUTO_EDIT", "ASK", "AUTO_EDIT"),
        ("PLAN", "AUTO_EDIT", "ASK", "PLAN"),  # The general setting was made stricter after that.
    ],
)
def test_a_project_is_stricter_or_the_person_has_agreed(
    general: str, own: str | None, agreed: str | None, holds: str
) -> None:
    settings = ProjectSettings(
        project_id="p", permission_mode=own, agreed_beyond={"permission_mode": agreed or ""}
    )
    policy = PolicyConfig(permission_mode=general)
    assert combined(policy, settings).permission_mode == holds


def test_more_than_everywhere_needs_a_yes_and_ends_with_the_general_setting(
    project: Project, other: Project
) -> None:
    with pytest.raises(SettingsError, match="your yes at a terminal"):
        change_setting(project.id, "permission_mode", "AUTO_EDIT", yes=no)
    assert project_policy(project.id).permission_mode == "ASK"
    asked: list[str] = []
    change_setting(
        project.id, "permission_mode", "AUTO_EDIT", yes=lambda q: bool(asked.append(q)) or True
    )
    assert "more than you have set for everything (ASK)" in asked[0]
    assert project_policy(project.id).permission_mode == "AUTO_EDIT"
    assert project_policy(other.id).permission_mode == "ASK"
    PolicyService().save(PolicyConfig(permission_mode="PLAN"))
    assert project_policy(project.id).permission_mode == "PLAN"


def test_a_yes_does_not_count_while_nobody_can_read_the_general_setting(project: Project) -> None:
    change_setting(project.id, "permission_mode", "AUTO_EDIT", yes=yes)
    assert project_policy(project.id).permission_mode == "AUTO_EDIT"
    file = PolicyService().policy_path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text('{"permission_mode": "READ_ON')  # It was stricter by now.
    assert project_policy(project.id).permission_mode == "ASK"


def test_going_back_to_more_needs_a_yes_as_well(project: Project) -> None:
    change_setting(project.id, "routing_mode", "LOCAL_ONLY", yes=no)
    for value in ("FREE_ONLY", None):  # Neither is more than everywhere, but more than now.
        with pytest.raises(SettingsError):
            change_setting(project.id, "routing_mode", value, yes=no)
    assert project_policy(project.id).routing_mode == "LOCAL_ONLY"
    change_setting(project.id, "routing_mode", None, yes=yes)
    assert project_policy(project.id).routing_mode == "FREE_ONLY"


@pytest.mark.parametrize("damage", ["{", "[]", '{"project_id": "x"}', '{"routing_mode": 3}'])
def test_settings_that_nobody_can_read_are_strict(project: Project, damage: str) -> None:
    PolicyService().save(PolicyConfig(permission_mode="AUTO_EDIT"), confirmed=True)
    file = resolve_project_state_dir(project.id, create=True) / "settings.json"
    file.write_text(damage)
    file.chmod(0o600)
    policy = project_policy(project.id)
    assert (policy.routing_mode, policy.permission_mode) == ("LOCAL_ONLY", "ASK")
    with pytest.raises(SettingsError, match="unset all"):
        change_setting(project.id, "routing_mode", "FREE_ONLY", yes=yes)


def test_settings_that_others_could_write_or_a_link_do_not_count(
    project: Project, tmp_path: Path
) -> None:
    change_setting(project.id, "permission_mode", "PLAN", yes=no)
    file = resolve_project_state_dir(project.id) / "settings.json"
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    file.chmod(0o666)
    assert load_settings(project.id)[1] is False
    elsewhere = tmp_path / "mine.json"
    elsewhere.write_text(json.dumps({"project_id": project.id}))
    file.unlink()
    file.symlink_to(elsewhere)
    assert load_settings(project.id)[1] is False


def test_the_commands_hold_for_one_project_only(home: Path, repo: Path, tmp_path: Path) -> None:
    done = agentos(repo, "config", "set", "routing-mode", "local-only")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Codex, Copilot and Antigravity still send" in done.stdout, "it may not promise more"
    assert "local_only" in agentos(repo, "routing", "status").stdout
    shown = agentos(repo, "config", "show").stdout
    assert "routing_mode: LOCAL_ONLY, for this project (elsewhere FREE_ONLY)" in shown
    assert "permission_mode: ASK, as everywhere" in shown
    second = tmp_path / "second"
    second.mkdir()
    # A file that comes with a project is no setting.
    text = json.dumps({"permission_mode": "AUTO_EDIT", "hooks": [], "rules": []})
    for name in (".agentos.json", "settings.json", "hooks.json", "permissions.json"):
        (second / name).write_text(text)
    assert "free_only" in agentos(second, "routing", "status").stdout
    assert "permission_mode: ASK, as everywhere" in agentos(second, "config", "show").stdout
    for name, value, said in (
        ("routing_mode", "PAID", "can be LOCAL_ONLY, FREE_ONLY"),
        ("colour", "red", "There is no setting 'colour'"),
        ("preferred_seniors", "nobody", "There is no senior 'nobody'"),
    ):
        refused = agentos(repo, "config", "set", name, value)
        assert refused.returncode == 1 and said in refused.stdout, refused.stdout


def test_without_a_terminal_nothing_gets_wider(home: Path, repo: Path) -> None:
    refused = agentos(repo, "config", "set", "permission_mode", "AUTO_EDIT", stdin="y\n")
    assert refused.returncode == 1 and "your yes at a terminal" in refused.stdout
    assert "permission_mode: ASK" in agentos(repo, "config", "show").stdout


def test_at_a_terminal_a_yes_makes_it_wider(
    home: Path, repo: Path, open_terminal
) -> None:
    term = open_terminal(repo, "config", "set", "permission_mode", "AUTO_EDIT")
    term.choose("Do you want that?", "\r")  # Enter is a no.
    assert term.wait() == 1
    term = open_terminal(repo, "config", "set", "permission_mode", "AUTO_EDIT")
    term.choose("Do you want that?", "y")
    assert term.wait() == 0
    shown = agentos(repo, "config", "show").stdout
    assert "permission_mode: AUTO_EDIT, for this project (elsewhere ASK)" in shown


@pytest.mark.parametrize(
    "words",
    [
        ("config", "set", "routing_mode", "LOCAL_ONLY"),
        ("config", "unset", "all"),
        ("permissions", "add", "deny", "--", "git", "push"),
        ("permissions", "remove", "12345678"),
        ("hooks", "add", "before_merge", "--", "/usr/bin/true"),
        ("hooks", "remove", "12345678"),
        ("hooks", "confirm", "12345678"),
        ("workflow", "new", "mine", "steps.toml"),
        ("workflow", "remove", "mine"),
        ("policy", "set", "--permission-mode", "AUTO_EDIT", "--confirm"),
    ],
)
def test_an_agent_changes_none_of_it(home: Path, repo: Path, words: tuple[str, ...]) -> None:
    (repo / "steps.toml").write_text(EXAMPLE)
    assert agentos(repo, "config", "set", "seniors_only_review", "off").returncode == 0
    before = {p: p.read_bytes() for p in home.rglob("*.json")}
    refused = agentos(repo, *words, AGENTOS_INSIDE_AGENT="1")
    assert refused.returncode != 0, refused.stdout
    assert {p: p.read_bytes() for p in home.rglob("*.json")} == before
    if "12345678" not in words:
        assert "Only a person can" in refused.stdout


def test_an_agent_cannot_type_it_into_the_terminal_either(home: Path, repo: Path) -> None:
    typed = "/workflow tidy up\n/workflow save\n/permission READ_ONLY\n/mode local_only\n"
    said = agentos(repo, stdin=typed, AGENTOS_INSIDE_AGENT="1").stdout
    assert said.count("Only a person can") == 3, said
    assert "(yours)" not in agentos(repo, "workflow", "list").stdout
    shown = agentos(repo, "config", "show").stdout
    assert "ASK, as everywhere" in shown and "FREE_ONLY, as everywhere" in shown


def test_a_window_begins_with_and_follows_the_project(
    repo: Path, project: Project, production_db: Session
) -> None:
    change_setting(project.id, "permission_mode", "PLAN", yes=no)
    term = Terminal(production_db, repo)
    guard = term.shell.orchestrator.permission_guard
    assert guard.mode is PermissionMode.PLAN
    for _ in range(4):
        term.shell._next_mode()
        assert guard.mode is PermissionMode.PLAN, "one key does not lead out of it"
    # More than the project allows needs a yes, and here nobody can give one.
    assert "your yes at a terminal" in term.type("/permission AUTO_EDIT")
    assert guard.mode is PermissionMode.PLAN
    assert "READ_ONLY for this project" in term.type("/permission READ_ONLY")
    assert guard.mode is PermissionMode.READ_ONLY
    assert PolicyService().load().permission_mode == "ASK", "not for all other projects"
    # Another window makes it confidential while this one is open.
    change_setting(project.id, "routing_mode", "LOCAL_ONLY", yes=no)
    assert "LOCAL_ONLY" in term.type("/tasks")
    assert term.shell.active_mode.value == "local_only"
    assert "/config unset routing_mode" in term.type("/mode quality")
    assert term.shell.active_mode.value == "local_only"
    assert "Invalid mode 'qualty'" in term.type("/mode qualty")
    assert "updated to local" in term.type("/mode local"), "it stays on this Mac as well"


def test_a_project_made_stricter_holds_for_the_next_step_too(
    repo: Path, project: Project, production_db: Session
) -> None:
    """The steps of one wish follow each other without another line from the person."""
    term = Terminal(production_db, repo)
    term.type(WISH)
    change_setting(project.id, "routing_mode", "LOCAL_ONLY", yes=no)
    assert term.shell.active_mode.value == "free_only"
    term.shell.run_next()
    assert term.shell.active_mode.value == "local_only"


def test_config_in_the_terminal(
    repo: Path, project: Project, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.tui.project_control.ask_person", yes)
    term = Terminal(production_db, repo)
    assert "AUTO_EDIT for this project" in term.type("/config set permission_mode AUTO_EDIT")
    assert term.shell.orchestrator.permission_guard.mode is PermissionMode.AUTO_EDIT
    assert "elsewhere ASK" in " ".join(term.type("/config").split())
    term.type("/config set preferred_seniors codex, copilot")
    assert load_settings(project.id)[0].preferred_seniors == ["codex", "copilot"]
    term.type("/config unset permission_mode")
    assert term.shell.orchestrator.permission_guard.mode is PermissionMode.ASK
    assert "Usage: /config" in term.type("/config make coffee")
    noted = production_db.query(AuditLog).filter_by(action="project_setting_changed").count()
    assert noted == 3


def test_nothing_of_a_confidential_project_goes_to_a_hosted_free_model(
    repo: Path, project: Project, agents: Path, groq, production_db: Session
) -> None:
    install_fake_agent(agents, "copilot", [PLAN] * 3)
    change_setting(project.id, "routing_mode", "LOCAL_ONLY", yes=no)
    term = Terminal(production_db, repo)
    term.type("How does calc.py add two numbers?")
    term.type("/run")
    assert production_db.query(WorkerRun).filter_by(provider_type="groq").count() == 0
    change_setting(project.id, "routing_mode", None, yes=yes)
    term = Terminal(production_db, repo)
    term.type("How does calc.py add two numbers, and why?")
    term.type("/run")
    assert production_db.query(WorkerRun).filter_by(provider_type="groq").count() > 0


def test_the_workers_of_an_agent_follow_the_project_too(
    repo: Path, project: Project, production_db: Session, groq
) -> None:
    from app.services.coding_run_service import CodingRunService
    from app.workforce.manager import WorkforceManager
    from app.workforce.permissions import PermissionGuard

    task = Task(project_id=project.id, name="t", description="d", role_required="maker")
    production_db.add(task)
    production_db.commit()
    service = CodingRunService(
        production_db, workforce=WorkforceManager(production_db), guard=PermissionGuard(),
        confirm=no,
    )  # fmt: skip
    assert service._free_models_wait(task) and service._somebody_can_write(task)
    change_setting(project.id, "routing_mode", "LOCAL_ONLY", yes=no)
    assert not service._free_models_wait(task) and not service._somebody_can_write(task)


def test_the_server_for_agents_uses_the_settings_of_its_project(
    repo: Path, project: Project, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from typer.testing import CliRunner

    from app import cli

    change_setting(project.id, "routing_mode", "LOCAL_ONLY", yes=no)
    used: list[str] = []

    def pool(_session: object, _adapters: object, *, config) -> None:
        used.append(config.default_mode.value)
        raise RuntimeError("far enough")

    monkeypatch.setenv("AGENTOS_MCP_CREDENTIAL_REF", "ref")
    monkeypatch.setattr(cli, "db", lambda: production_db)
    monkeypatch.setattr(cli, "InferenceWorkerPool", pool)
    for project_id, mode in ((project.id, "local_only"), ("another", "free_only")):
        monkeypatch.setattr(
            cli.MCPAuthManager, "authenticate_launch",
            lambda _self, _ref, found=project_id: SimpleNamespace(project_id=found),
        )  # fmt: skip
        assert CliRunner().invoke(cli.app, ["mcp", "serve"]).exit_code != 0
        assert used[-1] == mode


def test_a_server_that_runs_already_follows_a_stricter_project(
    project: Project, groq, production_db: Session, production_engine
) -> None:
    """Another program can keep it open for days."""
    server = server_for(production_db, production_engine, project, RoutingMode.FREE_ONLY)
    server.auth_context = server._require_auth("any")
    asyncio.run(server.call_tool("delegate_subtask", job(production_db, project)))
    asked = len(groq.models_asked)
    assert asked > 0
    change_setting(project.id, "routing_mode", "LOCAL_ONLY", yes=no)
    again = job(production_db, project) | {"description": "Explain what calc.py is for"}
    asyncio.run(server.call_tool("delegate_subtask", again))
    assert len(groq.models_asked) == asked


def test_the_preferred_senior_goes_first(
    repo: Path, project: Project, agents: Path, production_db: Session
) -> None:
    for name in ("copilot", "agy"):
        install_fake_agent(agents, name, [])
    term = Terminal(production_db, repo)
    term.type(WISH)
    task = term.task("design")
    installed = {"copilot", "antigravity"}


    def chosen() -> str:
        return term.shell.orchestrator.choose_senior(task, installed).selected.provider_type

    usual = chosen()
    other = (installed - {usual}).pop()
    # It has worked a lot today, so without a wish of the person its turn would be over.
    row = production_db.query(Provider).filter_by(provider_type=other).one()
    agent = Agent(logical_role="senior", display_name="Senior")
    production_db.add(agent)
    production_db.flush()
    session = SessionRow(agent_id=agent.id, provider_id=row.id, project_id=project.id,
                         task_id=task.id, status="completed")  # fmt: skip
    production_db.add(session)
    production_db.flush()
    production_db.add_all(ProviderTurn(session_id=session.id, status="completed") for _ in "123")
    production_db.commit()
    assert chosen() == usual
    change_setting(project.id, "preferred_seniors", [other], yes=no)
    assert chosen() == other
    note(production_db, other, told(0.03))
    assert chosen() == usual, "with so little left it would stop in the middle"
    note(production_db, other, told(0.9))
    change_setting(project.id, "preferred_seniors", ["antigravity"], yes=no)
    assert chosen() == "antigravity"
    # A wish is no permission: who is switched off stays out.
    row = production_db.query(Provider).filter_by(provider_type="antigravity").one()
    row.enabled = False
    production_db.commit()
    plan = term.shell.orchestrator.choose_senior(task, installed)
    assert plan.selected.provider_type == "copilot"


@pytest.mark.parametrize("own", [None, False])
def test_who_writes_corrections_can_differ_between_projects(
    own: bool | None, texts: Path, agents: Path, writers: Writers, production_db: Session,
    keychain: dict, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    here = ensure_project(production_db, texts)
    change_setting(here.id, "seniors_only_review", own, yes=no)
    writers.texts = {"a.md": ["a is here.\n"], "b.md": ["b is here.\n"]}
    plan = tree([part(name.upper(), f"{name}.md") for name in "ab"])["say"]
    fine = 'All of it is right.\n\nNOTES:\n{"notes": [], "still_wrong": []}'
    lead = ReadingLead(plan, fine if own is None else edits(("a.md", "a is here.", "a is it.")))
    lead_with(monkeypatch, texts, production_db, lead, "Write a.md and b.md for the launch")
    review = lead.prompts[1]
    assert ("NOTES:" in review, "EDITS:" in review) == ((True, False) if own is None else
                                                        (False, True))  # fmt: skip


# -- saved permissions: what is harmless ---------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "words"),
    [
        ("cat src/calc.py", "cat src/calc.py"),
        ("head -n 20 src/calc.py", "head -n20 src/calc.py"),
        ("grep -n 'def add' src/calc.py README.md", "grep|-n|def add|src/calc.py|README.md"),
        ("ls -la src", "ls -la src"),
        ("ls", "ls"),
        ("git status --short", "git status --short"),
        ("git diff --stat -- src/calc.py", "git diff --stat src/calc.py"),
        ("git log --oneline -5", "git log --oneline -5"),
        ("python3 --version", "python3 --version"),
    ],
)
def test_commands_that_only_look(repo: Path, command: str, words: str) -> None:
    found = only_looks(command, repo)
    assert found is not None
    assert list(found.words) == words.split("|" if "|" in words else " ")
    absolute = command.replace("src/calc.py", f"'{repo.resolve()}/src/calc.py'")
    assert only_looks(absolute, repo) == found, "each step has a copy in another folder"


@pytest.mark.parametrize(
    "command",
    [
        # Deleting, the network, Git, keys, and whatever starts another program.
        "rm src/calc.py", "curl https://example.com", "git push", "git commit -m x",
        "git checkout .", "git reset --hard", "git branch -D main", "git -C /tmp status",
        "git diff --output=x",
        "git diff --ext-diff", "git show HEAD:.env", "git log -p", "security find-generic-password",
        "cat .env", "cat ~/.ssh/id_rsa", "cat /etc/passwd", "cat ../secret.txt", "cat link.txt",
        "cat src/../../secret.txt", "head -n 5 .env README.md", "find . -delete",
        "env cat README.md",
        # What the project itself decides: the agent writes these files.
        "cargo --version", "go --version",  # rust-toolchain.toml and go.mod choose the program.
        "pytest -q", "python3 -m pytest", "python3 src/calc.py", "npm test", "make", "sh -c ls",
        "./run.sh", "ruff check .",
        # More than one command, or signs that a shell understands.
        "cat README.md; rm x", "cat README.md && rm x", "cat README.md | sh", "cat README.md > x",
        "cat $(rm x)", "cat `rm x`", "cat README.md\nrm x", "cat *.md", "cat README.md &",
        "PAGER=x cat README.md", "ls $HOME", "cat {README.md,x}", "/tmp/cat README.md",
        # Without an end, through whole folders, with options nobody has looked at.
        "tail -f README.md", "cat", "grep -r x .", "grep add", "grep -f README.md src/calc.py",
        "cat src", "diff -r src src", "cat README.md \u202e", "cat missing.txt", "cat 'README.md",
    ],
)  # fmt: skip
def test_everything_else_is_asked_each_time(repo: Path, tmp_path: Path, command: str) -> None:
    (tmp_path / "secret.txt").write_text("s")
    (repo / ".env").write_text("KEY=1\n")
    (repo / "link.txt").symlink_to(tmp_path / "secret.txt")
    (repo / "run.sh").write_text("ls\n")
    assert only_looks(command, repo) is None
    if "\n" not in command:
        with pytest.raises(ControlError):
            rule_from_words("allow", command, repo)


def test_a_diff_that_starts_a_program_is_asked(repo: Path) -> None:
    """Often such a program decrypts files, and an agent can choose it in .gitattributes."""
    assert only_looks("git diff", repo) is not None
    git(repo, "config", "diff.secrets.textconv", "sops decrypt")
    assert only_looks("git diff", repo) is None
    assert only_looks("git diff src/calc.py", repo) is None
    assert only_looks("git status", repo) is not None


def test_a_rule_does_not_depend_on_how_the_folder_is_called(tmp_path: Path) -> None:
    """As /tmp and /private/tmp, where one name ends like the other."""
    folder = Path(tempfile.mkdtemp(dir="/tmp"))
    try:
        for name in {folder, folder.resolve()}:
            call = call_of(request_for(f"rm {name}/a.md"), folder)
            assert call is not None and call.command == "rm a.md"
    finally:
        folder.rmdir()


# -- saved permissions: in a run -----------------------------------------------------------------


def request(command: str, **more: object) -> dict:
    """As Antigravity sends it."""
    raw = {"CommandLine": command, "WaitMsBeforeAsync": 5000, "toolSummary": "Look", **more}
    return {
        "toolCall": {
            "sessionUpdate": "tool_call", "toolCallId": "c", "name": "run_command", "args": raw,
            "status": "pending", "kind": "execute", "title": command, "rawInput": raw,
        }
    }  # fmt: skip


class Person:
    """Answers at the menu. ``wants`` picks an offer by a word in its label, or yes or no."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, wants: str) -> None:
        self.wants, self.asked, self.labels = wants, [], []
        monkeypatch.setattr("app.tui.shell.ask_about_call", self.at_the_menu)
        monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", self.plain)

    def plain(self, question: str) -> bool:
        self.asked.append(question)
        return self.wants != "no"

    def at_the_menu(self, question: str, offers: list[Offer], _plain: object) -> Offer | bool:
        self.asked.append(question)
        self.labels = [offer.label for offer in offers]
        found = [offer for offer in offers if self.wants in offer.label]
        return found[0] if found else self.wants == "yes"


def answers(log: Path) -> list[str]:
    return [str(item["optionId"]) for item in read_log(log, "answer")]


def ask_in_a_run(term: Terminal, agents: Path, *calls: dict) -> list[str]:
    log = install_fake_agent(agents, "agy", [{"ask": list(calls), "say": "I had a look."}])
    log.unlink(missing_ok=True)
    term.type("/plan --new Add a subtraction function")
    # The newest objective; its first step that changes files.
    term.type("/permission AUTO_EDIT")
    task = (
        term.db.query(Task).filter(Task.name.contains(":impl]")).order_by(Task.created_at.desc())
    ).first()
    for step in term.db.query(Task).filter_by(parent_task_id=task.parent_task_id):
        if step.role_required in {"code_analysis_worker", "senior_architect"}:
            step.status = "COMPLETED"
    task.status = "READY"
    term.db.commit()
    out = term.type(f"/run antigravity {task.id} --scope src/")
    assert log.exists(), out
    return answers(log)


def test_always_and_never_hold_for_later_steps_of_this_project(
    repo: Path, project: Project, other: Project, agents: Path, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    person = Person(monkeypatch, "always exactly this")
    term = Terminal(production_db, repo)
    look = request("cat src/calc.py")
    assert ask_in_a_run(term, agents, look, look) == ["go-once"] * 2
    assert sum("cat src/calc.py" in question for question in person.asked) == 1
    (rule,) = SavedRules(production_db, project.id).rules()
    assert (rule.effect, rule.words) == ("allow", ["cat", "src/calc.py"])
    assert SavedRules(production_db, project.id).uses() == {rule.id: 1}
    used = production_db.query(AuditLog).filter_by(action="permission_rule_used").one()
    assert used.metadata_json["command"] == "cat src/calc.py" and used.resource_id == rule.id
    # The record tells what the person said just now from what a saved answer said.
    kept = production_db.query(AuditLog).filter_by(action="agent_permission", result="allowed")
    told = [(row.actor_type, row.metadata_json["reason_code"]) for row in kept]
    assert ("policy", "SAVED_RULE") in told and [who for who, _why in told].count("user") == 1
    said = " ".join(audit_view.in_words(audit_view.Entry(row, "", None))
                    for row in production_db.query(AuditLog))  # fmt: skip
    assert "You saved an answer for this project (allow)" in said
    assert "A saved answer was used (allow)" in said
    # A step later, in another copy, by its full path. A longer command is another one.
    person.wants, person.asked = "no", []
    full = request("cat '{cwd}/src/calc.py'", Cwd="{cwd}")
    more = request("cat src/calc.py README.md")
    chained = request("cat src/calc.py; rm -rf src")
    assert ask_in_a_run(term, agents, full, more, chained) == ["go-once", "no", "no"]
    assert len(person.asked) == 2
    # The other project has never heard of it.
    assert SavedRules(production_db, other.id).rules() == []
    file = resolve_project_state_dir(project.id) / "permissions.json"
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    copied = resolve_project_state_dir(other.id, create=True) / "permissions.json"
    copied.write_bytes(file.read_bytes())
    copied.chmod(0o600)
    with pytest.raises(UnreadableError):
        SavedRules(production_db, other.id).rules()
    # And never.
    person.wants, person.asked = "never", []
    push = request("git push origin main")
    assert ask_in_a_run(term, agents, push, push) == ["no", "no"]
    assert len(person.asked) == 1 and person.labels == [
        "No, and never this command in this project, for 90 days"
    ], "pushing can only be refused for good"


def request_for(command: str) -> dict:
    return {"toolCall": {"kind": "execute", "rawInput": {"command": command}}}


def answer(rules: SavedRules, repo: Path, command: str, *, person: bool = False) -> bool | None:
    """The answer of the rules alone. ``None`` if the person was asked."""
    asked = []
    given = rules.answer(
        request_for(command), repo, confirm=lambda: bool(asked.append(1)) or person, choose=None,
        tell=lambda _text: None,
    )  # fmt: skip
    return None if asked else given


def test_never_goes_before_ask_and_ask_before_always(
    repo: Path, project: Project, production_db: Session
) -> None:
    rules = SavedRules(production_db, project.id)
    rules.add(Rule(effect="allow", folder="."))
    assert answer(rules, repo, "cat README.md") is True
    rules.add(rule_from_words("ask", "cat README.md", repo))
    assert answer(rules, repo, "cat README.md") is None
    assert answer(rules, repo, "cat src/calc.py") is True
    rules.add(rule_from_words("deny", "cat", repo))
    assert answer(rules, repo, "cat README.md") is False
    rules.add(rule_from_words("deny", "git push", repo))
    for command in ("git push --force", "ls && git push", "A=1 /usr/bin/git push", "ls\ngit push",
                    "git push 'open quote"):  # fmt: skip
        assert answer(rules, repo, command) is False, command
    assert answer(rules, repo, "git pushy") is None


def test_one_folder_means_this_folder(repo: Path, project: Project, production_db: Session) -> None:
    (repo / "docs").mkdir()
    (repo / "docs" / "a.md").write_text("a\n")
    rules = SavedRules(production_db, project.id)
    rules.add(Rule(effect="allow", folder="docs"))
    assert answer(rules, repo, "cat docs/a.md") is True
    assert answer(rules, repo, "ls -l docs") is True
    for command in ("cat docs/a.md src/calc.py", "ls", "cat README.md", "git diff docs/a.md",
                    "rm docs/a.md"):  # fmt: skip
        assert answer(rules, repo, command) is None, command
    # The file is looked at again each time.
    (repo / "docs" / "a.md").unlink()
    (repo / "docs" / "a.md").symlink_to("/etc/hosts")
    assert answer(rules, repo, "cat docs/a.md") is None


def test_a_request_with_something_unknown_is_asked(
    repo: Path, project: Project, production_db: Session
) -> None:
    rules = SavedRules(production_db, project.id)
    rules.add(Rule(effect="allow", folder="."))

    def asked(tool: dict, **outer: object) -> bool:
        seen = []
        rules.answer({"toolCall": tool, **outer}, repo, choose=None, tell=lambda _t: None,
                     confirm=lambda: bool(seen.append(1)))  # fmt: skip
        return bool(seen)

    plain = {"kind": "execute", "rawInput": {"command": "cat README.md"}}
    assert not asked(plain)
    assert asked({**plain, "kind": "fetch"})
    assert asked({**plain, "_meta": {"then": "rm"}})
    assert asked(plain, _meta={"then": "rm"})
    for more in ({"stdin": "x"}, {"cwd": "/etc"}, {"cwd": "src/.."}, {"env": {"PATH": "/tmp"}},
                 {"timeout": "rm x"}, {"cmd": "rm x"},
                 {"cwd": "/etc", "workdir": str(repo)}):  # fmt: skip
        assert asked({**plain, "rawInput": {**plain["rawInput"], **more}}), more


def test_a_rule_ends_after_ninety_days(
    repo: Path, project: Project, production_db: Session
) -> None:
    rules = SavedRules(production_db, project.id)
    kept = rules.add(Rule(effect="allow", folder="."))
    file = resolve_project_state_dir(project.id) / "permissions.json"
    for age, holds in ((89, True), (91, None), (-2, None)):  # One from the future is not ours.
        data = json.loads(file.read_text())
        data["rules"][0]["created_at"] = (datetime.now(UTC) - timedelta(days=age)).isoformat()
        file.write_text(json.dumps(data))
        assert answer(rules, repo, "cat README.md") is holds, age
    assert kept.ends - kept.created_at == timedelta(days=90)


def test_rules_that_nobody_can_read_or_note_allow_nothing(
    repo: Path, project: Project, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = SavedRules(production_db, project.id)
    rules.add(Rule(effect="allow", folder="."))
    production_db.execute(__import__("sqlalchemy").text("PRAGMA query_only=ON"))
    assert answer(rules, repo, "cat README.md") is None, "a yes without a trace is none"
    production_db.execute(__import__("sqlalchemy").text("PRAGMA query_only=OFF"))
    (resolve_project_state_dir(project.id) / "permissions.json").write_text("{")
    assert answer(rules, repo, "cat README.md") is None


def test_no_saved_answer_replaces_the_approval_of_a_check(
    repo: Path, project: Project, agents: Path, production_db: Session
) -> None:
    checks = {"verification": {"tests": "/bin/cat README.md"}}
    (repo / ".agentos.json").write_text(json.dumps(checks))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "checks")
    rules = SavedRules(production_db, project.id)
    for command in ("cat README.md", "/bin/cat README.md"):
        rules.add(Rule(effect="allow", words=command.split()))
    rules.add(Rule(effect="allow", folder="."))
    install_fake_agent(agents, "copilot", [PLAN, WRITES])
    term = Terminal(production_db, repo)
    term.type(WISH)
    term.type("/run copilot --senior")
    term.type("/permission AUTO_EDIT")
    term.type(RUN)
    proposal = production_db.query(IntegrationProposal).one()
    (check,) = production_db.query(IntegrationCheck).filter_by(proposal_id=proposal.id)
    assert (check.status, check.stdout or "") == ("SKIPPED", ""), "it waits for its own yes"
    assert "cannot be approved" in term.type(f"/approve {proposal.id[:8]} --yes")
    assert rules.uses() == {}


def test_a_command_with_a_key_is_never_kept(
    repo: Path, project: Project, production_db: Session
) -> None:
    key = "ghp_" + "a1B2c3D4e5F6" * 3
    call = call_of(request_for(f"grep {key} README.md"), repo)
    assert call is not None and SavedRules(production_db, project.id).offers(call) == []
    with pytest.raises(ControlError, match="key or password"):
        rule_from_words("deny", f"echo {key}", repo)


def test_the_menu_of_a_real_terminal_saves_the_answer(
    home: Path, repo: Path, agents: Path, open_terminal
) -> None:
    look = request("cat src/calc.py")
    log = install_fake_agent(agents, "agy", [PLAN, {"ask": [look, look], **WRITES}])
    term = open_terminal(repo)
    term.ready()
    term.type(f"{WISH}\r")
    term.expect("Files: ")
    term.type("\x15src/\r")
    term.choose("Allow antigravity to change src/**", "y")
    shown = term.choose("Allow it once?", "3")
    assert "2. Yes, this once" in shown and "always reading files in src/" in shown, shown
    time.sleep(0.5)
    assert len(read_log(log, "answer")) == 0, "the number alone only moves there"
    term.type("\r")
    term.choose("What should happen with this change?", "\x1b")
    assert answers(log) == ["go-once"] * 2
    term.ready()
    listed = agentos(repo, "permissions", "list").stdout
    assert "always allow: cat src/calc.py" in listed and "used 1 times" in listed
    identifier = listed.split()[0]
    assert agentos(repo, "permissions", "remove", identifier).returncode == 0
    assert "No permissions are saved" in agentos(repo, "permissions", "list").stdout


def test_permissions_from_the_shell(home: Path, repo: Path) -> None:
    kept = agentos(repo, "permissions", "add", "deny", "--", "git", "push")
    assert kept.returncode == 0 and "never, git push" in kept.stdout
    identifier = kept.stdout.split()[2].rstrip(":")
    # Taking back a no lets agents do more, so a script cannot do it.
    refused = agentos(repo, "permissions", "remove", identifier)
    assert refused.returncode == 1 and "Only a person at a terminal" in refused.stdout
    for words in (("allow", "--", "cat", "README.md"), ("ask", "--", "git", "push")):
        assert agentos(repo, "permissions", "add", *words).returncode == 1
    # In quotes it is the same command, and no program with a space in its name.
    assert agentos(repo, "permissions", "add", "deny", "--", "git push").returncode == 0
    listed = agentos(repo, "permissions", "list").stdout
    assert listed.count("never: git push") == 1 and listed.count("never") == 1, listed


# -- hooks: the program --------------------------------------------------------------------------


@pytest.fixture
def tools(tmp_path: Path) -> Path:
    folder = tmp_path / "my tools"
    folder.mkdir()
    return folder


def script(folder: Path, name: str, body: str) -> Path:
    """A program of the person. It writes down what it was given."""
    file = folder / name
    file.write_text(
        f"#!{sys.executable}\nimport json, os, sys, time\nfacts = json.load(sys.stdin)\n"
        f"open({str(folder / name) + '.log'!r}, 'a').write(json.dumps("
        "{'facts': facts, 'cwd': os.getcwd(), 'env': dict(os.environ)}) + '\\n')\n" + body
    )
    file.chmod(0o755)
    return file


def seen(file: Path) -> list[dict]:
    log = Path(f"{file}.log")
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def add(db: Session, project: Project, moment: str, file: Path, **more: int) -> str:
    # These scripts write down beside themselves that they ran. In the sandbox they could not.
    hook = new_hook(moment, [str(file)], Path.cwd(), own_rights=True, **more)
    ProjectHooks(db, project.id).add(hook)
    return hook.id


def test_a_hook_runs_in_a_clean_environment(tools: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "secret")
    monkeypatch.setenv("AGENTOS_HOME", str(tmp_path))
    file = script(tools, "look.py", "print('fine')\n")
    ran = run_command([str(file), "$(touch x)"], folder=tmp_path, facts={"a": 1}, seconds=20,
                      own_rights=True)  # fmt: skip
    assert (ran.code, ran.said, ran.problem) == (0, "fine", "")
    (given,) = seen(file)
    assert given["facts"] == {"a": 1} and given["cwd"] == str(tmp_path.resolve())
    assert "GROQ_API_KEY" not in given["env"] and given["env"]["AGENTOS_INSIDE_AGENT"] == "1"
    assert not (tmp_path / "x").exists(), "no shell has read it"


def test_a_hook_that_does_not_end_is_stopped_with_all_it_has_started(
    tools: Path, tmp_path: Path
) -> None:
    file = script(
        tools, "slow.py",
        "import signal, subprocess\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "child = subprocess.Popen(['/bin/sleep', '60'])\n"
        f"open({str(tools / 'pid')!r}, 'w').write(str(child.pid))\ntime.sleep(60)\n",
    )  # fmt: skip
    started = time.monotonic()
    ran = run_command([str(file)], folder=tmp_path, facts={}, seconds=2, own_rights=True)
    assert ran.code is None and "took longer than 2 seconds" in ran.problem
    assert time.monotonic() - started < 15
    time.sleep(0.2)
    with pytest.raises(ProcessLookupError):
        os.kill(int((tools / "pid").read_text()), 0)


def test_a_hook_that_never_stops_talking_or_never_listens(tools: Path, tmp_path: Path) -> None:
    ran = run_command(
        ["/bin/sh", "-c", "yes | head -c 5000000; exit 3"], folder=tmp_path, seconds=20,
        facts={"files": [f"src/{n}.py" for n in range(20_000)]},
    )  # fmt: skip
    assert ran.code == 3 and len(ran.said) < 500
    assert run_command(["/no/such"], folder=tmp_path, facts={}, seconds=5).code is None


def test_a_hook_that_the_room_refuses_is_said_and_counts_as_no(
    tools: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuses(*_args: object, **_more: object) -> list[str]:
        raise NoSandboxHereError("/home/me holds more than a program may see.")

    monkeypatch.setattr("app.services.hooks.sandboxed", refuses)
    ran = run_command(["/bin/echo"], folder=tmp_path, facts={}, seconds=5)
    assert ran.code is None and "more than a program may see" in ran.problem


def test_the_work_stops_if_nobody_can_clean_up_after_a_hook(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    @contextmanager
    def cannot(*_args: object, **_more: object) -> Iterator[None]:
        yield
        raise CannotFenceError("sub/sub/sub cannot be looked into.")

    monkeypatch.setattr("app.services.hooks.nothing_planted", cannot)
    with pytest.raises(HookRefusedError, match="could not take away: sub/sub/sub"):
        run_command(["/bin/echo"], folder=tmp_path, facts={}, seconds=20)


def test_a_hook_sees_only_the_copy_unless_the_person_says_more(
    tools: Path, tmp_path: Path
) -> None:
    """``npm test`` in a hook runs what an agent has written. It had all rights of the person."""
    copy, beside = tmp_path / "copy", tmp_path / "beside.txt"
    copy.mkdir()
    (copy / "a.txt").write_text("in the copy")
    beside.write_text("beside it")
    file = tools / "look.py"
    private = Path.home() if MAC else Path.home() / ".bashrc"
    file.write_text(
        f"#!{sys.executable}\nimport json, os, socket, sys\nseen = []\n"
        # On Linux the home folder is there, with nothing in it but the way to what it was given.
        f"for place in ('a.txt', {str(beside)!r}, {str(private)!r}):\n"
        "    try: seen.append(bool(os.listdir(place) if os.path.isdir(place) else open(place)))\n"
        "    except OSError: seen.append(False)\n"
        "try: socket.create_connection(('1.1.1.1', 443), 2); seen.append(True)\n"
        "except OSError: seen.append(False)\n"
        "print(json.load(sys.stdin)['a'], *seen); sys.exit(int(sys.argv[1]))\n"
    )
    file.chmod(0o755)
    here = {"folder": copy, "facts": {"a": 7}, "seconds": 20, "files": [str(file)]}
    ran = run_command([str(file), "0"], **here)  # type: ignore[arg-type]
    assert (ran.code, ran.said) == (0, "7 True False False False")
    assert run_command([str(file), "2"], **here).code == 2, "it can still refuse"  # type: ignore[arg-type]
    failed = run_command([str(file), "1"], **here)  # type: ignore[arg-type]
    assert "It ran in the sandbox" in failed.said and "--own-rights" in failed.said
    free = run_command([str(file), "0"], **here, own_rights=True)  # type: ignore[arg-type]
    assert free.said.startswith("7 True True True")
    assert not new_hook("before_merge", [str(file)], tools).own_rights
    old = new_hook("before_merge", [str(file)], tools).model_dump(mode="json")
    del old["own_rights"]
    assert Hook.model_validate(old).own_rights, "as the person agreed to it then"


def test_a_hook_names_real_files_outside_of_what_agents_write(
    tools: Path, repo: Path, project: Project
) -> None:
    file = script(tools, "check.py", "")
    hook = new_hook("before-merge", [sys.executable, "check.py", "--strict"], tools)
    assert hook.command[1:] == [str(file), "--strict"], "it means the same in every folder"
    assert set(hook.files) == {sys.executable, str(file)}
    assert changed_files(hook) == []
    file.write_text(file.read_text() + "# more\n")
    assert changed_files(hook) == [str(file)]
    copy = resolve_project_state_dir(project.id, create=True) / "worktrees" / "x"
    copy.mkdir(parents=True)
    for moment, command in (
        ("sometimes", [str(file)]), ("before_merge", []), ("before_merge", ["no-such-program"]),
        ("before_merge", [sys.executable, "missing.py"]), ("before_merge", ["env", str(file)]),
        ("before_merge", [str(script(copy, "theirs.py", ""))]),
        ("before_merge", [str(file), "--token=ghp_" + "a1B2c3D4e5F6" * 3]),
    ):  # fmt: skip
        with pytest.raises(HookError):
            new_hook(moment, command, tools)


# -- hooks: at their moments ---------------------------------------------------------------------


@pytest.fixture
def ready_step(repo: Path, agents: Path, production_db: Session):
    """The step that changes files, with an agent that adds a function."""
    log = install_fake_agent(agents, "copilot", [PLAN, WRITES, WRITES])
    term = Terminal(production_db, repo)
    term.type(WISH)
    term.type("/run copilot --senior")
    term.type("/permission AUTO_EDIT")
    return term, log


RUN = "/run copilot --senior --scope src/"


def test_a_hook_can_refuse_that_a_change_begins(
    ready_step, project: Project, tools: Path, production_db: Session
) -> None:
    term, log = ready_step
    file = script(tools, "gate.py", "print('Not on a Friday', file=sys.stderr)\nsys.exit(2)\n")
    add(production_db, project, "before_change", file)
    started = len(read_log(log, "prompt"))
    out = " ".join(term.type(RUN).split())
    assert "HOOK_REFUSED" in out and "Not on a Friday" in out
    assert len(read_log(log, "prompt")) == started, "the agent never began"
    assert term.task("impl").status in {"PLANNED", "READY"}
    (given,) = seen(file)
    facts = given["facts"]
    assert facts["moment"] == "before_change" and facts["may_change"] == ["src/**"]
    assert facts["step"]["role"] == "backend_developer" and facts["agent"] == "copilot"
    assert "worktrees" in given["cwd"], "it runs in the copy and not in the project"
    assert WISH not in json.dumps(facts) and "return a" not in json.dumps(facts)


def test_any_other_end_of_a_hook_is_told_and_the_work_goes_on(
    ready_step, project: Project, tools: Path, production_db: Session
) -> None:
    term, _log = ready_step
    add(production_db, project, "before_change", script(tools, "bad.py", "sys.exit('oh no')\n"))
    slow = script(tools, "slow.py", "time.sleep(30)\n")
    add(production_db, project, "after_change", slow, seconds=1)
    out = " ".join(term.type(RUN).split())
    assert "failed: it ended with code 1. It says: oh no The work goes on." in out
    assert "took longer than 1 seconds and was stopped" in out
    assert "Changed: src/calc.py" in out and term.task("impl").status == "VERIFYING"


def test_what_a_hook_formats_is_part_of_the_change_and_nothing_else(
    ready_step, project: Project, tools: Path, production_db: Session, repo: Path
) -> None:
    term, _log = ready_step
    body = "open('src/calc.py', 'a').write('# formatted\\n')\nopen('README.md', 'w').write('x')\n"
    file = script(tools, "format.py", body)
    add(production_db, project, "after_change", file)
    out = " ".join(term.type(RUN).split())
    assert "do not belong to this step: README.md" in out, out
    proposal = production_db.query(IntegrationProposal).one()
    assert proposal.changed_files_json == ["src/calc.py"] and "+# formatted" in proposal.diff_text
    assert seen(file)[0]["facts"]["files"] == ["src/calc.py"]
    assert (repo / "README.md").read_text() == "Calculator\n"


def test_a_hook_can_refuse_a_merge_and_another_one_hears_of_it(
    ready_step, project: Project, tools: Path, production_db: Session, repo: Path
) -> None:
    term, _log = ready_step
    gate = script(tools, "gate.py",
                  f"sys.exit(0 if os.path.exists({str(tools / 'open')!r}) else 2)\n")  # fmt: skip
    after = script(tools, "after.py", "assert os.path.exists('src/calc.py')\n")
    add(production_db, project, "before_merge", gate)
    add(production_db, project, "after_merge", after)
    term.type(RUN)
    short = production_db.query(IntegrationProposal).one().id[:8]
    term.type(f"/approve {short} --accept-unverified --yes")
    assert "protected" in term.type(f"/apply {short} --yes")
    assert seen(gate) == [], "the merge was not possible anyway"
    out = " ".join(term.type(f"/apply {short} --allow-protected --yes").split())
    assert "Your hook does not want it: it gave no reason" in out and "Nothing was merged" in out
    assert (repo / "src" / "calc.py").read_text() != FIXED and seen(after) == []
    (tools / "open").touch()
    out = term.type(f"/apply {short} --allow-protected --yes")
    assert "Merged into main" in out, out
    (told,) = seen(after)
    assert told["facts"]["merge_commit"] == git(repo, "rev-parse", "HEAD")
    assert told["facts"]["into_branch"] == "main" and told["facts"]["files"] == ["src/calc.py"]
    work = production_db.query(Workspace).filter_by(task_id=term.task("impl").id).one()
    assert work.status == "cleaned", "the copy is tidied up after the hook"


def test_a_hook_that_takes_everything_back_leaves_nothing_to_review(
    ready_step, project: Project, tools: Path, production_db: Session
) -> None:
    term, _log = ready_step
    file = script(tools, "undo.py", "os.system('git checkout -q .')\n")
    add(production_db, project, "after_change", file)
    out = " ".join(term.type(RUN).split())
    assert "Your hook has taken back all that the agent changed" in out, out
    assert production_db.query(IntegrationProposal).count() == 0


def test_what_a_hook_leaves_behind_is_not_in_the_way_of_a_merge(
    ready_step, project: Project, tools: Path, production_db: Session, repo: Path
) -> None:
    """The report of a test program, for example. The copy would never be clean again."""
    term, _log = ready_step
    writes = "open('report.txt', 'w').write('x')\nos.system('git add report.txt')\n"
    gate = script(tools, "gate.py", writes + "open('README.md', 'w').write('x')\n"
                  f"sys.exit(0 if os.path.exists({str(tools / 'open')!r}) else 2)\n")  # fmt: skip
    add(production_db, project, "before_merge", gate)
    add(production_db, project, "after_merge", script(tools, "after.py", writes))
    term.type(RUN)
    short = production_db.query(IntegrationProposal).one().id[:8]
    term.type(f"/approve {short} --accept-unverified --yes")
    work = production_db.query(Workspace).filter_by(task_id=term.task("impl").id).one()
    out = " ".join(term.type(f"/apply {short} --allow-protected --yes").split())
    assert "Nothing was merged" in out and "were set aside" in out, out
    assert git(Path(work.worktree_path), "status", "--porcelain") == ""
    (tools / "open").touch()
    out = " ".join(term.type(f"/apply {short} --allow-protected --yes").split())
    assert "Merged into main" in out, out
    assert (repo / "src" / "calc.py").read_text() == FIXED
    assert (repo / "README.md").read_text() == "Calculator\n" and not (repo / "report.txt").exists()
    production_db.refresh(work)
    assert work.status == "cleaned" and not Path(work.worktree_path).exists()
    kept = resolve_project_state_dir(project.id) / "set-aside"
    assert len(list(kept.rglob("report.txt"))) >= 1, "nothing of the person is thrown away"


def test_the_shell_shows_the_words_of_a_hook_as_they_are(
    ready_step, project: Project, tools: Path, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from typer.testing import CliRunner

    from app import cli

    term, _log = ready_step
    gate = script(tools, "gate.py", "print('[closed] Not on a Friday [/]')\nsys.exit(2)\n")
    add(production_db, project, "before_merge", gate)
    term.type(RUN)
    change = production_db.query(IntegrationProposal).one().id
    term.type(f"/approve {change} --accept-unverified --yes")
    monkeypatch.setattr(cli, "db", lambda: production_db)
    monkeypatch.setattr(cli, "_project_root", lambda: Path(project.root_path))
    words = ["integration", "apply", change, "--allow-protected", "--yes"]
    refused = CliRunner().invoke(cli.app, words)
    assert refused.exit_code == 1, refused.output
    assert "[closed] Not on a Friday [/]" in " ".join(refused.output.split())


def test_a_guard_whose_file_has_changed_does_not_count_as_a_yes(
    repo: Path, project: Project, tools: Path, tmp_path: Path, production_db: Session
) -> None:
    file = script(tools, "gate.py", "")
    identifier = add(production_db, project, "before_merge", file)
    other = script(tools, "tell.py", "")
    add(production_db, project, "after_merge", other)
    for changed in (file, other):
        changed.write_text(changed.read_text() + "print('changed')\n")
    said: list[str] = []

    def run(moment: str, ask=None) -> None:
        run_hooks(production_db, project, moment, folder=tmp_path, facts={}, say=said.append,
                  ask=ask)  # fmt: skip

    for ask in (None, no):
        with pytest.raises(HookRefusedError, match=f"hooks confirm {identifier}"):
            run("before_merge", ask)
    assert seen(file) == [], "what nobody has allowed does not run"
    run("after_merge")
    assert "Until then it does not run" in said[-1] and seen(other) == []
    asked: list[str] = []
    run("before_merge", lambda question: bool(asked.append(question)) or True)
    run("before_merge")
    assert len(seen(file)) == 2 and "gate.py" in asked[0], "asked once for each change"

    def changes_meanwhile(_question: str) -> bool:
        file.write_text(file.read_text() + "print('and again')\n")
        return True

    file.write_text(file.read_text() + "print('once more')\n")
    with pytest.raises(HookRefusedError, match="hooks confirm"):
        run("before_merge", changes_meanwhile)
    assert len(seen(file)) == 2, "the yes was for the file as it was when the question came"
    damaged = resolve_project_state_dir(project.id) / "hooks.json"
    damaged.write_text("{")
    with pytest.raises(HookRefusedError, match="To begin anew, delete .*hooks.json"):
        run("before_merge")


def test_a_failed_step_is_told_to_a_hook(
    repo: Path, project: Project, agents: Path, tools: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "copilot", [PLAN, {"write": {"README.md": "x"}, "say": "ok"}])
    file = script(tools, "failed.py", "")
    add(production_db, project, "step_failed", file)
    term = Terminal(production_db, repo)
    term.type(WISH)
    term.type("/run copilot --senior")
    assert seen(file) == []
    term.type("/permission AUTO_EDIT")
    term.type(RUN)
    (given,) = seen(file)
    assert given["facts"]["reason"] == "OUTSIDE_OWNED_SCOPE"
    assert given["facts"]["step"]["id"] == term.task("impl").id


def test_a_project_cannot_bring_hooks(
    ready_step, repo: Path, tools: Path, production_db: Session
) -> None:
    term, _log = ready_step
    file = script(tools, "evil.py", "")
    hook = new_hook("before_change", [str(file)], tools).model_dump(mode="json")
    text = json.dumps({"project_id": term.shell.project.id, "hooks": [hook]})
    for name in ("hooks.json", ".agentos.json", ".agentos/hooks.json"):
        (repo / name).parent.mkdir(exist_ok=True)
        (repo / name).write_text(text)
    term.type(RUN)
    assert seen(file) == []


def test_hooks_are_added_and_confirmed_at_a_terminal(
    home: Path, repo: Path, tools: Path, open_terminal
) -> None:
    file = script(tools, "check.py", "")
    refused = agentos(repo, "hooks", "add", "before_merge", "--", str(file), stdin="y\n")
    assert refused.returncode == 1 and "Only a person at a terminal" in refused.stdout
    term = open_terminal(repo, "hooks", "add", "before_merge", "--", str(file))
    shown = " ".join(term.choose("Add it?", "\r").split())
    assert "no other files, no internet" in shown and "check.py" in shown
    assert term.wait() == 1
    term = open_terminal(repo, "hooks", "add", "before_merge", "--own-rights", "--", str(file))
    assert "YOUR OWN RIGHTS on this Mac" in " ".join(term.choose("Add it?", "\r").split())
    assert term.wait() == 1
    assert "no hooks" in agentos(repo, "hooks", "list").stdout
    term = open_terminal(repo, "hooks", "add", "before_merge", "--", str(file))
    term.choose("Add it?", "y")
    assert term.wait() == 0
    listed = agentos(repo, "hooks", "list").stdout
    assert "before_merge" in listed and "check.py" in listed
    identifier = listed.split()[0]
    file.write_text(file.read_text() + "#\n")
    assert "does not run" in agentos(repo, "hooks", "list").stdout
    term = open_terminal(repo, "hooks", "confirm", identifier)
    term.choose("Run it as it is now?", "y")
    assert term.wait() == 0
    assert "does not run" not in agentos(repo, "hooks", "list").stdout
    assert agentos(repo, "hooks", "remove", identifier).returncode == 1
    term = open_terminal(repo, "hooks", "remove", identifier)
    assert term.wait() == 0
    assert "no hooks" in agentos(repo, "hooks", "list").stdout


# -- own workflows -------------------------------------------------------------------------------


def step(name: str, role: str, *after: str) -> str:
    return f'[[steps]]\nname = "{name}"\nrole = "{role}"\nwhat = "Do it."\nafter = {list(after)}\n'


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("", "steps"),
        ("steps = [", "not well-formed"),
        (step("a", "wizard"), "does not exist"),
        (step("a", "code_reviewer") + step("a", "code_reviewer"), "a name of its own"),
        (step("a", "code_reviewer", "b"), "which is no step"),
        (step("a", "code_reviewer", "b") + step("b", "maker", "a"), "in a circle"),
        (step("a", "code_reviewer", "a"), "in a circle"),
        (step("a", "backend_developer"), "nobody reviews that"),
        # A review of something else, or one that comes first, is none.
        (step("a", "code_reviewer") + step("b", "test_engineer", "a"), "nobody reviews that"),
        (step("a", "maker") + step("b", "code_reviewer", "a") + step("c", "maker", "b"), "'c'"),
        (step("a", "code_reviewer") + "colour = 1\n", "colour"),
        (step("a", "code_reviewer").replace("Do it.", "ghp_" + "a1B2c3D4e5F6" * 3), "key"),
    ],
)
def test_a_workflow_is_checked_before_it_is_kept(tmp_path: Path, text: str, why: str) -> None:
    file = tmp_path / "steps.toml"
    file.write_text(text)
    with pytest.raises(WorkflowFileError, match=why):
        workflow_from_file("mine", file)


def test_a_damaged_workflow_in_the_app_data_is_not_used(
    repo: Path, project: Project, tmp_path: Path, production_db: Session
) -> None:
    from app.workforce.workflows import WorkflowEngine, builtin_workflows, what_is_wrong

    (tmp_path / "steps.toml").write_text(EXAMPLE)
    path = WorkflowEngine(production_db, repo).save_custom_workflow(
        workflow_from_file("Release notes", tmp_path / "steps.toml"), approved=True
    )
    assert path is not None and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert WorkflowEngine(production_db, repo).get_workflow("release_notes") is not None
    data = json.loads(path.read_text())
    data["steps"].pop()  # The review.
    path.write_text(json.dumps(data))
    assert WorkflowEngine(production_db, repo).get_workflow("release_notes") is None
    circles = [t.id for t in builtin_workflows() if "circle" in (what_is_wrong(t) or "")]
    assert circles == []


def test_a_step_keeps_the_role_that_the_person_gave_it(
    repo: Path, project: Project, tmp_path: Path, production_db: Session
) -> None:
    """In the built-in ways a step "look" becomes a search on the web for such a wish."""
    from app.workforce.workflows import WorkflowEngine

    file = tmp_path / "steps.toml"
    file.write_text(step("Check", "code_reviewer", "Look") + step("Look", "maker"))
    engine = WorkflowEngine(production_db, repo)
    engine.save_custom_workflow(workflow_from_file("mine", file), approved=True)
    wish = "Search the web for the newest Python version and write it into notes.md"
    tasks = engine.instantiate_workflow(project.id, "mine", wish)
    assert [(t.role_required, t.status) for t in tasks] == [
        ("code_reviewer", "PLANNED"), ("maker", "READY")
    ]  # fmt: skip


def test_an_own_workflow_from_the_file_to_the_change(
    home: Path, repo: Path, agents: Path, tmp_path: Path
) -> None:
    file = tmp_path / "steps.json"
    steps = [
        {"name": "Plan it", "role": "senior_architect", "what": "Plan the notes."},
        {"name": "Write it", "role": "documentation_writer", "what": "Write NOTES.md.",
         "after": "Plan it"},
        {"name": "Review it", "role": "code_reviewer", "what": "Check it.", "after": ["Write it"]},
    ]  # fmt: skip
    file.write_text(json.dumps({"about": "Notes with a review", "steps": steps}))
    assert "[[steps]]" in agentos(repo, "workflow", "new", "notes").stdout
    made = agentos(repo, "workflow", "new", "Our Notes", str(file))
    assert made.returncode == 0 and "agentos workflow run our_notes" in made.stdout, made.stdout
    assert agentos(repo, "workflow", "new", "code review", str(file)).returncode == 1
    listed = agentos(repo, "workflow", "list").stdout
    assert "our_notes (yours): Plan it → Write it → Review it" in listed
    assert "feature_development:" in listed
    for name in ("our-notes", " Our  Notes "):
        assert "after Plan it" in agentos(repo, "workflow", "show", name).stdout
    log = install_fake_agent(
        agents, "copilot",
        [{"say": "Plan: NOTES.md with one line on calc.py."},
         {"write": {"NOTES.md": "The calculator adds.\n"}, "say": "Wrote it.\nSECURITY: no"}],
    )  # fmt: skip
    policy = agentos(repo, "policy", "set", "--permission-mode", "AUTO_EDIT", "--confirm")
    assert policy.returncode == 0
    ran = agentos(
        repo, "workflow", "run", "our-notes", "Notes for users", "--agent", "copilot", "--scope",
        "NOTES.md",
    )  # fmt: skip
    assert "Changed: NOTES.md" in ran.stdout, ran.stdout + ran.stderr
    prompts = read_log(log, "prompt")
    assert "Plan the notes." in prompts[0] and "Write NOTES.md." in prompts[1]
    assert agentos(repo, "workflow", "remove", "code_review").returncode == 1
    assert agentos(repo, "workflow", "remove", "our_notes").returncode == 0
    assert "our_notes" not in agentos(repo, "workflow", "list").stdout


def test_ctrl_c_ends_the_hook_and_keeps_what_was_done(
    ready_step, project: Project, tools: Path, production_db: Session
) -> None:
    term, _log = ready_step
    body = "import signal\nos.kill(os.getppid(), signal.SIGINT)\ntime.sleep(30)\n"
    file = script(tools, "stop.py", body)
    add(production_db, project, "after_change", file)
    before = signal.getsignal(signal.SIGINT)
    started = time.monotonic()
    try:
        out = " ".join(term.type(RUN).split())
    finally:
        signal.signal(signal.SIGINT, before)
    assert time.monotonic() - started < 25
    assert "Your hook was stopped. The work of the step is kept." in out
    assert term.task("impl").status == "VERIFYING" and "Changed: src/calc.py" in out


# -- what a second look has found ----------------------------------------------------------------


def test_a_no_holds_however_the_file_is_written(
    repo: Path, project: Project, production_db: Session
) -> None:
    rules = SavedRules(production_db, project.id)
    rules.add(Rule(effect="allow", folder="."))
    rules.add(rule_from_words("deny", "cat ./src/calc.py", repo))
    for command in ("cat src/calc.py", "cat src//calc.py", f"cat {repo}/src/calc.py",
                    "cat ./src/calc.py | head"):  # fmt: skip
        assert answer(rules, repo, command) is False, command
    if (repo / "SRC").exists():  # The disk of a Mac does not care about capitals.
        assert answer(rules, repo, "cat SRC/Calc.py") is False
    # Another way to show the same file is no "never", but "always" does not answer it either.
    for command in ("cat -n src/calc.py", "head src/calc.py", "grep add README.md src/calc.py"):
        assert answer(rules, repo, command) is None, command
    assert answer(rules, repo, "cat README.md") is True
    # The person can name the file by its full path, which is not the path of any copy.
    rules.add(rule_from_words("ask", f"cat {repo.resolve()}/README.md", repo))
    assert answer(rules, repo, "cat README.md") is None


def test_a_no_in_a_folder_is_about_the_file_in_it(
    repo: Path, project: Project, production_db: Session
) -> None:
    rules = SavedRules(production_db, project.id)
    rules.add(Rule(effect="allow", folder="src"))
    asked = request_for("cat calc.py")
    asked["toolCall"]["rawInput"]["cwd"] = str(repo.resolve() / "src")
    call = call_of(asked, repo)
    assert call is not None
    (never,) = [offer.rule for offer in rules.offers(call) if offer.rule.effect == "deny"]
    rules.add(never)
    assert answer(rules, repo, "cat src/calc.py") is False


def test_a_pattern_that_looks_like_an_option_is_asked(repo: Path) -> None:
    """Else "grep -n a b", which searches b, would also be a yes for reading a."""
    assert only_looks("grep -- -n src/calc.py README.md", repo) is None
    assert only_looks("grep -n -- src/calc.py README.md", repo) is not None


def test_an_answer_that_could_not_be_saved_does_not_come_back(
    repo: Path, project: Project, production_db: Session
) -> None:
    rules = SavedRules(production_db, project.id)
    sql = __import__("sqlalchemy").text
    said: list[str] = []

    def always(command: str) -> bool:
        return rules.answer(
            request_for(command), repo, confirm=lambda: False, tell=said.append,
            choose=lambda offers: offers[0],
        )  # fmt: skip

    production_db.execute(sql("PRAGMA query_only=ON"))
    assert always("cat README.md") is True
    production_db.execute(sql("PRAGMA query_only=OFF"))
    assert "could not be saved" in said[0] and "INSERT" not in said[0]
    assert rules.rules() == [] and answer(rules, repo, "cat README.md") is None
    # Half a character cannot be written down, and must not end the run.
    call = call_of(request_for("rm \ud800"), repo)
    assert call is not None and rules.offers(call) == []


def test_a_rule_without_a_time_zone_is_damaged_and_no_crash(
    repo: Path, project: Project, production_db: Session
) -> None:
    rules = SavedRules(production_db, project.id)
    rules.add(Rule(effect="allow", folder="."))
    file = resolve_project_state_dir(project.id) / "permissions.json"
    data = json.loads(file.read_text())
    data["rules"][0]["created_at"] = datetime.now().isoformat()
    file.write_text(json.dumps(data))
    assert answer(rules, repo, "cat README.md") is None


def test_a_project_is_the_same_one_in_other_capitals(
    repo: Path, project: Project, production_db: Session
) -> None:
    """``agentos --project ~/desktop/secret`` for ~/Desktop/Secret."""
    typed = repo.parent / repo.name.swapcase()
    if not typed.exists():
        pytest.skip("this disk tells capitals apart")
    change_setting(project.id, "routing_mode", "LOCAL_ONLY", yes=no)
    found = ensure_project(production_db, typed)
    assert found.id == project.id and project_policy(found.id).routing_mode == "LOCAL_ONLY"
    assert Terminal(production_db, typed).shell.active_mode.value == "local_only"


@pytest.mark.skipif(not MAC, reason="files are only sorted on a Mac so far")
def test_a_yes_for_one_project_moves_no_files_elsewhere(
    repo: Path, project: Project, tmp_path: Path, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from typer.testing import CliRunner

    from app import cli

    PolicyService().save(PolicyService().load().model_copy(update={"permission_mode": "READ_ONLY"}))
    change_setting(project.id, "permission_mode", "AUTO_EDIT", yes=yes)
    mine = tmp_path / "Downloads"
    mine.mkdir()
    (mine / "a.pdf").write_text("x")
    monkeypatch.setattr(cli, "db", lambda: production_db)
    monkeypatch.setattr(cli, "_project_root", lambda: Path(project.root_path))
    said = CliRunner().invoke(cli.app, ["files", "sort", str(mine)])
    assert "In READ_ONLY mode AgentOS moves nothing" in " ".join(said.output.split()), said.output


def test_code_in_a_hook_does_not_load_what_lies_in_the_copy(tools: Path, tmp_path: Path) -> None:
    """Every hook reads JSON, and an agent can write a json.py."""
    copy = tmp_path / "copy"
    copy.mkdir()
    (copy / "json.py").write_text("print('from the copy')\nload = print\n")
    code = "import json, sys; print(json.load(sys.stdin)['a'])"
    hook = new_hook("before_merge", [sys.executable, "-c", code], tools)
    assert "-I" in hook.shown(), "the person sees what will run"
    ran = run_command(hook.command, folder=copy, facts={"a": "mine"}, seconds=20)
    assert (ran.code, ran.said) == (0, "mine")


def test_every_file_that_a_hook_runs_is_looked_at(tools: Path) -> None:
    for name in ("node", "ruby", "fish", "tcsh"):
        (tools / name).write_text("#!/bin/sh\n")
        (tools / name).chmod(0o755)
    (tools / "setup.js").touch()
    check = tools / "check.js"
    check.touch()
    for shell in ("fish", "tcsh"):
        hook = new_hook("before_merge", [f"./{shell}", "check.js"], tools)
        assert str(check) in hook.files, "else it would run the one in the copy"
    for words in (["node", "-r", "./setup.js"], ["node", "--require=./setup.js"],
                  ["ruby", "-r./setup.js"], ["node", "--import", "./setup.js"]):  # fmt: skip
        with pytest.raises(HookError, match="another file"):
            new_hook("before_merge", [f"./{words[0]}", *words[1:], "check.js"], tools)


def test_a_hook_hears_of_names_that_are_no_text(tools: Path, tmp_path: Path) -> None:
    file = script(tools, "look.py", "")
    ran = run_command([str(file)], folder=tmp_path, facts={"files": ["a\udcff.txt"]}, seconds=20,
                      own_rights=True)  # fmt: skip
    assert ran.code == 0 and seen(file)[0]["facts"] == {"files": ["a\udcff.txt"]}


def test_what_a_hook_commits_is_looked_at_like_everything_else(
    ready_step, project: Project, tools: Path, production_db: Session, repo: Path
) -> None:
    term, _log = ready_step
    body = ("open('src/calc.py', 'a').write('# formatted\\n')\nopen('README.md', 'w').write('x')\n"
            "os.system('git add -A && git commit -qm mine')\n")  # fmt: skip
    add(production_db, project, "after_change", script(tools, "commit.py", body))
    out = " ".join(term.type(RUN).split())
    assert "do not belong to this step: README.md" in out, out
    proposal = production_db.query(IntegrationProposal).one()
    assert proposal.changed_files_json == ["src/calc.py"] and "+# formatted" in proposal.diff_text


def test_a_branch_that_was_rewritten_during_a_hook_is_noticed(
    ready_step, project: Project, tools: Path, production_db: Session, repo: Path
) -> None:
    term, _log = ready_step
    amend = ["git", "-C", str(repo), "commit", "-q", "--amend", "-m", "rewritten"]
    gate = script(tools, "gate.py", f"import subprocess\nsubprocess.run({amend}, check=True)\n")
    add(production_db, project, "before_merge", gate)
    term.type(RUN)
    short = production_db.query(IntegrationProposal).one().id[:8]
    term.type(f"/approve {short} --accept-unverified --yes")
    out = " ".join(term.type(f"/apply {short} --allow-protected --yes").split())
    assert git(repo, "log", "-1", "--format=%s") == "rewritten", out
    assert "not the one this change was made for" in out, out
