"""What the person sets for one project: settings, saved permissions and hooks.

The words are the same behind ``agentos config`` and behind ``/config``. Questions are asked at the
terminal; without one, or for an agent, nothing is changed that would allow more.
"""

from __future__ import annotations

import shlex
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from app.config import get_settings
from app.database.models import AuditLog, Project
from app.here import as_said_here
from app.inference.free_models import senior_names
from app.inference.schemas.capability import RoutingMode
from app.routing.switches import CODING_AGENTS
from app.security.display import visible
from app.security.policy_service import PolicyService
from app.security.private_json import ControlError, UnreadableError, refuse_agents
from app.security.project_settings import (
    _RANKS,
    DATA_CLASS_MEANS,
    LOCAL_ONLY_MEANS,
    NAMES,
    ProjectSettings,
    change_setting,
    forget_settings,
    is_wider,
    load_settings,
    plain_name,
    project_policy_with_status,
    read_value,
    this_window_leaves,
)
from app.services.hooks import (
    MOMENTS,
    USUAL_SECONDS,
    ProjectHooks,
    as_it_is,
    changed_files,
    new_hook,
    question_about,
)
from app.services.open_checks import OpenChecks
from app.services.saved_rules import MEANS, Offer, SavedRules, rule_from_words
from app.tui.commands import UsageError
from app.tui.prompt import TerminalPromptDriver
from app.workforce.permissions import PermissionMode

Say = Callable[[str], None]
PROBLEMS = (ControlError, UnreadableError)


def _driver() -> TerminalPromptDriver:
    return TerminalPromptDriver(stdin=sys.stdin, stdout=sys.stdout)


def ask_person(question: str) -> bool:
    """A yes that only a person at a terminal can give."""
    return _driver().confirm_ask(question)


def _need_person(what: str) -> None:
    refuse_agents()
    if not _driver().is_interactive():
        raise ControlError(f"Only a person at a terminal can {what}. Nothing was changed.")


# -- settings ------------------------------------------------------------------------------------


def _shown(value: Any) -> str:
    if isinstance(value, bool):
        return "on" if value else "off"
    return ", ".join(value) or "none" if isinstance(value, list) else str(value)


def setting_words() -> list[str]:
    """What can stand behind ``/config``."""
    return ["show", *(f"{word} {name}" for word in ("set", "unset") for name in NAMES)]


def show_settings(db: Session, project: Project | None, root: Path, say: Say) -> None:
    policy = PolicyService().load()
    project_id = project.id if project is not None else None
    settings, readable = load_settings(project_id)
    here, damaged = project_policy_with_status(project_id)
    say(f"Settings of {root.name} ({root})")
    if damaged:
        say("The general settings cannot be read, so nothing here allows more than usual.")
    if not readable:
        say("The settings of this project cannot be read, so the strict ones hold.")
        say("To begin anew: agentos config unset all")
    general = {
        "permission_mode": policy.permission_mode,
        "routing_mode": policy.routing_mode,
        "data_class": "not said yet, so treated as INTERNAL",
        "preferred_seniors": [],
        "seniors_only_review": get_settings().seniors_only_review,
        "strategy": get_settings().strategy,
        "free_first": get_settings().free_first,
    }
    for name in NAMES:
        own = getattr(settings, name)
        value = getattr(here, name) if name in _RANKS else own
        if own in (None, []):
            say(f"  {name}: {_shown(general[name])}, as everywhere")
        elif name in _RANKS and own != value:
            say(
                f"  {name}: {value}, as everywhere. {own} was set here, but you have made the "
                "general setting stricter since then."
            )
        else:
            say(f"  {name}: {_shown(value)}, for this project (elsewhere {_shown(general[name])})")
    if project is None:
        return
    for what, count, command in (
        ("saved permissions", lambda: len(SavedRules(db, project.id).rules()), "permissions"),
        ("hooks", lambda: len(ProjectHooks(db, project.id).all()), "hooks"),
    ):
        try:
            say(f"  {what}: {count()} (agentos {command} list)")
        except UnreadableError as exc:
            say(f"  {what}: {exc}")


def set_setting(db: Session, project: Project, name: str, text: str, say: Say) -> ProjectSettings:
    """Keep a setting for this project. It asks if agents could do more than before."""
    name = plain_name(name)
    value = read_value(name, text, [*CODING_AGENTS, *senior_names(db)])
    return _change(db, project, name, value, say)


