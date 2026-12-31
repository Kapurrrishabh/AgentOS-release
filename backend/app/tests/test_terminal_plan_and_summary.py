"""The plan is decided by the person, and the end of a request says what happened.

Real windows, real files and a real process as the agent. Only the agent's words are made up.
"""

from __future__ import annotations

import io
import json
import os
import pty
import re
import string
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from rich.console import Console
from sqlalchemy.orm import Session

from app.database.models import (
    ContextRecord,
    IntegrationProposal,
    Project,
    Task,
    TaskCheckpoint,
    WorkerRun,
)
from app.memory.context_files import ContextFiles
from app.models.provider import ProviderEvent
from app.orchestration.contract import contract_of
from app.routing.quota import note, told
from app.security.policy_config import PolicyConfig
from app.services.plan_changes import (
    PlanInUseError,
    add_to_request,
    change_plan,
    plan_that_waits,
    plan_to_decide,
    with_words,
)
from app.services.private_files import PrivateFiles
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.pty_terminal import PtyTerminal
from app.tests.test_api_seniors import DONE, EDIT_CALC, NAME, run_fix, senior  # noqa: F401
from app.tests.test_cli_and_terminal import (  # noqa: F401
    FIXED,
    agents,
    git,
    home,
    open_terminal,
    prepared_home,
    repo,
)
from app.tests.test_quota import agent
from app.tests.test_workflow_end_to_end import Terminal
from app.tui import menu
from app.tui.plans import count_down, plan_setting
from app.tui.progress import RunProgress
from app.tui.render import print_change
from app.tui.summary import Spent, lines_of_files, summary_of
from app.tui.typed import TypedLines
from app.workforce.workflows import plan_first

Opener = Callable[..., PtyTerminal]
WISH = "Add a subtraction function\r"
WRITES = {"write": {"src/calc.py": FIXED}, "say": "Added sub.\nSECURITY: no"}
PLAN = {"say": "Plan: add sub next to add in src/calc.py, and tests in tests/test_calc.py."}
SMALLER = {"say": "Plan: add sub next to add in src/calc.py. No tests."}
FINE = {"say": "FINDING: none\nThe change in src/calc.py is right."}
ASKS = {"AGENTOS_PLAN_QUESTION": "true"}


def plan_steps(db: Session) -> list[Task]:
    db.expire_all()
    plans = db.query(Task).filter_by(role_required="senior_architect")
    return plans.order_by(Task.created_at).all()


# -- the plan ----------------------------------------------------------------------------------


def test_a_plan_is_changed_in_words_and_then_accepted(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [PLAN, SMALLER, WRITES, FINE])
    term = open_terminal(repo, columns=60, **ASKS)
    term.ready()
    term.type(WISH)
    shown = term.choose("Should the work begin with this plan?", "2")
    assert "tests/test_calc.py" in shown and "Files:" not in shown, shown
    term.expect("What should be different?")
    term.type("Leave out the tests, and keep it short\r")
    shown = term.choose("Should the work begin with this plan?", "1")
    assert "Left out: Generate & Verify Tests." in shown and "No tests." in shown, shown
    term.expect("Files: ")
    first, second = read_log(log, "prompt")
    assert "Leave out the tests" not in first
    # The one who plans gets its plan back, with the words of the person.
    assert "wants it another way" in second and "Leave out the tests" in second
    assert "and tests in tests/test_calc.py" in second
    term.type("\x15src/\r")
    term.choose("Allow copilot to change src/**", "y")
    term.choose("What should happen with this change?", "\x1b")
    third = read_log(log, "prompt")[2]
    assert "But: Leave out the tests" in third, "whoever builds it knows it as well"
    assert "Verify Tests" not in third and "No tests." in third
    assert "and tests in tests/test_calc.py" not in third, "the old plan is no longer in use"


def test_stopping_at_the_plan_keeps_it(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [PLAN, SMALLER, WRITES])
    term = open_terminal(repo, **ASKS)
    term.ready()
    term.type(WISH)
    term.choose("Should the work begin with this plan?", "\x1b")
    term.expect("Stopped. Nothing was changed.")
    term.ready()
    assert len(read_log(log, "prompt")) == 1
    term.type("/replan use only one file\r")
    term.expect("/run begins.")
    term.ready()
    assert len(read_log(log, "prompt")) == 1, "/replan alone costs nothing"
    term.type("/run\r")
    term.choose("Should the work begin with this plan?", "1")
    term.expect("Files: ")
    assert "use only one file" in read_log(log, "prompt")[1]


