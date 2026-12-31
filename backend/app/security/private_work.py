"""Work with access, secrets or personal data does not go to a free model on the internet.

On a free plan, people at the provider may read what is sent. The rule was kept in several places,
and three ways led around it: to name the model, to let it take over, and to be the only one there.
So it is asked here, by the one place that every request to a hosted model passes
(``InferenceWorkerPool.execute_routed``) and before a model at senior level begins.

Words decide, no model: the one that is asked would have to see them. They are a guess. A word that
is missing here lets something out, and one too many costs a question or a senior.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.photo_notes import top_of
from app.database.models import (
    Approval,
    AuditLog,
    Task,
    TaskCheckpoint,
    TaskDependency,
    utc_now,
)
from app.here import as_said_here

NO_PROJECT = "no project"  # What a row of the audit log names if it is about none.
MAY_GO_OUT = "private_work_may_go_out"  # The person has allowed one model for one request.
CORRECTION = "correction"  # The kind of checkpoint with the reason why a change was sent back.
CALLED_HARMLESS = "called_harmless"  # The kind of checkpoint with that answer about a request.
LEFT_TO_SENIORS = "left_to_seniors"  # Its kind for "a senior does it, and no free model".
WHO_DOES_IT = "private_work_question"  # The answer itself, in the audit log.
BY_FREE, BY_SENIOR = "FREE", "SENIOR"
MAY_BE_SENT = "may_be_sent"  # A person let a free model have the files of this project.
SHOW = "show_pictures"  # The kind of approval for pictures and photos.
STAYS = "stays_here"  # Its reason sounds like a security hole, access or personal data.
WHY = "This is about security, access or personal data, so no free model on the internet does it."
SAID_SENIOR = "You have said that a senior does this, and no free model on the internet."
SAID_SENIOR_OF_IT = (
    "You have said that a senior does a sentence of this, so no free model on the internet gets it."
)
NO_SEARCH = as_said_here(
    "This may not leave this Mac or your own accounts, so no web search gets it."
)

# What can stand in front of a sentence: "- ", "3) ", "**Problem:** ", "Bug #12: ", "Issue 7 - ".
_IN_FRONT = re.compile(
    r"^[\s>*_`#\[(+\u2022-]+|^\d+[.)]\s+|[:\])|][*_`\s]*|\s[-\u2013\u2014]+\s"
)
MOST_IN_FRONT = 6  # "- **Bug:** Problem: But: ..." More than that nobody types.
_PEOPLE = r"(?:customers?|clients?|guests?|members?|employees?|staff|colleagues?|users?|tenants?)"
# What tells of a person, whatever the work is.
PERSONAL = re.compile(
    r"\b(?:patients?|pregnan\w+|medical|health records?|blood tests?|diagnosed with|"
    r"(?:my|our|his|her|medical) (?:diagnos[ie]s|doctors?|therapists?|illness(?:es)?|lawyers?|"
    r"health|taxes|debts?)|birth ?dates?|dates? of birth|"
    rf"(?:his|her|their|whose|{_PEOPLE}['\u2019]?s?['\u2019]?) birthdays?|"
    r"passports?|salar(?:y|ies)|wages?|payslips?|payroll|(?:credit|debit|payment) cards?|"
    r"pay(?:s|ing|ment|ments)? (?:with|by) (?:an? |their |the )?cards?|card numbers?|ibans?|"
    r"bank (?:accounts?|statements?|details)|tax(?:es)? returns?|social security|"
    r"pins? (?:of|codes?|numbers?)|the pin|home address(?:es)?|phone numbers?|"
    rf"(?:my|our) {_PEOPLE}['\u2019]?s?['\u2019]? (?:\w+ ){{0,3}}?"
    r"(?:names?|addresses|e-?mails?|e-?mail addresses|phones?|contacts?|data|details)|"
    r"personal (?:data|details|information)|confidential|"
    r"patienten\w*|krankenakte\w*|geburtsdat\w+|gehalt|geh\u00e4lter\w*|lohn\w*|"
    r"kontonummer\w*|reisep\w+|vertraulich\w*)\b",
    re.I,
)
_LOG_IN = (
    r"log-?ins?|(?<!\ba )(?<!\bthe )(?<!\bone )log(?:s|ged)? in\b(?! (?:json|csv|xml|yaml|plain|"
    r"text|utc|an? file|one file)\b)|log(?:s|ged|ging)? into\b(?! (?:a|one|the) (?:file|folder)\b)|"
    r"logging in (?:to|as|with|again)|sign(?:s|ed|ing)?[ -]in(?:to|s)?"
)
# In a program these open something. A post about good passwords is a text like any other.
ACCESS = re.compile(
    rf"\b(?:{_LOG_IN}|auth|authn|authz|oauth2?|oidc|saml|sso|authenticat\w+|unauthenticated|"
    r"authori[sz]\w+|unauthori[sz]ed|jwts?|passwords?|passwd|pw|passphrases?|credentials?|"
    r"passw[o\u00f6]rt\w*|usernames?|secrets?(?!\W+santa)|(?:private|ssh|gpg|api)[ -]?keys?|"
    r"2fa|mfa|two[- ]factor|one[- ]time (?:codes?|passwords?)|"
    r"(?:access|auth|bearer|refresh|session|api|security|github|gitlab|slack|aws) tokens?|"
    r"(?:rotate|revoke|renew) (?:\w+ ){0,3}?tokens?|access control|pii|"
    r"only (?:admins?|staff|owners?|members?)|pin (?:codes?|attempts?|entry))\b",
    re.I,
)
# In a text it is the person's own access that counts: "my login and password".
_OWN_ACCESS = re.compile(
    r"\b(?:my|our)\b(?:\W+\w+){0,4}?\W+(?:log-?ins?|passwords?|passphrases?|credentials?|pins?|pw|"
    r"api[ -]?keys?|access codes?|usernames?)\b|"
    r"\b(?:password|login|pin|username) (?:is|for (?:the|my|our))\b",
    re.I,
)
# To name a private file in a request has always been the person's yes to that file, so its name
# says nothing about the work. Only known endings: "Fix the login.Then test it" names no file.
_A_FILE = re.compile(
    r"(?<![\w@])\.?\w[\w./-]*\.(?:pyw?|m?js|tsx?|jsx|html?|s?css|jsonl?|ya?ml|toml|ini|cfg|conf|"
    r"txt|md|rst|csv|tsv|xlsx?|ods|docx?|odt|pdf|pptx?|png|jpe?g|gif|svg|webp|heic|db|sqlite3?|"
    r"sql|xml|z?sh|bash|c|h|cpp|hpp|rs|go|java|kt|swift|rb|php|log|srt|vtt|mp[34]|wav|mov|zip|tar|"
    r"gz|ipynb|lock|eml|vcf|ics)\b",
    re.I,
)


def _forms(words: str) -> tuple[str, str]:
    """As it is written, and "home-address" or a line break as "home address"."""
    flat = " ".join(words.split())
    return flat, re.sub(r"(?<=\w)-(?=\w)", " ", flat)


def sounds_private(words: str, *, about_code: bool = True) -> bool:
    """Whether words are about access, secrets or personal data. Rules only, no model."""
    access = ACCESS if about_code else _OWN_ACCESS
    return any(
        rule.search(form) is not None
        for form in _forms(_A_FILE.sub(" ", words))
        for rule in (PERSONAL, access)
    )


def _plain(expression: str) -> str:
    """One name for "log in", "logins" and "logged in", and for one patient and many."""
    if re.match(rf"(?:{_LOG_IN})\Z", expression, re.I):
        return "login"
    words = re.findall(r"\w+", expression.casefold())
    return " ".join(
        f"{word[:-3]}y" if word.endswith("ies") else word[:-1]
        if word.endswith("s") and not word.endswith("ss") else word
        for word in words
    )  # fmt: skip


def private_words(words: str, *, with_names: bool = False) -> set[str]:
    """The whole expressions that make words sound private, so that two texts can be compared.

    ``with_names``: also what stands in the names of files. Who names ``salaries.csv`` in a request
    has spoken of salaries.
    """
    words = _A_FILE.sub(
        lambda name: re.sub(r"[\W_]+", " ", name.group(0)) if with_names else " ", words
    )
    return {
        _plain(hit.group(0))
        for form in _forms(words)
        for rule in (PERSONAL, ACCESS)
        for hit in rule.finditer(form)
    }


_CAPITAL = r"[A-Z\u00c4\u00d6\u00dc][\w'\u2019-]+"
_ACCESS_OF = re.compile(
    r"['\u2019]s? (?:\w+ ){0,2}?(?:password|log-?in|pin|passphrase|username|api key|token)\b|"
    r"\b(?:password|log-?in|pin|passphrase|username|api key|token) (?:is|are|=)|"
    r"\b(?:password|pin|passphrase|api key|token) ?[:=]",
    re.I,
)


_NUMBER = re.compile(r"\d[\d.,/-]*\d|\d")
_DOES_SOMETHING = re.compile(
    rf"(?:\A|[.!?;:\n]\s*)({_CAPITAL})(?:['\u2019]s\b|,| (?:is|has|was|had|gets|got|needs|lives|"
    r"will|earns|owes|died|suffers|takes|works|and|can|cannot|should|must)\b)"
)
_NOBODY = frozenset(
    "this that these those it there here he she they we you i everyone everybody nobody each all "
    "what who which when where why how one both some any none every the a an and or if so".split()
)


# "Sommer2024", "hunter2", "P@ssw0rd": beside a word about access this is the thing itself.
_LIKE_A_KEY = re.compile(r"(?<!\S)(?=\S*\d)(?=\S*[A-Za-z])\S{6,}")
# "The passwords of our router are sunshine and moonlight", "The password at the door: sunshine".
_SAYS_IT = re.compile(
    r"\b(?:passwords?|passphrases?|log-?ins?|usernames?|credentials?|pins?|pw|api[ -]?keys?|"
    r"access codes?|tokens?)\b[^.!?\n]{0,60}?(?:\b(?:is|are|was|were)\b|[:=])",
    re.I,
)
_HEALTH = re.compile(r"\b(?:patient|pregnan|medical|health|blood|diagnos|krankenakte)", re.I)
_LONG_NUMBER = re.compile(r"\d(?:[ ./-]?\d){6,}")  # A phone, a card, an account. No salary.


def brings_access(words: str, asked: str) -> bool:
    """Whether a job of a text tells of an access that the request has not spoken of.

    "Write a post about good passwords" is a text like any other, and so are its parts. A job
    "Log in as jdoe with pw Sommer2024" is not a part of it. A file that the request forbids has
    not been spoken of.
    """
    from app.services.surroundings import is_named

    words = _A_FILE.sub(" ", words)
    found = private_words(words)
    if not found:
        return False
    files = " ".join(name for name in map(str, _A_FILE.findall(asked)) if is_named(name, asked))
    if found - private_words(asked) - private_words(files, with_names=True):
        return True
    keys = set(_LIKE_A_KEY.findall(words)) - set(_LIKE_A_KEY.findall(asked))
    return bool(keys) or _SAYS_IT.search(words) is not None


@lru_cache(maxsize=1)
def _words_of_agentos() -> tuple[str, ...]:
    """The fixed sentences of the built-in ways of working. "Check paths, secrets" is no secret.

    Those of a workflow that the person has saved are not among them: they can tell of somebody.
    """
    from app.workforce.workflows import builtin_workflows

    steps = [step for way in builtin_workflows() for step in way.steps]
    said = {text for step in steps for text in (step.name, step.description)}
    return tuple(sorted((text for text in said if len(text) > 11), key=len, reverse=True))


def _own_words(words: str) -> str:
    """What somebody said in a step or a job, without the sentences that AgentOS put there."""
    for sentence in _words_of_agentos():
        words = words.replace(sentence, "\n")
    return words


def tells_of_somebody(words: str, before: str, *, numbers_too: bool = True) -> bool:
    """Whether words bring a name, a number or somebody's access that ``before`` did not have.

    "Sort patients.csv by name" says that there are patients. "Jane Doe has cancer" says who.
    Without ``numbers_too`` if the request named the file they are about: its numbers may go out,
    but none as long as that of a phone or a card.
    """
    names = re.findall(rf"{_CAPITAL}(?: {_CAPITAL})+", words)  # Two in a row, also at the start.
    names += re.findall(rf"(?<=[a-z\u00e4\u00f6\u00fc\u00df,;:] ){_CAPITAL}", words)
    # "Kovac is the patient". At the start every word has a capital, so the next one decides.
    names += [
        name for name in _DOES_SOMETHING.findall(words) if name.casefold() not in _NOBODY
    ]
    # Whole words: Ann is not known because of "annual".
    told = {word for name in names for word in re.findall(r"\w+", name.casefold())}
    known = set(re.findall(r"\w+", before.casefold()))
    numbers = set(_NUMBER.findall(words)) - set(_NUMBER.findall(before))
    return (
        _ACCESS_OF.search(words) is not None
        or bool(told - known - {"s"})
        # A salary may be put right by who has named the file. What is about health may not.
        or (bool(numbers) and (numbers_too or _HEALTH.search(words) is not None))
        or bool(set(_LONG_NUMBER.findall(words)) - set(_LONG_NUMBER.findall(before)))
    )


def _flows_into(db: Session, task: Task, root: Task) -> list[Task]:
    """The task, the steps above it, and all whose results it can get, with all their jobs.

    The answer of a step that a model on this Mac did, because it is private, went out with the
    next step, which sounded harmless. The parts of one step get each other's results as well.
    """
    there: dict[str, Task] = {}
    jobs: dict[str | None, list[Task]] = {}
    before: dict[str, list[str]] = {}

    def read(request: Task) -> None:
        """One question for each level of a request, not for each job: there can be hundreds."""
        there[request.id] = request
        level, new = [request.id], [request.id]
        while level:
            below = db.query(Task).filter(Task.parent_task_id.in_(level)).all()
            level = [row.id for row in below if row.id not in there]
            for row in below:
                if row.id not in there:
                    jobs.setdefault(row.parent_task_id, []).append(row)
                    there[row.id] = row
            new += level
        pairs = db.query(TaskDependency.task_id, TaskDependency.depends_on_task_id)
        for later, earlier in pairs.filter(TaskDependency.task_id.in_(new)):
            before.setdefault(later, []).append(earlier)

    read(root)
    # What is done in the name of the request itself can tell of every step.
    found: dict[str, Task] = {}
    waiting = list(jobs.get(root.id, [])) if task.id == root.id else [task]
    while waiting:
        step = waiting.pop()
        if step.id == root.id or step.id in found:
            continue
        found[step.id] = step
        waiting += jobs.get(step.id, [])
        for name in [*before.get(step.id, []), step.parent_task_id]:
            row = there.get(name) or db.get(Task, name) if name else None
            if row is None:
                continue
            if row.id not in there:  # A step of another request, with all that belongs to it.
                read(top_of(db, row))
            waiting.append(row)
    return list(found.values())


def _kept_here(db: Session, steps: list[Task]) -> bool:
    """Whether one of them was given out only for this Mac, for whatever reason that was."""
    rows = db.query(TaskCheckpoint.payload_json).filter(
        TaskCheckpoint.checkpoint_type == "delegation_created",
        TaskCheckpoint.task_id.in_([step.id for step in steps]),
    )
    return any((row[0] or {}).get("only_here") for row in rows)


@lru_cache(maxsize=10_000)  # A project can have thousands of requests.
def sounds_like_it(words: str) -> bool:
    """Whether words sound like a security hole, access or personal data, whatever was answered.

    The rules look at how a sentence begins. "- Bug: Members can see ..." begins with something
    else, so each sentence is judged without it as well, again and again until nothing is left.
    """
    from app.orchestration.intent import security_signals

    ways = {words: None, words.rpartition("\nObjective:")[2]: None}
    lines = re.split(r"\n|(?<=[.!?;])\s+", words)  # A label can stand before any sentence.
    for _time in range(MOST_IN_FRONT):
        lines = [_behind(line) for line in lines]
        ways["\n".join(lines)] = None
    return any(security_signals(way, anew=True) or sounds_private(way) for way in ways)


def sentences_that_sound_like_it(words: str) -> list[str]:
    """Those sentences that would be kept from a free model on their own, so that they can be named.

    Two harmless sentences can count only together. Then there is nothing to name.
    """
    flowing = re.sub(r"(?<=\S)[ \t]*\n(?=[ \t]*[^\W\d_])", " ", words)
    parts = (part.strip() for part in re.split(r"\n|(?<=[.!?;])\s+", flowing))
    return [part for part in dict.fromkeys(parts) if part and sounds_like_it(part)]


def _behind(line: str) -> str:
    """A line without the first thing that stands in front of its sentence, if there is one."""
    found = _IN_FRONT.search(line[:120])
    return line[found.end() :] if found is not None and line[found.end() :].strip() else line


def note_harmless(db: Session, root: Task) -> None:
    """Keep with the request that the person has seen it as a whole and called it harmless.

    The program that hands out the small jobs of a senior is another process, and does not know
    what was answered in the terminal.
    """
    payload = {"words": _mark_of(root)}
    db.add(TaskCheckpoint(task_id=root.id, checkpoint_type=CALLED_HARMLESS, payload_json=payload))
    db.commit()


def was_called_harmless(db: Session, root: Task) -> bool:
    rows = db.query(TaskCheckpoint.payload_json).filter_by(
        task_id=root.id, checkpoint_type=CALLED_HARMLESS
    )
    return any((row[0] or {}).get("words") == _mark_of(root) for row in rows)


def note_left_to_seniors(db: Session, root: Task) -> bool:
    """Keep with the request that no free model on the internet gets it. The gate looks here.

    Also if the log says so already. There the last answer counts, and "free models" for a new plan
    of the same words would open this one again. And once more if a sentence of it was left to a
    senior after the last mark: a yes for a model can lie between the two. Returns if it is new.
    """
    marked = _marked_for_seniors_at(db, root)
    said = _left_to_seniors_at(db, root.project_id, root.description or "")
    if marked is not None and (said is None or said <= marked):
        return False
    db.add(
        TaskCheckpoint(
            task_id=root.id, checkpoint_type=LEFT_TO_SENIORS, payload_json={},
            created_at=_after_the_last_answer(db, root.project_id),
        )
    )  # fmt: skip
    db.commit()
    return True


def _is_marked_for_seniors(db: Session, root: Task) -> bool:
    return _marked_for_seniors_at(db, root) is not None


def _marked_for_seniors_at(db: Session, root: Task) -> datetime | None:
    marks = db.query(TaskCheckpoint.created_at).filter_by(
        task_id=root.id, checkpoint_type=LEFT_TO_SENIORS
    )
    return max((at for (at,) in marks), default=None)


def was_left_to_seniors(db: Session, root: Task) -> bool:
    """That holds for all of the request, also for what is added to it later.

    And for a plan that was there before the answer: the person can have given it in another
    window. Only for the same words then. A sentence of it asks when a request is planned, and
    does not take one away from the model that is at work on it.
    """
    return _is_marked_for_seniors(db, root) or _said_senior_at(db, root) is not None


def _said_senior_at(db: Session, root: Task) -> datetime | None:
    """When "a senior" was answered about this request, if nothing else was said since then."""
    return _left_to_seniors_at(db, root.project_id, root.description or "", whole=True)


def why_with_seniors(db: Session, root: Task) -> str:
    """The person's own word, if they gave one. Where nobody could be asked, nobody has said it."""
    return SAID_SENIOR if _said_senior_at(db, root) is not None else WHY