def unset_setting(db: Session, project: Project, name: str, say: Say) -> ProjectSettings:
    if name.strip().lower() == "all":
        forget_settings(project.id, yes=ask_person)
        _note(db, project, "all", None)
        say("This project has no settings of its own any more.")
        return ProjectSettings(project_id=project.id)
    return _change(db, project, plain_name(name), None, say)


def _change(db: Session, project: Project, name: str, value: Any, say: Say) -> ProjectSettings:
    saved = change_setting(project.id, name, value, yes=ask_person)
    _note(db, project, name, value)
    if value is None:
        say(f"{name} is now as everywhere: see agentos config show")
        return saved
    say(f"{name} is {_shown(value)} for this project.")
    if value == "LOCAL_ONLY":
        say(LOCAL_ONLY_MEANS)
    if name == "data_class":
        say(DATA_CLASS_MEANS[value])
    return saved


def _note(db: Session, project: Project, name: str, value: Any) -> None:
    db.add(
        AuditLog(
            actor_type="user", actor_id=None, action="project_setting_changed",
            resource_type="project", resource_id=project.id, result=name[:50],
            metadata_json={"setting": name, "value": value},
        )
    )  # fmt: skip
    db.commit()


# -- saved permissions ---------------------------------------------------------------------------


def show_permissions(db: Session, project: Project | None, say: Say) -> None:
    if project is None:
        say("Nothing is saved for this folder yet.")
        return
    saved = SavedRules(db, project.id)
    rules = saved.rules()
    if not rules:
        say("No permissions are saved for this project. Agents ask you each time.")
        return
    uses = saved.uses()
    for rule in sorted(rules, key=lambda r: (list(MEANS).index(r.effect), r.created_at)):
        used = f"used {uses[rule.id]} times" if rule.id in uses else "not used yet"
        say(f"{rule.id}  {MEANS[rule.effect]}: {rule.about()}")
        say(f"          until {rule.ends.astimezone():%d %b %Y}, {used}")
    say("To take one back: agentos permissions remove <id>")


def add_permission(db: Session, project: Project, effect: str, command: str, say: Say) -> None:
    refuse_agents()
    rule = rule_from_words(effect, command, Path(project.root_path))
    if rule.effect != "deny":  # "Ask" can take the place of a "never".
        _need_person("allow more for later")
    if rule.effect == "allow":
        if not ask_person(
            f"Agents may always run this in this project, without asking you:\n  | {rule.about()}\n"
            "Allow it for 90 days?"
        ):
            raise ControlError("Nothing was saved.")
    kept = SavedRules(db, project.id).add(rule)
    say(f"Saved as {kept.id}: {MEANS[kept.effect]}, {kept.about()}")


def remove_permission(db: Session, project: Project, identifier: str, say: Say) -> None:
    saved = SavedRules(db, project.id)
    rule = next((r for r in saved.rules() if r.id == identifier), None)
    if rule is not None and rule.effect != "allow":
        _need_person("take back a no")
    removed = saved.remove(identifier)
    say(f"Removed: {MEANS[removed.effect]}, {removed.about()}")


def ask_about_call(
    question: str, offers: list[Offer], plain: Callable[[str], bool]
) -> Offer | bool:
    """Put a request to the person, with the answers that count for later ones as well."""
    driver = _driver()
    if not driver.can_show_menu():
        return plain(question)
    from app.tui.menu import Choice, choose, print_question
    from app.tui.stopping import stop_the_run

    print_question(question)
    choices = [
        Choice("no", "No", key="n"),
        Choice("yes", "Yes, this once", key="y"),
        # Its number alone only moves there: this answer counts for 90 days.
        *(Choice(str(n), offer.label, weighty=True) for n, offer in enumerate(offers)),
    ]
    answer = choose("", choices, on_stop=stop_the_run)
    label = next((choice.label for choice in choices if choice.value == answer), "No")
    sys.stdout.write(f"  → {label}\n")
    sys.stdout.flush()
    return offers[int(answer)] if answer is not None and answer.isdigit() else answer == "yes"


# -- hooks ---------------------------------------------------------------------------------------


def show_hooks(db: Session, project: Project | None, say: Say) -> None:
    hooks = ProjectHooks(db, project.id).all() if project is not None else []
    if not hooks:
        say("This project has no hooks. To add one: agentos hooks add <moment> -- <command>")
        for moment, meaning in MOMENTS.items():
            say(f"  {moment}: {meaning}")
        return
    for hook in hooks:
        say(f"{hook.id}  {hook.moment}: {hook.shown()}")
        with_what = "your own rights" if hook.own_rights else "in the sandbox"
        say(f"          at most {hook.seconds} seconds, {with_what}")
        if changed := changed_files(hook):
            say(f"          does not run, because this has changed: {changed[0]}")
            say(f"          to allow it again: agentos hooks confirm {hook.id}")


