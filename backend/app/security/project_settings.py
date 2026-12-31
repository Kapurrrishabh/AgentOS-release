"""What the person has set for one project only, and how it goes together with the policy.

The policy (``policy_service.py``) holds for everything. A project can be stricter, for example
``LOCAL_ONLY`` because it is confidential. It is only less strict if the person said so at the
terminal, and only as long as the policy is not made stricter after that.

The settings lie in the app data of the project. A file in the project's own folder could come from
a stranger, or from an agent, so nothing there is ever read as a setting.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import get_settings
from app.here import as_said_here
from app.paths import AppPaths, ProjectStatePathError, resolve_project_state_dir
from app.security.policy_config import (
    _PERMISSION_RANK,
    PermissionModeLiteral,
    PolicyConfig,
    RoutingModeLiteral,
)
from app.security.policy_service import PolicyService
from app.security.private_json import (
    ControlError,
    UnreadableError,
    one_at_a_time,
    read_private,
    refuse_agents,
    write_private,
)

FILENAME = "settings.json"
_RANKS: dict[str, dict[str, int]] = {
    "permission_mode": _PERMISSION_RANK,
    "routing_mode": {"LOCAL_ONLY": 0, "FREE_ONLY": 1},
}
NAMES = (
    "permission_mode", "routing_mode", "data_class", "preferred_seniors", "seniors_only_review",
    "strategy", "free_first",
)  # fmt: skip
_ON_OR_OFF = frozenset({"seniors_only_review", "free_first"})
STRATEGIES = ("auto", "tree", "hybrid", "senior", "ladder")
# From what stays on this Mac to what anybody may read. What each means: ``data_policy.py``.
DATA_CLASSES = ("SECRET", "CONFIDENTIAL", "INTERNAL", "PUBLIC")
DATA_CLASS_MEANS = {
    "PUBLIC": "Free models on the internet may read this project. A request that sounds private, "
    "and private files, stay away from them all the same.",
    "INTERNAL": as_said_here(
        "Your own accounts (Codex, Copilot, Antigravity) and models on this Mac may read "
        "this project. A free model on the internet gets it only for a request that you allow."
    ),
    "CONFIDENTIAL": as_said_here(
        "Only your own accounts and models on this Mac may read this project."
    ),
    "SECRET": as_said_here(
        "Nothing of this project leaves this Mac. Only models of Ollama can work on it."
    ),
}
FREE_FIRST_MEANS = (
    "AgentOS then gives whole tasks of this project to a strong free model on the internet by "
    "itself, with the files of the project, if the project is PUBLIC. People at the provider may "
    "read that. AgentOS keeps back what it recognises as private by its words, and it misses many "
    "reports of security holes in plain sentences. For one of those: /strategy senior first. Do "
    "you want that?"
)
LOCAL_ONLY_MEANS = (
    as_said_here(
        "Free models and API models at senior level now run on this Mac only. Codex, Copilot and "
        "Antigravity still send what they read to their own services. To work without one of them: "
        "agentos providers disable <name>. A web search that you have allowed still gets your "
        "question."
    )
)


class SettingsError(ControlError):
    pass


class ProjectSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    project_id: str
    permission_mode: PermissionModeLiteral | None = None
    routing_mode: RoutingModeLiteral | None = None
    # Who may read this project. ``None``: the person has not said it yet.
    data_class: Literal["PUBLIC", "INTERNAL", "CONFIDENTIAL", "SECRET"] | None = None
    # Who is asked first, if several seniors can do a step. It allows nobody anything.
    preferred_seniors: list[str] = Field(default_factory=list, max_length=20)
    seniors_only_review: bool | None = None
    # Who does the work here. It allows nobody anything, it only says how much is handed out.
    strategy: Literal["auto", "tree", "hybrid", "senior", "ladder"] | None = None
    # Whether a strong free model may begin by itself, if AgentOS chooses who does the work.
    free_first: bool | None = None
    # For each setting that allows more than the policy: what the policy said when the person
    # agreed to that. A policy that is stricter by now was not what the yes was about.
    agreed_beyond: dict[str, str] = Field(default_factory=dict)


# Nobody knows what stood there. It can have been "nothing leaves this Mac".
_UNREADABLE = {
    "permission_mode": "ASK", "routing_mode": "LOCAL_ONLY", "data_class": "SECRET",
}  # fmt: skip


def _file(project_id: str, app_paths: AppPaths | None, *, create: bool = False) -> Path:
    return resolve_project_state_dir(project_id, app_paths=app_paths, create=create) / FILENAME


def read_settings(project_id: str, *, app_paths: AppPaths | None = None) -> ProjectSettings:
    """Raises ``UnreadableError`` if there are settings that nobody can read."""
    try:
        data = read_private(_file(project_id, app_paths))
    except ProjectStatePathError as exc:
        raise UnreadableError(str(exc)) from exc
    if data is None:
        return ProjectSettings(project_id=project_id)
    try:
        found = ProjectSettings.model_validate(data)
    except ValidationError as exc:
        raise UnreadableError("The settings of this project are damaged") from exc
    if found.project_id != project_id:
        raise UnreadableError("These settings belong to another project")
    return found


def load_settings(
    project_id: str | None, *, app_paths: AppPaths | None = None
) -> tuple[ProjectSettings, bool]:
    """The settings, and whether they could be read. If not, the strict ones take their place."""
    if project_id is None:
        return ProjectSettings(project_id=""), True
    try:
        return read_settings(project_id, app_paths=app_paths), True
    except UnreadableError:
        return ProjectSettings(project_id=project_id, **_UNREADABLE), False  # type: ignore[arg-type]


def _in_force(name: str, own: str | None, policy: str, agreed: str | None) -> str:
    rank = _RANKS[name]
    if own is None:
        return policy
    if rank[own] <= rank[policy]:
        return own
    return own if agreed in rank and rank[policy] >= rank[agreed] else policy


def combined(policy: PolicyConfig, settings: ProjectSettings) -> PolicyConfig:
    """The policy as it holds in this project."""
    return policy.model_copy(
        update={
            name: _in_force(
                name, getattr(settings, name), getattr(policy, name),
                settings.agreed_beyond.get(name),
            )
            for name in _RANKS
        }
    )  # fmt: skip


# The general settings, as they were saved when the person chose in this window, and for it alone,
# that models on the internet may be used although they say LOCAL_ONLY.
_CHOSEN_AGAINST: dict[str, tuple[int, ...] | None] = {"saved": None}


def _as_saved() -> tuple[int, ...]:
    """Another one after each time that they were saved, also if they say the same again."""
    try:
        file = PolicyService().policy_path.stat()
    except OSError:
        return ()
    return file.st_ino, file.st_mtime_ns, file.st_size


def this_window_leaves(yes: bool) -> None:
    """Only a choice that the person has typed in this window says ``True``. It holds until the
    general settings are saved again, whatever they say then, and never against a project's own."""
    _CHOSEN_AGAINST["saved"] = _as_saved() if yes else None


