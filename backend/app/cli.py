import asyncio
import json
import os
import re
import shlex
import sys
import warnings
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer
from rich.text import Text
from sqlalchemy.orm import Session

from app import automation
from app.cli_guidance import profiles_app, rules_app, skills_app
from app.cli_project import register as register_project_commands
from app.core.dag_scheduler import OBJECTIVE_ROLE, DAGScheduler
from app.core.dependents import step_name
from app.core.provider_registry import ProviderRegistry
from app.core.switched_off import how_to_switch_on, is_off, switched_off
from app.credentials import (
    ConnectionState,
    CredentialManager,
    CredentialValidationError,
    ProviderCategory,
    ProviderConnectionRegistry,
    ProviderOnboardingService,
    ProviderStatusReport,
    SecureBackendError,
)
from app.database.import_service import DatabaseImportError, DatabaseImportService
from app.database.models import (
    Agent,
    Approval,
    Finding,
    GraphSyncState,
    IntegrationProposal,
    Lesson,
    MemoryOutbox,
    MemoryProposal,
    Project,
    Provider,
    ProviderEvent,
    ProviderTurn,
    Task,
    TaskCheckpoint,
    TaskStatus,
    WorkerRun,
    Workspace,
)
from app.database.models import Session as SessionRow
from app.database.schema import (
    SCHEMA_REVISION,
    DatabaseUpgradeError,
    current_revision,
    cut_off_upgrade,
    upgrade_database,
)
from app.database.session import (
    SessionLocal,
    create_agentos_engine,
    create_session_factory,
)
from app.diagnostics import run_checks
from app.here import MAC, as_said_here
from app.inference.base import InferenceError, RunsWhere
from app.inference.capability_probe import (
    PROBE_CAPABILITIES,
    ProbeCapability,
    ProbeRecord,
    probe_capability,
)
from app.inference.config import InferenceConfig, OllamaConfig
from app.inference.daily_limits import limits_text, with_limits
from app.inference.discovery import (
    build_default_inference_providers,
    discover_inference_ecosystem,
)
from app.inference.free_models import (
    APPROVAL_DAYS,
    HOSTED_PROVIDERS,
    SEES_PICTURES,
    approve_models,
    approve_search,
    senior_models,
    withdraw_approvals,
)
from app.inference.registry import InferenceModelRegistry
from app.inference.router import InferenceRouter, could_be_used, explained
from app.inference.schemas.capability import (
    BudgetPolicy,
    CostClassification,
    PrivacyPolicy,
    RoutingMode,
)
from app.inference.schemas.model import ModelProfileInfo
from app.inference.schemas.request import ChatMessage, RoutingRequirement
from app.inference.schemas.response import InferenceResponse
from app.inference.usage_tracker import UsageTracker
from app.inference.worker_pool import InferenceWorkerPool, NoEligibleModelError
from app.mcp.auth import ALL_MCP_SCOPES, SCOPE_WORKTREE_PATCH, MCPAuthError, MCPAuthManager
from app.mcp.provider_configs import generate_mcp_config
from app.mcp.server import AgentOSMCPServer
from app.memory import decisions
from app.memory.context_files import ContextFiles
from app.memory.coordinator import MemoryCoordinator, MemoryUpdateProposalInput
from app.memory.graph_store import ProjectGraphStore
from app.memory.indexer import ProjectIndexer
from app.memory.markdown_store import MarkdownMemoryStore
from app.memory.projector import Projector, update_memory
from app.observability.explain import (
    cost_of_seniors,
    explain,
    given_in_words,
    in_words,
    senior_cost_in_words,
    who_worked,
    wrapped,
)
from app.observability.logger import log_event
from app.observability.overview import (
    SESSION_COLUMNS,
    UNKNOWN_CACHE,
    USAGE_COLUMNS,
    USUAL_DAYS,
    failures_in_words,
    session_cells,
    usage_cells,
    usage_since,
)
from app.observability.performance import Performance, compare, measure
from app.observability.reasons import because
from app.paths import (
    DatabaseConfigError,
    resolve_app_paths,
    resolve_database_url,
    resolve_project_state_dir,
)
from app.providers.discovery import discover_providers
from app.research.access import SEARCH_PROVIDERS
from app.routing.quota import about_quota, quota_of
from app.routing.switches import UnknownProviderError, at_work, switch
from app.security.audit_trail import MCP_REFUSED, policy_changed, refused_to_an_agent, write
from app.security.data_policy import (
    Trust,
    class_of_project,
    may_get_words,
    note_refusal,
)
from app.security.person_only import OnlyAPersonError, inside_an_agent, only_a_person
from app.security.plain_error import plain_error
from app.security.private_work import note_answer_about_words
from app.security.project_settings import is_wider, project_policy
from app.security.redaction import SecretRedactor
from app.security.typed_secrets import LEFT_OUT, without_typed_secrets
from app.services import audit_view, lessons
from app.services.approval_service import ApprovalService
from app.services.correction import reopen_for_correction
from app.services.id_lookup import IdLookupError, resolve_record, short_id
from app.services.message_service import MessageService
from app.services.mock_run import rehearse
from app.services.new_packages import said_about
from app.services.project_service import (
    canonical_project_root,
    ensure_project,
    find_project,
    repository_problem,
)
from app.services.quality import NOT_ALL, in_short, indented, one_by_one, quality_of
from app.services.review_state import review_notice
from app.services.workspace_service import WorkspaceService
from app.tui.free_providers import print_free_providers
from app.tui.project_control import ask_person
from app.tui.prompt import TerminalPromptDriver
from app.tui.render import PlainTable as Table
from app.tui.render import make_console, print_diff, visible
from app.tui.shell import NO_CHECKS, AgentOSTerminal
from app.tui.summary import print_summary
from app.workforce.workflows import WorkflowEngine
from app.workspaces.integration import GitIntegrationError, MainBranchProtectionError
from app.workspaces.locks import WorkspaceLockManager
from app.workspaces.ownership import FileOwnershipManager
from app.workspaces.proposals import (
    IntegrationProposalService,
    InvalidProposalTransitionError,
    ProposalError,
    StaleProposalError,
)

app = typer.Typer(help="AgentOS CLI - local multi-provider engineering orchestrator")
providers_app = typer.Typer(help="Provider discovery and usage")
sessions_app = typer.Typer(help="Persistent provider sessions")
tasks_app = typer.Typer(help="Task graph and reassignment")
workspaces_app = typer.Typer(help="Task workspaces, locks, and file ownership")
integration_app = typer.Typer(help="Integration proposals, diffs, and merge approvals")
models_app = typer.Typer(help="Inference model registry and discovery")
inference_app = typer.Typer(help="Inference provider tests and bounded runs")
routing_app = typer.Typer(help="Intelligent model routing and explanations")
usage_app = typer.Typer(help="Truthful inference token and provider usage")
mcp_app = typer.Typer(help="Local AgentOS MCP server and provider config snippets")
graph_app = typer.Typer(help="Local LadybugDB project knowledge graph")
memory_app = typer.Typer(help="Persistent local Markdown memory and proposals")
context_app = typer.Typer(help="Token-bounded session bootstrap context inspection")
credentials_app = typer.Typer(help=as_said_here(
    "Secure OS Keychain credential status (no secrets printed)"
))
tools_app = typer.Typer(help="Universal ToolRegistry and MCP catalog inspection")
verification_approvals_app = typer.Typer(
    help="Inspect, explicitly approve, or revoke verification-command execution approvals"
)
db_app = typer.Typer(help="Canonical database inspection and explicit legacy import")
state_app = typer.Typer(help="External project runtime state and explicit legacy migration")
policy_app = typer.Typer(help="Durable AgentOS security policy inspection and updates")
files_app = typer.Typer(help="Sort or rename files in a folder of yours, and bring them back")
projects_app = typer.Typer(help="The projects that AgentOS knows, and moved folders")
checks_app = typer.Typer(help="The tests and other checks that AgentOS runs on each change")
app.add_typer(providers_app, name="providers")
app.add_typer(sessions_app, name="sessions")
app.add_typer(tasks_app, name="tasks")
app.add_typer(workspaces_app, name="workspaces")
app.add_typer(integration_app, name="integration")
app.add_typer(models_app, name="models")
app.add_typer(inference_app, name="inference")
app.add_typer(routing_app, name="routing")
app.add_typer(usage_app, name="usage")
app.add_typer(mcp_app, name="mcp")
app.add_typer(graph_app, name="graph")
app.add_typer(memory_app, name="memory")
app.add_typer(context_app, name="context")
app.add_typer(credentials_app, name="credentials")
app.add_typer(tools_app, name="tools")
app.add_typer(verification_approvals_app, name="verification-approvals")
app.add_typer(db_app, name="db")
app.add_typer(state_app, name="state")
app.add_typer(policy_app, name="policy")
app.add_typer(files_app, name="files")
app.add_typer(projects_app, name="projects")
app.add_typer(checks_app, name="checks")
register_project_commands(app)
app.add_typer(rules_app, name="rules")
app.add_typer(skills_app, name="skills")
app.add_typer(profiles_app, name="profiles")

console = make_console()

_DEFAULT_SESSION_LOCAL = SessionLocal
_CLI_DATABASE_OVERRIDE: str | None = None
_CLI_PROJECT: str | None = None
_OPEN_CLI_RESOURCES: list[tuple[Session, object | None]] = []
_DAMAGED = "The database of AgentOS is damaged. `agentos doctor` says how to go on."


def _say(message: str, *, style: str = "") -> None:
    """Print text literally and unwrapped, so names and commands are never altered."""
    console.print(Text(visible(message), style=style), soft_wrap=True)


def _fail(message: object, *, code: int = 1, reason: str = "") -> NoReturn:
    """End with an error. ``reason`` is its name for scripts, if the text does not begin with it."""
    _say(SecretRedactor().redact_text(str(message)), style="red")
    raise automation.Refusal(code, reason)


def _table(title: str, *columns: str) -> Table:
    """A table that stays readable at 80 columns: long text wraps, the first column never does."""
    table = Table(title=title, title_justify="left")
    for index, column in enumerate(columns):
        table.add_column(column, no_wrap=index == 0, overflow="fold")
    return table


def _find(session: Session, model: Any, text: str, label: str) -> Any:
    """Look a record up by its full ID or an unambiguous start of it, in this project only."""
    try:
        row = resolve_record(session, model, text, label=label)
    except IdLookupError as exc:
        _fail(exc, reason="NOT_FOUND")
    owner = _project_of(session, row)
    if owner is not None:
        project = find_project(session, _project_root())
        if project is None or project.id != owner:
            _fail(
                f"That {label} belongs to another project. Go to its folder, or name it: "
                "agentos --project <folder> ...",
                reason="OTHER_PROJECT",
            )
    return row


def _db_if_ready() -> Session | None:
    """The database for a note in the audit log. No command fails because there is none yet."""
    import sqlite3

    if _CLI_DATABASE_OVERRIDE is not None or SessionLocal is _DEFAULT_SESSION_LOCAL:
        try:
            _url, path = resolve_database_url(cli_database=_CLI_DATABASE_OVERRIDE)
            if path is None or not path.is_file():
                return None
            if current_revision(path) not in {None, SCHEMA_REVISION}:
                return None
        except (DatabaseConfigError, sqlite3.Error, OSError):
            return None
    try:
        return db()
    except typer.Exit:
        return None


def _without_keys(typed: str) -> str:
    """What the person typed, without keys and passwords. Says so if there were any."""
    clean, left_out = without_typed_secrets(typed)
    if left_out:
        _say(LEFT_OUT, style="yellow")
    return clean


def _only_a_person(what: str) -> None:
    """Refuse a command in a process that AgentOS started for an agent or a check, and note it."""
    try:
        only_a_person(what)
    except OnlyAPersonError as exc:
        session = _db_if_ready()
        project = find_project(session, _project_root()) if session is not None else None
        refused_to_an_agent(session, what, project_id=project.id if project is not None else None)
        _fail(exc, code=2)


def _project_of(session: Session, row: Any) -> str | None:
    """The project a record belongs to, or ``None`` for records that no project owns."""
    owner = getattr(row, "project_id", None)
    task_id = getattr(row, "task_id", None)
    if owner is None and task_id:
        task = session.get(Task, task_id)
        owner = task.project_id if task is not None else None
    if owner is None and getattr(row, "canonical_repo_root", None):
        for project in session.query(Project):
            places = (Path(project.root_path), resolve_project_state_dir(project.id))
            if any(Path(row.canonical_repo_root).is_relative_to(place) for place in places):
                return project.id
    return owner


def _only_here(session: Session, rows: list[Any], everywhere: bool) -> list[Any]:
    """Leave out what belongs to other projects, unless they were asked for."""
    if everywhere:
        return rows
    project = find_project(session, _project_root())
    here = project.id if project is not None else None
    return [row for row in rows if _project_of(session, row) in {here, None} and here is not None]


# Names of records as the log writes them: "task_id": "<id>".
_RECORD_ID = re.compile(r'"(?:task|workspace|session|proposal|project)_id": ?"([0-9a-f-]{36})"')
_EVERYWHERE = typer.Option(False, "--all-projects", help="Also show other projects")
_JSON = typer.Option(False, "--json", help="For scripts: print one JSON object and never ask")


def _project_root() -> Path:
    return canonical_project_root(_CLI_PROJECT or Path.cwd())


def _current_project(session: Session) -> Project:
    """The project of the current folder or --project; fails if it has never been used."""
    project = find_project(session, _project_root())
    if project is None:
        _fail(f'No AgentOS project exists for {_project_root()}. Start with: agentos run "..."')
    return project


def _close_cli_resources() -> None:
    """Guarantee all CLI-opened SQLAlchemy sessions and transient engines close cleanly."""
    while _OPEN_CLI_RESOURCES:
        sess, eng = _OPEN_CLI_RESOURCES.pop()
        try:
            sess.close()
        finally:
            if eng is not None:
                dispose = getattr(eng, "dispose", None)
                if callable(dispose):
                    dispose()


def db() -> Session:
    # Preserve explicit test-injected engine/SessionLocal monkeypatches.
    if _CLI_DATABASE_OVERRIDE is None and SessionLocal is not _DEFAULT_SESSION_LOCAL:
        session = SessionLocal()
        _OPEN_CLI_RESOURCES.append((session, None))
        return session

    try:
        url, db_path = resolve_database_url(cli_database=_CLI_DATABASE_OVERRIDE)
    except DatabaseConfigError as exc:
        console.print(f"[red]Database configuration error ({exc.reason_code}): {exc}[/red]")
        raise typer.Exit(code=2) from None

    # Refuse to silently overwrite an existing non-SQLite or corrupt file.
    if db_path is not None and db_path.exists():
        import sqlite3

        from app.database.backup import out_of_reach
        from app.database.import_service import _is_sqlite_file

        if not _is_sqlite_file(db_path) and os.access(db_path, os.R_OK):
            console.print(
                f"[red]SOURCE_NOT_SQLITE:[/red] Existing path is not a SQLite database: {db_path}\n"
                + _DAMAGED
            )
            raise typer.Exit(code=2)
        try:
            con = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=5.0)
            row = con.execute("PRAGMA integrity_check").fetchone()
            con.close()
        except sqlite3.DatabaseError as exc:
            if out_of_reach(exc):
                _fail(
                    "DATABASE_NOT_READABLE: the database cannot be read right now. Another program "
                    "may be using it. Try again in a moment, or run `agentos doctor`.",
                    code=2,
                )
            console.print(
                f"[red]SOURCE_DB_CORRUPT:[/red] Existing database could not be opened: "
                f"{type(exc).__name__}\n{_DAMAGED}"
            )
            raise typer.Exit(code=2) from None
        if not row or str(row[0]).lower() != "ok":
            console.print(
                f"[red]SOURCE_DB_CORRUPT:[/red] Existing database failed integrity_check: {row}\n"
                + _DAMAGED
            )
            raise typer.Exit(code=2)

    target_engine = create_agentos_engine(cli_database=_CLI_DATABASE_OVERRIDE)
    try:
        if db_path is not None and (not db_path.exists() or db_path.stat().st_size == 0):
            console.print(
                "[red]DATABASE_NOT_INITIALIZED:[/red] run `agentos setup` "
                "to create the database (or `agentos db upgrade`)."
            )
            raise typer.Exit(code=2)
        if db_path is not None:
            if cut_off_upgrade(db_path) is not None:
                _fail(
                    "DATABASE_UPGRADE_REQUIRED: an upgrade of the database was stopped in the "
                    "middle. Run `agentos db upgrade`; it goes back to the backup from before and "
                    "starts again.",
                    code=2,
                )
            found = current_revision(db_path)
            if found is not None and found != SCHEMA_REVISION:
                _fail(
                    f"DATABASE_UPGRADE_REQUIRED: this database has schema {found}, and this "
                    f"version of AgentOS needs {SCHEMA_REVISION}. Run `agentos db upgrade`; it "
                    "makes a backup first.",
                    code=2,
                )
        session = create_session_factory(target_engine)()
    except typer.Exit:
        target_engine.dispose()
        raise
    except Exception:
        target_engine.dispose()
        raise
    _OPEN_CLI_RESOURCES.append((session, target_engine))
    _ = url
    return session


@db_app.command("upgrade")
def db_upgrade() -> None:
    """Bring the database to this version's schema, after a verified backup."""
    _upgrade_database()


def _upgrade_database() -> None:
    try:
        url, path = resolve_database_url(cli_database=_CLI_DATABASE_OVERRIDE)
        if path is None:
            _fail("An in-memory database cannot be upgraded.", code=2)
        result = upgrade_database(url, path)
    except DatabaseConfigError as exc:
        _fail(f"Database configuration error ({exc.reason_code}): {exc}", code=2)
    except DatabaseUpgradeError as exc:
        _fail(f"DATABASE_UPGRADE_FAILED ({exc.reason_code}): {exc}", code=2)
    if result.kept_aside is not None:
        _say(
            "An earlier upgrade had been stopped in the middle, so AgentOS began again from the "
            f"state before it. The half-upgraded file is kept: {result.kept_aside}",
            style="yellow",
        )
    if result.backup_path is not None:
        _say(f"Pre-upgrade backup: {result.backup_path}")
        if result.previous_revision != result.revision:
            _say(f"To go back: agentos db restore '{result.backup_path}' --confirm")
    _say(f"Database upgraded to head: {result.path} (schema {result.revision})", style="green")


@db_app.command("import")
def db_import(
    source: Annotated[
        Path,
        typer.Option("--source", help="Path to the legacy SQLite database to import."),
    ],
    destination: Annotated[
        Path | None,
        typer.Option(
            "--destination",
            help="Explicit destination SQLite path (defaults to canonical AppPaths database).",
        ),
    ] = None,
    replace: Annotated[
        bool,
        typer.Option(
            "--replace",
            help="Explicitly replace an existing destination after creating a verified backup.",
        ),
    ] = False,
) -> None:
    """Explicitly import a legacy SQLite database into AgentOS (backup-first and atomic)."""
    _only_a_person("replace or fill the database")
    try:
        result = DatabaseImportService().import_database(
            source,
            destination=destination,
            replace=replace,
        )
    except DatabaseImportError as exc:
        console.print(f"[red]Database import failed ({exc.reason_code}): {exc}[/red]")
        if exc.details.get("conflicts"):
            console.print(f"[yellow]Conflicts: {exc.details['conflicts']}[/yellow]")
        raise typer.Exit(code=2) from None

    table = Table(title="AgentOS Database Import Summary")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("source", result.source_path)
    table.add_row("source_sha256", result.source_sha256)
    table.add_row("destination", result.destination_path)
    table.add_row("destination_sha256", result.destination_sha256)
    table.add_row("backup_path", result.backup_path or "none")
    table.add_row("backup_sha256", result.backup_sha256 or "none")
    table.add_row("source_alembic_revision", result.source_alembic_revision or "none")
    table.add_row("destination_alembic_revision", result.destination_alembic_revision or "none")
    table.add_row("tables", str(result.destination_table_count))
    table.add_row("integrity_check", result.integrity_check)
    table.add_row("replaced_existing", str(result.replaced_existing))
    table.add_row("conflicts", ", ".join(result.conflicts) if result.conflicts else "none")
    console.print(table)
    # They lie beside the database. What a project was not allowed to do must not get lost silently.
    console.print(
        "Settings of single projects are not part of a database, also not who may read them. "
        "AgentOS treats each of them as INTERNAL until you say it again: "
        "agentos config set data_class SECRET"
    )


