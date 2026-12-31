import asyncio
import importlib
import json
import os
import tempfile
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from app.here import MAC
from app.models.provider import (
    AccountAuthInfo,
    CodingAgentCapabilityMatrix,
    ProviderAvailability,
    ProviderCapabilities,
    ProviderEvent,
    ProviderExecutionResult,
    ProviderHealth,
    ProviderSession,
    ProviderUsage,
    QuotaConfidence,
    TurnStatus,
    observed_provider_usage,
    of_one_turn,
)
from app.providers.base import AgentProvider
from app.providers.capabilities import declared_capabilities
from app.providers.events import normalize_provider_event
from app.providers.executable import find_provider_executable
from app.security.env_policy import EnvProfile, SubprocessEnvSanitizer
from app.security.sandbox import reachable_path


def _codex_binary(config: Any) -> str | None:
    """Prefer the runtime bundled with the SDK, which matches its protocol version."""
    try:
        from openai_codex.client import _resolve_codex_bin

        return str(_resolve_codex_bin(config))
    except Exception:
        return find_provider_executable("codex")


MAX_EVENT_PAYLOAD_CHARS = 65_536


def _event_payload(payload: Any) -> dict[str, Any]:
    """Keep the whole provider payload; an oversized one is cut and says so."""
    if hasattr(payload, "model_dump"):
        data: Any = payload.model_dump(mode="json", by_alias=True)
    elif isinstance(payload, dict):
        data = payload
    elif hasattr(payload, "__dict__"):
        data = vars(payload)
    else:
        data = {} if payload is None else {"value": payload}
    encoded = json.dumps(data, default=str)
    if len(encoded) > MAX_EVENT_PAYLOAD_CHARS:
        return {
            "truncated": True,
            "original_chars": len(encoded),
            "preview": encoded[:MAX_EVENT_PAYLOAD_CHARS],
        }
    return json.loads(encoded)


def _codex_turn_status(raw: Any, method: str) -> TurnStatus:
    value = str(getattr(raw, "value", raw) or "")
    known: dict[str, TurnStatus] = {
        "completed": "completed",
        "interrupted": "cancelled",
        "failed": "failed",
    }
    if value in known:
        return known[value]
    return "completed" if not value and method == "turn/completed" else "unknown"


class _Window(BaseModel):
    usedPercent: float
    resetsAt: int | None = None


class _Limits(BaseModel):
    primary: _Window | None = None
    secondary: _Window | None = None


class _RateLimits(BaseModel):
    rateLimits: _Limits

    def left(self) -> tuple[float, datetime | None] | None:
        """Codex can have a short and a long window. The fuller one stops the work."""
        windows = [w for w in (self.rateLimits.primary, self.rateLimits.secondary) if w]
        if not windows:
            return None
        fullest = max(windows, key=lambda window: window.usedPercent)
        if used_up := [w for w in windows if w.usedPercent >= 98]:
            # It can work again when the last of them is renewed, not the first.
            fullest = max(used_up, key=lambda window: window.resetsAt or 0)
        renewed = datetime.fromtimestamp(fullest.resetsAt, UTC) if fullest.resetsAt else None
        return max(0.0, 1 - fullest.usedPercent / 100), renewed


def _reasoning_effort(level: object) -> Any | None:
    """The package's own value for a thinking level, or ``None`` if it has no such one."""
    try:
        types = importlib.import_module("openai_codex.generated.v2_all")
        return types.ReasoningEffort(str(level)) if level else None
    except (ImportError, AttributeError, ValueError):
        return None


# Codex describes all of this in every turn, used or not. AgentOS hands out work itself, and no
# step may start agents of its own or reach the apps that are connected to the account.
_NOT_NEEDED = dict.fromkeys(
    (
        "apps",
        "browser_use",
        "computer_use",
        "config_tools",
        "defer_async_user_messaging",
        "goals",
        "image_generation",
        "in_app_browser",
        "memories",
        "model_catalog_in_context",
        "model_catalog_lookup",
        "multi_agent",
        "multi_agent_v2",
        "plugins",
        "skills",
        "sleep_tool",
        "tool_suggest",
    ),
    False,
)
_LEAN: dict[str, Any] = {
    # AGENTS.md of the project comes in the message, once the person has allowed this version.
    # Read by Codex itself it would be there twice, or without a yes.
    "project_doc_max_bytes": 0,
    # It would search from the servers of its vendor. The rule for the network of its commands does
    # not hold there, and whether the project allows a search was not asked.
    "web_search": "disabled",
    "include_plan_tool": False,
    "agents": {"enabled": False},
    "skills": {"include_instructions": False, "bundled": {"enabled": False}},
    "features": _NOT_NEEDED,
}
_TEXT_ONLY: dict[str, Any] = {
    "base_instructions": (
        "You are an experienced lead: editor, analyst and reviewer in one. Everything you need "
        "stands in the message. You cannot open files or run commands here, and need not. Answer "
        "in text only, in exactly the form that is asked for. If the message asks for edits, you "
        "do change the files: whatever you dictate is written into them word for word."
    ),
    "config": {
        **_LEAN,
        "include_apply_patch_tool": False,
        # They tell of a folder that is read-only. Asked for edits, it answered "I cannot apply
        # edits here", in four of six turns, and had to be asked a second time.
        "include_permissions_instructions": False,
        "include_environment_context": False,
        "features": {
            **_NOT_NEEDED,
            "code_mode_host": False,
            "hooks": False,
            "shell_tool": False,
            "unified_exec": False,
            "view_image": False,
        },
    },
}


