"""What a request has done, in a few lines: files, checks, who worked, tokens, and the way back."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from rich.console import Console
from rich.table import Table
from rich.text import Text
from sqlalchemy.orm import Session

from app.database.models import (
    IntegrationCheck,
    IntegrationProposal,
    Project,
    ProposalStatus,
    Provider,
    ProviderTurn,
    Task,
    WorkerRun,
)
from app.database.models import Session as SessionRow
from app.inference.free_models import is_api_senior
from app.security.display import visible
from app.services.coding_run_service import plain_step_name
from app.services.id_lookup import short_id
from app.services.quality import own_tests_passed
from app.workspaces.proposals import checks_wait_for_person

MOST_FILES = 8
MOST_NAMES = 4
_NAMES = re.compile(r"diff --git (?:a/(?P<old>.+) b/(?P<new>.+)|\"a/.+\" \"b/(?P<quoted>.+)\")\Z")


@dataclass
class Spent:
    """Tokens of some turns or answers. Whoever reported none is counted apart."""

    tokens: int = 0
    turns: int = 0
    silent: int = 0

    def add(self, tokens: object) -> None:
        self.turns += 1
        if isinstance(tokens, int):
            self.tokens += tokens
        else:
            self.silent += 1

    def text(self) -> str:
        if not self.turns:
            return "0"
        if self.silent == self.turns:
            return "not reported"
        more = f" (and {self.silent} without a number)" if self.silent else ""
        return f"{self.tokens:,}{more}"

    def in_short(self) -> str:
        """For the status line: 12.4k, or 12.4k+ if somebody told no number."""
        if self.turns and self.silent == self.turns:
            return "not reported"
        return in_thousands(self.tokens) + ("+" if self.silent else "")


@dataclass
class Used:
    seniors: Spent = field(default_factory=Spent)
    free: Spent = field(default_factory=Spent)


def tokens_since(db: Session, project: Project, since: datetime) -> Used:
    """What one project used since then. API models at senior level cost no quota: they are free."""
    used = Used()
    turns = (
        db.query(ProviderTurn.usage_json, Provider.provider_type)
        .join(SessionRow, ProviderTurn.session_id == SessionRow.id)
        .outerjoin(Provider, SessionRow.provider_id == Provider.id)
        .filter(SessionRow.project_id == project.id, ProviderTurn.started_at >= since)
        .filter(ProviderTurn.completed_at.is_not(None))
    )
    for usage, agent in turns:
        if not is_api_senior(agent or ""):
            used.seniors.add(((usage or {}).get("tokens") or {}).get("total_tokens"))
    answers = (
        db.query(WorkerRun.total_tokens)
        .join(Task, WorkerRun.task_id == Task.id)
        .filter(Task.project_id == project.id, WorkerRun.created_at >= since)
        .filter(WorkerRun.execution_status == "completed")
    )
    for (tokens,) in answers:
        used.free.add(tokens)
    return used


def in_thousands(number: int) -> str:
    """Short enough for a status line: 950, 12.4k, 1.2M."""
    for size, unit in ((1_000_000, "M"), (1_000, "k")):
        if number >= size:
            return f"{number / size:.1f}".removesuffix(".0") + unit
    return str(number)


def lines_of_files(diff_text: str) -> list[tuple[str, int, int]]:
    """Each file of a change with its added and removed lines."""
    found: list[tuple[str, int, int]] = []
    old = new = 0  # Lines that the current part still has to contain.
    for line in diff_text.split("\n"):
        if old > 0 or new > 0:
            name, added, removed = found[-1]
            found[-1] = name, added + line.startswith("+"), removed + line.startswith("-")
            old -= not line.startswith(("+", "\\"))
            new -= not line.startswith(("-", "\\"))
        elif line.startswith("diff --git "):
            names = _NAMES.match(line)
            name = (names["new"] or names["quoted"]) if names else line.removeprefix("diff --git ")
            found.append((name, 0, 0))
        elif found and (part := re.match(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", line)):
            old, new = int(part[1] or 1), int(part[2] or 1)
    return found


def shortened(names: list[str], most: int = MOST_FILES) -> str:
    """A list that cannot fill the screen."""
    more = len(names) - most
    return ", ".join(names[:most]) + (f" and {more} more" if more > 0 else "")


def _with_parts(db: Session, steps: list[Task]) -> dict[str, Task]:
    """Every task below these steps, with the step that it belongs to."""
    found = {step.id: step for step in steps}
    below = list(found)
    while below:
        rows = db.query(Task.id, Task.parent_task_id).filter(Task.parent_task_id.in_(below)).all()
        fresh = {key: found[parent] for key, parent in rows if key not in found}
        found |= fresh
        below = list(fresh)
    return found


def _checks(db: Session, change: IntegrationProposal) -> str:
    rows = (
        db.query(IntegrationCheck)
        .filter_by(proposal_id=change.id)
        .order_by(IntegrationCheck.executed_at)
        .all()
    )
    newest = {row.check_type: row.status.lower().replace("_", " ") for row in rows}
    if newest:
        return ", ".join(f"{kind.replace('_', ' ')} {state}" for kind, state in newest.items())
    if checks_wait_for_person(change):
        return "not run, they wait for your permission"
    if (change.verification_json or {}).get("status") == "NOT_CONFIGURED":
        if own_tests_passed(db, change):
            return "its own tests passed, no others are set up"
        return "none are set up"
    return "none were run"


def summary_of(
    db: Session, root: Task, *, from_shell: bool = False
) -> list[tuple[str, list[str]]]:
    """Label and lines for each fact, or nothing if one look at the answer says it all."""
    steps = (
        db.query(Task)
        .filter(Task.parent_task_id == root.id)
        .order_by(Task.created_at, Task.id)
        .all()
    )
    of_step = _with_parts(db, steps)
    merged = (
        db.query(IntegrationProposal)
        .filter(IntegrationProposal.task_id.in_(of_step))
        .filter(IntegrationProposal.status == ProposalStatus.MERGED.value)
        .order_by(IntegrationProposal.created_at)
        .all()
    )
    if not merged and len(steps) < 2:
        return []
    used, seniors, alone, free = Used(), {}, {}, Counter()
    turns = (
        db.query(ProviderTurn.usage_json, ProviderTurn.status, SessionRow.task_id,
                 Provider.provider_type)
        .join(SessionRow, ProviderTurn.session_id == SessionRow.id)
        .join(Provider, SessionRow.provider_id == Provider.id)
        .filter(SessionRow.task_id.in_(of_step))
        .order_by(ProviderTurn.started_at)
    )  # fmt: skip
    for usage, state, task_id, agent in turns:
        # An API model that stands in for a senior costs no quota. Its requests are counted below.
        by_api = is_api_senior(agent)
        if not by_api:
            used.seniors.add(((usage or {}).get("tokens") or {}).get("total_tokens"))
        if state == "completed":
            shown = agent.rsplit("/", 1)[-1].split(":", 1)[-1] if by_api else agent
            step = plain_step_name(of_step[task_id])
            (alone if by_api else seniors).setdefault(shown, {})[step] = True
    for run in db.query(WorkerRun).filter(WorkerRun.task_id.in_(of_step)):
        if run.execution_status == "completed":
            used.free.add(run.total_tokens)
            free[run.model_id.rsplit("/", 1)[-1]] += 1
    found: list[tuple[str, list[str]]] = []
    if merged:
        files: dict[str, tuple[int, int]] = {}
        for change in merged:
            for name, added, removed in lines_of_files(change.diff_text or ""):
                before = files.get(name, (0, 0))
                files[name] = before[0] + added, before[1] + removed
        lines = [f"{name} +{added} -{removed}" for name, (added, removed) in files.items()]
        more = len(lines) - MOST_FILES
        found.append(("Files", lines[:MOST_FILES] + ([f"and {more} more"] if more > 0 else [])))
        found.append(("Checks", list(dict.fromkeys(_checks(db, change) for change in merged))))
    who = [f"{name}: {shortened(list(done), MOST_NAMES)}" for name, done in seniors.items()]
    if who or (alone and merged):
        found.append(("Seniors", who or ["none, so no credit was used"]))
    if free:
        did = {name.lower(): f"{shortened(list(d), MOST_NAMES)}, " for name, d in alone.items()}
        answers = [
            f"{name}: {did.get(name.lower(), '')}{n} answer{'s' if n > 1 else ''}"
            for name, n in free.most_common()
        ]
        found.append(("Free models", [shortened(answers, MOST_NAMES)]))
    said = f"seniors {used.seniors.text()}, free models {used.free.text()}"
    found.append(("Tokens", [said]))
    if merged:
        look = "agentos integration diff" if from_shell else "/diff"
        found.append(("Look at it", [f"{look} {short_id(change.id)}" for change in merged[-3:]]))
        found.append(("Take it back", ["agentos integration undo" if from_shell else "/undo"]))
    return found


def print_summary(console: Console, db: Session, root: Task, *, from_shell: bool = False) -> None:
    facts = summary_of(db, root, from_shell=from_shell)
    if not facts:
        return
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold", no_wrap=True)
    grid.add_column(overflow="fold")
    for label, lines in facts:
        grid.add_row(f"  {label}", Text(visible("\n".join(lines))))
    console.print(grid)
