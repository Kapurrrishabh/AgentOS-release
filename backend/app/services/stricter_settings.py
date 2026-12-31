"""Take over what a project was not allowed to do, from a backup or from another entry of it.

Settings that allow more, and saved answers that say yes, need the person each time: what they
agreed to once was about another state. What forbids something must not get lost without a word.
"""

from __future__ import annotations

import json
from contextlib import suppress
from datetime import UTC, datetime

from pydantic import ValidationError

from app.paths import AppPaths, resolve_project_state_dir
from app.security import project_settings
from app.security.policy_service import PolicyService
from app.security.private_json import UnreadableError, one_at_a_time, read_private, write_private
from app.security.project_settings import (
    DATA_CLASSES,
    ProjectSettings,
    combined,
    is_wider,
    read_settings,
)
from app.services import saved_rules
from app.services.saved_rules import Rule

NAMES = (project_settings.FILENAME, saved_rules.FILENAME)
_STRICT = ("permission_mode", "routing_mode")


def take_over(
    paths: AppPaths | None, project_id: str, name: str, content: bytes, *, of: str | None = None
) -> list[str]:
    """What is stricter in this project now, in plain words. ``of`` is whose file it was."""
    try:
        data = json.loads(content)
        if data["project_id"] != (of or project_id):
            return []
        if name == project_settings.FILENAME:
            # A newer version can have settings that this one does not know. The strict ones count.
            wanted = (
                "project_id", "agreed_beyond", "preferred_seniors", "data_class", *_STRICT
            )  # fmt: skip
            known = {key: data[key] for key in wanted if key in data}
            return _settings(paths, project_id, ProjectSettings.model_validate(known))
        return _rules(paths, project_id, [Rule.model_validate(item) for item in data["rules"]])
    except (ValueError, KeyError, TypeError, ValidationError, UnreadableError):
        return []  # Unreadable now means strict already; unreadable then says nothing.


def _settings(paths: AppPaths | None, project_id: str, then: ProjectSettings) -> list[str]:
    now = read_settings(project_id, app_paths=paths)
    holds = combined(PolicyService(app_paths=paths).in_force(), now)
    said = {name: getattr(then, name) for name in _STRICT if getattr(then, name) is not None}
    new: dict[str, object] = {
        name: value
        for name, value in said.items()
        if is_wider(name, getattr(holds, name), value)
    }
    if then.data_class is not None and _is_stricter(then.data_class, now.data_class):
        new["data_class"] = then.data_class
    told = [f"{name} {value}" for name, value in new.items()]
    if then.preferred_seniors and not now.preferred_seniors:
        new["preferred_seniors"] = then.preferred_seniors
    if new:
        beyond = {name: at for name, at in now.agreed_beyond.items() if name not in new}
        folder = resolve_project_state_dir(project_id, app_paths=paths, create=True)
        file = folder / project_settings.FILENAME
        with one_at_a_time(file):
            kept = now.model_copy(update={**new, "agreed_beyond": beyond})
            write_private(file, kept.model_dump(mode="json", exclude_none=True))
    return told


def _is_stricter(then: str, now: str | None) -> bool:
    """A project that nobody has classified counts as INTERNAL."""
    return DATA_CLASSES.index(then) < DATA_CLASSES.index(now or "INTERNAL")


def _rules(paths: AppPaths | None, project_id: str, then: list[Rule]) -> list[str]:
    moment = datetime.now(UTC)
    folder = resolve_project_state_dir(project_id, app_paths=paths, create=True)
    file = folder / saved_rules.FILENAME
    with one_at_a_time(file):
        kept = (read_private(file) or {}).get("rules") or []
        there = {(tuple(item.words), item.folder) for item in map(Rule.model_validate, kept)}
        new = [
            rule for rule in then
            if rule.effect != "allow" and rule.holds(moment)
            and (tuple(rule.words), rule.folder) not in there
        ]  # fmt: skip
        if new:
            rows = [*kept, *(rule.model_dump(mode="json") for rule in new)]
            write_private(file, {"project_id": project_id, "rules": rows})
    return [f"{saved_rules.MEANS[rule.effect]}: {rule.about()}" for rule in new]


def from_entry(project_id: str, other_id: str) -> list[str]:
    """The same from the entry that the new folder of a moved project has already."""
    told: list[str] = []
    for name in NAMES:
        with suppress(OSError, ValueError):
            content = (resolve_project_state_dir(other_id) / name).read_bytes()
            told += take_over(None, project_id, name, content, of=other_id)
    return told
