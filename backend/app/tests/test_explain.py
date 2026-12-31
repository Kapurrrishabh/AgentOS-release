# ruff: noqa: F811 - fixtures of other test files are used by name
"""A finished task can be explained: from real runs of stand-in agents, not from made-up rows."""

from __future__ import annotations

import asyncio
import hashlib
import json
import signal
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

import app.cli as cli
from app.core.dag_scheduler import DAGScheduler
from app.database.models import (
    Artifact,
    ContextRecord,
    IntegrationProposal,
    Provider,
    ProviderTurn,
    RoutingDecision,
    Task,
    VerificationCommandApproval,
    WorkerRun,
)
from app.database.session import create_session_factory
from app.inference.context_manager import USUAL_TOKENS_PER_BYTE
from app.inference.router import InferenceRouter
from app.inference.schemas.capability import RoutingMode
from app.memory.packet import packet_tokens
from app.models.provider import UsageSoFar, observed_provider_usage, up_to_now
from app.observability.explain import (
    Choice,
    Cost,
    Step,
    Story,
    context_deliveries,
    cost_of_seniors,
    explain,
    in_words,
    wrapped,
)
from app.observability.overview import failures_in_words, usage_since
from app.observability.performance import measure
from app.observability.reasons import ruled_out, why_chosen
from app.routing.coding_agent_router import CodingAgentRouter, CodingTaskRequirement
from app.services.project_service import ensure_project
from app.tests.fake_agent import install_fake_agent
from app.tests.test_api_seniors import DONE, EDIT_CALC, FIX, NAME, no_free_steps, senior  # noqa: F401
from app.tests.test_benchmark_findings import outside
from app.tests.test_correct_and_review import WRONG, proposal_in
from app.tests.test_k_tree import (  # noqa: F401
    ReadingLead,
    lead_with,
    part,
    texts,
    tree,
    writers,
)
from app.tests.test_orchestration import SlowGroq, groq, keychain  # noqa: F401
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_senior_handover import QUOTA, said
from app.tests.test_seniors_only_review import FINE, WISH
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401
from app.tui.board import Board