def _database_path() -> Path:
    """The database every command works on: --database, then the environment, then app data."""
    try:
        _url, path = resolve_database_url(cli_database=_CLI_DATABASE_OVERRIDE)
    except DatabaseConfigError as exc:
        _fail(f"Database configuration error ({exc.reason_code}): {exc}", code=2)
    if path is None:
        _fail("An in-memory database has no file.", code=2)
    return path


@db_app.command("backup")
def db_backup() -> None:
    """Back up the database, the project memory, own workflows and the settings."""
    from app.database.backup import DatabaseBackupError, DatabaseBackupService
    from app.database.backup_set import BackupSetError, save_files

    service = DatabaseBackupService()
    try:
        result = service.backup(_database_path())
        files = save_files(service.paths, result.path)
    except DatabaseBackupError as exc:
        console.print(f"[red]Database backup failed ({exc.reason_code}): {exc}[/red]")
        raise typer.Exit(code=2) from None
    except BackupSetError as exc:
        _fail(f"The database is saved in {result.path}. {exc}", code=2)
    table = Table(title="AgentOS Database Backup")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("path", str(result.path))
    table.add_row("sha256", result.sha256)
    table.add_row("integrity_check", result.integrity_check)
    table.add_row("tables", str(result.tables))
    table.add_row("rows", str(result.rows))
    console.print(table)
    if files is not None:
        _say(f"Project memory, workflows and settings ({files[1]} files): {files[0]}")
    _say("Not in it: keys, copies of projects with unfinished work, results and logs. Of the "
         "settings of each project it holds only what is stricter than usual, and no commands "
         "of your own.")  # fmt: skip
    _say(f"To go back to it: agentos db restore {shlex.quote(str(result.path))} --confirm")


@db_app.command("backups")
def db_backups() -> None:
    """List the backups, the newest first."""
    from app.database.backup_set import known_backups

    found = known_backups(resolve_app_paths())
    if not found:
        _say("There are no backups yet. Make one: agentos db backup")
        return
    table = _table(f"Backups ({len(found)})", "Backup", "Made", "Size", "Schema", "Memory files")
    for item in found:
        table.add_row(
            item.path.name,
            f"{item.made.astimezone():%d %b %Y %H:%M}",
            f"{item.size / 1e6:.1f} MB",
            _schema_of(item.path),
            "yes" if item.files else "no",
        )
    console.print(table)
    _say(f"They are in {found[0].path.parent}")
    _say("To remove old ones: agentos db remove-backups --keep 5")


def _schema_of(path: Path) -> str:
    import sqlite3

    try:
        return current_revision(path) or "none"
    except sqlite3.DatabaseError:
        return "cannot be read"


@db_app.command("remove-backups")
def db_remove_backups(
    names: Annotated[
        list[str] | None, typer.Argument(help="Names from `agentos db backups`")
    ] = None,
    keep: int | None = typer.Option(
        None, "--keep", min=1, help="Instead of names: remove all but this many of the newest"
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Remove without a question"),
) -> None:
    """Delete old backups for good, after a yes."""
    _only_a_person("delete backups")
    from app.database.backup_set import known_backups, remove_backup
    from app.tui.consent import NobodyToAskError, person_says_yes

    found = known_backups(resolve_app_paths())
    if bool(names) == (keep is not None):
        _fail("Name the backups, or say how many to keep: --keep 5", code=2)
    if keep is not None:
        chosen = found[keep:]
    else:
        wanted = set(names or [])
        unknown = wanted - {item.path.name for item in found}
        if unknown:
            _fail(f"No such backup: {', '.join(sorted(unknown))}. See: agentos db backups", code=2)
        chosen = [item for item in found if item.path.name in wanted]
    if not chosen:
        _say(f"Nothing to remove. There are {len(found)} backups.")
        return
    for item in chosen:
        _say(f"  {item.path.name}  {item.size / 1e6:.1f} MB")
    left = len(found) - len(chosen)
    try:
        agreed = person_says_yes(
            f"Delete {'this backup' if len(chosen) == 1 else f'these {len(chosen)} backups'} for "
            f"good? This cannot be undone. {left} stay.",
            yes=yes,
            what="remove",
        )
    except NobodyToAskError as exc:
        _fail(exc, code=2)
    if not agreed:
        _say("Nothing was removed.")
        raise typer.Exit(code=1)
    for item in chosen:
        remove_backup(item)
    _say(f"Removed {len(chosen)}. {left} stay.", style="green")


@db_app.command("restore")
def db_restore(
    backup: Annotated[Path, typer.Argument(help="Verified AgentOS backup file.")],
    confirm: Annotated[
        bool,
        typer.Option(
            "--confirm", help="Required: replace the canonical database after preserving a backup."
        ),
    ] = False,
    database_only: Annotated[
        bool,
        typer.Option("--database-only", help="Leave project memory, workflows and settings."),
    ] = False,
) -> None:
    """Go back to a backup. What is there now is backed up first."""
    _only_a_person("restore the database")
    if not confirm:
        console.print(
            "[red]RESTORE_CONFIRMATION_REQUIRED:[/red] rerun with --confirm "
            "after stopping AgentOS processes."
        )
        raise typer.Exit(code=2)
    from app.database.backup import DatabaseBackupError, DatabaseBackupService
    from app.database.backup_set import (
        BackupSetError,
        files_beside,
        refuse_foreign_database,
        restore_files,
        save_files,
    )

    service = DatabaseBackupService()
    backup = backup.expanduser()  # A quoted ~ has to pass the same checks.
    if not backup.exists() and backup.name == str(backup):
        backup = service.paths.backups_dir / backup.name  # As `agentos db backups` lists it.
    try:
        if backup.is_file():
            refuse_foreign_database(backup)
        result = service.restore(backup, destination=_database_path())
    except BackupSetError as exc:
        _fail(exc, code=2)
    except DatabaseBackupError as exc:
        console.print(f"[red]Database restore failed ({exc.reason_code}): {exc}[/red]")
        raise typer.Exit(code=2) from None
    console.print(
        f"Restored {result.path}; integrity_check={result.integrity_check}; sha256={result.sha256}"
    )
    if result.kept_aside is not None:
        _say(f"The damaged database is kept as it was: {result.kept_aside}")
    elif result.previous is not None:
        _say(f"What was there before: {result.previous}")
    beside = files_beside(backup)
    if not database_only and beside.is_file():
        try:
            if result.previous is not None:
                save_files(service.paths, result.previous)
            files = restore_files(service.paths, beside)
        except BackupSetError as exc:
            _fail(f"The database is restored, but not the files that belong to it. {exc}", code=2)
        _say(f"Restored {files.count} files of project memory, workflows and settings.")
        for note in files.notes:
            _say(note, style="yellow")
    else:
        _say(
            "This backup has no settings of single projects, or you left them out. Who may read a "
            "project is as it was here: agentos config show",
            style="yellow",
        )
    if (revision := current_revision(result.path)) != SCHEMA_REVISION:
        _say(f"This backup has the older schema {revision}. Next: agentos db upgrade")


@state_app.command("migrate")
def state_migrate(
    project_id: Annotated[str, typer.Option("--project-id", help="Stable AgentOS project ID.")],
    repo: Annotated[
        Path, typer.Option("--repo", help="Repository root containing legacy .agentos/.")
    ],
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Preview migration actions without writing files.")
    ] = False,
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="Explicitly overwrite differing destination files."),
    ] = False,
) -> None:
    """Explicitly migrate legacy generated .agentos/ state to external AppPaths storage."""
    _only_a_person("replace what AgentOS keeps about a project")
    from app.memory.state_migration import ProjectStateMigrationError, ProjectStateMigrationService
    from app.paths import ProjectStatePathError

    try:
        result = ProjectStateMigrationService().migrate(
            project_id=project_id,
            repo_root=repo,
            dry_run=dry_run,
            overwrite=overwrite,
        )
    except (ProjectStateMigrationError, ProjectStatePathError) as exc:
        console.print(f"[red]State migration failed ({exc.reason_code}): {exc}[/red]")
        raise typer.Exit(code=2) from None

    table = Table(title="AgentOS Project State Migration")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("project_id", result.project_id)
    table.add_row("source_dir", result.source_dir)
    table.add_row("destination_dir", result.destination_dir)
    table.add_row("dry_run", str(result.dry_run))
    table.add_row("backup_path", result.backup_path or "none")
    table.add_row("backup_sha256", result.backup_sha256 or "none")
    table.add_row("copied_files", str(len(result.copied_files)))
    table.add_row("skipped_identical", str(len(result.skipped_identical)))
    table.add_row("conflicts", ", ".join(result.conflicts) if result.conflicts else "none")
    table.add_row(
        "preserved_user_files",
        ", ".join(result.preserved_user_files) if result.preserved_user_files else "none",
    )
    console.print(table)


@policy_app.command("show")
def policy_show() -> None:
    """Display the effective durable AgentOS security policy (fail-closed defaults)."""
    from app.security.policy_service import PolicyService

    svc = PolicyService()
    cfg, warn = svc.load_with_status()
    table = Table(title="AgentOS Security Policy")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("policy_path", str(svc.policy_path))
    table.add_row("schema_version", str(cfg.schema_version))
    table.add_row("routing_mode", cfg.routing_mode)
    table.add_row(
        "routing_source",
        "policy.json" if (svc.policy_path.exists() and warn is None) else "default_fail_closed",
    )
    table.add_row("allow_paid_api", str(cfg.allow_paid_api))
    table.add_row("senior_daily_tokens", f"{cfg.senior_daily_tokens:,}")
    table.add_row("whole_task_tokens", f"{cfg.whole_task_tokens:,}")
    table.add_row("free_daily_limits", limits_text(cfg))
    table.add_row("permission_mode", cfg.permission_mode)
    table.add_row("show_pictures", str(cfg.show_pictures and warn is None))
    table.add_row("open_pages", str(cfg.open_pages and warn is None))
    table.add_row("sandbox_checks", str(cfg.sandbox_checks or warn is not None))
    table.add_row("verification_default_deny", str(cfg.verification_default_deny))
    table.add_row("require_shell_approval", f"{cfg.require_shell_approval} (immutable Stage 0)")
    table.add_row(
        "require_protected_action_approval",
        f"{cfg.require_protected_action_approval} (immutable Stage 0)",
    )
    table.add_row("status", warn or "ok")
    console.print(table)


@policy_app.command("set")
def policy_set(
    permission_mode: Annotated[
        str | None, typer.Option("--permission-mode", help="READ_ONLY, PLAN, ASK, or AUTO_EDIT.")
    ] = None,
    routing_mode: Annotated[
        str | None, typer.Option("--routing-mode", help="FREE_ONLY or LOCAL_ONLY.")
    ] = None,
    senior_daily_tokens: Annotated[
        int | None,
        typer.Option(
            "--senior-daily-tokens",
            help="What each API model at senior level may use in 24 hours (10000 to 10000000).",
        ),
    ] = None,
    whole_task_tokens: Annotated[
        int | None,
        typer.Option(
            "--whole-task-tokens",
            help="How large one request may be when an API model does a whole task at once "
            "(16000 to 200000, question and answer together).",
        ),
    ] = None,
    free_daily_tokens: Annotated[
        list[str] | None,
        typer.Option(
            "--free-daily-tokens",
            help="What small jobs may use of a free provider in 24 hours, as groq=400000 "
            "(1000 to 10000000). groq=default goes back.",
        ),
    ] = None,
    free_daily_requests: Annotated[
        list[str] | None,
        typer.Option(
            "--free-daily-requests",
            help="The same in requests, as groq=1000 (1 to 100000).",
        ),
    ] = None,
    show_pictures: Annotated[
        bool | None,
        typer.Option(
            "--show-pictures/--no-show-pictures",
            help="Whether an allowed free model may look at pictures that a task made.",
        ),
    ] = None,
    open_pages: Annotated[
        bool | None,
        typer.Option(
            "--open-pages/--no-open-pages",
            help="Whether AgentOS opens pages in an invisible browser, if Chrome is installed.",
        ),
    ] = None,
    sandbox_checks: Annotated[
        bool | None,
        typer.Option(
            "--sandbox-checks/--no-sandbox-checks",
            help=as_said_here(
                "Whether tests and other checks run in the sandbox of macOS, without internet."
            ),
        ),
    ] = None,
    confirm: Annotated[
        bool,
        typer.Option("--confirm", help="Confirm authority-widening policy changes."),
    ] = False,
) -> None:
    """Atomically update durable AgentOS security policy (immutable Stage 0 gates stay locked)."""
    from pydantic import ValidationError

    from app.security.policy_config import (
        FREE_REQUESTS_RANGE,
        FREE_TOKENS_RANGE,
        PolicyConfig,
        PolicyConfigError,
        is_authority_widening,
    )
    from app.security.policy_service import PolicyService
    from app.tui.prompt import TerminalPromptDriver

    _only_a_person("change the settings")
    svc = PolicyService()
    current = svc.in_force()
    updates: dict[str, object] = {}
    if permission_mode is not None:
        updates["permission_mode"] = permission_mode.upper()
    if routing_mode is not None:
        updates["routing_mode"] = routing_mode.upper()
    if senior_daily_tokens is not None:
        updates["senior_daily_tokens"] = senior_daily_tokens
    if whole_task_tokens is not None:
        updates["whole_task_tokens"] = whole_task_tokens
    try:
        for field, typed, between in (
            ("free_daily_tokens", free_daily_tokens, FREE_TOKENS_RANGE),
            ("free_daily_requests", free_daily_requests, FREE_REQUESTS_RANGE),
        ):
            if typed:
                updates[field] = with_limits(getattr(current, field), typed, between)
    except ValueError as exc:
        _fail(exc, code=2)
    if show_pictures is not None:
        updates["show_pictures"] = show_pictures
    if open_pages is not None:
        updates["open_pages"] = open_pages
    if sandbox_checks is not None:
        updates |= {"sandbox_checks": sandbox_checks, "sandbox_checks_chosen": True}

    try:
        proposed = PolicyConfig.model_validate({**current.model_dump(), **updates})
    except (PolicyConfigError, ValidationError) as exc:
        code = getattr(exc, "reason_code", "POLICY_CONFIG_INVALID")
        console.print(f"[red]Policy update rejected ({code}): {exc}[/red]")
        raise typer.Exit(code=2) from None

    confirmed = confirm
    if is_authority_widening(current, proposed):
        _only_a_person("let agents do more")
    if is_authority_widening(current, proposed) and not confirmed:
        confirmed = TerminalPromptDriver().confirm_ask(
            f"Widen security policy (permission={proposed.permission_mode}, "
            f"routing={proposed.routing_mode}, shell_approval={proposed.require_shell_approval}, "
            f"protected_approval={proposed.require_protected_action_approval}, "
            f"senior_daily_tokens={proposed.senior_daily_tokens}, "
            f"whole_task_tokens={proposed.whole_task_tokens}, "
            f"free_daily_limits={limits_text(proposed)}, "
            f"show_pictures={proposed.show_pictures}, open_pages={proposed.open_pages}, "
            f"sandbox_checks={proposed.sandbox_checks})?"
        )
        if not confirmed:
            console.print(
                "[red]POLICY_CHANGE_REQUIRES_CONFIRMATION: "
                "Authority-widening policy change was not confirmed.[/red]"
            )
            raise typer.Exit(code=2)

    try:
        result = svc.save(proposed, confirmed=confirmed)
    except PolicyConfigError as exc:
        console.print(f"[red]Policy update failed ({exc.reason_code}): {exc}[/red]")
        raise typer.Exit(code=2) from None
    policy_changed(_db_if_ready(), current, result.policy, by="cli")

    _say(
        f"Policy updated: permission {result.policy.permission_mode}, "
        f"routing {result.policy.routing_mode}, "
        f"{result.policy.senior_daily_tokens:,} tokens a day for each API model at senior level, "
        f"{result.policy.whole_task_tokens:,} in one request for a whole task, "
        f"small jobs on free plans, each day: {limits_text(result.policy)}, "
        f"pictures {'may be shown' if result.policy.show_pictures else 'are never shown'}, "
        f"pages {'may be opened' if result.policy.open_pages else 'are never opened'}, "
        f"checks run {'in' if result.policy.sandbox_checks else 'without'} the sandbox",
        style="green",
    )


def _files(what: str, folder: str, **options: Any) -> None:
    from app.services.file_moves import FileMoveError
    from app.tui import files
    from app.tui.commands import UsageError
    from app.workforce.permissions import PermissionGuard, PermissionMode

    session = db()
    mode = project_policy(_project_id_here(session)).permission_mode
    general = project_policy(None).permission_mode
    if is_wider("permission_mode", mode, general):
        mode = general  # The person agreed to more for the project, not for ~/Downloads.
    guard = PermissionGuard(PermissionMode(mode))
    try:
        if what == "undo":
            files.undo(session, folder, guard, _say)
        else:
            files.move_files(session, what, folder, guard, _say, **options)
    except (FileMoveError, UsageError) as exc:
        _fail(str(exc))


@files_app.command("sort")
def files_sort(
    folder: str = typer.Argument(..., help="For example ~/Downloads"),
    by: str = typer.Option("kind", "--by", help="kind, month or year"),
    only: str = typer.Option("", "--only", help="Only these, for example '*.pdf,*.docx'"),
    other: bool = typer.Option(False, "--other", help='Put unknown kinds into a folder "Other"'),
) -> None:
    """Put the files of a folder into folders in it. Shows the whole list and asks first."""
    _files("sort", folder, by=by, only=only, other=other)


@files_app.command("rename")
def files_rename(
    folder: str = typer.Argument(..., help="For example ~/Pictures/Trip"),
    to: str = typer.Option(..., "--to", help="New name: {n} number, {date} day, {name} old name"),
    only: str = typer.Option("", "--only", help="Only these, for example '*.jpg'"),
) -> None:
    """Give the files of a folder new names. The ending stays. Shows the list and asks first."""
    _files("rename", folder, to=to, only=only)


@files_app.command("aside")
def files_aside(
    folder: str = typer.Argument(..., help="For example ~/Downloads"),
    only: str = typer.Option(..., "--only", help="Which files, for example '*.dmg'"),
    days: int = typer.Option(0, "--days", min=0, help="Only files older than this many days"),
) -> None:
    """Put files into a folder "To delete" that you empty yourself. AgentOS deletes nothing."""
    _files("aside", folder, only=only, days=days)


@files_app.command("undo")
def files_undo(
    folder: str = typer.Argument("", help="Only the last run in this folder"),
) -> None:
    """Bring back what the last run has moved or renamed, or finish one that was stopped."""
    _files("undo", folder)


def _terminal() -> AgentOSTerminal:
    return AgentOSTerminal(db(), console=console, project_root=_project_root())


def _show_version(wanted: bool) -> None:
    if wanted:
        from app.version import describe

        for line in describe():
            _say(line)
        raise typer.Exit()


@app.callback(invoke_without_command=True)
def root_callback(
    ctx: typer.Context,
    project: str | None = typer.Option(
        None, "--project", "-p", help="Project root path for the workspace"
    ),
    database: Annotated[
        str | None,
        typer.Option(
            "--database",
            help="Explicit SQLite database path or sqlite:/// URL override.",
        ),
    ] = None,
    _version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_show_version,
            is_eager=True,
            help="Show the version, the build and the database schema",
        ),
    ] = False,
) -> None:
    global _CLI_DATABASE_OVERRIDE, _CLI_PROJECT
    _CLI_DATABASE_OVERRIDE = database
    _CLI_PROJECT = project
    ctx.call_on_close(_close_cli_resources)
    if ctx.invoked_subcommand is None:
        _terminal().run_loop()


