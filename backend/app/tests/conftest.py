"""Isolation for every test: no live data, no real coding agents, production-like SQLite."""

from __future__ import annotations

import os
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

# Set before anything is imported, so that no test can fall back to the user's own data, Keychain,
# coding agents or Ollama, whatever it does to its environment.
os.environ["AGENTOS_HOME"] = tempfile.mkdtemp(prefix="agentos-tests-")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
os.environ["AGENTOS_PROVIDER_PATH"] = ""
os.environ["OLLAMA_HOST"] = "http://127.0.0.1:9"
os.environ.pop("AGENTOS_DATABASE_URL", None)
if sys.platform != "darwin":
    # A closed room of Linux has a ``/tmp`` of its own. What a test forbids has to lie elsewhere.
    os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", "/var/tmp")
# AgentOS sets this if it runs these tests as a check of its own project. They play the person.
os.environ.pop("AGENTOS_INSIDE_AGENT", None)

import pytest
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app import here

# Most tests know the sentences as they are said on a Mac. ``test_linux`` looks at the others. This
# stands before all other imports, because many sentences are put together when they are read in.
here._words = ()

# Importing this registers the production PRAGMAs (foreign keys, WAL, busy timeout) for every
# SQLite connection, whichever test module happens to run first.
import app.database.session  # noqa: E402, F401
from app.config import get_settings  # noqa: E402
from app.database.models import Base  # noqa: E402
from app.database.session import create_agentos_engine, create_session_factory  # noqa: E402
from app.providers.codex.adapter import CodexSDKProvider  # noqa: E402
from app.security import agent_sandbox  # noqa: E402
from app.security.data_policy import DataClass  # noqa: E402
from app.tests.fake_agent import may_write_beside_itself, read_log  # noqa: E402

_OWN_PLACES = agent_sandbox._own_places


@pytest.fixture(autouse=True)
def isolated_agentos(tmp_path_factory) -> Iterator[None]:
    # Its own instance: a test that calls ``monkeypatch.undo()`` must not undo this.
    with pytest.MonkeyPatch.context() as monkeypatch:
        yield from _isolate(monkeypatch, tmp_path_factory)


def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path_factory) -> Iterator[None]:
    home = tmp_path_factory.mktemp("agentos-home")
    monkeypatch.setenv("AGENTOS_HOME", str(home))
    monkeypatch.delenv("AGENTOS_DATABASE_URL", raising=False)
    # Commands act on the current folder's project; that must never be this repository.
    monkeypatch.chdir(tmp_path_factory.mktemp("cwd"))
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    # Most tests are about the tree. Which way AgentOS takes by itself is what test_strategy tests.
    monkeypatch.setattr(get_settings(), "strategy", "tree")
    # Most tests are about what free models do, not about whether they may. test_data_policy asks.
    monkeypatch.setattr("app.security.data_policy.UNCLASSIFIED", DataClass.PUBLIC)
    # The default is one agent at a time. What happens with several is what many tests are about.
    monkeypatch.setattr(get_settings(), "coding_agents", 3)
    # Most tests are about what a senior does, not about whether it may begin.
    monkeypatch.setattr(get_settings(), "ask_before_senior", False)
    monkeypatch.setenv("AGENTOS_ASK_BEFORE_SENIOR", "false")
    # Nobody waits a real minute in a test. The tests of the waiting switch it on.
    monkeypatch.setattr(get_settings(), "wait_for_free_seconds", 0)
    monkeypatch.setenv("AGENTOS_WAIT_FOR_FREE_SECONDS", "0")
    # Some tests start AgentOS as a program of its own.
    monkeypatch.setenv("AGENTOS_STRATEGY", "tree")
    monkeypatch.setenv("AGENTOS_CODING_AGENTS", "3")
    # An empty list of folders: tests must never start an installed agent on a real account.
    monkeypatch.setenv("AGENTOS_PROVIDER_PATH", "")

    # Nor use this Mac's own Ollama; a test that needs one starts a stand-in.
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")

    # The processes above would say the same as the mark that is taken away above.
    monkeypatch.setattr("app.security.person_only._marked_above", lambda: False)

    # The stand-ins for agents run in the real sandbox. They only may write their log.
    # Always from the rules of the program. A test can leave its own behind, and more than a hundred
    # around each other are too long for macOS.
    monkeypatch.setattr(agent_sandbox, "_own_places", may_write_beside_itself(_OWN_PLACES))

    monkeypatch.setattr(agent_sandbox, "_this_python", list)  # They are written for this Python.
    # The stand-ins for the package of Codex do not know its rules. ``test_agent_sandbox`` does.
    monkeypatch.setattr(CodexSDKProvider, "_confirms", staticmethod(lambda _answer: True))

    async def plenty_of_memory(timeout: float = 2.0) -> float:
        return 8192.0

    monkeypatch.setattr("app.core.resources.async_free_memory_mb", plenty_of_memory)

    async def signed_out() -> str:
        return "UNKNOWN"

    monkeypatch.setattr("app.providers.discovery._codex_authentication", signed_out)
    monkeypatch.setattr("app.core.resources.default_free_memory_mb", lambda: 8192.0)
    # Only the tests of the browser start one. All others go on as on a Mac without Chrome.
    monkeypatch.setattr("app.core.page_view.installed", lambda: None)
    monkeypatch.setattr("app.core.page_view.default_free_memory_mb", lambda: 8192.0)
    # A full disk is a test of its own, too.
    monkeypatch.setattr("app.core.disk.free_disk_mb", lambda _folder: 50_000.0)
    yield


@pytest.fixture
def production_engine(tmp_path: Path) -> Iterator[Engine]:
    """A database opened exactly as the CLI opens it."""
    engine = create_agentos_engine(cli_database=tmp_path / "agentos.db")
    Base.metadata.create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def production_db(production_engine: Engine) -> Iterator[Session]:
    session = create_session_factory(production_engine)()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture(autouse=True)
def got_out(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """``@pytest.mark.got_out``: the agent has found a way out of its sandbox.

    These tests are about the walls behind it, which have to hold by themselves.
    """
    if request.node.get_closest_marker("got_out") is None:
        yield
        return

    def open_door(room, argv, env):  # type: ignore[no-untyped-def]
        room.door.__enter__()
        return argv, {**env, **room.door.env()}

    monkeypatch.setattr(agent_sandbox.ClosedRoom, "open", open_door)
    folder: Path = request.getfixturevalue("tmp_path")
    yield
    # An attack that fails by itself would prove nothing about these walls.
    for log in folder.rglob("*-log.jsonl"):
        assert set(read_log(log, "status")) <= {0}, f"a command of the agent failed: {log}"