def still_counts(db: Session, root: Task, at: datetime, data_class: str) -> bool:
    """Whether a yes that the person gave for this request at that time holds now.

    The one rule for everything that a kept yes lets out of this Mac: words and files for a model,
    and photos. It was given for the project as it was marked then, and until they left the request
    to a senior. Whoever adds a yes that is kept has to ask here, right before something is sent.
    """
    from app.security.data_policy import class_of_project, is_stricter

    if is_stricter(class_of_project(root.project_id), data_class):
        return False
    left = (_said_senior_at(db, root), _marked_for_seniors_at(db, root))
    return all(at > then for then in left if then is not None)


def note_who_does_it(db: Session, project_id: str, words: str, answer: str) -> None:
    """Keep the answer of the person when they give it, before anything is planned.

    Not the words themselves, only marks of them, so that they are known when they come again.
    """
    from app.services.earlier import remarks_apart

    now = _after_the_last_answer(db, project_id)
    about = {
        "exact": _hash(" ".join(words.split())),
        "alone": _hash(" ".join(remarks_apart(words)[0].split())),
        "words": _hash(_only_words(words)),
        "without_remarks": _hash(_only_words(remarks_apart(words)[0])),
        "careful": sorted(_marks_of_sentences(words)),
    }
    db.add(
        AuditLog(
            actor_type="human_cli", action=WHO_DOES_IT, resource_type="project",
            resource_id=project_id, result=answer, metadata_json=about, created_at=now,
        )
    )  # fmt: skip
    db.commit()


