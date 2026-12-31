"""Give a coding agent short-lived access to AgentOS tools, such as delegation, for one run."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy.orm import Session

from app.core.liveness import is_owner_alive
from app.credentials.security import SecureBackendError
from app.database.models import Project, ProviderCredential, Task, TaskCheckpoint
from app.mcp.auth import (
    MCP_PROVIDER_TYPE,
    SCOPE_DELEGATION_WRITE,
    SCOPE_MEMORY_READ,
    SCOPE_MODEL_READ,
    SCOPE_PROJECT_READ,
    SCOPE_PROJECT_SEARCH,
    SCOPE_TASK_READ,
    SCOPE_WORKTREE_PATCH,
    MCPAuthError,
    MCPAuthManager,
)
from app.observability.logger import log_event
from app.paths import resolve_app_paths

RUN_SERVER = "agentos_workers"
# Enough to look things up and hand work to free models. Nothing that approves or merges.
RUN_SCOPES = frozenset(
    {
        SCOPE_DELEGATION_WRITE,
        SCOPE_MEMORY_READ,
        SCOPE_MODEL_READ,
        SCOPE_PROJECT_READ,
        SCOPE_PROJECT_SEARCH,
        SCOPE_TASK_READ,
    }
)


_RUN_CLIENT = re.compile(r"run-.+?-([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})")


def task_of_run(client_id: str) -> str | None:
    """The task a run's token was issued for, or ``None`` for a client that a person set up."""
    found = _RUN_CLIENT.fullmatch(client_id)
    return found.group(1) if found else None


def revoke_dead_runs(db: Session) -> int:
    """End the access of runs whose window is gone. Killed hard, it could not do that itself.

    The token would stay valid until its time is over, and its Keychain entry for good.
    """
    rows = db.query(ProviderCredential).filter(
        ProviderCredential.provider_type == MCP_PROVIDER_TYPE,
        ProviderCredential.credential_name.startswith("run-"),
        ProviderCredential.revoked_at.is_(None),
    )
    ended = 0
    for reference, about in [(row.credential_ref, dict(row.metadata_json or {})) for row in rows]:
        client = str(about.get("client_id") or "")
        task_id = task_of_run(client)
        if task_id is None or is_owner_alive(_window_of(db, task_id, client)):
            continue
        try:
            MCPAuthManager(db).revoke_capability(reference)
            ended += 1
        except MCPAuthError as exc:  # Another window was faster.
            log_event("run_mcp_revoke_failed", component="mcp", fields={"reason": exc.reason_code})
    return ended


def _window_of(db: Session, task_id: str, client: str) -> object:
    """The process that began this run. It is written down before a run gets its token."""
    begun = (
        db.query(TaskCheckpoint.payload_json)
        .filter_by(task_id=task_id, checkpoint_type="coding_run_started")
        .order_by(TaskCheckpoint.created_at.desc())
    )
    for (payload,) in begun:
        if client == f"run-{(payload or {}).get('worker_id')}-{task_id}":
            return (payload or {}).get("owner")
    return None


def package_parent() -> str:
    """The folder that contains this ``app`` package.

    The server starts inside the user's repository, which may have its own ``app`` package.
    ``python -P`` keeps the current folder out of the import path, and this puts AgentOS on it.
    """
    return str(Path(__file__).resolve().parents[2])


class RunMCPAccess:
    """A project-scoped token in the Keychain that is revoked when the run ends."""

    def __init__(self, manager: MCPAuthManager, reference: str, database: str) -> None:
        self._manager = manager
        self._reference = reference
        # Antigravity may know another server called "agentos" from the settings of the person,
        # and would call that one, which refuses it.
        self.server_name = f"{RUN_SERVER}_{uuid4().hex[:8]}"
        environment = {
            "AGENTOS_MCP_CREDENTIAL_REF": reference,
            "AGENTOS_DATABASE_URL": database,
            "AGENTOS_HOME": str(resolve_app_paths().root_dir),
            "PYTHONPATH": package_parent(),
        }
        self.servers: list[dict[str, Any]] = [
            {
                "name": self.server_name,
                "command": sys.executable,
                "args": ["-P", "-m", "app", "mcp", "serve"],
                "env": [{"name": key, "value": value} for key, value in environment.items()],
            }
        ]

    @classmethod
    def open(
        cls,
        db: Session,
        project: Project,
        task: Task,
        worker_id: str,
        seconds: float,
        *,
        may_change_files: bool = False,
    ) -> RunMCPAccess | None:
        """Return access for this run, or ``None`` when no secure Keychain is available.

        A run works without it; the agent then does everything itself.
        """
        database = getattr(db.get_bind(), "url", None)
        if database is None or not database.database or not os.path.isabs(database.database):
            return None
        manager = MCPAuthManager(db)
        try:
            context = manager.issue_capability(
                client_id=f"run-{worker_id}-{task.id}",
                project_id=project.id,
                scopes=RUN_SCOPES | ({SCOPE_WORKTREE_PATCH} if may_change_files else set()),
                ttl_seconds=int(seconds) + 60,
            )
        except (MCPAuthError, SecureBackendError) as exc:
            db.rollback()
            log_event(
                "run_mcp_unavailable",
                level="WARNING",
                component="mcp",
                fields={"reason": getattr(exc, "reason_code", type(exc).__name__)},
            )
            return None
        return cls(manager, context.credential_ref, f"sqlite:///{database.database}")

    def close(self) -> None:
        try:
            self._manager.revoke_capability(self._reference)
        except MCPAuthError as exc:
            log_event(
                "run_mcp_revoke_failed",
                level="ERROR",
                component="mcp",
                fields={"reason": exc.reason_code},
            )
