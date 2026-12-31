"""The rules about the kind of a request find what they found before, and end for every text.

Until 0.3.3 a line of thirty dashes behind "make" kept the window busy for minutes. Three repairs
that changed the text before the rules saw it, or the rules by feeling, each let a request about
access go out as "a text". So the old rules stand here word for word, and both have to agree.
"""

from __future__ import annotations

import itertools
import random
import re
import time

import pytest

from app.orchestration import intent, subject

# -- as they were in 0.3.3. Never change them ------------------------------------------------------

_RESHAPE = re.compile(
    r"^\W*(?:rename|split|move|simplify|extract|reorgani[sz]e|convert|deduplicate|inline|tidy|"
    r"separate|combine|unify|moderni[sz]e|modulari[sz]e|port|migrate|(?:the )?migration|"
    r"break\w* (?:up|down|apart)|break\w*(?:\W+[\w.]+){1,6}\W+(?:into|up|apart)|"
    r"replace(?:\W+[\w.]+){1,5}\W+(?:with|by)|"
    r"pull(?:\W+[\w.]+){1,6}\W+(?:out|into)|(?:turn|merge|join|fold)(?:\W+[\w.]+){1,5}\W+into|"
    r"get rid of|"
    r"clean|remove (?:dead|unused|duplicate)|add type (?:hints|annotations)|"
    r"make(?:\W+[\w.]+){1,6}\W+(?:testable|readable|reusable|maintainable|modular|simpler))\b",
    re.I,
)
_GAP = r"(?:\W+(?!with\b|and\b|including\b|plus\b|for\b|to\b|that\b)[\w'-]+){0,3}\W+"
_WRITE = r"\b(?:add|create|draft|expand|extend|generate|improve|increase|update|write)"
_TESTS = re.compile(rf"{_WRITE}{_GAP}(?:tests?|coverage)\b|\btest coverage\b", re.I)
_DOCS = re.compile(
    rf"{_WRITE}{_GAP}(?:docs?|documentation|readme|docstrings?|guide|tutorial|changelog entry)\b"
    r"|^\W*(?:please\s+)?document\b",
    re.I,
)
_MISSING_TESTS = re.compile(
    r"\bno (?:\w+ )?tests?\b|\bcover\w*(?:\W+[\w.]+){1,5}\W+(?:with|by) (?:\w+ )?tests?\b", re.I
)
_WRITTEN_TEXT = re.compile(
    r"^\W*(?:add|write|update|improve|explain|describe|rewrite|expand|extend|put)\w*\b"
    r"(?:\W+[\w.]+){0,6}\W+(?:instructions?|comments?|readme|docs|documentation|manual|"
    r"docstrings?|guide)\b",
    re.I,
)
_RELEASE = re.compile(
    r"\b(release notes?|changelog|bump(?: the)? version|"
    r"(?:publish|release|tag|ship)\W+(?:the\W+)?(?:version\W+)?v?\d[\w.]*|"
    r"(?:prepare|cut|ship)\W+(?:[\w.]+\W+){0,3}release)\b",
    re.I,
)
_OF_CODE = (
    r"(?:commands?|functions?|class(?:es)?|methods?|modules?|endpoints?|routes?|apis?|buttons?|"
    r"pages?|screens?|fields?|options?|flags?|features?|scripts? that|parsers?|models?|tables? in)"
)
_RESULT = re.compile(
    r"\b(?:write|draft|create|make|prepare|produce|compose|translate|rewrite|rephrase|shorten|"
    r"summari[sz]e|edit|cut|trim|design|plan|generate|give me|need|want|turn)\b"
    r"(?:\W+[\w'’-]+){0,7}?\W+"
    r"(?:posts?|articles?|blogs?|essays?|stor(?:y|ies)|poems?|speech(?:es)?|captions?|newsletters?|"
    r"e-?mails?|letters?|invitations?|scripts? (?:for|about|on)|(?:video|youtube|reel|podcast|"
    r"film|radio|\d+[ -]?(?:second|minute)s?) scripts?|slides?|presentations?|pitch(?:es)?|"
    r"calendars?|itinerar(?:y|ies)|recipes?|cv|resumes?|cover letters?|translations?|videos?|"
    r"clips?|trips?|names|"
    r"reels?|shorts?|subtitles?|podcasts?|posters?|summar(?:y|ies)|headlines?|hooks?|titles?|"
    r"slogans?|taglines?|biograph(?:y|ies)|bios?|quiz(?:zes)?|lesson plans?|meal plans?|"
    r"budgets?|schedules?|ideas|reports?|documents?|templates?|checklists?|agendas?|minutes|guides?|"
    r"handouts?|worksheets?|surveys?|questionnaires?|contracts?|proposals?|flyers?|logos?|banners?|"
    r"menus?|spreadsheets?|excel(?: sheets?| tables?)?|to-?do lists?|lists?|release notes|"
    r"(?:test|exam|quiz|interview) questions?|"
    r"(?:tests?|exams?|exercises?) for (?:my |the |our |a )?(?:students?|class|pupils?|children|"
    r"kids|course))\b(?!\W+" + _OF_CODE + r"\b)",
    re.I,
)
_SITE = re.compile(
    r"\b(?:make|build|create|design|write|need|want)\b(?:\W+[\w'’-]+){0,6}?\W+"
    r"(?:web ?sites?|web ?pages?|landing ?pages?|home ?pages?|one-?pagers?|portfolios?)\b",
    re.I,
)

