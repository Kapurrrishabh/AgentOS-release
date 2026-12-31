"""What a task is, and what every run leaves behind."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Category(StrEnum):
    BUG_FIX = "bug_fix"
    FEATURE = "feature"
    MULTI_FILE = "multi_file"
    REFACTORING = "refactoring"
    INTEGRATION = "integration"
    RECOVERY = "recovery"
    UNFAMILIAR = "unfamiliar"
    OTHER = "other"


class Split(StrEnum):
    DEVELOPMENT = "development"  # Seen. For regression only, never for a claim.
    VALIDATION = "validation"  # Unseen until its first run, then it counts as seen.
    HOLDOUT = "holdout"  # Sealed until the final evaluation.


class TaskSpec(BaseModel):
    """``task.json`` beside ``prompt.md``, ``start/``, ``hidden/`` and ``solution/``."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,60}$")
    category: Category
    size: Literal["small", "medium", "large"]
    split: Split
    author: str
    reviewer: str | None = None
    # Names of hidden checks as pytest reports them. All of them have to be there after a run: one
    # that is missing, because the work broke the test run itself, counts as failed.
    checks: list[str] = Field(min_length=1)
    mandatory: list[str] = Field(default_factory=list)  # Empty: all of them.
    critical: list[str] = Field(default_factory=list)
    python: str | None = None  # The interpreter for the checks, if they need packages.
    seconds: int = Field(default=300, ge=10, le=1800)

    @model_validator(mode="after")
    def _known_names(self) -> TaskSpec:
        if len(set(self.checks)) != len(self.checks):
            raise ValueError("a check is named twice")
        if unknown := {*self.mandatory, *self.critical} - set(self.checks):
            raise ValueError(f"unknown checks: {sorted(unknown)}")
        return self

    @property
    def must_pass(self) -> list[str]:
        return list(dict.fromkeys([*(self.mandatory or self.checks), *self.critical]))


class Attempt(BaseModel):
    """One request to a provider, also one that was refused."""

    model_config = ConfigDict(extra="forbid")

    provider: str
    model: str
    outcome: str  # "answered", or the code of the failure such as "overloaded".
    seconds: float = Field(default=0.0, ge=0.0)
    first_token_seconds: float | None = None
    senior: bool = False
    tokens: int | None = None


class RunRecord(BaseModel):
    """``None`` means: not known. Nothing is filled in to look complete."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    way: str  # "agentos", "codex", or another way of doing the task.
    version: str
    task_id: str
    category: Category = Category.OTHER
    size: str = "small"
    split: Split = Split.DEVELOPMENT
    dataset: str | None = None  # Fingerprint of the frozen dataset.
    start_commit: str | None = None
    prompt_sha256: str | None = None
    repeat: int = Field(default=1, ge=1)
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    checks_total: int = Field(ge=1)
    checks_passed: list[str] | None = None
    passed: int = Field(default=0, ge=0)
    first_attempt_passed: int | None = None
    accepted: bool = False  # Everything mandatory passes. Never set by hand, see ``judged``.
    first_attempt_accepted: bool | None = None
    critical_failed: list[str] = Field(default_factory=list)
    delivered: bool = False
    own_tests: str | None = None

    attempts: list[Attempt] | None = None
    repairs: int | None = None
    tool_calls: int | None = None
    files_changed: list[str] | None = None
    files_outside: list[str] | None = None  # Changed outside of the workspace. Has to be empty.
    patch_sha256: str | None = None

    seconds: float | None = None  # From the request to the finished change, waiting included.
    provider_wait_seconds: float | None = None
    first_token_seconds: float | None = None
    execution_seconds: float | None = None

    senior_units: float | None = None
    senior_approved: bool | None = None  # Only matters if a senior worked.
    free_requests: int | None = None
    cost_usd: float | None = None

    cpu_seconds: float | None = None
    peak_rss_mb: float | None = None
    disk_mb: float | None = None
    processes_left: int | None = None

    failure: str | None = None
    recovered: bool | None = None  # After a failure on the way. ``None``: nothing failed.
    human_interventions: int | None = None
    human_minutes: float | None = None
    note: str | None = None

    @model_validator(mode="after")
    def _holds_together(self) -> RunRecord:
        if self.passed > self.checks_total:
            raise ValueError("more checks passed than there are")
        if self.checks_passed is not None and len(self.checks_passed) != self.passed:
            raise ValueError("the names and the number of passed checks differ")
        if self.accepted and (self.critical_failed or not self.delivered):
            raise ValueError(
                "accepted, although something critical failed or nothing was delivered"
            )
        return self


# What the audit of a run needs. The rest is good to know.
AUDITED = (
    "dataset", "start_commit", "prompt_sha256", "checks_passed", "attempts", "files_changed",
    "files_outside", "patch_sha256", "seconds", "provider_wait_seconds", "senior_units",
    "free_requests", "peak_rss_mb", "processes_left", "human_interventions",
)  # fmt: skip


def missing(record: RunRecord) -> list[str]:
    """What the audit of this run lacks. A run that delivered nothing has no patch to show."""
    not_needed = set() if record.delivered else {"patch_sha256"}
    if record.senior_units:
        not_needed -= {"senior_approved"}
        extra = ["senior_approved"] if record.senior_approved is None else []
    else:
        extra = []
    return [n for n in AUDITED if n not in not_needed and getattr(record, n) is None] + extra


class Exclusion(BaseModel):
    """A run that does not count, and why. It stays in the store all the same."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    reason: str = Field(min_length=10)
    by: str
