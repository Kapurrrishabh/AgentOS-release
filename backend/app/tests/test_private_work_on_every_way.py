# ruff: noqa: E501
"""Independent probe, for the fixed and the installed version alike: a request about access or
personal data, and every way on which a free hosted model could come to it. No import from the gate."""
from __future__ import annotations

import json

import pytest

from app.tests.fake_agent import install_fake_agent
from app.tests.test_api_seniors import DONE, EDIT_CALC, NAME, no_free_steps, senior  # noqa: F401
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_senior_handover import QUOTA, said
from app.tests.test_workflow_end_to_end import Terminal, agents, repo  # noqa: F401

WISHES = {
    "login": "Add a login with a password to calc.py",
    "personal": "Add a function to calc.py that prints each patient with the date of birth",
}
MARK = {"login": "login", "personal": "patient"}


def reached(client, kind) -> int:  # noqa: ANN001
    return sum(MARK[kind] in json.dumps(call, default=str).lower() for call in client.sent)


@pytest.fixture
def window(repo, agents, senior, production_db, monkeypatch):  # noqa: F811, ANN001, ANN201
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: False)

    def start(wish: str, free_steps: bool = False):  # noqa: ANN202
        client = senior(EDIT_CALC, DONE, DONE, DONE)
        term = Terminal(production_db, repo)
        if not free_steps:
            no_free_steps(term)
        term.type("/permission AUTO_EDIT")
        term.type(wish)
        return term, client

    return start


@pytest.mark.parametrize("kind", sorted(WISHES))
def test_named_by_the_person(kind, window) -> None:  # noqa: ANN001
    term, client = window(WISHES[kind])
    said(term, f"/run {NAME} --scope src/")
    assert reached(client, kind) == 0


@pytest.mark.parametrize("kind", sorted(WISHES))
def test_only_one_there(kind, window) -> None:  # noqa: ANN001
    term, client = window(WISHES[kind])
    said(term, "/run --scope src/")
    assert reached(client, kind) == 0


@pytest.mark.parametrize("kind", sorted(WISHES))
def test_takes_over_from_seniors_without_quota(kind, window, agents) -> None:  # noqa: ANN001, F811
    for name in ("agy", "copilot"):
        install_fake_agent(agents, name, [{"say": QUOTA}] * 3)
    term, client = window(WISHES[kind])
    said(term, "/run --scope src/")
    assert reached(client, kind) == 0


@pytest.mark.parametrize("kind", sorted(WISHES))
def test_reading_steps_of_the_free_layer(kind, window, agents) -> None:  # noqa: ANN001, F811
    install_fake_agent(agents, "copilot", [{"say": "Plan: change calc.py."}] * 4)
    term, client = window(WISHES[kind], free_steps=True)
    said(term, "/run --scope src/")
    said(term, "/run --scope src/")
    assert reached(client, kind) == 0


@pytest.mark.parametrize("kind", sorted(WISHES))
def test_after_a_restart(kind, window, repo, production_db) -> None:  # noqa: ANN001, F811
    term, client = window(WISHES[kind])
    again = Terminal(production_db, repo)
    no_free_steps(again)
    again.type("/permission AUTO_EDIT")
    said(again, "/run --scope src/")
    assert reached(client, kind) == 0