def is_local_only(project_id: str | None) -> bool:
    """Whether nothing may go to a model on the internet now. Read anew each time."""
    if load_settings(project_id)[0].routing_mode == "LOCAL_ONLY":
        return True
    policy, damaged = project_policy_with_status(project_id)
    if damaged:  # Nobody knows what they said, and it can have been LOCAL_ONLY.
        return True
    return policy.routing_mode == "LOCAL_ONLY" and _CHOSEN_AGAINST["saved"] != _as_saved()


def project_policy_with_status(
    project_id: str | None, *, service: Any | None = None
) -> tuple[PolicyConfig, str | None]:
    """What holds for work in this project, and what was wrong with the policy file."""
    service = service or PolicyService()
    policy, damaged = service.load_with_status()
    settings, _readable = load_settings(
        project_id, app_paths=getattr(service, "app_paths", None)
    )
    if damaged:  # Nobody knows what it said, so it can have been stricter than any yes.
        settings = settings.model_copy(update={"agreed_beyond": {}})
    return combined(policy, settings), damaged


def project_policy(project_id: str | None) -> PolicyConfig:
    """What holds for work in this project. Read anew each time: another window can change it."""
    return project_policy_with_status(project_id)[0]


def seniors_only_review(project_id: str | None) -> bool:
    own = load_settings(project_id)[0].seniors_only_review
    return get_settings().seniors_only_review if own is None else own


def strategy_for(project_id: str | None) -> str:
    """How work is shared in this project: ``auto`` or what the person has fixed."""
    return load_settings(project_id)[0].strategy or get_settings().strategy


def free_first(project_id: str | None) -> bool:
    own = load_settings(project_id)[0].free_first
    return get_settings().free_first if own is None else own


def preferred_seniors(project_id: str | None) -> list[str]:
    return list(load_settings(project_id)[0].preferred_seniors)


def is_wider(name: str, value: str, than: str) -> bool:
    return name in _RANKS and _RANKS[name][value] > _RANKS[name][than]