@pytest.mark.parametrize("columns", [60, 100])
def test_where_edits_are_allowed_the_work_begins_by_itself(
    columns: int, home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    install_fake_agent(agents, "copilot", [PLAN, WRITES])
    term = open_terminal(repo, columns=columns, **ASKS, AGENTOS_PLAN_COUNTDOWN_SECONDS="3")
    term.ready()
    term.type("\x1b[Z")
    term.expect("AUTO_EDIT")
    term.type(WISH)
    shown = term.expect("Files: ")
    assert "Plan: add sub" in shown
    assert re.findall(r"plan in (\d) s", shown) == ["3", "2", "1"], shown
    assert "Should the work begin" not in shown


def test_a_key_stops_the_countdown_and_nothing_begins(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [PLAN, WRITES])
    term = open_terminal(repo, **ASKS, AGENTOS_PLAN_COUNTDOWN_SECONDS="30", NO_COLOR="1")
    term.ready()
    term.type("\x1b[Z")
    term.expect("AUTO_EDIT")
    term.type(WISH)
    term.expect("Any key stops that")
    term.type(" ")
    term.choose("Should the work begin with this plan?", "3")
    term.expect("Stopped. Nothing was changed.")
    term.ready()
    assert len(read_log(log, "prompt")) == 1
    # The terminal takes whole lines again.
    term.type("/reasoning\r")
    term.expect("Reasoning profile")


def test_the_project_can_ask_or_begin_at_once(tmp_path: Path) -> None:
    file = tmp_path / ".agentos.json"
    assert plan_setting(tmp_path) == (None, None)
    for said, meant in (("at once", "at once"), ("AT_ONCE", "at once"), ("ask", "ask")):
        file.write_text(json.dumps({"plan": said, "verification": {}}))
        assert plan_setting(tmp_path) == (meant, None)
    file.write_text(json.dumps({"plan": "yolo"}))
    wanted, wrong = plan_setting(tmp_path)
    assert wanted is None and wrong is not None and '"at once"' in wrong
    file.write_text("{")
    assert plan_setting(tmp_path) == (None, None)


def test_the_setting_of_a_project_takes_no_question_away_that_asks_for_a_yes(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    (repo / ".agentos.json").write_text(json.dumps({"plan": "at once"}))
    install_fake_agent(agents, "copilot", [PLAN, PLAN])
    term = open_terminal(repo, **ASKS)
    term.ready()
    term.type(WISH)
    term.choose("Should the work begin with this plan?", "3")
    term.ready()
    term.type("\x1b[Z")
    term.expect("AUTO_EDIT")
    term.type("Add a multiplication function\r")
    shown = term.expect("Files: ")
    assert "Goes on with this plan." in shown and "Any key stops" not in shown, shown


def test_after_a_no_to_the_agent_the_plan_can_still_be_changed(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [PLAN, SMALLER])
    term = open_terminal(repo, **ASKS)
    term.ready()
    term.type(WISH)
    term.choose("Should the work begin with this plan?", "1")
    term.expect("Files: ")
    term.type("\x15src/\r")
    term.choose("Allow copilot to change src/**", "n")
    term.expect("nothing was changed")
    term.ready()
    term.type("/replan leave out the tests\r")
    shown = term.expect("/run begins")
    assert "Left out: Generate & Verify Tests." in shown, "the same request, and not a new one"
    term.ready()
    term.type("/run\r")
    term.choose("Should the work begin with this plan?", "\x1b")
    assert "leave out the tests" in read_log(log, "prompt")[1]


# -- the same without a menu ---------------------------------------------------------------------


def test_typed_and_piped_commands_change_a_plan_too(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [PLAN, SMALLER])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    assert "nothing to plan another way" in term.type("/replan")
    out = term.type("/run copilot --senior")
    assert "/replan <what should be different> changes the plan" in out, out
    out = term.type("/replan Do it without tests or documentation")
    assert "Left out: Generate & Verify Tests." in out and "Update Documentation" in out, out
    first, second = plan_steps(production_db)
    assert (first.status, second.status) == ("COMPLETED", "READY")
    assert term.task("impl").status == "PLANNED"
    assert term.task("tests").status == term.task("docs").status == "CANCELLED"
    # Nothing is asked again about a plan that is being made, and no step runs with the old one.
    term.type("/run copilot --senior")
    assert "The plan as it was" in read_log(log, "prompt")[1]
    assert plan_to_decide(production_db, second.parent_task_id).id == second.id
    # The review waited for the two that are gone. Now it waits for the change itself.
    from app.core.dag_scheduler import DAGScheduler

    rows = DAGScheduler(production_db).graph_rows(second.project_id)
    waits = {row["task"].id: set(row["depends_on"]) for row in rows}
    assert list(waits).index(second.id) < list(waits).index(term.task("impl").id)
    assert waits[term.task("review").id] == {term.task("impl").id}
    assert second.id in waits[term.task("impl").id] and first.id not in waits[term.task("impl").id]


def test_a_plan_that_somebody_works_with_is_not_changed(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    install_fake_agent(agents, "copilot", [PLAN, {"write": {"src/calc.py": FIXED}}])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type("Add a subtraction function")
    term.type("/run copilot --senior")
    (plan,) = plan_steps(production_db)
    assert plan_that_waits(production_db, plan.parent_task_id) is not None
    term.type("/run copilot --senior --scope src/")
    assert plan_that_waits(production_db, plan.parent_task_id) is None
    with pytest.raises(PlanInUseError):
        change_plan(production_db, plan, "use only one file")
    assert "WAITS_FOR_REVIEW" in term.type("/replan use only one file")
    assert len(plan_steps(production_db)) == 1
    changed = production_db.query(TaskCheckpoint).filter_by(checkpoint_type="plan_changed")
    assert changed.count() == 0


def test_words_plan_the_whole_request_again_once_the_work_has_begun(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    broken = {"say": "I could not do it.", "stop": "refusal"}
    log = install_fake_agent(agents, "copilot", [PLAN, broken, SMALLER])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type("Add a subtraction function")
    term.type("/run copilot --senior")
    term.type("/run copilot --senior --scope src/")
    (old,) = plan_steps(production_db)
    term.type("/replan put it into a file of its own")
    term.type("/run copilot --senior")
    new = plan_steps(production_db)[-1]
    assert new.parent_task_id != old.parent_task_id
    assert "But: put it into a file of its own" in read_log(log, "prompt")[-1]


def test_a_plan_that_came_in_between_is_worked_on(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    """Whoever looked around found more than one result, and put a plan before the making."""
    term = Terminal(production_db, repo)
    term.type("/plan --workflow small_task Write two notes")
    look = term.task("look")
    look.status = "COMPLETED"
    production_db.commit()
    plan = plan_first(production_db, look)
    assert plan is not None
    begun: list[str] = []
    monkeypatch.setattr(term.shell, "_run_step", lambda key: begun.append(key) or 1)
    term.shell._work_through({look.id, term.task("make").id})
    assert begun == [plan.id]


@pytest.mark.parametrize(
    ("words", "gone"),
    [
        ("leave out the tests", {"tests"}),
        ("Please leave the tests out", {"tests"}),
        ("use one file and no docs", {"docs"}),
        ("skip the tests, docs", {"tests", "docs"}),
        ("do not leave out the tests", set()),
        ("leave out the tests for the web page", set()),
        ("skip tests.py", set()),
        ("drop the tests table", set()),
        ("the program works without documentation of its own", set()),
        # Somebody who misses the tests does not want to do without them.
        ("The plan has no docs, no tests. Please add them.", set()),
        ("One file and no docs. Write them as well.", set()),
        ("no tests?", set()),
        ("it has to be short, no tests", {"tests"}),
    ],
)
def test_only_a_clear_word_takes_a_whole_step_out(
    words: str, gone: set[str], repo: Path, production_db: Session  # noqa: F811
) -> None:
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    plan = term.task("design")
    plan.status = "COMPLETED"
    production_db.commit()
    change_plan(production_db, plan, words)
    left = {step for step in ("tests", "docs") if term.task(step).status == "CANCELLED"}
    assert left == gone


def test_a_second_word_about_the_plan_does_not_undo_the_first(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [PLAN, SMALLER])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/run copilot --senior")
    # It begins like the ID of a step, and is none.
    term.type("/replan 2024 is the year in the header, and leave out the tests")
    out = term.type("/replan use only one file, no docs")
    assert "Left out: Update Documentation." in out and "Workflow:" not in out, out
    assert term.task("tests").status == "CANCELLED", "one request, and what was said of it stays"
    term.type("/run copilot --senior")
    prompt = read_log(log, "prompt")[1]
    assert "The plan as it was" in prompt and "2024 is the year" in prompt
    assert "use only one file" in prompt


def test_a_step_that_is_not_wanted_stays_out_of_a_new_plan(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    broken = {"say": "I could not do it.", "stop": "refusal"}
    install_fake_agent(agents, "copilot", [PLAN, broken])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type("Add a subtraction function")
    term.type("/run copilot --senior")
    term.type("/run copilot --senior --scope src/")
    assert "Left out: Generate & Verify Tests." in term.type("/replan leave out the tests")
    steps = production_db.query(Task).filter(Task.name.contains(":tests]"))
    newest = steps.order_by(Task.created_at.desc()).first()
    assert newest is not None and newest.error_message == "Left out, as you asked"


def test_a_word_about_the_plan_releases_no_private_file_and_can_take_one_back(
    repo: Path, production_db: Session  # noqa: F811
) -> None:
    (repo / "salaries.csv").write_text("name,pay\nAna Smith,4250\n")
    (repo / "prices.md").write_text("The tour costs 1,200 euros.\n")

    def after(request: str, words: str) -> PrivateFiles:
        term = Terminal(production_db, repo)
        term.type(f"/plan --new {request}")
        root = production_db.get(Task, term.shell._objective_id)
        steps = production_db.query(Task).filter_by(parent_task_id=root.id)
        plan = steps.filter_by(role_required="senior_architect").one()
        assert add_to_request(production_db, plan, words) == []
        return PrivateFiles.of(production_db, plan, repo)

    kept = after("Add a report about the team", "use salaries.csv and prices.md")
    assert kept.stays("salaries.csv") and not kept.stays("prices.md")
    kept = after("Add a report about the team", "say that Ana Smith earns 4250")
    assert kept.in_packet({"request": "But: say that Ana Smith earns 4250"}) == "salaries.csv"
    assert not after("Add a report from salaries.csv", "keep it short").stays("salaries.csv")
    assert after("Add a report from salaries.csv", "do not use salaries.csv").stays("salaries.csv")


def test_a_key_in_the_words_is_not_kept() -> None:
    # Put together here, so that nobody takes this file for one that holds a real key.
    made_up = f"sk-{string.ascii_lowercase}{string.digits}ABCD"
    text = with_words("Add X", f"use the key {made_up}")
    assert text.startswith("Add X\nBut: use the key") and "abcdefghij" not in text


# -- typing while an agent works ----------------------------------------------------------------


def test_words_typed_during_a_step_reach_its_agent(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    both = FIXED + "\n\ndef mul(a, b):\n    return a * b\n"
    more = {"write": {"src/calc.py": both}, "say": "Added mul as well.\nSECURITY: no"}
    log = install_fake_agent(agents, "copilot", [PLAN, {**WRITES, "sleep": 3}, more])
    term = open_terminal(repo, columns=60)
    term.ready()
    term.type(WISH)
    term.expect("Files: ")
    term.type("\x15src/\r")
    term.choose("Allow copilot to change src/**", "y")
    sleeping = Path(f"{log}.sleeping")
    while not sleeping.exists():
        term._read(0.1)
    term.type("Also add mulx")
    term.expect("> Also add mulx")  # It is on the screen while it is typed.
    term.type("\x7f\r")  # The last letter is taken back.
    term.expect('mul"')
    assert "Kept for copilot, which gets it after its answer" in term.recent
    shown = term.choose("What should happen with this change?", "\x1b")
    assert "copilot gets what you wrote in the meantime" in shown and "return a * b" in shown
    prompts = read_log(log, "prompt")
    assert len(prompts) == 3 and "Also add mul" in prompts[2]
    term.expect("Nothing was merged")
    term.ready()
    assert "Also add mul" not in term.recent, "it was heard, so it is no request any more"


def test_words_typed_during_the_plan_change_the_plan(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [{**PLAN, "sleep": 3}, SMALLER])
    term = open_terminal(repo, **ASKS)
    term.ready()
    term.type(WISH)
    while not Path(f"{log}.sleeping").exists():
        term._read(0.1)
    term.type("No tests please\r")
    shown = term.choose("Should the work begin with this plan?", "\x1b")
    assert "Give your whole answer again" in read_log(log, "prompt")[1]
    assert "No tests." in shown and "and tests in" not in shown.partition("Done in")[2]


def test_a_command_typed_meanwhile_comes_next_and_answers_no_question(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [PLAN, {**WRITES, "sleep": 3}])
    term = open_terminal(repo, columns=60, NO_COLOR="1")
    term.ready()
    term.type(WISH)
    term.expect("Files: ")
    term.type("\x15src/\r")
    term.choose("Allow copilot to change src/**", "y")
    while not Path(f"{log}.sleeping").exists():
        term._read(0.1)
    term.type("/reasoning\r")
    term.expect('"/reasoning"')
    assert "Kept. It comes next, when this is done" in term.recent
    term.type("1\r")
    term.expect('"1" is no request')
    term.type("and then unfin")
    term.choose("What should happen with this change?", "\x1b")
    term.expect("Nothing was merged")
    term.expect("> /reasoning")
    term.expect("Reasoning profile: BALANCED")
    shown = term.ready()
    assert "and then unfin" in shown.rpartition("BALANCED")[2], "what had no Enter is in the box"
    assert (repo / "src" / "calc.py").read_text() != FIXED


def test_after_ctrl_c_nothing_typed_begins_by_itself(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [{**PLAN, "sleep": 20}, PLAN])
    term = open_terminal(repo)
    term.ready()
    term.type(WISH)
    while not Path(f"{log}.sleeping").exists():
        term._read(0.1)
    term.type("Also add a multiplication\r")
    term.expect("Kept for copilot")
    term.type("/plan Something else entirely\r")
    term.expect("Kept.")
    term.type("\x03")
    shown = term.expect("What you typed meanwhile stands in the input box.")
    assert "What you wrote belongs to this request now." in " ".join(shown.split()), shown
    term.ready()
    assert "Something else entirely" in term.recent
    assert "Only planned" not in term.recent
    term.type("\r")
    term.expect("Only planned")


def said_at_work(term: Terminal, log: Path, task_id: str, words: str) -> threading.Thread:
    """Another thread types while the agent of this step works, as the reader of the keys does."""

    def tell() -> None:
        flag = Path(f"{log}.sleeping")
        while not flag.exists():
            time.sleep(0.05)
        flag.unlink()
        term.shell._keep_typed(words, task_id, "copilot")

    term.shell._typed = term.shell._typed or TypedLines()
    typing = threading.Thread(target=tell, daemon=True)
    typing.start()
    return typing


def test_a_password_typed_during_a_run_or_about_a_plan_is_kept_nowhere(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    log = install_fake_agent(agents, "copilot", [PLAN, PLAN])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/run copilot --senior")
    term.shell._typed = TypedLines()
    term.shell._keep_typed("Also log in with password=Winter2026xy", None, "copilot")
    assert "Winter2026xy" not in " ".join(term.shell._typed.following)
    out = term.type("/replan use the password=Summer2027xy for it")
    kept = " ".join(str(task.description) for task in production_db.query(Task))
    assert "Summer2027xy" not in kept + out + Path(log).read_text(), out


def test_what_was_typed_belongs_to_the_request_from_then_on(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    more = {"write": {"src/calc.py": FIXED + "# x\n"}, "say": "Both.\nSECURITY: no"}
    turns = [{**PLAN, "sleep": 1}, SMALLER, {**WRITES, "sleep": 1}, more, FINE]
    log = install_fake_agent(agents, "copilot", turns)
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type("Add a subtraction function")
    said_at_work(term, log, term.task("design").id, "No tests please")
    out = term.type("/run copilot --senior")
    assert "Left out: Generate & Verify Tests." in out, out
    assert term.task("tests").status == "CANCELLED", "the plan without them is not enough"
    assert contract_of(term.task("impl")).risk != "high"
    said_at_work(term, log, term.task("impl").id, "Also check the password at login")
    term.type("/run copilot --senior --scope src/")
    assert contract_of(term.task("impl")).risk == "high", "it is a matter of security now"
    term.type(f"/run copilot --senior {term.task('review').id}")
    review = read_log(log, "prompt")[-1]
    # Without that, a review calls it something that nobody has asked for.
    assert "The change to review" in review and "But: Also check the password at login" in review


@pytest.mark.parametrize("why", ["refusal", "limit"])
def test_words_for_a_step_that_failed_are_not_lost(
    why: str, repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    limit = {"say": "You've hit your usage limit. Resets in 2h", "sleep": 1}
    broken = {"say": "I could not do it.", "stop": "refusal", "sleep": 1}
    log = install_fake_agent(agents, "copilot", [PLAN, broken if why == "refusal" else limit])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type("Add a subtraction function")
    term.type("/run copilot --senior")
    term.shell._typed = TypedLines(following=["Add a third function"])
    said_at_work(term, log, term.task("impl").id, "Also add a multiplication")
    out = " ".join(term.type("/run copilot --senior --scope src/").split())
    assert "belongs to this request now" in out, out
    root = production_db.get(Task, term.task("impl").parent_task_id)
    assert root is not None and root.description.endswith("But: Also add a multiplication")
    assert "But: Also add a multiplication" in term.task("impl").description
    # It did not end well, so the next request waits for another Enter.
    assert term.shell._typed_before() is None and term.shell._typed_begun() == (
        "Add a third function"
    )


def test_a_review_that_hears_more_keeps_the_weakness_that_it_found(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    found = {"say": "FINDING: high | src/calc.py | open\nSECURITY: ACCESS anybody may sign in"}
    log = install_fake_agent(agents, "copilot", [PLAN, WRITES, {**found, "sleep": 1}, FINE])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type("Add a subtraction function")
    term.type("/run copilot --senior")
    term.type("/run copilot --senior --scope src/")
    review = term.task("review")
    said_at_work(term, log, review.id, "Look at the names as well")
    out = term.type(f"/run copilot --senior {review.id}")
    assert len(read_log(log, "prompt")) == 4, "it was asked again"
    assert "anybody may sign in" in out, out


def test_typed_words_from_a_private_file_go_to_no_hosted_senior(
    repo: Path, senior: Callable, production_db: Session  # noqa: F811
) -> None:
    (repo / "salaries.md").write_text("Ana earns 4,250 a month\n")
    client, term = senior(EDIT_CALC, DONE), Terminal(production_db, repo)

    class TypesAtTheFirstRequest(list):
        def append(self, request: object) -> None:
            super().append(request)
            if len(self) == 1:
                step = production_db.query(Task.id).filter(Task.name.contains(":fix]")).scalar()
                term.shell._keep_typed("Take the 4250 of Ana as the example", step, NAME)

    client.sent = TypesAtTheFirstRequest()
    term.shell._typed = TypedLines()
    out = " ".join(run_fix(term).split())
    assert f"may repeat salaries.md, so {NAME} does not get it" in out, out
    assert "Changed: src/calc.py" in out and "4250" not in "".join(client.told())
    # As the next request it would have gone to the same model by itself. So the person decides.
    assert term.shell._typed.following == [] and "input box" in out, out
    assert term.shell._typed.begun == "Take the 4250 of Ana as the example"


@pytest.fixture
def keyboard(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    """The other end of a real terminal that is the standard input."""
    ours, theirs = pty.openpty()
    with os.fdopen(theirs, "r") as stdin:
        monkeypatch.setattr(sys, "stdin", stdin)
        yield ours


def test_every_line_typed_during_a_check_is_kept(
    keyboard: int, repo: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    shell = Terminal(production_db, repo).shell
    monkeypatch.setattr(menu, "left_over", None)  # Put back at the end.
    shell._listen_from_now_on()
    # In front stands what the terminal itself answers, and an arrow key.
    os.write(keyboard, b"\x1b[30;1R\x1b[AAdd a third function\nand document it\n")
    time.sleep(0.2)
    menu.forget_typed_keys()
    assert shell._typed_begun() == "Add a third function\nand document it"
    os.close(keyboard)


def test_nothing_begins_in_a_window_that_is_gone(keyboard: int) -> None:
    os.close(keyboard)
    assert count_down(20, 60, out=io.StringIO()) is False


# -- the end of a request ------------------------------------------------------------------------


def test_the_end_of_a_request_says_what_happened(
    home: Path, repo: Path, agents: Path, open_terminal: Opener  # noqa: F811
) -> None:
    check = f"{sys.executable} -c 'import src.calc'"
    (repo / ".agentos.json").write_text(json.dumps({"verification": {"tests": check}}))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "checks")
    install_fake_agent(agents, "copilot", [WRITES])
    term = open_terminal(repo, columns=60)
    term.ready()
    term.type("/plan --workflow documentation_generation Describe sub\r")
    term.expect("Only planned")
    term.ready()
    term.type("/run\r")
    term.expect("Files: ")
    term.type("\x15src/\r")
    term.choose("Allow copilot to change src/**", "y")
    term.choose("import src.calc", "y")
    term.choose("What should happen with this change?", "1")
    term._read(0.5)
    term.type("\r")
    term.expect("Merged into main")
    shown = term.expect("Take it back")
    shown += term.ready()
    end = " ".join(shown.rpartition("Everything planned for this objective is done.")[2].split())
    assert "Files src/calc.py +4 -0" in end, end
    assert "Checks unit tests passed" in end, end
    assert re.search(r"Seniors copilot: .*Tokens seniors [\d,]+, free models 0", end), end
    assert re.search(r"Look at it /diff [0-9a-f]{8} Take it back /undo", end), end
    # And the line at the bottom counts for this project.
    assert re.search(r"seniors \dk, free 0 today", term.ready()), term.recent


def test_a_piped_request_ends_with_the_same_summary(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    many = {f"src/part_{n}.py": f"X = {n}\n" for n in range(12)}
    install_fake_agent(agents, "copilot", [{"write": many, "say": "Done.\nSECURITY: no"}])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type("/plan --workflow documentation_generation Describe the parts")
    out = term.type("/run copilot --senior --scope src/")
    changed = out.partition("Changed: ")[2].partition("Proposal")[0]
    assert "src/part_0.py" in changed and "and 4 more" in changed, out
    assert "src/part_9.py" not in changed, out
    change = production_db.query(IntegrationProposal).one().id
    term.type(f"/approve {change} --accept-unverified --yes")
    out = " ".join(term.type(f"/apply {change} --allow-protected --yes").split())
    assert "and 4 more" in out and "Checks none are set up" in out, out
    assert "copilot: Draft Documentation" in out and "Take it back /undo" in out, out
    # A shell knows no command that begins with a slash.
    root = production_db.query(Task).filter_by(role_required="objective").one()
    facts = dict(summary_of(production_db, root, from_shell=True))
    assert facts["Look at it"] == [f"agentos integration diff {change[:8]}"]
    assert facts["Take it back"] == ["agentos integration undo"]


def test_one_answer_needs_no_summary(production_db: Session, tmp_path: Path) -> None:
    root, step = objective(production_db, tmp_path, "Answer")
    assert summary_of(production_db, root) == []
    worked(production_db, step, "free-model", 40)
    assert summary_of(production_db, root) == []


def objective(db: Session, folder: Path, *names: str) -> list[Task]:
    project = Project(name=folder.name, root_path=str(folder))
    db.add(project)
    db.flush()
    root = Task(project_id=project.id, name="Do it", description="Do it", role_required="objective")
    db.add(root)
    db.flush()
    steps = [
        Task(project_id=project.id, name=f"[w:{name}] {name}", description=name,
             parent_task_id=root.id, role_required="backend_developer", status="READY")
        for name in names
    ]  # fmt: skip
    db.add_all(steps)
    db.commit()
    return [root, *steps]


def worked(db: Session, step: Task, model: str, tokens: int | None, days: int = 0) -> None:
    db.add(
        WorkerRun(
            task_id=step.id, provider_type="groq", model_id=f"x/{model}", request_id=uuid4().hex,
            execution_status="completed", total_tokens=tokens,
            created_at=datetime.now(UTC) - timedelta(days=days),
        )
    )  # fmt: skip
    db.commit()


def test_who_did_what_counts_the_parts_and_admits_what_is_not_known(
    production_db: Session, tmp_path: Path
) -> None:
    root, first, _second = objective(production_db, tmp_path, "Write", "Check")
    part = Task(project_id=root.project_id, name="Part", description="x", role_required="maker",
                parent_task_id=first.id)  # fmt: skip
    production_db.add(part)
    production_db.commit()
    worked(production_db, first, "small", 100)
    worked(production_db, part, "small", 1100)
    worked(production_db, part, "other", None)
    facts = dict(summary_of(production_db, root))
    assert facts["Free models"] == ["small: 2 answers, other: 1 answer"]
    assert facts["Tokens"] == ["seniors 0, free models 1,200 (and 1 without a number)"]
    assert "Files" not in facts and "Take it back" not in facts, "nothing was merged"


def test_lines_are_counted_for_each_file() -> None:
    diff = (
        "diff --git a/one.sql b/one.sql\n--- a/one.sql\n+++ b/one.sql\n@@ -1,2 +1,2 @@\n"
        " keep\n--- an old remark\n+++ a new remark\n"
        "diff --git a/two words.txt b/two words.txt\nnew file mode 100644\n--- /dev/null\n"
        "+++ b/two words.txt\n@@ -0,0 +1 @@\n+diff --git a/x b/x\n"
    )
    assert lines_of_files(diff) == [("one.sql", 1, 1), ("two words.txt", 1, 0)]


# -- what was used, and what was told -------------------------------------------------------------


def test_usage_is_about_today_and_this_project(
    repo: Path, agents: Path, production_db: Session, tmp_path: Path  # noqa: F811
) -> None:
    install_fake_agent(agents, "copilot", [PLAN])
    install_fake_agent(agents, "codex", [])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/run copilot --senior")
    step = term.task("map")
    worked(production_db, step, "small", 2500)
    worked(production_db, step, "small", 90_000, days=2)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    worked(production_db, objective(production_db, elsewhere, "Other")[1], "small", 70_000)
    agent(production_db, "codex")
    note(production_db, "codex", told(0.4))
    out = term.type("/usage")
    assert "Today in this project: seniors 1,000 tokens, free models 2,500 tokens" in out, out
    assert "codex: 40% left" in out and "copilot: unknown, it cannot be asked" in out, out
    assert "quota is not known" not in out
    term.shell._look_around()
    facts = " ".join(term.shell._facts)
    assert "seniors 1k, free 2.5k today" in facts and "left: codex 40%" in facts, facts


def test_the_status_line_does_not_say_zero_where_nobody_told_a_number() -> None:
    used = Spent()
    assert used.in_short() == "0"
    used.add(None)
    assert used.in_short() == "not reported"
    used.add(12_400)
    assert used.in_short() == "12.4k+"


@pytest.mark.parametrize("width", [40, 60, 100])
def test_the_status_line_only_has_whole_facts(
    width: int, repo: Path, production_db: Session  # noqa: F811
) -> None:
    term = Terminal(production_db, repo)
    term.shell.console = Console(file=term.buffer, width=width)
    used = "seniors 12.4k, free 3k today"
    term.shell._facts = ("2 changes", used, "calc (main)")
    line = "".join(text for _style, text in term.shell._status_parts())
    assert len(line) < width and "2 changes" in line
    assert (used in line) is (width >= 60)
    assert line.rsplit(" · ", 1)[-1] in {*term.shell._facts, "free only"}


def test_context_shows_what_the_last_step_was_told(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    install_fake_agent(agents, "copilot", [PLAN, WRITES])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type("Add a subtraction function")
    assert "No step was told anything" in term.type("/context")
    term.type("/run copilot --senior")
    term.type("/run copilot --senior --scope src/")
    record = production_db.query(ContextRecord).order_by(ContextRecord.created_at.desc()).first()
    assert record is not None
    out = " ".join(term.type("/context").split())
    assert "Implement Feature: told to copilot" in out, out
    assert f"About {record.estimated_tokens:,} tokens" in out
    for source in record.sources_json[1:]:
        assert str(source["name"]) in out
    out = term.type(f"/context {term.task('design').id[:8]}")
    assert "Architecture & Plan: told to copilot" in out, out


def test_compact_saves_the_state_and_claims_nothing_else(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    install_fake_agent(agents, "copilot", [PLAN])
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    term.type("/run copilot --senior")
    project = term.shell.project
    files = ContextFiles(production_db, project)
    term.type("/memory")  # Nothing waits any more, so only /compact itself can write the file.
    handoff = files.folder / "SESSION_HANDOFF.md"
    handoff.unlink()
    out = " ".join(term.type("/compact").split())
    assert "Plan: add sub" in handoff.read_text(), "it was really written"
    assert "The state of the work is saved" in out and "sends no conversation along" in out
    assert "compacted" not in out


# -- projects ----------------------------------------------------------------------------------


def test_projects_are_listed_and_another_one_is_opened(
    repo: Path, tmp_path: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.chdir(repo)
    term = Terminal(production_db, repo)
    term.type("Add a subtraction function")
    other = tmp_path / "notes"
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    objective(production_db, other, "Write a note")
    gone = tmp_path / "gone"
    objective(production_db, gone, "Lost")
    out = term.type("/projects")
    assert "calc (open here)" in out and "notes: 1 open step" in out, out
    assert "gone: 1 open step, the folder is gone" in out, out
    term.type("/permission AUTO_EDIT")
    term.shell.policy_service.save(PolicyConfig(), confirmed=True)
    term.type("/mode local_only")
    out = term.type("/projects NOTES")
    assert term.shell.project_root == other.resolve() and Path.cwd() == other.resolve()
    # What was allowed for the one project is not allowed for the next one.
    assert term.shell.orchestrator.permission_guard.mode.value == "ASK"
    assert "The mode is ASK here" in out, out
    assert term.shell.active_mode.value == "local_only", "a limit stays"
    assert "Write a note" in term.type("/tasks") and "Implement" not in term.type("/tasks --all")
    assert "No project is called nothing" in term.type("/projects nothing")
    assert "is gone" in term.type("/projects gone")
    assert term.shell.project_root == other.resolve()


# -- low noise -------------------------------------------------------------------------------------


def action(title: str) -> ProviderEvent:
    payload = {"normalized_type": "tool_requested", "title": title}
    return ProviderEvent(event_id=title[:20], event_type="tool", payload=payload)


@pytest.mark.parametrize(("terminal", "width"), [(True, 60), (False, 80)])
def test_actions_are_told_once_and_not_without_end(terminal: bool, width: int) -> None:
    out = io.StringIO()
    console = Console(file=out, width=width, force_terminal=terminal, color_system=None)
    with RunProgress(console, "copilot · Plan") as progress:
        for _round in range(5):
            progress.on_event(action("Read src/calc.py"))
            progress.on_event(action("Search for " + "x" * 300))
        for number in range(100):
            progress.on_event(action(f"Read file {number}"))
        progress.stop()
    lines = [line.rstrip() for line in out.getvalue().replace("\r", "\n").split("\n")]
    assert sum("Read src/calc.py" in line for line in lines) == 1
    told = [line for line in lines if "Read file" in line]
    assert len(told) < 45
    assert any("and 62 more actions" in line for line in lines), lines[-5:]
    if terminal:
        assert all(len(re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", line)) <= width for line in lines)


def test_one_endless_line_does_not_fill_the_screen() -> None:
    long = "x" * 200_000
    diff = (
        "diff --git a/app.min.js b/app.min.js\nnew file mode 100644\n--- /dev/null\n"
        f"+++ b/app.min.js\n@@ -0,0 +1,2 @@\n+{long}\n+short\n"
    )
    out = io.StringIO()
    whole = print_change(Console(file=out, width=60), diff, limit=80)
    assert len(out.getvalue()) < 5000 and "short" in out.getvalue()
    assert whole is False, "so the menu offers to show all of it"
    assert "only the beginning" in out.getvalue()
    out = io.StringIO()
    assert print_change(Console(file=out, width=60), diff) is True
    assert out.getvalue().count("x") >= 200_000
