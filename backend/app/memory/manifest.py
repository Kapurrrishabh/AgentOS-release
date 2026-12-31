"""What a free model was given for its job: the handover as a record, not as a story.

The model gets the text of the files, because it cannot open anything. This record stays with
AgentOS. It says later which versions an answer was made for, and with ``work_key`` it finds the
finished parts of a step that was interrupted.
"""

from __future__ import annotations

import hashlib
import json

from pydantic import BaseModel, ConfigDict, Field


class HandedFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    sha256: str
    whole: bool = True


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    project_id: str
    task_id: str
    parent_task_id: str | None = None
    goal: str
    acceptance_criteria: list[str] = Field(default_factory=list)
    revision: str | None = None  # The commit that the files are based on.
    files: list[HandedFile] = Field(default_factory=list)
    context: list[str] = Field(default_factory=list)  # Which other blocks it got, by name.
    left_out: list[str] = Field(default_factory=list)
    may_change: list[str] = Field(default_factory=list)
    expected: str = "text"
    work_key: str = ""


def work_key(asked: dict[str, object], kind: str) -> str:
    """The same for the same request with the same files, whoever answers it."""
    said = json.dumps([kind, asked], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(said.encode()).hexdigest()