def read_value(name: str, text: str, known_seniors: list[str]) -> Any:
    """What the person typed, as a value. Raises ``SettingsError`` with the possible ones."""
    plain = text.strip()
    if name in _RANKS:
        value = plain.upper().replace("-", "_")
        if value not in _RANKS[name]:
            raise SettingsError(f"{name} can be {', '.join(_RANKS[name])}, not '{plain}'.")
        return value
    if name == "data_class":
        if plain.upper() not in DATA_CLASSES:
            raise SettingsError(
                f"{name} can be {', '.join(reversed(DATA_CLASSES))}, not '{plain}'."
            )
        return plain.upper()
    if name in _ON_OR_OFF:
        words = {"on": True, "yes": True, "true": True, "off": False, "no": False, "false": False}
        if plain.lower() not in words:
            raise SettingsError(f"{name} can be on or off, not '{plain}'.")
        return words[plain.lower()]
    if name == "strategy":
        if plain.lower() not in STRATEGIES:
            raise SettingsError(f"{name} can be {', '.join(STRATEGIES)}, not '{plain}'.")
        return plain.lower()
    names = list(dict.fromkeys(item.lower() for item in plain.replace(",", " ").split()))
    if not names:
        raise SettingsError("Name at least one senior, for example: codex,copilot")
    if unknown := [item for item in names if item not in known_seniors]:
        raise SettingsError(
            f"There is no senior '{unknown[0]}'. Choose from: {', '.join(known_seniors)}."
        )
    return names


def plain_name(name: str) -> str:
    found = name.strip().lower().replace("-", "_")
    if found not in NAMES:
        raise SettingsError(f"There is no setting '{name}'. Choose from: {', '.join(NAMES)}.")
    return found


def change_setting(
    project_id: str,
    name: str,
    value: Any,
    *,
    yes: Callable[[str], bool],
    app_paths: AppPaths | None = None,
) -> ProjectSettings:
    """Save one setting, or take it away with ``None``.

    ``yes`` asks the person. It is needed for everything that lets agents do more than now, or
    that sends more to the internet than now.
    """
    refuse_agents()
    policy = PolicyService(app_paths).load()
    file = _file(project_id, app_paths, create=True)
    try:
        current = read_settings(project_id, app_paths=app_paths)
    except UnreadableError as exc:
        raise SettingsError(
            f"{exc}, so the strict settings hold. To begin anew: agentos config unset all"
        ) from exc
    beyond = {key: said for key, said in current.agreed_beyond.items() if key != name}
    if name == "data_class":
        width = {None: DATA_CLASSES.index("INTERNAL")} | {c: n for n, c in enumerate(DATA_CLASSES)}
        if width[value] > width[current.data_class] and not yes(
            f"{DATA_CLASS_MEANS[value or 'INTERNAL']} Do you want that?"
        ):
            raise SettingsError(_NO_YES)
    if name == "free_first" and value is True and not yes(FREE_FIRST_MEANS):
        raise SettingsError(_NO_YES)
    if name in _RANKS:
        now = getattr(combined(policy, current), name)
        general = getattr(policy, name)
        then = general if value is None else value
        if value is not None and value == getattr(current, name) == now:
            return current  # It is so already.
        if is_wider(name, then, now) or is_wider(name, then, general):
            _need_a_yes(name, now, then, general, yes)
        if value is not None and is_wider(name, value, general):
            beyond[name] = general
    with one_at_a_time(file):
        # Read again: the question can have been open for a long time.
        latest = read_settings(project_id, app_paths=app_paths)
        if getattr(latest, name) != getattr(current, name):
            raise SettingsError("Another window has just changed this setting. Look at it again.")
        kept = {**latest.agreed_beyond}
        kept.pop(name, None)
        kept |= {key: said for key, said in beyond.items() if key == name}
        empty: Any = [] if name == "preferred_seniors" else None
        saved = latest.model_copy(
            update={name: empty if value is None else value, "agreed_beyond": kept}
        )
        # Without what is not set, so that the version before this one can still read it.
        write_private(file, saved.model_dump(mode="json", exclude_none=True))
    return saved


def forget_settings(
    project_id: str, *, yes: Callable[[str], bool], app_paths: AppPaths | None = None
) -> None:
    """Take all settings of a project away, also ones that cannot be read any more."""
    refuse_agents()
    file = _file(project_id, app_paths, create=True)
    if not file.exists() and not file.is_symlink():
        return
    if not yes(
        "Take away all settings of this project? Then the same holds here as everywhere: "
        "see agentos policy show. Also who may read it (data_class): then your own accounts, such "
        "as Codex, may read it again, and AgentOS asks you anew about free models."
    ):
        raise SettingsError(_NO_YES)
    with one_at_a_time(file):
        file.unlink(missing_ok=True)


_NO_YES = "Nothing was changed. That needs your yes at a terminal."


def _need_a_yes(
    name: str, now: str, then: str, general: str, yes: Callable[[str], bool]
) -> None:
    more = (
        "Agents may then do more in this project"
        if name == "permission_mode"
        else "Files of this project may then go to free models on the internet"
    )
    beyond = f" That is more than you have set for everything ({general})."
    question = f"{more}: {name} {then} instead of {now}." + (
        beyond if is_wider(name, then, general) else ""
    )
    if not yes(f"{question} Do you want that?"):
        raise SettingsError(_NO_YES)
