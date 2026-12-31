"""Workflows that a person writes down in a small file, checked before they are kept.

The built-in ones stay as they are. An own one can name any known role, but no change without a
review: a step that changes files needs a reviewing step somewhere behind it.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.core.roles import READ_ONLY_ROLES, REVIEWER_ROLES
from app.security.private_json import ControlError
from app.security.typed_secrets import without_typed_secrets
from app.workforce.manager import WorkforceRole

if TYPE_CHECKING:
    from app.workforce.workflows import WorkflowStepSpec, WorkflowTemplate

MAX_FILE_BYTES = 64_000
MAX_STEPS = 12
EXAMPLE = '''about = "Write the release notes and have them reviewed"

[[steps]]
name = "Read the changes"
role = "code_analysis_worker"
what = "List what has changed since the last release, each with its file."

[[steps]]
name = "Write the notes"
role = "documentation_writer"
what = "Write RELEASE_NOTES.md for people who use the program."
after = ["Read the changes"]

[[steps]]
name = "Review"
role = "code_reviewer"
what = "Check that every sentence is true and that nothing is missing."
after = ["Write the notes"]
'''


class WorkflowFileError(ControlError):
    """The file cannot be used. Nothing was saved."""


class _Step(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=60)
    role: str
    what: str = Field(min_length=1, max_length=2000)
    after: list[str] = Field(default_factory=list, max_length=MAX_STEPS)

    @field_validator("after", mode="before")
    @classmethod
    def _one_is_enough(cls, value: object) -> object:
        return [value] if isinstance(value, str) else value


class _File(BaseModel):
    model_config = ConfigDict(extra="forbid")

    about: str = Field(default="", max_length=200)
    steps: list[_Step] = Field(min_length=1, max_length=MAX_STEPS)


def known_roles() -> str:
    """All roles, in the order of what they do."""
    changes = [r.value for r in WorkforceRole if r.value not in READ_ONLY_ROLES]
    reads = sorted(READ_ONLY_ROLES - REVIEWER_ROLES)
    return (
        f"read: {', '.join(reads)}; change files: {', '.join(changes)}; "
        f"review: {', '.join(sorted(REVIEWER_ROLES))}"
    )


def id_of(name: str) -> str:
    """How AgentOS calls a workflow or a step that a person has named."""
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:64]


def workflow_from_file(name: str, path: Path) -> WorkflowTemplate:
    """Read and check a workflow. Raises ``WorkflowFileError`` with what is wrong in the file."""
    from app.workforce.workflows import WorkflowStepSpec, WorkflowTemplate

    identifier = id_of(name)
    if not identifier:
        raise WorkflowFileError("Give it a name of letters and digits, for example release_notes.")
    content = _read(path)
    ids: dict[str, str] = {}
    for step in content.steps:
        if not (key := id_of(step.name)) or key in ids.values():
            raise WorkflowFileError(f"Each step needs a name of its own. '{step.name}' has none.")
        ids[step.name] = key
    steps: list[WorkflowStepSpec] = []
    for step in content.steps:
        try:
            role = WorkforceRole(step.role.strip().lower())
        except ValueError:
            raise WorkflowFileError(
                f"Step '{step.name}' has the role '{step.role}', which does not exist. "
                f"Known are: {known_roles()}."
            ) from None
        waits = [ids.get(other, id_of(other)) for other in step.after]
        if lost := next((o for o, key in zip(step.after, waits, strict=True)
                         if key not in ids.values()), None):  # fmt: skip
            raise WorkflowFileError(f"Step '{step.name}' waits for '{lost}', which is no step.")
        changes = role.value not in READ_ONLY_ROLES
        steps.append(
            WorkflowStepSpec(
                step_id=ids[step.name],
                name=step.name,
                description=" ".join(step.what.split()),
                role=role,
                required_capabilities=["file_write"] if changes else [],
                depends_on=list(dict.fromkeys(waits)),
            )
        )
    template = WorkflowTemplate(
        id=identifier,
        name=" ".join(name.split())[:60],
        trigger=content.about or name,
        input_schema={"objective": "str"},
        plan_summary=content.about or "A workflow of your own.",
        steps=steps,
        approval_points=["integration_apply"],
        custom=True,
    )
    if wrong := what_is_wrong(template):
        raise WorkflowFileError(wrong)
    return template


def _read(path: Path) -> _File:
    try:
        if not path.is_file():
            raise WorkflowFileError(f"There is no file {path}.")
        if path.stat().st_size > MAX_FILE_BYTES:
            raise WorkflowFileError(f"{path} is too large for a workflow.")
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise WorkflowFileError(f"{path} cannot be read as text.") from exc
    if without_typed_secrets(text)[1]:
        raise WorkflowFileError(f"{path} seems to hold a key or password, so it was not used.")
    try:
        data = json.loads(text) if path.suffix.lower() == ".json" else tomllib.loads(text)
    except ValueError as exc:  # Of either kind.
        raise WorkflowFileError(f"{path.name} is not well-formed: {exc}") from exc
    try:
        return _File.model_validate(data)
    except ValidationError as exc:
        first = exc.errors()[0]
        place = " ".join(
            f"number {item + 1}" if isinstance(item, int) else str(item) for item in first["loc"]
        )
        raise WorkflowFileError(
            f"{path.name}, at {place or 'the beginning'}: {first['msg']}. Each step has name, "
            "role, what and, if it waits for others, after."
        ) from exc


def what_is_wrong(template: WorkflowTemplate) -> str | None:
    """Why this workflow cannot be used, or ``None``. Also for files that were kept earlier."""
    steps = {step.step_id: step for step in template.steps}
    if not steps or len(steps) != len(template.steps):
        return "Each step needs a name of its own."
    for step in template.steps:
        if lost := [name for name in step.depends_on if name not in steps]:
            return f"Step '{step.name}' waits for '{lost[0]}', which is no step."
    done: set[str] = set()
    while len(done) < len(steps):
        ready = {key for key, s in steps.items() if key not in done and done >= {*s.depends_on}}
        if not ready:
            names = ", ".join(f"'{steps[key].name}'" for key in steps if key not in done)
            return f"These steps wait for each other in a circle, so none could begin: {names}."
        done |= ready

    def waits_for(key: str) -> set[str]:
        found: set[str] = set()
        left = [key]
        while left:
            new = {*steps[left.pop()].depends_on} - found
            found |= new
            left += new
        return found

    reviewed: set[str] = set()
    for key, step in steps.items():
        if step.role.value in REVIEWER_ROLES:
            reviewed |= waits_for(key)
    for key, step in steps.items():
        if step.role.value not in READ_ONLY_ROLES and key not in reviewed:
            return (
                f"Step '{step.name}' changes files, and nobody reviews that. Add a step with the "
                f"role {' or '.join(sorted(REVIEWER_ROLES))} that comes after it."
            )
    return None