OLD = {name: globals()[name] for name in (
    "_RESHAPE", "_TESTS", "_DOCS", "_MISSING_TESTS", "_WRITTEN_TEXT", "_RELEASE", "_RESULT", "_SITE"
)}  # fmt: skip
NEW = {name: getattr(subject if name in {"_RESULT", "_SITE"} else intent, name) for name in OLD}
FIRST = {
    "_RESHAPE": ["break", "replace", "pull", "merge", "make"], "_TESTS": ["add"],
    "_DOCS": ["write"],
    "_MISSING_TESTS": ["cover"], "_WRITTEN_TEXT": ["put"], "_RELEASE": ["prepare", "ship"],
    "_RESULT": ["make", "need"], "_SITE": ["build"],
}  # fmt: skip
LAST = {
    "_RESHAPE": ["into", "with", "by", "simpler", "up"], "_TESTS": ["tests"], "_DOCS": ["guide"],
    "_MISSING_TESTS": ["with tests"], "_WRITTEN_TEXT": ["docs"], "_RELEASE": ["release"],
    "_RESULT": ["list", "e-mails"], "_SITE": ["website", "one-pager"],
}  # fmt: skip


def differs(name: str, text: str) -> bool:
    was, now = OLD[name].search(text), NEW[name].search(text)
    return (was is None) != (now is None) or (was is not None and was.start() != now.start())


@pytest.mark.parametrize("name", OLD)
def test_every_short_text_is_judged_as_before(name: str) -> None:
    pieces = [" ", ",", "-", ".", "'", "\u2019", "a", "with", "and"]
    texts = (
        f"{first}{''.join(between)}{last}"
        for length in range(5)
        for between in itertools.product(pieces, repeat=length)
        for first in FIRST[name]
        for last in LAST[name]
    )
    assert [text for text in texts if differs(name, text)][:5] == []


@pytest.mark.parametrize("name", OLD)
def test_longer_texts_are_judged_as_before(name: str) -> None:
    chance = random.Random(name)
    words = ["a", "price", "the", "with", "and", "to", "2fa", "members", "list", "docs", "code",
             "plan.json", "'id'", "'name'", '"b"', "`q`", "1.", "for"]  # fmt: skip
    signs = [" ", " ", " ", "-", ", ", ". ", "' '", "', '", "\n- ", " - ", "...", "--", " (", ": "]
    for _time in range(4000):
        middle = "".join(
            chance.choice(signs) + chance.choice(words) for _word in range(chance.randint(0, 11))
        )
        text = (
            f"{chance.choice(['', 'Please ', 'So. '])}{chance.choice(FIRST[name])}{middle}"
            f"{chance.choice(signs)}{chance.choice(LAST[name])}{chance.choice(['', ' of it'])}"
        )
        assert not differs(name, text), text


@pytest.mark.parametrize("name", OLD)
def test_every_rule_ends(name: str) -> None:
    rows = ["-" * 900, "- " * 400, "." * 900, "a.b." * 200, "|---" * 200, "x ------ " * 90,
            "'" * 900, "---".join("abcdefghij" * 9), "', '".join("abcdefghij" * 9),
            "a'a-" * 200]  # fmt: skip
    begun = time.monotonic()
    for first, row in itertools.product(FIRST[name], rows):
        NEW[name].search(f"{first} {row} and the rest")
        NEW[name].search(f"{first}{row}")
    assert time.monotonic() - begun < 2


@pytest.mark.parametrize("words", [
    "We need 'name', '2fa', 'city', 'phone', 'mail', 'shop', 'role' and 'till' in the list",
    "We need the columns 'id' 'name' 'pw' 'mail' 'role' 'city' in the report of calc.py",
    "Make buttons for 'open', 'close', 'mfa', 'print', 'send', 'back' and 'next' beside the menu",
])  # fmt: skip
def test_a_list_of_quoted_names_orders_no_text(words: str) -> None:
    assert not subject._names_a_result(words)
