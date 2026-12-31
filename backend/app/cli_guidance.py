"""``agentos rules``, ``skills`` and ``profiles``: how the person wants work to be done."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import typer

from app.services import profiles, skills
from app.services.profiles import ProfileError
from app.services.skills import SkillError
from app.tui import guidance
from app.tui.prompt import TerminalPromptDriver

rules_app = typer.Typer(help="Rules that a project brings along (AGENTS.md), and who follows them")
skills_app = typer.Typer(help="Skills: texts that say how one kind of work is done")
profiles_app = typer.Typer(help="Your own words and preferences for planning, making or reviewing")


@contextmanager
def _plain_errors() -> Iterator[None]:
    from app.cli import _fail

    try:
        yield
    except (SkillError, ProfileError) as exc:
        _fail(exc)


def _only_a_person() -> None:
    """Refuse it to an agent, and note that. The commands in ``app.cli`` do the same."""
    from app import cli

    cli._only_a_person("change what models are told about the project")


def _here() -> tuple[guidance.Say, Path, str]:
    """How to print, the folder of the project, and its ID."""
    from app.cli import _resolve_active_project, _say, db

    project = _resolve_active_project(db())
    return _say, Path(project.root_path), project.id


@rules_app.command("show")
def rules_show() -> None:
    """Show the rules of this project, and whether models may follow them."""
    guidance.show_rules(*_here())


@rules_app.command("allow")
def rules_allow(
    file: str = typer.Argument("", help="For example src/AGENTS.md; all of them if left out"),
) -> None:
    """Read the rules of this project and let models follow them. Asked again if they change."""
    with _plain_errors():
        guidance.change_rules(*_here(), file, allow=True, ways="agentos rules show")


@rules_app.command("refuse")
def rules_refuse(
    file: str = typer.Argument("", help="For example src/AGENTS.md; all of them if left out"),
) -> None:
    """Give the rules of this project to no model."""
    _only_a_person()
    with _plain_errors():
        guidance.change_rules(*_here(), file, allow=False, ways="agentos rules show")


@skills_app.command("list")
def skills_list() -> None:
    """List your skills and those of this project."""
    guidance.list_skills(*_here(), allow="agentos skills allow")


@skills_app.command("show")
def skills_show(name: str) -> None:
    """Show all of a skill's text."""
    say, root, project_id = _here()
    with _plain_errors():
        guidance.show_skill(say, guidance.find_skill(root, name), project_id)


@skills_app.command("add")
def skills_add(
    folder: Path = typer.Argument(..., help="A folder with a SKILL.md in it"),  # noqa: B008
) -> None:
    """Copy a skill into your own folder, after you have read it."""
    from app.cli import _fail, _say

    source = folder.expanduser()
    if not source.is_dir():
        _fail(f"{source} is no folder. Name the folder that holds the SKILL.md.", code=2)
    with _plain_errors():
        skill = skills.read_skill(source.resolve(), own=False)
        if skill.others:
            _say(f"Beside its text it has: {', '.join(skill.others)}")
        question = f"Copy the skill {skill.name} into your own skills?"
        if not guidance.ask_about(_say, "it", skill.whole, question):
            _fail("Nothing was copied. It needs your yes at a terminal.", code=2)
        target = skills.add(skill)
    _say(f"Added. Use it with /skill {skill.name} <what you want done>. It lies in {target}")


@skills_app.command("remove")
def skills_remove(name: str) -> None:
    """Take one of your own skills out of use."""
    from app.cli import _fail, _say

    _only_a_person()
    if not TerminalPromptDriver().confirm_ask(f"No longer use your skill {name}?"):
        _fail("Not removed: it needs a yes at the terminal.", code=2)
    with _plain_errors():
        kept = skills.remove(name)
    _say(f"{name} is not used any more. If you want it back, a copy lies in {kept}")


@skills_app.command("allow")
def skills_allow(name: str) -> None:
    """Read a skill that came with this project, and let models use it."""
    say, root, project_id = _here()
    with _plain_errors():
        guidance.allow_skill(say, project_id, guidance.find_skill(root, name))


@skills_app.command("refuse")
def skills_refuse(name: str) -> None:
    """Do not use a skill that came with this project."""
    _only_a_person()
    say, root, project_id = _here()
    with _plain_errors():
        guidance.refuse_skill(say, project_id, guidance.find_skill(root, name))


@profiles_app.command("list")
def profiles_list() -> None:
    """List your profiles, and which one is in use for what."""
    from app.cli import _say

    found, wrong = profiles.all_profiles()
    in_use = profiles.in_use()
    if not found and not wrong:
        _say(
            f"No profiles yet. Write one as a file such as {profiles.folder() / 'careful.md'}:\n\n"
            "---\nname: careful\nfor: review\nprefer: codex\n---\n"
            "Look for missing error handling first.\n\n"
            "for is plan, make or review. prefer is a provider or a model and can be left out."
        )
    for item in found:
        roles = [role for role in item.roles if in_use.get(role) == item]
        state = f"in use for {', '.join(roles)}" if roles else f"for {', '.join(item.roles)}"
        prefer = f", prefers {item.prefer}" if item.prefer else ""
        _say(f"{item.name}  ({state}{prefer})", style="bold" if roles else "")
    for line in wrong:
        _say(f"Cannot be used: {line}", style="yellow")


@profiles_app.command("show")
def profiles_show(name: str) -> None:
    """Show a profile."""
    from app.cli import _say

    with _plain_errors():
        item = profiles.get(name)
    _say(f"{item.name}: for {', '.join(item.roles)}", style="bold")
    if item.prefer:
        _say(f"Prefers {item.prefer}, if it may do the step and has quota left.")
    if item.text:
        _say(item.text)


@profiles_app.command("use")
def profiles_use(name: str) -> None:
    """Use a profile from now on, in every project."""
    from app.cli import _say

    _only_a_person()
    with _plain_errors():
        item = profiles.use(name)
    _say(f"{item.name} is in use for: {', '.join(item.roles)}. To stop: agentos profiles off")
    if item.prefer:
        _say(
            f"{item.prefer} comes first where it may do the step. What is switched off, used up, "
            "not free or not allowed to see a file stays left out."
        )


@profiles_app.command("off")
def profiles_off() -> None:
    """Use no profile any more. The files stay."""
    from app.cli import _say

    _only_a_person()
    ended = profiles.off()
    _say(f"No longer in use: {', '.join(ended)}" if ended else "No profile was in use.")
