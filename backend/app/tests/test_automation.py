"""Commands for scripts: real processes, one JSON object, and exit codes that mean something."""

from __future__ import annotations

import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import pytest

from app.automation import ExitCode, _named, wants_json
from app.tests.fake_agent import PYTHONPATH, install_fake_agent, let_checks_out, read_log
from app.tests.pty_terminal import BACKEND
from app.tests.test_cli_and_terminal import (  # noqa: F401
    FIXED,
    agentos,
    agents,
    git,
    home,
    open_terminal,
    prepared_home,
    repo,
)

WISH = "Add a subtraction function"
NO_OLLAMA = {"OLLAMA_HOST": "127.0.0.1:9"}


def ask(cwd: Path, *args: str, **env: str) -> tuple[int, dict[str, Any], CompletedProcess]:
    """Run a command with ``--json``. Its standard output has to be exactly one object."""
    result = agentos(cwd, *args, "--json", **{**NO_OLLAMA, **env})
    found = json.loads(result.stdout)
    assert isinstance(found, dict) and isinstance(found["ok"], bool), result.stdout
    assert found["ok"] is (result.returncode == 0), result.stdout
    if not found["ok"]:
        assert re.fullmatch(r"[A-Z][A-Z0-9_]+", found["code"]) and found["message"], result.stdout
    return result.returncode, found, result


def allow_edits(repo: Path) -> None:  # noqa: F811
    mode = agentos(repo, "policy", "set", "--permission-mode", "AUTO_EDIT", "--confirm")
    assert mode.returncode == 0


def run(repo: Path, *more: str) -> tuple[int, dict[str, Any], CompletedProcess]:  # noqa: F811
    return ask(repo, "run", WISH, "--agent", "copilot", "--scope", "src/", *more)


def begin(repo: Path, *args: str) -> subprocess.Popen[str]:  # noqa: F811
    """Start a command with ``--json`` and do not wait for it."""
    return subprocess.Popen(
        [sys.executable, "-m", "app", *args, "--json"], cwd=repo, text=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={**os.environ, "PYTHONPATH": PYTHONPATH, **NO_OLLAMA},
    )  # fmt: skip


def wait_for_agent(log: Path) -> None:
    begun, end = Path(f"{log}.sleeping"), time.monotonic() + 40
    while not begun.exists():
        assert time.monotonic() < end, "the agent did not start"
        time.sleep(0.1)


def with_checks(repo: Path, command: str) -> None:  # noqa: F811
    (repo / ".agentos.json").write_text(json.dumps({"verification": {"tests": command}}))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "checks")


# -- run -------------------------------------------------------------------------------------


def test_a_run_stops_at_the_decision_and_names_the_change(home, repo, agents) -> None:  # noqa: F811
    install_fake_agent(
        agents, "copilot", [{"say": "Plan: add sub()."}, {"write": {"src/calc.py": FIXED}}]
    )
    allow_edits(repo)
    code, found, result = run(repo)
    assert (code, found["code"]) == (ExitCode.WAITS, "WAITS_FOR_DECISION"), result.stderr
    change = found["change"]
    assert change["files"] == ["src/calc.py"] and change["status"] == "READY_FOR_REVIEW"
    assert change["checks"] == {"status": "NOT_CONFIGURED", "passed": False, "commands": []}
    assert found["request"]["wish"] == WISH
    assert "Plan: add sub()." in [step["answer"] for step in found["steps"]]
    # It never says yes: nothing is approved, and the project is as it was.
    assert "sub" not in (repo / "src" / "calc.py").read_text()
    assert git(repo, "log", "--format=%s", "main") == "start"

    # The other commands say the same about it, and what was told to people is still there.
    assert "READY_FOR_REVIEW" in result.stderr
    assert ask(repo, "status")[1]["changes_to_decide"] == [change["id"]]
    assert ask(repo, "integration", "proposals")[1]["changes"] == [change]
    assert ask(repo, "integration", "proposals", "--status", "MERGED")[1]["changes"] == []
    inspected = ask(repo, "tasks", "inspect", change["task_id"][:8])[1]
    assert inspected["change"] == change and inspected["task"]["agent"] == "copilot"
    assert inspected["history"] and inspected["history"][0]["at"].endswith("Z")
    assert ask(repo, "usage")[1]["used_here"]["senior_agents"]["turns"] >= 1

    # The same wish again does no work twice. It points to the change that waits.
    again = run(repo)
    assert again[0] == ExitCode.WAITS and again[1]["change"]["id"] == change["id"]

    # The commands that it names are the ones that a person needs.
    for line in found["next"][1:]:
        done = agentos(repo, *line.split()[1:], "--yes", *_protected(line))
        assert done.returncode == 0, done.stdout
    assert (repo / "src" / "calc.py").read_text() == FIXED


