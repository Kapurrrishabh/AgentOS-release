# ruff: noqa: F811 - fixtures of other test files are used by name
"""The ladder: one strong free model does the whole task, a senior comes only after a yes."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from app.database.models import (
    Artifact,
    IntegrationProposal,
    Message,
    TaskCheckpoint,
    Workspace,
)
from app.database.models import Session as SessionRow
from app.delegation.patch import Edit, PatchError, PatchProposal, new_contents
from app.inference.free_models import approve_models
from app.inference.registry import InferenceModelRegistry
from app.routing.evidence import Strategy
from app.routing.strategy import choose
from app.routing.work_type import Profile, Work
from app.services import whole_task
from app.services.coding_run_service import MAY_BE_SENT, CodingRunService
from app.services.quality import own_tests_passed
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_api_seniors import (  # noqa: F401
    ADD,
    NAME,
    SUB,
    Clock,
    Overloaded,
    Senior,
    clock,
    senior,
)
from app.tests.test_better_and_cheaper import GOOD, _with_checks
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_free_models import hosted
from app.tests.test_k_tree import with_a_person
from app.tests.test_orchestration import plan_step
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_senior_handover import said, used
from app.tests.test_workflow_end_to_end import Terminal, agents, git, repo  # noqa: F401

FIX = "Fix the crash in subtraction in calc.py"
BAD_SUB = SUB.replace("a - b", "b - a")


def files(**texts: str) -> str:
    """An answer in the form that was asked for. ``src__calc_py`` is src/calc.py."""
    return "\n".join(
        f"FILE: {name.replace('__', '/').replace('_py', '.py').replace('_md', '.md')}\n"
        f"```\n{text.rstrip()}\n```\nEND FILE"
        for name, text in texts.items()
    )


PLACES = (
    "app.inference.free_models", "app.inference.requests_left", "app.routing.strategy",
    "app.tui.ladder",
)  # fmt: skip
KEPT = ("app.inference.free_models", "app.tui.shell")  # Who does whole tasks and nothing else.


def strong_ones(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    for place in PLACES:
        monkeypatch.setattr(f"{place}.DOES_IT_ALONE", names)
    for place in KEPT:
        monkeypatch.setattr(f"{place}.ONLY_WHOLE_TASKS", names)
ALL = files(src__calc_py=SUB, tests__test_sub_py=GOOD)
WRONG = files(src__calc_py=BAD_SUB, tests__test_sub_py=GOOD)


def begun(log: Path) -> int:
    """How often a senior was started."""
    return len(read_log(log, "argv")) if log.exists() else 0


def cut_off() -> SimpleNamespace:
    message = SimpleNamespace(content="FILE: src/calc.py\n```\ndef add", tool_calls=None)
    usage = SimpleNamespace(prompt_tokens=900, completion_tokens=100, total_tokens=1000)
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="length")], usage=usage
    )


@pytest.fixture
def ladder(
    repo: Path, agents: Path, senior, production_db: Session, monkeypatch: pytest.MonkeyPatch
):  # noqa: ANN201
    """A window on the ladder, whose free model gives these answers and whose person says yes."""
    strong_ones(monkeypatch, NAME)
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: True)
    _with_checks(repo)

    def start(*answers: object, picks: str | None = None) -> tuple[Terminal, Senior, list[str]]:
        client = senior(*answers)
        term, asked = Terminal(production_db, repo), []
        term.monkeypatch = monkeypatch
        with_a_person(term, monkeypatch, [True] * 9)
        if picks is not None:
            monkeypatch.setattr(
                "app.tui.prompt.TerminalPromptDriver.is_interactive", lambda _self: True
            )

            def pick(question: str, choices: list, **_more: object) -> str:
                asked.extend(f"{item.value}: {item.label}" for item in choices)
                return picks

            monkeypatch.setattr("app.tui.shell.choose", pick)
        term.type("/permission AUTO_EDIT")
        term.type("/strategy ladder")
        return term, client, asked

    return start


# -- one answer --------------------------------------------------------------------------------


def test_a_whole_task_takes_one_request_and_no_senior(
    ladder, agents: Path, production_db: Session, repo: Path
) -> None:
    log = install_fake_agent(agents, "copilot", [EDIT])
    term, client, _ = ladder(ALL)
    out = said(term, FIX)
    assert "LADDER" in out and "no senior credit if the free model solves it" in out, out
    out = said(term, "/run --scope src/,tests/")
    assert "did the whole task in 1 answer" in out and "No senior has read it" in out, out
    assert len(client.sent) == 1 and used(production_db) == [NAME]
    assert begun(log) == 0, "no senior was started"
    [message] = client.told()
    # The words that were measured, the request, and the files of the project.
    assert message.startswith("You are an experienced engineer and editor. You do the whole task")
    assert f"The request:\n{FIX}" in message and f"--- src/calc.py ---\n{ADD}" in message
    assert message.endswith("Only files that are new or that change.")
    assert [call["messages"][0]["role"] for call in client.sent] == ["user"], "no other rules"
    change = production_db.query(IntegrationProposal).one()
    assert "+def sub" in change.diff_text and "test_sub" in change.diff_text
    assert (repo / "src" / "calc.py").read_text() == ADD, "nothing is merged without a yes"


def test_an_answer_without_one_whole_file_is_asked_for_once_more(
    ladder, production_db: Session
) -> None:
    term, client, _ = ladder(cut_off(), ALL)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "did the whole task in 2 answers" in out, out
    first, second = client.told()
    assert second.startswith(first) and "def add\n" not in second, "the half file is not used"


@pytest.mark.parametrize("finish", ["length", "stop"])
def test_only_the_rest_of_a_long_answer_is_asked_for(finish: str, ladder) -> None:
    """The largest measured program ended in its last test file, and nobody had noticed."""
    half = cut_off()
    half.choices[0].finish_reason = finish
    half.choices[0].message.content = (
        f"{files(src__calc_py=SUB)}\nFILE: tests/test_sub.py\n```\nimport sys\nsys.pa"
    )
    term, client, _ = ladder(half, files(tests__test_sub_py=GOOD))
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "cut off in the middle of tests/test_sub.py" in out, out
    assert "did the whole task in 2 answers" in out and "The tests pass" in out, out
    rest = client.told()[1]
    assert "Give what is missing for the whole request" in rest and "return a - b" in rest


def test_two_answers_that_cannot_be_used_end_it(ladder, production_db: Session, repo: Path) -> None:
    term, client, _ = ladder(cut_off(), "I cannot do that.", ALL)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "did not solve it" in out and "The step waits" in out, out
    assert len(client.sent) == 2 and used(production_db) == [NAME]
    assert production_db.query(IntegrationProposal).count() == 0
    assert plan_step(production_db, "change").status in {"READY", "QUEUED"}


def test_a_file_that_was_not_shown_is_not_replaced(ladder, repo: Path) -> None:
    (repo / "data.csv").write_text("a,b\n" * 20_000)
    git(repo, "add", "data.csv")
    git(repo, "commit", "-m", "data")
    term, client, _ = ladder(files(data_csv="").replace("data_csv", "data.csv"), ALL)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/,data.csv")
    first, second = client.told()
    assert "data.csv" in first and "a,b\na,b" not in first and "Do not write them anew" in first
    assert "replaces files that you have not seen: data.csv" in second, second[-400:]
    assert "did the whole task in 2 answers" in out, out


HELPER = files(src__calc_py=SUB, tests__test_sub_py=GOOD, tests__conftest_py="import sys\n")


def test_a_person_may_let_in_the_helper_of_the_tests(ladder, production_db: Session) -> None:
    """Two of ten recorded programs had one, and nothing of them was used because of it."""
    term, client, _ = ladder(HELPER)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "did the whole task in 1 answer" in out and len(client.sent) == 1, out
    assert "conftest.py" in production_db.query(IntegrationProposal).one().diff_text


def test_nobody_else_lets_it_in(ladder, monkeypatch: pytest.MonkeyPatch) -> None:
    term, client, _ = ladder(HELPER, ALL)
    monkeypatch.setattr(
        "app.tui.shell._confirm_tui_ask_action", lambda text: "conftest.py" not in text
    )
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "did the whole task in 2 answers" in out, out
    assert "tests/conftest.py may not be changed by a free model" in client.told()[1]


@pytest.mark.parametrize(
    "name", ["conftest.py", "src/conftest.py", "tests/setup.py", "tests/CLAUDE.md", "tests/tox.ini"]
)
def test_other_files_that_run_by_themselves_stay_out(tmp_path: Path, name: str) -> None:
    """Also if somebody had let them in by name."""
    patch = PatchProposal(edits=[Edit(path=name, new_text="x = 1\n")])
    with pytest.raises(PatchError, match="steers|obey"):
        new_contents(tmp_path, patch, ("**",), frozenset({name}))


def test_a_link_to_such_a_helper_stays_out(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "conftest.py").write_text("x = 1\n")
    (tmp_path / "tests" / "helpers.py").symlink_to("conftest.py")
    edit = Edit(path="tests/helpers.py", old_text="x = 1", new_text="x = 2")
    with pytest.raises(PatchError):
        new_contents(
            tmp_path, PatchProposal(edits=[edit]), ("**",), frozenset({"tests/conftest.py"})
        )


# -- the tests ---------------------------------------------------------------------------------


def test_tests_that_fail_go_back_once_and_the_repair_counts(
    ladder, production_db: Session
) -> None:
    term, client, _ = ladder(WRONG, files(src__calc_py=SUB))
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "A test failed" in out and "did the whole task in 2 answers" in out, out
    assert "The tests pass" in out, out
    repair = client.told()[1]
    assert "Your version of the project now:" in repair and "return b - a" in repair
    assert "AssertionError" in repair and "test_a" in repair
    assert "Find out whether the code or a test is wrong" in repair


def test_a_second_failure_leaves_nothing_behind_and_no_senior_starts(
    ladder, agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [EDIT])
    term, client, _ = ladder(WRONG, WRONG.replace("b - a", "a * b"), ALL)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "still fail after one repair" in out and "/run copilot" in out, out
    assert len(client.sent) == 2 and begun(log) == 0, "nobody has said yes to a senior"
    assert production_db.query(IntegrationProposal).count() == 0


def test_the_senior_starts_from_the_project_as_it_was(
    ladder, agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [EDIT])
    term, _client, asked = ladder(WRONG, WRONG.replace("b - a", "a * b"), picks="senior")
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert used(production_db) == [NAME, "copilot"], out
    offer = "Let a senior do it, whichever of yours has room, for about"
    assert any(offer in item and "units" in item for item in asked), asked
    assert any(item.startswith("again:") for item in asked) and asked[-1].startswith("stop:")
    [prompt] = read_log(log, "prompt")
    assert "b - a" not in prompt and "a * b" not in prompt and "test_sub" not in prompt, prompt
    change = production_db.query(IntegrationProposal).one()
    assert "test_sub" not in change.diff_text and "a * b" not in change.diff_text


def test_a_fresh_try_begins_with_the_first_message_again(ladder, production_db: Session) -> None:
    term, client, _ = ladder(WRONG, WRONG.replace("b - a", "a * b"), ALL, picks="again")
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "did the whole task in 1 answer" in out, out
    first, _repair, third = client.told()
    assert first == third


def test_stopping_changes_nothing(ladder, production_db: Session, repo: Path) -> None:
    term, client, _ = ladder(WRONG, WRONG.replace("b - a", "a * b"), picks="stop")
    term.type(FIX)
    term.type("/run --scope src/,tests/")
    assert used(production_db) == [NAME] and len(client.sent) == 2
    assert git(repo, "status", "--porcelain") == ""


def test_a_correction_goes_to_the_free_model_again(ladder, production_db: Session) -> None:
    again = files(src__calc_py=SUB.replace("def sub(a, b)", "def sub(a, b=1)"))
    term, client, _ = ladder(ALL, again)
    term.type(FIX)
    term.type("/run --scope src/,tests/")
    [change] = production_db.query(IntegrationProposal).all()
    term.type(f"/deny {change.id[:8]} The second number should be 1 if nobody gives one")
    term.type(f"/resume {plan_step(production_db, 'change').id[:8]}")
    out = said(term, "/run")
    assert used(production_db) == [NAME, NAME], out
    message = client.told()[1]
    assert "It was looked at, and this has to be put right:" in message
    assert "The second number should be 1" in message and "def sub(a, b):" in message


def test_it_says_how_to_give_a_large_answer_more_room(ladder) -> None:
    term, _client, _ = ladder(cut_off(), cut_off())
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "agentos policy set --whole-task-tokens 100000" in out, out


def test_a_place_that_can_be_attacked_is_named(ladder) -> None:
    risky = 'import sqlite3\n\n\ndef find(db, name):\n    return db.execute(f"SELECT {name}")\n'
    term, _client, _ = ladder(files(src__find_py=risky, tests__test_sub_py=GOOD, src__calc_py=SUB))
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "may reach a database query" in out and "look at that place yourself" in out, out


# -- what a free model never gets --------------------------------------------------------------


def test_private_files_are_neither_sent_nor_named(ladder, repo: Path) -> None:
    (repo / "private").mkdir()
    (repo / "private" / "salaries.csv").write_text("name,salary\nAna,91000\n")
    (repo / "src" / "keys.py").write_text('API_KEY = "sk-live-51H8abcdefghijklmnopqrstuvwx"\n')
    git(repo, "add", ".")
    git(repo, "commit", "-m", "private things")
    term, client, _ = ladder(ALL)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    [message] = client.told()
    assert "91000" not in message and "salaries" not in message
    assert "sk-live" not in message and "keys.py" not in message
    assert "does not get" in out, out


@pytest.mark.parametrize(
    "wish",
    [
        "Add a login with a password and only let admins delete a user",
        "Write a script that sends the patient list to the doctor each morning",
        "Let people pay with a card in shop.py",
    ],
)
def test_what_is_personal_is_not_for_a_free_model(
    wish: str, ladder, agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [EDIT] * 3)
    term, client, _ = ladder(ALL)
    out = said(term, wish)
    assert "no free model on the internet gets it" in " ".join(out.split()), out
    assert "SENIOR" in out and "you chose it" not in out, out
    out = said(term, "/run --scope src/,tests/")
    assert "WAITS_FOR_YOU" in out, out
    assert client.sent == [] and begun(log) == 0, "a senior needs a yes here as well"


def test_the_list_is_shown_once_for_a_project(
    ladder, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    term, client, _ = ladder(ALL, ALL)
    asked: list[str] = []
    monkeypatch.setattr(
        "app.tui.shell._confirm_tui_ask_action", lambda text: asked.append(text) or True
    )
    term.type(FIX)
    term.type("/run --scope src/,tests/")
    lists = [text for text in asked if "people at the provider may read" in text]
    assert len(lists) == 1 and "src/calc.py" in lists[0], asked
    assert production_db.query(TaskCheckpoint).filter_by(checkpoint_type=MAY_BE_SENT).count() == 1


def test_without_a_yes_nothing_is_sent(ladder, monkeypatch: pytest.MonkeyPatch) -> None:
    term, client, _ = ladder(ALL)
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _text: False)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert client.sent == [] and "CONFIRMATION_DENIED" in out, out


# -- found by the review: no senior without a yes ---------------------------------------------


@pytest.mark.parametrize("free", [True, False])
def test_a_question_does_not_start_a_senior(
    free: bool, ladder, agents: Path, production_db: Session
) -> None:
    """The window had said "you are asked before a senior starts", and Copilot started at once."""
    log = install_fake_agent(agents, "copilot", [{"say": "It adds them.\n\nSECURITY: none"}])
    term, client, _ = ladder()
    asked: list[object] = []
    term.shell._run_on_free_layer = lambda steps: asked.append(steps) or (
        {step.id for step in steps} if free else set()
    )
    term.type("How does calc.py add two numbers?")
    out = said(term, "/run")
    assert asked, "the free readers come first, as with every other way"
    assert begun(log) == 0 and client.sent == [], out
    assert free or "WAITS_FOR_YOU" in out, out


def test_steps_that_the_person_has_named_wait_for_a_yes_too(
    ladder, agents: Path, production_db: Session
) -> None:
    log = install_fake_agent(agents, "copilot", [{"say": "Plan: add sub."}, EDIT, EDIT, EDIT])
    term, _client, asked = ladder(picks="senior")
    term.shell._run_on_free_layer = lambda _steps: set()
    term.type("/plan --workflow feature_development Add a subtraction function to calc.py")
    term.type("/run")
    assert len([item for item in asked if item.startswith("senior:")]) == 1 and begun(log) == 1
    term.type("/run --scope src/,tests/")
    assert begun(log) == 2 and len(asked) == 2, "one yes counts for the whole request"


def test_an_old_session_does_not_lead_around_the_ladder(
    ladder, agents: Path, production_db: Session
) -> None:
    """``/resume <session>`` began the old dialogue, and when it failed a senior took over."""
    from app.database.models import Session as SessionRow

    log = install_fake_agent(agents, "copilot", [EDIT])
    term, client, _ = ladder(cut_off(), cut_off(), ALL)
    term.type(FIX)
    term.type("/run --scope src/,tests/")
    session = production_db.query(SessionRow).order_by(SessionRow.created_at.desc()).first()
    out = said(term, f"/resume {session.id[:8]}")
    assert "did the whole task in 1 answer" in out and begun(log) == 0, out
    assert client.told()[-1] == client.told()[0]


def test_after_a_senior_was_chosen_the_free_model_does_not_come_back(
    ladder, agents: Path, production_db: Session
) -> None:
    from app.tests.test_senior_handover import QUOTA

    install_fake_agent(agents, "copilot", [{"say": QUOTA}])
    term, client, _ = ladder(WRONG, WRONG.replace("b - a", "a * b"), ALL, picks="senior")
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert used(production_db) == [NAME, "copilot"] and len(client.sent) == 2, out
    assert "No senior agent can do this now" in out, out


def test_a_no_to_sending_files_is_kept(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    term, client, asked = ladder(ALL, picks="stop")
    monkeypatch.setattr("app.services.coding_run_service._has_interactive_terminal", lambda: True)
    monkeypatch.setattr(
        "app.tui.shell._confirm_tui_ask_action", lambda text: "may read what is sent" not in text
    )
    term.type(FIX)
    term.type("/run --scope src/,tests/")
    out = said(term, "/run --scope src/,tests/")
    assert f"You did not want {NAME} to get files of this project" in out, out
    term.type("/strategy senior")
    term.type("/plan --new Fix the wrong total in calc.py")
    out = said(term, "/run --scope src/,tests/")
    assert client.sent == [] and f"/run {NAME} asks you" in out, out


# -- found by the review: nothing private, nothing left behind --------------------------------


def _typed(term: Terminal, text: str) -> None:
    """What a person types while the first version is being tested."""
    from app.services.message_service import FROM_PERSON

    real = CodingRunService._tests_of_whole

    def tests(self, project, task, workspace, paths):  # noqa: ANN001, ANN202
        if self._whole_requests == 1:
            row = self.db.query(SessionRow).filter_by(task_id=task.id).first()
            self.db.add(
                Message(
                    project_id=project.id, task_id=task.id,
                    from_session_id=row.id, to_session_id=row.id,
                    message_type=FROM_PERSON, payload_json={"said": text},
                    delivery_status="pending",
                )
            )  # fmt: skip
            self.db.commit()
        return real(self, project, task, workspace, paths)

    term.monkeypatch.setattr(CodingRunService, "_tests_of_whole", tests)


def test_words_typed_meanwhile_go_into_the_repair_once(ladder, production_db: Session) -> None:
    term, client, _ = ladder(WRONG, files(src__calc_py=SUB))
    _typed(term, "Please write a docstring as well")
    term.type(FIX)
    term.type("/run --scope src/,tests/")
    repair = client.told()[1]
    assert "Added later, and it counts more:\n- Please write a docstring as well" in repair
    assert {row.delivery_status for row in production_db.query(Message)} == {"delivered"}


def test_private_words_typed_meanwhile_stay_here(
    ladder, repo: Path, production_db: Session
) -> None:
    (repo / "private").mkdir()
    (repo / "private" / "salaries.csv").write_text("name,salary\nKovac,91000\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "private")
    term, client, _ = ladder(WRONG, files(src__calc_py=SUB))
    _typed(term, "Kovac is pregnant, so leave her salary out of the example")
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "Kovac" not in "".join(client.told()) and "does not get it" in out, out


def test_files_that_git_ignores_do_not_survive(
    ladder, agents: Path, repo: Path, production_db: Session
) -> None:
    (repo / ".gitignore").write_text("data/\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "ignore")
    install_fake_agent(agents, "copilot", [EDIT])
    more = files(src__data__sample_md="1,2")
    term, client, _ = ladder(f"{WRONG}\n{more}", f"{WRONG.replace('b - a', 'a * b')}\n{more}",
                             picks="senior")  # fmt: skip
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "Git ignores src/data/sample.md, so that is not part of the change" in out, out
    assert "Git ignores these files that you wrote" in client.told()[1]
    assert len(client.sent) == 2, "its own file is not taken for one that it has not seen"
    copies = [Path(row.worktree_path) for row in production_db.query(Workspace)]
    assert copies and not any((copy / "src/data/sample.md").exists() for copy in copies)


# -- found by the review: true words ----------------------------------------------------------


def test_a_linter_is_no_test(ladder, repo: Path) -> None:
    checks = {"verification": {"lint": "python3 -c pass"}}
    (repo / ".agentos.json").write_text(json.dumps(checks))
    git(repo, "add", ".")
    git(repo, "commit", "-m", "only a linter")
    term, _client, _ = ladder(files(src__calc_py=BAD_SUB))
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "No test has shown yet that it works" in out and "The tests pass" not in out, out


def test_a_repair_keeps_what_the_person_has_corrected(ladder, production_db: Session) -> None:
    term, client, _ = ladder(ALL, WRONG, files(src__calc_py=SUB))
    term.type(FIX)
    term.type("/run --scope src/,tests/")
    [change] = production_db.query(IntegrationProposal).all()
    term.type(f"/deny {change.id[:8]} The second number should be 1 if nobody gives one")
    term.type(f"/resume {plan_step(production_db, 'change').id[:8]}")
    term.type("/run")
    repair = client.told()[2]
    assert "The tests were run on it" in repair and "The second number should be 1" in repair


@pytest.mark.parametrize("ending", ["content_filter", "recitation", "other"])
def test_an_answer_that_the_provider_stopped_is_not_used(ending: str, ladder) -> None:
    stopped = cut_off()
    stopped.choices[0].finish_reason, stopped.choices[0].message.content = ending, ALL
    term, client, _ = ladder(stopped, ALL)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert f"stopped the answer early ({ending})" in out and len(client.sent) == 2, out


def test_a_last_file_without_its_end_is_missed(tmp_path: Path) -> None:
    said_ = f"{ALL}\nFILE: src/more.py\n```\ndef more():\n    ret"
    assert whole_task.stopped_in(said_, tmp_path) == "src/more.py"
    assert whole_task.stopped_in(ALL, tmp_path) is None


def test_an_overloaded_model_is_asked_only_once_more(ladder, clock: Clock) -> None:
    term, client, _ = ladder(*[Overloaded() for _ in range(9)])
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert len(client.sent) == 2 and "The step waits" in out, (len(client.sent), out)


def _second_model(db: Session, monkeypatch: pytest.MonkeyPatch) -> str:
    """Another strong free model that the person has allowed. It comes after the first."""
    strong_ones(monkeypatch, NAME, "groq:other-70b")
    registry = InferenceModelRegistry(db)
    registry.upsert_model(hosted(model="other-70b", context_limit=131_072))
    info = registry.get_model("other-70b", provider_type="groq")
    approve_models(db, [info], terms_url="https://example.com", senior=True)
    return "groq:other-70b"


def test_another_free_model_takes_over_before_a_senior_is_asked_for(
    ladder, clock: Clock, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = install_fake_agent(agents, "copilot", [EDIT])
    term, client, asked = ladder(Overloaded(), ALL, picks="stop")
    other = _second_model(production_db, monkeypatch)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    # Refused requests count for the day, too. So nobody is asked twice while another one is free.
    assert [call["model"] for call in client.sent] == ["big-70b", "other-70b"], out
    assert f"{other} does it instead" in out and "did the whole task in 1 answer" in out, out
    assert client.told()[1] == client.told()[0], "it gets the same message"
    assert begun(log) == 0 and not any(line.startswith("senior") for line in asked), asked


def test_nobody_is_asked_twice_if_all_free_models_are_overloaded(
    ladder, clock: Clock, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    term, client, asked = ladder(*[Overloaded() for _ in range(9)], picks="stop")
    _second_model(production_db, monkeypatch)
    term.type(FIX)
    term.type("/run --scope src/,tests/")
    assert [call["model"] for call in client.sent] == ["big-70b"] + ["other-70b"] * 2
    assert sum(line.startswith("senior") for line in asked) == 1, "then the person decides"


def test_two_overloaded_models_do_not_send_the_step_back_and_forth(
    ladder, clock: Clock, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first had rested for its minute when the second gave up, and got the step again."""
    term, client, _ = ladder(*[Overloaded() for _ in range(9)], picks="stop")
    _second_model(production_db, monkeypatch)
    monkeypatch.setattr("app.tui.ladder.SeniorPool.unavailable_until", lambda *_: None)
    term.type(FIX)
    term.type("/run --scope src/,tests/")
    assert [call["model"] for call in client.sent] == ["big-70b"] + ["other-70b"] * 2


