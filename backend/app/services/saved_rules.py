"""Answers that a person gave once for a command of an agent, and that hold in one project.

Only what is asked can be answered by a rule. What a mode or the file rules refuse stays refused,
and neither a merge nor a check of the project is ever allowed by one: those have approvals of
their own. "Never" goes before "ask", and "ask" before "always".

"Always" is offered only for commands that look at something and can do nothing else, whatever
stands in the files of the project. A test or a script is not one of them: the agent writes the
files that it runs. Nor is anything that deletes, reaches the network, changes Git or reads keys.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, Literal, NamedTuple
from uuid import uuid4

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.models import AuditLog
from app.observability.logger import log_event
from app.paths import as_on_disk
from app.security.display import visible
from app.security.file_policy import FileOperation, FilePolicyConfig, SafeFilePolicy
from app.security.git import shows_with_a_program
from app.security.private_json import ControlError, ProjectList, UnreadableError
from app.security.redaction import SecretRedactor
from app.security.typed_secrets import without_typed_secrets

FILENAME = "permissions.json"
LASTS = timedelta(days=90)
MAX_RULES = 200
MAX_WORDS = 40
Effect = Literal["deny", "ask", "allow"]
EFFECTS: tuple[Effect, ...] = ("deny", "ask", "allow")  # The order in which they count.
MEANS = {"deny": "never", "ask": "always ask", "allow": "always allow"}

# Letters that change how these programs show something. None of them writes, follows a file
# without end, or goes through a folder: there could be files in it that nobody should read.
_LETTERS = {
    "cat": "benstuv", "head": "qv", "tail": "qv", "wc": "lwcmL", "ls": "1aAlhRrtSFGdip",
    "grep": "nilcvwxHhsoEFq", "diff": "uqbBwi", "cmp": "s", "file": "b",
}  # fmt: skip
_WITH_A_NUMBER = {"head": "nc", "tail": "nc", "grep": "ABCm", "diff": "U"}
# Not cargo and go: a file of the project can name another version, which is then fetched and run.
_VERSION_OF = frozenset({"clang", "git", "node", "npm", "python", "python3", "ruff", "swift", "uv"})
_GIT_LOOKS = {
    "status": frozenset({"--short", "-s", "--branch", "-b", "--porcelain"}),
    "diff": frozenset({"--stat", "--name-only", "--name-status", "--cached", "--staged"}),
    "log": frozenset({"--oneline", "--stat"}),
}
# Signs with a meaning for a shell. With one of them a command can be more than it seems.
_SHELL_SIGNS = re.compile(r"[;|&<>$`(){}\[\]*?!~#\\^\x00-\x1f\x7f]")
_SAYS_ONLY = frozenset({"description", "explanation", "toolaction", "toolsummary"})
_WAITS = frozenset({"timeout", "timeoutms", "waitmsbeforeasync"})
_PLACES = frozenset({"cwd", "workdir", "workingdirectory"})
_TOOL_FIELDS = frozenset({"kind", "name", "rawInput", "status", "title", "toolCallId"})


class RuleError(ControlError):
    pass


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(default_factory=lambda: uuid4().hex[:8])
    effect: Effect
    # The words of a command, or a folder in which files may be read.
    words: list[str] = Field(default_factory=list, max_length=MAX_WORDS)
    folder: str | None = None
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))

    @property
    def ends(self) -> datetime:
        return self.created_at + LASTS

    def holds(self, now: datetime) -> bool:
        # One from the future was not made here, and would last longer than it may.
        return self.created_at <= now < self.ends

    def about(self) -> str:
        """What it is about, in words that stay on one line whatever stands in them."""
        if self.folder is not None:
            return f"read files in {_place(self.folder)}"
        return visible(shlex.join(self.words)).replace("\n", " ")


class Looks(NamedTuple):
    """A command that only looks at something. Paths are seen from the top of the project."""

    words: tuple[str, ...]
    paths: tuple[str, ...]
    reads_files: bool


class Call(NamedTuple):
    command: str
    looks: Looks | None


class Offer(NamedTuple):
    rule: Rule
    label: str


def _place(folder: str) -> str:
    return "this project" if folder == "." else f"{visible(folder)}/"


# -- what a command does -------------------------------------------------------------------------


def only_looks(command: str, root: Path, cwd: Path | None = None) -> Looks | None:
    """The command, if all it can do is to show something from this copy of the project."""
    if _SHELL_SIGNS.search(command) or visible(command) != command:
        return None
    try:
        words = shlex.split(command)
    except ValueError:
        return None
    root = as_on_disk(root.resolve())
    cwd = as_on_disk((cwd or root).resolve())
    if not words or len(words) > MAX_WORDS or not cwd.is_relative_to(root):
        return None
    program, rest = words[0], words[1:]
    if rest == ["--version"] and program in _VERSION_OF:
        return Looks(tuple(words), (), False)
    at_the_top = cwd == root
    if program == "pwd" and not rest:
        return Looks(("pwd",), (), False) if at_the_top else None
    if program == "git":
        return _git_looks(rest, root) if at_the_top else None
    if program not in _LETTERS:
        return None
    if (parts := _split(program, rest)) is None:
        return None
    options, others = parts
    pattern = [others.pop(0)] if program == "grep" and others else []
    if pattern and pattern[0].startswith("-"):
        return None  # Written down, it would read like an option, and a file like the pattern.
    found = [_inside(name, root, cwd, folders=program == "ls") for name in others]
    if any(name is None for name in found):
        return None
    paths = tuple(name for name in found if name is not None)
    if not paths and not (program == "ls" and at_the_top):
        return None  # It would wait for text that nobody types.
    return Looks((program, *options, *pattern, *map(_as_word, paths)), paths or (".",), True)


def _as_word(path: str) -> str:
    return f"./{path}" if path.startswith("-") else path  # Else it would read like an option.


def _split(program: str, words: list[str]) -> tuple[list[str], list[str]] | None:
    """Options that are known to be harmless, and all other words. ``None`` for any other option."""
    options: list[str] = []
    others: list[str] = []
    letters, numbered = _LETTERS[program], _WITH_A_NUMBER.get(program, "")
    left = iter(words)
    for word in left:
        if word == "--":
            others += left
        elif not word.startswith("-"):
            others.append(word)
        elif len(word) == 2 and word[1] in numbered:
            count = next(left, "")
            if not count.isascii() or not count.isdigit():
                return None
            options.append(word + count)
        elif (numbered and re.fullmatch(rf"-(?:[{numbered}])?[0-9]+", word)) or (
            len(word) > 1 and set(word[1:]) <= set(letters)
        ):
            options.append(word)
        else:
            return None
    return options, others


def _inside(name: str, root: Path, cwd: Path, *, folders: bool = False) -> str | None:
    """The path from the top of the project, if a file of it may be read there."""
    place = Path(name) if Path(name).is_absolute() else cwd / name
    try:
        if place.resolve() == root and folders:
            return "."
        decision = SafeFilePolicy().evaluate(root, place, FileOperation.READ, FilePolicyConfig())
        if not decision.allowed or decision.resolved_path is None:
            return None
        real = as_on_disk(Path(decision.resolved_path))
        if not real.is_file() and not (folders and real.is_dir()):
            return None
        return real.relative_to(root).as_posix()
    except (OSError, ValueError, RuntimeError):
        return None


def _git_looks(words: list[str], root: Path) -> Looks | None:
    what, *rest = words or [""]
    if what not in _GIT_LOOKS or (what == "diff" and shows_with_a_program(root)):
        return None
    kept: list[str] = []
    for number, word in enumerate(rest):
        if word in _GIT_LOOKS[what] or (what == "log" and re.fullmatch(r"-(?:n)?[0-9]+", word)):
            kept.append(word)
        elif what == "diff":
            # Everything from here on has to be a file of the project.
            names = [_inside(item, root, root) for item in rest[number:] if item != "--"]
            paths = [_as_word(name) for name in names if name is not None]
            if not paths or len(paths) != len(names):
                return None
            return Looks(("git", what, *kept, *paths), (), False)
        else:
            return None
    return Looks(("git", what, *kept), (), False)


def _parts(command: str) -> list[list[str]] | None:
    """The single commands in a line, as words. ``None`` if it is not clear where they begin."""
    found: list[list[str]] = []
    for line in command.splitlines():
        reader = shlex.shlex(line, posix=True, punctuation_chars=";|&()<>")
        reader.whitespace_split = True
        reader.commenters = ""
        now: list[str] = []
        try:
            for word in reader:
                if word and set(word) <= set(";|&()<>"):
                    found.append(now)
                    now = []
                else:
                    now.append(word)
        except ValueError:
            return None
        found.append(now)
    return [words for words in map(_without_variables, found) if words]


def _without_variables(words: list[str]) -> list[str]:
    """``A=1 git push`` is ``git push`` as well."""
    while words and re.match(r"\w+=", words[0]):
        words = words[1:]
    return words


def _begins_with(words: Sequence[str], rule: Sequence[str]) -> bool:
    if len(words) < len(rule) or not rule:
        return False
    # "/bin/rm" is "rm" as well.
    same = PurePosixPath(words[0]).name == PurePosixPath(rule[0]).name
    return same and [*map(_plain_path, words[1 : len(rule)])] == [*map(_plain_path, rule[1:])]


def _plain_path(word: str) -> str:
    """``./src//a.py`` is ``src/a.py`` as well."""
    return posixpath.normpath(word) if "/" in word else word


