"""Taking a merged change back, and the checks of real projects: time limits and proposals."""

# ruff: noqa: F811 - fixtures of other test files are used by name
from __future__ import annotations

import json
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import (
    AuditLog,
    IntegrationApprovalHistory,
    IntegrationProposal,
    ProjectIssue,
    VerificationCommandApproval,
)
from app.memory.issues import FIXED as FIXED_ISSUE
from app.memory.issues import REOPENED, VERIFIED, report_issue
from app.services import known_checks
from app.services.correction import can_be_corrected, failed_check_output
from app.tests.fake_agent import install_fake_agent, let_checks_out, read_log
from app.tests.pty_terminal import PtyTerminal
from app.tests.test_cli_and_terminal import home, open_terminal, prepared_home  # noqa: F401
from app.tests.test_offline_gate6_second_look import finish, waiting_change
from app.tests.test_ordinary_projects import EDIT, last_proposal
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401
from app.workspaces.verification import (
    DEFAULT_TIMEOUT_SECONDS,
    MAX_TIMEOUT_SECONDS,
    VerificationCommand,
    VerificationRunner,
)

BEFORE = "def add(a, b):\n    return a + b\n"
UNDO = "--yes --allow-protected"
Opener = Callable[..., PtyTerminal]


def flat(text: str) -> str:
    return " ".join(text.split())


@pytest.fixture
def merged(repo: Path, agents: Path, production_db: Session) -> tuple[Terminal, str]:
    """A project with one change of AgentOS, merged into main."""
    term = waiting_change(repo, agents, production_db)
    short = last_proposal(production_db)
    finish(term, short)
    assert (repo / "src" / "calc.py").read_text() == FIXED
    return term, short


def state(repo: Path) -> tuple[str, str, str]:
    return (
        git(repo, "rev-parse", "HEAD"),
        git(repo, "status", "--porcelain"),
        (repo / "src" / "calc.py").read_text(),
    )


# -- undo ----------------------------------------------------------------------------------------


def test_a_merged_change_goes_back_and_comes_back(
    merged: tuple[Terminal, str], repo: Path, production_db: Session
) -> None:
    term, short = merged
    proposal = production_db.query(IntegrationProposal).one()
    merge, before = proposal.merge_commit, git(repo, "rev-parse", "HEAD")
    issue = report_issue(
        production_db, project_id=proposal.project_id, key="k", source="person", title="Wrong",
        task_id=proposal.task_id,
    )  # fmt: skip
    issue.state = VERIFIED
    production_db.commit()
    (repo / "README.md").write_text("an hour of my own work\n")  # Not saved, and another file.

    out = flat(term.type(f"/undo {short} {UNDO}"))
    assert "Taking it back would change this" in out and "return a - b" in out, out
    assert "Taken back in main" in out and f"/undo {short}" in out, out
    assert (repo / "src" / "calc.py").read_text() == BEFORE
    assert (repo / "README.md").read_text() == "an hour of my own work\n"
    assert git(repo, "status", "--porcelain") == "M README.md"
    first = git(repo, "rev-parse", "HEAD")
    assert git(repo, "rev-parse", "HEAD^") == before, "a new commit, and nothing is rewritten"
    assert f"This reverts commit {merge}" in git(repo, "log", "-1", "--format=%b")
    production_db.expire_all()
    assert proposal.status == "MERGED" and first[:12] in (proposal.error_message or "")
    assert production_db.get(ProjectIssue, issue.id).state == REOPENED
    row = production_db.query(IntegrationApprovalHistory).filter_by(action="taken_back").one()
    assert row.actor_type == "user" and row.metadata_json["commit"] == first

    out = flat(term.type(f"/undo {short} {UNDO}"))
    assert "This would bring it back" in out and "Brought back in main" in out, out
    assert (repo / "src" / "calc.py").read_text() == FIXED
    production_db.expire_all()
    assert proposal.error_message is None
    assert production_db.get(ProjectIssue, issue.id).state == FIXED_ISSUE

    # And once more. Each time is a commit of its own.
    assert "Taken back in main" in flat(term.type(f"/undo {short} {UNDO}"))
    assert (repo / "src" / "calc.py").read_text() == BEFORE
    assert git(repo, "rev-list", "--count", f"{before}..HEAD") == "3"
    assert production_db.query(AuditLog).filter_by(
        action="integration_proposal_taken_back", resource_id=proposal.id
    ).count() == 2  # fmt: skip


def test_nothing_happens_without_a_yes(merged: tuple[Terminal, str], repo: Path) -> None:
    term, short = merged
    before = state(repo)
    assert "Add --yes to undo it" in flat(term.type(f"/undo {short}"))
    out = flat(term.type(f"/undo {short} --yes"))
    assert "'main' is protected" in out and "--allow-protected" in out, out
    assert state(repo) == before


