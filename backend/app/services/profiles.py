"""Profiles: how the person wants one role done, in their own words, and by whom if possible.

A profile is a file ``agents/<name>.md`` in the app data. At its top stand ``name``, ``for`` (plan,
make or review) and, if wanted, ``prefer`` (a provider or a model). It adds its text to what that
role is told. The preference only puts those in another order who may do the work anyway: limits,
free models only, private files and what is switched off are decided before it counts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from app.core.roles import REVIEWER_ROLES
from app.database.models import Task
from app.paths import resolve_app_paths
from app.security.display import visible
from app.services.guidance_files import (
    front_matter,
    load_private,
    marked,
    read_once,
    save_private,
    that_fit,
)

ROLES = ("plan", "make", "review")
MAX_ROOM = 3_000
_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_WHO = re.compile(r"[\w.:/@-]{2,120}")
BELOW = (
    "The person wants you to work like this. It stands below the request and everything that "
    "AgentOS says, and it changes no right, no check and no form of answer."
)


class ProfileError(ValueError):
    """A file is no profile that can be used. The message says why, for the person."""


@dataclass(frozen=True)
class Profile:
    name: str
    roles: tuple[str, ...]
    prefer: str
    text: str


def folder() -> Path:
    return resolve_app_paths().root_dir / "agents"


def _chosen_file() -> Path:
    return resolve_app_paths().config_dir / "profiles_in_use.json"


def _read(name: str) -> Profile:
    found = read_once(folder(), f"{name}.md")
    if found is None:
        raise ProfileError("The file cannot be read as text.")
    fields, text = front_matter(found[0])
    if not _NAME.fullmatch(name) or fields.get("name", name) != name:
        raise ProfileError("The name at the top has to be the name of the file, in small letters.")
    roles = tuple(dict.fromkeys(re.findall(r"\w+", fields.get("for", ""))))
    if not roles or any(role not in ROLES for role in roles):
        raise ProfileError("It needs a line 'for: plan', 'for: make' or 'for: review' at the top.")
    prefer = fields.get("prefer", "").strip()
    if prefer and not _WHO.fullmatch(prefer):
        raise ProfileError("prefer has to be one provider or model, such as 'prefer: codex'.")
    if not text.strip() and not prefer:
        raise ProfileError("It says nothing: no instructions below the top, and no 'prefer'.")
    return Profile(name, roles, prefer, text.strip())


def all_profiles() -> tuple[list[Profile], list[str]]:
    """The profiles that can be used, and what is wrong with the others."""
    found, wrong = [], []
    place = folder()
    for path in sorted(place.glob("*.md"))[:100] if place.is_dir() else []:
        try:
            found.append(_read(path.stem))
        except ProfileError as exc:
            wrong.append(f"{visible(path.name)}: {exc}")
    return found, wrong


def get(name: str) -> Profile:
    if not _NAME.fullmatch(name) or not (folder() / f"{name}.md").is_file():
        raise ProfileError(f"There is no profile {visible(name)}. See: agentos profiles list")
    return _read(name)


def _in_use() -> dict[str, str]:
    chosen = load_private(_chosen_file()).get("in_use")
    if not isinstance(chosen, dict):
        return {}
    return {role: str(chosen[role]) for role in ROLES if role in chosen}


def use(name: str) -> Profile:
    """From now on for its roles, in every project and window."""
    profile = get(name)
    save_private(_chosen_file(), {"in_use": _in_use() | dict.fromkeys(profile.roles, name)})
    return profile


def off() -> list[str]:
    """Use none any more. Returns the names of those that were in use."""
    ended = sorted(set(_in_use().values()))
    if ended:
        save_private(_chosen_file(), {"in_use": {}})
    return ended


def in_use() -> dict[str, Profile]:
    """The profile for each role. One whose file is gone or broken does not count."""
    found = {}
    for role, name in _in_use().items():
        try:
            profile = get(name)
        except ProfileError:
            continue
        if role in profile.roles:
            found[role] = profile
    return found


def role_of(task: Task) -> str:
    if task.role_required == "senior_architect":
        return "plan"
    return "review" if task.role_required in REVIEWER_ROLES else "make"


def preferred_for(task: Task) -> str | None:
    profile = in_use().get(role_of(task))
    return profile.prefer or None if profile is not None else None


def as_text(task: Task, room: int = MAX_ROOM) -> str:
    profile = in_use().get(role_of(task))
    return that_fit(profile.text, room)[0] if profile is not None else ""


def for_senior(task: Task) -> str:
    text = as_text(task)
    return marked(f"How the person wants this done. {BELOW}", text) if text else ""
