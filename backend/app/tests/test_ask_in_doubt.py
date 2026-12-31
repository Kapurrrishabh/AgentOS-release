# ruff: noqa: F811 - fixtures of other test files are used by name
"""In doubt AgentOS asks. It does not stop without a word, and it does not take the risk either.

On 30 December 2026 it had 13 new and harmless tasks, with ``free_first`` switched on. Two of them
were held back for a sentence that sounded like a security hole, and one program was planned as a
text. Where the free model began, it passed every check. The sentences here are other ones.

The first try was rejected in review: the answer "a senior" was only written down, and the words of
a text went to free models all the same. The windows here had no small free model that could have
got them. And new rules for what a text is let requests go out that had stayed here before.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from rich.cells import cell_len
from sqlalchemy.orm import Session

from app.database.models import AuditLog, Project, Task, TaskCheckpoint
from app.inference.free_models import approve_models
from app.inference.registry import InferenceModelRegistry
from app.inference.router import RoutingMode
from app.orchestration import intent
from app.orchestration.intent import ObjectiveKind, classify_objective, harmless
from app.orchestration.subject import is_code_work, may_be_either
from app.routing.evidence import Strategy
from app.routing.strategy import FreeFirst, choice_of, decide
from app.routing.work_type import Work, profile_of
from app.security.display import visible
from app.security.private_work import (
    MAY_GO_OUT,
    left_to_seniors_before,
    note_who_does_it,
    sentences_that_sound_like_it,
    sounds_like_it,
    stays_here,
)
from app.security.project_settings import change_setting
from app.tests.fake_agent import install_fake_agent
from app.tests.test_api_seniors import NAME, clock, senior  # noqa: F401
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_free_models import LLAMA, hosted
from app.tests.test_ladder import ALL, EDIT, ladder  # noqa: F401
from app.tests.test_senior_handover import said
from app.tests.test_workflow_end_to_end import agents, repo  # noqa: F401
from app.tui import shell

WISH = "Guests may bring a friend, so add a function sub to src/calc.py that takes them off again"
HOLE = "Members can see the loans of all the others in src/calc.py by changing the number"
LONG = "\n".join(
    [
        "Our club lends tools, and src/calc.py counts them.", "",
        *(f"- Rule {number}: the number of tools stays as it is on day {number}." for number in
          range(1, 41)), "", WISH + ".", "Everything else stays.",
    ]
)  # fmt: skip


@pytest.fixture(autouse=True)
def nobody_has_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intent, "_HARMLESS", set())


@pytest.fixture
def window(ladder, agents: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    """A window in which AgentOS chooses, with a person who gives these answers by question."""
    log = install_fake_agent(agents, "copilot", [EDIT] * 6)

    def start(  # noqa: ANN202
        *, on: bool = True, data_class: str = "PUBLIC", way: str = "auto", **answers: str | None
    ):
        term, client, _asked = ladder(*[ALL] * 6, picks="stop")
        # A small free model as well. It writes texts and reads, whatever becomes of the ladder.
        registry = InferenceModelRegistry(production_db)
        registry.upsert_model(hosted(model=LLAMA))
        small = registry.get_model(LLAMA, provider_type="groq")
        approve_models(production_db, [small], terms_url="https://example.com", senior=False)
        seen: list[str] = []
        start.answers = answers  # type: ignore[attr-defined]
        usual = shell.choose
        about = {"Who should do it?": "who", "That is page": "page", "What should come": "what"}

        def person(question: str, choices: list, **more: object) -> str | None:
            kind = next((name for words, name in about.items() if words in question), None)
            if kind is None:
                return usual(question, choices, **more)
            seen.append(kind)
            labels.extend(choice.label for choice in choices)
            assert more.get("selected") == 0, "Enter alone takes the first one"
            return start.answers[kind]  # type: ignore[attr-defined]

        monkeypatch.setattr("app.tui.shell.choose", person)
        term.type(f"/strategy {way}")
        term.shell.orchestrator.ensure_project("calc")
        production_db.commit()
        here = production_db.query(Project).one().id
        if on:
            change_setting(here, "free_first", True, yes=lambda _question: True)
        change_setting(here, "data_class", data_class, yes=lambda _question: True)
        return term, client, seen, log

    labels: list[str] = []
    start.labels = labels  # type: ignore[attr-defined]
    return start


def chosen(db: Session) -> Strategy | None:
    found = choice_of(db, last_request(db))
    return found.strategy if found is not None else None


# -- is it harmless? -------------------------------------------------------------------------------


def test_the_free_model_begins_after_the_person_has_said_so(window, production_db: Session) -> None:
    term, client, seen, log = window(who="FREE")
    out = said(term, WISH)
    assert seen == ["who"] and chosen(production_db) is Strategy.LADDER, out
    assert "What made AgentOS careful:" in out and f"> {WISH}" in " ".join(out.split()), out
    said(term, "/run --scope src/,tests/")
    assert len(client.sent) == 1 and not log.exists(), "one free request, and no senior"
    row = production_db.query(AuditLog).filter_by(action="private_work_question").one()
    assert row.result == "FREE" and row.actor_type == "human_cli"


PROGRAM = HOLE
TEXT = f"Write letter.md for our board about the program. {HOLE}"
SHORT_TEXT = f"Write letter.md for our board. {HOLE}"
QUESTION = "Explain src/calc.py to me. Members can see the loans of all the others there."
CHANGE = "I need the following change: the 2fa function sends a wrong list to src/calc.py"


def last_request(db: Session) -> Task:
    rows = db.query(Task).filter_by(role_required="objective", parent_task_id=None)
    return rows.order_by(Task.created_at.desc()).first()


def nothing_went_out(client, db: Session) -> None:  # noqa: ANN001
    assert client.sent == [], json.dumps(client.sent, default=str)[:600]
    root = last_request(db)
    steps = db.query(Task).filter_by(parent_task_id=root.id).all()
    assert steps and all(stays_here(db, step.id) for step in [root, *steps])


@pytest.mark.parametrize("answer", [None, "SENIOR"])
@pytest.mark.parametrize("way", ["auto", "ladder"])
@pytest.mark.parametrize(
    "words",
    [PROGRAM, TEXT, SHORT_TEXT, QUESTION, CHANGE, f"Problem: {HOLE}", f"- Bug: {HOLE}",
     f"Bug in src/calc.py: {HOLE}"],
)  # fmt: skip
def test_without_that_answer_no_free_model_gets_it(
    answer: str | None, way: str, words: str, window, production_db: Session
) -> None:
    """Whatever kind of work it is: the answer holds, and not the way that was planned."""
    term, client, seen, _log = window(who=answer, way=way)
    said(term, words)
    said(term, "/run --scope src/,tests/,letter.md")
    assert seen == ["who"], seen
    nothing_went_out(client, production_db)


LABELLED = (
    "Write letter.md for our board about the program. Problem: members can see the loans of all "
    "the others"
)
# A text with a label. Without the answer nothing else would keep it here.
AGAIN = {
    "a remark": lambda _words: "/replan make it shorter",
    "the same": lambda words: f"/plan --new {words}",
    "one more space": lambda words: words.replace(". ", ".  ", 1),
    "small letters": lambda words: words.lower(),
    "a dot at the end": lambda words: f"{words}.",
    "in two lines": lambda words: words.replace(". ", ".\n", 1),
    "in another request": lambda words: f"Draft note.md for the club. {words.partition('. ')[2]}",
}


def nobody_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.tui.prompt.TerminalPromptDriver.is_interactive", lambda _self: False)


def in_a_new_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(intent, "_HARMLESS", set())


@pytest.mark.parametrize("somebody", [True, False])
@pytest.mark.parametrize("name", AGAIN)
def test_the_answer_holds_when_the_words_come_again(
    name: str, somebody: bool, window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    term, client, seen, _log = window(who="SENIOR")
    said(term, LABELLED)
    here = production_db.query(Project).one().id
    change_setting(here, "free_first", False, yes=lambda _question: True)
    in_a_new_window(monkeypatch)
    if not somebody:
        nobody_is_there(monkeypatch)
    said(term, AGAIN[name](LABELLED))
    said(term, "/run --scope src/,tests/,letter.md,note.md")
    nothing_went_out(client, production_db)
    assert seen == ["who"] * (1 + somebody), "whoever types it again can take it back"


def test_the_words_themselves_are_not_kept_with_the_answer(window, production_db: Session) -> None:
    term, _client, _seen, _log = window(who="SENIOR")
    said(term, LABELLED)
    row = production_db.query(AuditLog).filter_by(action="private_work_question").one()
    assert row.result == "SENIOR" and "loans" not in json.dumps(row.metadata_json)
    assert "/plan" not in str(row.metadata_json) and row.metadata_json["careful"]


def test_the_newest_answer_counts_whatever_window_gave_it(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    term, client, seen, _log = window(who="FREE")
    said(term, WISH)  # The first window: a free model may.
    first = set(intent._HARMLESS)
    in_a_new_window(monkeypatch)
    window.answers["who"] = "SENIOR"
    said(term, f"/plan --new {WISH}")
    monkeypatch.setattr(intent, "_HARMLESS", first)  # The first one again.
    said(term, f"/plan --new {WISH}")
    said(term, "/run --scope src/,tests/")
    assert seen == ["who"] * 3
    nothing_went_out(client, production_db)
    window.answers["who"] = "FREE"
    said(term, f"/plan --new {WISH}")
    said(term, "/run --scope src/,tests/")
    assert seen == ["who"] * 4 and len(client.sent) == 1


PERSONAL = "The sign in the farm shop needs a sum for the tax return. Add sub to src/calc.py"


@pytest.mark.parametrize("next_window", [False, True])
@pytest.mark.parametrize("way", ["auto", "ladder", "tree"])
@pytest.mark.parametrize("data_class", ["INTERNAL", "CONFIDENTIAL"])
def test_free_models_was_no_answer_for_another_class(
    data_class: str, way: str, next_window: bool, window, production_db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """An old "free models" was written down as a new yes, and files of the project went out."""
    db = production_db
    term, client, seen, _log = window(who="FREE")
    said(term, PERSONAL)
    assert seen == ["who"]
    change_setting(db.query(Project).one().id, "data_class", data_class, yes=lambda _q: True)
    if next_window:
        in_a_new_window(monkeypatch)
    monkeypatch.setattr("app.tui.shell._confirm_tui_ask_action", lambda _question: False)
    said(term, f"/strategy {way}")
    said(term, f"/plan --new {PERSONAL}")
    root = last_request(db)
    assert not db.query(TaskCheckpoint).filter_by(task_id=root.id, checkpoint_type=MAY_GO_OUT).all()
    said(term, "/run --scope src/,tests/")
    said(term, f"/run {NAME} --scope src/,tests/")
    assert seen == ["who"] and client.sent == []


@pytest.mark.parametrize("way", ["auto", "tree", "senior"])
def test_free_models_was_no_answer_for_another_way(
    way: str, window, production_db: Session
) -> None:
    db = production_db
    term, _client, seen, _log = window(who="FREE")
    said(term, PERSONAL)
    change_setting(db.query(Project).one().id, "free_first", False, yes=lambda _q: True)
    said(term, f"/strategy {way}")
    said(term, f"/plan --new {PERSONAL}")
    rows = db.query(TaskCheckpoint).filter_by(
        task_id=last_request(db).id, checkpoint_type=MAY_GO_OUT
    )
    assert seen == ["who"] and rows.count() == 0


def test_a_sentence_can_be_taken_back_too(window, production_db: Session) -> None:
    """Else each request that has it would bring the question for ever."""
    here = window()[0].shell.project.id
    line = "Only staff can edit the prices."
    note_who_does_it(production_db, here, f"Add sub to calc.py. {line}", "SENIOR")
    assert left_to_seniors_before(production_db, here, f"Add mul to calc.py. {line}")
    assert left_to_seniors_before(production_db, here, f"Add mul to calc.py. Bug: {line}")
    assert left_to_seniors_before(production_db, here, "only sta\u200bff can  edit the PRICES")
    note_who_does_it(production_db, here, f"Add mul to calc.py. {line}", "FREE")
    assert not left_to_seniors_before(production_db, here, f"Add div to calc.py. {line}")
    assert left_to_seniors_before(production_db, here, f"Add sub to calc.py. {line}"), (
        "about these very words the last answer was a senior"
    )


def test_at_the_same_time_a_senior_counts_more(window, production_db: Session) -> None:
    here = window()[0].shell.project.id
    for answer in ("SENIOR", "FREE"):
        note_who_does_it(production_db, here, WISH, answer)
    assert not left_to_seniors_before(production_db, here, WISH)
    rows = production_db.query(AuditLog).filter_by(action="private_work_question")
    for row in rows:
        row.created_at = datetime(2026, 12, 30, tzinfo=UTC)
    production_db.commit()
    assert left_to_seniors_before(production_db, here, WISH)


@pytest.mark.parametrize("way", ["auto", "ladder"])
@pytest.mark.parametrize("words", [LABELLED, f"Problem: {HOLE}", WISH])
@pytest.mark.parametrize("why", ["too long", "too many lines", "no terminal"])
def test_what_could_not_be_asked_stays_here(
    why: str, words: str, way: str, window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A text went to free models then, because only programs were held back."""
    term, client, seen, _log = window(way=way)
    if why == "too long":
        words += ". " + "Everything else stays as it is. " * 330
    elif why == "too many lines":
        words += "." + "\n- as it is" * 260
    else:
        nobody_is_there(monkeypatch)
    out = said(term, words)
    said(term, "/run --scope src/,tests/,letter.md")
    assert seen == [] and "no free model on the internet gets it" in " ".join(out.split()), out
    nothing_went_out(client, production_db)


