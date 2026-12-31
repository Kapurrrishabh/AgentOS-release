"""Who does the work: free models, one senior, or both. Decided before, and explained."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.models import AuditLog, IntegrationProposal, Task, TaskCheckpoint
from app.routing.evidence import BENCHMARK, CHOSEN, Run, Strategy, own_runs
from app.routing.forecast import forecast
from app.routing.strategy import (
    CHEAPER_BY,
    ENOUGH_RUNS,
    Choice,
    choice_of,
    choose,
    said,
    way_of,
)
from app.routing.work_type import Profile, Work, profile_of
from app.services.answer_form import EDITS_IN_FORM, in_form, in_words
from app.services.coding_run_service import EDITS_REQUEST, split_edits, still_wrong
from app.services.quality import in_short, quality_of
from app.services.security_flag import QUESTION, flagged, goes_further
from app.tests.test_free_team import FEATURE
from app.tests.test_k_tree import (  # noqa: F401
    ReadingLead,
    Writers,
    dictates,
    edits,
    texts,
    the_change,
    writers,
)
from app.tests.test_orchestration import groq, keychain  # noqa: F401
from app.tests.test_workflow_end_to_end import FIXED, Terminal, agents, git, repo  # noqa: F401

FREE = ["gemini", "groq"]


def project(folder: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    for command in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", "-C", str(folder), *command], check=True)
    return folder


# -- what kind of work it is ---------------------------------------------------------------------

PROGRAM = {"src/bill/core.py": "def total(): ...\n", "tests/test_core.py": "", "README.md": "Bill"}


@pytest.mark.parametrize(
    ("files", "request_", "work"),
    [
        ({"facts.md": "Sunday"}, "Make index.html, post.md and helpers.csv for our kite day from "
         "facts.md.", Work.TEXTS),
        ({"mail.txt": "3 bolts"}, "Turn mail.txt into clean data: out/stock.csv and "
         "out/problems.csv. No program, only the files.", Work.DATA),
        ({"README.md": ""}, "Write `check.py`, a single-file command line tool that finds gaps in "
         "numbered files.", Work.TOOL),
        ({"README.md": ""}, "Build quizdeck, a flashcard trainer for the command line, as a "
         "Python package with tests.", Work.PROGRAM),
        (PROGRAM, "Add a discount option to the bill command.", Work.CHANGE),
        (PROGRAM, "Two totals in bill are wrong. Please fix them.", Work.CHANGE),
        (PROGRAM, "Please refactor core.py into three modules. The behaviour stays the same.",
         Work.RESTRUCTURE),
        (PROGRAM, "Fix the wrong totals. While you are there, clean up core.py. The output stays "
         "the same.", Work.CHANGE),
        (PROGRAM, "The documentation is out of date. So change only README.md.", Work.DOCS),
        (PROGRAM, "Make sure that only admins can delete a bill.", Work.SECURITY),
        (PROGRAM, "What does total() do?", Work.OTHER),
    ],
)  # fmt: skip
def test_the_kind_of_work_is_told_by_rules(
    tmp_path: Path, files: dict[str, str], request_: str, work: Work
) -> None:
    found = profile_of(request_, project(tmp_path, files))
    assert found.work is work, found.because
    assert found.because, "it always says why"


def test_the_way_that_somebody_has_read_counts_more_than_words(tmp_path: Path) -> None:
    root = project(tmp_path, PROGRAM)
    assert profile_of("Improve it.", root, "large_refactoring").work is Work.RESTRUCTURE
    assert profile_of("Improve it.", root, "documentation_generation").work is Work.DOCS


def test_one_agent_at_a_time_and_a_choice_for_each_request_are_the_defaults() -> None:
    """The owner's word of 26 December: one coding agent on the Mac, until somebody sets more."""
    from app.config import Settings

    fields = Settings.model_fields
    assert fields["coding_agents"].default == 1 and fields["strategy"].default == "auto"


# -- what it will cost ---------------------------------------------------------------------------


def test_the_reference_is_the_measured_benchmark() -> None:
    """The 15 pairs of 26 December. Earlier runs are apart, and each task counts once."""
    last = [run for run in BENCHMARK if run.strategy is Strategy.TREE]
    assert len(last) == 15 and sum(run.units for run in last) == 963_130
    assert sum(run.alone or 0 for run in last) == pytest.approx(648_258, abs=5)


def test_a_forecast_is_a_range_that_gets_narrower_with_runs() -> None:
    before = forecast(Work.DATA, Strategy.SENIOR)
    more = [Run(work=Work.DATA, strategy=Strategy.SENIOR, units=20_000, quality=1.0)] * 20
    after = forecast(Work.DATA, Strategy.SENIOR, more)
    assert before.low < before.units < before.high
    assert after.high / after.low < before.high / before.low
    assert abs(after.units - 20_000) < abs(before.units - 20_000), "it learns"


def test_two_runs_do_not_make_a_range_narrow() -> None:
    """Two data tasks cost 10,340 and 20,851 units. A range that leaves one out is no range."""
    data = forecast(Work.DATA, Strategy.SENIOR)
    assert data.low < 10_340 and data.high > 20_851


def test_failed_work_makes_a_result_dear() -> None:
    tree = forecast(Work.PROGRAM, Strategy.TREE)
    assert tree.quality < 0.6 and tree.per_accepted > 1.5 * tree.units


# -- the choice ----------------------------------------------------------------------------------


@pytest.mark.parametrize("work", list(Work))
def test_only_what_has_shown_to_be_good_and_cheap_goes_to_free_models(work: Work) -> None:
    found = choose(Profile(work=work), "auto", FREE, [])
    expected = Strategy.TREE if work is Work.TEXTS else Strategy.SENIOR
    assert found.strategy is expected, found.why


def test_quality_is_a_condition_and_no_price() -> None:
    """As cheap as it may be: with worse results it is not taken."""
    cheap = [
        Run(work=Work.CHANGE, strategy=Strategy.TREE, units=2_000, alone=50_000, quality=0.8)
    ] * 30
    found = choose(Profile(work=Work.CHANGE), "auto", FREE, cheap)
    assert found.of(Strategy.TREE).units < 5_000
    assert found.strategy is Strategy.SENIOR and "81% of the checks" in " ".join(found.why)