def _after_the_last_answer(db: Session, project_id: str | None) -> datetime:
    """Now. If the clock was set back, a moment after the last answer, so that the order stays."""
    times = [
        db.query(func.max(AuditLog.created_at)).filter_by(
            action=WHO_DOES_IT, resource_id=project_id
        ),
        db.query(func.max(TaskCheckpoint.created_at)).join(Task).filter(
            Task.project_id == project_id,
            TaskCheckpoint.checkpoint_type.in_([MAY_GO_OUT, LEFT_TO_SENIORS]),
        ),
        db.query(func.max(Approval.requested_at)).join(Task).filter(
            Task.project_id == project_id, Approval.action_type.startswith(f"{SHOW}:")
        ),
    ]  # fmt: skip
    known = [at.replace(tzinfo=UTC) for query in times if (at := query.scalar()) is not None]
    return max([utc_now(), *(at + timedelta(microseconds=1) for at in known)])


Answers = list[tuple[str, dict[str, object], datetime]]


def left_to_seniors_before(
    db: Session, project_id: str, words: str, *, whole: bool = False
) -> bool:
    """Whether the last answer about these words was "a senior", in whatever window it was given.

    That protects, so it also counts with other spaces, signs or capitals, with a remark, and for
    each sentence that had made AgentOS careful, wherever it comes again. Exact comparison lost it
    through one space.

    "Free models" opens nothing here, and nobody can read it from here. It was an answer for one
    request in one project as it was then. It only takes an older "a senior" back: for the same
    words, and for the sentences in it, which the person has seen.

    ``whole``: only if it was said about all of it, and not about a sentence of it.
    """
    return _left_to_seniors_at(db, project_id, words, whole=whole) is not None