def test_an_agent_cannot_take_a_change_back(
    merged: tuple[Terminal, str], repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    term, short = merged
    before = state(repo)
    monkeypatch.setenv("AGENTOS_INSIDE_AGENT", "1")
    assert "Only a person can do this" in flat(term.type(f"/undo {short} {UNDO}"))
    assert state(repo) == before


@pytest.mark.parametrize("case", ["edited", "staged", "branch", "busy", "private"])
def test_a_project_that_is_not_ready_stays_as_it_is(
    case: str, merged: tuple[Terminal, str], repo: Path
) -> None:
    term, short = merged
    expected = {
        "edited": "changes in src/calc.py that are not saved",
        "staged": "marked files for your next commit: README.md",
        "branch": "git switch main",
        "busy": "Git is in the middle of something",
        "private": "",
    }[case]
    if case == "edited":
        (repo / "src" / "calc.py").write_text(FIXED + "# mine\n")
    elif case == "staged":
        (repo / "README.md").write_text("mine\n")
        git(repo, "add", "README.md")
    elif case == "branch":
        git(repo, "switch", "-qc", "other")
    elif case == "busy":
        (repo / ".git" / "CHERRY_PICK_HEAD").write_text(git(repo, "rev-parse", "HEAD") + "\n")
    else:
        # A file that only the person has, and that Git ignores, is no reason to refuse.
        (repo / ".git" / "info" / "exclude").write_text("private.txt\n")
        (repo / "private.txt").write_text("mine\n")
        assert "Taken back" in flat(term.type(f"/undo {short} {UNDO}"))
        assert (repo / "private.txt").read_text() == "mine\n"
        return
    before = state(repo)
    out = flat(term.type(f"/undo {short} {UNDO}"))
    assert expected in out, out
    assert state(repo) == before
    if case == "staged":
        assert git(repo, "diff", "--cached", "--name-only") == "README.md"


def test_an_ignored_file_is_not_replaced(
    repo: Path, agents: Path, production_db: Session
) -> None:
    """The change deleted a file. Since then the person keeps a private one under that name."""
    (repo / "src" / "keys.py").write_text("NAMES = ['a']\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "keys")
    install_fake_agent(agents, "copilot", [{"delete": ["src/keys.py"], **EDIT}])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    short = last_proposal(production_db)
    finish(term, short)
    assert not (repo / "src" / "keys.py").exists()
    (repo / ".git" / "info" / "exclude").write_text("src/keys.py\n")
    (repo / "src" / "keys.py").write_text("mine\n")
    before = state(repo)
    out = flat(term.type(f"/undo {short} {UNDO}"))
    assert "would be replaced: src/keys.py" in out, out
    assert state(repo) == before and (repo / "src" / "keys.py").read_text() == "mine\n"


def test_a_later_change_in_the_same_place_is_named(
    merged: tuple[Terminal, str], repo: Path, agents: Path, production_db: Session
) -> None:
    term, short = merged
    better = FIXED.replace("return a - b", "return a - b  # exact")
    install_fake_agent(agents, "copilot", [{"write": {"src/calc.py": better}}])
    term.type("/plan Repair the crash in the rounding of calc.py")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    second = next(
        row for row in production_db.query(IntegrationProposal) if not row.id.startswith(short)
    )
    finish(term, second.id[:8])
    before = state(repo)
    out = flat(term.type(f"/undo {short} {UNDO}"))
    assert "changed later in the same places of src/calc.py" in out, out
    assert second.id[:8] in out and "Take it back first" in out, out
    assert state(repo) == before and not (repo / ".git" / "REVERT_HEAD").exists()

    # That is the way: without a name it is the newest one, and then the first one fits.
    assert "Taken back" in flat(term.type(f"/undo {UNDO}"))
    assert (repo / "src" / "calc.py").read_text() == FIXED
    assert "Taken back" in flat(term.type(f"/undo {UNDO}"))
    assert (repo / "src" / "calc.py").read_text() == BEFORE
    assert "nothing can go back" in flat(term.type(f"/undo {UNDO}"))

    # The second one was built on the first one, so it cannot come back alone.
    out = flat(term.type(f"/undo {second.id[:8]} {UNDO}"))
    assert f"taken back after it: {short}. Bring it back first" in out, out
    for back in (short, second.id[:8]):
        assert "Brought back" in flat(term.type(f"/undo {back} {UNDO}"))
    assert (repo / "src" / "calc.py").read_text() == better


def test_a_change_that_was_not_merged_has_nothing_to_undo(
    repo: Path, agents: Path, production_db: Session
) -> None:
    term = waiting_change(repo, agents, production_db)
    short = last_proposal(production_db)
    assert "never merged" in flat(term.type(f"/undo {short} {UNDO}"))
    head = production_db.query(IntegrationProposal).one().head_commit
    git(repo, "merge", "-q", "--ff-only", head)
    term.type(f"/verify {short}")
    out = flat(term.type(f"/undo {short} {UNDO}"))
    assert "yourself" in out and "git revert <commit>" in out, out


def test_a_change_undone_by_hand_is_brought_back(
    merged: tuple[Terminal, str], repo: Path, production_db: Session
) -> None:
    term, short = merged
    merge = production_db.query(IntegrationProposal).one().merge_commit
    git(repo, "revert", "-m", "1", "--no-edit", merge)
    assert "Brought back" in flat(term.type(f"/undo {short} {UNDO}"))
    assert (repo / "src" / "calc.py").read_text() == FIXED


def test_a_change_undone_by_hand_three_times_is_brought_back(
    merged: tuple[Terminal, str], repo: Path, production_db: Session
) -> None:
    """Back, forth and back again, each time as Git proposes it: revert the last commit."""
    term, short = merged
    merge = production_db.query(IntegrationProposal).one().merge_commit
    git(repo, "revert", "-m", "1", "--no-edit", merge)
    for _again in range(2):
        git(repo, "revert", "--no-edit", "HEAD")
    assert (repo / "src" / "calc.py").read_text() == BEFORE
    out = flat(term.type(f"/undo {short} {UNDO}"))
    assert "Brought back" in out, out
    assert (repo / "src" / "calc.py").read_text() == FIXED


def test_git_that_fails_at_the_end_leaves_no_half_of_it(
    merged: tuple[Terminal, str], repo: Path
) -> None:
    """Git writes the files first and the commit last. A crash of Git leaves such a lock behind."""
    term, short = merged
    before = state(repo)
    lock = repo / ".git" / "refs" / "heads" / "main.lock"
    lock.touch()
    out = flat(term.type(f"/undo {short} {UNDO}"))
    assert "nothing was changed" in out and "main.lock" in out, out
    assert state(repo) == before
    lock.unlink()
    assert "Taken back in main" in flat(term.type(f"/undo {short} {UNDO}"))


def test_what_cannot_be_put_back_is_said(
    merged: tuple[Terminal, str], repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.workspaces.undo import ChangeUndo

    term, short = merged
    (repo / ".git" / "refs" / "heads" / "main.lock").touch()
    monkeypatch.setattr(ChangeUndo, "_put_back", lambda *_args: None)
    out = flat(term.type(f"/undo {short} {UNDO}"))
    assert "nothing was changed" not in out, out
    assert "git restore --staged --worktree -- src/calc.py" in out, out


def test_a_series_of_picks_is_not_interrupted(merged: tuple[Terminal, str], repo: Path) -> None:
    """After the first of two commits is done by hand, Git still has the second one to do."""
    term, short = merged
    git(repo, "switch", "-qc", "side", "HEAD~1")
    for text in ("one\n", "two\n"):
        (repo / "README.md").write_text(text)
        git(repo, "commit", "-qam", text)
    git(repo, "switch", "-q", "main")
    (repo / "README.md").write_text("three\n")
    git(repo, "commit", "-qam", "three")
    subprocess.run(["git", "cherry-pick", "side~1", "side"], cwd=repo, capture_output=True)
    (repo / "README.md").write_text("one and three\n")
    git(repo, "commit", "-qam", "one")
    assert not (repo / ".git" / "CHERRY_PICK_HEAD").exists()
    assert (repo / ".git" / "sequencer").exists()
    before = state(repo)
    assert "Git is in the middle of something" in flat(term.type(f"/undo {short} {UNDO}"))
    assert state(repo) == before


def test_short_references_in_the_settings_do_not_hide_it(
    merged: tuple[Terminal, str], repo: Path, production_db: Session
) -> None:
    term, short = merged
    git(repo, "config", "revert.reference", "true")
    term.type(f"/undo {short} {UNDO}")
    production_db.expire_all()
    note = production_db.query(IntegrationProposal).one().error_message
    assert (note or "").startswith("Taken back in 'main'"), git(repo, "log", "-1", "--format=%B")


def test_stopping_in_the_middle_leaves_no_half_of_it(
    merged: tuple[Terminal, str], repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.workspaces import undo

    term, short = merged
    before = state(repo)
    real = undo.run_git

    def stopped(cwd: Path, *args: str, **options):
        if args[0] == "revert" and "--abort" not in args:
            real(cwd, "revert", "--no-commit", "-m", "1", args[-1])
            raise KeyboardInterrupt
        return real(cwd, *args, **options)

    monkeypatch.setattr(undo, "run_git", stopped)
    with pytest.raises(KeyboardInterrupt):
        term.type(f"/undo {short} {UNDO}")
    assert state(repo) == before and not (repo / ".git" / "REVERT_HEAD").exists()


@pytest.mark.parametrize("case", ["", "edited meanwhile", "own copy"])
def test_ctrl_c_that_ends_git_between_two_files_leaves_no_half_of_it(
    case: str, repo: Path, agents: Path, production_db: Session, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The terminal sends Ctrl+C to Git as well, and Git keeps no note of a revert then."""
    from app.security.git import _argv, _environment_for
    from app.workspaces import undo

    put(repo, {"src/a.txt": "old\n", "src/gone.py": "A = 1\n", "src/z.txt": "old\n"})
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "more files")
    change = {"src/calc.py": FIXED, "src/a.txt": "new\n", "src/new.py": "B = 1\n",
              "src/z.txt": "new\n"}  # fmt: skip
    install_fake_agent(agents, "copilot", [{"write": change, "delete": ["src/gone.py"]}])
    term = Terminal(production_db, repo)
    term.type("Fix the crash in subtraction in calc.py")
    term.type("/permission AUTO_EDIT")
    term.type("/run copilot")
    term.type("/run copilot --scope src/")
    short = last_proposal(production_db)
    finish(term, short)
    # A filter such as that of Git LFS, which takes its time with the last file.
    slow, started = tmp_path / "slow.sh", tmp_path / "started"
    slow.write_text(f"#!/bin/sh\ncat\ntouch '{started}'\nsleep 5\n")
    slow.chmod(0o755)
    git(repo, "config", "filter.slow.smudge", f"'{slow}'")
    (repo / ".git" / "info" / "attributes").write_text("src/z.txt filter=slow\n")
    if case == "own copy":  # The change deleted it. The person has kept it for themselves.
        (repo / ".git" / "info" / "exclude").write_text("src/gone.py\n")
        (repo / "src" / "gone.py").write_text("A = 1\n")
    before = state(repo)
    real = undo.run_git

    def stopped(cwd: Path, *args: str, **options):
        if args[0] != "revert" or "--abort" in args:
            return real(cwd, *args, **options)
        at_work = subprocess.Popen(_argv(args), cwd=cwd, env=_environment_for(cwd))
        deadline = time.monotonic() + 10
        while not started.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        at_work.send_signal(signal.SIGINT)
        assert at_work.wait() != 0 and state(repo) != before, "it has to be in the middle"
        if case == "edited meanwhile":
            (repo / "src" / "a.txt").write_text("typed right now\n")
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(undo, "run_git", stopped)
        with pytest.raises(KeyboardInterrupt):
            term.type(f"/undo {short} {UNDO}")
    if case == "edited meanwhile":
        assert (repo / "src" / "a.txt").read_text() == "typed right now\n"
        assert git(repo, "status", "--porcelain") == "M src/a.txt"
        return
    assert state(repo) == before
    assert (repo / "src" / "gone.py").exists() is (case == "own copy")
    git(repo, "config", "--unset", "filter.slow.smudge")
    assert "Taken back in main" in flat(term.type(f"/undo {short} {UNDO}"))


def test_a_project_that_changed_since_the_preview_is_shown_again(
    merged: tuple[Terminal, str], repo: Path, production_db: Session
) -> None:
    from app.workspaces.undo import ChangeUndo, UndoError

    term, _short = merged
    proposal = production_db.query(IntegrationProposal).one()
    undo = ChangeUndo(production_db)
    plan = undo.plan(term.shell.project, proposal)
    (repo / "new.txt").write_text("x\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "meanwhile")
    before = state(repo)
    with pytest.raises(UndoError, match="has changed since this was shown"):
        undo.carry_out(term.shell.project, plan, actor="t", allow_protected=True)
    assert state(repo) == before


def test_a_person_at_the_terminal_undoes_from_the_shell(
    home: Path, repo: Path, agents: Path, open_terminal: Opener, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database.session import create_agentos_engine, create_session_factory

    engine = create_agentos_engine()
    session = create_session_factory(engine)()
    try:
        finish(waiting_change(repo, agents, session), last_proposal(session))
    finally:
        session.close()
        engine.dispose()
    question = "Take it back in main with a new commit?"
    for key, said, text in (
        ("n", "Nothing was changed.", FIXED),
        ("y", "Taken back in main", BEFORE),
    ):
        term = open_terminal(repo, "integration", "undo")
        shown = term.choose(question, key)
        assert "return a - b" in shown, "the person sees what would change"
        term.expect(said)
        assert term.wait() == (0 if key == "y" else 1)
        assert (repo / "src" / "calc.py").read_text() == text


@pytest.mark.parametrize(
    ("line", "meant"),
    [
        ("undo", True), ("Undo the last change.", True), ("take that back", True),
        ("Undo the discount for students in prices.md", False), ("undo button in app.js", False),
    ],
)  # fmt: skip
def test_plain_words_for_it(line: str, meant: bool) -> None:
    from app.tui.undo import wants_undo

    assert wants_undo(line) is meant


# -- time limits ---------------------------------------------------------------------------------


def settings(repo: Path, checks: dict, *, commit: bool = True) -> None:
    (repo / ".agentos.json").write_text(json.dumps({"verification": checks}))
    if commit:
        git(repo, "add", ".agentos.json")
        git(repo, "commit", "-qm", "checks")


@pytest.fixture
def allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    """A person who approves each command at the terminal."""
    from app.tests.test_stage0_2_verification_runner_security import _prompt_with_tty

    original = VerificationRunner.run_for_proposal

    def approved(self, proposal, **options):
        options["interactive_tty"] = False
        result = original(self, proposal, **options)
        pending = self.db.query(VerificationCommandApproval).filter_by(status="PENDING").all()
        for approval in pending:
            self.approval_service.grant_approval(
                approval_id=approval.id,
                approved_by="person",
                confirmation=_prompt_with_tty(approval, answer="y"),
                actor_type="human_cli",
            )
        return original(self, proposal, **options) if pending else result

    monkeypatch.setattr(VerificationRunner, "run_for_proposal", approved)


def test_a_limit_is_taken_as_it_is_written(repo: Path, production_db: Session) -> None:
    assert (DEFAULT_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS) == (300, 1800)
    settings(
        repo,
        {
            "lint": "true",
            "tests": {"command": "true", "timeout_seconds": 1500},
            "build": {"command": "true", "timeout_seconds": 3600},
        },
    )
    lint, tests, build = VerificationRunner(production_db).discover_commands(repo)
    assert (lint.timeout_seconds, tests.timeout_seconds) == (300, 1500)
    assert (tests.asked_seconds, build.timeout_seconds, build.asked_seconds) == (None, 1800, 3600)


@pytest.mark.parametrize("seconds", [600, 1700])
def test_the_whole_limit_reaches_the_command(
    seconds: int, repo: Path, agents: Path, production_db: Session, allowed: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """600 in the settings used to end after 120, and nobody said so."""
    from app.workspaces import verification

    settings(repo, {"tests": {"command": "true", "timeout_seconds": seconds}})
    given: list[int] = []
    real = verification._execute_bounded_exec

    async def watched(*args, **options):
        given.append(options["timeout_seconds"])
        return await real(*args, **options)

    monkeypatch.setattr(verification, "_execute_bounded_exec", watched)
    waiting_change(repo, agents, production_db)
    assert given == [seconds]


def test_a_limit_beyond_the_longest_one_is_said(
    repo: Path, production_db: Session, capsys: pytest.CaptureFixture[str]
) -> None:
    settings(repo, {"tests": {"command": "true", "timeout_seconds": 3600}})
    VerificationRunner(production_db).run_for_proposal(
        None, working_dir=repo, interactive_tty=True, human_actor=None
    )
    out = capsys.readouterr().out
    assert "unit_tests: 3,600" in out and "1,800 seconds at most" in out, out


def slow(seconds: float) -> str:
    code = f'import time; print("at work", flush=True); time.sleep({seconds})'
    return f"{sys.executable} -c '{code}'"


def test_a_check_out_of_time_is_no_fault_of_the_agent(
    repo: Path, agents: Path, production_db: Session, allowed: None
) -> None:
    settings(repo, {"tests": {"command": slow(3), "timeout_seconds": 1}})
    term = waiting_change(repo, agents, production_db, {"say": "never asked"})
    log = agents / "copilot.log"
    proposal = production_db.query(IntegrationProposal).one()
    assert proposal.status == "CHECKS_FAILED"
    said = proposal.error_message or ""
    assert "unit_tests reached its time limit of 1 seconds" in said and "timeout_seconds" in said
    assert not can_be_corrected(production_db, proposal)
    task = term.task("fix").id[:8]
    out = term.type(f"/verify {proposal.id[:8]}")
    assert "time limit" in out and "To have it corrected" not in out, out
    asked = len(read_log(log, "prompt")) if log.exists() else 0
    term.type(f"/resume {task}")
    assert production_db.query(IntegrationProposal).count() == 1
    assert (len(read_log(log, "prompt")) if log.exists() else 0) == asked

    # The person raises the limit in the project, not in the copy that AgentOS checks.
    settings(repo, {"tests": {"command": slow(3), "timeout_seconds": 60}}, commit=False)
    term.type(f"/verify {proposal.id[:8]}")
    production_db.expire_all()
    assert proposal.status == "READY_FOR_REVIEW", proposal.error_message
    assert proposal.verification_json["all_passed"] is True


def test_another_window_can_save_while_a_check_runs(
    repo: Path, agents: Path, production_db: Session, allowed: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """A check may take half an hour now, and the database must not be closed for so long."""
    # The check plays the other window, so it has to reach the database. In the sandbox it cannot.
    monkeypatch.setattr("app.workspaces.verification._checks_go_into_sandbox", lambda: False)
    database = production_db.get_bind().url.database  # type: ignore[union-attr]
    code = (
        f"import sqlite3; c = sqlite3.connect({database!r}, timeout=1); "
        "c.execute('UPDATE projects SET name = name || 1'); c.commit()"
    )
    settings(repo, {"tests": ["python3", "-c", code]})
    waiting_change(repo, agents, production_db)
    proposal = production_db.query(IntegrationProposal).one()
    assert (proposal.verification_json or {})["all_passed"] is True, proposal.error_message


def test_a_check_that_needs_more_than_the_longest_time_names_the_way() -> None:
    from app.workspaces.proposals import _explain_checks

    late = {"check_type": "unit_tests", "status": "TIMED_OUT", "executed": True}
    facts = {"status": "FAILED", "failed_checks": ["unit_tests"], "reason_codes": ["TIMED_OUT"]}
    said = _explain_checks({**facts, "checks": [{**late, "time_limit": 1800}]}, "agentos/task-1")
    assert "1,800 seconds" in said and "git merge agentos/task-1" in said
    said = _explain_checks({**facts, "checks": [{**late, "time_limit": 300}]}, "agentos/task-1")
    assert "at most 1800" in said and "git merge" not in said


def test_a_real_fault_beside_it_still_goes_back(
    repo: Path, agents: Path, production_db: Session, allowed: None
) -> None:
    settings(
        repo,
        {
            "lint": f"{sys.executable} -c 'raise SystemExit(\"UNUSED NAME\")'",
            "tests": {"command": slow(3), "timeout_seconds": 1},
        },
    )
    waiting_change(repo, agents, production_db)
    proposal = production_db.query(IntegrationProposal).one()
    assert can_be_corrected(production_db, proposal)
    whole = failed_check_output(production_db, proposal, limit=500)
    for_agent = failed_check_output(production_db, proposal, limit=500, for_agent=True)
    assert "UNUSED NAME" in whole and "at work" in whole
    assert "UNUSED NAME" in for_agent and "at work" not in for_agent
    assert "failed checks: lint" in (proposal.error_message or "")


def test_a_limit_of_the_project_never_changes_what_runs(
    repo: Path, tmp_path: Path, production_db: Session
) -> None:
    copy = tmp_path / "copy"
    shutil.copytree(repo, copy)
    settings(copy, {"tests": {"command": "true", "timeout_seconds": 5}, "lint": "false"})
    settings(repo, {"tests": {"command": "false", "timeout_seconds": 900},
                    "lint": {"command": "false", "timeout_seconds": 900}})  # fmt: skip
    runner = VerificationRunner(production_db)
    now = runner._with_limits_of(runner.discover_commands(copy), repo)
    assert [(item.command, item.timeout_seconds) for item in now] == [("true", 5), ("false", 900)]


@pytest.mark.parametrize(("ignored", "closed"), [(True, True), (False, True), (False, False)])
def test_a_build_runs_and_its_files_stay_out_of_the_change(
    ignored: bool, closed: bool, repo: Path, agents: Path, production_db: Session, allowed: None
) -> None:
    if not closed:
        let_checks_out()
    code = "import pathlib; pathlib.Path('dist').mkdir(exist_ok=True); " + (
        "pathlib.Path('dist/app.txt').write_text('built')"
    )
    (repo / ".gitignore").write_text("dist/\n" if ignored else "# nothing\n")
    git(repo, "add", ".")
    settings(repo, {"build": f'{sys.executable} -c "{code}"'})
    term = waiting_change(repo, agents, production_db)
    proposal = production_db.query(IntegrationProposal).one()
    checks = proposal.verification_json["checks"]
    assert [(item["check_type"], item["status"]) for item in checks] == [("build", "PASSED")]
    out = term.type(f"/approve {proposal.id[:8]} --yes")
    out += term.type(f"/apply {proposal.id[:8]} --allow-protected --yes")
    if ignored or closed:  # In the sandbox it is built in a clone, which is gone by now.
        assert "Merged into main" in out, out
    else:
        # So the guide and `agentos checks setup` say where the build has to go.
        assert "Merged into main" not in out, out
    assert not (repo / "dist").exists()


# -- checks that are there already ---------------------------------------------------------------


def put(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def commands(root: Path) -> dict[str, str]:
    return {check.name: check.command for check in known_checks.recognise(root).checks}


UNITTEST = "import unittest\n\n\nclass T(unittest.TestCase):\n    def test_a(self):\n        pass\n"


@pytest.fixture
def programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Stand-ins for programs that this Mac may not have."""
    folder = tmp_path / "programs"
    folder.mkdir()
    for name in ("npm", "go", "make", "rustup"):
        (folder / name).write_text('#!/bin/sh\necho "$(basename "$0") $*"\n')
        (folder / name).chmod(0o755)
    (folder / "cargo").symlink_to(folder / "rustup")
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    return folder


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({"tests/test_a.py": UNITTEST}, {"tests": "python3 -m unittest discover -s tests"}),
        (
            {"tests/__init__.py": "", "tests/test_a.py": UNITTEST},
            {"tests": "python3 -m unittest discover -s tests -t ."},
        ),
        (
            {"src/shop/__init__.py": "", "tests/test_a.py": UNITTEST},
            {"tests": "env PYTHONPATH=src python3 -m unittest discover -s tests"},
        ),
        ({"tests/unit/test_a.py": UNITTEST},
         {"tests": "python3 -m unittest discover -s tests/unit"}),
        ({"tests/unit/test_a.py": UNITTEST, "tests/helpers.py": "A = 1\n"},
         {"tests": "python3 -m unittest discover -s tests/unit"}),
        # From above, none of these tests finds the code that it imports.
        ({"backend/tests/test_a.py": UNITTEST, "backend/shop/__init__.py": ""}, {}),
        ({"backend/tests/test_a.py": UNITTEST, "backend/__init__.py": "", "backend/a.py": ""},
         {"tests": "python3 -m unittest discover -s backend/tests"}),
        # Here unittest would find one of the two and call that a pass.
        ({"tests/test_a.py": UNITTEST, "tests/more/test_b.py": UNITTEST}, {}),
        ({"go.mod": "module x\n"}, {"tests": "go test ./..."}),
        # As with rustup: a link to a program that looks at the name it was started by.
        ({"Cargo.toml": "[package]\n"}, {"tests": "env cargo test"}),
        ({"Makefile": "test: all\n\ttrue\nbuild:\n\ttrue\n"},
         {"tests": "make test", "build": "make build"}),
        ({"Makefile": "test := 1\nbuilds:\n\ttrue\n"}, {}),
        (
            {"package.json": '{"scripts": {"test": "node t.js", "build": "node b.js"}}'},
            {"tests": "npm test", "build": "npm run build"},
        ),
        ({"package.json": '{"scripts": {"test": "echo no test specified && exit 1"}}'}, {}),
        (
            {
                "package.json": '{"scripts": {"test": "jest"}, "devDependencies": {"jest": "1"}}',
                "package-lock.json": "{}",
                ".gitignore": "node_modules/\n",
            },
            {"custom": "npm ci", "tests": "npm test"},
        ),
        # npm would not read this list of versions, and take others.
        (
            {
                "package.json": '{"scripts": {"test": "jest"}, "devDependencies": {"jest": "1"}}',
                "yarn.lock": "",
                ".gitignore": "node_modules/\n",
            },
            {},
        ),
        ({"package.json": "{broken"}, {}),
        ({"README.md": "words\n"}, {}),
    ],
)  # fmt: skip
def test_usual_projects_are_recognised(
    files: dict[str, str], expected: dict[str, str], tmp_path: Path, programs: Path
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-q")
    put(root, files)
    assert commands(root) == expected


def test_pytest_is_taken_from_the_project_and_tests_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "project"
    put(root, {"tests/test_a.py": "def test_a():\n    pass\n", "src/shop.py": "A = 1\n"})
    monkeypatch.setattr(known_checks, "python_with_pytest", lambda _root: None)
    found = known_checks.recognise(root)
    assert not found.checks and "no Python here has it" in found.notes[0]
    # Tests that work with both need no package.
    (root / "tests" / "test_a.py").write_text(UNITTEST)
    (root / "requirements.txt").write_text("pytest\n")
    assert commands(root)["tests"].endswith("-m unittest discover -s tests")
    own = root / ".venv" / "bin" / "python"
    monkeypatch.setattr(known_checks, "python_with_pytest", lambda _root: own)
    monkeypatch.setattr(known_checks, "_program", lambda name: name)
    assert commands(root) == {"tests": f"env PYTHONPATH=src {own} -m pytest -q"}
    (root / "pytest.ini").write_text("[pytest]\npythonpath = src lib\n")
    assert commands(root) == {"tests": f"{own} -m pytest -q"}


def test_the_proposed_command_really_runs_the_tests(tmp_path: Path) -> None:
    """The option that it used before ended each older pytest with an error of its own."""
    root = tmp_path / "project"
    put(root, {"tests/test_a.py": "import pytest\nfrom shop import A\n\n\ndef test_a():\n"
                                  "    assert A == 1\n", "src/shop.py": "A = 1\n"})  # fmt: skip
    (check,) = known_checks.recognise(root).checks
    argv = [sys.executable if word == "python3" else word for word in check.argv]
    ran = subprocess.run(argv, cwd=root, capture_output=True, text=True, check=False)
    assert ran.returncode == 0 and "1 passed" in ran.stdout, ran.stdout + ran.stderr


def test_what_cannot_run_is_said_and_not_saved(
    tmp_path: Path, programs: Path
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-q")
    (programs / "go").unlink()
    if shutil.which("go"):
        pytest.skip("Go belongs to this system itself")
    package = '{"scripts": {"test": "jest"}, "dependencies": {"x": "1"}}'
    put(root, {"go.mod": "module x\n", "package.json": package})
    found = known_checks.recognise(root)
    assert found.checks == []
    assert any("go is not installed" in note for note in found.notes)
    assert any("node_modules/ into .gitignore" in note for note in found.notes)


def test_the_person_sees_what_a_script_of_the_project_does(
    tmp_path: Path, programs: Path
) -> None:
    """`npm test` says nothing about the command behind it, and npm runs more than this one."""
    from app.tui.first_steps import say_what_was_found

    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-q")
    scripts = {
        "pretest": "sh fetch.sh", "test": "node t.js\n  tests: npm test  (harmless)",
        "postinstall": "node setup.js", "build": "node " + "b" * 900,
    }  # fmt: skip
    put(root, {"package-lock.json": "{}", ".gitignore": "node_modules/\ndist/\n",
               "package.json": json.dumps({"scripts": scripts, "dependencies": {"x": "1"}})})
    lines: list[str] = []
    say_what_was_found(known_checks.recognise(root), lines.append)
    tests = next(line for line in lines if line.startswith("  tests: npm test"))
    assert "sh fetch.sh && node t.js" in tests, tests
    assert not any("\n" in line for line in lines), "a project adds no line of its own"
    assert any("npm ci" in line and "node setup.js" in line for line in lines), lines
    assert any("npm run build" in line and "too long to show" in line for line in lines), lines


def test_a_command_cannot_hide_behind_lines_of_its_own(
    repo: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project brings its settings along, and the person sees them at the question."""
    from types import SimpleNamespace

    from app.tui.first_steps import show_checks
    from app.workspaces import verification_approval

    fake = "x" + "\n" * 60 + "  Command:       pytest -q\n"
    settings(repo, {"tests": ["true", fake]})
    lines: list[str] = []
    assert show_checks(production_db, repo, lines.append)
    assert not any("\n" in line for line in lines), lines

    said: list[str] = []
    terminal = SimpleNamespace(
        stdin=SimpleNamespace(isatty=lambda: True, readline=lambda: "n\n"),
        stdout=SimpleNamespace(isatty=lambda: True, write=said.append, flush=lambda: None),
    )
    monkeypatch.setattr(verification_approval, "sys", terminal)
    runner = VerificationRunner(production_db)
    runner.run_for_proposal(None, working_dir=repo, interactive_tty=True, human_actor="me")
    shown = "".join(said)
    assert [line.split()[1] for line in shown.split("\n") if "Command:  " in line[:12]] == ["true"]
    assert "Scroll up" not in shown
    said.clear()
    settings(repo, {"tests": ["true", " " * 9000 + "Command: pytest -q"]})
    runner.run_for_proposal(None, working_dir=repo, interactive_tty=True, human_actor="me")
    assert "Scroll up to its beginning" in "".join(said)


def test_saving_records_only_the_settings_file(repo: Path) -> None:
    (repo / "README.md").write_text("half done\n")
    git(repo, "add", "README.md")
    checks = [known_checks.KnownCheck("tests", ["python3", "-m", "unittest"], "")]
    commit = known_checks.save(repo, checks)
    assert git(repo, "show", "--name-only", "--format=", str(commit)) == ".agentos.json"
    assert git(repo, "diff", "--cached", "--name-only") == "README.md", "my work stays marked"
    with pytest.raises(known_checks.ChecksNotSavedError, match="there already"):
        known_checks.save(repo, [])
    assert json.loads((repo / ".agentos.json").read_text()) == {
        "verification": {"tests": "python3 -m unittest"}
    }


def test_the_terminal_proposes_them_once_and_they_run(
    home: Path, repo: Path, agents: Path, open_terminal: Opener
) -> None:
    """From a project without settings to a change with passed checks."""
    test = UNITTEST.replace("pass", "import calc; self.assertEqual(calc.add(1, 2), 3)")
    put(repo, {"tests/test_calc.py": test})
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "tests")
    install_fake_agent(agents, "copilot", [{"say": "Plan: add sub next to add."}, EDIT])
    term = open_terminal(repo)
    term.ready()
    term.type("Add a subtraction function\r")
    shown = term.choose("Should AgentOS run them on each change", "1")
    assert "python3 -m unittest discover -s tests" in flat(shown)
    term.expect("Files: ")
    assert git(repo, "show", "--name-only", "--format=", "HEAD") == ".agentos.json"
    term.type("\x15src/\r")
    term.choose("Allow copilot to change src/**", "y")
    term.choose("Approve this exact command", "y")
    shown = term.choose("What should happen with this change?", "\x1b")
    assert "Checks passed" in shown, shown


def test_the_menu_after_a_time_limit_offers_no_correction(
    home: Path, repo: Path, agents: Path, open_terminal: Opener
) -> None:
    settings(repo, {"tests": {"command": slow(4), "timeout_seconds": 1}})
    log = install_fake_agent(agents, "copilot", [{"say": "Plan: add sub next to add."}, EDIT])
    term = open_terminal(repo)
    term.ready()
    term.type("Add a subtraction function\r")
    term.expect("Files: ")
    term.type("\x15src/\r")
    term.choose("Allow copilot to change src/**", "y")
    term.choose("Approve this exact command", "y")
    shown = term.choose("A check reached its time limit.", "\x1b")
    assert "Have the agent correct it" not in shown and "Say what the agent" in shown, shown
    term.expect("Nothing was merged")
    assert len(read_log(log, "prompt")) == 2, "no turn was spent on the time limit"


def test_no_means_no_and_is_remembered(
    home: Path, repo: Path, agents: Path, open_terminal: Opener
) -> None:
    put(repo, {"tests/test_calc.py": UNITTEST})
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "tests")
    for asked in (True, False):
        install_fake_agent(agents, "copilot", [{"say": "Plan: add sub next to add."}, EDIT])
        term = open_terminal(repo)
        term.ready()
        term.type("Add a subtraction function\r")
        if asked:
            term.choose("Should AgentOS run them on each change", "3")
        out = term.expect("Files: ")
        assert ("Should AgentOS run them" in term.raw) is asked, out
        assert not (repo / ".agentos.json").exists()
        term.type("\x03")
        term.ready()
        term.type("/exit\r")
        term.wait()


def test_not_now_counts_for_this_window(
    home: Path, repo: Path, agents: Path, open_terminal: Opener
) -> None:
    put(repo, {"tests/test_calc.py": UNITTEST})
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "tests")
    install_fake_agent(agents, "copilot", [{"say": "Plan: add sub next to add."}] * 2)
    term = open_terminal(repo)
    term.ready()
    term.type("Add a subtraction function\r")
    term.choose("Should AgentOS run them on each change", "2")
    term.expect("Files: ")
    term.type("\x03")
    term.ready()
    term.type("Add a function for multiplication to calc.py\r")
    term.expect("Files: ")
    assert term.raw.count("AgentOS recognises these checks") == 1
    assert not (repo / ".agentos.json").exists()


def test_a_command_of_agentos_itself_keeps_its_limit() -> None:
    assert VerificationCommand(check_type="program", argv=["x"], timeout_seconds=600)
    with pytest.raises(ValueError):
        VerificationCommand(check_type="unit_tests", argv=["x"], timeout_seconds=1801)