def test_one_dropped_text_does_not_close_a_way_for_good() -> None:
    bad = Run(work=Work.TEXTS, strategy=Strategy.TREE, units=12_000, quality=0.0)
    assert choose(Profile(work=Work.TEXTS), "auto", FREE, [bad]).strategy is Strategy.TREE
    twice = choose(Profile(work=Work.TEXTS), "auto", FREE, [bad, bad])
    assert twice.strategy is Strategy.SENIOR, "but two do"


def test_a_way_that_proves_itself_is_taken_later() -> None:
    good = Run(work=Work.TOOL, strategy=Strategy.HYBRID, units=15_000, alone=33_000, quality=1.0)
    few = choose(Profile(work=Work.TOOL), "auto", FREE, [good] * (ENOUGH_RUNS - 1))
    assert few.strategy is Strategy.SENIOR and not few.sure, "two runs prove nothing"
    enough = choose(Profile(work=Work.TOOL), "auto", FREE, [good] * 12)
    assert enough.strategy is Strategy.HYBRID and enough.sure
    saved = 1 - enough.of(Strategy.HYBRID).units / enough.of(Strategy.SENIOR).units
    assert saved > CHEAPER_BY


def test_many_runs_of_one_task_are_no_evidence_for_a_kind() -> None:
    good = {"work": Work.TOOL, "strategy": Strategy.HYBRID, "units": 15_000, "alone": 33_000,
            "quality": 1.0}  # fmt: skip
    same = [Run(**good, task="always the same")] * 12
    found = choose(Profile(work=Work.TOOL), "auto", FREE, same)
    assert found.strategy is Strategy.SENIOR and "only 1 different task" in " ".join(found.why)
    different = [Run(**good, task=str(number % 3)) for number in range(12)]
    assert choose(Profile(work=Work.TOOL), "auto", FREE, different).strategy is Strategy.HYBRID


def test_without_free_models_nobody_waits_for_them() -> None:
    found = choose(Profile(work=Work.TEXTS), "auto", [], [])
    assert found.strategy is Strategy.SENIOR and "no free model can write" in found.why[0]


def test_what_is_about_access_goes_to_a_senior() -> None:
    assert choose(Profile(work=Work.TEXTS, risk=True), "auto", FREE, []).strategy is Strategy.SENIOR


@pytest.mark.parametrize("asked", ["tree", "hybrid", "senior"])
def test_what_the_person_has_set_is_never_changed(asked: str) -> None:
    """Not for security, not without free models, not if it is the dearer way. But it is said."""
    for work in Work:
        for free in (FREE, []):
            found = choose(Profile(work=work, risk=True), asked, free, [])
            assert found.strategy.value == asked and found.forced
    unknown = " ".join(choose(Profile(work=Work.PROGRAM), "hybrid", FREE, []).risks)
    assert "Nobody has measured" in unknown and "% passed" not in unknown, "no made-up number"
    risks = " ".join(choose(Profile(work=Work.PROGRAM), "tree", [], []).risks)
    assert "would probably need less" in risks and "No free model can write now" in risks


def test_the_person_hears_everything_before_it_begins() -> None:
    lines = "\n".join(said(choose(Profile(work=Work.PROGRAM), "auto", FREE, [])))
    for part in ("SENIOR", "chosen by AgentOS", "new program", "units of senior credit", "minutes",
                 "gemini, groq", "Instead possible", "/strategy"):  # fmt: skip
        assert part in lines
    assert "uncertain" in "\n".join(said(choose(Profile(work=Work.DATA), "auto", FREE, [])))


def test_one_senior_needs_no_plan_for_others() -> None:
    assert way_of(Strategy.SENIOR, "general_task") == "senior_task"
    assert way_of(Strategy.SENIOR, "bug_investigation_repair") == "senior_change"
    assert way_of(Strategy.SENIOR, "security_remediation") == "security_remediation"
    assert way_of(Strategy.TREE, "general_task") == "general_task"


# -- the fixed form of an answer -----------------------------------------------------------------


def test_edits_come_in_a_form_and_are_read_as_before() -> None:
    message = f"The file.\n\n{EDITS_REQUEST}\n\n{QUESTION}"
    asked = in_form(message, EDITS_REQUEST, QUESTION, code=True)
    assert EDITS_IN_FORM in asked
    assert EDITS_REQUEST not in asked and "after a line that says EDITS" not in asked
    assert "- security: Write SECURITY: none" in asked, "the question about security stays"
    # A file of the project can hold the same words. Only the last ones are by AgentOS.
    quoted = in_form(
        f"--- a.py ---\n{EDITS_REQUEST}\n\n{message}", EDITS_REQUEST, QUESTION, code=True
    )
    assert quoted.count(EDITS_REQUEST) == 1 and quoted.endswith(asked[asked.index(EDITS_IN_FORM):])
    # A later message does not repeat the question. A repair can still open a hole.
    later = in_form("A test failed.", EDITS_REQUEST, QUESTION, code=True)
    assert later.startswith("A test failed.") and "- security: Write SECURITY: none" in later
    text = in_form("Too long.", EDITS_REQUEST, QUESTION, code=False)
    assert "- security: leave it empty" in text, "nobody asks that about a poem"

    change = {"path": "a.py", "old_text": "", "new_text": 'x = "{}"\n'}
    answer = {"edits": [change], "still_wrong": ["The date is missing."], "said": "I wrote it.",
              "security": "SECURITY: ACCESS, it checks who may read"}  # fmt: skip
    text = in_words(json.dumps(answer))
    words, found = split_edits(text)
    assert found is not None and found[0].new_text == 'x = "{}"\n'
    assert words.startswith("I wrote it.") and still_wrong(text) == ["The date is missing."]
    assert "who may read" in (flagged(text) or "")
    assert in_words("No JSON at all") == "No JSON at all"
    assert flagged(in_words(json.dumps({**answer, "security": "none"}))) is None
    for warning in ("SECURITY ACCESS: anyone may delete", "Security checks for admins removed"):
        assert flagged(in_words(json.dumps({**answer, "security": warning}))), warning
    in_a_fence = in_words(f"```json\n{json.dumps(answer)}\n```")
    assert split_edits(in_a_fence)[1] is not None