def requests_left_to_seniors(db: Session, project_id: str) -> set[str]:
    """The requests of a project of which free models on the internet hear nothing, also later.

    What is told of one while they work on another: its words, why its change was sent back, what
    somebody found in it, what was learned from it. Whoever tells them of older work asks here, by
    where it comes from. By its sound, ordinary words about a refused request went out.

    Not one whose words were left to free models after that, for a new plan of it: then they know
    them. The old plan itself stays closed, see ``was_left_to_seniors``.
    """
    marked: dict[str, datetime] = {}
    marks = db.query(TaskCheckpoint.task_id, TaskCheckpoint.created_at).join(Task).filter(
        Task.project_id == project_id, TaskCheckpoint.checkpoint_type == LEFT_TO_SENIORS
    )  # fmt: skip
    for task_id, at in marks:
        marked[task_id] = max(at, marked.get(task_id, at))
    answers = answers_of(db, project_id)
    if not marked and not answers:
        return set()
    left = set()
    roots = db.query(Task.id, Task.description).filter_by(
        project_id=project_id, parent_task_id=None
    )
    for root_id, words in roots:
        said = _left_to_seniors_at(db, project_id, words or "", whole=True, answers=answers)
        last = max((at for at in (said, marked.get(root_id)) if at is not None), default=None)
        opened = _opened_at(words or "", answers) if last is not None else None
        if last is not None and (opened is None or opened <= last):
            left.add(root_id)
    return left


