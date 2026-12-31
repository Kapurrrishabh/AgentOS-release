"""What was used, what the last step was told, the projects, and the end of a request."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.core.dag_scheduler import OBJECTIVE_ROLE
from app.database.models import ContextRecord, Project, Task, TaskStatus
from app.inference.free_models import is_api_senior
from app.inference.schemas.capability import RoutingMode
from app.memory.context_files import FILES, ContextFiles
from app.memory.projector import open_graph
from app.observability.performance import measure
from app.orchestration.intent import forget_what_is_harmless
from app.routing.quota import about_quota, quota_of
from app.security.display import columns
from app.security.policy_config import PolicyConfig, is_authority_widening
from app.services.coding_run_service import plain_step_name
from app.services.id_lookup import IdLookupError
from app.tui.menu import Choice, choose
from app.tui.summary import print_summary, tokens_since

SEPARATOR = " · "


def start_of_today() -> datetime:
    """Midnight where the person is, as the database writes it."""
    now = datetime.now().astimezone()
    return now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def plain_place(path: str) -> str:
    home = str(Path.home())
    return "~" + path[len(home) :] if path.startswith(home + "/") else path


def that_fit(facts: list[str], room: int) -> list[str]:
    """The facts that a line has room for, the first ones before the others, each one whole."""
    kept: list[str] = []
    for fact in facts:
        if (needs := columns(fact) + len(SEPARATOR)) <= room:
            room -= needs
            kept.append(fact)
    return kept


class Overview:
    """Part of ``AgentOSTerminal``."""

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

    # -- the end of a request ---------------------------------------------------------------

    def _say_summary(self, root: Task | None) -> None:
        """What was changed, checked and used, and how to look at it or take it back."""
        if root is not None:
            print_summary(self.console, self.db, root, from_shell=self._from_shell)

    # -- what was used ----------------------------------------------------------------------

    def _used_today(self, project: Project | None) -> str:
        """For the status line. Nothing on a day without work."""
        if project is None:
            return ""
        used = tokens_since(self.db, project, start_of_today())
        if not used.seniors.turns and not used.free.turns:
            return ""
        return f"seniors {used.seniors.in_short()}, free {used.free.in_short()} today"

    def _known_quotas(self) -> str:
        """The senior agents that have told how much is left."""
        found = []
        for name in self._agents():
            if is_api_senior(name) or not self._installed(name):
                continue
            quota = quota_of(self.db, name)
            if quota.state == "zero":
                found.append(f"{name} used up")
            elif quota.state == "known" and quota.share is not None:
                found.append(f"{name} {quota.share:.0%}")
        return f"left: {', '.join(found)}" if found else ""

    def _cmd_usage(self, _argument: str) -> None:
        project = self._require_project()
        found = measure(self.db, project)
        today = tokens_since(self.db, project, start_of_today())
        self._say(
            f"Today in this project: seniors {today.seniors.text()} tokens, "
            f"free models {today.free.text()} tokens"
        )
        self._say("Since the beginning:", style="bold")
        self._say(f"Inference workers: {found.inference.text()}")
        self._say(f"Senior agents: {found.senior.text()}")
        if found.api_seniors.turns:
            self._say(f"API models at senior level: {found.api_seniors.text()}")
        accepted = sum(rate.accepted for rate in found.rates)
        judged = sum(rate.judged for rate in found.rates)
        self._say(f"Answers of inference workers accepted: {accepted} of {judged}")
        self._say("Quota of the senior agents:", style="bold")
        here = [name for name in self._agents() if self._installed(name)]
        for name in here:
            self._say(f"  {name}: {about_quota(self.db, name)}")
        if not here:
            self._say("  none is installed. Type /connect")
        self._say("Paid APIs are off. More: agentos usage", style="dim", copyable=True)

    _cmd_cost = _cmd_usage

    # -- what the agents were told ----------------------------------------------------------

    def _cmd_context(self, argument: str) -> None:
        """What AgentOS told the last step about the project, on top of the task itself."""
        project = self._require_project()
        rows = self.db.query(ContextRecord).filter_by(project_id=project.id)
        if argument.strip():
            rows = rows.filter_by(task_id=self._task(self._one(argument)[0]).id)
        last = rows.order_by(ContextRecord.created_at.desc(), ContextRecord.id.desc()).first()
        if last is None:
            self._say("No step was told anything about this project yet. It begins with /run.")
            return
        task = self.db.get(Task, last.task_id) if last.task_id else None
        when = last.created_at.replace(tzinfo=last.created_at.tzinfo or UTC).astimezone()
        who = "a free model" if last.worker == "inference" else last.worker
        self._say(
            f"{plain_step_name(task) if task is not None else 'A step'}: told to {who} on "
            f"{when:%d %b at %H:%M}",
            style="bold",
        )
        sources = [
            item for item in last.sources_json or [] if item.get("name") not in {None, "packet"}
        ]
        for item in sources[:20]:
            size = item.get("bytes")
            about = f", {size:,} bytes" if isinstance(size, int) else ""
            self._say(f"  {item['name']} ({item.get('reason') or 'for this step'}{about})")
        if not sources:
            self._say("  Nothing about the project, because nothing fitted this step.")
        if last.omitted_json:
            self._say(f"  Left out for lack of room: {', '.join(last.omitted_json[:10])}")
        whole = (
            f" of about {last.full_context_tokens:,} in all memory files"
            if last.full_context_tokens
            else ""
        )
        self._say(f"About {last.estimated_tokens:,} tokens{whole}, memory revision "
                  f"{last.context_revision}.")  # fmt: skip
        if last.state != "current":
            self._say("The project graph could not be used, so something may be missing.",
                      style="yellow")  # fmt: skip
        self._say("The request, the results of earlier steps and the files come on top of that.",
                  style="dim")  # fmt: skip

    def _cmd_compact(self, _argument: str) -> None:
        """Save where the work stands. There is no conversation that could be made shorter."""
        project = self._require_project()
        self._update_memory(project)
        files = ContextFiles(self.db, project)
        with open_graph(project) as graph:
            files.refresh(graph=graph)
        self._free_answer_id = None
        saved = [name for name in ("CURRENT_STATE.md", "PLAN_OF_ACTIONS.md", "SESSION_HANDOFF.md")
                 if name in FILES]  # fmt: skip
        self._say(f"The state of the work is saved: {', '.join(saved)}.", style="green")
        self._say(f"In {files.folder}", style="dim", copyable=True)
        last = (
            self.db.query(ContextRecord.estimated_tokens)
            .filter_by(project_id=project.id)
            .order_by(ContextRecord.created_at.desc())
            .first()
        )
        told = f" The last one got about {last[0]:,} tokens of them, see /context." if last else ""
        self._say(
            "Nothing else has to be made shorter: AgentOS sends no conversation along. Each step "
            f"starts fresh and gets only what fits it from these files.{told}"
        )

    # -- projects ---------------------------------------------------------------------------

    def _known_projects(self) -> list[tuple[Project, int]]:
        """The projects of this Mac with their open steps, the one used last first."""
        over = (TaskStatus.COMPLETED.value, TaskStatus.CANCELLED.value)
        found = []
        for project in self.db.query(Project).all():
            steps = self.db.query(Task).filter(
                Task.project_id == project.id, Task.role_required != OBJECTIVE_ROLE
            )
            last = steps.order_by(Task.created_at.desc()).first()
            at = last.created_at if last is not None else project.created_at
            count = steps.filter(Task.status.not_in(over)).count()
            found.append((at.replace(tzinfo=None), project, count))
        return [(row, count) for _at, row, count in sorted(found, key=lambda f: f[0], reverse=True)]

    def _cmd_projects(self, argument: str) -> None:
        known = self._known_projects()
        if not known:
            self._say("No project is known yet. One appears with its first request.")
            return
        wanted = argument.strip()
        if not wanted and self.guided:
            wanted = self._pick_project(known)
            if not wanted:
                return
        if wanted:
            self._open_project(self._project_named(wanted, [row for row, _count in known]))
            return
        for number, (row, count) in enumerate(known, 1):
            here = " (open here)" if row.root_path == str(self.project_root) else ""
            gone = "" if Path(row.root_path).is_dir() else ", the folder is gone"
            steps = f"{count} open step{'' if count == 1 else 's'}"
            self._say(f"{number:>3}. {row.name}{here}: {steps}{gone}")
            self._say(f"     {plain_place(row.root_path)}", style="dim", copyable=True)
        self._say("To work in another one: /projects <number or name>")

    def _pick_project(self, known: list[tuple[Project, int]]) -> str | None:
        choices = [
            Choice(
                row.id,
                f"{row.name}  {plain_place(row.root_path)}",
                "open here" if row.root_path == str(self.project_root) else f"{count} open",
            )
            for row, count in known
            if Path(row.root_path).is_dir()
        ]
        return choose("Which project do you want to work in?", choices) if choices else None

    def _project_named(self, wanted: str, known: list[Project]) -> Project:
        """By number, name, folder or ID. Two with one name are told apart by their folder."""
        if wanted.isdigit() and 1 <= int(wanted) <= len(known):
            return known[int(wanted) - 1]
        folder = str(Path(wanted).expanduser())
        found = [
            row
            for row in known
            if wanted.lower() == row.name.lower()
            or folder.rstrip("/") == row.root_path
            or (len(wanted) >= 6 and row.id.startswith(wanted))
        ]
        if len(found) == 1:
            return found[0]
        if found:
            places = ", ".join(plain_place(row.root_path) for row in found)
            raise IdLookupError(f"Several projects are called {wanted}. Name the folder: {places}")
        raise IdLookupError(
            f"No project is called {wanted}. /projects lists them. For a new one, start agentos "
            "in its folder."
        )

    def _open_project(self, project: Project) -> None:
        """Go on in another project, as if this window had been opened there."""
        root = Path(project.root_path)
        if root == self.project_root:
            self._say(f"{project.name} is open here already.")
            return
        if not root.is_dir():
            raise IdLookupError(f"The folder of {project.name} is gone: {root}")
        try:
            os.chdir(root)
        except OSError as exc:
            raise IdLookupError(f"{root} cannot be opened: {exc.strerror or exc}") from exc
        guard, routing = self.orchestrator.permission_guard, self.active_mode
        mode, profile = guard.mode, self.orchestrator.reasoning_profile
        guided, typed = self.guided, self._typed
        self.__init__(  # type: ignore[misc]
            self.db, console=self.console, project_root=root, policy_service=self.policy_service
        )
        self.guided, self._typed = guided, typed
        forget_what_is_harmless()
        self._listed, self._board, self._board_for = (0.0, []), None, None
        # What this window may do was said for the other project. Only less than that comes along.
        begins = self.orchestrator.permission_guard.mode
        if not is_authority_widening(
            PolicyConfig(permission_mode=begins.value), PolicyConfig(permission_mode=mode.value)
        ):
            self._mode_authority.set_mode(mode.value, actor="human_tui")
        if routing in {RoutingMode.LOCAL, RoutingMode.LOCAL_ONLY}:
            self.active_mode = routing
        self.orchestrator.reasoning_profile = profile
        if self.guided:
            self._welcome()
        else:
            self.render_banner()
        now = self.orchestrator.permission_guard.mode
        if now is not mode:
            self._say(f"The mode is {now.value} here. {mode.value} was for the other project.")