def _protected(line: str) -> list[str]:
    return ["--allow-protected"] if " apply " in line else []


def test_without_permission_no_agent_starts(home, repo, agents) -> None:  # noqa: F811
    """In ASK mode somebody has to say yes at a terminal. ``--json`` is nobody."""
    log = install_fake_agent(
        agents, "copilot", [{"say": "Plan: add sub()."}, {"write": {"src/calc.py": FIXED}}]
    )
    code, found, _ = run(repo)
    assert (code, found["code"]) == (ExitCode.NEEDS_PERSON, "CONFIRMATION_DENIED")
    assert "agentos policy set" in found["message"] and found["change"] is None
    assert len(read_log(log, "prompt")) == 1, "only the plan, which changes nothing"


def test_a_terminal_changes_nothing_about_that(home, repo, agents, open_terminal) -> None:  # noqa: F811
    install_fake_agent(
        agents, "copilot", [{"say": "Plan: add sub()."}, {"write": {"src/calc.py": FIXED}}]
    )
    term = open_terminal(
        repo, "run", WISH, "--agent", "copilot", "--scope", "src/", "--json", **NO_OLLAMA
    )
    assert term.wait(60) == ExitCode.NEEDS_PERSON
    assert "CONFIRMATION_DENIED" in term.recent and "Esc not now" not in term.recent


def test_a_failed_run_says_which_step_and_why(home, repo, agents) -> None:  # noqa: F811
    install_fake_agent(agents, "copilot", [{"say": "no", "stop": "refusal"}])
    code, found, _ = ask(repo, "run", WISH, "--agent", "copilot")
    assert code == ExitCode.FAILED
    failed = [step for step in found["steps"] if step["status"] == "FAILED"]
    assert len(failed) == 1 and failed[0]["error"]
    assert found["next"] == [f"agentos tasks execute {failed[0]['id'][:8]}"]


def test_ctrl_c_ends_with_an_object(home, repo, agents) -> None:  # noqa: F811
    log = install_fake_agent(agents, "copilot", [{"sleep": 60}])
    process = begin(repo, "run", WISH, "--agent", "copilot")
    wait_for_agent(log)
    process.send_signal(signal.SIGINT)
    out, _ = process.communicate(timeout=40)
    found = json.loads(out)
    assert (process.returncode, found["code"]) == (ExitCode.STOPPED, "STOPPED"), out
    interrupted = [step["id"] for step in found["steps"] if step["status"] == "INTERRUPTED"]
    assert found["next"] == [f"agentos tasks execute {interrupted[0][:8]}"]


def test_nobody_can_work(home, repo, agents) -> None:  # noqa: F811
    code, found, _ = ask(repo, "run", WISH, AGENTOS_PROVIDER_PATH="")
    assert (code, found["code"]) == (ExitCode.NO_MODEL, "NO_CODING_AGENT")
    assert "agentos connect" in found["message"] and " /connect" not in found["message"]
    assert ask(repo, "tasks")[1]["tasks"] == [], "nothing was planned that nobody can do"

    spent = {"say": "You have exceeded your monthly quota.", "stop": "refusal"}
    install_fake_agent(agents, "copilot", [spent] * 4)
    code, found, result = ask(repo, "run", WISH)
    assert (code, found["code"]) == (ExitCode.NO_MODEL, "ALL_AGENTS_UNAVAILABLE"), result.stdout
    assert "copilot" in found["message"]
    assert "FAILED" not in {step["status"] for step in found["steps"]}