def _opened_at(words: str, answers: Answers) -> datetime | None:
    """When "free models" was answered about exactly these words, the last time. Also if something
    was added to them then, as ``/replan <words>`` does: the person was shown all of it."""
    from app.services.earlier import remarks_apart

    exact = {_hash(" ".join(text.split())) for text in (words, remarks_apart(words)[0])}
    free = (at for answer, about, at in answers if answer != BY_SENIOR
            and {about.get("exact"), about.get("alone")} & exact)  # fmt: skip
    return next(free, None)


def comes_from(db: Session, requests: set[str], task_id: str | None) -> bool:
    """Whether something that was kept with this task belongs to one of these requests."""
    task = db.get(Task, task_id) if requests and task_id else None
    return task is not None and top_of(db, task).id in requests


def left_elsewhere(db: Session, task: Task) -> set[str]:
    """Those of the project, without the one that this task is about. Whoever may work on that one
    hears what belongs to it."""
    return requests_left_to_seniors(db, task.project_id) - {top_of(db, task).id}


def answers_of(db: Session, project_id: str) -> Answers:
    """What was answered to "Who should do it?" in this project, the newest first."""
    rows = (
        db.query(AuditLog.result, AuditLog.metadata_json, AuditLog.created_at)
        .filter_by(action=WHO_DOES_IT, resource_id=project_id)
        # If a clock was set back and the times are equal, "SENIOR" comes before "FREE".
        .order_by(AuditLog.created_at.desc(), AuditLog.result.desc())
    )
    return [(answer, about or {}, at) for answer, about, at in rows]