def _about_the_same_file(rule: Rule, call: Call) -> bool:
    """Whether a "never" or "always ask" names a file that this command shows in another way."""
    if rule.effect == "allow" or call.looks is None:
        return False
    named = {_plain_path(word).casefold() for word in rule.words[1:]}
    return any(path.casefold() in named for path in call.looks.paths)


def _concerns(rule: Rule, call: Call) -> bool:
    if rule.effect == "allow":
        if call.looks is None:
            return False
        if rule.folder is None:
            return list(call.looks.words) == rule.words
        return call.looks.reads_files and all(
            rule.folder == "." or PurePosixPath(name).is_relative_to(rule.folder)
            for name in call.looks.paths
        )
    # Wide on purpose: also with more words behind it, and in the middle of a longer line.
    parts = _parts(call.command)
    if parts is None:
        return " ".join(rule.words) in " ".join(call.command.split())
    looks = [call.looks.words] if call.looks is not None else []
    return any(_begins_with(words, rule.words) for words in [*parts, *looks])


def call_of(params: dict[str, Any], root: Path) -> Call | None:
    """The command that a request is about. ``None`` if it is about something else.

    It counts as one that only looks if the request says nothing more than that: a field that
    nobody knows could change what happens.
    """
    tool = params.get("toolCall")
    raw = tool.get("rawInput") if isinstance(tool, dict) else None
    if not isinstance(tool, dict) or not isinstance(raw, dict):
        return None
    commands = [raw[key] for key in ("command", "cmd") if key in raw]
    if len(commands) != 1 or not isinstance(commands[0], str) or not commands[0].strip():
        return None
    command = commands[0]
    known = tool.get("kind") == "execute" and all(
        key in _TOOL_FIELDS or not value for key, value in tool.items()
    )
    known = known and set(params) <= {"options", "sessionId", "toolCall"}
    cwd: Path | None = None
    for key, value in raw.items():
        name = re.sub(r"[_\-\s]", "", str(key)).lower()
        if key in {"command", "cmd"} or name in _SAYS_ONLY:
            continue
        if name in _PLACES and isinstance(value, str) and Path(value).is_absolute():
            known = known and cwd in {None, Path(value)}  # Of two places, which one counts?
            cwd = Path(value)
        elif name not in _WAITS or not isinstance(value, int | float):
            known = False
    looks = only_looks(command, root, cwd) if known else None
    # Each step has a copy of its own, and a rule is about the file and not about the copy. The
    # longer name goes first, because "/tmp/x" also stands in "/private/tmp/x".
    for copy in sorted({str(root), str(root.resolve())}, key=len, reverse=True):
        command = command.replace(f"{copy}/", "")
    return Call(command, looks)