def add_hook(
    db: Session, project: Project, moment: str, command: list[str], say: Say, *,
    seconds: int = USUAL_SECONDS, own_rights: bool = False,
) -> None:  # fmt: skip
    _need_person("add a hook")
    hook = new_hook(moment, command, Path.cwd(), seconds=seconds, own_rights=own_rights)
    if not ask_person(question_about(hook)):
        raise ControlError("The hook was not added.")
    ProjectHooks(db, project.id).add(hook)
    say(f"Added as {hook.id}. To take it away: agentos hooks remove {hook.id}")


def confirm_hook(db: Session, project: Project, identifier: str, say: Say) -> None:
    hooks = ProjectHooks(db, project.id)
    hook = hooks.one(identifier)
    changed = changed_files(hook)
    if not changed:
        say("The files behind this hook are as you have allowed them.")
        return
    _need_person("allow a hook")
    now = as_it_is(hook)
    if not ask_person(
        f"This has changed since you allowed it: {', '.join(changed)}\n{question_about(hook)}"
        .replace("Add it?", "Run it as it is now?")
    ):
        raise ControlError("Nothing was changed. The hook does not run.")
    hooks.confirm(now)
    say("Allowed. It runs again.")


def remove_hook(db: Session, project: Project, identifier: str, say: Say) -> None:
    _need_person("remove a hook")
    hook = ProjectHooks(db, project.id).remove(identifier)
    say(f"Removed: {hook.moment}: {hook.shown()}")


# -- in the terminal -----------------------------------------------------------------------------


