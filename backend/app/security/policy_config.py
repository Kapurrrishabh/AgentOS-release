"""Durable, versioned, fail-closed security policy configuration for AgentOS.

Stage 2 invariants:
- Persisted outside target repositories under ``AppPaths.config_dir / "policy.json"``.
- Secure defaults on missing, malformed, or unsupported configuration:
  - ``FREE_ONLY`` routing enforced; ``allow_paid_api`` MUST remain ``False``.
  - ``permission_mode`` defaults to ``"ASK"``.
  - ``verification_default_deny`` MUST remain ``True``.
  - Shell and protected actions require explicit human approval by default.
- Never stores secrets or API keys.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.security.redaction import SecretRedactor

POLICY_SCHEMA_VERSION = 1

# What small jobs may use of each free provider in 24 hours, unless the person says otherwise.
FREE_DAILY_REQUESTS = 200
FREE_DAILY_TOKENS = 200_000
# From and to, for what the person can set.
FREE_REQUESTS_RANGE = (1, 100_000)
FREE_TOKENS_RANGE = (1_000, 10_000_000)

PermissionModeLiteral = Literal["READ_ONLY", "PLAN", "ASK", "AUTO_EDIT"]
RoutingModeLiteral = Literal["FREE_ONLY", "LOCAL_ONLY"]

_PERMISSION_RANK: dict[str, int] = {
    "READ_ONLY": 0,
    "PLAN": 1,
    "ASK": 2,
    "AUTO_EDIT": 3,
}


class PolicyConfigError(ValueError):
    """Raised when policy configuration is invalid, unsupported, or requires confirmation."""

    def __init__(self, message: str, *, reason_code: str = "POLICY_CONFIG_INVALID") -> None:
        super().__init__(message)
        self.reason_code = reason_code


class PolicyConfig(BaseModel):
    """Versioned immutable AgentOS security policy with fail-closed defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: int = POLICY_SCHEMA_VERSION
    routing_mode: RoutingModeLiteral = "FREE_ONLY"
    allow_paid_api: bool = False
    permission_mode: PermissionModeLiteral = "ASK"
    # What one API model at senior level may use in 24 hours. Small jobs are counted apart.
    senior_daily_tokens: int = Field(default=200_000, ge=10_000, le=10_000_000)
    # How large one request may be, question and answer together, when an API model does a whole
    # task at once. The owner approved 32,000 on 22 December 2026. Only a person allows more.
    whole_task_tokens: int = Field(default=32_000, ge=16_000, le=200_000)
    # What small jobs may use in a day, by provider: {"groq": 400000}. Others: the usual limit.
    free_daily_tokens: dict[
        str, Annotated[int, Field(ge=FREE_TOKENS_RANGE[0], le=FREE_TOKENS_RANGE[1])]
    ] = Field(default_factory=dict)
    free_daily_requests: dict[
        str, Annotated[int, Field(ge=FREE_REQUESTS_RANGE[0], le=FREE_REQUESTS_RANGE[1])]
    ] = Field(default_factory=dict)
    # Whether an allowed free model at Groq or Cloudflare may look at pictures that a task made.
    show_pictures: bool = True
    # Whether pages are opened in an invisible browser: those of a task, and public ones.
    open_pages: bool = True
    # Whether the checks of a project run in the sandbox of macOS, without the internet. Tests that
    # an agent wrote run there too. Some suites cannot; then only the person can switch it off.
    sandbox_checks: bool = True
    # Until December 2026 it was off by default, and every saved setting wrote that down. Such an
    # "off" was nobody's choice, so it counts only together with this mark.
    sandbox_checks_chosen: bool = False
    verification_default_deny: bool = True
    require_shell_approval: bool = True
    require_protected_action_approval: bool = True

    @field_validator("schema_version")
    @classmethod
    def _check_version(cls, value: int) -> int:
        if type(value) is not int or value != POLICY_SCHEMA_VERSION:
            raise PolicyConfigError(
                f"Unsupported policy schema_version {value!r}; expected {POLICY_SCHEMA_VERSION}.",
                reason_code="POLICY_CONFIG_VERSION_UNSUPPORTED",
            )
        return value

    @field_validator("allow_paid_api")
    @classmethod
    def _enforce_free_only(cls, value: bool) -> bool:
        if value is not False:
            raise PolicyConfigError(
                "Paid API usage cannot be enabled under FREE_ONLY policy.",
                reason_code="POLICY_CONFIG_INVALID",
            )
        return False

    @field_validator("verification_default_deny")
    @classmethod
    def _enforce_verification_default_deny(cls, value: bool) -> bool:
        if value is not True:
            raise PolicyConfigError(
                "verification_default_deny must remain True.",
                reason_code="POLICY_CONFIG_INVALID",
            )
        return True

    @field_validator("require_shell_approval")
    @classmethod
    def _enforce_shell_approval(cls, value: bool) -> bool:
        if value is not True:
            raise PolicyConfigError(
                "require_shell_approval is an immutable Stage 0 gate and cannot be disabled.",
                reason_code="POLICY_CONFIG_INVALID",
            )
        return True

    @field_validator("require_protected_action_approval")
    @classmethod
    def _enforce_protected_action_approval(cls, value: bool) -> bool:
        if value is not True:
            raise PolicyConfigError(
                "require_protected_action_approval is an immutable Stage 0 gate "
                "and cannot be disabled.",
                reason_code="POLICY_CONFIG_INVALID",
            )
        return True

    @model_validator(mode="before")
    @classmethod
    def _off_only_if_chosen(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("sandbox_checks") is False:
            if data.get("sandbox_checks_chosen") is not True:
                return {**data, "sandbox_checks": True}
        return data

    @model_validator(mode="after")
    def _reject_secrets(self) -> PolicyConfig:
        redactor = SecretRedactor()
        if redactor.contains_secret(self.model_dump_json()):
            raise PolicyConfigError(
                "Policy configuration must not contain secret or credential values.",
                reason_code="POLICY_CONFIG_INVALID",
            )
        return self


def default_policy() -> PolicyConfig:
    """Return the canonical fail-closed default AgentOS security policy."""
    return PolicyConfig()


def is_authority_widening(current: PolicyConfig, proposed: PolicyConfig) -> bool:
    """Return True when ``proposed`` expands permissions or relaxes routing boundaries."""
    if _PERMISSION_RANK[proposed.permission_mode] > _PERMISSION_RANK[current.permission_mode]:
        return True
    if current.routing_mode == "LOCAL_ONLY" and proposed.routing_mode == "FREE_ONLY":
        return True
    if proposed.show_pictures and not current.show_pictures:
        return True
    if proposed.open_pages and not current.open_pages:
        return True
    if current.sandbox_checks and not proposed.sandbox_checks:
        return True
    # More work on a free plan, and more of the project's text sent to its provider.
    for before, after, usual in (
        (current.free_daily_tokens, proposed.free_daily_tokens, FREE_DAILY_TOKENS),
        (current.free_daily_requests, proposed.free_daily_requests, FREE_DAILY_REQUESTS),
    ):
        if any(after.get(n, usual) > before.get(n, usual) for n in {*before, *after}):
            return True
    if proposed.whole_task_tokens > current.whole_task_tokens:
        return True
    return proposed.senior_daily_tokens > current.senior_daily_tokens
