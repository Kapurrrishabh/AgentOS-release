"""``agentos config``, ``permissions``, ``hooks`` and ``workflow``: what holds for one project.

What they do stands in ``app/tui/project_control.py``, which the terminal uses as well.
"""

from __future__ import annotations

import shlex
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy.orm import Session

from app.database.models import Project
from app.security.private_json import ControlError, UnreadableError
from app.services.hooks import MAX_SECONDS, USUAL_SECONDS
from app.services.project_service import ensure_project, find_project
from app.tui import project_control as control
from app.workforce.own_workflows import EXAMPLE, id_of, workflow_from_file
from app.workforce.workflows import WorkflowEngine, WorkflowTemplate

config_app = typer.Typer(help="Settings for this project only")
permissions_app = typer.Typer(help="Saved answers to what agents ask in this project")
hooks_app = typer.Typer(help="Commands of yours that run at fixed moments in this project")
workflow_app = typer.Typer(help="Workflows for this project, built in and your own")


def register(app: typer.Typer) -> None:
    app.add_typer(config_app, name="config")
    app.add_typer(permissions_app, name="permissions")
    app.add_typer(hooks_app, name="hooks")
    app.add_typer(workflow_app, name="workflow")


def _here(*, create: bool = False) -> tuple[Session, Project | None, Path]:
    from app import cli  # It imports this module.

    session, root = cli.db(), cli._project_root()
    return session, ensure_project(session, root) if create else find_project(session, root), root


def _used() -> tuple[Session, Project]:
    """The project of this folder, which has to be known already."""
    from app import cli

    session = cli.db()
    return session, cli._current_project(session)


def _say(message: str) -> None:
    from app import cli

    cli._say(message)


@contextmanager
def _in_plain_words() -> Iterator[None]:
    """End with the reason and what to do, not with a traceback."""
    from app import cli

    try:
        yield
    except (ControlError, UnreadableError) as exc:
        cli._fail(exc)


# -- settings ------------------------------------------------------------------------------------


def _only_a_person(what: str) -> None:
    """Refuse it to an agent, and note that. The commands in ``app.cli`` do the same."""
    from app import cli

    cli._only_a_person(what)


@config_app.command("show")
def config_show() -> None:
    """Show what holds in this project, and where that comes from."""
    session, project, root = _here()
    control.show_settings(session, project, root, _say)


@config_app.command("set")
def config_set(
    name: Annotated[
        str,
        typer.Argument(
            help="permission_mode, routing_mode, data_class, preferred_seniors, "
            "seniors_only_review, strategy or free_first"
        ),
    ],
    value: Annotated[
        list[str], typer.Argument(help="For example LOCAL_ONLY, or codex,copilot")
    ],
) -> None:
    """Set something for this project only. Asks you if agents could do more than before."""
    with _in_plain_words():
        _only_a_person("change the settings of a project")
        session, project, _root = _here(create=True)
        assert project is not None
        control.set_setting(session, project, name, " ".join(value), _say)


@config_app.command("unset")
def config_unset(
    name: str = typer.Argument(..., help="The setting, or: all"),
) -> None:
    """Take a setting of this project away, so that the general one holds again."""
    with _in_plain_words():
        _only_a_person("change the settings of a project")
        session, project = _used()
        control.unset_setting(session, project, name, _say)


# -- saved permissions ---------------------------------------------------------------------------


@permissions_app.command("list")
def permissions_list() -> None:
    """List the saved answers of this project, until when they hold and how often they were used."""
    session, project, _root = _here()
    with _in_plain_words():
        control.show_permissions(session, project, _say)


@permissions_app.command("add")
def permissions_add(
    effect: Annotated[str, typer.Argument(help="deny, ask or allow")],
    command: Annotated[list[str], typer.Argument(help="After --, for example: -- git push")],
) -> None:
    """Save an answer for a command: never, always ask, or always allow if it only shows files."""
    # One word can be the whole command in quotes: "git push" means what git push means.
    typed = command[0] if len(command) == 1 else shlex.join(command)
    with _in_plain_words():
        _only_a_person("save an answer for later")
        session, project, _root = _here(create=True)
        assert project is not None
        control.add_permission(session, project, effect, typed, _say)


@permissions_app.command("remove")
def permissions_remove(
    identifier: str = typer.Argument(..., metavar="ID", help="From: agentos permissions list"),
) -> None:
    """Take a saved answer back. Agents then ask you again."""
    with _in_plain_words():
        session, project = _used()
        control.remove_permission(session, project, identifier, _say)


# -- hooks ---------------------------------------------------------------------------------------


@hooks_app.command("list")
def hooks_list() -> None:
    """List the hooks of this project, or the moments at which one can run."""
    session, project, _root = _here()
    with _in_plain_words():
        control.show_hooks(session, project, _say)