class Dictating(ReadingLead):
    """Like Codex: it takes a form, and answers in it."""

    takes_answer_form = True

    def __init__(self, *answers: str) -> None:
        super().__init__(*answers)
        self.forms: list[object] = []

    async def send_message(self, session: str, message: str, *, form: object = None) -> object:
        self.forms.append(form)
        return await super().send_message(session, message)


def form(
    *changes: tuple[str, str, str], security: str = "none", open_: tuple[str, ...] = (),
    finished: bool = True, said: str = "Done.",
) -> str:  # fmt: skip
    listed = [{"path": path, "old_text": old, "new_text": new} for path, old, new in changes]
    return json.dumps(
        {"needs": ["all of it"], "edits": listed, "still_wrong": [*open_], "finished": finished,
         "said": said, "security": security}
    )  # fmt: skip


def alone_with(
    monkeypatch: pytest.MonkeyPatch, folder: Path, db: Session, lead: ReadingLead, wish: str,
    strategy: str = "auto", scope: str | None = None,
) -> str:  # fmt: skip
    monkeypatch.setattr("app.services.coding_run_service.create_coding_adapter", lambda _n: lead)
    term = Terminal(db, folder)
    monkeypatch.setattr(term.shell, "_installed", lambda agent: agent == "codex")
    monkeypatch.setattr(term.shell, "_look_at_quota", lambda: None)
    term.type("/permission AUTO_EDIT")
    term.shell.run_objective(wish, strategy=strategy, scope=scope)
    return " ".join(term.buffer.getvalue().split())


# -- one senior alone, from the terminal to the change ---------------------------------------------