@pytest.fixture
def command(production_db: Session, repo: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """Run ``agentos ...`` in the project and return what it printed."""
    monkeypatch.setattr(cli, "db", lambda: production_db)
    monkeypatch.chdir(repo)

    def run(*args: str) -> str:
        result = CliRunner().invoke(cli.app, list(args))
        assert result.exit_code == 0, result.output
        return result.output

    return run


def objective(db: Session) -> Task:
    db.expire_all()
    rows = db.query(Task).filter_by(role_required="objective")
    newest = rows.order_by(Task.created_at.desc()).first()
    assert newest is not None
    return newest


def words(story: Story, *, full: bool = False) -> str:
    return "\n".join(line for line, _style in in_words(story, full=full))


def merged(repo: Path, agents: Path, db: Session) -> Terminal:
    """Free models look first, one senior is at its limit, another one does it, and it is merged."""
    install_fake_agent(agents, "agy", [{"say": QUOTA}])
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(db, repo)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    term.type("/run")
    short = proposal_in(term.type("/run --scope src/"))
    term.type(f"/approve {short} --accept-unverified --yes")
    term.type(f"/apply {short} --allow-protected --yes")
    return term


# -- the whole story -------------------------------------------------------------------------------


def test_a_finished_task_answers_every_question(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, command
) -> None:
    term = merged(repo, agents, production_db)
    root = objective(production_db)
    story = explain(production_db, root)
    names = [step.name for step in story.steps]
    assert names[:3] == ["Root Cause Analysis", "Describe the Reproduction", "Apply Minimal Fix"]
    look, fix = story.steps[0], story.steps[2]

    # Who worked, and why.
    assert look.worked in (["a-8b (groq)"], ["b-8b (groq)"])
    assert "rated best of 2 free models" in look.choices[0].why[0]
    assert fix.worked == ["copilot"] and fix.state == "done"
    seniors = [choice for choice in fix.choices if choice.level == "senior"]
    assert [choice.who for choice in seniors] == ["antigravity", "copilot"]
    assert "antigravity: had been asked already" in seniors[1].why[0]

    # What it was given, and what came out: the size and checksum of the real file.
    assert {given.worker for given in fix.given} == {"free model", "antigravity", "copilot"}
    assert all(given.bytes and "Related code" in given.parts for given in fix.given)
    answer = next(made for made in look.made if made.kind == "worker_result")
    kept = Path(str(answer.path)).read_bytes()
    assert (answer.bytes, answer.checksum) == (len(kept), hashlib.sha256(kept).hexdigest())
    assert answer.by == look.worked[0]
    assert next(made for made in fix.made if made.kind == "worker_result").by == "copilot"

    # What it changed, and what was checked.
    [change] = fix.changes
    assert change.files == ["src/calc.py"] and (change.added, change.removed) == (4, 0)
    assert change.merge_commit == git(repo, "rev-parse", "HEAD") and change.status == "MERGED"
    assert change.checks == []

    # What failed, and what was tried again.
    limit = next(one for one in fix.failures if one.who == "antigravity")
    assert limit.kind == "at a limit or signed out" and "limit" in limit.what.lower()
    refused = [one for one in fix.failures if "(groq)" in one.who]
    assert refused and all(one.kind == "answer not accepted" for one in refused)
    assert "copilot took over from antigravity" in fix.tried_again

    # What it cost: only what was reported.
    costs = {cost.agent: cost for cost in fix.cost.seniors}
    assert (costs["copilot"].new_input, costs["copilot"].output) == (900, 100)
    assert costs["copilot"].cached_input is None and costs["copilot"].quota_units is None
    assert costs["copilot"].seconds > 0
    runs = production_db.query(WorkerRun).filter_by(execution_status="completed").all()
    assert story.cost.free.tokens == sum(run.total_tokens for run in runs) > 0
    assert story.cost.free.requests == len(runs)

    # The same from the command line and in the terminal, on about one screen.
    short = command("tasks", "explain", root.id[:8])
    assert len(short.splitlines()) < 35, short
    assert "copilot did it, because" in short and f"merged as {change.merge_commit[:12]}" in short
    assert "no checks ran" in short and "900 in (cached part not reported), 100 out" in short
    everything = command("tasks", "explain", root.id[:8], "--full")
    assert str(answer.checksum) in everything and str(change.merge_commit) in everything
    assert "What a senior opens in its own copy is not recorded" in everything
    told = json.loads(command("tasks", "explain", "--json"))
    assert told["objective_id"] == root.id and told["steps"][2]["worked"] == ["copilot"]
    assert "copilot did it, because" in said(term, "/why")
    alone = said(term, f"/why {fix.task_id[:8]}")
    assert "Apply Minimal Fix" in alone and "Root Cause Analysis" not in alone
    assert str(answer.checksum) in term.type("/why --full")


def test_a_failed_check_and_the_correction_are_told(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.tests.test_stage0_2_verification_runner_security import _prompt_with_tty
    from app.workspaces import verification

    check = "import sys; sys.path.insert(0, 'src'); import calc; assert calc.sub(5, 3) == 2, 'SIGN'"
    config = {"verification": {"tests": f'{sys.executable} -c "{check}"'}}
    (repo / ".agentos.json").write_text(json.dumps(config))
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "checks")
    original = verification.VerificationRunner.run_for_proposal

    def approved_by_a_person(self, proposal, **options):  # noqa: ANN001, ANN003, ANN202
        options["interactive_tty"] = False
        result = original(self, proposal, **options)
        pending = self.db.query(VerificationCommandApproval).filter_by(status="PENDING")
        for approval in pending.all():
            self.approval_service.grant_approval(
                approval_id=approval.id,
                approved_by="person",
                confirmation=_prompt_with_tty(approval, answer="y"),
                actor_type="human_cli",
            )
            result = original(self, proposal, **options)
        return result

    monkeypatch.setattr(verification.VerificationRunner, "run_for_proposal", approved_by_a_person)
    turns = [{"write": {"src/calc.py": WRONG}}, {"write": {"src/calc.py": FIXED}}]
    install_fake_agent(agents, "copilot", turns)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    term.type("/run copilot --scope src/")
    fix = term.task("fix").id[:8]
    term.type(f"/resume {fix}")
    term.type(f"/run copilot {fix}")

    step = next(s for s in explain(production_db, term.task("fix")).steps)
    first, second = step.changes
    assert [one.result for one in first.checks] == ["failed"]
    assert [one.result for one in second.checks] == ["passed"]
    assert "calc.sub" in first.checks[0].what and first.checks[0].seconds
    assert any(one.who == "the checks" and "calc.sub" in one.what for one in step.failures)
    assert any("sent back for correction by the checks" in item for item in step.tried_again)
    seniors = [choice for choice in step.choices if choice.level == "senior"]
    assert [choice.why for choice in seniors] == [["you asked for it by name"]] * 2
    assert "checks: 1 passed" in words(explain(production_db, term.task("fix")))


def test_a_task_without_any_work_is_explained_too(
    repo: Path, production_db: Session, command
) -> None:
    term = Terminal(production_db, repo)
    assert "Nothing was asked for" in term.type("/why")
    term.type(FIX)
    told = command("tasks", "explain")
    assert "0 of 4 steps done" in told and "Apply Minimal Fix: waiting" in told


def test_a_start_that_was_refused_is_no_work(
    repo: Path, agents: Path, production_db: Session
) -> None:
    """Somebody is chosen before AgentOS asks for the files. That alone is no turn."""
    install_fake_agent(agents, "copilot", [EDIT])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    for _time in range(3):
        out = term.type("/run copilot")
    assert "MISSING_WRITE_SCOPE" in out
    [step] = explain(production_db, term.task("fix")).steps
    assert len(step.choices) == 2 and step.asked == [] and step.tried_again == []
    assert "Nobody has worked on it" in words(explain(production_db, term.task("fix")))
    term.type("/run copilot --scope src/")
    [step] = explain(production_db, term.task("fix")).steps
    assert step.worked == ["copilot"] and step.tried_again == []


def test_a_step_that_a_change_covers_is_done_only_with_that_change(
    repo: Path, agents: Path, production_db: Session
) -> None:
    both = {"src/calc.py": FIXED, "tests/test_calc.py": "def test_x():\n    assert True\n"}
    install_fake_agent(agents, "copilot", [{"write": both}])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    short = proposal_in(term.type("/run copilot --scope src/,tests/"))
    tests = explain(production_db, objective(production_db)).steps[-1]
    assert (tests.name, tests.state, tests.done_in) == ("Regression Test", "waiting", None)
    term.type(f"/approve {short} --accept-unverified --yes")
    term.type(f"/apply {short} --allow-protected --yes")
    tests = explain(production_db, objective(production_db)).steps[-1]
    assert (tests.state, tests.done_in) == ("done", "Apply Minimal Fix")


def test_nobody_did_a_step_that_failed_after_all(
    repo: Path, agents: Path, production_db: Session
) -> None:
    """The first answer was a change. The person sent it back, and the second try broke down."""
    install_fake_agent(agents, "copilot", [EDIT, {"shell": ["kill -9 $PPID"]}])
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    short = proposal_in(term.type("/run copilot --scope src/"))
    fix = term.task("fix").id[:8]
    term.type(f"/deny {short} the sign is wrong")
    term.type(f"/resume {fix}")
    term.type(f"/run copilot {fix} --scope src/")
    told = words(explain(production_db, term.task("fix")))
    assert "Apply Minimal Fix: failed" in told and "did it" not in told
    assert "It is not done; copilot worked on it, because you asked for it by name" in told


def test_a_key_in_an_error_is_not_shown(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    term = merged(repo, agents, production_db)
    key = "gsk_" + "a1B2" * 12
    run = production_db.query(WorkerRun).first()
    run.execution_status, run.error_code = "failed", "authentication_failed"
    run.error_message = f"Invalid API Key: {key}\x1b[2J"
    production_db.commit()
    story = explain(production_db, objective(production_db))
    assert "key refused" in words(story, full=True) and key not in words(story, full=True)
    assert key not in json.dumps(story.model_dump(mode="json"))
    assert "\x1b" not in term.type("/why --full")
    # A long message is shortened. What is left of a key must not be shown either.
    run.error_message = f"{'x' * 1985} {key}"
    production_db.commit()
    assert key[:8] not in words(explain(production_db, objective(production_db)), full=True)


def test_a_file_outside_is_not_read_and_a_changed_one_is_named(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, tmp_path: Path
) -> None:
    merged(repo, agents, production_db)
    root = objective(production_db)
    fix = next(s for s in explain(production_db, root).steps if s.changes)
    mine = next(made for made in fix.made if made.kind == "worker_result")
    Path(str(mine.path)).write_text("something else")
    secret = tmp_path / "elsewhere.txt"
    secret.write_text("private")
    production_db.add(
        Artifact(project_id=root.project_id, task_id=fix.task_id, artifact_type="odd",
                 file_path=str(secret), metadata_json={})
    )  # fmt: skip
    production_db.commit()
    made = {m.kind: m for s in explain(production_db, root).steps for m in s.made if s.changes}
    assert made["worker_result"].note == "the file was changed or written again since"
    assert made["odd"].bytes is None and "not a file of AgentOS" in str(made["odd"].note)
    Path(str(mine.path)).unlink()
    made = {m.kind: m for s in explain(production_db, root).steps for m in s.made if s.changes}
    assert made["worker_result"].note == "the file is gone"


# -- the place for context_deliveries --------------------------------------------------------------


def test_what_went_to_the_models_is_told(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session
) -> None:
    merged(repo, agents, production_db)
    root = objective(production_db)
    story = explain(production_db, root)
    fix = next(s for s in story.steps if s.changes)
    sent = context_deliveries(production_db, [fix.task_id])
    assert sent[0]["kind"] == "message" and sent[0]["bytes"] > 100
    assert {row["id"] for row in sent} <= {row["id"] for row in fix.deliveries}
    assert "message to models" in words(story) or "messages to models" in words(story)
    assert "a message of" in words(story, full=True)


# -- why a senior was chosen -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("facts", "made_by", "chosen", "reason"),
    [
        ({"authors": {"antigravity"}}, None, "codex", "antigravity wrote what is reviewed here"),
        ({"low": {"antigravity"}}, None, "codex", "little is left of the quota of antigravity"),
        ({"days": {"antigravity": 3.0, "codex": 12.5}}, None, "codex",
         "more turns a day than that of antigravity (12.5 to 3)"),
        ({"turns": {"antigravity": 4, "codex": 1}}, None, "codex",
         "fewer turns in the last day than antigravity (1 to 4)"),
        ({"score": "codex"}, None, "codex", "its score is higher than that of antigravity"),
        ({"turns": {"copilot": 9}, "low": {"copilot"}}, "copilot", "copilot",
         "it made what is corrected here"),
        ({}, None, "antigravity", "as good as codex in all that counts"),
    ],
)  # fmt: skip
def test_the_reason_is_what_really_decided(
    facts: dict, made_by: str | None, chosen: str, reason: str,
    repo: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The router itself chooses here. Its score alone would name the wrong reason."""
    from app.workforce.orchestrator import register_installed_agents

    names = ("antigravity", "codex", "copilot") if made_by else ("antigravity", "codex")
    register_installed_agents(production_db, set(names))
    pool = "app.routing.senior_pool.SeniorPool"
    monkeypatch.setattr(f"{pool}.authors", lambda *_: facts.get("authors", set()))
    monkeypatch.setattr(f"{pool}.runs_low", lambda _, name: name in facts.get("low", ()))
    monkeypatch.setattr(f"{pool}.recent_turns", lambda _, name: facts.get("turns", {}).get(name, 0))
    monkeypatch.setattr(
        "app.routing.coding_agent_router.turns_a_day",
        lambda _db, name: facts.get("days", {}).get(name),
    )
    if facts.get("score"):
        row = production_db.query(Provider).filter_by(provider_type="antigravity").one()
        row.health_status = "UNKNOWN"
    # What they can do is not the question here.
    for row in production_db.query(Provider):
        row.capabilities_json = {}
    project = ensure_project(production_db, repo)
    task = Task(project_id=project.id, name="Look", description="x", role_required="code_reviewer")
    production_db.add(task)
    production_db.commit()
    plan = CodingAgentRouter(production_db).route(
        task,
        requirement=CodingTaskRequirement(requires_file_write=False),
        require_authenticated=False,
        made_by=made_by,
    )
    assert plan.selected is not None and plan.selected.provider_type == chosen
    row = production_db.get(RoutingDecision, plan.decision_id)
    assert row.outcome_json.get("made_by") == made_by
    told = why_chosen(row)
    assert reason in told[0], told
    if made_by:  # Records from before today do not name who made it. Nothing else explains it.
        row.outcome_json = {k: v for k, v in row.outcome_json.items() if k != "made_by"}
        assert reason in why_chosen(row)[0]


def test_an_agent_that_can_change_files_is_kept_for_changes(production_db: Session) -> None:
    def candidate(name: str, **facts: object) -> dict[str, object]:
        return {"provider_type": name, "score": 90.0, **facts}

    row = RoutingDecision(
        routing_mode="coding_agent",
        ranking_json=[candidate("codex"), candidate("copilot", needed_for_changes=True, score=99)],
    )
    assert "copilot is kept for steps that change files" in why_chosen(row)[0]


def test_the_rating_that_counted_most_is_named_first() -> None:
    """A lead of 12 in speed can count less than one of 8 in quality."""
    def rated(name: str, **ratings: float) -> dict[str, object]:
        return {"provider_type": "groq", "model_id": name, "breakdown": ratings, "score": len(name)}

    weights = InferenceRouter._weights_for_mode(None, RoutingMode.FREE_ONLY, "high")
    row = RoutingDecision(
        routing_mode="free_only",
        ranking_json=[rated("good", quality=88.0, cost=100.0, speed=87.0),
                      rated("other", quality=80.0, cost=90.0, speed=75.0)],
        outcome_json={"weights": weights},
    )  # fmt: skip
    assert "in quality (88 to 80) and speed (87 to 75)" in why_chosen(row)[0]


def test_the_reason_belongs_to_the_work_and_not_to_a_check() -> None:
    """The same model can also have judged the answer of another one, after its own work."""
    at, root = datetime.now(UTC), {"objective_id": "1" * 36, "objective": "x", "status": "x"}
    made = Choice(at=at, level="free model", who="a", why=["it was rated best"])
    judged = Choice(at=at, level="free model", who="a", why=["nobody else"], only_a_check=True)
    step = Step(task_id="2" * 36, name="Look", status="COMPLETED", state="done", asked=["a"],
                worked=["a"], choices=[made, judged])  # fmt: skip
    told = words(Story(**root, state="x", steps=[step], made=[], failed_before=[], cost=Cost()))
    assert "a did it, because it was rated best" in told and "nobody else" not in told


def test_a_model_that_was_not_asked_is_not_called_asked() -> None:
    """The pool leaves out busy accounts, and models that may not see a photo, in the same way."""
    left_out = [{"provider": "groq", "model": "a-8b", "reason": "already_tried"}]
    row = RoutingDecision(routing_mode="free_only", excluded_json=left_out)
    assert ruled_out(row) == ["a-8b (groq): asked already, busy, or not allowed for this request"]
    row = RoutingDecision(
        routing_mode="coding_agent", excluded_json=[{**left_out[0], "model": None}]
    )
    assert ruled_out(row) == ["groq: had been asked already"]


# -- tokens of turns that do not end ---------------------------------------------------------------


def cut_off(repo: Path, agents: Path, db: Session, tmp_path: Path, second: dict) -> Terminal:
    """The first part of the turn is answered and reports 1,000 tokens. The second one is not."""
    asks = {"ask": [outside(tmp_path / "elsewhere.py")], "gives_up": "cancelled"}
    install_fake_agent(agents, "copilot", [asks, second])
    term = Terminal(db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    return term


def when_it_sleeps(agents: Path, then) -> threading.Thread:  # noqa: ANN001
    def wait() -> None:
        marker, deadline = agents / "copilot-log.jsonl.sleeping", time.monotonic() + 15
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        then()

    thread = threading.Thread(target=wait, daemon=True)
    thread.start()
    return thread


def only_turn(db: Session) -> ProviderTurn:
    db.expire_all()
    return db.query(ProviderTurn).one()


def check_what_is_kept(db: Session, repo: Path, status: str) -> None:
    turn = only_turn(db)
    assert turn.status == status
    assert turn.usage_json is not None and turn.usage_json["tokens"]["total_tokens"] == 1000
    # The sum is no more than a lower bound, and is never called complete.
    found = measure(db, ensure_project(db, repo)).senior
    assert (found.tokens, found.silent, found.partial, found.source) == (1000, 0, 1, "ESTIMATED")
    [cost] = cost_of_seniors([(turn, "copilot")])
    assert (cost.new_input, cost.output, cost.partial_turns) == (900, 100, 1)


def test_tokens_are_kept_after_a_timeout(
    repo: Path, agents: Path, production_db: Session, tmp_path: Path, monkeypatch
) -> None:
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "execution_timeout_seconds", 8)
    term = cut_off(repo, agents, production_db, tmp_path, {"sleep": 60})
    term.type("/run copilot --scope src/")
    check_what_is_kept(production_db, repo, "failed")
    row = production_db.query(RoutingDecision).filter_by(routing_mode="coding_agent").first()
    assert row.outcome_json["tokens"] == 1000
    [usage] = usage_since(production_db, datetime.now(UTC) - timedelta(days=1))
    assert usage.failed == {"no answer in time": 1}, "a timeout is no crash"
    assert "at least" in words(explain(production_db, objective(production_db)))


def test_tokens_are_kept_after_a_crash(
    repo: Path, agents: Path, production_db: Session, tmp_path: Path
) -> None:
    # Its shell ends the program of the agent.
    term = cut_off(repo, agents, production_db, tmp_path, {"shell": ["kill -9 $PPID"]})
    term.type("/run copilot --scope src/")
    check_what_is_kept(production_db, repo, "failed")
    [usage] = usage_since(production_db, datetime.now(UTC) - timedelta(days=1))
    assert usage.failed == {"crashed": 1}


def test_tokens_are_kept_after_ctrl_c(
    repo: Path, agents: Path, production_db: Session, tmp_path: Path
) -> None:
    term = cut_off(repo, agents, production_db, tmp_path, {"sleep": 60})
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        when_it_sleeps(agents, lambda: signal.raise_signal(signal.SIGINT))
        term.type("/run copilot --scope src/")
    finally:
        signal.signal(signal.SIGINT, previous)
    check_what_is_kept(production_db, repo, "cancelled")


def test_tokens_are_kept_after_a_stop_from_another_window(
    repo: Path, agents: Path, production_engine, production_db: Session, tmp_path: Path
) -> None:
    term = cut_off(repo, agents, production_db, tmp_path, {"sleep": 60})
    task_id = term.task("fix").id

    def cancel() -> None:
        with create_session_factory(production_engine)() as other:
            DAGScheduler(other).cancel(task_id)

    thread = when_it_sleeps(agents, cancel)
    term.type("/run copilot --scope src/")
    thread.join(timeout=5)
    check_what_is_kept(production_db, repo, "cancelled")
    [usage] = usage_since(production_db, datetime.now(UTC) - timedelta(days=1))
    assert (usage.failed, usage.stopped) == ({}, 1), "a stop is no failure of the agent"
    row = production_db.query(RoutingDecision).filter_by(routing_mode="coding_agent").first()
    assert row.outcome_json["tokens"] == 1000


def test_an_answer_before_the_one_that_was_cut_off_counts_too() -> None:
    """A run can ask its agent several times. Only the last answer never came."""
    first = observed_provider_usage("copilot", {"inputTokens": 900, "outputTokens": 100})
    kept = up_to_now([first], UsageSoFar(), "copilot")
    assert kept is not None and kept.tokens == first.tokens
    assert kept.quota_status == "TOKEN_USAGE_INCOMPLETE"
    # Stopped between two answers: everything was told.
    assert up_to_now([first], None, "copilot") == first
    assert up_to_now([], UsageSoFar(), "copilot") is None


async def test_codex_tells_after_each_request_what_it_took() -> None:
    from app.providers.codex.adapter import CodexSDKProvider

    def report(last: int, total: int) -> SimpleNamespace:
        def counts(given: int) -> dict[str, int]:
            return {"inputTokens": given, "cachedInputTokens": given // 2, "outputTokens": 10,
                    "totalTokens": given + 10}  # fmt: skip

        usage = {"last": counts(last), "total": counts(total)}
        payload = SimpleNamespace(
            token_usage=usage, model_dump=lambda **_: {"threadId": "t", "tokenUsage": usage}
        )
        return SimpleNamespace(method="thread/tokenUsage/updated", payload=payload)

    class Handle:
        id = "turn"

        async def stream(self):  # noqa: ANN202
            yield report(1000, 5000)  # The thread had used 4,000 before this turn.
            yield report(3000, 8000)
            raise TimeoutError

    class Thread:
        async def turn(self, _message: str, source: str = "ci") -> Handle:
            return Handle()

    heard, provider = UsageSoFar(), CodexSDKProvider()
    provider._threads["thread"] = Thread()
    provider._on_event = lambda event: heard.hear(event.payload)
    with pytest.raises(TimeoutError):
        await provider.send_message("thread", "task")
    kept = up_to_now([], heard, "codex")
    assert kept is not None and kept.tokens is not None and kept.tokens.input_tokens == 4000
    assert kept.quota_status == "TOKEN_USAGE_INCOMPLETE"


@pytest.mark.parametrize(
    ("tokens", "new"),
    [
        ({"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 50,
          "total_tokens": 1050}, 200),
        ({"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 50,
          "total_tokens": 1850}, 1000),
        ({"input_tokens": 1000, "cached_input_tokens": 9000, "output_tokens": 50}, 1000),
        ({"input_tokens": 1000, "output_tokens": 50, "total_tokens": 1050}, 1000),
    ],
)  # fmt: skip
def test_new_input_is_told_apart_from_cached_input(tokens: dict, new: int) -> None:
    """Some count what was cached as a part of the input, others beside it."""
    [cost] = cost_of_seniors([(ProviderTurn(usage_json={"tokens": tokens}), "copilot")])
    assert cost.new_input == new and cost.cached_input == tokens.get("cached_input_tokens")


# -- runs of models --------------------------------------------------------------------------------


def test_every_provider_may_tell_what_was_cached() -> None:
    from app.inference.providers._compat import extract_usage
    from app.inference.providers.gemini.mapper import map_gemini_usage

    said = {"prompt_tokens": 900, "completion_tokens": 100, "total_tokens": 1000,
            "prompt_tokens_details": {"cached_tokens": 600}}  # fmt: skip
    about = {"model_id": "m", "request_id": "r", "duration_seconds": 1.0}
    usage = extract_usage(
        provider_type="openrouter", usage_source="x", usage_dict=said, rate_limit=None, **about
    )
    assert usage.cached_input_tokens == 600
    silent = {**said, "prompt_tokens_details": None}
    usage = extract_usage(
        provider_type="openrouter", usage_source="x", usage_dict=silent, rate_limit=None, **about
    )
    assert usage.cached_input_tokens is None, "unknown is no zero"
    gemini = SimpleNamespace(prompt_token_count=900, cached_content_token_count=700)
    assert map_gemini_usage(usage_meta=gemini, **about).cached_input_tokens == 700


def test_requests_of_an_api_senior_belong_to_its_step(
    repo: Path, senior, production_db: Session
) -> None:
    senior(EDIT_CALC, RuntimeError("something broke"))
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    term.type(f"/run {NAME} --scope src/")
    production_db.expire_all()
    fix = term.task("fix")
    runs = production_db.query(WorkerRun).order_by(WorkerRun.created_at).all()
    assert [run.task_id for run in runs] == [fix.id] * len(runs) and len(runs) >= 2
    assert runs[0].execution_status == "completed" and runs[-1].execution_status == "failed"
    # Its first answer had been paid for. The turn itself ended with an error.
    turn = only_turn(production_db)
    assert turn.status == "failed" and turn.usage_json["tokens"]["total_tokens"] == 1000
    found = measure(production_db, ensure_project(production_db, repo))
    assert (found.api_seniors.tokens, found.inference.turns) == (1000, 0), "counted once"
    step = next(s for s in explain(production_db, fix).steps)
    assert step.cost.free.requests == 0 and step.cost.seniors[0].agent == NAME
    assert any("something broke" in one.what for one in step.failures)
    assert [one.who for one in usage_since(production_db, turn.started_at - timedelta(days=1))] == [
        NAME
    ]
    # It works as a senior, so its failed requests are no tries of free models.
    term.type(f"/resume {fix.id[:8]}")
    senior(RuntimeError("something broke"))
    term.type(f"/run {NAME} {fix.id[:8]} --scope src/")
    step = next(s for s in explain(production_db, term.task("fix")).steps)
    assert step.tried_again == [f"{NAME} was asked again"]
    assert f"Nobody has finished it; {NAME} was asked last" in words(explain(production_db, fix))
    # The terminal itself says that it works. The time of one request is not that of the step.
    run = production_db.query(WorkerRun).first()
    run.execution_status = "running"
    production_db.commit()
    board = Board(create_session_factory(production_db.get_bind()), str(fix.parent_task_id))
    board.senior(fix.id, NAME)
    [row] = [row for row in board.rows() if row.name == "Apply Minimal Fix"]
    assert (row.who, row.seconds) == (NAME, None)


class Limit(Exception):
    """What the Groq package raises for a limit that is over in a moment."""

    status_code = 429
    response = SimpleNamespace(headers={"retry-after": "0"})


def asked(groq: SlowGroq, production_db: Session, *before: Exception) -> WorkerRun:
    """One request through the real pool, after which ``before`` was raised first."""
    from app.inference.providers.groq.adapter import GroqInferenceProvider
    from app.inference.schemas.request import ChatMessage, RoutingRequirement
    from app.inference.worker_pool import InferenceWorkerPool

    good, errors = groq.chat.completions.with_raw_response.create, list(before)

    async def create(**kwargs: object) -> object:
        await asyncio.sleep(0.05)
        if errors:
            raise errors.pop(0)
        return await good(**kwargs)

    groq.chat.completions.with_raw_response.create = create
    pool = InferenceWorkerPool(
        production_db, {"groq": GroqInferenceProvider(api_key="made-up", client=groq)}
    )
    request = pool.execute_routed(
        requirement=RoutingRequirement(task_type="code_explanation"),
        messages=[ChatMessage(role="user", content="How?")],
        max_fallbacks=1,
    )
    try:
        asyncio.run(request)
    except Exception:  # Whether it worked is in the row.
        production_db.rollback()
    production_db.expire_all()
    return production_db.query(WorkerRun).one()


def test_a_run_that_worked_keeps_no_error_of_an_earlier_try(
    groq: SlowGroq, production_db: Session
) -> None:
    run = asked(groq, production_db, Limit("slow down"))
    assert (run.execution_status, run.retry_count) == ("completed", 1)
    assert run.error_code is None and run.error_message is None
    decision = production_db.query(RoutingDecision).one()
    assert decision.outcome_json["failed_before"] == ["rate_limited"], "what was tried is known"


def test_a_failed_run_has_a_duration(groq: SlowGroq, production_db: Session) -> None:
    from app.routing.metrics import ModelMetricsCollector

    run = asked(groq, production_db, ValueError("no such thing"))
    assert run.execution_status == "failed" and run.duration_seconds >= 0.05
    # Failing quickly must not make a model look fast when the next one is chosen.
    stats = ModelMetricsCollector(production_db).stats_for("groq", run.model_id)
    assert stats.failed_runs == 1 and stats.avg_latency_seconds is None


# -- usage for a period ----------------------------------------------------------------------------


def test_usage_of_a_period_names_failures_and_the_cache(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, command
) -> None:
    good = groq.chat.completions.with_raw_response.create

    async def with_cache(**kwargs: object) -> object:
        reply = (await good(**kwargs)).parse()
        reply.usage.prompt_tokens_details = SimpleNamespace(cached_tokens=300)
        return SimpleNamespace(headers={}, parse=lambda: reply)

    groq.chat.completions.with_raw_response.create = with_cache
    merged(repo, agents, production_db)
    now = datetime.now(UTC)
    for number, (age, code) in enumerate([(1, "timeout"), (1, "rate_limited"), (20, "timeout")]):
        status = "rate_limited" if code == "rate_limited" else "failed"
        production_db.add(
            WorkerRun(request_id=f"r{number}", provider_type="groq", model_id="a-8b",
                      execution_status=status, error_code=code, duration_seconds=60.0,
                      created_at=now - timedelta(days=age))
        )  # fmt: skip
    production_db.commit()
    answers = production_db.query(WorkerRun).filter_by(execution_status="completed").all()
    found = {one.who: one for one in usage_since(production_db, now - timedelta(days=7))}
    assert list(found)[-1] == "groq", "seniors first"
    free = found["groq"]
    assert free.calls == len(answers) + 2, "the one of three weeks ago is not part of it"
    assert free.failed == {"no answer in time": 1, "at a limit": 1}
    assert (free.new_input, free.cached_input) == (100 * len(answers), 300 * len(answers))
    assert free.output == 40 * len(answers)
    assert free.slowest_seconds < 60, "only answers count for the time"
    assert found["antigravity"].failed == {"at a limit or signed out": 1}
    assert found["antigravity"].average_seconds is None and found["copilot"].average_seconds > 0
    assert "groq failed twice" not in str(failures_in_words(free))

    out = " ".join(command("usage", "--days", "7").replace("│", " ").split())
    assert "the last 7 days, all projects" in out
    assert "groq failed 2 times: 1 no answer in time, 1 at a limit" in out, out
    longer = " ".join(command("usage", "--days", "30").split())
    assert "groq failed 3 times: 2 no answer in time, 1 at a limit" in longer
    explained = explain(production_db, objective(production_db))
    assert explained.cost.free.cached_input == 300 * len(answers)


# -- how much context was given --------------------------------------------------------------------


def test_the_context_is_counted_with_the_measured_factor(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, command
) -> None:
    merged(repo, agents, production_db)
    rows = production_db.query(ContextRecord).all()
    assert rows and USUAL_TOKENS_PER_BYTE == 0.4
    for row in rows:
        assert row.estimated_tokens <= row.bytes_loaded * 0.4 + 1
        assert packet_tokens(row) == (row.estimated_tokens, row.full_context_tokens)
    before = measure(production_db, ensure_project(production_db, repo))
    # The same record as it was written until now, with 1.1 tokens for a byte.
    for row in rows:
        first = {k: v for k, v in row.sources_json[0].items() if k != "tokens_per_byte"}
        row.sources_json = [first, *row.sources_json[1:]]
        row.estimated_tokens = round(row.bytes_loaded * 1.1)
        row.full_context_tokens = round((row.full_context_tokens or 0) / 0.4 * 1.1)
    production_db.commit()
    after = measure(production_db, ensure_project(production_db, repo))
    assert after.packet_tokens == before.packet_tokens
    assert abs(after.full_context_tokens - before.full_context_tokens) <= 2 * len(rows)


def test_what_a_task_was_given_is_read_and_not_built_again(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, command
) -> None:
    merged(repo, agents, production_db)
    steps = explain(production_db, objective(production_db)).steps
    fix, tests = steps[2].task_id[:8], steps[3].task_id[:8]
    given = command("context", "inspect", fix)
    assert "copilot: a message of" in given and "Related code" in given
    assert "Nothing is on record" in command("context", "inspect", tests)
    # Nobody ever writes such notes, so the command said "nothing" about every task.
    assert "copilot did it, because" in command("memory", "task", fix)
    assert "copilot" in command("tasks", "inspect", fix)
    # Also for one job of a step, and for the whole objective.
    job = production_db.query(Task).filter_by(parent_task_id=steps[0].task_id).first()
    assert job is not None and steps[0].worked[0] in command("tasks", "inspect", job.id)
    whole = command("tasks", "inspect", objective(production_db).id)
    assert "copilot" in whole and steps[0].worked[0] in whole


def test_sessions_show_who_worked_on_what_and_when(
    repo: Path, agents: Path, groq: SlowGroq, production_db: Session, command
) -> None:
    term = merged(repo, agents, production_db)
    today = f"{datetime.now().astimezone():%d %b}"
    for out in (command("sessions"), term.type("/sessions")):
        plain = " ".join(out.replace("│", " ").split())
        assert "copilot" in plain and "antigravity" in plain, out
        assert "Apply Minimal Fix" in plain and "of: Fix the crash" in plain and today in plain
        assert "completed" in plain and "failed" in plain
    session = production_db.query(ProviderTurn).order_by(ProviderTurn.started_at.desc()).first()
    one = command("sessions", "inspect", session.session_id)
    assert "copilot" in one and "100 out" in one


def test_a_long_line_goes_on_below_its_own_words() -> None:
    line = "   Changed: " + "src/a-long-name.py, " * 8
    rows = wrapped(line, 60).split("\n")
    assert len(rows) > 2 and rows[0].startswith("   Changed") and rows[1].startswith("     src/")
    assert all(row.rstrip(",").endswith(".py") for row in rows), "no name is cut in two"


def test_several_jobs_of_a_step_are_no_second_try(
    texts: Path, agents: Path, writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Free models write two texts, the senior judges them, and another model compares."""
    writers.texts = {"a.md": ["It is free.\n"], "b.md": ["b is here.\n"]}
    planned = tree([part(name.upper(), f"{name}.md") for name in "ab"])["say"]
    lead_with(monkeypatch, texts, production_db, ReadingLead(planned, FINE), WISH)
    make = explain(production_db, objective(production_db)).steps[-1]
    assert make.worked == ["codex"] and make.helped == ["a-8b (groq)"]
    assert {choice.part for choice in make.choices} >= {"Make It: A", "Make It: B"}
    assert make.failures == [] and make.tried_again == []
    assert sum(make.looked_at.values()) > 0
    told = words(explain(production_db, objective(production_db)))
    assert "codex had the lead" in told and "it had accepted work of a-8b (groq)" in told
    assert "Done together with Plan" in told and "single statements" in told


def test_a_change_that_was_never_made_is_not_claimed(
    repo: Path, agents: Path, production_db: Session
) -> None:
    install_fake_agent(agents, "copilot", [{"say": "It adds both numbers."}])
    term = Terminal(production_db, repo)
    term.type("How does calc.py add numbers?")
    term.type("/run")
    story = explain(production_db, objective(production_db))
    assert production_db.query(IntegrationProposal).count() == 0
    assert all(step.changes == [] for step in story.steps) and "Changed:" not in words(story)


def test_a_draft_is_not_called_the_work_if_the_senior_broke_down(
    texts: Path, agents: Path, writers, production_db: Session, keychain: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    writers.texts = {"a.md": ["It is free.\n"], "b.md": ["b is here.\n"]}
    planned = tree([part(name.upper(), f"{name}.md") for name in "ab"])["say"]
    lead_with(monkeypatch, texts, production_db, ReadingLead(planned), WISH)  # No second answer.
    make = explain(production_db, objective(production_db)).steps[-1]
    assert (make.state, make.worked, make.helped) == ("failed", [], ["a-8b (groq)"])
    told = words(explain(production_db, objective(production_db)))
    assert "Nobody has finished it; codex was asked last; accepted so far: work of a-8b" in told