def test_another_window_works_on_the_same_wish(home, repo, agents) -> None:  # noqa: F811
    """A script that is started twice, for example because the first run took long."""
    log = install_fake_agent(
        agents, "copilot",
        [{"sleep": 15, "say": "Plan: add sub()."}, {"write": {"src/calc.py": FIXED}}],
    )  # fmt: skip
    allow_edits(repo)
    first = begin(repo, "run", WISH, "--agent", "copilot", "--scope", "src/")
    wait_for_agent(log)
    code, found, result = run(repo)
    assert (code, found["code"]) == (ExitCode.NO_MODEL, "RESOURCES_BUSY"), result.stdout
    assert "is done" not in result.stderr
    out, _ = first.communicate(timeout=60)
    assert (first.returncode, json.loads(out)["code"]) == (ExitCode.WAITS, "WAITS_FOR_DECISION")


def test_wrong_use_is_an_object_too(home, repo, tmp_path) -> None:  # noqa: F811
    for words, name in (
        (("run",), "WRONG_USE"),
        (("run", "hello"), "NOT_A_TASK"),
        (("run", WISH, "--agent", "nobody"), "UNKNOWN_PROVIDER"),
        (("run", WISH, "--mock", "--workflow", "none"), "UNKNOWN_WORKFLOW"),
        (("tasks", "inspect"), "WRONG_USE"),
        (("tasks", "inspect", "ffff"), "NOT_FOUND"),
        (("status", "--bogus"), "WRONG_USE"),
        (("integration", "proposals", "--project", "nope"), "NO_PROJECT"),
    ):
        code, found, result = ask(repo, *words, AGENTOS_PROVIDER_PATH=str(tmp_path))
        if name in {"NOT_A_TASK", "UNKNOWN_PROVIDER"} and found["code"] == "NO_CODING_AGENT":
            pytest.fail(result.stdout)
        assert (code, found["code"]) == (ExitCode.NEEDS_PERSON, name), result.stdout
    misplaced = agentos(repo, "tasks", "--json", "inspect", "ffff")
    assert misplaced.returncode == 2
    assert "behind 'inspect'" in json.loads(misplaced.stdout)["message"]


