import asyncio
import os
from pathlib import Path
from typing import Any

from app.models.provider import (
    AccountAuthInfo,
    CodingAgentCapabilityMatrix,
    ProviderAvailability,
    ProviderCapabilities,
    ProviderExecutionResult,
    ProviderHealth,
    ProviderSession,
    ProviderUsage,
    QuotaConfidence,
)
from app.providers.acp_client import (
    ACPError,
    ACPTransport,
    acp_allow_once,
    acp_refuse,
    acp_run_turn,
    acp_set_effort,
    normalize_acp_event,
)
from app.providers.base import AgentProvider
from app.providers.capabilities import declared_capabilities
from app.providers.executable import find_provider_executable
from app.providers.process import run_provider_command
from app.security.env_policy import EnvProfile


def _build_copilot_permission_resolver(
    mode: Any,
    *,
    allowed_write_root: str,
    owned_paths: list[str] | None,
    upstream_resolver: Any | None,
    read_root: str,
    on_decision: Any | None = None,
):
    from app.workforce.permissions import PermissionGuard

    guard = PermissionGuard(mode)

    async def _resolver(params: dict[str, Any]) -> dict[str, Any]:
        check = guard.evaluate_acp_permission(
            params,
            allowed_write_root=allowed_write_root,
            owned_paths=owned_paths,
            read_root=read_root,
        )
        if check.requires_confirmation and upstream_resolver is not None:
            return await upstream_resolver(params)
        answer = acp_allow_once(params) if check.allowed else acp_refuse(params)
        if on_decision is not None:
            # Decided without asking the person, so nobody else can write it down.
            on_decision(params, check, check.allowed and answer.get("outcome") == "selected")
        return answer

    return _resolver


def keys_it_does_not_get() -> str | None:
    """Copilot would take these, and its own message may even advise them."""
    there = [name for name in ("GH_TOKEN", "GITHUB_TOKEN") if os.environ.get(name)]
    if not there or os.environ.get("COPILOT_GITHUB_TOKEN"):
        return None
    return (
        f"AgentOS does not pass {' and '.join(there)} on to Copilot, because such a key often "
        "opens all your projects at GitHub. Sign in with: copilot login. Or set "
        "COPILOT_GITHUB_TOKEN to a key that may only use Copilot."
    )