# -- the rules of one project --------------------------------------------------------------------


class SavedRules:
    def __init__(self, db: Session, project_id: str, *, task_id: str | None = None) -> None:
        self.db = db
        self.project_id = project_id
        self.task_id = task_id
        self._redactor = SecretRedactor()
        self._kept = ProjectList(project_id, FILENAME, "rules", Rule, "The saved permissions")

    def rules(self) -> list[Rule]:
        """The rules that hold now. Raises ``UnreadableError`` if nobody can read them."""
        now = datetime.now(UTC)
        return [rule for rule in self._kept.read() if rule.holds(now)]

    def add(self, rule: Rule) -> Rule:
        """Keep a rule. Whoever calls this has asked the person."""
        now = datetime.now(UTC)
        rule = rule.model_copy(update={"created_at": now})

        def with_it(rules: list[Rule]) -> list[Rule]:
            others = [
                r for r in rules
                if r.holds(now) and (r.words, r.folder) != (rule.words, rule.folder)
            ]  # fmt: skip
            if len(others) >= MAX_RULES:
                raise RuleError(
                    "There are too many saved permissions. Remove some: agentos permissions list"
                )
            return [*others, rule]

        self._kept.change(with_it, note=lambda: self._note("permission_rule_added", rule))
        return rule

    def remove(self, identifier: str) -> Rule:
        found = [rule for rule in self.rules() if rule.id == identifier]
        if not found:
            raise RuleError(f"No saved permission '{identifier}'. See agentos permissions list")
        self._kept.change(
            lambda rules: [rule for rule in rules if rule.id != identifier],
            note=lambda: self._note("permission_rule_removed", found[0]),
        )
        return found[0]

    def _note(self, action: str, rule: Rule, command: str | None = None) -> None:
        self.db.add(
            AuditLog(
                actor_type="user" if command is None else "system",
                actor_id=None,
                action=action,
                resource_type="permission_rule",
                resource_id=rule.id,
                result=rule.effect,
                metadata_json={
                    "project_id": self.project_id,
                    "task_id": self.task_id,
                    "rule": self._redactor.redact_text(rule.about()),
                    "command": self._redactor.redact_text(command or "")[:500],
                },
            )
        )
        self.db.commit()

    def uses(self) -> dict[str, int]:
        """How often each rule has answered for the person."""
        rows = (
            self.db.query(AuditLog.resource_id, func.count(AuditLog.id))
            .filter_by(resource_type="permission_rule", action="permission_rule_used")
            .group_by(AuditLog.resource_id)
        )
        return {key: count for key, count in rows}

    # -- answering -------------------------------------------------------------------------------

    def answer(
        self,
        params: dict[str, Any],
        root: str | Path,
        *,
        confirm: Callable[[], bool],
        choose: Callable[[list[Offer]], Offer | bool] | None,
        tell: Callable[[str], None],
    ) -> bool:
        """Answer a request that needs a yes: by a rule if one fits, else the person does."""
        call = call_of(params, Path(root))
        if call is None:
            return confirm()
        try:
            rules = self.rules()
        except UnreadableError as exc:
            tell(f"You are asked each time. {exc}")
            return confirm()
        rule = next(
            (r for effect in EFFECTS for r in rules if r.effect == effect and _concerns(r, call)),
            None,
        )
        if (
            rule is not None and rule.effect == "allow" and rule.folder is not None
            and any(_about_the_same_file(other, call) for other in rules)
        ):  # fmt: skip
            return confirm()  # "cat x" was refused, and this is "head x".
        if rule is not None and rule.effect != "ask":
            try:
                self._note("permission_rule_used", rule, call.command)
            except SQLAlchemyError as exc:
                self.db.rollback()
                log_event("permission_rule_not_noted", level="ERROR", component="permissions",
                          fields={"rule": rule.id, "error": type(exc).__name__})  # fmt: skip
                if rule.effect == "allow":
                    return confirm()  # A yes that leaves no trace is none.
            if rule.effect == "deny":
                tell(
                    f"Refused, as you wanted it for this project: {rule.about()} "
                    f"(agentos permissions remove {rule.id})"
                )
            return rule.effect == "allow"
        offers = self.offers(call) if rule is None else []  # "Always ask" was meant so.
        if choose is None or not offers:
            return confirm()
        chosen = choose(offers)
        if isinstance(chosen, bool):
            return chosen
        try:
            kept = self.add(chosen.rule)
        except (ControlError, UnreadableError, OSError, SQLAlchemyError) as exc:
            self.db.rollback()
            why = "the database is not ready" if isinstance(exc, SQLAlchemyError) else exc
            tell(f"Your answer counts this once, but it could not be saved: {why}")
        else:
            tell(
                f"Saved for this project until {kept.ends.astimezone():%d %b %Y}: "
                f"{MEANS[kept.effect]}, {kept.about()}. To take it back: "
                f"agentos permissions remove {kept.id}"
            )
        return chosen.rule.effect == "allow"

    def offers(self, call: Call) -> list[Offer]:
        """What can be answered once and for all. Often that is nothing but a no."""
        if without_typed_secrets(call.command)[1]:
            return []  # It holds a key, which must not be kept in a rule.
        if call.command.encode("utf-8", "replace").decode() != call.command:
            return []  # Half a character, which no file can hold.
        found: list[Offer] = []
        if (looks := call.looks) is not None:
            exact = Rule(effect="allow", words=list(looks.words))
            label = "Yes, and always exactly this command in this project, for 90 days"
            found.append(Offer(exact, label))
            if looks.reads_files:
                folder = _common_folder(looks.paths, listed=looks.words[0] == "ls")
                where = "" if folder == "." else f"in {_place(folder)} "
                label = f"Yes, and always reading files {where}of this project, for 90 days"
                found.append(Offer(Rule(effect="allow", folder=folder), label))
        parts = _parts(call.command)
        if parts is not None and len(parts) == 1 and len(parts[0]) <= MAX_WORDS:
            # Seen from the top of the project if possible: "cat a" in src/ is about src/a.
            never = Rule(effect="deny", words=list(looks.words) if looks else parts[0])
            label = "No, and never this command in this project, for 90 days"
            found.append(Offer(never, label))
        return found