def _left_to_seniors_at(
    db: Session, project_id: str, words: str, *, whole: bool = False, answers: Answers | None = None
) -> datetime | None:
    """When that was answered, if it is the last answer.

    ``whole``: about a request that is planned already, and not for single sentences. A remark can
    have been added to it since the answer, so "free models" for the request alone takes back what
    was said about the request alone. ``answers``: if the caller asks about many words at once.
    """
    from app.services.earlier import remarks_apart

    wish = remarks_apart(words)[0]
    exact, alone = (_hash(" ".join(text.split())) for text in (words, wish))
    same = {_hash(_only_words(words)), _hash(_only_words(wish))}
    careful = set() if whole else _marks_of_sentences(words)
    for answer, about, at in answers_of(db, project_id) if answers is None else answers:
        marks = set(about.get("careful") or ())  # type: ignore[call-overload]
        if answer == BY_SENIOR:
            said = {about.get("words"), about.get("without_remarks")}
            if said & same or careful & marks:
                return at
        elif about.get("exact") == exact:
            return None
        else:
            careful -= marks
            if whole and about.get("exact") == alone:
                same.discard(_hash(_only_words(wish)))
    return None


def _marks_of_sentences(words: str) -> set[str]:
    """Of each sentence that makes AgentOS careful, with and without the label in front of it."""
    marks = set()
    for line in sentences_that_sound_like_it(_with_what_shows(words)):
        for _time in range(MOST_IN_FRONT):
            if len(_only_words(line).split()) > 1:  # "Bug" alone says nothing about anything.
                marks.add(_hash(_only_words(line)))
            line = _behind(line)
    return marks


def _with_what_shows(words: str) -> str:
    """Without what has no width, such as a joiner in the middle of a word."""
    plain = unicodedata.normalize("NFKC", words)
    return "".join(sign for sign in plain if unicodedata.category(sign) != "Cf")