class CopilotACPProvider(AgentProvider):
    # A run can bring the AgentOS server, with which the agent hands jobs to free models.
    accepts_mcp_servers = True

    def __init__(self, executable: str | None = None) -> None:
        self.executable = executable or find_provider_executable("copilot")
        self._transports: dict[str, tuple[ACPTransport, str]] = {}
        self._last_exit_codes: dict[str, int | None] = {}

    async def health_check(self) -> ProviderHealth:
        if self.executable is None:
            return ProviderHealth(status="OFFLINE", message="copilot executable not found")
        result = await run_provider_command(
            self.executable, "--version", profile=EnvProfile.COPILOT
        )
        if result is None:
            return ProviderHealth(
                status="OFFLINE",
                executable_path=self.executable,
                message=f"{self.executable} did not answer --version",
            )
        code, output = result
        lines = output.strip().splitlines()
        return ProviderHealth(
            status="HEALTHY" if code == 0 else "DEGRADED",
            executable_path=self.executable,
            version=lines[0] if lines else None,
        )

    async def authenticate_status(self) -> bool:
        if self.executable is None:
            return False
        transport = ACPTransport(
            self.executable,
            ("--acp", "--stdio"),
            env_profile=EnvProfile.COPILOT,
            sandbox="copilot",
        )
        try:
            await asyncio.wait_for(transport.initialize(), timeout=15)
            return True
        except (ACPError, OSError, TimeoutError):
            return False
        finally:
            await transport.close()

    async def get_account_auth(self) -> AccountAuthInfo:
        ok = await self.authenticate_status()
        return AccountAuthInfo(
            authenticated=ok,
            auth_type="github_copilot_cli" if ok else "unknown",
            entitlement_notes="ACP public preview; remaining subscription quota UNKNOWN",
            uses_api_key=False,
        )

    async def get_capability_matrix(self) -> CodingAgentCapabilityMatrix:
        return declared_capabilities("copilot", available=self.executable is not None)

    async def get_capabilities(self) -> ProviderCapabilities:
        matrix = await self.get_capability_matrix()
        return ProviderCapabilities(
            supports_sessions=self.executable is not None,
            supports_resume=False,  # Only while the same process stays attached.
            supports_streaming=True,
            supports_cancellation=True,
            supports_usage=False,  # Recorded when a turn returns it; not promised.
            transport="acp_stdio",
            supports_file_edits=self.executable is not None,
            supports_command_execution=False,
            supports_cold_resume=False,
            known_limitations=(
                "shell intentionally denied (--deny-tool=shell) under write-scoped sessions",
                "remaining subscription quota is UNKNOWN",
                "cold-restart resume unsupported (process must stay attached)",
            ),
            capability_matrix=matrix,
        )

    async def get_availability(self) -> ProviderAvailability:
        health = await self.health_check()
        return ProviderAvailability(
            healthy=health.status == "HEALTHY",
            authenticated=await self.authenticate_status(),
            active_sessions=len(self._transports),
            available_slots=max(0, 2 - len(self._transports)),
            quota_status="UNKNOWN",
        )

    async def create_session(self, config: dict[str, Any]) -> ProviderSession:
        from app.workforce.permissions import PermissionMode, validate_write_root_and_scope

        if self.executable is None:
            raise ACPError("copilot executable not found")
        raw_mode = config.get("permission_mode", PermissionMode.ASK.value)
        try:
            permission_mode = (
                raw_mode
                if isinstance(raw_mode, PermissionMode)
                else PermissionMode(str(raw_mode).strip().upper())
            )
        except ValueError as exc:
            raise ValueError(f"Unsupported Copilot permission_mode: {raw_mode!r}") from exc

        cwd = str(Path(config.get("cwd") or Path.cwd()).resolve())
        raw_write_root = config.get("allowed_write_root")
        raw_owned_paths = config.get("owned_paths")
        agentos_session_id = str(config["agentos_session_id"])

        # What a page or a foreign project says is not for an agent that can change files. Research
        # is a step of its own, and the server of GitHub would act with the account of the person.
        args = ["--acp", "--stdio", "--disable-builtin-mcps", "--disable-client-telemetry"]
        # Its search belongs to the server of GitHub, which is switched off above.
        args.append("--excluded-tools=web_fetch")
        if permission_mode in {PermissionMode.READ_ONLY, PermissionMode.PLAN}:
            args.extend(["--deny-tool=write", "--deny-tool=shell", "--disallow-temp-dir"])
            effective_root = str(Path(raw_write_root).resolve()) if raw_write_root else ""
            owned_list: list[str] | None = None
        else:
            effective_root, validated_owned, err_code, err_msg = validate_write_root_and_scope(
                raw_write_root,
                raw_owned_paths,
            )
            if err_code is not None or effective_root is None:
                raise ValueError(f"{err_code}: {err_msg}")
            owned_list = list(validated_owned)
            # Never emit workspace-wide --allow-tool=write(root/**) preapproval.
            # In AUTO_EDIT, preapprove only validated task-owned patterns while keeping
            # shell denied and runtime ACP permission checks enforced.
            if permission_mode == PermissionMode.AUTO_EDIT:
                for pat in validated_owned:
                    args.append(f"--allow-tool=write({effective_root}/{pat})")
            args.extend(["--deny-tool=shell", "--disallow-temp-dir"])

        if config.get("may_read_own_rules") is not True:
            # Nobody has said that the person allowed this version of AGENTS.md or CLAUDE.md.
            args.append("--no-custom-instructions")
        if config.get("mcp_servers"):
            # AgentOS's own server, whose tools are limited by the token issued for this run.
            args.extend(f"--allow-tool={server['name']}" for server in config["mcp_servers"])

        resolver = _build_copilot_permission_resolver(
            permission_mode,
            allowed_write_root=effective_root,
            owned_paths=owned_list,
            upstream_resolver=config.get("approval_resolver"),
            read_root=cwd,
            on_decision=config.get("on_decision"),
        )
        transport = ACPTransport(
            self.executable,
            tuple(args),
            cwd=cwd,
            approval_resolver=resolver,
            request_timeout_seconds=float(config.get("request_timeout_seconds", 120)),
            env_profile=EnvProfile.COPILOT,
            sandbox="copilot",
            may_write=permission_mode not in {PermissionMode.READ_ONLY, PermissionMode.PLAN},
            named=owned_list or (),
            on_event=config.get("on_event"),
            provider_type="copilot",
            on_process=self.on_process,
        )
        try:
            await transport.initialize()
            result = await transport.new_session(cwd, config.get("mcp_servers"))
            await acp_set_effort(transport, result, config.get("effort"))
        except BaseException as exc:
            await transport.close()
            if isinstance(exc, ACPError) and (about := keys_it_does_not_get()):
                raise ACPError(f"{exc} {about}") from exc
            raise
        provider_session_id = str(result["sessionId"])
        self._transports[provider_session_id] = (transport, agentos_session_id)
        return ProviderSession(
            agentos_session_id=agentos_session_id,
            provider_session_id=provider_session_id,
            status="created",
        )

    async def resume_session(self, provider_session_id: str) -> ProviderSession:
        if provider_session_id not in self._transports:
            raise ACPError("Copilot process is not attached")
        _, agentos_session_id = self._transports[provider_session_id]
        return ProviderSession(
            agentos_session_id=agentos_session_id,
            provider_session_id=provider_session_id,
            status="running",
        )

    async def send_message(self, provider_session_id: str, message: str) -> ProviderExecutionResult:
        if provider_session_id not in self._transports:
            raise ACPError("Provider session not found")
        transport, _ = self._transports[provider_session_id]
        return await acp_run_turn(transport, provider_session_id, message)

    async def get_events(self, provider_session_id: str):
        if provider_session_id not in self._transports:
            return
        transport, _ = self._transports[provider_session_id]
        while True:
            message = await transport.events.get()
            yield normalize_acp_event(message)

    async def cancel_session(self, provider_session_id: str) -> None:
        transport_entry = self._transports.get(provider_session_id)
        if transport_entry:
            await transport_entry[0].cancel(provider_session_id)

    async def close_session(self, provider_session_id: str) -> None:
        transport_entry = self._transports.pop(provider_session_id, None)
        if transport_entry:
            proc = transport_entry[0].process
            await transport_entry[0].close()
            self._last_exit_codes[provider_session_id] = (
                proc.returncode if proc is not None else None
            )

    def get_last_exit_status(self, provider_session_id: str) -> int | None:
        return self._last_exit_codes.get(provider_session_id)

    async def get_usage(self) -> ProviderUsage:
        return ProviderUsage(
            usage_source="not-available-from-provider-api",
            quota_confidence=QuotaConfidence.UNKNOWN,
            quota_status="UNKNOWN",
        )