@hooks_app.command("add")
def hooks_add(
    moment: Annotated[
        str,
        typer.Argument(
            help="before_change, after_change, before_merge, after_merge or step_failed"
        ),
    ],
    command: Annotated[
        list[str], typer.Argument(help="After --, for example: -- ~/bin/check.sh")
    ],
    seconds: Annotated[
        int,
        typer.Option("--seconds", min=1, max=MAX_SECONDS, help="How long it may take."),
    ] = USUAL_SECONDS,
    own_rights: Annotated[
        bool,
        typer.Option(
            "--own-rights",
            help="Not only the copy of the project: all your files, your keys and the internet.",
        ),
    ] = False,
) -> None:
    """Run a command of yours at a fixed moment. You see it and confirm it first."""
    with _in_plain_words():
        _only_a_person("add a command that AgentOS runs")
        session, project, _root = _here(create=True)
        assert project is not None
        control.add_hook(session, project, moment, list(command), _say, seconds=seconds,
                         own_rights=own_rights)  # fmt: skip


@hooks_app.command("confirm")
def hooks_confirm(
    identifier: str = typer.Argument(..., metavar="ID", help="From: agentos hooks list"),
) -> None:
    """Allow a hook again after the file behind it has changed."""
    with _in_plain_words():
        session, project = _used()
        control.confirm_hook(session, project, identifier, _say)


@hooks_app.command("remove")
def hooks_remove(
    identifier: str = typer.Argument(..., metavar="ID", help="From: agentos hooks list"),
) -> None:
    """Take a hook away."""
    with _in_plain_words():
        session, project = _used()
        control.remove_hook(session, project, identifier, _say)


# -- workflows -----------------------------------------------------------------------------------


def _show_workflow(template: WorkflowTemplate) -> None:
    _say(f"{template.id}: {template.name}{' (yours)' if template.custom else ''}")
    _say(f"  {template.plan_summary}")
    names = {step.step_id: step.name for step in template.steps}
    for number, step in enumerate(template.steps, 1):
        after = ", ".join(names.get(key, key) for key in step.depends_on)
        _say(f"  {number}. {step.name} ({step.role.value}){f', after {after}' if after else ''}")
        _say(f"     {step.description}")


@workflow_app.command("list")
def workflow_list() -> None:
    """List all workflows. Your own ones stand last."""
    session, _project, root = _here()
    for item in WorkflowEngine(session, project_root=root).list_workflows():
        mark = " (yours)" if item.custom else ""
        _say(f"{item.id}{mark}: {' → '.join(step.name for step in item.steps)}")


@workflow_app.command("show")
def workflow_show(name: str = typer.Argument(..., help="From: agentos workflow list")) -> None:
    """Show the steps of a workflow, who does them and what they wait for."""
    session, _project, root = _here()
    template = WorkflowEngine(session, project_root=root).get_workflow(id_of(name))
    with _in_plain_words():
        if template is None:
            raise ControlError(f"There is no workflow '{name}'. See agentos workflow list")
        _show_workflow(template)


@workflow_app.command("new")
def workflow_new(
    name: str = typer.Argument(..., help="For example release-notes"),
    file: Annotated[
        Path | None, typer.Argument(help="A small TOML or JSON file with the steps")
    ] = None,
) -> None:
    """Keep a workflow of your own from a file. Without a file it shows you an example."""
    if file is None:
        _say(f"Write the steps into a file, for example steps.toml:\n\n{EXAMPLE}")
        _say(f"Then: agentos workflow new {name} steps.toml")
        raise typer.Exit(code=2)
    with _in_plain_words():
        _only_a_person("keep a workflow")
        template = workflow_from_file(name, file.expanduser())
        session, _project, root = _here(create=True)
        try:
            WorkflowEngine(session, project_root=root).save_custom_workflow(
                template, approved=True
            )
        except ValueError as exc:
            raise ControlError(str(exc)) from exc
        _show_workflow(template)
        _say(f'Saved for this project. Use it: agentos workflow run {template.id} "<your wish>"')


@workflow_app.command("run")
def workflow_run(
    name: str = typer.Argument(..., help="From: agentos workflow list"),
    wish: str = typer.Argument(..., help="What to do, in your own words"),
    agent: str | None = typer.Option(
        None, "--agent", help="Coding agent for senior steps: antigravity, copilot or codex"
    ),
    scope: str | None = typer.Option(
        None, "--scope", help="Files the steps may change, for example src/,tests/"
    ),
) -> None:
    """Work on a wish with this workflow, like agentos run --workflow."""
    from app import cli

    _only_a_person("give AgentOS work")
    code = cli._terminal().run_objective(wish, agent=agent, scope=scope, workflow_id=id_of(name))
    if code:
        raise typer.Exit(code=code)


@workflow_app.command("remove")
def workflow_remove(name: str = typer.Argument(..., help="One of your own workflows")) -> None:
    """Take one of your own workflows away. Built-in ones stay."""
    with _in_plain_words():
        session, _project, root = _here()
        try:
            gone = WorkflowEngine(session, project_root=root).remove_custom_workflow(id_of(name))
        except ValueError as exc:
            raise ControlError(str(exc)) from exc
        _say(f"Removed: {gone.id}. Work that was planned with it goes on.")