class ProjectControl:
    """Part of ``AgentOSTerminal``: ``/config``, ``/permissions``, and what they mean for it."""

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

    def _own_setting(self, name: str) -> str | None:
        """What this project has set for itself, as far as it holds."""
        project = self.project
        if project is None:
            return None
        paths = getattr(self.policy_service, "app_paths", None)
        if getattr(load_settings(project.id, app_paths=paths)[0], name) is None:
            return None
        policy, _damaged = project_policy_with_status(project.id, service=self.policy_service)
        return str(getattr(policy, name))

    def _follow_project(self, *names: str) -> None:
        """Begin with what holds in this project, or take over what was just changed."""
        project = self.project
        policy, _damaged = project_policy_with_status(
            project.id if project is not None else None, service=self.policy_service
        )
        now = self.orchestrator.permission_guard.mode.value
        if "permission_mode" in names and policy.permission_mode != now:
            self._mode_authority.set_mode(policy.permission_mode, actor="project_settings")
        if "routing_mode" in names:
            self.active_mode = RoutingMode(policy.routing_mode.lower())
            this_window_leaves(False)

    def _keep_to_policy(self) -> None:
        """The general setting can have been made stricter in another window meanwhile.

        What the person has chosen for this window alone stays, as long as the setting does.
        """
        now, _damaged = self.policy_service.load_with_status()
        before = getattr(self, "_policy_seen", None) or self.policy
        self._policy_seen = now
        mode = self.orchestrator.permission_guard.mode.value
        if is_wider("permission_mode", before.permission_mode, now.permission_mode) and is_wider(
            "permission_mode", mode, now.permission_mode
        ):
            self._follow_project("permission_mode")
            now_here = self.orchestrator.permission_guard.mode.value
            self._say(f"The general setting is stricter now. Here holds {now_here} from now on.")
        leaves = self.active_mode not in {RoutingMode.LOCAL, RoutingMode.LOCAL_ONLY}
        if leaves and is_wider("routing_mode", before.routing_mode, now.routing_mode):
            self._follow_project("routing_mode")
            self._say(f"The general setting is stricter now. Here holds "
                      f"{self.active_mode.value.upper()} from now on.")  # fmt: skip

    def _keep_to_project(self) -> None:
        """This window can be open for hours, and the project was made stricter meanwhile."""
        self._keep_to_policy()
        mode = self.orchestrator.permission_guard.mode.value
        own = self._own_setting("permission_mode")
        if own is not None and is_wider("permission_mode", mode, own):
            self._follow_project("permission_mode")
            self._say(f"This project is set to {own}, so that holds here from now on.")
        leaves = self.active_mode not in {RoutingMode.LOCAL, RoutingMode.LOCAL_ONLY}
        if leaves and self._own_setting("routing_mode") == "LOCAL_ONLY":
            self._follow_project("routing_mode")
            self._say("This project is set to LOCAL_ONLY, so that holds here from now on.")

    def _modes_here(self, order: tuple[PermissionMode, ...]) -> tuple[PermissionMode, ...]:
        """The modes that one key may choose. More than the project allows needs a real yes."""
        own = self._own_setting("permission_mode")
        if own is None:
            return order
        return tuple(m for m in order if not is_wider("permission_mode", m.value, own)) or (
            PermissionMode(own),
        )

    def _set_for_project(self, name: str, text: str) -> bool:
        """``/permission`` and ``/mode`` in a project with a setting of its own change that one."""
        own = self._own_setting(name)
        value = text.strip().upper().replace("-", "_")
        if own is None:
            return False
        if value not in _RANKS[name]:
            # A mode for this window only, or none at all.
            leaves = value.lower() in {mode.value for mode in RoutingMode} - {"local"}
            if name != "routing_mode" or own != "LOCAL_ONLY" or not leaves:
                return False
            self._error(
                as_said_here(
                    f"This project is set to LOCAL_ONLY, and {text} could leave this Mac. To "
                    "change that: /config unset routing_mode"
                )
            )
            return True
        self._change_config(
            name, lambda: set_setting(self.db, self.project, name, value, self._say)
        )
        return True

    def _change_config(self, name: str, change: Callable[[], Any]) -> None:
        try:
            change()
        except PROBLEMS as exc:
            self._error(exc)
            return
        changed = NAMES if name.lower() == "all" else (plain_name(name),)
        self._follow_project(*changed)  # What was not changed stays as it is in this window.

    def _cmd_config(self, argument: str) -> None:
        words = argument.split()
        what = words[0].lower() if words else "show"
        if what == "show" and len(words) <= 1:
            show_settings(self.db, self.project, self.project_root, self._say)
        elif what == "set" and len(words) >= 3:
            project = self.orchestrator.ensure_project()
            text = " ".join(words[2:])
            self._change_config(
                words[1], lambda: set_setting(self.db, project, words[1], text, self._say)
            )
        elif what == "unset" and len(words) == 2:
            project = self.orchestrator.ensure_project()
            self._change_config(
                words[1], lambda: unset_setting(self.db, project, words[1], self._say)
            )
        else:
            raise UsageError()

    def _cmd_permissions(self, argument: str) -> None:
        what, _, rest = argument.partition(" ")
        try:
            if what in {"", "list"}:
                show_permissions(self.db, self.project, self._say)
            elif what == "remove" and rest.strip():
                remove_permission(self.db, self._require_project(), rest.strip(), self._say)
            elif what in MEANS and rest.strip():
                project = self.orchestrator.ensure_project()
                add_permission(self.db, project, what, rest.strip(), self._say)
            else:
                raise UsageError()
        except PROBLEMS as exc:
            self._error(exc)


# -- checks outside of the sandbox -----------------------------------------------------------------


def let_check_out(db: Session, root: Path, name: str, say: Say, *, outside: bool) -> None:
    """One check of this project outside of the sandbox, or in it again."""
    from app.services.project_service import ensure_project
    from app.workspaces.verification import VerificationRunner

    known = {
        item.check_type: item.argv or shlex.split(item.command or "")
        for item in VerificationRunner(db).discover_commands(root)
    }
    aliases = {"tests": "unit_tests", "test": "unit_tests"}
    chosen = known.get(name) or known.get(aliases.get(name, ""))
    if not chosen:
        raise ControlError(
            f"Say which check: {', '.join(known)}." if known else "No checks are set up here."
        )
    shown = visible(shlex.join(chosen))
    if outside:
        _need_person("let a check run outside of the sandbox")
        question = (
            as_said_here(
                f"This check then runs with ALL YOUR RIGHTS on this Mac, also what an agent has "
                f"written into it:\n  | {shown}\n"
                "All your files, your keys and the internet. AgentOS still asks before each new "
                "version. It holds for exactly this command, in this project only.\n"
                "Let it run outside of the sandbox?"
            )
        )
        if not ask_person(question):
            raise ControlError("Nothing was changed. It stays in the sandbox.")
    OpenChecks(db, ensure_project(db, root).id).change(chosen, outside=outside)
    say(f"{shown}: runs {'outside of' if outside else 'in'} the sandbox from now on.")