def test_errors_before_any_work_have_a_name(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AGENTOS_HOME", str(tmp_path / "empty"))
    code, found, _ = ask(tmp_path, "status")
    assert (code, found["code"]) == (2, "DATABASE_NOT_INITIALIZED")
    code, found, _ = ask(tmp_path, "status", AGENTOS_DATABASE_URL="postgres://x:secret@h/d")
    assert (code, found["code"]) == (2, "UNSUPPORTED_DATABASE_BACKEND")
    assert "secret" not in json.dumps(found)
    code, found, _ = ask(tmp_path, "status", AGENTOS_CODING_AGENTS="9")
    assert (code, found["code"]) == (2, "INVALID_SETTING")
    assert "unset AGENTOS_CODING_AGENTS" in found["message"]
    plain = agentos(tmp_path, "status", AGENTOS_CODING_AGENTS="9")
    assert plain.returncode == 2 and "Traceback" not in plain.stdout + plain.stderr


def test_an_unexpected_error_is_an_object_and_logged(home, repo) -> None:  # noqa: F811
    connection = sqlite3.connect(home / "agentos.db")
    connection.execute("DROP TABLE provider_turns")
    connection.commit()
    connection.close()
    agentos(repo, "tasks", "plan", WISH)
    code, found, result = ask(repo, "usage")
    assert (code, found["code"]) == (1, "UNEXPECTED_ERROR"), result.stdout
    assert "Traceback" not in result.stderr
    assert "command_failed" in agentos(repo, "logs").stdout


def test_a_rehearsal_saves_nothing(home, repo) -> None:  # noqa: F811
    code, found, _ = ask(repo, "run", WISH, "--mock")
    assert code == 0 and any(line.startswith("Step 1:") for line in found["only_shown"])
    assert ask(repo, "status")[1]["tasks"] == 0
    # It is an object in every window, also in one that knows only English letters.
    plain = ask(repo, "run", "Füge ein Café hinzu", "--mock", PYTHONIOENCODING="ascii")[1]
    assert "Füge ein Café hinzu" in plain["only_shown"][0]


# -- checks ----------------------------------------------------------------------------------


def test_checks_run_without_a_terminal_after_a_yes_for_exactly_them(
    home, repo, agents, open_terminal, tmp_path  # noqa: F811
) -> None:
    ran = tmp_path / "ran"
    let_checks_out()
    with_checks(repo, f"{sys.executable} -c \"open('{ran}', 'a').write('x'); import src.calc\"")
    install_fake_agent(
        agents, "copilot", [{"say": "Plan: add sub()."}, {"write": {"src/calc.py": FIXED}}]
    )
    allow_edits(repo)
    code, found, _ = run(repo)
    assert (code, found["code"]) == (ExitCode.WAITS, "CHECKS_WAIT_FOR_PERSON")
    change = found["change"]["id"]
    check = found["change"]["checks"]["commands"][0]
    assert check["reason"] == "APPROVAL_REQUIRED" and check["approval_id"]
    assert ask(repo, "status")[1]["changes_to_decide"] == [change]

    # A script cannot allow them itself, and nothing has run so far.
    denied = agentos(repo, "verification-approvals", "approve", check["approval_id"], "--yes")
    assert denied.returncode == 1 and "NOT granted" in denied.stdout
    code, found, _ = ask(repo, "integration", "verify", change)
    assert (code, found["code"]) == (ExitCode.WAITS, "CHECKS_WAIT_FOR_PERSON")
    assert not ran.exists()

    # The usual way: a person sees the exact command at a terminal and says yes.
    term = open_terminal(repo, "verification-approvals", "approve", check["approval_id"])
    term.choose("Approve this exact command", "y")
    assert term.wait() == 0
    code, found, result = ask(repo, "integration", "verify", change)
    assert code == 0 and found["change"]["checks"]["passed"] is True, result.stdout
    assert ran.read_text() == "x"

    # It was a yes for this command only. Another one in its place waits again.
    connection = sqlite3.connect(home / "agentos.db")
    query = (
        "SELECT worktree_path FROM workspaces JOIN integration_proposals "
        "ON workspace_id = workspaces.id"
    )
    [folder] = connection.execute(query).fetchone()
    connection.close()
    with_checks(Path(folder), f"{sys.executable} -c \"open('{ran}', 'a').write('other')\"")
    code, found, _ = ask(repo, "integration", "verify", change)
    assert code != 0 and ran.read_text() == "x"


def test_failed_checks_are_a_failure(home, repo, agents, open_terminal) -> None:  # noqa: F811
    with_checks(repo, f"{sys.executable} -c 'raise SystemExit(3)'")
    install_fake_agent(
        agents, "copilot", [{"say": "Plan: add sub()."}, {"write": {"src/calc.py": FIXED}}]
    )
    allow_edits(repo)
    found = run(repo)[1]
    check = found["change"]["checks"]["commands"][0]
    term = open_terminal(repo, "verification-approvals", "approve", check["approval_id"])
    term.choose("Approve this exact command", "y")
    assert term.wait() == 0
    code, found, _ = ask(repo, "integration", "verify", found["change"]["id"])
    assert (code, found["code"]) == (ExitCode.FAILED, "CHECKS_FAILED")
    assert found["change"]["checks"]["commands"][0]["status"] == "FAILED"


# -- the commands that only look ---------------------------------------------------------------


def test_the_form_is_the_documented_one(home, repo, agents) -> None:  # noqa: F811
    """A script relies on these names, so a change here needs a note in CHANGELOG.md."""
    install_fake_agent(agents, "copilot", [])
    agentos(repo, "tasks", "plan", WISH)
    known = json.loads(json.dumps(ask(repo, "status")[1]))
    assert set(known) == {
        "ok", "projects", "tasks", "sessions", "providers", "project", "changes_to_decide",
    }  # fmt: skip
    assert known["project"]["folder"] == str(repo.resolve())

    listed = ask(repo, "tasks", "list")[1]
    assert listed == ask(repo, "tasks")[1]
    assert set(listed["tasks"][0]) == {
        "id", "name", "status", "role", "error", "kind", "request_id", "project_id",
        "created_at", "completed_at",
    }  # fmt: skip
    assert [task["kind"] for task in listed["tasks"]].count("request") == 1

    used = ask(repo, "usage")[1]
    assert set(used) == {"ok", "project", "used_here", "free_models_everywhere"}
    assert used["used_here"]["senior_agents"] == {
        "turns": 0, "tokens": 0, "turns_without_a_number": 0, "source": "UNKNOWN",
    }  # fmt: skip

    seen = {row["id"]: row for row in ask(repo, "providers", "status")[1]["providers"]}
    assert set(seen["copilot"]) == {
        "id", "name", "installed", "version", "health", "sign_in", "switched_off", "quota",
    }  # fmt: skip
    assert seen["copilot"]["installed"] is True and seen["antigravity"]["installed"] is False
    assert seen["copilot"]["quota"]["state"] == "unknown"


def test_other_projects_are_only_shown_if_asked_for(home, repo, tmp_path) -> None:  # noqa: F811
    agentos(repo, "tasks", "plan", WISH)
    other = tmp_path / "other"
    other.mkdir()
    assert ask(other, "tasks")[1] == {"ok": True, "project": None, "tasks": []}
    assert ask(other, "tasks", "--all-projects")[1]["tasks"]
    own = ask(repo, "tasks")[1]["tasks"][0]["id"]
    code, found, _ = ask(other, "tasks", "inspect", own)
    assert (code, found["code"]) == (2, "OTHER_PROJECT")


def test_planning_from_a_shell_has_an_exit_code_and_words_for_a_shell(home, repo) -> None:  # noqa: F811
    wrong = agentos(repo, "tasks", "plan", "--workflow", "bogus", "x")
    assert wrong.returncode == 2 and "bogus" in wrong.stdout
    early = agentos(repo, "tasks", "replan")
    assert early.returncode != 0
    good = agentos(repo, "tasks", "plan", WISH)
    assert good.returncode == 0 and "agentos tasks execute" in good.stdout
    assert "/run" not in good.stdout and "/plan" not in good.stdout
    # The command that it names for a second plan of the same wish is a real one.
    assert "agentos tasks plan --new" in agentos(repo, "tasks", "plan", WISH).stdout
    planned = ask(repo, "tasks")[1]["tasks"]
    assert agentos(repo, "tasks", "plan", "--new", WISH).returncode == 0
    assert len(ask(repo, "tasks")[1]["tasks"]) == 2 * len(planned)


def test_names_of_errors() -> None:
    assert _named("NO_CODING_AGENT: None is here.") == ("NO_CODING_AGENT", "None is here.")
    assert _named("Import failed (NOT_SQLITE): x")[0] == "NOT_SQLITE"
    assert _named("OK: fine") == ("", "OK: fine")
    assert wants_json(["run", "x", "--json"]) and not wants_json(["run", "--", "--json"])


def test_the_exit_codes_are_documented() -> None:
    guide = BACKEND.parent / "docs" / "USER_GUIDE.md"
    if not guide.exists():
        pytest.skip("documentation is not part of an installed package")
    rows = dict(re.findall(r"^\| `(\d+)` \| (.+?) \|", guide.read_text(), re.M))
    assert set(rows) == {str(int(code)) for code in ExitCode}
