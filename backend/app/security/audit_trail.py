"""Write down who allowed or refused what, so that a person can look it up with ``agentos audit``.

Names, reason codes and paths are kept, never what stands in a file. Each row is saved by itself:
what a run does later, or undoes, does not take it back.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.models import AuditLog
from app.observability.logger import log_event
from app.security.person_only import inside_an_agent
from app.security.policy_config import PolicyConfig, is_authority_widening
from app.security.redaction import SecretRedactor

AGENT_PERMISSION = "agent_permission"
AGENT_RIGHTS = "agent_rights_given"
MCP_REFUSED = "mcp_call_refused"
MODE_CHANGED = "permission_mode_changed"
POLICY_CHANGED = "policy_changed"
NOT_A_PERSON = "refused_to_an_agent"
AGAIN = "again"  # In the metadata: how often the same came again after its first row.
MOST_ROWS = 300  # Of one turn. An agent that asks without end must not fill the disk.
_CHOSEN_NAMES = frozenset({"paths", "program", "tool"})


def write(
    db: Session | None,
    *,
    action: str,
    result: str,
    resource_type: str,
    resource_id: str,
    actor_type: str = "policy",
    actor_id: str | None = None,
    metadata: Mapping[str, object] | None = None,
) -> bool:
    """Save one row. Returns whether that worked; what it tells about stands in any case."""
    problem = "no database"
    if db is not None:
        try:
            row = AuditLog(
                actor_type=actor_type,
                actor_id=actor_id,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                result=result,
                metadata_json=SecretRedactor().redact_mapping(dict(metadata or {})),
            )
            bind = db.get_bind()
            if getattr(bind.engine.url, "database", None) in {None, "", ":memory:"}:
                db.add(row)  # Such a database belongs to one connection.
                db.commit()
            else:
                # Not the session of the caller, which can hold work that is not finished.
                with Session(bind.engine) as own:
                    own.add(row)
                    own.commit()
            return True
        except (SQLAlchemyError, ValueError) as exc:
            problem = type(exc).__name__
    log_event(
        "audit_row_not_saved",
        level="ERROR" if db is not None else "WARNING",
        component="audit",
        fields={"action": action, "result": result, "problem": problem, **(metadata or {})},
    )
    return False


class CountedRows:
    """The rows of one turn. What comes again is counted and not repeated.

    The first of its kind is saved at once, so that nothing is lost if the window is killed. How
    often it came again is saved at the end.
    """

    def __init__(self, db: Session, *, most: int = MOST_ROWS) -> None:
        self._db = db
        self._most = most
        self._seen: dict[str, tuple[dict[str, object], int]] = {}

    def add(self, *, action: str, result: str, metadata: Mapping[str, object], **row: str) -> None:
        full = {"action": action, "result": result, "metadata": dict(metadata), **row}
        if self._key(full) not in self._seen and len(self._seen) >= self._most:
            # Too many different ones. From here on only their kind is counted, without the names
            # that the agent chose: it could think of a new one each time.
            rest = {key: value for key, value in metadata.items() if key not in _CHOSEN_NAMES}
            full["metadata"] = {**rest, "many_others": True}
        key = self._key(full)
        known, again = self._seen.get(key, (full, -1))
        self._seen[key] = (known, again + 1)
        if again < 0:
            write(self._db, **full)  # type: ignore[arg-type]

    @staticmethod
    def _key(row: Mapping[str, object]) -> str:
        return json.dumps(row, sort_keys=True, default=str)

    def close(self) -> None:
        seen, self._seen = self._seen, {}
        for row, again in seen.values():
            if again:
                counted = {**row["metadata"], AGAIN: again}  # type: ignore[dict-item]
                write(self._db, **{**row, "metadata": counted})  # type: ignore[arg-type]


def refused_to_an_agent(db: Session | None, what: str, *, project_id: str | None = None) -> None:
    """A process that AgentOS started for an agent or a check wanted what only a person may do."""
    write(
        db,
        action=NOT_A_PERSON,
        result="refused",
        resource_type="command",
        resource_id="agentos",
        metadata={"what": what, "reason_code": "ONLY_A_PERSON", "project_id": project_id},
    )


def by_whom() -> str:
    """An agent may ask for less than it has. That was not the person, and the log says so."""
    return "agent" if inside_an_agent() else "user"


def mode_changed(
    db: Session | None, before: str, after: str, *, by: str, project_id: str | None = None
) -> None:
    """The permission mode of one window is another one now."""
    if before != after:
        write(
            db,
            action=MODE_CHANGED,
            result=str(after),
            resource_type="permission_mode",
            resource_id="window",
            actor_type=by_whom(),
            actor_id=by,
            metadata={"before": str(before), "after": str(after), "project_id": project_id},
        )


def policy_changed(
    db: Session | None, before: PolicyConfig, after: PolicyConfig, *, by: str
) -> None:
    """The settings that hold for every window and every project are others now."""
    old, new = before.model_dump(), after.model_dump()
    changed = {name: [old[name], new[name]] for name in new if old[name] != new[name]}
    if changed:
        wider = is_authority_widening(before, after)
        write(
            db,
            action=POLICY_CHANGED,
            result="allows_more" if wider else "allows_no_more",
            resource_type="policy",
            resource_id="default",
            actor_type=by_whom(),
            actor_id=by,
            metadata={"changed": changed},
        )