@tools_app.callback(invoke_without_command=True)
def tools_list_cb(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        tools_list()


@tools_app.command("list")
def tools_list() -> None:
    """List canonical tools available to MCP clients."""
    from app.mcp.server import TOOL_REGISTRY

    table = Table(title=f"AgentOS Tool Catalog ({len(TOOL_REGISTRY)} Antigravity MCP tools)")
    table.add_column("Name")
    table.add_column("Description")
    for spec in sorted(TOOL_REGISTRY.values(), key=lambda s: s.name):
        table.add_row(spec.name, spec.description)
    console.print(table)


@tools_app.command("inspect")
def tools_inspect(name: str) -> None:
    """Inspect a single MCP tool schema and description."""
    from app.mcp.server import TOOL_REGISTRY

    spec = TOOL_REGISTRY.get(name)
    if spec is None:
        console.print(f"[red]Unknown tool: {name}[/red]")
        raise typer.Exit(code=2)
    console.print(f"[bold]{spec.name}[/bold]: {spec.description}")
    console.print(spec.schema.model_json_schema())


@app.command()
def run(
    objective: str = typer.Argument(None, help="What to do, in your own words"),
    interactive: bool = typer.Option(
        False, "--interactive", "-i", help="Open the interactive terminal"
    ),
    agent: str | None = typer.Option(
        None, "--agent", help="Coding agent for senior steps: antigravity, copilot or codex"
    ),
    scope: str | None = typer.Option(
        None, "--scope", help="Files the task may change, for example src/,tests/"
    ),
    workflow: str | None = typer.Option(
        None, "--workflow", help="Kind of work, if AgentOS picks the wrong one"
    ),
    mock: bool = typer.Option(
        False, "--mock", help="Only show the steps. No agent runs and nothing is saved."
    ),
    senior_only: bool = typer.Option(
        False, "--senior-only", help="Use no other workers, as a baseline for `usage compare`"
    ),
    strategy: str | None = typer.Option(
        None, "--strategy", help="Who does the work: auto, tree, hybrid, senior or ladder"
    ),
    as_json: bool = _JSON,
) -> None:
    """Plan an objective and work on it until it needs your review."""
    _only_a_person("give AgentOS work")
    if as_json:
        automation.answer(
            lambda: automation.run(
                db(), console, _project_root(), objective,
                agent=agent, scope=scope, workflow=workflow, senior_only=senior_only, mock=mock,
                strategy=strategy,
            )
        )  # fmt: skip
        return
    if objective and mock:
        try:
            steps = list(rehearse(objective, workflow))
        except ValueError as exc:
            _say(str(exc))
            raise typer.Exit(code=2) from exc
        for line in steps:
            _say(f"[MOCK] {line}")
        return
    if objective:
        code = _terminal().run_objective(
            objective, agent=agent, scope=scope, workflow_id=workflow, senior_only=senior_only,
            strategy=strategy,
        )  # fmt: skip
        if code:
            raise typer.Exit(code=code)
        return
    if interactive:
        _terminal().run_loop()
        return
    typer.echo('Usage: agentos run "<objective>"  OR  agentos run --interactive')


@app.command()
def status(as_json: bool = _JSON) -> None:
    """Count what AgentOS has recorded."""
    if as_json:
        automation.answer(lambda: automation.status(db(), _project_root()))
        return
    session = db()
    table = Table(title="AgentOS Status")
    table.add_column("Metric")
    table.add_column("Count")
    table.add_row("Projects", str(session.query(Project).count()))
    table.add_row("Tasks", str(session.query(Task).count()))
    table.add_row("Sessions", str(session.query(SessionRow).count()))
    table.add_row("Providers", str(session.query(Provider).count()))
    console.print(table)


@providers_app.command("status")
def providers_status(as_json: bool = _JSON) -> None:
    """Show the coding agents and the free models: health, use, and who is paused until when."""
    if as_json:
        automation.answer(lambda: automation.providers(db()))
        return
    session = db()
    registry = ProviderRegistry(session)
    discoveries = asyncio.run(discover_providers())
    providers: list[Provider] = []
    for discovery in discoveries:
        provider = registry.upsert_discovered(discovery)
        providers.append(provider)
    session.commit()

    table = Table(title="Providers")
    table.add_column("Provider")
    table.add_column("Health")
    table.add_column("Authentication")
    table.add_column("Quota")
    for provider in providers:
        table.add_row(
            provider.display_name,
            provider.health_status,
            provider.authentication_status,
            "Quota information unavailable",
        )
    console.print(table)
    print_free_providers(console, session)


@providers_app.callback(invoke_without_command=True)
def providers_list(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        providers_list_cmd()


@providers_app.command("discover")
def providers_discover() -> None:
    """Show where each coding agent is installed and its version."""
    session = db()
    discoveries = asyncio.run(discover_providers())
    registry = ProviderRegistry(session)
    table = Table(title="Discovered Providers")
    table.add_column("Provider")
    table.add_column("Executable")
    table.add_column("Version")
    table.add_column("ACP")
    table.add_column("Usage")
    for discovery in discoveries:
        provider = registry.upsert_discovered(discovery)
        session.add(provider)
        table.add_row(
            discovery.display_name,
            discovery.executable_path or "missing",
            discovery.version or "unknown",
            "yes" if discovery.acp_supported or discovery.provider_type == "codex" else "no",
            "yes" if discovery.usage_supported else "no",
        )
    session.commit()
    console.print(table)


@providers_app.command("usage")
def providers_usage(
    provider: str | None = None,
    ask: bool = typer.Option(False, "--ask", help="Ask Antigravity and Codex now. Costs no turn"),
) -> None:
    """Show what is known about the quota of each coding agent, and since when."""
    terminal = _terminal()
    if ask:
        terminal._look_at_quota(now_please=True)
    names = [name for name in terminal._agents() if provider in {None, name}]
    if not names:
        _fail(f"There is no coding agent '{provider}'.", code=2)
    table = _table("Quota of the coding agents", "Agent", "Quota", "Known since", "How")
    for name in names:
        quota = quota_of(terminal.db, name)
        since = f"{quota.at.astimezone():%d %b %H:%M}" if quota.at is not None else "-"
        said = about_quota(terminal.db, name)
        if is_off(terminal.db, name):
            said = "switched off by you" + (", not asked" if ask else "")
        elif not terminal._installed(name):
            said = "not installed"
        table.add_row(name, said, since, quota.source or "-")
    console.print(table)


@providers_app.command("doctor")
def providers_doctor() -> None:
    """Check coding agents, including a live Copilot sign-in check on your account."""
    discoveries = asyncio.run(discover_providers(check_auth=True))
    table = Table(title="Provider Doctor")
    table.add_column("Provider")
    table.add_column("Installed")
    table.add_column("Version")
    table.add_column("Authentication")
    table.add_column("ACP")
    table.add_column("Usage")
    for discovery in discoveries:
        table.add_row(
            discovery.display_name,
            "yes" if discovery.executable_path or discovery.provider_type == "codex" else "no",
            discovery.version or "unknown",
            discovery.authentication,
            "yes" if discovery.acp_supported or discovery.provider_type == "codex" else "no",
            "supported only when documented" if discovery.usage_supported else "unknown",
        )
    console.print(table)


@providers_app.command("test")
def providers_test(
    provider: str | None = typer.Argument(
        None, help="Optional provider ID to test (tests all if omitted)"
    ),
    real: bool = typer.Option(False, "--real", help="Opt in to a real provider smoke turn"),
    cwd: str = typer.Option(None, "--cwd", help="Disposable repository or worktree path"),
) -> None:
    """Check providers; --real sends one harmless prompt to a coding agent."""
    if real:
        if not provider:
            console.print("[red]Pass a coding-agent provider ID with --real.[/red]")
            raise typer.Exit(code=2)
        from app.providers.antigravity.adapter import AntigravityACPProvider
        from app.providers.codex.adapter import CodexSDKProvider
        from app.providers.copilot.adapter import CopilotACPProvider

        adapter = {
            "antigravity": AntigravityACPProvider,
            "copilot": CopilotACPProvider,
            "codex": CodexSDKProvider,
        }.get(provider)
        if adapter is None:
            console.print(f"[red]Unknown coding-agent provider: {provider}[/red]")
            raise typer.Exit(code=2)

        if is_off(db(), provider):
            _fail(how_to_switch_on(db(), provider))
        about = find_project(db(), Path(cwd or Path.cwd()).resolve())
        kept = may_get_words(about.id if about is not None else None, "", Trust.ACCOUNT)
        if not kept.allowed:
            _fail(f"{kept.why} Name a disposable folder with --cwd.")
        provider_adapter = adapter()

        async def real_smoke() -> dict[str, str]:
            agentos_session_id = __import__("uuid").uuid4().hex
            session_result = await provider_adapter.create_session(
                {
                    "agentos_session_id": agentos_session_id,
                    "cwd": cwd or str(Path.cwd()),
                    "permission_mode": "READ_ONLY",
                }
            )
            result = await provider_adapter.send_message(
                str(session_result.provider_session_id),
                "Do not modify files. Reply with exactly: AgentOS real smoke OK",
            )
            provider_session_id = session_result.provider_session_id or ""
            await provider_adapter.cancel_session(provider_session_id)
            await provider_adapter.close_session(provider_session_id)
            return {
                "agentos_session_id": agentos_session_id,
                "provider_session_id": provider_session_id,
                "output": result.output,
            }

        try:
            smoke_result = asyncio.run(real_smoke())
        except Exception as exc:
            _fail(f"{provider} did not answer: {exc}")
        console.print(f"AgentOS session: {smoke_result['agentos_session_id']}")
        console.print(f"Provider session: {smoke_result['provider_session_id']}")
        console.print(f"Output: {smoke_result['output']}")
        return

    session = db()
    service = _get_provider_onboarding(session)
    try:
        if provider:
            reports = [asyncio.run(service.test_provider(provider))]
        else:
            reports = asyncio.run(service.test_all())
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from None
    console.print(_render_provider_group_table("Provider Tests", reports))


@app.command()
def agents() -> None:
    """List the roles agents can take."""
    session = db()
    table = _table("Agents", "Agent", "Role", "Enabled")
    for agent in session.query(Agent).all():
        table.add_row(short_id(agent.id), agent.logical_role, "yes" if agent.enabled else "no")
    console.print(table)


@sessions_app.callback(invoke_without_command=True)
def sessions_list(ctx: typer.Context, all_projects: bool = _EVERYWHERE) -> None:
    if ctx.invoked_subcommand is not None:
        return
    session = db()
    table = _table("Sessions", *SESSION_COLUMNS)
    rows = session.query(SessionRow).order_by(SessionRow.created_at.desc()).all()
    for cells in session_cells(session, _only_here(session, rows, all_projects)):
        table.add_row(*cells)
    console.print(table)


@sessions_app.command("inspect")
def sessions_inspect(session_id: str) -> None:
    """Show a session and its turns."""
    session = db()
    provider_session = _find(session, SessionRow, session_id, "session")
    table = Table(title="Provider Session")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("AgentOS Session", provider_session.id)
    table.add_row("Provider Session", provider_session.provider_session_id or "")
    provider = session.get(Provider, provider_session.provider_id)
    agent = provider.provider_type if provider is not None else "unknown"
    table.add_row("Agent", agent)
    table.add_row("Task", provider_session.task_id or "")
    table.add_row("Workspace", provider_session.workspace_id or "")
    table.add_row("Status", provider_session.status)
    console.print(table)

    turns = (
        session.query(ProviderTurn)
        .filter(ProviderTurn.session_id == provider_session.id)
        .order_by(ProviderTurn.started_at.asc())
        .all()
    )
    for turn in turns:
        table = Table(title="Provider Turn")
        table.add_column("Field")
        table.add_column("Value")
        table.add_row("Turn", turn.provider_turn_id or "")
        table.add_row("Status", turn.status)
        for cost in cost_of_seniors([(turn, agent)]):
            table.add_row("Cost", senior_cost_in_words(cost))
        table.add_row("Output", turn.final_output or "")
        console.print(table)


@sessions_app.command("attach")
def sessions_attach(session_id: str) -> None:
    """Not available: agents run inside AgentOS and cannot be joined."""
    console.print(f"[yellow]No live attachment available[/yellow] for {session_id}.")


@sessions_app.command("message")
def sessions_message(from_session_id: str, to_session_id: str, message: str) -> None:
    """Send a message from one session to another."""
    _only_a_person("give AgentOS work")
    session = db()
    sender = _find(session, SessionRow, from_session_id, "session")
    recipient = _find(session, SessionRow, to_session_id, "session")
    task = session.get(Task, recipient.task_id) if recipient.task_id else None
    if task is None or task.status in {TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value}:
        _fail("The task of that session is finished, so no agent would read the message.")
    message, left_out = without_typed_secrets(message)
    if left_out:
        _say(LEFT_OUT, style="yellow")
    stored = MessageService(session).send(
        project_id=sender.project_id,
        task_id=sender.task_id,
        from_session_id=sender.id,
        to_session_id=recipient.id,
        message_type="dependency_request",
        payload={"requirement": message},
    )
    _say(
        f"Message {short_id(stored.id)} is saved. The agent of that session gets it with its "
        "next turn."
    )


@tasks_app.callback(invoke_without_command=True)
def tasks_overview(
    ctx: typer.Context, all_projects: bool = _EVERYWHERE, as_json: bool = _JSON
) -> None:
    if not automation.only_behind(ctx, as_json):
        tasks_list(all_projects, as_json)


@tasks_app.command("list")
def tasks_list(all_projects: bool = _EVERYWHERE, as_json: bool = _JSON) -> None:
    """List the tasks of this project. `agentos tasks` does the same."""
    if as_json:
        automation.answer(
            lambda: automation.tasks(db(), _project_root(), everywhere=all_projects)
        )
        return
    session = db()
    project = find_project(session, _project_root())
    rows = session.query(Task).order_by(Task.created_at.asc()).all()
    here = project.name if project is not None else "none here"
    table = _table(f"Tasks ({'all projects' if all_projects else here})", "Task", "Status", "Name")
    for task in _only_here(session, rows, all_projects):
        table.add_row(short_id(task.id), task.status, Text(task.name))
    console.print(table)


@tasks_app.command("plan")
def tasks_plan(
    objective: str = typer.Argument(..., help="What to do, in your own words"),
    new: bool = typer.Option(False, "--new", help="Plan it again although it is in progress"),
    workflow: str | None = typer.Option(
        None, "--workflow", help="Kind of work, if AgentOS picks the wrong one"
    ),
) -> None:
    """Break an objective into tasks without running any."""
    _only_a_person("give AgentOS work")
    code = _terminal().plan_only(objective, force_new=new, workflow_id=workflow)
    if code:
        raise typer.Exit(code=code)


@tasks_app.command("execute")
def tasks_execute(
    task_id: str | None = typer.Argument(None, help="Task to run; the next ready one if omitted"),
    provider: str | None = typer.Option(
        None, "--provider", help="Coding agent: antigravity, copilot or codex"
    ),
    scope: str | None = typer.Option(None, "--scope", help="Files the task may change"),
    senior: bool = typer.Option(
        False, "--senior", help="Skip free models; also asks again after a free model answered"
    ),
    real: bool = typer.Option(False, "--real", hidden=True, help="Kept for older scripts"),
) -> None:
    """Run one task: the free model layer first where it suits, else a coding agent."""
    _only_a_person("give AgentOS work")
    _ = real
    terminal = _terminal()
    if terminal.project is None:
        _current_project(terminal.db)
    code = terminal.run_next(agent=provider, task_text=task_id, scope=scope, senior=senior)
    if code:
        raise typer.Exit(code=code)


@tasks_app.command("inspect")
def tasks_inspect(task_id: str, as_json: bool = _JSON) -> None:
    """Show a task and its history."""
    if as_json:
        automation.answer(
            lambda: automation.one_task(here := db(), _find(here, Task, task_id, "task"))
        )
        return
    session = db()
    task = _find(session, Task, task_id, "task")

    table = Table(title=f"Task {task.id}")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Name", task.name)
    table.add_row("Status", task.status)
    table.add_row("Role", task.role_required)
    table.add_row("Priority", str(task.priority))
    table.add_row("Retries", str(task.retry_count))
    table.add_row("Error", task.error_message or "")
    table.add_row("Worked on by", ", ".join(who_worked(session, task)))
    table.add_row("Workspace", task.workspace_id or "")
    table.add_row("Completed", task.completed_at.isoformat() if task.completed_at else "")
    console.print(table)

    checkpoints = (
        session.query(TaskCheckpoint)
        .filter(TaskCheckpoint.task_id == task.id)
        .order_by(TaskCheckpoint.created_at.asc())
        .all()
    )
    _say(f"In words: agentos tasks explain {short_id(task.id)}", style="dim")
    checkpoint_table = Table(title="Checkpoints")
    checkpoint_table.add_column("Time")
    checkpoint_table.add_column("Type")
    checkpoint_table.add_column("Payload")
    for checkpoint in checkpoints:
        checkpoint_table.add_row(
            checkpoint.created_at.isoformat(),
            checkpoint.checkpoint_type,
            str(checkpoint.payload_json),
        )
    console.print(checkpoint_table)


@tasks_app.command("explain")
def tasks_explain(
    task_id: str | None = typer.Argument(
        None, help="Objective or step; the last objective if omitted"
    ),
    full: bool = typer.Option(False, "--full", help="Everything that was recorded"),
    as_json: bool = typer.Option(False, "--json", help="Everything, for another program"),
) -> None:
    """Tell what happened with a task: who, why, what came out, what failed and what it cost."""
    session = db()
    task = _find(session, Task, task_id, "task") if task_id else _last_objective(session)
    _tell(session, task, full=full, as_json=as_json)


def _last_objective(session: Session) -> Task:
    project = _current_project(session)
    newest = (
        session.query(Task)
        .filter(Task.project_id == project.id, Task.role_required == OBJECTIVE_ROLE)
        .filter(Task.parent_task_id.is_(None))
        .order_by(Task.created_at.desc())
        .first()
    )
    if newest is None:
        _fail('Nothing was asked for in this project yet. Start with: agentos run "..."')
    return newest


def _tell(session: Session, task: Task, *, full: bool = False, as_json: bool = False) -> None:
    story = explain(session, task)
    if as_json:
        typer.echo(json.dumps(story.model_dump(mode="json"), indent=2))
        return
    for line, style in in_words(story, full=full):
        _say(wrapped(line, console.width) if console.is_terminal else line, style=style)
    if not full:
        _say(f"Everything: agentos tasks explain {short_id(task.id)} --full", style="dim")


@tasks_app.command("graph")
def tasks_graph(mermaid: bool = typer.Option(False, "--mermaid")) -> None:
    """Show tasks and what each one waits for."""
    session = db()
    project = find_project(session, _project_root())
    if project is None:
        console.print("[yellow]No task graph[/yellow]")
        return

    scheduler = DAGScheduler(session)
    scheduler.validate_project_graph(project.id)
    rows = scheduler.graph_rows(project.id)

    table = _table("Task Dependency Graph", "Task", "Status", "Name", "Waits for")
    for row in rows:
        task = row["task"]
        waits = ", ".join(short_id(item) for item in row["depends_on"]) or "nothing"
        table.add_row(short_id(task.id), task.status, Text(task.name), waits)
    console.print(table)

    if mermaid:
        console.print("```mermaid")
        console.print("graph TD")
        for row in rows:
            task = row["task"]
            console.print(f'  {task.id}["{task.name}"]')
            for dependency_id in row["depends_on"]:
                console.print(f"  {dependency_id} --> {task.id}")
        console.print("```")


@tasks_app.command("pause")
def tasks_pause(task_id: str) -> None:
    """Pause a running task."""
    session = db()
    try:
        task = DAGScheduler(session).pause(_find(session, Task, task_id, "task").id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(f"Task {task.id}: {task.status}")


@tasks_app.command("resume")
def tasks_resume(task_id: str) -> None:
    """Make a paused task ready again."""
    session = db()
    try:
        task = DAGScheduler(session).resume(_find(session, Task, task_id, "task").id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(f"Task {task.id}: {task.status}")


@tasks_app.command("cancel")
def tasks_cancel(task_id: str) -> None:
    """Cancel a task, also while it runs in another window."""
    session = db()
    try:
        task = DAGScheduler(session).cancel(_find(session, Task, task_id, "task").id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(f"Task {task.id}: {task.status}")


@tasks_app.command("retry")
def tasks_retry(task_id: str) -> None:
    """Make a failed task, or one whose change was not accepted, ready again."""
    session = db()
    try:
        task = _find(session, Task, task_id, "task")
        if reopen_for_correction(session, task) is None:
            task = DAGScheduler(session).retry(task.id)
    except (ValueError, RuntimeError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(f"Task {task.id}: {task.status}")


@tasks_app.command("replan")
def tasks_replan(
    task_id: str | None = typer.Argument(None, help="A step of the request; else the newest one"),
    but: str = typer.Option("", "--but", help="What should be different, in your own words"),
) -> None:
    """Plan a request another way after a step has failed. The agents hear what went wrong."""
    _only_a_person("give AgentOS work")
    terminal = _terminal()
    if terminal.project is None:
        _current_project(terminal.db)
    code = terminal.replan(task_id or "", but)
    if code:
        raise typer.Exit(code=code)


@tasks_app.command("reassign")
def tasks_reassign(task_id: str, provider_id: str) -> None:
    """Set the coding agent for a task."""
    _only_a_person("choose who does a step")
    session = db()
    task = _find(session, Task, task_id, "task")
    provider = session.query(Provider).filter(Provider.provider_type == provider_id).first()
    provider = provider or _find(session, Provider, provider_id, "provider")
    task.assigned_provider_id = provider.id
    session.add(task)
    session.commit()
    console.print(f"Task {task.id} reassigned to {provider.display_name}")


def _print_ownership(title: str, records: list) -> None:
    table = _table(title, "Task", "Access", "Path", "Status")
    for row in records:
        status = row.status + (f" until {row.expires_at:%Y-%m-%d %H:%M}" if row.expires_at else "")
        table.add_row(
            short_id(row.task_id), row.access_mode, Text(row.normalized_path or "./"), status
        )
    console.print(table)


@tasks_app.command("ownership")
def tasks_ownership(
    task_id: str,
    include_inactive: bool = typer.Option(False, "--all", help="Include released/expired records"),
) -> None:
    """Show which files a task may use."""
    session = db()
    task_id = _find(session, Task, task_id, "task").id
    try:
        records = FileOwnershipManager(session).inspect_task(
            task_id, include_inactive=include_inactive
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None

    _print_ownership(f"Files task {short_id(task_id)} may use", records)


@workspaces_app.callback(invoke_without_command=True)
def workspaces_list(ctx: typer.Context, all_projects: bool = _EVERYWHERE) -> None:
    if ctx.invoked_subcommand is not None:
        return
    session = db()
    table = _table("Workspaces", "Workspace", "Status", "Task", "Branch")
    rows = session.query(Workspace).order_by(Workspace.created_at.desc()).all()
    for ws in _only_here(session, rows, all_projects):
        table.add_row(short_id(ws.id), ws.status, short_id(ws.task_id), Text(ws.branch_name))
    console.print(table)


def _print_locks(title: str, locks: list) -> None:
    table = _table(title, "Lock", "State", "Task", "Type", "Path", "Expires")
    for lock in locks:
        table.add_row(
            short_id(lock.id),
            lock.lock_state,
            short_id(lock.task_id),
            lock.lock_type,
            Text(lock.resource_path or "./"),
            f"{lock.expires_at:%Y-%m-%d %H:%M}",
        )
    console.print(table)


@workspaces_app.command("inspect")
def workspaces_inspect(workspace_id: str) -> None:
    """Show a workspace and its locks."""
    session = db()
    ws = _find(session, Workspace, workspace_id, "workspace")

    table = Table(title=f"Workspace {ws.id}")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Project", ws.project_id)
    table.add_row("Task", ws.task_id or "")
    table.add_row("Branch", ws.branch_name)
    table.add_row("Worktree", ws.worktree_path)
    table.add_row("Status", ws.status)
    table.add_row("Ownership Summary", str(ws.file_ownership_json or {}))
    table.add_row("Created", ws.created_at.isoformat())
    console.print(table)

    locks = WorkspaceLockManager(session).inspect_locks(workspace_id=ws.id)
    _print_locks("Active Locks", locks)


@workspaces_app.command("locks")
def workspaces_locks(
    project_id: str | None = typer.Option(None, "--project", help="Filter by project ID"),
    include_inactive: bool = typer.Option(False, "--all", help="Include released/reclaimed locks"),
    all_projects: bool = _EVERYWHERE,
) -> None:
    """List file locks."""
    session = db()
    locks = WorkspaceLockManager(session).inspect_locks(
        project_id=project_id, include_inactive=include_inactive
    )
    everywhere = all_projects or project_id is not None
    _print_locks("Workspace Locks", _only_here(session, locks, everywhere))


@workspaces_app.command("ownership")
def workspaces_ownership(
    workspace_id: str,
    include_inactive: bool = typer.Option(False, "--all", help="Include released/expired records"),
) -> None:
    """Show which files a workspace may use."""
    session = db()
    workspace_id = _find(session, Workspace, workspace_id, "workspace").id
    try:
        records = FileOwnershipManager(session).inspect_workspace(
            workspace_id, include_inactive=include_inactive
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None

    _print_ownership(f"Files workspace {short_id(workspace_id)} may use", records)


@workspaces_app.command("gc")
def workspaces_gc() -> None:
    """Remove worktrees of finished tasks. Unmerged branches and unsaved changes are kept."""
    _only_a_person("clean up finished work")
    session = db()
    result = WorkspaceService(session).gc_worktrees(_current_project(session))
    _say(f"Removed {len(result['cleaned'])} worktree(s), kept {len(result['skipped'])}.")
    for branch in result["kept_branches"]:
        _say(f"Kept branch {branch}: it has commits that are not merged.")


def _status_badge(status_value: str) -> Text:
    colors = {
        "READY_FOR_REVIEW": "yellow",
        "APPROVED": "green",
        "MERGED": "bold green",
        "CHECKS_FAILED": "red",
        "REJECTED": "red",
        "MERGE_FAILED": "bold red",
        "CANCELLED": "dim",
    }
    color = colors.get(status_value, "cyan")
    return Text(status_value, style=color)


@integration_app.command("proposals")
def integration_proposals(
    project_id: str | None = typer.Option(None, "--project", help="Filter by project ID"),
    status: str | None = typer.Option(None, "--status", help="Filter by proposal status"),
    all_projects: bool = _EVERYWHERE,
    as_json: bool = _JSON,
) -> None:
    """List proposals."""
    if as_json:
        automation.answer(
            lambda: automation.changes(
                db(), _project_root(), project_id=project_id, status=status, everywhere=all_projects
            )
        )
        return
    session = db()
    proposals = IntegrationProposalService(session).list_proposals(
        project_id=project_id, status=status
    )
    table = _table("Integration Proposals", "Proposal", "Status", "Into", "Files")
    for proposal in _only_here(session, proposals, all_projects or project_id is not None):
        files = ", ".join((proposal.changed_files_json or [])[:4])
        table.add_row(
            short_id(proposal.id),
            _status_badge(proposal.status),
            Text(proposal.target_branch),
            Text(files),
        )
    console.print(table)


@integration_app.command("inspect")
def integration_inspect(proposal_id: str) -> None:
    """Show everything known about a proposal."""
    session = db()
    service = IntegrationProposalService(session)
    proposal_id = _find(session, IntegrationProposal, proposal_id, "proposal").id
    try:
        summary = service.get_summary(proposal_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None

    verification = summary["verification"]
    conflicts = summary["conflicts"]
    table = Table(title=f"Integration Proposal {proposal_id}")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Status", _status_badge(str(summary["status"])))
    table.add_row("Task", f"{summary['task_id']} ({summary['task_name']})")
    table.add_row("Requesting Agent", str(summary["requesting_agent_id"] or ""))
    table.add_row("Source Branch", str(summary["source_branch"]))
    table.add_row(
        "Target Branch",
        f"{summary['target_branch']} ({'protected' if summary['target_protected'] else 'normal'})",
    )
    table.add_row("Base Commit", str(summary["base_commit"]))
    table.add_row("Head Commit", str(summary["head_commit"]))
    table.add_row("Version", f"v{summary['version']}")
    table.add_row("Diff Hash", str(summary["diff_hash"]))
    table.add_row("Approved Diff Hash", str(summary["approved_diff_hash"] or ""))
    table.add_row("Changed Files", ", ".join(summary["changed_files"]) or "none")
    if isinstance(verification, dict):
        table.add_row(
            "Verification",
            f"lint={verification.get('lint', 'not_run')} "
            f"typecheck={verification.get('typecheck', 'not_run')} "
            f"tests={verification.get('tests', 'not_run')} "
            f"security={verification.get('security', 'not_run')}",
        )
        failed = verification.get("failed_checks", [])
        table.add_row("Failed Checks", ", ".join(failed) if failed else "none")
    if isinstance(conflicts, dict):
        merge_c = conflicts.get("merge_conflicts", {})
        table.add_row("Conflicts", str(merge_c))
    table.add_row("Error", str(summary["error_message"] or ""))
    table.add_row("Approved By", str(summary["approved_by"] or ""))
    table.add_row("Merge Commit", str(summary["merge_commit"] or ""))
    console.print(table)


@integration_app.command("diff")
def integration_diff(proposal_id: str) -> None:
    """Show a proposal's changes exactly as they are."""
    proposal = _find(db(), IntegrationProposal, proposal_id, "proposal")
    print_diff(
        console,
        f"Proposal {proposal.id} (diff hash: {proposal.diff_hash})",
        proposal.diff_text or "",
        page=TerminalPromptDriver().is_interactive(),
    )


@integration_app.command("quality")
def integration_quality(proposal_id: str) -> None:
    """Show what was checked about a proposal, against which source, and what nobody looked at."""
    session = db()
    entries = quality_of(session, _find(session, IntegrationProposal, proposal_id, "proposal"))
    for dimension, lines in one_by_one(entries):
        console.print(Text(dimension, style="bold"))
        for line in lines:
            _say(indented(line, console.width))
    _say("")
    for line in in_short(entries) or ["Nothing is known about this change yet."]:
        _say(line)
    _say(NOT_ALL)


def _verify(proposal_id: str) -> IntegrationProposal:
    session = db()
    proposal = _find(session, IntegrationProposal, proposal_id, "proposal")
    human = "cli" if TerminalPromptDriver().is_interactive() else None
    try:
        return IntegrationProposalService(session).refresh_proposal(proposal.id, human_actor=human)
    except (ValueError, ProposalError, GitIntegrationError) as exc:
        _fail(exc)


@integration_app.command("verify")
def integration_verify(proposal_id: str, as_json: bool = _JSON) -> None:
    """Run a proposal's checks again, for example after approving a command."""
    if as_json:
        automation.answer(lambda: automation.verified(_verify(proposal_id)))
        return
    proposal = _verify(proposal_id)
    _say(f"Proposal {proposal.id}: {proposal.status}")
    for check in (proposal.verification_json or {}).get("checks") or []:
        _say(f"  {check['check_type']}: {check['status']}  {check['command']}")
    if proposal.error_message:
        _fail(proposal.error_message)
    if (proposal.verification_json or {}).get("status") == "NOT_CONFIGURED":
        _say(NO_CHECKS, style="yellow")


def _require_terminal(action: str) -> None:
    """Without a person at a terminal, silence must never count as a yes."""
    if not TerminalPromptDriver().is_interactive():
        _fail(f"Nobody can confirm this without a terminal. Add --yes to {action} it.", code=2)


@integration_app.command("approve")
def integration_approve(
    proposal_id: str,
    actor: str = typer.Option("cli", "--actor", help="Approver identity"),
    note: str = typer.Option("", "--note", help="Optional approval note"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Approve without interactive prompt"),
    accept_unverified: bool = typer.Option(
        False, "--accept-unverified", help="Approve even though no checks have passed"
    ),
) -> None:
    """Approve the exact current changes of a proposal."""
    _only_a_person("approve a change")
    session = db()
    service = IntegrationProposalService(session)
    proposal_id = _find(session, IntegrationProposal, proposal_id, "proposal").id
    try:
        summary = service.get_summary(proposal_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None

    if not yes:
        _require_terminal("approve")
        console.print(
            f"Approve {proposal_id}: {summary['source_branch']} -> {summary['target_branch']} "
            f"(v{summary['version']}, diff={str(summary['diff_hash'])[:12]})"
        )
        for line in in_short(quality_of(session, service.get_proposal(proposal_id))):
            _say(f"  {line}")
        for line in said_about(service.get_proposal(proposal_id).diff_text or ""):
            _say(f"  {line}")
        if not typer.confirm("Confirm approval?", default=False):
            console.print("[yellow]Approval aborted[/yellow]")
            raise typer.Exit(code=1)

    try:
        proposal = service.approve(
            proposal_id, actor=actor, note=note or None, accept_unverified=accept_unverified
        )
    except (ValueError, StaleProposalError, InvalidProposalTransitionError, ProposalError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(
        f"Proposal {proposal.id}: {proposal.status} "
        f"(bound diff={proposal.approved_diff_hash[:12] if proposal.approved_diff_hash else ''})"
    )
    for line in said_about(proposal.diff_text or "") if yes else []:
        _say(line)
    notice = review_notice(session, proposal)
    if notice is not None:
        text, review = notice
        again = " --senior" if review and review.status == TaskStatus.COMPLETED.value else ""
        _say(f"{text}: agentos tasks execute {review.id[:8]}{again}" if review else text)


@integration_app.command("reject")
def integration_reject(
    proposal_id: str,
    what_is_wrong: str = typer.Argument(None, help="What the agent should correct"),
    reason: str = typer.Option("The reviewer gave no reason", "--reason", help="The same"),
    actor: str = typer.Option("cli", "--actor", help="Reviewer identity"),
) -> None:
    """Reject a proposal."""
    _only_a_person("reject a change")
    session = db()
    said, left_out = without_typed_secrets(what_is_wrong or reason)
    if left_out:
        _say(LEFT_OUT, style="yellow")
    try:
        proposal = IntegrationProposalService(session).reject(
            _find(session, IntegrationProposal, proposal_id, "proposal").id,
            actor=actor,
            reason=said,
        )
    except (ValueError, InvalidProposalTransitionError, ProposalError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    _say(f"Proposal {proposal.id}: {proposal.status} ({said})")
    _say(f"To have it corrected: agentos tasks execute {proposal.task_id[:8]}")


@integration_app.command("apply")
def integration_apply(
    proposal_id: str,
    actor: str = typer.Option("cli", "--actor", help="Operator identity"),
    allow_protected: bool = typer.Option(
        False, "--allow-protected", help="Explicitly permit merging into a protected branch"
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Apply without interactive prompt"),
) -> None:
    """Merge an approved proposal into its target branch. Nothing is pushed."""
    _only_a_person("merge a change")
    session = db()
    service = IntegrationProposalService(session)
    proposal_id = _find(session, IntegrationProposal, proposal_id, "proposal").id
    try:
        summary = service.get_summary(proposal_id)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None

    if not yes:
        _require_terminal("apply")
        console.print(
            f"Apply {proposal_id}: merge {summary['source_branch']} -> {summary['target_branch']}"
        )
        if not typer.confirm("Proceed with merge (no remote push)?", default=False):
            console.print("[yellow]Apply aborted[/yellow]")
            raise typer.Exit(code=1)

    try:
        proposal = service.apply(
            proposal_id, actor=actor, allow_protected=allow_protected,
            say=_say, ask=TerminalPromptDriver().confirm_ask,
        )  # fmt: skip
    except (
        ValueError,
        StaleProposalError,
        InvalidProposalTransitionError,
        MainBranchProtectionError,
        GitIntegrationError,
        ProposalError,
    ) as exc:
        _fail(exc)  # As it is: a hook of the person can say anything, also "[/]".
    console.print(
        f"Proposal {proposal.id}: {proposal.status} "
        f"(merge_commit={proposal.merge_commit})"
    )
    merged = session.get(Task, proposal.task_id)
    if merged is not None:
        # The terminal does the same after a merge: the objective ends with its last step.
        root = WorkflowEngine(session).sync_objective(merged)
        session.commit()
        if root is not None and root.status == TaskStatus.COMPLETED.value:
            _say("Everything planned for this objective is done.")
            print_summary(console, session, root, from_shell=True)
            return
    _say(f"To take it back: agentos integration undo {short_id(proposal.id)}")


@integration_app.command("undo")
def integration_undo(
    proposal_id: str = typer.Argument(None, help="The change; the one merged last if omitted"),
    allow_protected: bool = typer.Option(
        False, "--allow-protected", help="With --yes: also on a protected branch such as main"
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do it without a question"),
) -> None:
    """Take a merged change back with a new commit, or bring it back again. Nothing is pushed."""
    _only_a_person("take a merged change back")
    from app.tui.consent import NobodyToAskError
    from app.tui.undo import undo_change

    session = db()
    project = _current_project(session)
    row = _find(session, IntegrationProposal, proposal_id, "proposal") if proposal_id else None
    try:
        done = undo_change(
            session, project, row, console=console, say=_say, actor="cli", yes=yes,
            again="agentos integration undo {id}", allow_protected=allow_protected,
        )  # fmt: skip
    except NobodyToAskError as exc:
        _fail(exc, code=2)
    except (ValueError, ProposalError, GitIntegrationError, MainBranchProtectionError) as exc:
        _fail(exc)
    if not done:
        raise typer.Exit(code=1)


def _routing_mode(project_id: str | None = None) -> RoutingMode:
    """Read routing from the saved policy and the settings of the project, and nothing else."""
    return RoutingMode(project_policy(project_id).routing_mode.lower())


def _project_id_here(session: Session) -> str | None:
    project = find_project(session, _project_root())
    return project.id if project is not None else None


@providers_app.command("configure")
def providers_configure(provider: str) -> None:
    """Guide secure local configuration without printing or accepting secrets in chat."""
    guides = {
        "groq": "GROQ_API_KEY",
        "gemini": "GEMINI_API_KEY",
        "sambanova": "SAMBANOVA_API_KEY",
        "openrouter": "OPENROUTER_API_KEY",
        "cloudflare": "CLOUDFLARE_API_TOKEN and CLOUDFLARE_ACCOUNT_ID",
        "nvidia_nim": "NVIDIA_API_KEY",
    }
    key = {"nvidia": "nvidia_nim"}.get(provider.lower(), provider.lower())
    if key == "ollama":
        _say(as_said_here("Ollama runs models on this Mac."))
        _say("1. Install and start Ollama from https://ollama.com")
        _say("2. Get a small model: ollama pull gemma3:1b")
        _say("3. Let AgentOS find it: agentos models discover")
        _say("Set OLLAMA_HOST only if Ollama does not run at http://127.0.0.1:11434.")
        _say("AgentOS never downloads models by itself.")
        return
    if key not in guides:
        _fail(f"Unknown inference provider: {provider}", code=2)
    _say(as_said_here(f"1. Store the key in your Keychain: agentos connect {key}"))
    _say(f"   (or set {guides[key]} in your own shell)")
    if key in {"groq", "gemini"}:
        _say("2. Add the client library to AgentOS's environment: pip install 'agentos[inference]'")
    _say(f"3. Check it: agentos inference test {key}")
    _say("Paid models stay blocked: only models confirmed as free are used.")


@models_app.callback(invoke_without_command=True)
def models_list(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is not None:
        return
    session = db()
    models = InferenceModelRegistry(session).list_models(enabled_only=False)
    table = _table("Inference Models", "Model", "Provider", "Tools", "Context", "Cost")
    for model in models:
        tools = {True: "yes", False: "no", None: "unknown"}[model.capabilities.tool_calling]
        table.add_row(
            model.model_id,
            f"{model.provider_type} ({model.execution_location})",
            tools,
            str(model.context_limit or "unknown"),
            model.cost_classification.value,
        )
    console.print(table)


@models_app.command("discover")
def models_discover(
    show_all: bool = typer.Option(False, "--all", help="Also list models AgentOS cannot use"),
) -> None:
    """Find the models your providers offer. Nothing is downloaded."""
    session = db()
    registry = InferenceModelRegistry(session)
    result = asyncio.run(
        discover_inference_ecosystem(
            registry=registry,
            credential_manager=CredentialManager(session),
        )
    )

    health_table = Table(title="Inference Provider Health")
    health_table.add_column("Provider")
    health_table.add_column("Status")
    health_table.add_column("SDK")
    health_table.add_column("Detail")
    for h in result["health"]:
        health_table.add_row(
            h.provider_type,
            h.status,
            "yes" if h.sdk_installed else "missing",
            h.message or "",
        )
    console.print(health_table)

    models_table = Table(title="Discovered Models")
    models_table.add_column("Provider")
    models_table.add_column("Model ID")
    models_table.add_column("Params")
    models_table.add_column("Context")
    models_table.add_column("Tools")
    models_table.add_column("Cost")
    registered = registry.list_models()
    shown = [m for m in registered if show_all or could_be_used(m)]
    for m in shown:
        tools_text = (
            "yes"
            if m.capabilities.tool_calling is True
            else ("no" if m.capabilities.tool_calling is False else "unknown")
        )
        models_table.add_row(
            m.provider_type,
            m.model_id,
            m.parameter_size or "unknown",
            str(m.context_limit or "unknown"),
            tools_text,
            m.cost_classification.value,
        )
    console.print(models_table)
    if left := len(registered) - len(shown):
        _say(
            f"{left} more cannot be used: they have a price, are not for text, or do not say how "
            "much text they accept. `agentos models discover --all` lists them."
        )


@models_app.command("status")
def models_status() -> None:
    """Count registered models."""
    session = db()
    models = InferenceModelRegistry(session).list_models(enabled_only=True)
    console.print(f"Enabled inference models: {len(models)}")
    for model in models:
        console.print(
            f"  {model.provider_type}:{model.model_id} "
            f"({model.execution_location}, cost={model.cost_classification.value})"
        )


@models_app.command("allow")
def models_allow(
    provider: str = typer.Argument(..., help="For example groq or openrouter"),
    names: Annotated[
        list[str] | None, typer.Argument(help="Models to allow; asked for if left out")
    ] = None,
    withdraw: bool = typer.Option(False, "--withdraw", help="Block them again (all, if no name)"),
    senior: bool = typer.Option(
        False, "--senior", help="Also let them plan, review and change files like a senior agent"
    ),
) -> None:
    """Allow hosted models that your free plan covers, one by one, for 30 days.

    AgentOS cannot see what a provider would charge, so every hosted model is blocked at first.
    """
    from app.workspaces.verification_approval import _has_interactive_terminal

    name = provider.strip().lower()
    if name not in HOSTED_PROVIDERS:
        _fail(f"Choose one of: {', '.join(HOSTED_PROVIDERS)}", code=2)
    session = db()
    if withdraw:
        ended = [
            model
            for asked in (names or [None])
            for model in withdraw_approvals(session, name, asked)
        ]
        _say(f"Blocked again: {', '.join(ended)}" if ended else "None of them was allowed.")
        return
    _only_a_person("allow a model")
    known = InferenceModelRegistry(session).list_models(provider_type=name)
    if not known:
        _fail(
            f"No models of {name} are known yet. Connect it with `agentos connect {name}`, then "
            "run `agentos models discover`.",
            code=2,
        )
    free = {CostClassification.FREE_LOCAL, CostClassification.FREE_TIER_VERIFIED}
    choices = [model for model in known if could_be_used(model)]
    if not choices:
        _fail(
            f"{name} lists no model that AgentOS can use safely. They have a price, are not for "
            "text, or the provider does not say how much text they accept."
        )
    if not _has_interactive_terminal():
        _fail("Only a person at a terminal can allow a model.", code=2)
    terms = ProviderConnectionRegistry().require(name).docs_url
    if not names:
        table = _table(f"Models of {name}", "No.", "Model", "Price", "Now")
        for number, model in enumerate(choices, start=1):
            unpriced = model.cost_classification == CostClassification.UNKNOWN
            allowed = model.cost_classification in free
            table.add_row(
                str(number),
                Text(model.model_id),
                "not published" if unpriced else "listed as free",
                "allowed" if allowed else "blocked",
            )
        console.print(table)
        _say(f"Look up which of them your free plan includes: {terms}")
        typed = TerminalPromptDriver().ask_line("Numbers to allow, separated by commas: ") or ""
        picked = [part.strip() for part in typed.split(",") if part.strip()]
        if not picked or any(
            not part.isdecimal() or not 1 <= int(part) <= len(choices) for part in picked
        ):
            _fail("Nothing was allowed.")
        chosen = [choices[int(part) - 1] for part in dict.fromkeys(picked)]
    else:
        by_name = {model.model_id: model for model in choices}
        if unknown := [item for item in names if item not in by_name]:
            _fail(
                f"Cannot be allowed: {', '.join(unknown)}. Each has a price, is not for text, "
                "or is unknown.",
                code=2,
            )
        chosen = [by_name[item] for item in dict.fromkeys(names)]
    _say(
        f"You are about to allow: {', '.join(model.model_id for model in chosen)}\n"
        f"Say yes only if your {name} account has no payment method and its free plan includes "
        f"exactly these models. AgentOS then sends them questions and parts of your project's "
        "files. Free plans may keep them or use them for training.\n"
        f"This holds for {APPROVAL_DAYS} days, until you change the key with AgentOS, or until a "
        "model reports a cost."
    )
    marked = {key[1] for key in senior_models(session) if key[0] == name}
    if kept := [model.model_id for model in chosen if model.model_id in marked and not senior]:
        _say(
            f"Already at senior level, and it stays so: {', '.join(kept)}. To end it: "
            f"agentos models allow {name} {kept[0]} --withdraw"
        )
    if senior:
        _say(
            "At senior level they also write plans, review changes, and change the files you name "
            "for a step. AgentOS uses them when your coding agents have no quota left, or for a "
            "review of a change that the only other agent wrote. You still approve every merge. "
            "They get up to 32,000 tokens per request, so a free plan is used up faster."
        )
    if not TerminalPromptDriver().confirm_ask("Allow these models?"):
        _fail("Nothing was allowed.")
    ends = approve_models(session, chosen, terms_url=terms, senior=senior)
    _say(f"Allowed until {ends:%Y-%m-%d}: {', '.join(model.model_id for model in chosen)}")
    if name in SEES_PICTURES and not is_off(session, name):
        _find_out_who_sees(session, chosen)


def _find_out_who_sees(session: Session, models: list[ModelProfileInfo]) -> None:
    """Show each model a small test picture of AgentOS. The lists of the providers do not say it."""
    _say("Asking with a small test picture whether they can see. Nothing of your project is sent.")
    registry = InferenceModelRegistry(session)
    records = _probe(session, models, "vision")
    for info, record in zip(models, records, strict=True):
        registry.record_probe(info, record)
    if seeing := [m.model_id for m, r in zip(models, records, strict=True) if r.supported]:
        _say(
            f"Can see pictures: {', '.join(seeing)}. They look at charts and other pictures that a "
            "task has made. In ASK mode AgentOS asks you before the first one. In AUTO_EDIT mode "
            "it does not ask. To switch it off: agentos policy set --no-show-pictures"
        )
    elif all(record.supported is None for record in records):
        _say("None of them has shown that it sees pictures, so they get none.")


def _probe(
    session: Session, models: list[ModelProfileInfo], capability: ProbeCapability
) -> list[ProbeRecord]:
    """One request to each model, one after the other. They share one small free plan."""
    adapters = build_default_inference_providers(credential_manager=CredentialManager(session))

    async def ask() -> list[ProbeRecord]:
        try:
            return [
                await probe_capability(adapters[info.provider_type], info, capability)
                for info in models
            ]
        finally:
            for adapter in adapters.values():
                await adapter.close()

    return asyncio.run(ask())


@models_app.command("allow-search")
def models_allow_search(
    provider: str = typer.Argument(..., help="tavily, brave_search or exa"),
    withdraw: bool = typer.Option(False, "--withdraw", help="Stop using it"),
) -> None:
    """Let research steps search the web with a provider's free plan, for 30 days."""
    from app.workspaces.verification_approval import _has_interactive_terminal

    name = provider.strip().lower()
    if name not in SEARCH_PROVIDERS:
        _fail(f"Choose one of: {', '.join(SEARCH_PROVIDERS)}", code=2)
    session = db()
    if withdraw:
        ended = withdraw_approvals(session, name)
        _say(f"{name} is not used any more." if ended else f"{name} was not allowed.")
        return
    _only_a_person("allow a web search")
    if not _has_interactive_terminal():
        _fail("Only a person at a terminal can allow this.", code=2)
    terms = ProviderConnectionRegistry().require(name).docs_url
    _say(
        f"Look up what the free plan of {name} includes: {terms}\n"
        f"Say yes only if your account has no payment method. AgentOS then sends {name} the "
        "questions you ask for research, but nothing from your project.\n"
        f"This holds for {APPROVAL_DAYS} days, or until you change the key with AgentOS."
    )
    if not TerminalPromptDriver().confirm_ask(f"Allow web search with {name}?"):
        _fail("Nothing was allowed.")
    ends = approve_search(session, name, terms_url=terms)
    _say(f"Allowed until {ends:%Y-%m-%d}. If it has no key yet: agentos connect {name}")


@models_app.command("probe")
def models_probe(
    model: str,
    capability: str = typer.Option(
        "tool_calling", "--capability", help="Or structured_output, or vision"
    ),
    provider: str | None = typer.Option(None, "--provider"),
    confirm: bool = typer.Option(False, "--confirm", help="Send one real request to the model"),
) -> None:
    """Test once whether a model supports a capability.

    The answer is kept for 24 hours, or for 30 days if it is about seeing pictures (vision).
    """
    if capability not in PROBE_CAPABILITIES:
        _fail(f"Unknown capability. Choose: {', '.join(PROBE_CAPABILITIES)}", code=2)
    session = db()
    registry = InferenceModelRegistry(session)
    info = registry.get_model(model, provider_type=provider)
    if info is None:
        _fail(f"Unknown model: {model}. Run `agentos models discover` first.")
    free = {CostClassification.FREE_LOCAL, CostClassification.FREE_TIER_VERIFIED}
    if info.cost_classification not in free:
        _fail(
            f"{model} is not allowed as free, so AgentOS will not send it anything. If your free "
            f"plan includes it: agentos models allow {info.provider_type} {model}",
            code=2,
        )
    if is_off(session, info.provider_type):
        _fail(how_to_switch_on(session, info.provider_type), code=2)
    question = f"Send one small request to {info.provider_type}:{info.model_id}?"
    if not confirm and not TerminalPromptDriver().confirm_ask(question):
        _fail("Not sent. Add --confirm to allow one real request.", code=2)
    [record] = _probe(session, [info], capability)
    registry.record_probe(info, record)
    answer = {True: "supported", False: "not supported", None: "still unknown"}[record.supported]
    _say(f"{info.model_id} {capability}: {answer} ({record.evidence})")


@models_app.command("inspect")
def models_inspect(model: str) -> None:
    """Show what is known about a model."""
    session = db()
    info = InferenceModelRegistry(session).get_model(model)
    if info is None:
        console.print(f"[red]Model not found in registry: {model}[/red]")
        raise typer.Exit(code=1)
    table = Table(title=f"Model {info.provider_type}:{info.model_id}")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Provider", info.provider_type)
    table.add_row("Display Name", info.display_name)
    table.add_row("Location", info.execution_location)
    table.add_row("Privacy Tier", info.privacy_tier)
    table.add_row("Cost Class", info.cost_classification.value)
    table.add_row("Parameter Size", info.parameter_size or "unknown")
    table.add_row("Size Bytes", str(info.size_bytes) if info.size_bytes is not None else "unknown")
    table.add_row("Context Limit", str(info.context_limit or "unknown"))
    table.add_row("Max Output", str(info.max_output or "unknown"))
    table.add_row("Tool Calling", str(info.capabilities.tool_calling))
    table.add_row("Structured Output", str(info.capabilities.structured_output))
    table.add_row("Streaming", str(info.capabilities.streaming))
    table.add_row("Raw Capabilities", ", ".join(info.capabilities.raw_capabilities) or "none")
    table.add_row(
        "Billing Verified",
        f"api={info.billing.api_access_configured} "
        f"paid_auth={info.billing.paid_usage_authorized} "
        f"quota_known={info.billing.remaining_quota_known}",
    )
    console.print(table)


@inference_app.command("test")
def inference_test(provider: str) -> None:
    """Check whether a model provider is reachable and accepts your key."""
    adapters = build_default_inference_providers()
    adapter = adapters.get(provider.lower())
    if adapter is None:
        console.print(f"[red]Unknown inference provider: {provider}[/red]")
        raise typer.Exit(code=2)

    async def _check():
        try:
            health = await adapter.health_check()
            return health
        finally:
            await adapter.close()

    health = asyncio.run(_check())
    console.print(f"Provider: {health.provider_type}")
    console.print(f"Status: {health.status}")
    console.print(f"SDK Installed: {'yes' if health.sdk_installed else 'no'}")
    console.print(f"Authenticated: {'yes' if health.authenticated else 'no'}")
    if health.message:
        console.print(f"Detail: {health.message}")
    if health.status != "HEALTHY":
        raise typer.Exit(code=1)


@inference_app.command("run")
def inference_run(
    model: str,
    prompt: str,
    provider: str = typer.Option("ollama", "--provider", help="Inference provider type"),
    max_tokens: int = typer.Option(128, "--max-tokens", help="Maximum output tokens"),
    keep_alive: str | None = typer.Option(None, "--keep-alive", help="Ollama keep_alive (e.g. 0)"),
) -> None:
    """Send one prompt to a model and show its answer. Only free models are asked."""
    _only_a_person("give AgentOS work")
    prompt = _without_keys(prompt)
    session = db()
    config = InferenceConfig(default_mode=_routing_mode(_project_id_here(session)))
    if keep_alive is not None:
        config.ollama.keep_alive = 0 if keep_alive == "0" else keep_alive
    adapters = build_default_inference_providers(
        config, credential_manager=CredentialManager(session)
    )
    name = provider.lower()
    if name not in adapters:
        console.print(f"[red]Unknown inference provider: {provider}[/red]")
        raise typer.Exit(code=2)
    local_only = config.default_mode in {RoutingMode.LOCAL, RoutingMode.LOCAL_ONLY}
    here = isinstance(adapters[name], RunsWhere) and adapters[name].runs_here(model)
    about = _project_id_here(session)
    marked = class_of_project(about)
    decision = may_get_words(about, prompt, Trust.HERE if here else Trust.FREE)
    if not decision.allowed:
        question = (
            f"{decision.why} People at {name} may read what is sent. Send this one prompt all the "
            "same?"
        )
        if not decision.may_ask or not ask_person(question):  # A piped "y" is no person.
            note_refusal(session, None, f"{name}:{model}", decision, project_id=about)
            _fail(f"{decision.why} Nothing was sent.", code=2)
        note_answer_about_words(session, about, f"{name}:{model}")

    async def _run() -> InferenceResponse:
        registry = InferenceModelRegistry(session)
        try:
            if name == "ollama":
                await discover_inference_ecosystem(
                    registry=registry, providers={name: adapters[name]}, close_after=False
                )
            # The same rules as for every other request: cost, privacy, memory and limits.
            response, _plan = await InferenceWorkerPool(
                session, adapters, config=config
            ).execute_routed(
                requirement=RoutingRequirement(
                    project_id=about,
                    said_yes_in=marked.value,
                    task_type="general_reasoning",
                    max_output_tokens=max_tokens,
                    mode=RoutingMode.MANUAL,
                    preferred_provider=name,
                    preferred_model=model,
                    person_said_yes=True,  # They have typed it here, for this very model.
                    budget_policy=BudgetPolicy.FREE_ONLY,
                    privacy=(
                        PrivacyPolicy.LOCAL_ONLY if local_only else PrivacyPolicy.LOCAL_PREFERRED
                    ),
                ),
                messages=[ChatMessage(role="user", content=prompt)],
            )
            return response
        finally:
            for adapter in adapters.values():
                await adapter.close()

    try:
        resp = asyncio.run(_run())
    except NoEligibleModelError as exc:
        if is_off(session, name):
            _fail(how_to_switch_on(session, name), code=2)
        reasons = {
            item["reason"]
            for item in (exc.route_plan.excluded if exc.route_plan else [])
            if (item["provider"], item["model"]) == (name, model)
        }
        why = ", ".join(sorted(reasons)) or "it is not known. Run `agentos models discover`"
        _fail(f"{model} was not asked: {why}", code=2)
    except Exception as exc:
        said = plain_error(exc.info.message if isinstance(exc, InferenceError) else str(exc))
        console.print("[red]Inference failed[/red]:", Text(SecretRedactor().redact_text(said)))
        raise typer.Exit(code=1) from None
    console.print(resp.content)
    console.print(
        f"[dim]tokens={resp.usage.total_tokens} "
        f"duration={resp.duration_seconds}s confidence={resp.usage.confidence.value}[/dim]"
    )


@routing_app.command("status")
def routing_status() -> None:
    """Show the routing mode and its limits."""
    _url, file = resolve_database_url(cli_database=_CLI_DATABASE_OVERRIDE)
    # It also answers before `agentos setup`, when no project is known yet.
    mode = _routing_mode(_project_id_here(db()) if file is None or file.exists() else None)
    cfg = InferenceConfig(default_mode=mode)
    table = Table(title="Inference Routing Status")
    table.add_column("Setting")
    table.add_column("Value")
    table.add_row("Active Mode", cfg.default_mode.value)
    table.add_row("Max Total Workers", str(cfg.max_total_workers))
    table.add_row("Ollama Max Loaded Models", str(cfg.ollama.max_loaded_models))
    table.add_row("Ollama Max Concurrency", str(cfg.ollama.max_concurrency))
    table.add_row("Groq Max Concurrency", str(cfg.groq.max_concurrency))
    table.add_row("Gemini Max Concurrency", str(cfg.gemini.max_concurrency))
    table.add_row("Paid API Usage Enabled", str(cfg.paid_api_usage.enabled))
    table.add_row("Max Model Bytes (local)", str(cfg.ollama.max_model_bytes))
    console.print(table)


@routing_app.command("mode")
def routing_mode(
    mode: str,
    confirm: bool = typer.Option(False, "--confirm", help="Confirm a change that allows more"),
) -> None:
    """Save the routing mode: free_only or local_only."""
    policy_set(
        permission_mode=None, routing_mode=mode.upper().replace("-", "_"), confirm=confirm
    )


@routing_app.command("simulate")
def routing_simulate(
    task_type: str = typer.Option("test_generation", "--task-type"),
    complexity: str = typer.Option("low", "--complexity"),
    capability: Annotated[list[str] | None, typer.Option("--capability")] = None,
    privacy: str = typer.Option("local_preferred", "--privacy"),
    budget: str = typer.Option("free_first", "--budget"),
) -> None:
    """Show which model would be chosen, without running anything."""
    session = db()
    mode = _routing_mode(_project_id_here(session))
    router = InferenceRouter(session, config=InferenceConfig(default_mode=mode))
    plan = router.route(
        RoutingRequirement(
            task_type=task_type,
            complexity=complexity,  # type: ignore[arg-type]
            required_capabilities=list(capability or []),
            privacy=PrivacyPolicy(privacy),
            budget_policy=BudgetPolicy(budget),
        ),
        persist=False,
    )
    console.print(f"[bold]{plan.reason}[/bold]")
    table = Table(title="Candidate Ranking")
    table.add_column("Provider")
    table.add_column("Model")
    table.add_column("Score")
    table.add_column("Cost")
    for cand in plan.ranked_candidates:
        table.add_row(cand.provider_type, cand.model_id, str(cand.score), cand.cost_classification)
    console.print(table)
    if plan.excluded:
        excl = Table(title="Excluded Models")
        excl.add_column("Provider")
        excl.add_column("Model")
        excl.add_column("Reason")
        for item in plan.excluded:
            excl.add_row(item["provider"], item["model"], item["reason"])
        console.print(excl)


@routing_app.command("explain")
def routing_explain(task_id: str) -> None:
    """Explain which model was chosen for a task, and why."""
    session = db()
    task_id = _find(session, Task, task_id, "task").id
    decisions = InferenceRouter(session).explain_task(task_id)
    if not decisions:
        console.print(f"[yellow]No routing decisions recorded for task {task_id}[/yellow]")
        return
    for decision in decisions:
        when = decision.created_at.isoformat(sep=" ", timespec="seconds")
        step = session.get(Task, decision.task_id)
        name = f"{step_name(step)}, " if step is not None else ""
        _say(f"{when} {name}{decision.routing_mode}", style="bold")
        for line in [*explained(decision), *because(decision)]:
            console.print(f"  {line}", markup=False)


@app.command("queue")
def queue_status(all_projects: bool = _EVERYWHERE) -> None:
    """Show queued and running model requests."""
    session = db()
    runs = (
        session.query(WorkerRun)
        .filter(WorkerRun.execution_status.in_(("queued", "running")))
        .order_by(WorkerRun.created_at.asc())
        .all()
    )
    table = Table(title="Inference Worker Queue")
    table.add_column("Request ID")
    table.add_column("Provider")
    table.add_column("Model")
    table.add_column("Status")
    table.add_column("Retries")
    for r in _only_here(session, runs, all_projects):
        table.add_row(
            r.request_id, r.provider_type, r.model_id, r.execution_status, str(r.retry_count)
        )
    console.print(table)


@usage_app.callback(invoke_without_command=True)
def usage_summary(
    ctx: typer.Context,
    days: int = typer.Option(
        USUAL_DAYS, "--days", min=1, max=3650, help="How many days to look back"
    ),
    as_json: bool = _JSON,
) -> None:
    if automation.only_behind(ctx, as_json):
        return
    if as_json:
        automation.answer(lambda: automation.usage(db(), _project_root()))
        return
    session = db()
    project = find_project(session, _project_root())
    if project is not None:
        _print_performance(measure(session, project), project.name)
    period = "the last 24 hours" if days == 1 else f"the last {days} days"
    found = usage_since(session, datetime.now(UTC) - timedelta(days=days))
    if not found:
        _say(f"No agent and no model has worked in {period}.")
        return
    table = _table(f"Who worked in {period}, all projects", *USAGE_COLUMNS)
    for usage in found:
        table.add_row(*usage_cells(usage))
    console.print(table)
    for said in filter(None, map(failures_in_words, found)):
        _say(f"  {said}")
    if any(usage.cached_input is None for usage in found):
        _say(UNKNOWN_CACHE, style="dim")
    _say("What is left of each quota: agentos providers usage", style="dim")


def _print_performance(found: Performance, name: str) -> None:
    table = _table(f"Work in {name}, since the beginning", "What", "Measured")
    table.add_row("Senior agents", found.senior.text())
    if found.api_seniors.turns:
        table.add_row("API models at senior level", found.api_seniors.text())
    table.add_row("Inference workers", found.inference.text())
    table.add_row("Handed to another senior", str(found.handovers))
    escalated = sum(found.escalations.values())
    table.add_row("Subtasks given back to a senior", f"{escalated} of {found.delegated}")
    table.add_row("Changes sent back for correction", f"{found.corrected} of {found.changes}")
    if found.packets:
        table.add_row(
            "Project context given to workers",
            f"{found.packets} times ({found.repeated_packets} the same as before), "
            f"{found.packet_tokens:,} tokens (ESTIMATED); all files each time would be "
            f"{found.full_context_tokens:,}",
        )
    console.print(table)
    if found.rates:
        rates = _table("Accepted answers", "Worker", "Kind of task", "Accepted")
        for rate in found.rates:
            rates.add_row(Text(rate.worker), rate.task_type, f"{rate.accepted} of {rate.judged}")
        console.print(rates)
    for reason, count in list(found.escalations.items())[:5]:
        _say(f"  Given back {count}x: {reason}", style="dim")


@usage_app.command("compare")
def usage_compare(
    baseline: str = typer.Argument(..., help="Objective done with `agentos run --senior-only`"),
    shared: str = typer.Argument(..., help="The same objective done normally"),
) -> None:
    """Compare senior tokens of two runs of the same objective. IDs are in `agentos tasks`."""
    session = db()
    tasks = [_find(session, Task, text, "objective") for text in (baseline, shared)]
    roots = [session.get(Task, t.parent_task_id) if t.parent_task_id else t for t in tasks]
    found = compare(session, roots[0], roots[1])  # type: ignore[arg-type]
    _say(f"Seniors alone: {found.baseline.text()}")
    _say(f"Shared: {found.shared.text()}")
    if found.saved is None:
        _say(f"Saved: UNKNOWN. {found.why_unknown}")
        return
    share = found.saved / found.baseline.tokens if found.baseline.tokens else 0.0
    raw = "Saved" if found.saved >= 0 else "Cost more"
    if found.saved_quota is None:
        _say(f"{raw}: {abs(found.saved):,} tokens ({abs(share):.0%}), OBSERVED")
        return
    real = found.saved_quota / found.baseline.quota if found.baseline.quota else 0.0
    word = "Saved" if found.saved_quota >= 0 else "Cost more"
    _say(
        f"{word}, as the quota counts: {abs(found.saved_quota):,} ({abs(real):.0%}), ESTIMATED "
        "from the rates of the provider: output counts five times, input it knows a tenth"
    )
    _say(f"{raw} in raw tokens: {abs(found.saved):,} ({abs(share):.0%}), OBSERVED")


@usage_app.command("providers")
def usage_providers() -> None:
    """Show model usage by provider."""
    session = db()
    data = UsageTracker(session).summary()
    table = Table(title="Usage by Inference Provider")
    table.add_column("Provider")
    table.add_column("Requests")
    table.add_column("Total Tokens")
    table.add_column("Avg Duration (s)")
    table.add_column("Remaining Quota")
    for p in data["providers"]:
        table.add_row(
            str(p["provider_type"]),
            str(p["requests"]),
            str(p["total_tokens"]),
            str(p["avg_duration_seconds"] if p["avg_duration_seconds"] is not None else "n/a"),
            "UNKNOWN",
        )
    console.print(table)


@mcp_app.command("serve")
def mcp_serve() -> None:
    """Run the AgentOS tool server for an MCP client over stdin and stdout.

    AGENTOS_MCP_CREDENTIAL_REF names a Keychain item created by `agentos mcp issue`. Without a
    valid one the server starts, but every tool call is refused.
    """
    import sys

    session: Session | None = None
    adapters: dict = {}
    try:
        session = db()
        reference = os.environ.get("AGENTOS_MCP_CREDENTIAL_REF", "").strip()
        context = None
        if reference:
            try:
                context = MCPAuthManager(session).authenticate_launch(reference)
            except MCPAuthError as exc:
                # stdout carries the protocol, so problems go to stderr and the log.
                print(f"agentos mcp: {exc.reason_code}: {exc}", file=sys.stderr)
                log_event(
                    "mcp_launch_denied",
                    level="WARNING",
                    component="mcp",
                    fields={"reason": exc.reason_code},
                )
                write(
                    session,
                    action=MCP_REFUSED,
                    result="refused",
                    resource_type="mcp_tool",
                    resource_id="mcp serve",
                    actor_type="mcp_client",
                    metadata={"tool": "the AgentOS tool server", "reason_code": exc.reason_code},
                )
        # Of the project that the caller may work in, whatever folder this process runs in.
        mode = _routing_mode(context.project_id if context is not None else None)
        cfg = InferenceConfig(default_mode=mode, ollama=OllamaConfig(keep_alive=0))
        adapters = build_default_inference_providers(
            cfg, credential_manager=CredentialManager(session)
        )
        pool = InferenceWorkerPool(session, adapters, config=cfg)

        async def _run() -> None:
            server = AgentOSMCPServer(
                session,
                worker_pool=pool,
                auth_context=context,
                open_session=create_session_factory(session.get_bind()),  # type: ignore[arg-type]
            )
            try:
                await server.serve_stdio_async()
            finally:
                try:
                    server.close()
                finally:
                    for adapter in adapters.values():
                        await adapter.close()

        asyncio.run(_run())
    finally:
        _close_cli_resources()


@mcp_app.command("issue")
def mcp_issue(
    client: str = typer.Argument(..., help="Client name: antigravity, codex or copilot"),
    days: int = typer.Option(30, "--days", min=1, max=365, help="How long access lasts"),
) -> None:
    """Give an MCP client access to this project. The token is kept in your Keychain."""
    _only_a_person("give a program access to AgentOS")
    session = db()
    project = ensure_project(session, _project_root())
    try:
        snippet = generate_mcp_config(client, database_url=_CLI_DATABASE_OVERRIDE)
        context = MCPAuthManager(session).issue_capability(
            client_id=client.lower(),
            project_id=project.id,
            scopes=ALL_MCP_SCOPES - {SCOPE_WORKTREE_PATCH},  # Only for runs of AgentOS.
            ttl_seconds=days * 86400,
        )
    except (ValueError, MCPAuthError, SecureBackendError) as exc:
        _fail(exc, code=2)
    _ = snippet
    _say(f"{client} may use AgentOS for {project.name} until {context.expires_at:%Y-%m-%d}.")
    _say(f"Reference (not a secret): {context.credential_ref}")
    _say(f"Next: agentos mcp config {client}")


@mcp_app.command("revoke")
def mcp_revoke(client: str = typer.Argument(..., help="Client name")) -> None:
    """End a client's access to this project."""
    session = db()
    project = _current_project(session)
    manager = MCPAuthManager(session)
    try:
        manager.revoke_capability(manager.build_credential_ref(client.lower(), project.id))
    except MCPAuthError as exc:
        _fail(exc)
    _say(f"{client} no longer has access to {project.name}.")


@mcp_app.command("config")
def mcp_config(provider: str) -> None:
    """Print the MCP settings to add to antigravity, codex or copilot."""
    session = db()
    project = find_project(session, _project_root())
    reference = None
    if project is not None:
        reference = MCPAuthManager(session).active_reference(provider.lower(), project.id)
    try:
        snippet = generate_mcp_config(
            provider, credential_ref=reference, database_url=_CLI_DATABASE_OVERRIDE
        )
    except ValueError as exc:
        _fail(exc, code=2)
    _say(json.dumps(snippet, indent=2))
    if reference is None:
        _say(f"No access yet for this project. First run: agentos mcp issue {provider}")


def _resolve_active_project(session: Session) -> Project:
    return ensure_project(session, _project_root())


@graph_app.command("status")
def graph_status() -> None:
    """Show what the code graph holds."""
    session = db()
    project = _resolve_active_project(session)
    sync = (
        session.query(GraphSyncState).filter(GraphSyncState.project_id == project.id).one_or_none()
    )
    table = Table(title=f"Project Graph Status ({project.name})")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Engine", "LadybugDB 0.23.1")
    table.add_row("Revision", str(sync.indexed_revision if sync else 0))
    table.add_row("Nodes", str(sync.node_count if sync else 0))
    table.add_row("Edges", str(sync.edge_count if sync else 0))
    table.add_row("Sync State", sync.pending_sync_state if sync else "not_indexed")
    table.add_row(
        "Last Indexed",
        sync.last_successful_index.isoformat() if sync and sync.last_successful_index else "never",
    )
    console.print(table)


@graph_app.command("index")
def graph_index() -> None:
    """Read the project's files into the code graph. Only changed files are read again."""
    session = db()
    project = _resolve_active_project(session)
    store = ProjectGraphStore(project.root_path, project_id=project.id)
    try:
        result = ProjectIndexer(session, store).index_project(project)
    finally:
        store.close()
    console.print(
        f"Indexed {result['indexed_files']} file(s) "
        f"(skipped {result['skipped_unchanged']} unchanged); "
        f"nodes={result['nodes']} edges={result['edges']} rev={result['revision']}"
    )


@graph_app.command("query")
def graph_query(query: str) -> None:
    """Find files, classes and functions by name."""
    session = db()
    project = _resolve_active_project(session)
    store = ProjectGraphStore(project.root_path, project_id=project.id)
    try:
        rows = store.query_by_text(project.id, query)
    finally:
        store.close()
    table = Table(title=f"Graph Query: {query}")
    table.add_column("Type")
    table.add_column("Name")
    table.add_column("Path")
    for r in rows:
        table.add_row(r["node_type"], r["name"], r["path"])
    console.print(table)


@graph_app.command("rebuild")
def graph_rebuild() -> None:
    """Empty the code graph and index everything again."""
    session = db()
    project = _resolve_active_project(session)
    store = ProjectGraphStore(project.root_path, project_id=project.id)
    try:
        result = ProjectIndexer(session, store).index_project(project, full_rebuild=True)
    finally:
        store.close()
    console.print(
        f"Rebuilt graph: nodes={result['nodes']} edges={result['edges']} rev={result['revision']}"
    )


@memory_app.command("status")
def memory_status() -> None:
    """Count memory updates that wait for review or for the graph."""
    session = db()
    project = _resolve_active_project(session)
    pending_props = (
        session.query(MemoryProposal)
        .filter(MemoryProposal.project_id == project.id, MemoryProposal.status == "pending")
        .count()
    )
    waiting = (
        session.query(MemoryOutbox)
        .filter(
            MemoryOutbox.project_id == project.id, MemoryOutbox.projection_state != "completed"
        )
        .all()
    )
    manifest = ContextFiles(session, project).manifest()
    console.print(
        f"Project: {project.name} | Pending Proposals: {pending_props} | "
        f"Pending Outbox: {len(waiting)} | Context revision: {manifest['revision']} | "
        f"Graph: {manifest.get('graph', 'not built')} | "
        f"Shared in the project: {'yes' if manifest.get('shared') else 'no'}"
    )
    for item in waiting:
        if item.last_error and item.last_error != "graph_store_unavailable":
            _say(f"  {item.event_type} failed {item.retry_count} time(s): {item.last_error}")


@memory_app.command("inspect")
def memory_inspect(target: str = typer.Option(".agentos/memory/PROJECT.md", "--file")) -> None:
    """Show a memory file."""
    session = db()
    project = _resolve_active_project(session)
    store = MarkdownMemoryStore(project.root_path, project_id=project.id)
    store.initialize()
    content, digest = store.read_with_hash(target)
    console.print(f"[bold]{target}[/bold] (sha256={digest[:12] if digest else 'missing'})")
    console.print(content or "[dim]Empty[/dim]")


@memory_app.command("task")
def memory_task(task_id: str) -> None:
    """Show what is known about a step: its goal, its state, its files and open issues."""
    session = db()
    project = _resolve_active_project(session)
    task = _find(session, Task, task_id, "step")
    if task.project_id != project.id:
        _fail("That step belongs to another project.")
    update_memory(session, project)
    found = ContextFiles(session, project).read(f"tasks/{task.id}.md")
    if found is not None:
        typer.echo(visible(found[0]))
    _say("What was recorded about the work on it:", style="dim")
    _tell(session, task)


@memory_app.command("findings")
def memory_findings(
    everything: bool = typer.Option(False, "--all", help="Also what does not hold any more"),
    wrong: str = typer.Option("", "--wrong", help="The ID of one that is not true"),
) -> None:
    """Show what agents and checks found out about files, as far as the files are unchanged."""
    from app.memory import board

    session = db()
    project = _resolve_active_project(session)
    if wrong:
        _only_a_person("say what is true")
        found = _find(session, Finding, wrong, "finding")
        if not board.Board(session, project.id).settle(
            found.id, found.version, board.REFUTED, "The person says that it is wrong."
        ):
            _fail("Nothing was changed. It belongs to another project, or it has just changed.")
        _say("No model gets it any more.")
        return
    rows = (
        session.query(Finding)
        .filter(Finding.project_id == project.id)
        .order_by(Finding.updated_at.desc())
        .limit(100)
        .all()
    )
    root = Path(project.root_path)
    holds = {
        row.id
        for row in board.Board(session, project.id).about(
            root, [name for row in rows for name in row.files_json], most=100
        )
    }
    shown = [row for row in rows if everything or row.id in holds]
    for row in shown:
        mark = "" if row.id in holds else " (no longer true: a file changed, or it was settled)"
        _say(f"{row.id[:8]} {row.updated_at:%d %b %H:%M} {row.author}, {row.state.lower()}{mark}")
        _say(f"  {', '.join(row.files_json)}: {row.text}")
    if not shown:
        _say("Nothing is noted about the files as they are now.")


@memory_app.command("clean")
def memory_clean() -> None:
    """Delete the texts that AgentOS keeps to send only what changed. Nothing else is lost."""
    from app.memory.snapshots import Snapshots

    gone = Snapshots(_resolve_active_project(db()).id).trim(0)
    _say(f"{gone} text(s) deleted. The next review of a file gets it whole again.")


@memory_app.command("decisions")
def memory_decisions(
    withdraw: str = typer.Option("", "--withdraw", help="The ID of one that no longer holds"),
    reason: str = typer.Option("", "--reason", help="Why it is withdrawn"),
) -> None:
    """List the decisions that every worker gets, or withdraw one."""
    session = db()
    project = _resolve_active_project(session)
    if withdraw:
        row = _find(session, MemoryProposal, withdraw, "decision")
        if row.project_id != project.id or row.status != "merged":
            _fail("That is no accepted decision of this project.")
        _say(row.proposed_content)
        if not TerminalPromptDriver().confirm_ask("Withdraw this? No worker gets it after that."):
            _fail("Nothing was changed: it needs a yes at the terminal.", code=2)
        decisions.withdraw(session, row, reason)
        update_memory(session, project)
        _say("Withdrawn. It stays on record.")
        return
    rows = decisions.current(session, project)
    for held in rows:
        _say(f"{held.row.id[:8]} {decisions.as_line(held, 1000).removeprefix('- ')}")
    if not rows:
        _say("No decision is recorded. Add one with `agentos memory propose`.")


@memory_app.command("proposals")
def memory_proposals(
    reject: str = typer.Option("", "--reject", help="The ID of one that you do not want"),
    reason: str = typer.Option("", "--reason", help="Why it is refused"),
) -> None:
    """List suggested additions to the memory that wait for you, or refuse one."""
    session = db()
    project = _resolve_active_project(session)
    if reject:
        _only_a_person("refuse a suggestion")
        row = _find(session, MemoryProposal, reject, "memory proposal")
        if row.project_id != project.id:
            _fail("That proposal belongs to another project.")
        try:
            decisions.reject(session, row, reason)
        except ValueError as exc:
            _fail(exc)
        _say("Refused. No worker gets it.")
        return
    rows = (
        session.query(MemoryProposal)
        .filter(
            MemoryProposal.project_id == project.id,
            MemoryProposal.status.in_(("pending", "conflict")),
        )
        .order_by(MemoryProposal.created_at)
        .all()
    )
    for row in rows:
        _say(f"{row.id[:8]} {row.created_at:%d %b %H:%M} from {row.author or 'unknown'}")
        _say(f"  {' '.join(row.proposed_content.split())[:400]}")
    if rows:
        _say("Accept one with `agentos memory merge <ID>`, or refuse it with --reject <ID>.")
    else:
        _say("Nothing waits for you.")


@memory_app.command("propose")
def memory_propose(
    target_file: str = typer.Option(".agentos/memory/DECISIONS.md", "--file"),
    content: str = typer.Argument(..., help="Proposed Markdown content"),
    evidence: str = typer.Option("cli", "--evidence"),
) -> None:
    """Suggest an addition to the project's memory. `memory merge` accepts it."""
    content, evidence = _without_keys(content), _without_keys(evidence)
    session = db()
    project = _resolve_active_project(session)
    store = MarkdownMemoryStore(project.root_path, project_id=project.id)
    store.initialize()
    # The version that the person has in mind. If it changes until the merge, that is a conflict.
    _text, current = store.read_with_hash(target_file)
    row = MemoryCoordinator(session).submit_proposal(
        MemoryUpdateProposalInput(
            project_id=project.id,
            target_file=target_file,
            proposed_content=content,
            evidence=evidence,
            expected_hash=current,
        ),
        author="an agent or a check" if inside_an_agent() else "person",
    )
    console.print(f"Memory proposal {row.id}: {row.status} ({row.proposal_file})")


@memory_app.command("merge")
def memory_merge(
    proposal_id: str,
    replaces: str = typer.Option("", "--replaces", help="The ID of the decision that it ends"),
) -> None:
    """Accept a proposed memory update and add it to the project's memory."""
    _only_a_person("add something to the project's memory")
    session = db()
    row = _find(session, MemoryProposal, proposal_id, "memory proposal")
    project = _current_project(session)
    if row.project_id != project.id:
        _fail("That proposal belongs to another project.")
    old = _find(session, MemoryProposal, replaces, "decision") if replaces else None
    if old is not None and (old.project_id != project.id or old.status != "merged"):
        _fail("What it replaces is no accepted decision of this project.")
    if old is not None:
        try:
            decisions.refuse_old(session, old, row)
        except ValueError as exc:
            _fail(exc)
    _say(row.proposed_content)
    if old is not None:
        _say(f"It takes the place of: {old.proposed_content}")
    elif same := decisions.about_the_same(session, project, row.proposed_content, but=row.id):
        _say("These decisions are about the same matter, and both would hold side by side:")
        for other in same[:3]:
            _say(f"  {other.id[:8]} {' '.join(other.proposed_content.split())[:200]}")
        _say("To end one of them, answer no and add `--replaces <ID>`.")
    if not TerminalPromptDriver().confirm_ask(f"Add this to {row.target_file}?"):
        _fail("Not added: it needs a yes at the terminal.", code=2)
    try:
        MemoryCoordinator(session).merge_proposal(row.id)
        if old is not None:
            decisions.replace(session, old, row)
    except (RuntimeError, ValueError, PermissionError) as exc:
        _fail(exc)
    memory_sync()


@memory_app.command("sync")
def memory_sync() -> None:
    """Copy accepted memory updates into the code graph."""
    session = db()
    project = _resolve_active_project(session)
    for item in Projector(session, project).waiting():
        item.retry_count = 0  # Asked for by a person, so everything is tried again.
    session.commit()
    report = Projector(session, project).run(index_code=True)
    console.print(
        f"Outbox synced: processed={report.processed} failed={report.failed} "
        f"waiting={report.waiting}; {len(report.files_written)} context file(s) written"
    )


@memory_app.command("show")
def memory_show(
    name: str = typer.Argument("INDEX.md", help="For example CURRENT_STATE.md"),
) -> None:
    """Show a file of the shared project context."""
    session = db()
    project = _resolve_active_project(session)
    update_memory(session, project)
    found = ContextFiles(session, project).read(name)
    if found is None:
        _fail(f"There is no {name}. See `agentos memory show`.")
    typer.echo(visible(found[0]))


@memory_app.command("share")
def memory_share(
    state: str = typer.Argument(..., help="on or off"),
) -> None:
    """Keep a copy of the project context in `.agentos/context/` of the project, or stop it."""
    if state not in {"on", "off"}:
        _fail("Say on or off.", code=2)
    session = db()
    project = _resolve_active_project(session)
    update_memory(session, project)
    files = ContextFiles(session, project)
    try:
        files.set_sharing(state == "on")
    except (OSError, ValueError) as exc:
        _fail(exc)
    if state == "on":
        _say(
            f"The context is copied to {files.shared_folder} after each update. Git ignores it "
            "through .git/info/exclude, so nothing is committed unless you add it yourself."
        )
    else:
        _say("No longer updated. The copy that is there was not deleted.")


@memory_app.command("lessons")
def memory_lessons(
    add: str = typer.Option("", "--add", help="A rule of your own, for free models"),
    work: str = typer.Option("text", "--for", help="With --add: text, table or code"),
    remove: str = typer.Option("", "--remove", help="The ID of a rule that is wrong or unwanted"),
) -> None:
    """Show what free models have learned from corrections. Add or remove a rule."""
    session = db()
    project = _resolve_active_project(session)
    if add:
        if work not in lessons.KINDS:
            _fail("--for is text, table or code.", code=2)
        if not TerminalPromptDriver().confirm_ask(f"Give free models this rule: {add}?"):
            _fail("Not added: it needs a yes at the terminal.", code=2)
        try:
            row = lessons.add_own(session, project.id, add, work)
        except ValueError as exc:
            _fail(exc)
        _say(f"Free models now get this rule for {work}: {row.rule}")
    if remove:
        row = _find(session, Lesson, remove, "lesson")
        if row.project_id != project.id:
            _fail("That lesson belongs to another project.")
        if not TerminalPromptDriver().confirm_ask(f"No longer give this rule: {row.rule}?"):
            _fail("Not removed: it needs a yes at the terminal.", code=2)
        row.state = lessons.REMOVED
        session.commit()
        _say(f"No longer given: {row.rule}")
    if add or remove:
        ContextFiles(session, project).refresh()
        return
    used = {row.id for row in lessons.in_use(session, project.id)}
    rows = session.query(Lesson).filter_by(project_id=project.id).order_by(Lesson.created_at)
    kept = [row for row in rows if row.state != lessons.REMOVED]
    if not kept:
        _say("Nothing learned yet. Rules come from what seniors and you correct.")
    if not lessons.switched_on():
        _say("Lessons are switched off (AGENTOS_LESSONS).")
    for row in kept:
        state = lessons.state_of(row, used)
        origin = "yours" if row.task_id is None else f"corrected {row.seen} time(s)"
        wrong = f' Wrong was: "{row.evidence}"' if row.evidence else ""
        _say(f"{row.id[:8]}  {row.work}: {row.rule}{wrong}")
        vain = f", {row.missed} time(s) in a row without effect" if row.missed else ""
        _say(f"          {origin}, given {row.given} time(s){vain}, {state}", style="dim")


@memory_app.command("history")
def memory_history() -> None:
    """List earlier versions of memory files."""
    session = db()
    project = _resolve_active_project(session)
    items = MarkdownMemoryStore(project.root_path, project_id=project.id).list_history()
    if not items:
        console.print("[dim]No archived memory revisions yet.[/dim]")
        return
    for name in items:
        console.print(name)


@context_app.command("inspect")
def context_inspect(task_id: str) -> None:
    """Show what the models of a step were really given, message by message."""
    from app.memory.ledger import given_to

    session = db()
    task = _find(session, Task, task_id, "task")
    lines = given_to(session, task)
    for line in lines:
        _say(line)
    notes = [item for step in explain(session, task).steps for item in step.given]
    if notes:
        _say("Of the project's notes:")
    for item in notes:
        _say(f"  {given_in_words(item)}")
    if not (lines or notes):
        _say("Nothing is on record. Either no model has worked on it, or that was before 26 Dec.")


def _log_filter() -> Callable[[str], bool]:
    """Recognise log lines of other projects by the records they name."""
    try:
        session = db()
    except typer.Exit:
        # The log must stay readable without a database. Lines that name a record are left out.
        return lambda line: _RECORD_ID.search(line) is None
    project = find_project(session, _project_root())
    here = project.id if project is not None else None
    known: dict[str, bool] = {}

    def belongs(identifier: str) -> bool:
        if identifier not in known:
            for model in (Task, Workspace, SessionRow, IntegrationProposal, Project):
                row = session.get(model, identifier)
                if row is not None:
                    owner = row.id if model is Project else _project_of(session, row)
                    known[identifier] = owner == here
                    break
            else:
                known[identifier] = False
        return known[identifier]

    return lambda line: all(belongs(found) for found in _RECORD_ID.findall(line))


@app.command("logs")
def logs(
    follow: bool = typer.Option(False, "--follow", help="Stream structured JSONL logs live"),
    limit: int = typer.Option(100, "--limit", min=1, help="Maximum historical entries to show"),
    max_seconds: float | None = typer.Option(
        None, "--max-seconds", help="Optional maximum duration when using --follow"
    ),
    max_events: int | None = typer.Option(
        None, "--max-events", help="Optional maximum streamed entries when using --follow"
    ),
    all_projects: bool = _EVERYWHERE,
) -> None:
    """Show the AgentOS log as JSON lines."""
    from app.observability.logger import DEFAULT_LOG_FILENAME, follow_jsonl_logs, read_jsonl_logs
    from app.security.redaction import SecretRedactor

    paths = resolve_app_paths()
    log_path = paths.logs_dir / DEFAULT_LOG_FILENAME
    redactor = SecretRedactor()
    shown = (lambda _record: True) if all_projects else _log_filter()

    if follow:
        try:
            for line in follow_jsonl_logs(
                log_path,
                start_at_end=False,
                max_seconds=max_seconds,
                max_events=max_events,
            ):
                if shown(line):
                    typer.echo(redactor.redact_text(line))
        except KeyboardInterrupt:
            return
        return

    if log_path.is_file():
        lines = [
            json.dumps(record, sort_keys=True)
            for record in read_jsonl_logs(log_path, limit=limit if all_projects else 100_000)
        ]
        for line in [line for line in lines if shown(line)][-limit:]:
            typer.echo(redactor.redact_text(line))
        return

    # Fallback: show redacted legacy ProviderEvent rows when no JSONL log file exists yet.
    session = db()
    project = find_project(session, _project_root())
    query = session.query(ProviderEvent)
    if not all_projects:
        query = query.join(SessionRow, ProviderEvent.session_id == SessionRow.id).filter(
            SessionRow.project_id == (project.id if project is not None else None)
        )
    events = query.order_by(ProviderEvent.received_at.desc()).limit(limit).all()
    for event in reversed(events):
        safe_payload = redactor.redact_value(event.payload_json)
        console.print(
            f"{event.received_at.isoformat()} {event.event_type} {safe_payload}",
            markup=False,
            soft_wrap=True,
        )


@app.command("audit")
def audit(
    task: str | None = typer.Option(None, "--task", help="Only this task and its steps"),
    since: str | None = typer.Option(
        None, "--since", help="Only what is newer: 2h, 3d or 2026-12-25"
    ),
    kind: str | None = typer.Option(
        None, "--kind", help=f"One of: {', '.join([*audit_view.KINDS, 'refused', 'all'])}"
    ),
    limit: int = typer.Option(50, "--limit", min=1, help="How many of the newest entries"),
    as_json: bool = typer.Option(False, "--json", help="Print them as JSON, with all details"),
    all_projects: bool = _EVERYWHERE,
) -> None:
    """Show what agents and programs were allowed or refused, and what you decided."""
    import json

    if kind is not None and kind not in {*audit_view.KINDS, "refused", "all"}:
        _fail(f"--kind is one of: {', '.join([*audit_view.KINDS, 'refused', 'all'])}.", code=2)
    try:
        newer = audit_view.moment(since) if since is not None else None
    except ValueError as exc:
        _fail(exc, code=2)
    session = db()
    project = find_project(session, _project_root())
    found = audit_view.entries(
        session,
        kind=kind,
        task=_find(session, Task, task, "task") if task is not None else None,
        since=newer,
        project_id=project.id if project is not None else None,
        everywhere=all_projects,
        limit=limit,
    )
    if as_json:
        redactor = SecretRedactor()
        typer.echo(json.dumps([redactor.redact_value(e.as_data()) for e in found], indent=2))
        return
    if not found:
        _say("Nothing was written down for that.")
        return
    for entry in found:
        _say(f"{entry.at:%d %b %H:%M}  {audit_view.in_words(entry)}")
    if len(found) == limit:
        _say(f"These are the newest {limit}. For more: --limit {limit * 10}", style="dim")


@app.command("approve")
def approve(
    approval_id: str | None = typer.Argument(None, help="Approval request ID"),
    reject: bool = typer.Option(False, "--reject"),
    list_pending: bool = typer.Option(False, "--list"),
    all_projects: bool = _EVERYWHERE,
) -> None:
    """List or answer requests from agents."""
    session = db()
    service = ApprovalService(session)
    expired = service.expire_pending()

    if list_pending:
        if expired:
            console.print(f"Expired {expired} timed-out approval(s)")
        table = _table("Pending Requests", "Request", "Risk", "Action", "Expires")
        rows = session.query(Approval).filter(Approval.approval_status == "pending").all()
        for approval in _only_here(session, rows, all_projects):
            table.add_row(
                short_id(approval.id),
                approval.risk_classification,
                Text(approval.action_description),
                f"{approval.expires_at:%Y-%m-%d %H:%M}" if approval.expires_at else "",
            )
        console.print(table)
        return

    if approval_id is None:
        console.print("Pass an approval ID or use --list")
        raise typer.Exit(code=2)
    _only_a_person("answer a request")

    approval = service.resolve(
        _find(session, Approval, approval_id, "request").id, approved=not reject
    )
    if approval is None:
        console.print("[red]Approval not found[/red]")
        raise typer.Exit(code=1)
    console.print(f"Approval {approval.id}: {approval.approval_status}")


@verification_approvals_app.command("list")
def verification_approvals_list(
    status: str | None = typer.Option(None, "--status", help="Filter by status (e.g. PENDING)"),
    all_projects: bool = _EVERYWHERE,
) -> None:
    """List check commands and whether they may run."""
    from app.database.models import VerificationCommandApproval
    from app.security.display import on_one_line
    from app.workspaces.verification_approval import VerificationApprovalService

    session = db()
    svc = VerificationApprovalService(session)
    expired = svc.expire_stale()
    if expired:
        console.print(f"Expired {expired} stale verification approval(s)")

    query = session.query(VerificationCommandApproval)
    if status:
        query = query.filter(VerificationCommandApproval.status == status.strip().upper())
    found = query.order_by(VerificationCommandApproval.created_at.desc()).all()
    rows = _only_here(session, found, all_projects)

    table = _table("Check Commands", "Approval", "Status", "Command", "Folder", "Expires")
    for row in rows:
        table.add_row(
            short_id(row.id),
            row.status,
            Text(on_one_line(row.argv_redacted_preview)),
            Text(row.canonical_repo_root),
            f"{row.expires_at:%Y-%m-%d %H:%M}" if row.expires_at else "",
        )
    console.print(table)


@verification_approvals_app.command("approve")
def verification_approvals_approve(
    approval_id: str = typer.Argument(..., help="Verification approval request ID"),
    yes: bool = typer.Option(
        False,
        "--yes",
        help="--yes acknowledges the approval request but does not bypass interactive human "
        "confirmation.",
    ),
    actor: str = typer.Option("cli", "--actor", help="Human actor audit/display label"),
) -> None:
    """Allow one exact check command to run, for 15 minutes."""
    _only_a_person("allow a check to run")
    from app.database.models import VerificationCommandApproval
    from app.workspaces.verification_approval import (
        REASON_INTERACTIVE_TERMINAL_REQUIRED,
        VerificationApprovalError,
        VerificationApprovalService,
        _has_interactive_terminal,
        prompt_verification_approval,
    )

    session = db()
    svc = VerificationApprovalService(session)
    record = _find(session, VerificationCommandApproval, approval_id, "check approval")

    if not _has_interactive_terminal():
        console.print(
            f"[red]Approval NOT granted ({REASON_INTERACTIVE_TERMINAL_REQUIRED}): interactive "
            "human confirmation with both stdin and stdout attached to a terminal (TTY) is "
            "required. Non-interactive approval (including --yes) is not permitted.[/red]"
        )
        raise typer.Exit(code=1)

    # --yes never bypasses interactive human confirmation or capability issuance.
    _ = yes
    confirmation = prompt_verification_approval(record)
    if confirmation is None:
        console.print("Approval NOT granted (default No or non-TTY).")
        raise typer.Exit(code=1)

    try:
        approved = svc.grant_approval(
            record.id,
            approved_by=actor,
            confirmation=confirmation,
            actor_type="human_cli",
        )
    except VerificationApprovalError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(
        f"Verification approval {approved.id}: {approved.status} "
        f"(expires {approved.expires_at.isoformat()})"
    )
    if record.proposal_id:
        _say(f"Now run the checks: agentos integration verify {short_id(record.proposal_id)}")


@verification_approvals_app.command("revoke")
def verification_approvals_revoke(
    approval_id: str = typer.Argument(..., help="Verification approval request ID"),
    actor: str = typer.Option("cli", "--actor", help="Human actor name"),
    reason: str | None = typer.Option(None, "--reason", help="Optional revocation reason"),
) -> None:
    """Take back permission for a check command."""
    from app.database.models import VerificationCommandApproval
    from app.workspaces.verification_approval import (
        VerificationApprovalError,
        VerificationApprovalService,
    )

    session = db()
    svc = VerificationApprovalService(session)
    try:
        record = _find(session, VerificationCommandApproval, approval_id, "check approval")
        revoked = svc.revoke_approval(record.id, revoked_by=actor, reason=reason)
    except VerificationApprovalError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from None
    console.print(f"Verification approval {revoked.id}: {revoked.status}")


def _print_found(title: str, reports: list[ProviderStatusReport], none: str) -> None:
    """Show what is set up, and only name the rest."""
    missing = ConnectionState.NOT_CONFIGURED
    found = [report for report in reports if report.connection_state != missing]
    if found:
        console.print(_render_provider_group_table(title, found))
    else:
        _say(f"{title}: {none}")
    rest = [report.provider_type for report in reports if report.connection_state == missing]
    if rest:
        _say(f"  Not set up: {', '.join(rest)}", style="dim")


def _render_provider_group_table(
    title: str, reports: list[ProviderStatusReport], off: Collection[str] = ()
) -> Table:
    table = Table(title=title, title_justify="left")
    table.add_column("ID", no_wrap=True)
    table.add_column("State", overflow="fold")
    table.add_column("Details", overflow="fold")
    for report in reports:
        states = list(
            dict.fromkeys(
                state.value for state in (report.connection_state, *report.additional_states)
            )
        )
        facts = [
            report.detail,
            f"sign-in: {report.auth_source}" if report.auth_source else "",
            f"cost: {report.eligibility_status.value}",
        ]
        table.add_row(
            report.provider_type,
            Text("switched off by you" if report.provider_type in off else ", ".join(states[:3])),
            Text("; ".join(fact for fact in facts if fact)),
        )
    return table


def _get_provider_onboarding(session: Session) -> ProviderOnboardingService:
    return ProviderOnboardingService(session)


@providers_app.command("list")
def providers_list_cmd() -> None:
    """List all known coding-agent, inference, and research providers grouped by category."""
    session = db()
    report = asyncio.run(_get_provider_onboarding(session).discover_all())
    off = switched_off(session)
    console.print(_render_provider_group_table("Senior Coding Agents", report.coding_agents, off))
    console.print(
        _render_provider_group_table("Inference Providers", report.inference_providers, off)
    )
    console.print(
        _render_provider_group_table(
            "Web search (allow it with `agentos models allow-search <name>`)",
            report.research_providers,
        )
    )
    if report.suggestions:
        console.print("\n[bold]Suggestions[/bold]")
        for suggestion in report.suggestions:
            console.print(f"  - {suggestion}")


def _switch_provider(name: str, *, on: bool, yes: bool) -> None:
    from app.workspaces.verification_approval import _has_interactive_terminal

    if on:
        _only_a_person("switch a provider on again")
    session, person = db(), _has_interactive_terminal()
    if on and not person:
        # A test that an agent wrote can start this program, too.
        _fail(f"Only a person at a terminal can switch {name} on again.", code=2)
    busy = [] if on else at_work(session, name)
    if busy and not yes:
        steps = ", ".join(step_name(task) for task in busy)
        question = f"{name} is working on: {steps}. Stop it now? Its files are kept."
        if not TerminalPromptDriver().confirm_ask(question):
            _fail(f"{name} stays on. Stopping its work needs a yes, or --yes.", code=2)
    try:
        stopped = switch(session, name, on=on, actor="cli", at_terminal=person)
    except UnknownProviderError as exc:
        _fail(exc)
    if on:
        _say(f"{name} is switched on and can be chosen again.")
        return
    _say(f"{name} is switched off. It gets no new work until: agentos providers enable {name}")
    for task in stopped:
        _say(f"Stopped: {step_name(task)} ({short_id(task.id)}). Its files are kept.")
    if left := at_work(session, name):
        names = ", ".join(f"{step_name(task)} ({short_id(task.id)})" for task in left)
        _fail(f"Still running, it could not be stopped: {names}. Try agentos tasks cancel <id>.")


@providers_app.command("disable")
def providers_disable(
    name: str = typer.Argument(..., help="For example codex, copilot, antigravity or groq"),
    yes: bool = typer.Option(False, "--yes", help="Also stop what it is working on"),
) -> None:
    """Switch a provider off. It gets nothing new, and other agents take over its work."""
    _switch_provider(name.lower(), on=False, yes=yes)


@providers_app.command("enable")
def providers_enable(
    name: str = typer.Argument(..., help="For example codex, copilot, antigravity or groq"),
) -> None:
    """Switch a provider on again."""
    _switch_provider(name.lower(), on=True, yes=True)


@providers_app.command("inspect")
def providers_inspect(provider: str) -> None:
    """Inspect health, capabilities, non-secret credentials metadata, and models."""
    session = db()
    service = _get_provider_onboarding(session)
    try:
        data = asyncio.run(service.inspect_provider(provider))
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from None

    desc = data["descriptor"]
    status_info = data["status"]
    assert isinstance(desc, dict) and isinstance(status_info, dict)
    table = Table(title=f"Provider Inspect: {desc['display_name']} ({desc['provider_type']})")
    table.add_column("Field")
    table.add_column("Value")
    table.add_row("Category", str(desc["category"]))
    table.add_row("Connection State", str(status_info["connection_state"]))
    table.add_row("Authenticated", "yes" if status_info["authenticated"] else "no")
    table.add_row("Healthy", "yes" if status_info["healthy"] else "no")
    table.add_row("Session Ready", "yes" if status_info["session_ready"] else "no")
    table.add_row("Eligibility", str(status_info["eligibility_status"]))
    table.add_row("Billing Bucket", str(status_info["billing_bucket"]))
    table.add_row("Quota", str(status_info["quota_summary"]))
    table.add_row("Auth Source", str(status_info["auth_source"]))
    table.add_row(
        "Execution Implemented",
        "yes" if status_info["execution_implemented"] else "not yet",
    )
    table.add_row("Capabilities", str(status_info.get("capabilities_summary", {})))
    table.add_row("Detail", str(status_info.get("detail", "")))
    if desc.get("notes"):
        table.add_row("Notes", str(desc["notes"]))
    console.print(table)

    creds = data["credentials"]
    if isinstance(creds, list) and creds:
        ctable = Table(title="Credential Metadata (Secrets Never Displayed)")
        ctable.add_column("Name")
        ctable.add_column("Ref")
        ctable.add_column("Auth Method")
        ctable.add_column("Status")
        ctable.add_column("Rotations")
        ctable.add_column(as_said_here("In Keychain"))
        for c in creds:
            ctable.add_row(
                str(c["credential_name"]),
                str(c["credential_ref"]),
                str(c["auth_method"]),
                str(c["connection_status"]),
                str(c["rotation_count"]),
                "yes" if c["has_secret_in_store"] else "no",
            )
        console.print(ctable)

    models = data["models"]
    if isinstance(models, list) and models:
        mtable = Table(title="Discovered Models")
        mtable.add_column("Model ID")
        mtable.add_column("Context")
        mtable.add_column("Tools")
        mtable.add_column("Structured")
        mtable.add_column("Cost Class")
        for m in models:
            mtable.add_row(
                str(m["model_id"]),
                str(m["context_limit"] or "unknown"),
                str(m["tool_calling"]),
                str(m["structured_output"]),
                str(m["cost_classification"]),
            )
        console.print(mtable)


@credentials_app.command("status")
def credentials_status() -> None:
    """Display OS Keychain verification status and non-secret credential metadata."""
    session = db()
    manager = CredentialManager(session)
    registry = ProviderConnectionRegistry()
    backend = manager.check_backend()

    btable = Table(title="Secure Credential Backend")
    btable.add_column("Field")
    btable.add_column("Value")
    btable.add_row("Platform", backend.platform)
    btable.add_row("Backend", f"{backend.backend_module}.{backend.backend_name}")
    btable.add_row("Secure", "yes" if backend.is_secure else "no")
    btable.add_row("Available", "yes" if backend.available else "no")
    btable.add_row("Detail", backend.reason)
    console.print(btable)

    rows = manager.get_status(env_var_map=registry.env_var_map())
    table = _table("Stored Keys (values are never shown)", "Provider", "Field", "Status", "Source")
    for row in rows:
        sources = [
            as_said_here("Keychain") if row.has_secret_in_store else "",
            "environment" if row.has_env_fallback else "",
        ]
        table.add_row(
            row.provider_type,
            row.credential_name,
            row.connection_status,
            " and ".join(item for item in sources if item) or "not set",
        )
    console.print(table)


@app.command("connect")
def connect_provider(
    provider: str = typer.Argument(..., help="Provider ID (e.g. groq, gemini, tavily, codex)"),
) -> None:
    """Interactively connect a provider using hidden input stored in macOS Keychain."""
    _only_a_person("connect a provider")
    session = db()
    registry = ProviderConnectionRegistry()
    service = _get_provider_onboarding(session)
    try:
        desc = registry.require(provider)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from None

    console.print(f"[bold]Connecting {desc.display_name}.[/bold]")
    if desc.category == ProviderCategory.CODING_AGENT:
        console.print(
            f"{desc.display_name} uses native CLI authentication (tokens are never copied)."
        )
        if desc.native_login_command:
            console.print(f"Native login command: [cyan]{desc.native_login_command}[/cyan]")
        report = asyncio.run(service.connect_provider(desc.provider_type))
        console.print(_render_provider_group_table("Connection Status", [report]))
        return

    if desc.provider_type == "ollama":
        report = asyncio.run(service.connect_provider("ollama"))
        console.print(_render_provider_group_table("Connection Status", [report]))
        return

    backend = service.credentials.check_backend()
    if not backend.is_secure or not backend.available:
        console.print(f"[red]Cannot store credentials: {backend.reason}[/red]")
        raise typer.Exit(code=1)

    if not TerminalPromptDriver().is_interactive():
        _fail(
            "A key can only be typed at a terminal, where it stays hidden. "
            f"Run `agentos connect {desc.provider_type}` in one.",
            code=2,
        )

    if desc.key_url:
        _say(f"Create a key here: {desc.key_url}")
    secrets: dict[str, str] = {}
    for spec in desc.credential_fields:
        if spec.is_secret:
            console.print(
                as_said_here(
                    f"Enter your {spec.prompt_label}. Input is hidden and will be stored in "
                    "macOS Keychain."
                )
            )
            value = typer.prompt(spec.prompt_label, hide_input=True)
        else:
            value = typer.prompt(spec.prompt_label, hide_input=False)
        secrets[spec.credential_name] = value

    try:
        report = asyncio.run(service.connect_provider(desc.provider_type, secrets=secrets))
    except (CredentialValidationError, SecureBackendError, ValueError) as exc:
        console.print(f"[red]{service.credentials.redactor.redact(str(exc))}[/red]")
        raise typer.Exit(code=1) from None
    console.print(_render_provider_group_table("Connection Status", [report]))
    if desc.provider_type in SEARCH_PROVIDERS:
        _say("AgentOS searches with it only after you allow it:")
        _say(f"  agentos models allow-search {desc.provider_type}")
    elif desc.provider_type in HOSTED_PROVIDERS and not report.healthy:
        _say("The key is saved, but it does not work yet. The table says why. To try again:")
        _say(f"  agentos connect {desc.provider_type}")
    elif desc.provider_type in HOSTED_PROVIDERS:
        _say("AgentOS uses a hosted model only after you allow it:")
        _say("  agentos models discover")
        _say(f"  agentos models allow {desc.provider_type}")


@app.command("disconnect")
def disconnect_provider_cmd(
    provider: str = typer.Argument(..., help="Provider ID to disconnect and revoke credentials"),
) -> None:
    """Revoke stored OS Keychain credentials for a provider."""
    _only_a_person("remove a key")
    session = db()
    service = _get_provider_onboarding(session)
    try:
        report = service.disconnect_provider(provider)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from None
    console.print(_render_provider_group_table("Disconnected", [report]))


def _legacy_databases() -> list[Path]:
    """Databases of earlier versions in this folder. They are only ever reported."""
    current = _database_path().resolve(strict=False)
    found: list[Path] = []
    for candidate in (Path.cwd() / "agentos.db", Path.cwd() / "backend" / "agentos.db"):
        resolved = candidate.resolve(strict=False)
        if resolved.is_file() and resolved != current and resolved not in found:
            found.append(resolved)
    return found


def _import_command(path: Path) -> str:
    return f"agentos db import --source {shlex.quote(str(path))}"


def _prepare_database(*, fresh: bool) -> None:
    """Create or upgrade the database. An older one is never imported without being asked."""
    import sqlite3

    path = _database_path()
    exists = path.is_file() and path.stat().st_size > 0
    try:
        if exists and current_revision(path) == SCHEMA_REVISION:
            return
    except sqlite3.DatabaseError:
        pass  # It is damaged. The upgrade leaves it alone and says how to go on.
    legacy = _legacy_databases()
    if not exists and legacy and not fresh:
        _say("An AgentOS database from an earlier version is in this folder:", style="yellow")
        for item in legacy:
            _say(f"  {item}")
        _say("Nothing was imported or changed. Choose one:")
        _say(f"  Keep that data:  {_import_command(legacy[0])}")
        _say("                   then: agentos setup")
        _say("  Start empty:     agentos setup --fresh")
        raise typer.Exit(code=0)
    _upgrade_database()


@app.command("setup")
def setup_cmd(
    non_interactive: bool = typer.Option(
        False,
        "--non-interactive",
        help="Run full discovery and report without interactive prompts",
    ),
    fresh: bool = typer.Option(
        False, "--fresh", help="Start with an empty database even if an older one was found"
    ),
) -> None:
    """Prepare AgentOS on this Mac: database, Keychain check, and what is installed."""
    _prepare_database(fresh=fresh)
    session = db()
    service = _get_provider_onboarding(session)
    report = asyncio.run(service.discover_all())

    summary = Table(title="AgentOS Setup Environment")
    summary.add_column("Check")
    summary.add_column("Status")
    summary.add_column("Detail")
    summary.add_row("Platform", "ok", report.platform)
    summary.add_row(
        as_said_here("Secure Keychain"),
        "verified"
        if report.keychain_status.is_secure and report.keychain_status.available
        else "unavailable",
        f"{report.keychain_status.backend_module}.{report.keychain_status.backend_name}",
    )
    summary.add_row(
        "Routing Policy",
        report.routing_mode.value,
        f"FREE_ONLY={'enforced' if report.free_only_enforced else 'off'}, "
        f"paid_api={'enabled' if report.paid_api_enabled else 'disabled'}",
    )
    summary.add_row(
        "Ollama Models",
        str(len(report.ollama_models)),
        ", ".join(report.ollama_models) if report.ollama_models else "none discovered",
    )
    console.print(summary)

    legacy = _legacy_databases()
    if legacy:
        console.print("\n[yellow]Legacy SQLite database(s) detected (left untouched):[/yellow]")
        for path in legacy:
            _say(f"  {path}")
            _say(f"  To use it instead of the current one: {_import_command(path)} --replace")

    _print_found("Senior Coding Agents", report.coding_agents, "none. Changing code needs one")
    _print_found("Free models", report.inference_providers, "none (optional)")
    _print_found("Web search", report.research_providers, "none (optional)")
    _say("How to set one up: agentos connect <name>", style="dim")

    if not non_interactive and console.is_terminal:
        _say("\nModel providers are optional. Changing code needs a coding agent.", style="dim")
        if typer.confirm("Connect a provider now?", default=False):
            choice = typer.prompt("Provider ID to connect (or 'skip')", default="skip").strip()
            if choice and choice.lower() != "skip":
                connect_provider(choice)


@app.command()
def doctor(
    as_json: bool = typer.Option(False, "--json", help="Print the results as JSON"),
) -> None:
    """Check this installation and say how to fix what is wrong. Changes nothing."""
    checks = asyncio.run(run_checks(cli_database=_CLI_DATABASE_OVERRIDE))
    problems = sum(check.status == "problem" for check in checks)
    if as_json:
        typer.echo(json.dumps([check.model_dump() for check in checks], indent=2))
    else:
        table = Table(title="AgentOS Doctor", title_justify="left")
        table.add_column("Check", no_wrap=True)
        table.add_column("Result", no_wrap=True)
        table.add_column("Details", overflow="fold")
        styles = {"ok": "green", "warning": "yellow", "problem": "red"}
        for check in checks:
            table.add_row(check.name, Text(check.status, styles[check.status]), Text(check.detail))
        console.print(table)
        fixes = [check for check in checks if check.fix]
        if fixes:
            _say("\nWhat to do:")
            for check in fixes:
                _say(f"  {check.name}: {check.fix}")
        if not problems:
            _say("\nNo problems found." if not fixes else "\nNo problems; the notes are optional.")
    if problems:
        raise typer.Exit(code=1)


@app.command("uninstall")
def uninstall_cmd(
    plan: bool = typer.Option(False, "--plan", help="List what is where. Removes nothing."),
) -> None:
    """List everything AgentOS has put on this Mac, with the commands that remove it."""
    if not plan:
        _fail("AgentOS removes nothing by itself. To see what is where: agentos uninstall --plan",
              code=2)  # fmt: skip
    from app.services.uninstall_plan import uninstall_plan

    path = _database_path()
    session = None
    if path.is_file() and path.stat().st_size and _schema_of(path) == SCHEMA_REVISION:
        session = db()
    else:
        _say("The database cannot be used, so keys and projects are missing in this list.",
             style="yellow")  # fmt: skip
    _say("This only lists. Nothing is removed. Do it yourself, from top to bottom:")
    for number, part in enumerate(uninstall_plan(session, path), 1):
        _say(f"\n{number}. {part.title}", style="bold")
        for line in part.found:
            _say(f"   {line}")
        for command in part.commands:
            _say(f"     {command}", style="cyan")
    _say("\nTo keep a copy of your data first: agentos db backup, and move both files elsewhere.")


@app.command("init")
def init_cmd(
    folder: Annotated[
        Path | None, typer.Argument(help="The folder of your project; else the current one")
    ] = None,
    yes: bool = typer.Option(False, "--yes", "-y", help="Say yes to the history and the checks"),
) -> None:
    """Make a folder ready: a Git history, the checks it has already, and what comes next."""
    from app.tui.consent import NobodyToAskError
    from app.tui.first_steps import FirstStepsError, begin

    try:
        begin(db(), folder or Path(_CLI_PROJECT or Path.cwd()), _say, yes=yes)
    except NobodyToAskError as exc:
        _fail(exc, code=2)
    except FirstStepsError as exc:
        _fail(exc)


@projects_app.callback(invoke_without_command=True)
def projects_list(
    ctx: typer.Context,
    everything: bool = typer.Option(False, "--all", help="Also empty ones whose folder is gone"),
) -> None:
    """List the projects that AgentOS knows, the one used last first."""
    if ctx.invoked_subcommand is not None:
        return
    from app.services.project_folders import known_projects

    found = known_projects(db())
    shown = [item for item in found if everything or item.tasks or not item.gone]
    if not shown:
        _say("No projects yet. Go to a folder and type: agentos init")
        return
    here = str(_project_root())
    table = _table(f"Projects ({len(shown)})", "Project", "Name", "Tasks", "Waiting", "Folder")
    for item in shown:
        note = "this folder" if item.project.root_path == here else item.state
        place = item.project.root_path + (f" ({note})" if note else "")
        table.add_row(
            short_id(item.project.id),
            Text(visible(item.project.name)),
            str(item.tasks),
            str(item.waiting),
            Text(visible(place)),
        )
    console.print(table)
    for item in shown:
        if item.gone:
            _say(
                f"If you have moved {item.project.name}: agentos projects relink "
                f"{short_id(item.project.id)} <its new folder>",
                style="yellow",
            )


@projects_app.command("relink")
def projects_relink(
    project: Annotated[str, typer.Argument(help="ID from `agentos projects`")],
    folder: Annotated[Path, typer.Argument(help="Where the project is now")],
    yes: bool = typer.Option(False, "--yes", "-y", help="Link without a question"),
) -> None:
    """Tell AgentOS where a project is after you have moved or renamed its folder."""
    _only_a_person("say where a project is")
    from app.services.project_folders import RelinkError, plan_relink, relink
    from app.tui.consent import NobodyToAskError, person_says_yes

    session = db()
    try:
        row = resolve_record(session, Project, project, label="project")
        plan = plan_relink(session, row, folder)
        if plan.known and not plan.is_the_same:
            raise RelinkError(
                f"{plan.new} does not look like {row.name}: none of the {plan.known} commits that "
                "AgentOS knows of it is there. Nothing was changed."
            )
        _say(f"{row.name}: {plan.old} -> {plan.new}")
        if not plan.known:
            _say("AgentOS knows no commit of it, so it cannot tell whether this is the same.",
                 style="yellow")  # fmt: skip
        if not person_says_yes("Link the project to this folder?", yes=yes, what="link"):
            _say("Nothing was changed.")
            raise typer.Exit(code=1)
        broken = relink(session, plan, actor="cli")
    except NobodyToAskError as exc:
        _fail(exc, code=2)
    except (IdLookupError, RelinkError) as exc:
        _fail(exc)
    _say(f"{plan.project.name} is linked to {plan.new}, with its tasks and memory.", style="green")
    for place in broken:
        _say(f"This copy could not be connected again: {place}", style="yellow")


@checks_app.callback(invoke_without_command=True)
def checks_show(ctx: typer.Context) -> None:
    """Show the checks of this project and how long each may take."""
    if ctx.invoked_subcommand is not None:
        return
    from app.services.known_checks import has_settings, recognise
    from app.tui.first_steps import say_what_was_found, show_checks

    session, root = db(), _project_root()
    if has_settings(session, root):
        if not show_checks(session, root, _say):
            raise typer.Exit(code=1)
        return
    _say(f"No checks are set up for {root}.")
    found = recognise(root)
    say_what_was_found(found, _say)
    if found.checks:
        _say("To save them: agentos checks setup")


@checks_app.command("setup")
def checks_setup(
    yes: bool = typer.Option(False, "--yes", "-y", help="Save without a question"),
) -> None:
    """Propose the tests and the build this project has already, and save them after a yes."""
    from app.services.known_checks import ChecksNotSavedError, has_settings
    from app.tui.consent import NobodyToAskError
    from app.tui.first_steps import offer_checks, show_checks

    session, root = db(), _project_root()
    if has_settings(session, root):
        _say("This project says itself how it is checked, so nothing was changed.")
        if not show_checks(session, root, _say):
            raise typer.Exit(code=1)
        return
    if (problem := repository_problem(root)) is not None:
        _fail(f"{problem}\nOr let AgentOS do it: agentos init")
    try:
        if not offer_checks(session, ensure_project(session, root), _say, yes=yes):
            raise typer.Exit(code=1)
    except NobodyToAskError as exc:
        _fail(exc, code=2)
    except ChecksNotSavedError as exc:
        _fail(exc)


@checks_app.command("outside")
def checks_outside(
    name: Annotated[str, typer.Argument(help="The check, as agentos checks names it")] = "",
) -> None:
    """Let one check run outside of the sandbox, with all your rights. You are asked first."""
    from app.tui.project_control import let_check_out

    with _control_errors():
        let_check_out(db(), _project_root(), name, _say, outside=True)


@checks_app.command("inside")
def checks_inside(
    name: Annotated[str, typer.Argument(help="The check, as agentos checks names it")] = "",
) -> None:
    """Close a check into the sandbox again."""
    from app.tui.project_control import let_check_out

    with _control_errors():
        let_check_out(db(), _project_root(), name, _say, outside=False)


@contextmanager
def _control_errors() -> Iterator[None]:
    from app.security.private_json import ControlError, UnreadableError

    try:
        yield
    except (ControlError, UnreadableError) as exc:
        _fail(exc)


def _help_for_this_computer(commands: typer.Typer) -> None:
    """The help comes from the first lines of each command, and those are written for a Mac."""
    for command in commands.registered_commands:
        if command.callback is not None and command.callback.__doc__:
            command.callback.__doc__ = as_said_here(command.callback.__doc__)
    for group in commands.registered_groups:
        if group.typer_instance is not None:
            _help_for_this_computer(group.typer_instance)


def main() -> None:
    """Entry point of the ``agentos`` command."""
    # Python warns about the code of others while AgentOS only looks whether it can be read.
    warnings.filterwarnings("ignore", category=SyntaxWarning)
    if not MAC:
        _help_for_this_computer(app)
    try:
        if automation.wants_json(sys.argv[1:]):
            raise SystemExit(automation.call(app))
        app()
    except (KeyboardInterrupt, EOFError):
        _say("Stopped.", style="yellow")
        raise SystemExit(130) from None
    except Exception as exc:
        import traceback

        log_event(
            "command_failed",
            level="ERROR",
            component="cli",
            fields={"error": str(exc), "traceback": traceback.format_exc()[-4000:]},
        )
        _say(
            SecretRedactor().redact_text(f"Something went wrong: {type(exc).__name__}: {exc}"),
            style="red",
        )
        _say("Details are in `agentos logs`. `agentos doctor` checks your installation.")
        raise SystemExit(1) from None
    finally:
        _close_cli_resources()