def test_an_answer_that_nobody_gave_is_none_later(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    term, _client, seen, _log = window(who="FREE")
    with monkeypatch.context() as alone:
        nobody_is_there(alone)
        said(term, WISH)
    assert production_db.query(AuditLog).filter_by(action="private_work_question").count() == 0
    said(term, f"/plan --new {WISH}")
    assert seen == ["who"] and chosen(production_db) is Strategy.LADDER


@pytest.mark.parametrize("workflow", ["small_task", "general_task"])
def test_steps_that_the_person_names_are_asked_about_too(
    workflow: str, window, production_db: Session
) -> None:
    term, client, seen, _log = window(who="SENIOR")
    said(term, f"/plan --workflow {workflow} {LABELLED}")
    said(term, "/run --scope src/,tests/,letter.md")
    assert seen == ["who"]
    nothing_went_out(client, production_db)


def test_the_reason_that_is_named_is_the_answer(window, production_db: Session) -> None:
    term, _client, _seen, _log = window(who="SENIOR")
    told = "You have said that a senior does this"
    assert told in " ".join(said(term, WISH).split()), "also where there is nothing to choose"
    out = " ".join(said(term, LABELLED).split())
    found = choice_of(production_db, last_request(production_db))
    assert found is not None and found.strategy is Strategy.SENIOR
    assert told in found.why[0] and found.why[0] in out


def test_a_baseline_asks_nothing(window, production_db: Session) -> None:
    term, client, seen, _log = window(who="FREE")
    term.shell._plan_and_report(WISH, force_new=True, by_reading=False)
    assert seen == [] and client.sent == []


@pytest.mark.parametrize(("way", "yes"), [("auto", False), ("ladder", True)])
def test_no_question_is_promised_that_does_not_come(way: str, yes: bool, window) -> None:
    term, _client, _seen, _log = window(who="SENIOR", way=way)
    said(term, WISH)
    [senior] = [label for label in window.labels if label.startswith("A senior")]
    assert ("after your yes" in senior) is yes


@pytest.mark.parametrize("words", [f"Problem: {HOLE}", f"- Bug: {HOLE}"])
def test_the_ladder_itself_sees_through_a_label(
    words: str, repo: Path, production_db: Session
) -> None:
    """Also where the question is not reached. There a free model does all of the work."""
    db, mode = production_db, RoutingMode.FREE_ONLY
    assert decide(db, words, repo, "ladder", mode, None).strategy is Strategy.SENIOR
    assert decide(db, "Add sub to calc.py", repo, "ladder", mode, None).strategy is Strategy.LADDER
    harmless(words)
    assert decide(db, words, repo, "ladder", mode, None).strategy is Strategy.LADDER


@pytest.mark.parametrize("words", ["Add sub to calc.py", "Write a post about our kite day"])
def test_whatever_the_person_leaves_to_a_senior_is_planned_so(
    words: str, repo: Path, production_db: Session
) -> None:
    found = decide(production_db, words, repo, "auto", RoutingMode.FREE_ONLY, None,
                   free_first=lambda: FreeFirst(who=NAME), for_seniors="You have said so.")
    assert found.strategy is Strategy.SENIOR and found.why == ["You have said so."]


def test_a_label_does_not_hide_the_question(window, production_db: Session) -> None:
    """Behind "Problem:" the words were judged, and nobody was asked."""
    term, client, seen, _log = window(who="FREE")
    said(term, f"Problem: {WISH}")
    assert seen == ["who"] and chosen(production_db) is Strategy.LADDER


def test_nobody_is_asked_where_no_free_model_would_begin(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    term, client, seen, _log = window(on=False)
    said(term, WISH)
    assert seen == [] and client.sent == [], "free_first is off"


@pytest.mark.parametrize("data_class", ["INTERNAL", "CONFIDENTIAL", "SECRET"])
def test_nobody_is_asked_in_a_project_that_is_not_public(
    data_class: str, window, production_db: Session
) -> None:
    term, client, seen, _log = window(data_class=data_class)
    said(term, WISH)
    assert seen == [] and client.sent == []


def test_nobody_is_asked_if_the_free_requests_are_used_up(
    window, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    term, client, seen, _log = window()
    monkeypatch.setattr("app.tui.shell.first_in_line", lambda *_a, **_k: (None, "Nobody is left."))
    said(term, WISH)
    assert seen == [] and client.sent == []


def test_an_ordinary_request_is_not_asked_about(window, production_db: Session) -> None:
    term, _client, seen, _log = window()
    said(term, "Add a function sub that subtracts to src/calc.py")
    assert seen == [] and chosen(production_db) is Strategy.LADDER


# -- a long one ------------------------------------------------------------------------------------


def test_a_long_request_is_shown_to_its_end_before_the_question(
    window, production_db: Session
) -> None:
    term, client, seen, _log = window(page="MORE", who="FREE")
    assert len(LONG) > 1500
    out = said(term, LONG)
    text = " ".join(out.replace("|", " ").split())
    assert " ".join(LONG.split()) in text, "all of it, in its order"
    assert set(seen[:-1]) == {"page"} and seen[-1] == "who", "the question comes last"
    assert chosen(production_db) is Strategy.LADDER
    said(term, "/run --scope src/,tests/")
    assert len(client.sent) == 1 and "day 40" in str(client.sent[0])


@pytest.mark.parametrize("answer", [None, "SENIOR"])
@pytest.mark.parametrize("kind", ["program", "text"])
def test_who_does_not_read_on_leaves_it_to_a_senior(
    answer: str | None, kind: str, window, production_db: Session
) -> None:
    term, client, seen, _log = window(page=answer)
    said(term, LONG if kind == "program" else f"{LABELLED}.\n{LONG}")
    said(term, "/run --scope src/,tests/,letter.md")
    assert seen == ["page"]
    nothing_went_out(client, production_db)


@pytest.mark.parametrize("size", [(80, 24), (200, 60), (40, 10)])
def test_no_page_leaves_anything_out(size: tuple[int, int], window) -> None:
    term, _client, _seen, _log = window()
    term.shell.console.size = size
    in_pages = term.shell._in_pages
    word, wide = "x" * 730, "\u6f22" * 130
    words = f"first\n\n   indented\n{word}\n{'one two  three ' * 40}\n{wide}\nlast"
    pages = in_pages(words)
    rows = [row for page in pages for row in page]
    assert "".join(rows) == words.replace("\n", "")
    assert max(map(cell_len, rows)) + 4 < size[0], "no row is broken in two by the terminal"
    assert max(map(len, pages)) <= max(6, size[1] - 8), "the top stands there with the question"
    assert in_pages("a\n" * 4999) == [] and in_pages("a" * 10_001) == []


def test_what_shows_as_nothing_is_shown_as_a_code() -> None:
    for sign in "\u180b\u180c\u180d\u180e\u180f\U0001d159\u200b\ufeff":
        assert visible(f"a{sign}b") != f"a{sign}b", hex(ord(sign))


def test_the_sentence_is_named_also_across_two_lines() -> None:
    words = "The till counts tools.\n\nWe are open late. Guests may\nbring a friend.\n- It rains."
    assert sentences_that_sound_like_it(words) == ["Guests may bring a friend."]
    assert sentences_that_sound_like_it("The till counts tools.") == []


def test_what_was_kept_back_before_is_still_judged() -> None:
    """The rule itself is as strict as it was. Only the person can say more."""
    for request in (HOLE, f"Problem: {HOLE}", "Add 2fa to the page", WISH):
        assert sounds_like_it(request)
    harmless(WISH)
    assert sounds_like_it(f"{WISH}. {HOLE}")


# -- a text, or the program? ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "words",
    [
        "The program prints `make 3 lists` today. Let it say how many commands there were.",
        "The answer `need 4, free 2` has to name the lists as well, in the same command.",
        "It cut off, and nobody saw that the letter was gone. Repair the command.",
        "Read plan.json before the menu command runs in this program.",
    ],
)
def test_what_only_looks_like_an_order_is_none(words: str) -> None:
    assert is_code_work(words, None), words


@pytest.mark.parametrize(
    "words",
    [
        "Write a post about our new app",
        "I need the following: a flyer, a menu and a poster for our app",
        "I need the following for our app:\n1. A flyer\n2. A poster",
        "Make two things: a newsletter and an invitation about the new program",
        "Make a YouTube short about our app", "Create an Instagram short about our app",
        "Make a price-list for our app", "Create an A4-flyer for our app",
        "Write a mini-story about our app", "Create a launch-video for our app",
        "Design (for Sunday) a poster about our app", "Plan.\nThen write a post about our app",
        "Make index.html, post.md and helpers.csv for our kite day from facts.md.",
        "Cut the video to 30 seconds for the app launch",
        "Cut off the first ten seconds of the video about our app",
    ],
)  # fmt: skip
def test_a_text_about_a_program_is_still_a_text(words: str) -> None:
    assert not is_code_work(words, None), words


@pytest.mark.parametrize("opening", [
    "I need the following change: {}", "Make this right: {}", "Plan this repair: {}",
    "We need a fix here: {}", "Design it like this: {}", "I need two changes: {}",
])  # fmt: skip
@pytest.mark.parametrize("change", [
    "the 2fa function sends a wrong list", "send the one-time code to members by email",
    "members can see others in the list", "the sso button opens a wrong menu",
])  # fmt: skip
def test_a_change_of_the_program_never_becomes_a_text(
    opening: str, change: str, window, production_db: Session, repo: Path
) -> None:
    """Without ``free_first``, and nobody is asked. As a text it went to fifteen free models."""
    words = opening.format(change)
    assert is_code_work(words, repo)


def test_such_a_change_stays_here_without_a_question(window, production_db: Session) -> None:
    term, client, seen, _log = window(on=False)
    said(term, "I need the following change: the 2fa function sends a wrong list to src/calc.py")
    said(term, "/run --scope src/,tests/")
    assert seen == [] and client.sent == []


@pytest.mark.parametrize(
    ("words", "kind"),
    [
        ("Add unit-tests for src/calc.py", ObjectiveKind.TESTS),
        ("Write end-to-end-tests for the parser", ObjectiveKind.TESTS),
        ("Add three end-to-end tests", ObjectiveKind.TESTS),
        ("Create API-docs for the module", ObjectiveKind.DOCS),
        ('Replace "." with "," in the numbers that calc.py prints', ObjectiveKind.REFACTOR),
        ("Prepare the 1.2 release", ObjectiveKind.RELEASE),
        ("Add tests ------------------------ for calc.py", ObjectiveKind.TESTS),
    ],
)
def test_the_kind_of_a_request_is_what_it_was(words: str, kind: ObjectiveKind) -> None:
    assert classify_objective(words).kind is kind


EITHER = "I need a list of the open orders from the program, with a command for it"


@pytest.mark.parametrize(("answer", "work"), [("PROGRAM", Work.CHANGE), ("TEXT", Work.TEXTS)])
def test_the_person_says_what_should_come_out_of_it(
    answer: str, work: Work, window, repo: Path, production_db: Session
) -> None:
    assert may_be_either(EITHER, repo)
    term, _client, seen, _log = window(what=answer)
    said(term, EITHER)
    root = production_db.query(Task).filter_by(role_required="objective").one()
    found = choice_of(production_db, root)
    assert seen == ["what"] and found is not None and found.work is work
    if answer == "PROGRAM":
        assert found.strategy is Strategy.LADDER


def test_where_no_rule_can_tell_the_person_is_asked(repo: Path) -> None:
    words = "The command has to need less time than the posts. The function in it is too slow."
    assert not is_code_work(words, None) and may_be_either(words, repo)


def test_a_clear_request_is_not_asked_about(repo: Path, tmp_path: Path) -> None:
    assert not may_be_either("Write a list of the commands of this program", repo), "a text"
    assert not may_be_either("Add a command that prints the orders", repo), "the program"
    assert not may_be_either("I need a poster for our kite day", repo)
    assert not may_be_either(EITHER, tmp_path), "no program is there"
    assert profile_of(EITHER, repo, "feature_development").work is Work.CHANGE


# -- a line of dashes ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "verb", ["need", "make", "add", "break", "cover", "write", "replace", "prepare", "cut", "ship"]
)
@pytest.mark.parametrize("line", [
    "-" * 300, "- " * 200, "a.b." * 100, "|---" * 60, "= " * 200, "." * 300, ". " * 200, "'" * 300,
    "x ------ " * 40, "a-----b.....c" * 40, "a.b.c.d.e.f.g.h.i.j.k " * 20,
    "----".join("abcdefg"), "---".join("abcdefghij"), "-----".join("abcdef"),
    "....".join("abcdefghij"), "--".join("abcdefghijkl"), " -- ".join("abcdefghijkl"),
    " - - ".join("abcdefghij"), "''".join("abcdefghijkl"), " '...' ".join("abcdefghijkl"),
])  # fmt: skip
def test_a_long_line_does_not_stop_the_window(verb: str, line: str, repo: Path) -> None:
    """Twenty dashes behind "need" took two seconds, thirty more than a minute."""
    words, begun = f"This is what I {verb}\n{line}\nand then the rest", time.monotonic()
    for text in (words, f"{verb} {line}"):
        classify_objective(text)
        is_code_work(text, repo)
        may_be_either(text, repo)
    assert time.monotonic() - begun < 2