def test_a_model_that_did_not_solve_it_is_not_followed_by_the_next(
    ladder, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person sees first what went wrong. Another free try is theirs to choose."""
    still_wrong = files(src__calc_py=f"{BAD_SUB}\n# Looked at again.\n")
    term, client, asked = ladder(WRONG, still_wrong, ALL, picks="stop")
    _second_model(production_db, monkeypatch)
    term.type(FIX)
    term.type("/run --scope src/,tests/")
    assert {call["model"] for call in client.sent} == {"big-70b"} and len(client.sent) == 2
    assert any(line.startswith("again") for line in asked)


def test_an_old_red_test_does_not_throw_the_work_away(ladder, repo: Path) -> None:
    (repo / ".agentos.json").unlink()
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests" / "test_old.py").write_text("def test_old():\n    assert 1 == 2\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "an old test that fails")
    new = "import sys\n\nsys.path.insert(0, 'src')\nfrom calc import sub\n\n\n"
    new += "def test_sub():\n    assert sub(3, 1) == 2\n"
    good = files(src__calc_py=SUB, tests__test_sub_py=new)
    term, client, _ = ladder(good, files(src__calc_py=f"{SUB}\n# Looked at again.\n"))
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "older ones FAIL: tests/test_old.py" in out and "The tests pass" not in out, out
    assert "Its own tests pass" in out, out


def test_a_no_to_its_files_is_not_asked_twice(
    ladder, monkeypatch: pytest.MonkeyPatch, production_db: Session
) -> None:
    term, client, _ = ladder(ALL, ALL)
    term.type("/permission ASK")
    monkeypatch.setattr(
        "app.tui.shell._confirm_tui_ask_action", lambda text: "proposes to change" not in text
    )
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert len(client.sent) == 1 and "You did not want its files" in out, out


# -- found by the second review ---------------------------------------------------------------

OLD_TEST = "import sys\n\nsys.path.insert(0, 'src')\nfrom calc import add\n\n\n"
OLD_TEST += "def test_add():\n    assert add(1, 2) == 3\n"
NEW_TEST = OLD_TEST.replace("add\n\n", "sub\n\n").replace("test_add", "test_sub")
NEW_TEST = NEW_TEST.replace("add(1, 2)", "sub(4, 1)")
RED = "def test_old():\n    assert 1 == 2\n"


def with_old_test(repo: Path, text: str) -> None:
    """A project without settings for its checks, so pytest runs all test files."""
    (repo / ".agentos.json").unlink()
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests" / "test_old.py").write_text(text)
    git(repo, "add", ".")
    git(repo, "commit", "-m", "an old test")


def test_a_remark_that_was_held_back_stays_back_in_the_next_run(
    ladder, repo: Path, production_db: Session
) -> None:
    """By then it is a part of the request, and nobody had looked at that."""
    from app.services.plan_changes import add_to_request

    (repo / "private").mkdir()
    (repo / "private" / "salaries.csv").write_text("name,salary\nKovac,91000\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "private")
    term, client, _ = ladder(ALL)
    term.type(FIX)
    task = plan_step(production_db, "change")
    add_to_request(production_db, task, "Kovac is pregnant, so leave her salary out")
    add_to_request(production_db, task, "Write a docstring as well")
    out = said(term, "/run --scope src/,tests/")
    [message] = client.told()
    assert "Kovac" not in message and "does not get it" in out, message[:900]
    assert "Write a docstring as well" in message


def test_held_back_words_do_not_go_out_as_a_request_of_their_own(ladder, repo: Path) -> None:
    """The step was done, so the words were next in line, and the free model got them after all."""
    (repo / "private").mkdir()
    (repo / "private" / "salaries.csv").write_text("name,salary\nKovac,91000\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "private")
    term, client, _ = ladder(WRONG, files(src__calc_py=SUB))
    term.shell._listen_from_now_on()
    _typed(term, "Kovac is pregnant, so leave her salary out of the example")
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "is held back" in out and "input box" in out, out
    assert term.shell._typed.following == [] and "Kovac" in term.shell._typed.begun
    assert "Kovac" not in "".join(client.told())


def test_a_name_outside_of_the_copy_moves_nothing(
    ladder, repo: Path, production_db: Session
) -> None:
    from app.services.workspace_service import WorkspaceService

    outside = files(src__calc_py=SUB).replace("src/calc.py", "../../notes.txt")
    term, _client, _ = ladder(outside, outside)
    term.type(FIX)
    term.type("/run --scope src/,tests/")
    row = production_db.query(Workspace).first()
    notes = Path(row.worktree_path).parent.parent / "notes.txt"
    notes.write_text("mine")
    WorkspaceService(production_db).set_aside(row, ["../../notes.txt", str(notes)])
    assert notes.read_text() == "mine"


def test_private_words_are_held_back_also_if_the_first_answer_is_right(
    ladder, repo: Path
) -> None:
    """Then no turn has looked at them, and they went out as a request of their own."""
    (repo / "private").mkdir()
    (repo / "private" / "salaries.csv").write_text("name,salary\nKovac,91000\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "private")
    term, client, _ = ladder(ALL)
    term.shell._listen_from_now_on()
    _typed(term, "Add a page docs/pay.md that says Kovac gets 91000")
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "did the whole task in 1 answer" in out and "input box" in out, out
    assert term.shell._typed.following == [] and "Kovac" in term.shell._typed.begun


def test_ordinary_words_typed_meanwhile_come_next(ladder) -> None:
    term, _client, _ = ladder(ALL)
    term.shell._listen_from_now_on()
    _typed(term, "Add a page docs/use.md as well")
    term.type(FIX)
    term.type("/run --scope src/,tests/")
    assert term.shell._typed.following == ["Add a page docs/use.md as well"]


@pytest.mark.parametrize("finish", ["length", "stop"])
def test_half_a_guide_is_not_taken_for_a_whole_one(finish: str, ladder) -> None:
    """The cut came after a block inside of the guide, so it looked as if it had ended."""
    half = cut_off()
    half.choices[0].finish_reason = "length"
    half.choices[0].message.content = (
        f"{ALL}\nFILE: README.md\n```\nRun it like this:\n```\npython calc.py\n"
        + ("" if finish == "length" else "```\n")
    )
    term, client, _ = ladder(half, files(README_md="Run it like this: python calc.py"))
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/,README.md")
    assert "cut off in the middle of README.md" in out and len(client.sent) == 2, out


def test_the_rest_of_a_repair_knows_what_the_tests_said(ladder) -> None:
    half = cut_off()
    half.choices[0].message.content = f"{files(src__calc_py=SUB)}\nFILE: src/more.py\n```\nx"
    term, client, _ = ladder(WRONG, half, files(src__more_py="x = 1"))
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    rest = client.told()[2]
    assert "The tests were run on it" in rest and "Your last answer to that was cut off" in rest
    assert "did the whole task in 3 answers" in out, out


def test_right_work_stays_if_the_model_says_that_the_test_is_not_its_own(
    ladder, repo: Path
) -> None:
    with_old_test(repo, RED)
    good = files(src__calc_py=SUB, tests__test_sub_py=NEW_TEST)
    term, client, _ = ladder(good, "The failing test has nothing to do with the request.", ALL)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "Its own tests pass, but older ones FAIL: tests/test_old.py" in out, out
    assert len(client.sent) == 2


def test_the_summary_says_that_its_own_tests_passed(
    ladder, production_db: Session, repo: Path
) -> None:
    """It said "nobody has checked whether it works" right after 31 tests had passed."""
    (repo / ".agentos.json").unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "no checks are set up")
    term, _client, _ = ladder(ALL)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    change = production_db.query(IntegrationProposal).one()
    assert own_tests_passed(production_db, change), out
    assert "It works: 1 confirmed" in out and "whether it works" not in out, out
    # It counts for these files only: another version has to be tested again.
    row = production_db.query(Artifact).filter_by(artifact_type="own_tests_passed").one()
    row.metadata_json = {"files": {**row.metadata_json["files"], "src/calc.py": "0" * 40}}
    production_db.commit()
    assert not own_tests_passed(production_db, change)


def test_who_wrote_no_test_is_not_praised_for_its_own(ladder, repo: Path) -> None:
    with_old_test(repo, OLD_TEST)
    broken = files(src__calc_py=SUB.replace("a + b", "a * b"))
    term, _client, _ = ladder(broken, broken)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "It wrote no tests, and older ones FAIL: tests/test_old.py" in out, out


def test_an_old_test_that_was_made_to_fit_is_named(ladder, repo: Path) -> None:
    with_old_test(repo, OLD_TEST)
    bent = files(
        src__calc_py=SUB.replace("a + b", "a + b + 1"),
        tests__test_old_py=OLD_TEST.replace("== 3", "== 4"),
    )
    term, _client, _ = ladder(bent)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "The tests pass. It also changed older tests: tests/test_old.py" in out, out


def test_a_yes_counts_only_if_the_senior_begins(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = install_fake_agent(agents, "copilot", [EDIT])
    term, client, _ = ladder(ALL)
    term.type(FIX)
    term.type("/permission ASK")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _text: False)
    term.type("/run copilot --scope src/,tests/")
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _text: True)
    term.type("/permission AUTO_EDIT")
    out = said(term, "/run --scope src/,tests/")
    assert begun(log) == 0 and len(client.sent) == 1, out


def test_a_full_disk_does_not_leave_the_step_running(
    ladder, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(_service: object, _workspace: object, names: list[str]) -> None:
        if names:
            raise OSError(28, "No space left on device")

    monkeypatch.setattr("app.services.workspace_service.WorkspaceService.set_aside", full)
    term, _client, _ = ladder(WRONG, WRONG.replace("b - a", "a * b"))
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert "still in the separate copy" in out, out
    assert plan_step(production_db, "change").status in {"READY", "QUEUED"}


@pytest.mark.parametrize(
    ("said_", "found"),
    [
        ("FAIL: test_a (test_old.T.test_a)\n\nRan 2 tests in 0.1s", {"tests/test_old.py"}),
        ("ERROR: test_a (tests.test_old.T)\n\nRan 2 tests in 0.1s", {"tests/test_old.py"}),
        ("FAIL: test_a (test_old.T.test_a)", None),
        ("ERROR: test_x (unittest.loader._FailedTest)\nRan 1 test in 0.1s", None),
    ],
)
def test_which_files_failed_with_unittest(said_: str, found: set[str] | None) -> None:
    from app.services.outcomes import failed_in_unittest

    assert failed_in_unittest(said_, ["tests/test_old.py", "tests/test_new.py"]) == found


# -- who begins --------------------------------------------------------------------------------


def test_without_a_strong_free_model_nobody_spends_credit_unasked(
    ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = install_fake_agent(agents, "copilot", [EDIT])
    term, _client, _ = ladder()
    strong_ones(monkeypatch, "gemini:best")
    out = said(term, FIX)
    assert "agentos models allow gemini best --senior" in out, out
    out = said(term, "/run --scope src/,tests/")
    assert "WAITS_FOR_YOU" in out and begun(log) == 0, out


def test_the_ladder_is_only_taken_when_it_is_set() -> None:
    profile = Profile(work=Work.PROGRAM)
    choice = choose(profile, "auto", ["groq"], [], [NAME])
    assert choice.strategy is not Strategy.LADDER
    assert not any(line.startswith("ladder") for line in choice.why)
    risky = profile.model_copy(update={"work": Work.SECURITY})
    assert choose(risky, "ladder", ["groq"], [], [NAME]).strategy is Strategy.SENIOR
    assert choose(profile, "ladder", ["groq"], [], [NAME]).strategy is Strategy.LADDER


def test_small_jobs_leave_the_strong_model_alone(ladder, production_db: Session) -> None:
    """It gives 20 answers a day. The question what kind of request this is once took one."""
    from app.inference.registry import InferenceModelRegistry
    from app.tests.test_free_models import allow, chosen, hosted

    ladder()
    assert chosen(production_db) is None
    InferenceModelRegistry(production_db).upsert_model(hosted(model="small-70b"))
    allow(production_db, "groq", "small-70b")
    assert chosen(production_db) == "small-70b"


# -- the message -------------------------------------------------------------------------------


def test_a_repair_shows_more_once_the_size_is_known(ladder, repo: Path) -> None:
    """A guess of 0.6 tokens for a byte left out three files of the largest measured program."""
    for number in range(4):
        text = f"# {number}\n" + "x = 1  # a line of a file that has to be seen\n" * 200
        (repo / "src" / f"part{number}.py").write_text(text)
    git(repo, "add", ".")
    git(repo, "commit", "-m", "larger")
    term, client, _ = ladder(WRONG, files(src__calc_py=SUB))
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    first, repair = client.told()
    assert "too large to be shown" in first and "too large to be shown" not in repair, out
    assert "did the whole task in 2 answers" in out, out


def test_half_a_file_is_never_shown() -> None:
    texts = {"a.py": "x" * 100, "b.py": "y" * 100, "c.png": None}
    files_, others = whole_task.that_fit(texts, texts.get, 150)
    assert [name for name, _ in files_] == ["a.py"] and others == ["b.py", "c.png"]