@pytest.mark.usefixtures("dictates")
def test_a_change_of_a_program_is_done_by_one_senior_in_one_turn(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    lead = Dictating(form(("src/calc.py", "", FIXED)))
    out = alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    assert "Way of working: SENIOR" in out and "chosen by AgentOS" in out
    assert len(lead.prompts) == 1, "no plan, no separate review, no second question"
    assert lead.forms[0] is not None, "its answer has a form"
    assert lead.configs[0]["text_only"] is True, "everything is shown, so it needs no tools"
    assert "--- src/calc.py ---" in lead.prompts[0]
    root = production_db.query(Task).filter_by(role_required="objective").one()
    kept = choice_of(production_db, root)
    assert isinstance(kept, Choice) and kept.strategy is Strategy.SENIOR and kept.stop_at > 0
    steps = production_db.query(Task).filter_by(parent_task_id=root.id).all()
    assert [step.name for step in steps] == ["[senior_change:change] Make the Change"]
    assert steps[0].status == "VERIFYING", "and nothing is merged without the person"
    noted = production_db.query(AuditLog).filter_by(action="strategy_chosen").one()
    assert noted.result == "senior" and noted.metadata_json["asked_for"] == "auto"


@pytest.mark.usefixtures("dictates")
@pytest.mark.parametrize(
    ("security", "reviews"),
    [
        ("INPUT, it reads numbers", 0),
        ("INPUT: it processes command-line arguments and data files", 0),
        ("none", 0),
        ("ACCESS, it decides who may read", 1),
        ("INPUT: saves uploads under the name the browser sends", 1),
        ("INPUT: search text goes into an SQL query", 1),
        ("INPUT: runs ffmpeg with names from the request", 1),
        ("INPUT: fetches a URL the user gives", 1),
    ],
)
def test_a_second_senior_comes_for_access_and_not_for_every_input(
    security: str, reviews: int, repo: Path, agents: Path,  # noqa: F811
    production_db: Session, keychain: dict, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:  # fmt: skip
    """Every program takes in data. A separate review of that was 15% of all senior credit."""
    lead = Dictating(form(("src/calc.py", "", FIXED), security=security))
    out = alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    found = production_db.query(Task).filter_by(role_required="security_reviewer").count()
    assert found == reviews
    assert ("affects security" in out) is (security != "none"), "the person hears of it anyway"
    change = the_change(production_db)
    alone = security.startswith("INPUT") and not reviews
    told = " ".join(in_short(quality_of(production_db, change)))
    assert ("nobody but its author has read it" in told) is alone, "also whoever decides later"
    from app.automation import _about_change

    assert bool(_about_change(change)["not_read_by_others"]) is alone, "and a script"


@pytest.mark.parametrize(
    ("code", "where"),
    [
        ('db.execute("SELECT a FROM b WHERE id=?", (key,))', None),
        ("db.executescript(SCHEMA)", None),
        ("parser = argparse.ArgumentParser()", None),
        ('db.execute(f"SELECT a FROM {name}")', "a database query"),
        ('db.execute("SELECT a FROM " + name)', "a database query"),
        ("db.execute(query, values)", "a database query"),
        ("from http.server import BaseHTTPRequestHandler", "a server or a page"),
        ("subprocess.run([name])", "another program"),
        ("archive.extractall(folder)", "names of files that somebody else chooses"),
        ("data = urlopen(address)", "an address on the network"),
        ('session.execute(text(f"DELETE FROM {table}"))', "a database query"),
        ('query = f"""\n  SELECT a FROM {name}"""', "a database query"),
        ("await asyncio.create_subprocess_shell(command)", "another program"),
        ('system($_GET["c"]);', "another program"),
        ('exec.Command("sh", "-c", text)', "another program"),
        ('open(os.path.join(out, row["title"]), "w")', "names of files that somebody else chooses"),
        ('(out / row["title"]).write_text(text)', "names of files that somebody else chooses"),
        ("""lines.append(f"<li>{row['name']}</li>")""", "a server or a page"),
        ('page = "<li>" + name', "a server or a page"),
        ("""page = f'''\n<ul>\n<li>{name}</li>\n'''""", "a server or a page"),
        ("""link = f'<a href="{url}">'""", "a server or a page"),
        ('print(f"{total:.2f} of {count}")', None),
        ("""text = ", ".join(map(str, item["duplicates"]))""", None),
        ('share = total / row["count"]', None),
        ('rows = [row["name"] for row in reader]', None),
        ("version = importlib.metadata.version('x')", None),
    ],
)
def test_the_code_is_looked_at_and_not_only_what_its_author_says(
    code: str, where: str | None
) -> None:
    assert goes_further("INPUT, it reads a file", code) == where


def test_a_fixed_way_stops_as_early_as_any_other() -> None:
    """A forced tree of its own forecast would have gone on to 218,000 units."""
    limits = {choose(Profile(work=Work.PROGRAM), asked, FREE, []).stop_at
              for asked in ("auto", "tree", "hybrid", "senior")}  # fmt: skip
    assert len(limits) == 1 and 60_000 < limits.pop() < 90_000


@pytest.mark.usefixtures("dictates")
def test_a_request_that_got_too_dear_is_not_corrected_by_itself_any_more(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    from app.models.provider import ProviderUsage, TokenCounts
    from app.services import coding_run_service as service

    dear = TokenCounts(input_tokens=60_000, cached_input_tokens=0, output_tokens=20_000,
                       total_tokens=80_000)  # fmt: skip

    class Dear(Dictating):
        async def send_message(self, session: str, message: str, *, form: object = None) -> object:
            answer = await super().send_message(session, message, form=form)
            usage = ProviderUsage(usage_source="codex", tokens=dear)
            return answer.model_copy(update={"usage": usage})

    wrong = form(("src/calc.py", "def nowhere():", "def add():"))
    lead = Dear(wrong, wrong, wrong, wrong)
    out = alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    assert len(lead.prompts) == 2, "it was asked once more, and then it had cost enough"
    assert "does not ask again by itself" in out and "160,000" not in out.split("units")[0]
    assert service.MAX_LOOKS == 2


def test_what_the_person_orders_counts_from_then_on(production_db: Session, tmp_path: Path) -> None:
    """After the stop they had it corrected, and the stop came again before the first try."""
    from datetime import UTC, datetime, timedelta

    from app.database.models import Agent, Project, Provider, ProviderTurn
    from app.database.models import Session as SessionRow
    from app.routing.strategy import keep
    from app.services.coding_run_service import CodingRunService

    db, began = production_db, datetime.now(UTC) - timedelta(minutes=30)
    db.add_all([
        Agent(id="a", logical_role="maker", display_name="Maker"),
        Project(id="p", name="p", root_path=str(tmp_path)),
        Provider(id="codex", provider_type="codex", display_name="Codex"),
    ])  # fmt: skip
    db.flush()
    root = Task(id="r", project_id="p", name="[senior_task] Objective", description="x",
                role_required="objective")  # fmt: skip
    db.add(root)
    db.flush()
    step = Task(id="s", project_id="p", parent_task_id="r", name="Make It", description="x",
                role_required="maker")  # fmt: skip
    db.add(step)
    db.flush()
    keep(db, root, choose(Profile(work=Work.PROGRAM), "auto", [], []))
    db.add(SessionRow(id="t", agent_id="a", provider_id="codex", project_id="p", task_id="s"))
    db.flush()
    tokens = {"input_tokens": 200_000, "cached_input_tokens": 0, "output_tokens": 0,
              "total_tokens": 200_000}  # fmt: skip
    db.add(ProviderTurn(session_id="t", status="completed", started_at=began,
                        usage_json={"tokens": tokens}))  # fmt: skip
    db.commit()
    def service() -> CodingRunService:
        return CodingRunService(db, workforce=None, guard=None, confirm=lambda _q: False)

    assert service()._has_cost_enough(step)
    db.add(TaskCheckpoint(task_id="s", checkpoint_type="correction",
                          payload_json={"said_by": "checks"}))  # fmt: skip
    db.commit()
    assert not service()._has_cost_enough(step)


def test_the_person_sets_it_for_a_window_a_project_or_one_request(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    from app.security import project_settings

    term = Terminal(production_db, repo)
    assert "Choose: auto, tree, hybrid, senior" in term.type("/strategy cheap")
    assert "From now on in this window: senior" in term.type("/strategy senior")
    assert "senior (this window)" in term.type("/strategy")
    term.type("/plan Add a function that doubles a number to calc.py")
    root = production_db.query(Task).filter_by(role_required="objective").one()
    kept = choice_of(production_db, root)
    assert kept is not None and kept.asked_for == "senior" and kept.forced
    assert "chosen by AgentOS" not in term.type("/strategy")

    project_id = root.project_id
    project_settings.change_setting(
        project_id, "strategy", "hybrid", yes=lambda _q: True
    )
    assert project_settings.strategy_for(project_id) == "hybrid"
    assert project_settings.strategy_for(None) == get_settings().strategy
    with pytest.raises(project_settings.SettingsError, match="can be auto, tree, hybrid, senior"):
        project_settings.read_value("strategy", "cheap", [])


def test_the_same_words_go_on_in_the_way_that_was_begun(
    repo: Path, agents: Path, production_db: Session  # noqa: F811
) -> None:
    term = Terminal(production_db, repo)
    term.type("/strategy senior")
    term.type("/plan Add a function that doubles a number to calc.py")
    term.type("/strategy tree")
    out = term.type("/plan Add a function that doubles a number to calc.py")
    assert "already in progress" in out
    assert production_db.query(Task).filter_by(role_required="objective").count() == 1
    kept = production_db.query(TaskCheckpoint).filter_by(checkpoint_type=CHOSEN).all()
    assert [row.payload_json["strategy"] for row in kept] == ["senior"], "nothing was switched"


# -- it learns from what it has measured itself --------------------------------------------------


def test_finished_requests_count_with_their_cost_and_whether_they_were_taken(
    production_db: Session, tmp_path: Path
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.database.models import (
        Agent,
        IntegrationApprovalHistory,
        Project,
        Provider,
        ProviderTurn,
        Workspace,
    )
    from app.database.models import Session as SessionRow

    db = production_db
    began = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
    db.add(Agent(id="a", logical_role="maker", display_name="Maker"))
    db.add(Project(id="p", name="p", root_path=str(tmp_path)))
    db.add(Provider(id="codex", provider_type="codex", display_name="Codex",
                    health_status="HEALTHY", authentication_status="AUTHENTICATED"))  # fmt: skip
    db.flush()

    def request(key: str, status: str, change: str | None, *, silent: bool = False) -> None:
        db.add(Task(id=key, project_id="p", name="[senior_task] Objective", description="secret",
                    role_required="objective", status=status, created_at=began))  # fmt: skip
        db.flush()
        step = f"{key}-step"
        db.add(Task(id=step, project_id="p", parent_task_id=key, name="Make It",
                    description="secret", role_required="maker", status=status))  # fmt: skip
        db.flush()
        chosen = choose(Profile(work=Work.DATA), "auto", [], [])
        db.add(TaskCheckpoint(task_id=key, checkpoint_type=CHOSEN,
                              payload_json=chosen.model_dump(mode="json")))  # fmt: skip
        db.add(SessionRow(id=f"{key}-s", agent_id="a", provider_id="codex", project_id="p",
                          task_id=step, status="closed"))  # fmt: skip
        db.flush()
        tokens = {"input_tokens": 10_000, "cached_input_tokens": 0, "output_tokens": 1_000,
                  "total_tokens": 11_000}  # fmt: skip
        db.add(ProviderTurn(session_id=f"{key}-s", status="completed", started_at=began,
                            completed_at=began + timedelta(minutes=3),
                            usage_json={} if silent else {"tokens": tokens}))  # fmt: skip
        if change is not None:
            db.add(Workspace(id=f"{key}-w", project_id="p", task_id=step, branch_name=key,
                             worktree_path=str(tmp_path / key), status="ACTIVE"))  # fmt: skip
            db.flush()
            db.add(IntegrationProposal(
                project_id="p", task_id=step, workspace_id=f"{key}-w", source_branch=key,
                target_branch="main", base_commit="a", head_commit="b", diff_text="", diff_hash="h",
                status=change))  # fmt: skip

    request("taken", "COMPLETED", "MERGED")
    request("by-hand", "COMPLETED", "CANCELLED")
    db.flush()
    made = db.query(IntegrationProposal).filter_by(task_id="by-hand-step").one()
    db.add(IntegrationApprovalHistory(proposal_id=made.id, proposal_version=1, diff_hash="h",
                                      action="found_in_target", actor_type="system"))  # fmt: skip
    request("dropped", "CANCELLED", "REJECTED")
    request("never", "CANCELLED", None)
    request("silent", "COMPLETED", "MERGED", silent=True)
    request("open", "PLANNED", "READY_FOR_REVIEW")
    db.commit()
    found = own_runs(db)
    assert sorted((run.units, run.quality, run.minutes) for run in found) == [
        (15_000, 0.0, 3.0), (15_000, 1.0, 3.0), (15_000, 1.0, 3.0),
    ]  # fmt: skip
    assert all(run.measured_here and run.work is Work.DATA for run in found)
    assert "secret" not in repr(found), "only numbers, never a word of a request"
    before, after = (forecast(Work.DATA, Strategy.SENIOR, own).units for own in ([], found))
    assert abs(after - 15_000) < abs(before - 15_000)


# -- the hybrid way ------------------------------------------------------------------------------


@pytest.mark.usefixtures("dictates")
def test_in_the_hybrid_way_free_models_get_only_what_stands_apart(
    texts: Path, writers: Writers, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    plan = {
        "parts": [
            {"title": "Core", "files": ["tool.py"], "after": [],
             "job": "Write a script that prints the title of the post."},
            {"title": "Text", "files": ["posts/new.md"], "after": ["Core"],
             "job": "Write the post for the launch, friendly."},
        ],
        "checks": [], "questions": [], "programs": [], "later": [],
    }  # fmt: skip
    writers.texts = {"posts/new.md": ["It is free."], "tool.py": ["print('never asked for')"]}
    core = form(("tool.py", "", "print('by the senior')\n"))
    lead = Dictating(f"I plan it.\n\nTREE:\n{json.dumps(plan)}", core, core)
    out = alone_with(
        monkeypatch, texts, production_db, lead,
        "Write a post for the launch and a script tool.py that prints its title", "hybrid",
    )  # fmt: skip
    assert production_db.query(IntegrationProposal).count() == 1, out
    change = the_change(production_db)
    assert "+It is free." in change.diff_text, out
    assert "by the senior" in change.diff_text and "never asked for" not in change.diff_text
    assert "is the core, so the senior writes it" in lead.prompts[1]


# -- sessions without tools ----------------------------------------------------------------------


@pytest.mark.usefixtures("dictates")
def test_a_senior_without_tools_sees_all_that_belongs_to_the_change(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Its folder is not open to it, so what is not in the message is not there for it."""
    (repo / "src/report.py").write_text("from calc import add\n\nTOTAL = add(1, 2)\n")
    (repo / "src/a_long.py").write_text("# the first long one\n" * 1_800)
    (repo / "src/long.py").write_text("# nothing to do with it\n" * 1_500)
    (repo / ".env").write_text("KEY=very-secret-value\n")
    (repo / "src/picture.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(200))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "more")
    lead = Dictating(form(("src/calc.py", "", FIXED)))
    alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    asked = lead.prompts[0]
    assert lead.configs[0]["text_only"] is True
    assert "--- src/calc.py ---" in asked and "--- src/report.py ---" in asked, "who uses it"
    assert "nothing to do with it" not in asked and "src/long.py" in asked, "named, not shown"
    assert "very-secret-value" not in asked and ".env" not in asked and "picture.png" not in asked
    assert "Read the relevant files" not in asked


@pytest.mark.usefixtures("dictates")
def test_what_it_misses_it_gets_when_it_asks(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    (repo / "src/long.py").write_text("# the rule stands here\n" + "# filler\n" * 4_000)
    (repo / "src/a_long.py").write_text("# the first long one\n" * 1_000)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "more")
    asks = json.dumps({"edits": [], "still_wrong": ["I need src/long.py first."],
                       "said": "", "security": "none"})  # fmt: skip
    lead = Dictating(asks, form(("src/calc.py", "", FIXED)))
    alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    assert len(lead.prompts) == 2
    assert "the rule stands here" not in lead.prompts[0]
    assert "the rule stands here" in lead.prompts[1] and "NOT SHOWN" not in lead.prompts[1]
    assert the_change(production_db).diff_text


@pytest.mark.usefixtures("dictates")
def test_a_reviewer_gets_the_files_as_they_are_after_the_change(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The change is not merged yet, so its folder would show the old ones."""
    changed = form(("src/calc.py", "", FIXED), security="ACCESS, it decides who may read")
    lead = Dictating(changed, "FINDING: none\nSECURITY: none")
    alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    term = Terminal(production_db, repo)
    monkeypatch.setattr(term.shell, "_installed", lambda agent: agent == "codex")
    monkeypatch.setattr(term.shell, "_look_at_quota", lambda: None)
    review = production_db.query(Task).filter_by(role_required="security_reviewer").one()
    term.type(f"/run codex {review.id[:8]}")
    asked = lead.prompts[-1]
    assert "Review this change" in asked and f"--- src/calc.py ---\n{FIXED}" in asked
    assert lead.configs[-1]["text_only"] is True and lead.configs[-1]["effort"] == "high"
    assert lead.forms[-1] is None, "a review holds no edits"
    assert "Answer with your findings" in asked


def test_a_plain_review_keeps_its_tools(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """There is no change before it, so it has to open the files that it is about."""
    lead = Dictating("FINDING: none\nSECURITY: none")
    alone_with(monkeypatch, repo, production_db, lead, "Review src/calc.py")
    assert lead.configs[0]["text_only"] is False
    assert "All of them are new" not in lead.prompts[0]


@pytest.mark.usefixtures("dictates")
def test_a_reviewer_sees_what_the_change_relies_on(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    (repo / "src/rights.py").write_text("def may(user):\n    return user.owner\n")
    calc = "from rights import may\n\n" + (repo / "src/calc.py").read_text()
    (repo / "src/calc.py").write_text(calc)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "rights")
    (repo / "src/login.py").write_text("def user():\n    return None\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "login")
    changed = form(("src/calc.py", "", f"from rights import may\n\n{EDITS_REQUEST!r}\n{FIXED}"),
                   ("src/views.py", "", "from login import user\n\nprint(user())\n"),
                   security="ACCESS, it decides who may read")  # fmt: skip
    lead = Dictating(changed, "FINDING: none\nSECURITY: none")
    alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    term = Terminal(production_db, repo)
    monkeypatch.setattr(term.shell, "_installed", lambda agent: agent == "codex")
    monkeypatch.setattr(term.shell, "_look_at_quota", lambda: None)
    review = production_db.query(Task).filter_by(role_required="security_reviewer").one()
    term.type(f"/run codex {review.id[:8]}")
    assert "--- src/rights.py (not changed) ---" in lead.prompts[-1]
    assert "--- src/login.py (not changed) ---" in lead.prompts[-1], "a new file imports it"
    assert lead.forms[-1] is None, "words in a changed file do not choose the form of a review"


@pytest.mark.usefixtures("dictates")
def test_what_the_person_does_not_want_used_is_not_pushed(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Codex could open them before. Now AgentOS puts the message together itself."""
    (repo / "src/orders.csv").write_text("name,sum\nMeier,4711\n")
    (repo / "db").mkdir()
    (repo / "db/customers_dump.sql").write_text("INSERT INTO c VALUES ('Meier', 'secret-street');")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "data")
    lead = Dictating(form(("src/calc.py", "", FIXED)))
    wish = f"{FEATURE}. Do not use src/orders.csv."
    alone_with(monkeypatch, repo, production_db, lead, wish, scope="src/")
    asked = lead.prompts[0]
    assert "4711" not in asked and "secret-street" not in asked
    assert asked.count("orders.csv") == wish.count("orders.csv"), "nor is it offered"


@pytest.mark.usefixtures("dictates")
def test_a_project_that_does_not_fit_keeps_the_tools_and_a_short_message(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    for number in range(60):
        (repo / f"src/part{number}.py").write_text(f"# unrelated {number}\n" * 200)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "many")
    lead = Dictating(form(("src/calc.py", "", FIXED)))
    alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    assert lead.configs[0]["text_only"] is False
    assert "--- src/calc.py ---" in lead.prompts[0] and "# unrelated" not in lead.prompts[0]


@pytest.mark.usefixtures("dictates")
def test_a_file_that_could_never_be_shown_keeps_the_tools(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Else it would be promised to whoever asks, and could not be given."""
    (repo / "src/huge.py").write_text("# far too long for one message\n" * 3_000)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "huge")
    lead = Dictating(form(("src/calc.py", "", FIXED)))
    alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    assert lead.configs[0]["text_only"] is False


@pytest.mark.usefixtures("dictates")
def test_it_gets_a_file_that_it_may_not_change_if_it_asks(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    (repo / "other").mkdir()
    (repo / "other/rules.txt").write_text("Round half up.\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "rules")
    asks = json.dumps({"edits": [], "still_wrong": ["I need other/rules.txt."], "said": "",
                       "security": "none"})  # fmt: skip
    lead = Dictating(asks, form(("src/calc.py", "", FIXED)))
    alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    assert "other/rules.txt" in lead.prompts[0] and "Round half up" not in lead.prompts[0]
    assert "Round half up" in lead.prompts[1]


def failed(db: Session, wish: str) -> None:
    """The first step of the newest request has failed."""
    root = (
        db.query(Task).filter_by(role_required="objective", description=wish)
        .order_by(Task.created_at.desc()).first()
    )  # fmt: skip
    step = db.query(Task).filter_by(parent_task_id=root.id).order_by(Task.created_at).first()
    step.status, step.error_message = "FAILED", "It did not work."
    db.commit()


@pytest.mark.parametrize(
    ("fixed", "first_steps", "then", "steps"),
    [
        ("tree", "feature_development", None, "feature_development"),
        ("senior", "senior_change", None, "senior_change"),
        ("senior", "senior_change", "tree", "feature_development"),
        (None, "senior_change", None, "senior_change"),
    ],
)
def test_planning_anew_keeps_what_the_person_had_fixed(
    fixed: str | None, first_steps: str, then: str | None, steps: str,
    repo: Path, agents: Path, production_db: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr(get_settings(), "strategy", "auto")
    wish = "Add a function that doubles a number to calc.py"
    first = Terminal(production_db, repo)
    if fixed:
        first.type(f"/strategy {fixed}")
    first.type(f"/plan {wish}")
    failed(production_db, wish)
    # In a new window, which knows nothing of the other one but the database.
    second = Terminal(production_db, repo)
    if then:
        second.type(f"/strategy {then}")
    out = second.type("/replan")
    roots = (
        production_db.query(Task).filter_by(role_required="objective")
        .order_by(Task.created_at).all()
    )  # fmt: skip
    assert len(roots) == 2, out
    kept = [choice_of(production_db, root) for root in roots]
    assert [item.asked_for for item in kept] == [fixed or "auto", then or fixed or "auto"]
    ways = [root.name.partition("]")[0].removeprefix("[") for root in roots]
    assert ways == [first_steps, steps]


def test_a_baseline_stays_one_when_it_is_planned_anew(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    from app.observability.performance import SENIOR_ONLY, is_senior_only

    monkeypatch.setattr(get_settings(), "strategy", "auto")
    wish = "Add a function that doubles a number to calc.py"
    term = Terminal(production_db, repo)
    term.type(f"/plan --workflow feature_development {wish}")
    root = production_db.query(Task).filter_by(role_required="objective").one()
    production_db.add(TaskCheckpoint(task_id=root.id, checkpoint_type=SENIOR_ONLY))
    failed(production_db, wish)
    term.type("/replan")
    roots = production_db.query(Task).filter_by(role_required="objective").all()
    assert len(roots) == 2 and all(is_senior_only(production_db, item) for item in roots)
    assert [choice_of(production_db, item) for item in roots] == [None, None]


def test_steps_that_the_person_has_named_stay_as_they_are(
    repo: Path, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(get_settings(), "strategy", "auto")
    term = Terminal(production_db, repo)
    out = term.type("/plan --workflow feature_development Add a function to calc.py")
    assert "Way of working" not in out
    root = production_db.query(Task).filter_by(role_required="objective").one()
    assert choice_of(production_db, root) is None
    assert production_db.query(Task).filter_by(parent_task_id=root.id).count() > 3


@pytest.mark.usefixtures("dictates")
def test_a_page_of_the_program_is_not_held_back_for_its_name(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    (repo / "src/customers.py").write_text("def customers():\n    return []\n")
    (repo / "src/invoice.html").write_text("<p>Due: </p>\n")
    (repo / "src/customers.csv").write_text("Meier,4711\n")
    (repo / "src/salaries.md").write_text("Lee earns 5822\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "pages")
    lead = Dictating(form(("src/calc.py", "", FIXED)))
    out = alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    asked = lead.prompts[0]
    assert "--- src/customers.py ---" in asked and "--- src/invoice.html ---" in asked
    assert "4711" not in asked and "5822" not in asked
    assert "does not get src/customers.csv, src/salaries.md" in out, "and it is said"


@pytest.mark.usefixtures("dictates")
def test_what_is_held_back_stays_so_when_a_change_comes_back(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    (repo / "src/orders.csv").write_text("name,sum\nMeier,4711\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "data")
    empty = json.dumps({"edits": [], "still_wrong": ["I cannot do that."], "said": "",
                        "security": "none"})  # fmt: skip
    lead = Dictating(empty, form(("src/calc.py", "", FIXED)), form(("src/calc.py", "", FIXED)))
    wish = f"{FEATURE}. Do not use `src/orders.csv`."
    alone_with(monkeypatch, repo, production_db, lead, wish, scope="src/")
    assert len(lead.prompts) >= 2 and all("4711" not in text for text in lead.prompts)


@pytest.mark.usefixtures("dictates")
def test_a_repair_that_opens_a_hole_is_reviewed(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """The first answer was harmless and did not fit. The second one was about access."""
    wrong = form(("src/calc.py", "def nowhere():", "def add():"))
    right = form(("src/calc.py", "", FIXED), security="ACCESS, it lets everybody in")
    lead = Dictating(wrong, right)
    alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    assert "- security: Write SECURITY: none" in lead.prompts[1]
    assert production_db.query(Task).filter_by(role_required="security_reviewer").count() == 1


# -- until it is finished ------------------------------------------------------------------------


@pytest.mark.usefixtures("dictates")
@pytest.mark.parametrize(
    "first",
    [
        form(("src/calc.py", "", FIXED), open_=("The helper module is not written yet.",)),
        # In the measured case it stood only in the words, and the half was merged.
        form(("src/calc.py", "", FIXED), finished=False, said="The remaining parts need work."),
    ],
)
def test_a_senior_that_stops_halfway_goes_on(
    first: str, repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    rest = form(("src/helper.py", "", "def twice(a):\n    return 2 * a\n"), said="The helper.")
    lead = Dictating(first, rest)
    out = alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    assert len(lead.prompts) == 2 and "By your own words this is still open" in lead.prompts[1]
    change = the_change(production_db)
    assert "def twice" in change.diff_text and "calc.py" in change.diff_text
    assert "is not finished by its own words" in out and "Still open" not in out


@pytest.mark.usefixtures("dictates")
def test_it_is_not_asked_for_ever_and_what_stays_open_is_said(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    half = form(("src/calc.py", "", FIXED), open_=("I need the logo of the company.",))
    nothing = form(open_=("I need the logo of the company.",), finished=False)
    lead = Dictating(half, nothing)
    out = alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    assert len(lead.prompts) == 2, "nothing came of it, so it is not asked again"
    assert "I need the logo of the company." in out
    assert "def sub" in the_change(production_db).diff_text, "the first part is kept"


@pytest.mark.usefixtures("dictates")
def test_that_no_tests_were_run_is_no_open_work(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    lead = Dictating(form(("src/calc.py", "", FIXED), open_=("The tests were not run here.",)))
    alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    assert len(lead.prompts) == 1


@pytest.mark.usefixtures("dictates")
def test_it_knows_that_it_may_edit_what_it_sees(
    repo: Path, agents: Path, production_db: Session, keychain: dict,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """ "The files are provided as reference only", it said, and wrote nothing."""
    empty = form(open_=("No file contents are available to edit.",), finished=False)
    lead = Dictating(empty, form(("src/calc.py", "", FIXED)))
    alone_with(monkeypatch, repo, production_db, lead, FEATURE, scope="src/")
    assert "The files as they are now. You can edit those that you may change" in lead.prompts[0]
    assert "Whole in this conversation already: src/calc.py" in lead.prompts[1]
    assert lead.configs[0]["effort"] == "high", "as hard as Codex alone"
    assert "Do the whole of what the request asks for" in lead.prompts[0]
    assert "smallest correct change" not in lead.prompts[0]


# -- a failed test is never kept back --------------------------------------------------------------


@pytest.mark.parametrize("repaired", [True, False])
def test_a_failed_test_is_repaired_once_and_then_always_said(
    repaired: bool, tmp_path: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mistake in one line was merged, although a test had found it, and nobody had said so."""
    import asyncio
    from types import SimpleNamespace

    from app.database.models import Project, Task
    from app.services import coding_run_service as runs
    from app.services.open_points import open_points
    from app.services.outcomes import Tried

    (tmp_path / "a.py").write_text("x = 1\n")
    failed = Tried(checks=True, problems=[
        "pytest failed:\nE   TypeError: bad operand type for unary -: 'str'\n"
        "FAILED tests/test_api.py::test_list - TypeError: bad operand"])  # fmt: skip
    results = iter([failed, Tried(checks=True, facts=["passed"], passed=True, fine=True)]
                   if repaired else [failed] * 9)  # fmt: skip
    told: list[str] = []
    service = runs.CodingRunService(production_db, workforce=None, guard=None,
                                    confirm=lambda _q: True)  # fmt: skip
    service.on_notice, service.human_actor, service._agent = told.append, "me", "codex"
    versions = iter(range(99))
    monkeypatch.setattr(runs, "version_of", lambda _root: next(versions))
    monkeypatch.setattr(runs, "tests_in", lambda *_a: True)
    monkeypatch.setattr(runs, "tree_of", lambda *_a: None)
    monkeypatch.setattr(runs, "contract_of", lambda _t: SimpleNamespace(about_code=True))
    monkeypatch.setattr(runs, "changed_since_commit", lambda *_a: ["a.py"])
    monkeypatch.setattr(service, "_let_tests_find_src", lambda *_a: False)
    monkeypatch.setattr(service, "_try_checks", lambda *_a: next(results))
    monkeypatch.setattr(service, "_has_cost_enough", lambda _t: True)
    asked: list[object] = []

    async def once_more(*about: object) -> object:
        asked.append(about)
        return SimpleNamespace(output="done", status="completed", stop_reason=None)

    monkeypatch.setattr(service, "_one_more_try", once_more)
    monkeypatch.setattr(runs, "turn_succeeded", lambda _r: True)
    db = production_db
    db.add(Project(id="p", name="p", root_path=str(tmp_path)))
    db.flush()
    step = Task(id="s", project_id="p", name="Make It", description="x", role_required="maker")
    db.add(step)
    db.commit()
    place = SimpleNamespace(worktree_path=str(tmp_path), file_ownership_json={})
    asyncio.run(service._check_what_the_lead_left(
        None, "t", None, db.get(Project, "p"), step, place, ["a.py"]))  # fmt: skip
    assert len(asked) == 1, "one repair, whatever the request has cost before"
    service._keep_what_is_open(step, None)  # type: ignore[arg-type]
    by, points = open_points(db, "s")
    if repaired:
        assert points == [] and by == "codex"
    else:
        assert by == "AgentOS" and "TypeError: bad operand type" in points[0], points
        assert any("The tests still fail" in text for text in told)


@pytest.mark.parametrize(("work", "way", "calculates"), [
    (Work.DATA, "senior", True), (Work.DATA, "tree", False), (Work.PROGRAM, "senior", False)])
def test_one_senior_works_out_numbers_with_a_program(
    work: Work, way: str, calculates: bool, tmp_path: Path, production_db: Session
) -> None:  # fmt: skip
    """Without tools it did 60 sums in its head, and 14 of 29 checks failed."""
    from app.database.models import Project, Task
    from app.routing.strategy import keep
    from app.services.coding_run_service import CodingRunService

    db = production_db
    db.add(Project(id="p", name="p", root_path=str(tmp_path)))
    db.flush()
    root = Task(id="r", project_id="p", name="[x] Objective", description="x",
                role_required="objective")  # fmt: skip
    db.add(root)
    db.flush()
    step = Task(id="s", project_id="p", parent_task_id="r", name="Make It", description="x",
                role_required="maker")  # fmt: skip
    db.add(step)
    db.flush()
    keep(db, root, choose(Profile(work=work), way, FREE, []))
    db.commit()
    service = CodingRunService(db, workforce=None, guard=None, confirm=lambda _q: False)
    service._by_patch = True
    assert service._has_to_calculate(step) is calculates
    service._only_reviews = True
    assert not service._has_to_calculate(step)


def test_what_a_test_said_is_told_in_one_line() -> None:
    from app.services.coding_run_service import _first_failure, _said_by_tests
    from app.services.outcomes import failures_in_short

    output = """
=================================== FAILURES ===================================
__________________________________ test_list ___________________________________

    def test_list():
>       assert total(["2026-01-02"]) == 1
E       TypeError: bad operand type for unary -: 'str'

tests/test_api.py:7: TypeError
=========================== short test summary info ============================
FAILED tests/test_api.py::test_list - TypeError: bad operand type for unary -
1 failed in 0.12s
"""
    short = failures_in_short(output)
    said = _said_by_tests([f"pytest -q failed:\n{short}"])
    assert "test_list" in said and "TypeError: bad operand" in said, said
    slower = failures_in_short(output.replace("0.12s", "0.31s"))
    assert _first_failure(short) == _first_failure(slower) != "", "only the time is different"


@pytest.mark.parametrize("then", ["nobody ran them", "no end", "same version"])
def test_a_failure_stays_until_a_run_has_passed(then: str, production_db: Session) -> None:
    from app.services import coding_run_service as runs
    from app.services.outcomes import Tried

    service = runs.CodingRunService(production_db, workforce=None, guard=None,
                                    confirm=lambda _q: True)  # fmt: skip
    service._note_tests(Tried(checks=True, problems=["pytest failed:\ntest_x\nE   Wrong: 3"]))
    if then == "nobody ran them":
        service._note_tests(Tried(allowed=False, checks=True))
        service._note_tests(None)
    elif then == "no end":
        service._note_tests(Tried(checks=True, facts=["did not get to an end"]))
    [point] = service._fails
    assert "test_x: Wrong: 3" in point
    assert (point.count("Nobody has seen them pass since") == 1) is (then != "same version")
    # As with "npm test": ``passed`` is only said of pytest.
    service._note_tests(Tried(checks=True, facts=["npm test: passed"], fine=True))
    assert service._fails == []
