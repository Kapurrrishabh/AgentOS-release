"""Who is asked first, how long somebody rests, and what is left of the day.

From 20 real tasks of 28 December 2026. Two of six models used up their day without one answer, and
the best one was used up by small tasks when the large ones came. No request leaves this Mac.
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.models import Provider, RateLimitEvent, WorkerRun
from app.inference import requests_left
from app.inference.free_models import DOES_IT_ALONE
from app.inference.limit_times import day_began, until_the_next_day
from app.inference.providers.gemini.adapter import GeminiInferenceProvider
from app.inference.providers.gemini.mapper import requests_a_day
from app.inference.rate_limiter import NOT_THERE, ODD, UPSTREAM
from app.inference.requests_left import (
    SMALL_FIRST,
    in_order,
    is_small,
    left_today,
    told_before_the_start,
    tries_in_vain,
)
from app.tests.fake_agent import install_fake_agent
from app.tests.test_api_seniors import NAME, Clock, Overloaded, clock, senior  # noqa: F401
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_ladder import (  # noqa: F401
    ALL,
    EDIT,
    FIX,
    _second_model,
    begun,
    ladder,
)
from app.tests.test_senior_handover import said
from app.tests.test_workflow_end_to_end import agents, repo  # noqa: F401
from app.tui import shell
from app.tui.ladder import short_request, tries_left

HELIUM, HYDROGEN, SIX = DOES_IT_ALONE[0], DOES_IT_ALONE[1], "gemini:gemini-3.6-flash"
NOW = datetime.now(UTC)
# As Google wrote it on 28 December 2026.
REFUSAL = (
    "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'message': 'You exceeded your current quota. "
    "* Quota exceeded for metric: generativelanguage.googleapis.com/"
    "generate_content_free_tier_requests, limit: 20, model: gemini-3.6-flash', 'details': "
    "[{'violations': [{'quotaId': 'GenerateRequestsPerDayPerProjectPerModel-FreeTier', "
    "'quotaDimensions': {'model': 'gemini-3.6-flash', 'location': 'global'}, "
    "'quotaValue': '20'}]}]}}"
)


def refused(
    db: Session, name: str, *, ago: float, kind: str = "overloaded", retry_after: float = 30.0,
    **more: object,
) -> None:  # fmt: skip
    provider, _, model = name.partition(":")
    db.add(
        RateLimitEvent(
            provider_type=provider, model_id=model, limit_type=kind,
            retry_after_seconds=retry_after,
            observed_at=datetime.now(UTC) - timedelta(minutes=ago), **more,
        )
    )  # fmt: skip
    db.commit()


def asked(
    db: Session, name: str, times: int, *, ago: float = 1, status: str = "completed"
) -> None:
    provider, _, model = name.partition(":")
    at = datetime.now(UTC) - timedelta(minutes=ago)
    for number in range(times):
        db.add(
            WorkerRun(
                provider_type=provider, model_id=model, execution_status=status, created_at=at,
                completed_at=at, request_id=f"{name}-{ago}-{status}-{number}",
            )
        )  # fmt: skip
    db.commit()


# -- who is asked first ---------------------------------------------------------------------------


def test_the_best_is_first_and_others_do_the_small_tasks(production_db: Session) -> None:
    assert in_order(production_db, DOES_IT_ALONE) == list(DOES_IT_ALONE)
    small = in_order(production_db, DOES_IT_ALONE, small=True)
    assert small[0] == SIX and small.index(HELIUM) > 0
    assert set(SMALL_FIRST) == set(DOES_IT_ALONE), "whoever is added needs a place in both"


def test_who_did_not_answer_twice_goes_to_the_end_and_is_not_left_out(
    production_db: Session,
) -> None:
    refused(production_db, HELIUM, ago=20)
    assert in_order(production_db, DOES_IT_ALONE)[0] == HELIUM, "once can happen to anybody"
    refused(production_db, HELIUM, ago=10)
    refused(production_db, HYDROGEN, ago=9)
    line = in_order(production_db, DOES_IT_ALONE)
    assert line[0] == HYDROGEN and line[-1] == HELIUM and len(line) == len(DOES_IT_ALONE)
    asked(production_db, HELIUM, 1, ago=5)
    assert in_order(production_db, DOES_IT_ALONE)[0] == HELIUM, "it has answered since then"


def test_what_is_long_ago_or_about_something_else_does_not_count(production_db: Session) -> None:
    provider, _, model = HELIUM.partition(":")
    for ago in (190, 200, 210):
        refused(production_db, HELIUM, ago=ago)
    refused(production_db, HELIUM, ago=5, kind="today")
    refused(production_db, HELIUM, ago=5, kind=NOT_THERE)
    refused(production_db, HYDROGEN, ago=5)
    assert tries_in_vain(production_db, provider, model) == 0
    refused(production_db, HELIUM, ago=4, kind=UPSTREAM)
    refused(production_db, HELIUM, ago=3, kind=ODD)
    assert tries_in_vain(production_db, provider, model) == 2


def test_whoever_is_used_up_for_today_is_last_also_when_its_pause_is_over(
    production_db: Session,
) -> None:
    refused(production_db, HELIUM, ago=0, kind="today", retry_after=1.0)
    for ago in (2, 1):
        refused(production_db, HYDROGEN, ago=ago)
    assert in_order(production_db, DOES_IT_ALONE)[-2:] == [HYDROGEN, HELIUM]


def test_the_next_request_begins_with_the_one_that_answers(
    ladder, clock: Clock, agents: Path, production_db: Session, monkeypatch  # noqa: F811
) -> None:
    """Through the terminal: two refusals in earlier tasks, and the other one is asked first."""
    log = install_fake_agent(agents, "copilot", [EDIT])
    term, client, _asked = ladder(ALL, picks="stop")
    other = _second_model(production_db, monkeypatch)
    for ago in (30, 20):
        refused(production_db, NAME, ago=ago)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert [call["model"] for call in client.sent] == [other.partition(":")[2]], out
    assert "did the whole task in 1 answer" in out and begun(log) == 0, out


def test_after_many_refusals_it_still_waits_by_itself_and_goes_on(
    ladder, clock: Clock, agents: Path, production_db: Session, monkeypatch  # noqa: F811
) -> None:
    """A longer rest for them was tried. Nobody was there to say "wait", and the step stopped."""
    install_fake_agent(agents, "copilot", [EDIT])
    term, client, _asked = ladder(*[Overloaded() for _ in range(3)], ALL, picks="stop")
    _second_model(production_db, monkeypatch)
    monkeypatch.setattr(get_settings(), "wait_for_free_seconds", 120)
    waited: list[str] = []

    def wait(_task: object) -> bool:
        waited.append("yes")
        monkeypatch.setattr("app.tui.ladder.SeniorPool.unavailable_until", lambda *_: None)
        return True

    monkeypatch.setattr(term.shell, "_wait_for_a_free_model", wait)
    for ago in (40, 30, 20, 10):
        refused(production_db, NAME, ago=ago)
        refused(production_db, "groq:other-70b", ago=ago)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    assert waited == ["yes"] and "AgentOS waits and tries again" in out, out
    assert len(client.sent) == 4 and "did the whole task" in out, out


@pytest.mark.parametrize("small", [True, False])
def test_the_terminal_gives_small_tasks_to_another_one(
    small: bool, ladder, clock: Clock, agents: Path, production_db: Session, repo: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    install_fake_agent(agents, "copilot", [EDIT])
    term, client, _asked = ladder(Overloaded(), ALL, picks="stop")
    other = _second_model(production_db, monkeypatch)
    monkeypatch.setattr(requests_left, "SMALL_FIRST", (other, NAME))
    sizes: list[bool] = []
    usual = shell.first_in_line

    def line(*args: object, small: bool = False) -> tuple[str | None, str]:
        sizes.append(small)
        return usual(*args, small=small)

    monkeypatch.setattr("app.tui.shell.first_in_line", line)
    if not small:
        (repo / "long.py").write_text("x = 1\n" * 3_000)
        subprocess.run(["git", "add", "long.py"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "long"], cwd=repo, check=True)
    term.type(FIX)
    out = said(term, "/run --scope src/,tests/")
    first = other if small else NAME
    assert client.sent[0]["model"] == first.partition(":")[2], out
    assert sizes.count(small) >= 2, "also when the next one takes over"


def test_the_terminal_says_what_is_left_and_warns(
    ladder, clock: Clock, agents: Path, production_db: Session, monkeypatch  # noqa: F811
) -> None:
    install_fake_agent(agents, "copilot", [EDIT])
    began = datetime.now(UTC) - timedelta(hours=2)
    monkeypatch.setattr(requests_left, "day_began", lambda _provider, _now=None: began)
    monkeypatch.setattr(requests_left, "_A_DAY", {"groq": 20})
    term, _client, _asked = ladder(ALL, picks="stop")
    other = _second_model(production_db, monkeypatch)
    asked(production_db, NAME, 19)
    asked(production_db, other, 20)
    out = said(term, FIX)
    assert "big-70b 1 of 20, other-70b 0 of 20" in out, out
    assert "Only about 1 free request left today" in out, out
    assert tries_left(production_db, NAME) == "about 1 of 20 requests left today"
    row = production_db.query(Provider).filter_by(provider_type=other).one_or_none()
    if row is None:
        row = Provider(provider_type=other, display_name=other)
        production_db.add(row)
    row.enabled = False
    production_db.commit()
    out = said(term, "/plan --new Add a function that multiplies two numbers to calc.py")
    assert "big-70b 1 of 20." in out and "other-70b 0 of 20" not in out, "it is switched off"


# -- what is left of the day ----------------------------------------------------------------------


def test_every_request_of_the_day_counts_also_one_without_an_answer(
    production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    began = datetime.now(UTC) - timedelta(hours=2)
    monkeypatch.setattr(requests_left, "day_began", lambda _provider, _now=None: began)
    asked(production_db, HELIUM, 6)
    asked(production_db, HELIUM, 5, status="failed")
    asked(production_db, HELIUM, 7, ago=180)  # Yesterday, as the provider counts.
    asked(production_db, HYDROGEN, 3)
    left = left_today(production_db, HELIUM)
    assert left is not None and (left.left, left.most) == (9, 20)
    asked(production_db, HELIUM, 30, ago=2)
    left = left_today(production_db, HELIUM)
    assert left is not None and left.left == 0


def test_a_refusal_counts_more_than_the_count(production_db: Session) -> None:
    refused(production_db, HELIUM, ago=0, kind="today", snapshot_json={"rpd_limit": 35})
    left = left_today(production_db, HELIUM)
    assert left is not None and (left.left, left.most) == (0, 35)
    assert left_today(production_db, "groq:x") is None, "nobody knows it"


def test_openrouter_counts_its_free_models_together(
    production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    began = datetime.now(UTC) - timedelta(hours=2)
    monkeypatch.setattr(requests_left, "day_began", lambda _provider, _now=None: began)
    asked(production_db, "openrouter:a/one:free", 4)
    asked(production_db, "openrouter:b/two:free", 3)
    asked(production_db, "openrouter:c/paid", 9)
    left = left_today(production_db, "openrouter:a/one:free")
    assert left is not None and (left.left, left.most) == (43, 50)


def test_google_names_its_limit_only_in_the_refusal() -> None:
    assert requests_a_day(REFUSAL) == 20
    per_minute = REFUSAL.replace("RequestsPerDay", "RequestsPerMinute")
    assert requests_a_day(per_minute) is None
    tokens = REFUSAL.replace("GenerateRequestsPerDay", "GenerateContentInputTokensPerDay")
    assert requests_a_day(tokens) is None, "tokens are no requests"
    info = GeminiInferenceProvider(api_key="pretend")._convert_error(RuntimeError(REFUSAL)).info
    assert info.quota_exhausted and info.rate_limit is not None and info.rate_limit.rpd_limit == 20
    assert info.rate_limit.rpd_remaining is None
    without = REFUSAL.replace("'quotaValue': '20'", "'x': 1}, {'quotaId': 'T', 'quotaValue': '99'")
    assert requests_a_day(without) is None, "that is the number of another limit"


def test_a_day_begins_when_the_provider_says() -> None:
    now = datetime(2026, 12, 28, 16, 0, tzinfo=UTC)
    began = day_began("gemini", now)
    assert began == datetime(2026, 12, 28, 8, 0, tzinfo=UTC), "half past one in India"
    assert until_the_next_day("gemini", now) == pytest.approx(16 * 3600 + 60)
    assert day_began("groq", now) is None


def test_few_requests_are_said_before_the_start(production_db: Session) -> None:
    line, warning = told_before_the_start(production_db, DOES_IT_ALONE)
    assert "gemini-4-helium 20 of 20" in line and warning is None
    for name in DOES_IT_ALONE[1:]:
        refused(production_db, name, ago=0, kind="today")
    asked(production_db, HELIUM, 17, ago=0)
    line, warning = told_before_the_start(production_db, DOES_IT_ALONE)
    assert "gemini-4-helium 3 of 20" in line and "gemini-3.6-flash 0 of 20" in line
    assert warning is not None and "Only about 3 free requests" in warning
    assert "can take 4" in warning and "New ones come at" in warning
    assert told_before_the_start(production_db, DOES_IT_ALONE, small=True)[1] is None


def test_all_used_up_by_the_count_is_a_warning(
    production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    began = datetime.now(UTC) - timedelta(hours=2)
    monkeypatch.setattr(requests_left, "day_began", lambda _provider, _now=None: began)
    for name in DOES_IT_ALONE:
        asked(production_db, name, 20)
    _line, warning = told_before_the_start(production_db, DOES_IT_ALONE, small=True)
    assert warning is not None and "Only about 0 free requests" in warning


def test_busy_is_not_used_up(production_db: Session) -> None:
    for name in DOES_IT_ALONE:
        for ago in (3, 2):
            refused(production_db, name, ago=ago)
    line, warning = told_before_the_start(production_db, DOES_IT_ALONE)
    assert "gemini-4-helium 20 of 20" in line
    assert warning is not None and "did not answer lately" in warning
    assert "New ones come" not in warning and "used up" not in warning
    for name in DOES_IT_ALONE[1:]:
        refused(production_db, name, ago=0, kind="today")
    _line, warning = told_before_the_start(production_db, DOES_IT_ALONE)
    assert warning is not None and warning.startswith("gemini-4-helium did not answer lately")
    assert "5 of 6 models are used up. New ones come at" in warning


def test_one_limit_for_all_models_counts_once(
    production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    began = datetime.now(UTC) - timedelta(hours=2)
    monkeypatch.setattr(requests_left, "day_began", lambda _provider, _now=None: began)
    asked(production_db, "openrouter:a/one:free", 47)
    both = ["openrouter:a/one:free", "openrouter:b/two:free"]
    _line, warning = told_before_the_start(production_db, both)
    assert warning is not None and "Only about 3 free requests" in warning
    assert told_before_the_start(production_db, [*both, "groq:x"])[1] is None, "nobody knows"


def test_nothing_is_said_about_models_whose_day_nobody_knows(production_db: Session) -> None:
    assert told_before_the_start(production_db, ["groq:other-70b"]) == ("", None)


# -- what is a small task -------------------------------------------------------------------------


def test_a_task_is_small_by_its_words_and_its_files(tmp_path: Path) -> None:
    assert is_small("Add a sum", 9_000) and not is_small("Add a sum", 15_000)
    assert not is_small("x" * 4_001, 0), "a long request for an empty folder is a large task"
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "a.py").write_text("x = 1\n" * 100)
    assert short_request("Add a sum", tmp_path)
    (tmp_path / "data.csv").write_text("1,2\n" * 20_000)  # Only named, not sent.
    assert short_request("Add a sum", tmp_path)
    (tmp_path / "b.py").write_text("x = 1\n" * 2_500)
    assert not short_request("Add a sum", tmp_path)