def _common_folder(paths: Sequence[str], *, listed: bool) -> str:
    """The folder that all of them lie in. A folder whose names were asked for is one itself."""
    folders = [PurePosixPath(p) if listed else PurePosixPath(p).parent for p in paths]
    common = folders[0]
    while not all(folder.is_relative_to(common) for folder in folders):
        common = common.parent
    return common.as_posix()


def rule_from_words(effect: str, command: str, root: Path) -> Rule:
    """A rule that the person types. "Always" is only possible for what is offered as well."""
    chosen = next((item for item in EFFECTS if item == effect.lower()), None)
    if chosen is None:
        raise RuleError(f"Say deny, ask or allow, not '{effect}'.")
    if without_typed_secrets(command)[1]:
        raise RuleError("This command holds a key or password, so it is not saved.")
    if chosen == "allow":
        looks = only_looks(command, root)
        if looks is None:
            raise RuleError(
                "Only a command that shows something from this project can always be allowed, such "
                "as: cat README.md. Agents ask you about any other one each time."
            )
        return Rule(effect=chosen, words=list(looks.words))
    # The person can name a file by its full path. In the copy of a step it has another one.
    parts = _parts(command.replace(f"{root}/", ""))
    if parts is None or len(parts) != 1 or len(parts[0]) > MAX_WORDS:
        raise RuleError("Name one command, without ; or | or &&. For example: git push")
    return Rule(effect=chosen, words=parts[0])