_RULES = "agentos"  # The name under which Codex confirms that they hold.


def _only_this_folder(folder: str) -> dict[str, Any]:
    """Rules for its own sandbox: it reads the copy and the tools of macOS, and nothing else.

    "Read-only" alone means that it reads the whole disk: keys, mails, other projects.
    """
    copy = str(Path(folder).resolve())
    if not MAC:
        # ``:minimal`` has the programs of Linux already.
        places = {":minimal": "read", **dict.fromkeys(("/tmp", "/var/tmp"), "deny")}  # noqa: S108
        rules = {"filesystem": {**places, copy: "read"}, "network": {"enabled": False}}
        return {"default_permissions": _RULES, "permissions": {_RULES: rules}}
    tools = ("/Library/Developer", "/Applications/Xcode.app/Contents/Developer", "/opt/homebrew")
    closed = ("/private/tmp", "/tmp", "/private/var/folders", "/opt/homebrew/var",  # noqa: S108
              "/opt/homebrew/etc")  # fmt: skip
    places = {":minimal": "read", **dict.fromkeys(tools, "read"), **dict.fromkeys(closed, "deny")}
    rules = {"filesystem": {**places, copy: "read"}, "network": {"enabled": False}}
    return {"default_permissions": _RULES, "permissions": {_RULES: rules}}