def _only_words(words: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", _with_what_shows(words).casefold()))


def _hash(words: str) -> str:
    return hashlib.sha256(words.encode()).hexdigest()


def _mark_of(root: Task) -> str:
    """The answer holds for exactly these words, and not for what is added to them later."""
    from app.services.earlier import remarks_apart

    return _hash(remarks_apart(root.description or "")[0])


def stays_with_seniors(reason: str) -> bool:
    """Whether the reason why a change is not accepted sounds like nothing for a free model.

    Not if the person has seen it as a whole and called it harmless, in this window.
    """
    from app.orchestration.intent import is_harmless

    return not is_harmless(reason) and sounds_like_it(reason)


def must_stay(correction: dict[str, object]) -> bool:
    """Version 0.3.0 and older kept no answer to that, so their reasons are judged now."""
    if STAYS in correction:
        return bool(correction[STAYS])
    return correction.get("said_by") == "person" and stays_with_seniors(
        str(correction.get("reason") or "")
    )


def reason_left_to_seniors_at(
    db: Session, project_id: str, correction: dict[str, object], answers: Answers | None = None
) -> datetime | None:
    """When "a senior" was answered about the words of a reason, if it is the last answer.

    A reason is judged once, when the change is sent back, by the window that does it. In another
    one, or as a request of its own, the same words can have been left to a senior before or after.
    """
    if correction.get("said_by") != "person":
        return None
    reason = str(correction.get("reason") or "")
    return _left_to_seniors_at(db, project_id, reason, whole=True, answers=answers)


def reason_stays(
    db: Session, project_id: str, correction: dict[str, object], answers: Answers | None = None
) -> bool:
    return must_stay(correction) or (
        reason_left_to_seniors_at(db, project_id, correction, answers) is not None
    )


def last_reasons(db: Session, task: Task) -> list[str]:
    """What the person said when they sent a change back, the last time for each step. Whoever
    corrects it gets that."""
    found, seen = [], set()
    for payload, _at, step in corrections_of(db, task):
        if step not in seen and payload.get("said_by") == "person":
            found.append(str(payload.get("reason") or ""))
        seen.add(step)
    return found


def corrections_of(
    db: Session, task: Task, others: list[Task] | None = None
) -> list[tuple[dict[str, object], datetime, str]]:
    """Each time a change of this request was sent back, with when and for which step. The newest
    comes first. ``others``: the steps whose results flow in, if the caller knows them already.
    """
    root = top_of(db, task)
    others = _flows_into(db, task, root) if others is None else others
    steps = [row.id for row in db.query(Task.id).filter(Task.parent_task_id == root.id)]
    rows = (
        db.query(TaskCheckpoint.payload_json, TaskCheckpoint.created_at, TaskCheckpoint.task_id)
        .filter(
            TaskCheckpoint.checkpoint_type == CORRECTION,
            TaskCheckpoint.task_id.in_({root.id, *steps, *(step.id for step in others)}),
        )
        .order_by(TaskCheckpoint.created_at.desc())
    )
    return [(payload or {}, at, step) for payload, at, step in rows]


def reasons_that_stay(
    db: Session, task: Task, others: list[Task] | None = None, *, last_only: bool = False
) -> list[tuple[str, datetime]]:
    """Why the person sent changes of this request back, if the reason has to stay here. The
    newest comes first.

    "Members can see the loans of all the others" is the report of a hole, also if it is said while
    a change is rejected. Until December 2026 only requests were looked at, not such reasons.

    All of them count, because a senior is told of each, and AgentOS learns from each. ``last_only``
    is for a model that does the correction itself: it gets the last reason of a step and no other.

    The time is when it was said, or when its words were left to a senior after that. An older yes
    for a model covers neither.
    """
    found: list[tuple[str, datetime]] = []
    seen: set[str] = set()
    corrections = corrections_of(db, task, others)
    answers = answers_of(db, task.project_id) if corrections else []
    for payload, at, step in corrections:
        if not (last_only and step in seen):
            left_at = reason_left_to_seniors_at(db, task.project_id, payload, answers)
            if left_at is not None or must_stay(payload):
                when = max(at, left_at) if left_at is not None else at
                found.append((str(payload.get("reason") or ""), when))
        seen.add(step)
    return sorted(found, key=lambda reason: reason[1], reverse=True)


def _about_code(db: Session, step: Task, root: Task) -> bool:
    """What a step of the plan is about, its jobs are about, too."""
    from app.orchestration.contract import contract_of

    while step.parent_task_id not in {None, root.id} and step.id != root.id:
        if (above := db.get(Task, step.parent_task_id)) is None:
            break
        step = above
    return step.id == root.id or contract_of(step).about_code


def stays_here(
    db: Session, task_id: str | None, model: str | None = None, *, senior: bool = False
) -> bool:
    """Whether what this task sends has to stay with the seniors and the models on this Mac.

    ``model`` is one that the person may have allowed for this request, such as ``gemini:x``. As a
    ``senior`` it would decide by itself, so all security work stays away from it. A small job for
    a senior who judges it, such as reading for a security review, may still go out.
    """
    if not task_id:
        return False  # The caller has to look at the words themselves then.
    task = db.get(Task, task_id)
    if task is None:
        return True  # Nobody can say what it is about.
    from app.orchestration.contract import contract_of
    from app.services.earlier import remarks_apart

    root = top_of(db, task)
    private = was_left_to_seniors(db, root)
    # What was added later is looked at on its own, and held back on its own.
    wish = remarks_apart(root.description or "")[0]
    asked = f"{root.name}\n{wish}"
    if senior:
        step = task
        while step.id != root.id and not private:
            private = contract_of(step).risk == "high"
            above = db.get(Task, step.parent_task_id) if step.parent_task_id else None
            if above is None:
                break
            step = above
        if step.id == task.id:
            private = private or contract_of(root).risk == "high"
    steps = [] if private else _flows_into(db, task, root)
    private = private or _kept_here(db, steps)
    private = private or bool(reasons_that_stay(db, task, steps, last_only=senior))
    for step in [] if private else steps:
        about_code = _about_code(db, step, root)
        # Also a step of the plan is judged: a workflow that the person saved tells of what they
        # like, and a senior can hand on what it has read. Only there the lines after "But: " are
        # remarks of the person, which are looked at on their own.
        words = f"{step.name}\n{step.description or ''}"
        words = _own_words(remarks_apart(words)[0] if step.parent_task_id == root.id else words)
        private = sounds_private(words, about_code=about_code) or (
            not about_code and brings_access(words, asked)
        )
        if private:
            break
    private = private or sounds_private(asked, about_code=_about_code(db, task, root))
    return private and (model is None or not may_go_out(db, root, model, senior=senior))


@dataclass(frozen=True)
class Asked:
    """When the person was asked, and how the project was marked then."""

    at: datetime
    data_class: str

    @classmethod
    def now(cls, db: Session, project_id: str | None) -> Asked:
        from app.security.data_policy import class_of_project

        at = _after_the_last_answer(db, project_id)
        return cls(at, class_of_project(project_id).value)


def may_go_out(db: Session, task: Task, model: str, *, senior: bool = False) -> bool:
    """The newest answer of the person about this model and this request counts.

    Not for what they have said since then: a hole that is found in the change was not known yet.
    The yes is for the correction, which the model does as a ``senior``. No small job of a request
    goes out if the person sent something private back in it: a senior writes what stands in one.

    And it was given for the project as it was marked then, and until they say something else.
    """
    root = top_of(db, task)
    rows = (
        db.query(TaskCheckpoint.payload_json, TaskCheckpoint.created_at)
        .filter_by(task_id=root.id, checkpoint_type=MAY_GO_OUT)
        .order_by(TaskCheckpoint.created_at.desc())
    )
    wanted = model.lower()
    said, at = next(
        ((row[0], row[1]) for row in rows if (row[0] or {}).get("model") == wanted), (None, None)
    )
    if not said or not said.get("yes"):
        return False
    if not still_counts(db, root, at, str(said.get("class") or "")):
        return False
    later = reasons_that_stay(db, task, last_only=senior)
    return not later or (senior and all(at > then for _reason, then in later))


def may_have_files(db: Session, project_id: str | None) -> dict[str, bool]:
    """What the person said last about each free model and the files of a project."""
    rows = (
        db.query(TaskCheckpoint.payload_json)
        .join(Task, TaskCheckpoint.task_id == Task.id)
        .filter(Task.project_id == project_id, TaskCheckpoint.checkpoint_type == MAY_BE_SENT)
        .order_by(TaskCheckpoint.created_at)
    )
    said = [row[0] or {} for row in rows]
    return {str(one.get("agent")).lower(): bool(one.get("yes")) for one in said}


def sent_before(db: Session, project_id: str, agent: str) -> bool | None:
    """The answer for one model. ``None``: nobody has asked about it yet."""
    return may_have_files(db, project_id).get(agent.lower())


def was_named(db: Session, task: Task, provider: str) -> bool:
    """Whether a question about photos has named this provider, whatever holds today."""
    rows = db.query(Approval.action_type).filter(
        Approval.task_id == task.id, Approval.action_type.startswith(f"{SHOW}:")
    )
    return any(provider in (action.split(":") + [""])[1].split("+") for (action,) in rows)


def photos_may_go(
    db: Session, task: Task, who: list[str], own: bool = True, *, heard: bool = False
) -> bool | None:
    """What the person has said about the pictures of this task. ``None``: they have to be asked.

    A no holds for the task. A yes only for the providers that were named, for pictures from the
    person's own photos only if the question said that it is about them, and as long as such a yes
    counts at all. ``heard``: who may be told what was seen in the photos. The question names them
    too. A no that came after a yes ends that as well.
    """
    rows = (
        db.query(Approval.action_type, Approval.approval_status, Approval.requested_at)
        .filter(Approval.task_id == task.id, Approval.action_type.startswith(f"{SHOW}:"))
        .all()
    )
    if any(status != "approved" for _action, status, _at in rows):
        return False
    for action, _status, at in rows:
        _kind, providers, about, data_class, also = (action.split(":") + [""] * 4)[:5]
        if heard and also:
            providers = also
        named = bool(who) and set(who) <= set(providers.split("+")) and (not own or about == "own")
        if named and still_counts(db, top_of(db, task), at, data_class):
            return True
    return None


def drawing_may_go(db: Session, task: Task, provider: str) -> bool:
    """Whether this provider may get a picture that a program of this step has made.

    Where the mode wants a question, or a photo of the person can be in it, they were asked, and
    their answer names the providers. Else nobody had to be asked.
    """
    asked = db.query(Approval.id).filter(
        Approval.task_id == task.id, Approval.action_type.startswith(f"{SHOW}:")
    )
    return asked.first() is None or photos_may_go(db, task, [provider], False) is True


def note_answer(
    db: Session, task: Task, model: str, yes: bool, *, asked: Asked | None = None
) -> None:
    """Keep what the person said at the terminal. Callers must have asked them.

    ``asked``: how it was when they were. Until this is written a plan is made, or the question is
    open, and in another window they can say something else meanwhile. That is the later answer.
    """
    from app.security.person_only import only_a_person

    only_a_person("send private work to a free model")
    root = top_of(db, task)
    asked = asked or Asked.now(db, root.project_id)
    payload = {"model": model.lower(), "yes": yes, "class": asked.data_class}
    db.add(
        TaskCheckpoint(
            task_id=root.id, checkpoint_type=MAY_GO_OUT, payload_json=payload, created_at=asked.at
        )
    )
    db.add(
        AuditLog(
            actor_type="human_cli", action="private_work_to_free_model", resource_type="task",
            resource_id=root.id, result="allowed" if yes else "refused", metadata_json=payload,
        )
    )  # fmt: skip
    db.commit()


def note_answer_about_words(db: Session, project_id: str | None, model: str) -> None:
    """The same for one prompt that belongs to no task. It holds for this prompt only."""
    from app.security.person_only import only_a_person

    only_a_person("send private work to a free model")
    db.add(
        AuditLog(
            actor_type="human_cli", action="private_work_to_free_model", resource_type="project",
            resource_id=project_id or NO_PROJECT, result="allowed",
            metadata_json={"model": model.lower()},
        )
    )  # fmt: skip
    db.commit()
