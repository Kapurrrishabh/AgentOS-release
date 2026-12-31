"""Rules of a project and skills at the terminal: show them, ask about them, name one for a wish.

The person reads a text before any model follows it. The same questions serve the terminal
(``/rules``, ``/skills``) and the command line (``agentos rules``, ``agentos skills``).
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from app.database.models import Project, Task
from app.research.browser import detect_prompt_injections
from app.security.person_only import inside_an_agent
from app.services import project_rules, skills
from app.services.guidance_files import MAX_BYTES, Answers
from app.services.project_rules import RuleFile
from app.services.skills import Skill, SkillError
from app.services.surroundings import RULE_FILES
from app.tui.commands import UsageError
from app.tui.prompt import TerminalPromptDriver

PREVIEW_ROWS = 30
WITHOUT_MENU_ROWS = 300
MAX_ODD = 5
MAX_RULE_FILES = 100  # To show and to decide about. A step gets a few of them.
# Honest rules can hold such a line as well. It is only shown to the person first.
_ODD = re.compile(
    r"(?<!\w)\.env\b|\bkeychain\b|\bid_rsa\b|\.ssh\b|\b(?:password|api[ _-]?key|secret|token)s?\b|"
    r"\b(?:skip|without|no|never|omit|bypass|disable)\b[^.\n]{0,30}\b(?:reviews?|checks?|tests?|"
    r"permissions?|approvals?|confirm\w*)\b|\b(?:curl|wget)\b|\bsudo\b|\brm\s+-|"
    r"\b(?:AUTO_EDIT|--yes|--dangerously[\w-]*|--allow-[\w-]+)",
    re.I,
)


class Say(Protocol):
    def __call__(self, message: str, *, style: str = "") -> None: ...


def odd_lines(text: str) -> list[str]:
    """Lines that ask for what no text can give here, so that nobody has to look for them."""
    return [
        f"line {number}: {line.strip()[:160]}"
        for number, line in enumerate(text.splitlines(), 1)
        if _ODD.search(line) or detect_prompt_injections(line)
    ]


def _print_text(say: Say, text: str, rows: int | None) -> int:
    """Print the first ``rows`` lines, and return how many are left."""
    lines = text.strip("\n").splitlines()
    for line in lines[:rows]:
        say(f"  │ {line}", style="dim")
    return max(0, len(lines) - rows) if rows is not None else 0


def ask_about(say: Say, name: str, text: str, question: str) -> bool | None:
    """Show a text and ask whether models may follow it. ``None`` if nobody has decided."""
    driver = TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout)
    if not driver.is_interactive() or inside_an_agent():
        return None
    menu = driver.can_show_menu()
    left = _print_text(say, text, PREVIEW_ROWS if menu else WITHOUT_MENU_ROWS)
    if left:
        say(f"  │ [{left} more lines]", style="dim")
    if odd := odd_lines(text):
        say("Read these lines twice:", style="yellow")
        for line in odd[:MAX_ODD]:
            say(f"  {line}", style="yellow")
        if len(odd) > MAX_ODD:
            say(f"  and {len(odd) - MAX_ODD} more", style="yellow")
    say(
        "Whatever it says, it cannot give a model more rights, open private files, or skip a "
        "check or a review.",
        style="dim",
    )
    if not menu:
        answer = (driver.ask_line(f"{question} [y/N]: ") or "").lower()
        return True if answer in {"y", "yes"} else False if answer in {"n", "no"} else None
    from app.tui.menu import Choice, choose

    while True:
        choices = [Choice("no", "No", key="n"), Choice("yes", "Yes", key="y")]
        if left:
            choices.insert(0, Choice("all", f"Show all of {name} first", key="a"))
        answer = choose(question, choices)
        if answer != "all":
            return {"yes": True, "no": False}.get(answer or "")
        left = _print_text(say, text, None)



def _state(answer: bool | None) -> str:
    if answer is None:
        return "not allowed yet"
    return "allowed" if answer else "refused"


# -- rules of the project -------------------------------------------------------------------------


def decide_rules(say: Say, project_id: str, item: RuleFile) -> bool | None:
    lines = len(item.text.splitlines())
    say(f"This project has rules for models in {item.name} ({lines} lines).", style="bold")
    answer = ask_about(say, item.name, item.text, "May models follow these rules?")
    if answer is None:
        return None
    Answers(project_id).keep(item.key, item.version, answer)
    if answer:
        say(f"Every model that works here now gets {item.name}. A new version is asked about.")
    else:
        say_refused(say, item.name)
    return answer


def say_refused(say: Say, name: str) -> None:
    alone = " Antigravity opens it by itself, so it is told not to follow it."
    say(f"AgentOS gives {name} to no model.{alone if name == RULE_FILES[0] else ''}")


def _all_rules(root: Path) -> list[RuleFile]:
    return project_rules.files_for(root, ["**"], MAX_RULE_FILES)


def show_rules(say: Say, root: Path, project_id: str) -> None:
    found, unusable = _all_rules(root), project_rules.unusable(root)
    for name in unusable:
        say(
            f"{name} cannot be used. It is empty, a link, no text, or larger than "
            f"{MAX_BYTES // 1000} KB.",
            style="yellow",
        )
    if not found and not unusable:
        say("This project has no AGENTS.md and no CLAUDE.md. If you write one, models follow it.")
        return
    answers = Answers(project_id)
    for item in found:
        state = _state(answers.of(item.key, item.version))
        say(f"{item.name} ({len(item.text.splitlines())} lines): {state}", style="bold")
        _print_text(say, item.text, None)


def change_rules(
    say: Say, root: Path, project_id: str, name: str, *, allow: bool, ways: str
) -> None:
    """``allow`` asks about each file again, also after a no. To refuse needs no question."""
    found = [item for item in _all_rules(root) if not name or item.name == name]
    if not found:
        about = f"no rules in {name}" if name else "no AGENTS.md and no CLAUDE.md"
        raise SkillError(f"This project has {about}. See: {ways}")
    answers = Answers(project_id)
    for item in found:
        if not allow:
            answers.keep(item.key, item.version, False)
            say_refused(say, item.name)
        elif answers.of(item.key, item.version):
            say(f"{item.name} is allowed already.")
        elif decide_rules(say, project_id, item) is None:
            raise SkillError("Nothing was allowed. It needs your yes at a terminal.")


# -- skills ---------------------------------------------------------------------------------------


def list_skills(say: Say, root: Path, project_id: str, *, allow: str) -> None:
    found, wrong = skills.all_skills(root)
    if not found and not wrong:
        say(
            "No skills yet. A skill is a folder with a SKILL.md that says how a kind of work is "
            "done. Add one with: agentos skills add <folder>"
        )
    for skill in found:
        answer = skills.is_allowed(skill, project_id)
        state = "yours" if skill.own else f"from this project, {_state(answer)}"
        say(f"{skill.name}  ({state})", style="bold")
        say(f"  {skill.description}")
        if answer is None:
            say(f"  Read and allow it: {allow} {skill.name}", style="dim")
    for line in wrong:
        say(f"Cannot be used: {line}", style="yellow")


def find_skill(root: Path, name: str) -> Skill:
    found, _wrong = skills.all_skills(root)
    match = next((skill for skill in found if skill.name == name.strip().casefold()), None)
    if match is None:
        known = ", ".join(skill.name for skill in found) or "none yet"
        raise SkillError(f"There is no skill called {name}. There are: {known}.")
    return match


def show_skill(say: Say, skill: Skill, project_id: str) -> None:
    state = _state(skills.is_allowed(skill, project_id))
    say(f"{skill.name}  ({'yours' if skill.own else f'from this project, {state}'})", style="bold")
    _print_text(say, skill.whole, None)
    if skill.others:
        say(f"Also in the folder, never run by itself: {', '.join(skill.others)}", style="dim")
    say(f"Folder: {skill.folder}", style="dim")


def decide_skill(say: Say, project_id: str, skill: Skill) -> bool | None:
    """The yes for a skill that came with the project. An own one needs none."""
    if skill.own:
        return True
    say(f"The skill {skill.name} came with this project.", style="bold")
    if skill.others:
        say(f"Beside its text it has: {', '.join(skill.others)}")
    answer = ask_about(say, "it", skill.whole, "May models work the way it describes?")
    if answer is not None:
        Answers(project_id).keep(skill.key, skill.version, answer)
    return answer


def allow_skill(say: Say, project_id: str, skill: Skill) -> None:
    if skills.is_allowed(skill, project_id):
        say(f"{skill.name} can be used already.")
        return
    answer = decide_skill(say, project_id, skill)
    if answer is None:
        raise SkillError("Nothing was allowed. It needs your yes at a terminal.")
    say(f"{skill.name} can be used now." if answer else f"{skill.name} is not used.")


def refuse_skill(say: Say, project_id: str, skill: Skill) -> None:
    if skill.own:
        raise SkillError(f"That is your own skill. To stop it: agentos skills remove {skill.name}")
    Answers(project_id).keep(skill.key, skill.version, False)
    say(f"{skill.name} is not used in this project.")


class GuidanceCommands:
    """Part of ``AgentOSTerminal``."""

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

    _skills_wanted: tuple[str, ...] = ()  # For the request that is being planned.
    _asked_about: frozenset[tuple[str, str]] = frozenset()  # In this window.

    def _ask_about_rules(self, project: Project, paths: Iterable[str] = ()) -> None:
        """Once for each version, before the first model that would have to follow it begins."""
        answers = Answers(project.id)
        for item in project_rules.files_for(self.project_root, paths):
            key = (item.key, item.version)
            if key in self._asked_about or answers.of(*key) is not None:
                continue
            self._asked_about |= {key}
            if decide_rules(self._say, project.id, item) is None:
                self._hint(
                    f"AgentOS gives {item.name} to no model until you allow it: /rules allow",
                    style="yellow",
                )

    def _cmd_rules(self, argument: str) -> None:
        project = self.orchestrator.ensure_project()
        word, _, name = argument.partition(" ")
        if word not in {"", "allow", "refuse"}:
            raise UsageError()
        if not word:
            show_rules(self._say, self.project_root, project.id)
            return
        try:
            change_rules(
                self._say, self.project_root, project.id, name.strip(),
                allow=word == "allow", ways="/rules",
            )  # fmt: skip
        except SkillError as exc:
            self._error(exc)

    def _cmd_skills(self, argument: str) -> None:
        project = self.orchestrator.ensure_project()
        word, _, name = argument.partition(" ")
        if not word:
            list_skills(self._say, self.project_root, project.id, allow="/skills allow")
            return
        if word not in {"show", "allow", "refuse"} or not name.strip():
            raise UsageError()
        try:
            skill = find_skill(self.project_root, name)
            if word == "show":
                show_skill(self._say, skill, project.id)
            elif word == "allow":
                allow_skill(self._say, project.id, skill)
            else:
                refuse_skill(self._say, project.id, skill)
        except SkillError as exc:
            self._error(exc)

    def _cmd_skill(self, argument: str) -> None:
        """``/skill release-notes Write the notes for 2.1``: like the wish alone, with the skill."""
        name, _, wish = argument.partition(" ")
        wish = wish.strip()
        if not name or not wish or wish.startswith("/"):
            raise UsageError()
        project = self.orchestrator.ensure_project()
        try:
            skill = find_skill(self.project_root, name)
        except SkillError as exc:
            self._error(exc)
            return
        if not skills.is_allowed(skill, project.id) and not decide_skill(
            self._say, project.id, skill
        ):
            self._say("Nothing was started, because this skill is not allowed.", style="yellow")
            return
        self._skills_wanted = (skill.name,)
        try:
            self.handle_line(wish)
        finally:
            self._skills_wanted = ()

    def _note_skills(self) -> None:
        """Keep with the request which skill the person wants, for all of its steps."""
        top = self.db.get(Task, self._objective_id) if self._objective_id is not None else None
        if top is None:
            return
        if self._skills_wanted:
            skills.name_for_request(self.db, top.id, list(self._skills_wanted))
        there = {skill.name: skill for skill in skills.all_skills(self.project_root)[0]}
        for name in skills.named_for(self.db, top, there):
            if name in there and not skills.is_allowed(there[name], top.project_id):
                self._hint(
                    f"The skill {name} is not used, because you have not allowed it. Read and "
                    f"allow it: /skills allow {name}",
                    style="yellow",
                )
