"""Take a merged change back with a new commit, and bring it back the same way.

Nothing is rewritten: a revert is a commit like any other, so undoing the undo is one more. Before
anything happens the result is worked out in Git's own storage only. The person sees exactly that,
and it is refused if it no longer fits.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from dataclasses import dataclass, field
from datetime import UTC
from pathlib import Path

from sqlalchemy.orm import Session

from app.database.models import (
    IntegrationApprovalHistory,
    IntegrationProposal,
    Project,
    ProposalStatus,
)
from app.security.git import changed_paths, diff_bytes, run_git, status_entries
from app.workspaces.integration import MainBranchProtectionError
from app.workspaces.proposals import FOUND_IN_TARGET, IntegrationProposalService, ProposalError

# What Git leaves in its folder while the person is in the middle of something.
_UNFINISHED = (
    "MERGE_HEAD", "REVERT_HEAD", "CHERRY_PICK_HEAD", "rebase-merge", "rebase-apply",
    "sequencer",  # Between two commits of a series.
)  # fmt: skip


class UndoError(ProposalError):
    """A merged change cannot be taken back now. The message says why and what to do."""


@dataclass(frozen=True)
class UndoPlan:
    """What taking back would do, worked out without touching a file of the person."""

    proposal_id: str
    branch: str
    head: str  # Where the branch stands now.
    reverts: str  # The merge, or the commit that took it back.
    back: bool  # True if this brings a change back that was taken back before.
    result: str  # A commit that no branch knows, with the files as they would be.
    files: list[str]
    diff: str
    stays: list[str] = field(default_factory=list)  # Results in the folder that Git does not know.


def _names(names: list[str], limit: int = 5) -> str:
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" * (len(names) > limit))


class ChangeUndo:
    def __init__(self, db: Session, service: IntegrationProposalService | None = None) -> None:
        self.db = db
        self.service = service or IntegrationProposalService(db)
        self.git = self.service.git_manager

    def newest(self, project: Project) -> IntegrationProposal | None:
        """The change that was merged last and is still in the project."""
        rows = (
            self.db.query(IntegrationProposal)
            .filter_by(project_id=project.id, status=ProposalStatus.MERGED.value)
            .filter(IntegrationProposal.merge_commit.is_not(None))
            .order_by(IntegrationProposal.merged_at.desc())
            .all()
        )
        gone: dict[str, dict[str, str]] = {}
        for row in rows:
            if row.target_branch not in gone:
                merges = [str(item.merge_commit) for item in rows]
                gone[row.target_branch] = self.git.undone_by(project, row.target_branch, merges)
            if str(row.merge_commit) not in gone[row.target_branch]:
                return row
        return None

    def plan(self, project: Project, proposal: IntegrationProposal) -> UndoPlan:
        """Work out what would change. Raises ``UndoError`` if it cannot be done now."""
        merge, branch = self._merge_of(proposal), proposal.target_branch
        repo = Path(project.root_path).resolve()
        self._refuse_if_busy(repo, branch)
        head = run_git(repo, "rev-parse", "HEAD").stdout.strip()
        known = run_git(repo, "merge-base", "--is-ancestor", merge, head, check=False)
        if known.returncode != 0:
            raise UndoError(
                f"This change is not in the history of '{branch}' any more. The history was "
                "rewritten since, so there is nothing that AgentOS could take back."
            )
        taken_back_by = self.git.undone_by(project, branch, [merge]).get(merge)
        reverts = taken_back_by or merge
        result = self._result(project, repo, head, reverts, proposal)
        files = changed_paths(repo, head, result)
        if not files:
            raise UndoError(
                f"There is nothing to do: the files in '{branch}' are already as "
                + ("they were with this change." if taken_back_by else "before this change.")
            )
        self._refuse_if_unsaved(project, repo, result, files)
        delivered = (proposal.verification_json or {}).get("delivered")
        return UndoPlan(
            proposal_id=proposal.id,
            branch=branch,
            head=head,
            reverts=reverts,
            back=taken_back_by is not None,
            result=result,
            files=files,
            diff=diff_bytes(repo, f"{head}..{result}").decode("utf-8", errors="replace"),
            stays=[str(name) for name in delivered] if isinstance(delivered, list) else [],
        )

    def carry_out(
        self, project: Project, plan: UndoPlan, *, actor: str, allow_protected: bool = False
    ) -> str:
        """Make the commit that ``plan`` describes and write it down. Returns the commit."""
        proposal = self.service.get_proposal(plan.proposal_id)
        if self.git.is_protected_branch(project, plan.branch) and not allow_protected:
            raise MainBranchProtectionError(
                f"'{plan.branch}' is protected. Add --allow-protected to change it."
            )
        repo = Path(project.root_path).resolve()
        now = self.plan(project, proposal)
        if (now.head, now.reverts) != (plan.head, plan.reverts):
            raise UndoError(
                "Your project has changed since this was shown, so nothing was done. "
                "Look at it again first."
            )
        parents = run_git(repo, "rev-list", "--parents", "-n", "1", plan.reverts).stdout.split()
        side = ["-m", "1"] if len(parents) > 2 else []  # A merge: go back to the branch before it.
        there = {name for name in plan.files if os.path.lexists(repo / name)}
        try:
            # Without a short reference: the full one says later that this was taken back.
            done = run_git(
                repo, "revert", "--no-edit", "--no-reference", *side, plan.reverts, check=False
            )
        except BaseException:
            if not self._drop(repo, plan.reverts):
                self._put_back(repo, plan, there)
            raise
        if done.returncode != 0:
            # Git writes the files first and the commit last, so it can fail in between.
            if not self._drop(repo, plan.reverts):
                self._put_back(repo, plan, there)
            said = (done.stderr or done.stdout).strip()
            half = sorted({name for _code, name in status_entries(repo)} & set(plan.files))
            if half:
                raise UndoError(
                    f"Git stopped in the middle: {said}\nNothing is recorded, but these files are "
                    f"changed: {_names(half)}. Once Git works again, look at them with `git status`"
                    f". To have them as before: git restore --staged --worktree -- "
                    f"{shlex.join(half)}"
                )
            raise UndoError(f"Git did not take it back, and nothing was changed: {said}")
        commit = run_git(repo, "rev-parse", "HEAD").stdout.strip()
        self.service.record_undo(
            proposal, project, commit=commit, reverted=plan.reverts, back=plan.back, actor=actor
        )
        return commit

    # -- what speaks against it -------------------------------------------------------------

    def _merge_of(self, proposal: IntegrationProposal) -> str:
        if proposal.status == ProposalStatus.MERGED.value and proposal.merge_commit:
            return proposal.merge_commit
        by_hand = (
            self.db.query(IntegrationApprovalHistory)
            .filter_by(proposal_id=proposal.id, action=FOUND_IN_TARGET)
            .first()
        )
        if by_hand is not None:
            raise UndoError(
                "You brought this change into your project yourself, so AgentOS does not know "
                "which commit it was. Find it with `git log`, then: git revert <commit>"
            )
        if proposal.status == ProposalStatus.MERGE_IN_PROGRESS.value:
            raise UndoError("This change is being merged right now. Try again when that is done.")
        raise UndoError("This change was never merged, so there is nothing to take back.")

    @staticmethod
    def _refuse_if_busy(repo: Path, branch: str) -> None:
        on = run_git(repo, "branch", "--show-current", check=False).stdout.strip()
        if on != branch:
            raise UndoError(
                f"This change is in '{branch}', and your project is on '{on or 'no branch'}'. "
                f"Run `git switch {branch}`, then try again."
            )
        for name in _UNFINISHED:
            place = run_git(repo, "rev-parse", "--git-path", name, check=False).stdout.strip()
            if place and (repo / place).exists():
                raise UndoError(
                    "Git is in the middle of something in this project, such as a merge or a "
                    "rebase. Finish it or drop it first. `git status` says how."
                )

    def _refuse_if_unsaved(
        self, project: Project, repo: Path, result: str, files: list[str]
    ) -> None:
        entries = [(code, name) for code, name in status_entries(repo) if code != "??"]
        edited = sorted({name for _code, name in entries} & set(files))
        if edited:
            raise UndoError(
                f"You have changes in {_names(edited)} that are not saved in Git, and this would "
                "touch the same files. Commit them or put them away first."
            )
        # Git would put them into the same commit, or refuse without saying why.
        staged = sorted({name for code, name in entries if code[0] != " "})
        if staged:
            raise UndoError(
                f"You have marked files for your next commit: {_names(staged)}. Commit them "
                "first, or unmark them with `git restore --staged .`"
            )
        in_the_way = self.git.names_in_the_way(project, result)
        if in_the_way:
            raise UndoError(
                f"These are in your folder but not in Git, and they would be replaced: "
                f"{_names(in_the_way)}. Move or rename them first."
            )

    # -- the result, without touching a file ------------------------------------------------

    def _result(
        self, project: Project, repo: Path, head: str, reverts: str, proposal: IntegrationProposal
    ) -> str:
        """The files after the revert, as a commit that no branch knows."""

        def commit(tree: str, *parents: str) -> str:
            options = [part for parent in parents for part in ("-p", parent)]
            made = run_git(repo, "commit-tree", tree, *options, "-m", "preview", check=False)
            if made.returncode != 0:
                raise UndoError(
                    f"Git could not work out what would change: {made.stderr.strip()[:300]}"
                )
            return made.stdout.strip()

        # What a revert does: from the change to the state before it, applied to what is there now.
        start = commit(f"{reverts}^{{tree}}")
        before, now = commit(f"{reverts}^1^{{tree}}", start), commit(f"{head}^{{tree}}", start)
        found = self.git.detect_merge_conflicts(project, before, now)
        if found["has_conflicts"]:
            listed = found["conflicting_files"]
            names = [str(name) for name in listed] if isinstance(listed, list) else []
            raise UndoError(self._explain_conflict(project, repo, reverts, names, proposal))
        return commit(str(found["output"]).split()[0], head)

    def _explain_conflict(
        self,
        project: Project,
        repo: Path,
        reverts: str,
        names: list[str],
        proposal: IntegrationProposal,
    ) -> str:
        later = set(run_git(repo, "rev-list", f"{reverts}..HEAD", check=False).stdout.split())
        rows = (
            self.db.query(IntegrationProposal)
            .filter_by(project_id=project.id, status=ProposalStatus.MERGED.value)
            .filter(IntegrationProposal.id != proposal.id)
            .order_by(IntegrationProposal.merged_at.desc())
        )
        touched = [row for row in rows if set(row.changed_files_json or []) & set(names)]
        merges = {str(row.merge_commit): row.id[:8] for row in touched}
        gone = self.git.undone_by(project, proposal.target_branch, list(merges))
        after = [name for merge, name in merges.items() if merge in later and merge not in gone]
        said = (
            f"Something was changed later in the same places of {_names(names) or 'these files'}, "
            "so this does not go by itself. Nothing was changed. "
        )
        if after:
            return said + f"These later changes touched the same files: {_names(after)}. Take " + (
                "them back first, the newest one first." if len(after) > 1 else "it back first."
            )
        if reverts == proposal.merge_commit:
            return said + "Ask AgentOS in your own words to remove what you no longer want."
        # It built on others that were taken back after it. The one merged first comes first.
        lacks = [name for merge, name in reversed(merges.items()) if gone.get(merge) in later]
        if lacks:
            return said + f"These changes were taken back after it: {_names(lacks)}. Bring " + (
                "them back first, in this order." if len(lacks) > 1 else "it back first."
            )
        return said + "Ask AgentOS in your own words to make this change again."

    @staticmethod
    def _drop(repo: Path, reverts: str) -> bool:
        """Leave no half of a revert behind. Only our own one is dropped."""
        try:
            open_one = run_git(repo, "rev-parse", "--verify", "--quiet", "REVERT_HEAD", check=False)
            if open_one.stdout.strip() != reverts:
                return False
            return run_git(repo, "revert", "--abort", check=False).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _put_back(self, repo: Path, plan: UndoPlan, there: set[str]) -> None:
        """Git ended between two files or before its commit, and then it knows of no revert.

        These files were as in Git a moment ago. One that holds something else now was edited by
        the person in this very moment, so it stays.
        """
        try:
            if run_git(repo, "rev-parse", "HEAD").stdout.strip() != plan.head:
                return  # The commit was made already.
            half = [
                name
                for name in plan.files
                if not os.path.lexists(repo / name)
                or self.git.same_content(repo, repo / name, plan.result, name)
            ]
            if not half:
                return
            if run_git(repo, "reset", "--quiet", "--", *half, check=False).returncode != 0:
                return  # Another Git is at work here, maybe in another window. These are its files.
            known = run_git(repo, "ls-files", "-z", "--", *half).stdout.split("\0")
            if any(known):
                run_git(repo, "restore", "--", *filter(None, known), check=False)
            for name in set(half) - set(known) - there:
                (repo / name).unlink(missing_ok=True)
        except (OSError, subprocess.SubprocessError):
            return


def merged_on(proposal: IntegrationProposal) -> str:
    when = proposal.merged_at
    return f"{when.replace(tzinfo=when.tzinfo or UTC).astimezone():%d %b %Y %H:%M}" if when else ""
