"""The projects that AgentOS knows, and how one finds its folder again after a move.

A project is known by its folder. After a move AgentOS would take it for a new one, without its
tasks, changes and memory. Linking it again only changes that one entry.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database.models import AuditLog, IntegrationProposal, Project, Task, Workspace
from app.security.git import run_git
from app.services.project_service import canonical_project_root, find_project
from app.services.stricter_settings import from_entry

OPEN_CHANGES = ("READY_FOR_REVIEW", "CHECKS_FAILED", "APPROVED", "PREFLIGHT_FAILED")
MAX_COMMITS = 50


class RelinkError(RuntimeError):
    """The project was not linked to the folder. Nothing was changed."""


@dataclass(frozen=True)
class KnownProject:
    project: Project
    state: str
    tasks: int
    waiting: int

    @property
    def gone(self) -> bool:
        return self.state == GONE


GONE = "folder is gone"


def known_projects(db: Session) -> list[KnownProject]:
    """All projects, the one used last first."""
    tasks = _count(db, Task.project_id)
    waiting = _count(
        db, IntegrationProposal.project_id, IntegrationProposal.status.in_(OPEN_CHANGES)
    )
    used = {
        key: when
        for key, when in db.query(Task.project_id, func.max(Task.created_at)).group_by(
            Task.project_id
        )
    }
    rows = sorted(
        db.query(Project),
        key=lambda row: (used.get(row.id) or row.created_at).replace(tzinfo=None),
        reverse=True,
    )
    return [
        KnownProject(row, _state(Path(row.root_path)), tasks.get(row.id, 0), waiting.get(row.id, 0))
        for row in rows
    ]


def _count(db: Session, column, *only) -> dict[str, int]:  # noqa: ANN001, ANN002
    return dict(db.query(column, func.count()).filter(*only).group_by(column).all())


def _state(root: Path) -> str:
    if not root.is_dir():
        return GONE
    return "" if (root / ".git").exists() else "no Git history"


@dataclass(frozen=True)
class Relink:
    project: Project
    old: Path
    new: Path
    other: Project | None  # An empty entry that the new folder has already.
    known: int  # How many commits of this project AgentOS knows by name.
    found: int  # How many of them are in the new folder.

    @property
    def is_the_same(self) -> bool:
        return self.found > 0


def plan_relink(db: Session, project: Project, folder: Path) -> Relink:
    """Look whether ``folder`` can be the project's new place. Changes nothing."""
    if not folder.expanduser().is_dir():
        raise RelinkError(f"{folder} is not a folder.")
    new, old = canonical_project_root(folder), Path(project.root_path)
    if new == old:
        raise RelinkError(f"{project.name} is linked to {new} already.")
    if new != folder.expanduser().resolve():
        raise RelinkError(f"{folder} is a part of the project {new}. Name that folder instead.")
    # The old name may still lead here: a link was left behind, or only capitals have changed.
    if (old / ".git").exists() and not old.samefile(new):
        raise RelinkError(
            f"The project is still in {old}, so it has not moved. If that is an old copy, rename "
            "it first."
        )
    if not (new / ".git").exists():
        raise RelinkError(f"{new} has no Git history, so it cannot be the project that has moved.")
    other = find_project(db, new)
    if other is not None and db.query(Task.id).filter_by(project_id=other.id).first():
        raise RelinkError(
            f"AgentOS has worked in {new} as a project of its own already, and two histories "
            "cannot be put together."
        )
    commits = _commits_of(db, project)
    found = sum(
        run_git(new, "cat-file", "-e", f"{commit}^{{commit}}", check=False).returncode == 0
        for commit in commits
    )
    return Relink(project, old, new, other, len(commits), found)


def _commits_of(db: Session, project: Project) -> list[str]:
    rows = (
        db.query(IntegrationProposal.base_commit, IntegrationProposal.merge_commit)
        .filter_by(project_id=project.id)
        .order_by(IntegrationProposal.created_at.desc())
        .limit(MAX_COMMITS)
    )
    bases = db.query(Workspace.file_ownership_json).filter_by(project_id=project.id)
    noted = [(facts or {}).get("base_commit") for (facts,) in bases.limit(MAX_COMMITS)]
    named = [commit for row in rows for commit in row] + noted
    return list(dict.fromkeys(str(commit) for commit in named if commit))


def relink(db: Session, plan: Relink, *, actor: str) -> list[str]:
    """Link the project to its new folder. Returns copies of it that Git could not repair."""
    # Another window may have begun to work there while the person was asked.
    db.rollback()
    plan = plan_relink(db, plan.project, plan.new)
    project = plan.project
    if plan.other is not None:
        # Nothing is deleted: the empty entry takes the place of the old folder.
        plan.other.root_path = str(plan.old)
    if project.name == plan.old.name:
        project.name = plan.new.name
    project.root_path = str(plan.new)
    # The person may have said it again in the new folder: "LOCAL_ONLY". It must not get lost.
    stricter = from_entry(project.id, plan.other.id) if plan.other is not None else []
    db.add(
        AuditLog(
            actor_type="user",
            actor_id=actor,
            action="project_relinked",
            resource_type="project",
            resource_id=project.id,
            result="relinked",
            metadata_json={"from": str(plan.old), "to": str(plan.new), "stricter": stricter},
        )
    )
    db.commit()
    return _repair_copies(db, project, plan.old)


def _repair_copies(db: Session, project: Project, old: Path) -> list[str]:
    """The copies for open tasks point to the old folder. Git can turn them to the new one."""
    records = Path(project.root_path) / ".git" / "worktrees"
    rows = db.query(Workspace).filter(
        Workspace.project_id == project.id, Workspace.cleaned_at.is_(None)
    )
    there = [row for row in rows if Path(row.worktree_path).is_dir()]
    if not there:
        return []
    run_git(project.root_path, "worktree", "repair", check=False)
    for row in there:
        noted = (row.file_ownership_json or {}).get("git_dir")
        # AgentOS trusts only the record that it has noted, so that has to move as well.
        if isinstance(noted, str) and Path(noted).parent == old / ".git" / "worktrees":
            now = records / Path(noted).name
            if now.is_dir() and not now.is_symlink():
                row.file_ownership_json = {**row.file_ownership_json, "git_dir": str(now)}
    db.commit()
    return [
        row.worktree_path
        for row in there
        if run_git(row.worktree_path, "rev-parse", "--verify", "HEAD", check=False).returncode != 0
    ]