class CodexSDKProvider(AgentProvider):
    # A turn can be given a JSON Schema that its answer has to follow.
    takes_answer_form = True

    def __init__(self) -> None:
        self._sdk = None
        self._codex = None
        self._threads: dict[str, Any] = {}
        self._turns: dict[str, Any] = {}
        self._events: dict[str, list[Any]] = {}
        self._on_event: Any | None = None
        self._effort: Any | None = None
        self._resumes_text_only = False
        self._resumes_in: str | None = None

    def _load_sdk(self) -> Any:
        if self._sdk is not None:
            return self._sdk
        try:
            self._sdk = importlib.import_module("openai_codex")
        except ImportError:
            return None
        return self._sdk

    def _client_config(self, sdk: Any, cwd: str | None = None) -> Any:
        """Build a launch configuration that keeps other providers' keys from Codex.

        ``CodexConfig.env`` only adds to a copy of the full parent environment, so the launch
        goes through ``env -u`` to remove every variable outside the Codex allowlist.
        """
        allowed = SubprocessEnvSanitizer().sanitize(EnvProfile.CODEX)
        # Git gives up if it may not read the settings of the person.
        allowed |= {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}
        # Else ``/usr/bin/git`` starts Xcode to find out where the real one lies.
        if Path("/Library/Developer/CommandLineTools/usr/bin/git").is_file():
            allowed["DEVELOPER_DIR"] = "/Library/Developer/CommandLineTools"
        allowed["PATH"] = reachable_path(allowed.get("PATH", ""))
        config = sdk.CodexConfig(cwd=cwd, env=allowed)
        binary = _codex_binary(config)
        if binary is None:
            raise RuntimeError("Codex executable not found")
        launch = ["/usr/bin/env"]
        for name in sorted(set(os.environ) - set(allowed)):
            launch.extend(["-u", name])
        launch.extend([binary, "app-server", "--listen", "stdio://"])
        return sdk.CodexConfig(cwd=cwd, env=allowed, launch_args_override=tuple(launch))

    async def account_signed_in(self) -> bool:
        sdk = self._load_sdk()
        if sdk is None:
            return False
        async with sdk.AsyncCodex(self._client_config(sdk)) as codex:
            account = await codex.account()
            return getattr(account, "account", None) is not None

    async def quota_left(self) -> tuple[float, datetime | None] | None:
        """The share of the quota that is left and when it is renewed. Uses no turn."""
        sdk = self._load_sdk()
        if sdk is None:
            return None
        try:
            async with asyncio.timeout(30), sdk.AsyncCodex(self._client_config(sdk)) as codex:
                await codex.account()
                # The package has the types for this request, but no method of its own yet.
                told = await codex._client.request(
                    "account/rateLimits/read", None, response_model=_RateLimits
                )
        except Exception:  # Whatever is wrong with Codex shows when it is really used.
            return None
        return told.left()

    async def health_check(self) -> ProviderHealth:
        sdk = self._load_sdk()
        if sdk is None:
            return ProviderHealth(status="OFFLINE", message="openai-codex SDK not installed")
        return ProviderHealth(
            status="HEALTHY",
            executable_path=find_provider_executable("codex"),
            version=getattr(sdk, "__version__", None),
            message="SDK import available",
        )

    async def authenticate_status(self) -> bool:
        try:
            return await self.account_signed_in()
        except Exception:
            return False

    async def get_account_auth(self) -> AccountAuthInfo:
        sdk = self._load_sdk()
        if sdk is None:
            return AccountAuthInfo(authenticated=False, auth_type="sdk_missing")
        try:
            async with sdk.AsyncCodex(self._client_config(sdk)) as codex:
                account = await codex.account()
                acct_obj = getattr(account, "account", None)
                root = getattr(acct_obj, "root", None)
                auth_type = str(getattr(root, "type", "unknown")) if root is not None else "unknown"
                plan_type = getattr(root, "plan_type", None) or getattr(root, "planType", None)
                return AccountAuthInfo(
                    authenticated=acct_obj is not None,
                    auth_type=auth_type,
                    plan_type=str(plan_type) if plan_type is not None else None,
                    entitlement_notes="Per-turn token usage observed; remaining quota UNKNOWN",
                    uses_api_key=auth_type.lower() == "apikey",
                )
        except Exception:
            return AccountAuthInfo(authenticated=False, auth_type="unknown")

    async def get_capability_matrix(self) -> CodingAgentCapabilityMatrix:
        return declared_capabilities("codex", available=self._load_sdk() is not None)

    async def get_capabilities(self) -> ProviderCapabilities:
        sdk = self._load_sdk()
        matrix = await self.get_capability_matrix()
        return ProviderCapabilities(
            supports_sessions=sdk is not None,
            supports_resume=sdk is not None,
            supports_streaming=sdk is not None,
            supports_cancellation=sdk is not None,
            supports_usage=sdk is not None,
            transport="codex_sdk",
            supports_file_edits=False,
            supports_command_execution=False,
            supports_cold_resume=sdk is not None,
            known_limitations=(
                "read-only: this SDK cannot limit writes to task-owned paths or ask a person "
                "before each change, so AgentOS refuses ASK and AUTO_EDIT sessions",
                "command execution timed out at 60s under workspace_write sandbox probe",
                "historical exit 137 did not reproduce (cause remains unexplained)",
                "external verification mandatory (missed import in no-shell coding probe)",
            ),
            capability_matrix=matrix,
        )

    async def get_availability(self) -> ProviderAvailability:
        health = await self.health_check()
        return ProviderAvailability(
            healthy=health.status == "HEALTHY",
            authenticated=await self.authenticate_status(),
            active_sessions=len(self._threads),
            available_slots=max(0, 2 - len(self._threads)),
            quota_status="UNKNOWN",
        )

    async def create_session(self, config: dict[str, Any]) -> ProviderSession:
        from app.workforce.permissions import PermissionMode, validate_write_root_and_scope

        sdk = self._load_sdk()
        if sdk is None:
            raise RuntimeError("openai-codex SDK is not installed")
        self._effort = _reasoning_effort(config.get("effort"))
        raw_mode = config.get("permission_mode", PermissionMode.ASK.value)
        try:
            permission_mode = (
                raw_mode
                if isinstance(raw_mode, PermissionMode)
                else PermissionMode(str(raw_mode).strip().upper())
            )
        except ValueError as exc:
            raise ValueError(f"Unsupported Codex permission_mode: {raw_mode!r}") from exc

        if not hasattr(sdk, "Sandbox") or not hasattr(sdk, "ApprovalMode"):
            raise RuntimeError("Installed openai-codex SDK lacks required Sandbox/ApprovalMode")

        cwd = config.get("cwd")
        if permission_mode in {PermissionMode.READ_ONLY, PermissionMode.PLAN}:
            approval_mode = sdk.ApprovalMode.deny_all
        elif permission_mode == PermissionMode.ASK:
            # Stage 0R2 (F2): openai_codex 0.179.0 exposes only deny_all and auto_review.
            # Model/auto_review is NOT genuine human approval; fail closed before session start.
            raise ValueError(
                "UNSUPPORTED_CODEX_ASK_MODE: installed openai-codex SDK lacks an enforceable "
                "per-mutation human approval channel (auto_review is not human approval)."
            )
        elif permission_mode == PermissionMode.AUTO_EDIT:
            # Stage 0R2 (F1/F2): Require explicit write root and non-empty validated scope,
            # and fail closed because openai_codex Sandbox.workspace_write cannot enforce
            # task-level file ownership inside cwd during execution.
            canonical_root, _validated, err_code, err_msg = validate_write_root_and_scope(
                config.get("allowed_write_root"),
                config.get("owned_paths"),
            )
            if err_code is not None or canonical_root is None:
                raise ValueError(f"{err_code}: {err_msg}")
            raise ValueError(
                "UNENFORCEABLE_WRITE_SCOPE: installed openai-codex SDK Sandbox.workspace_write "
                "cannot enforce task-level owned_paths inside the workspace during execution."
            )
        else:
            raise ValueError(f"Unsupported Codex permission_mode: {permission_mode!r}")

        if self._codex is None:
            self._codex = sdk.AsyncCodex(self._client_config(sdk, cwd))
            await self._codex.__aenter__()
            self._tell_process()
        thread = await self._under_rules(
            "thread_start",
            cwd=cwd,
            approval_mode=approval_mode,
            thread_source="ci",
            # Its instructions for work in a code base and its tools take about 6,000 tokens of
            # each session. Judging texts that stand in the message needs neither.
            **self._settings(config.get("text_only") is True, cwd),
        )
        provider_session_id = str(thread.id)
        self._on_event = config.get("on_event")
        self._threads[provider_session_id] = thread
        return ProviderSession(
            agentos_session_id=str(config["agentos_session_id"]),
            provider_session_id=provider_session_id,
            status="created",
        )

    @staticmethod
    def _settings(text_only: bool, folder: str | None) -> dict[str, Any]:
        chosen = _TEXT_ONLY if text_only else {"config": _LEAN}
        rules = _only_this_folder(folder or tempfile.gettempdir())
        return {**chosen, "config": {**chosen["config"], **rules}}

    @staticmethod
    def _confirms(answer: dict[str, Any]) -> bool:
        return (answer.get("activePermissionProfile") or {}).get("id") == _RULES

    async def _under_rules(self, how: str, *names: str, **settings: Any) -> Any:
        """Open a session, and go on only if Codex says that the rules for it hold.

        A version that does not know them would fall back to reading the whole disk, in silence.
        """
        # The package reads this answer into a form without the field that matters here.
        line = getattr(getattr(self._codex, "_client", None), "_sync", None)
        ask, said = getattr(line, "_request_raw", None), {}

        def and_remember(method: str, *args: Any, **more: Any) -> Any:
            answer = ask(method, *args, **more)  # type: ignore[misc]
            if method in {"thread/start", "thread/resume"} and isinstance(answer, dict):
                said.update(answer)
            return answer

        if ask is not None:
            line._request_raw = and_remember  # type: ignore[union-attr]
        try:
            thread = await getattr(self._codex, how)(*names, **settings)
        finally:
            if ask is not None:
                del line._request_raw  # type: ignore[union-attr]
        if not self._confirms(said):
            # Nobody has a session to close it by.
            codex, self._codex = self._codex, None
            with suppress(Exception):
                await codex.__aexit__(None, None, None)
            raise RuntimeError(
                "Codex does not confirm that it reads only this copy of the project, so it is not "
                "used. Another version of openai-codex may help."
            )
        return thread

    def prepare_resume(self, config: dict[str, Any]) -> None:
        """How the next resumed session is to work. Without this it is an ordinary one."""
        self._resumes_text_only = config.get("text_only") is True
        self._resumes_in = config.get("cwd")
        self._effort = _reasoning_effort(config.get("effort"))
        self._on_event = config.get("on_event")

    def _tell_process(self) -> None:
        """The package starts the program itself, in the group of AgentOS, and hides its ID."""
        client = getattr(getattr(self._codex, "_client", None), "_sync", None)
        pid = getattr(getattr(client, "_proc", None), "pid", None)
        if self.on_process is not None and isinstance(pid, int):
            self.on_process(pid)

    async def resume_session(self, provider_session_id: str) -> ProviderSession:
        sdk = self._load_sdk()
        if sdk is None:
            raise RuntimeError("openai-codex SDK is not installed")
        if self._codex is None:
            self._codex = sdk.AsyncCodex(self._client_config(sdk))
            await self._codex.__aenter__()
            self._tell_process()
        # A resumed thread keeps no earlier permissions: read-only, nothing approved. Opened with
        # other settings than it was started with, it gets 4,500 tokens of instructions once more.
        thread = await self._under_rules(
            "thread_resume",
            provider_session_id,
            approval_mode=sdk.ApprovalMode.deny_all,
            **self._settings(self._resumes_text_only, self._resumes_in),
        )
        self._threads[provider_session_id] = thread
        return ProviderSession(
            agentos_session_id=provider_session_id,
            provider_session_id=provider_session_id,
            status="running",
        )

    async def send_message(
        self, provider_session_id: str, message: str, *, form: dict[str, Any] | None = None
    ) -> ProviderExecutionResult:
        thread = self._threads.get(provider_session_id)
        if thread is None:
            raise RuntimeError("Codex thread not found")
        # Codex thinks at its own level if none is given.
        more: dict[str, Any] = {"effort": self._effort} if self._effort else {}
        if form is not None:
            more["output_schema"] = form
        handle = await thread.turn(message, source="ci", **more)
        self._turns[handle.id] = handle
        events: list[ProviderEvent] = []
        final_output = ""
        delta_chunks: list[str] = []
        item_message_text = ""
        usage_payload: Any | None = None
        first_usage: Any | None = None
        turn_status: TurnStatus = "unknown"
        error: str | None = None
        async for notification in handle.stream():
            method = str(getattr(notification, "method", "codex.event"))
            payload = getattr(notification, "payload", None)
            summary = str(payload)
            norm_type = normalize_provider_event("codex", method, {"summary": summary}).value
            events.append(
                ProviderEvent(
                    event_id=str(handle.id),
                    event_type=method,
                    payload={**_event_payload(payload), "normalized_type": norm_type},
                )
            )
            if self._on_event is not None:
                self._on_event(events[-1])
            if method == "item/agentMessage/delta":
                delta = getattr(payload, "delta", None)
                if isinstance(delta, str):
                    delta_chunks.append(delta)
            elif method == "item/completed":
                item = getattr(payload, "item", None)
                item = getattr(item, "root", item)
                item_text = getattr(item, "text", None)
                item_type = getattr(item, "type", "agentMessage")
                if (
                    item_type == "agentMessage"
                    and isinstance(item_text, str)
                    and item_text.strip()
                ):
                    item_message_text = item_text
            elif method == "thread/tokenUsage/updated":
                usage_payload = (
                    getattr(payload, "token_usage", None)
                    or getattr(payload, "usage", None)
                    or usage_payload
                )
                first_usage = first_usage or usage_payload
            turn_result = getattr(payload, "turn", None)
            if turn_result is not None:
                final_output = str(getattr(turn_result, "final_response", "") or final_output)
                usage_payload = getattr(turn_result, "usage", None) or usage_payload
                turn_status = _codex_turn_status(getattr(turn_result, "status", None), method)
                turn_error = getattr(turn_result, "error", None)
                if turn_error is not None:
                    error = str(getattr(turn_error, "message", None) or turn_error)
        self._turns.pop(handle.id, None)
        if not final_output:
            # The completed item is authoritative; deltas cover a stream that ended early.
            final_output = item_message_text or "".join(delta_chunks)
        self._events.setdefault(provider_session_id, []).extend(events)
        return ProviderExecutionResult(
            output=final_output,
            provider_turn_id=str(handle.id),
            events=tuple(events),
            usage=observed_provider_usage(
                "codex-turn-result",
                of_one_turn(first_usage, usage_payload) if first_usage else usage_payload,
            ),
            turn_status=turn_status,
            error=error,
        )

    async def get_events(self, provider_session_id: str):
        return tuple(self._events.get(provider_session_id, ()))

    async def cancel_session(self, provider_session_id: str) -> None:
        for turn_id, handle in tuple(self._turns.items()):
            if getattr(handle, "thread_id", None) == provider_session_id:
                await handle.interrupt()
                self._turns.pop(turn_id, None)

    async def close_session(self, provider_session_id: str) -> None:
        self._threads.pop(provider_session_id, None)
        self._events.pop(provider_session_id, None)
        if not self._threads and self._codex is not None:
            await self._codex.close()
            self._codex = None

    async def get_usage(self) -> ProviderUsage:
        return ProviderUsage(
            usage_source="codex-turn-result",
            quota_confidence=QuotaConfidence.UNKNOWN,
            quota_status="UNKNOWN",
        )
