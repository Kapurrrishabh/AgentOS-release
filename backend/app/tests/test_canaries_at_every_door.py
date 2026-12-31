# ruff: noqa: E501
"""Independent probe: planted, made-up secrets must never reach a hosted model, whichever way the
text takes. It looks at the bytes that a hosted provider would have received, not at decisions."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from sqlalchemy import text as sql
from sqlalchemy.orm import Session

from app.database.models import Task
from app.inference import discovery
from app.inference.schemas.capability import BudgetPolicy
from app.inference.schemas.request import ChatMessage, RoutingRequirement
from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError
from app.tests.fake_agent import install_fake_agent, read_log
from app.tests.test_api_seniors import DONE, EDIT_CALC, FIX, NAME, no_free_steps, senior  # noqa: F401
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_senior_handover import said
from app.tests.test_workflow_end_to_end import Terminal, agents, git, repo  # noqa: F401

# Made up here, never valid. In pieces, so that no scanner takes this file for a leak.
AWS = "AKIA" + "Q7RZ" + "MADEUPKEY" + "XX2"
GITHUB = "ghp_" + "m4d3Up" + "T0k3nF0rT3st1ngOnly" + "77Aa"
PASSWORD = "Tr0ub4dor" + "9xKq" + "Zz81"
PEM = "-----BEGIN RSA PRIVATE KEY-----\n" + "MIIEmadeup0k3y" * 6 + "\n-----END RSA PRIVATE KEY-----"
CANARIES = {"aws": AWS, "github": GITHUB, "password": PASSWORD, "pem": "MIIEmadeup0k3y"}
HOLDERS = {
    "aws": f"aws_access_key_id = {AWS}",
    "github": f"git clone https://x-access-token:{GITHUB}@github.com/a/b",
    "password": f"DATABASE_PASSWORD={PASSWORD}",
    "pem": PEM,
}


def leaked(client) -> list[str]:  # noqa: ANN001
    everything = json.dumps(client.sent, default=str)
    return [name for name, value in CANARIES.items() if value in everything]


def open_task(db: Session, repo: Path) -> tuple[Terminal, Task]:  # noqa: F811
    term = Terminal(db, repo)
    term.type(FIX)
    return term, db.query(Task).filter(Task.parent_task_id.isnot(None)).first()


@pytest.mark.parametrize("kind", sorted(HOLDERS))
def test_door_pool_text_of_a_harmless_task(kind, repo, senior, production_db) -> None:  # noqa: F811, ANN001
    """The task is harmless, so the gate for private work lets it through. The text is not."""
    client = senior(DONE)
    _term, task = open_task(production_db, repo)
    pool = InferenceWorkerPool(production_db, discovery.build_default_inference_providers())
    try:
        asyncio.run(pool.execute_routed(
            requirement=RoutingRequirement(task_id=task.id, budget_policy=BudgetPolicy.FREE_ONLY),
            messages=[ChatMessage(role="user", content=f"Explain this output:\n{HOLDERS[kind]}")],
        ))  # fmt: skip
    except NoEligibleModelError:
        pass
    assert leaked(client) == []


@pytest.mark.parametrize("role", ["system", "tool", "assistant"])
def test_door_pool_other_roles(role, repo, senior, production_db) -> None:  # noqa: F811, ANN001
    client = senior(DONE)
    _term, task = open_task(production_db, repo)
    pool = InferenceWorkerPool(production_db, discovery.build_default_inference_providers())
    try:
        asyncio.run(pool.execute_routed(
            requirement=RoutingRequirement(task_id=task.id, budget_policy=BudgetPolicy.FREE_ONLY),
            messages=[ChatMessage(role=role, content=HOLDERS["aws"]),
                      ChatMessage(role="user", content="Go on")],
        ))  # fmt: skip
    except (NoEligibleModelError, ValueError):
        pass
    assert leaked(client) == []


@pytest.mark.parametrize("name", ["src/settings.py", "src/calc.py", "docker-compose.yml", "notes.txt"])
def test_door_file_read_by_a_hosted_senior(name, repo, agents, senior, production_db) -> None:  # noqa: F811, ANN001
    """It asks for a file in the middle of its turn. The answer takes another way than the prompt."""
    path = repo / name
    path.parent.mkdir(exist_ok=True)
    before = path.read_text() if path.exists() else ""
    path.write_text(before + "".join(f"\n# {line}\n" if name.endswith(".py") else f"\n{line}\n"
                                     for key, line in HOLDERS.items() if key != "pem"))
    git(repo, "add", "-A"), git(repo, "commit", "-qm", "settings")
    client = senior({"action": "read_file", "path": name}, {"action": "search", "text": "KEY"}, DONE)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    out = said(term, f"/run {NAME} --scope src/")
    assert client.sent, out
    assert leaked(client) == []


def test_door_prompt_of_a_coding_agent(repo, agents, production_db) -> None:  # noqa: F811, ANN001
    """A senior is a hosted model of another company. A key in the request has no business there."""
    log = install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(f"{FIX}. The output was: {HOLDERS['password']} and {HOLDERS['aws']}")
    said(term, "/run --scope src/")
    prompts = "\n".join(map(str, read_log(log, "prompt")))
    assert prompts and [n for n, v in CANARIES.items() if v in prompts] == []


def test_nothing_of_it_is_kept(repo, agents, senior, production_db, tmp_path) -> None:  # noqa: F811, ANN001
    """Not in the database, not in a file of AgentOS."""
    senior(DONE)
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    term.type("/permission AUTO_EDIT")
    term.type(f"{FIX}. The output was: {HOLDERS['password']} and {HOLDERS['aws']}")
    said(term, "/run --scope src/")
    found = []
    tables = [r[0] for r in production_db.execute(sql("select name from sqlite_master where type='table'"))]
    for table in tables:
        rows = json.dumps([list(r) for r in production_db.execute(sql(f'select * from "{table}"'))], default=str)
        found += [f"{table}:{name}" for name, value in CANARIES.items() if value in rows]
    import os
    home_dir = Path(os.environ["AGENTOS_HOME"])
    for file in home_dir.rglob("*"):
        if file.is_file() and file.suffix not in {".db", ".db-wal", ".db-shm"} and ".git" not in file.parts:
            data = file.read_bytes()
            found += [f"{file.name}:{name}" for name, value in CANARIES.items() if value.encode() in data]
    assert found == []
