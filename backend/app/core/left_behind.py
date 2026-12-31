"""What a window that was killed leaves behind: its coding agent, its jobs and its open turns.

An orderly end tidies up by itself. After ``kill -9`` or a crash the next window does it, and it
has to be sure first: another window may be alive and at work on the same project.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from contextlib import suppress
from datetime import UTC, datetime
from itertools import takewhile

from sqlalchemy.orm import Session

from app.core.alone import BusyError, alone
from app.core.liveness import ask_ps, is_owner_alive, name_of, process_token
from app.core.owners import RUNS, owner_of
from app.core.task_state import transition_task
from app.database.models import (
    Provider,
    ProviderTurn,
    Task,
    TaskCheckpoint,
    TaskStatus,
    WorkerRun,
    Workspace,
)
from app.database.models import Session as SessionRow
from app.here import MAC, as_said_here
from app.observability.logger import log_event

AGENT = "agent"  # In the note about a run, beside the window that owns it.
JOB = "delegation_created"
AT_WORK = (TaskStatus.RUNNING.value, TaskStatus.STARTING.value)
LAUNCHD = 1  # Who gets the programs of a process that has ended.
PATIENCE = 2.0  # Seconds in which a program may end by itself.
NOBODY_WAITS = "The window that asked for it is gone."
NO_ANSWER = (
    as_said_here(
        "macOS does not say right now whether the agent of a closed window still runs. "
        "Try again in a moment."
    )
)


# -- coding agents ------------------------------------------------------------------------------


def note_agent(db: Session, task_id: str, session_id: str | None, pid: int) -> None:
    """Write down which program works for this run, as soon as it is started."""
    token = process_token(pid)
    row = _run_of(db, task_id, session_id)
    if token is None or row is None:
        return
    try:
        leads = os.getpgid(pid) == pid
    except OSError:
        return  # It has ended already.
    row.payload_json = {**(row.payload_json or {}), AGENT: {"process": token, "group": leads}}
    db.commit()


def _run_of(db: Session, task_id: str, session_id: str | None) -> TaskCheckpoint | None:
    for row in _runs(db, task_id):
        if (row.payload_json or {}).get("session_id") == session_id:
            return row
    return None


def _runs(db: Session, task_id: str) -> list[TaskCheckpoint]:
    return (
        db.query(TaskCheckpoint)
        .filter(TaskCheckpoint.task_id == task_id, TaskCheckpoint.checkpoint_type.in_(RUNS))
        .order_by(TaskCheckpoint.created_at.desc())
        .populate_existing()
        .all()
    )


def end_agents(db: Session, task_id: str) -> list[int]:
    """End the agents that dead windows started for this step. Returns those that still run.

    Such an agent goes on writing into the copy in which the next one works. Raises ``BusyError``
    if macOS does not say whether one of them is still there.
    """
    left: list[int] = []
    task = db.get(Task, task_id)
    space = db.get(Workspace, task.workspace_id) if task and task.workspace_id else None
    copy = os.path.realpath(space.worktree_path) if space is not None else None
    for row in _runs(db, task_id):
        facts = row.payload_json or {}
        agent = facts.get(AGENT)
        if not isinstance(agent, dict) or is_owner_alive(facts.get("owner")):
            continue
        token, leads = agent.get("process"), agent.get("group") is True
        if not isinstance(token, str):
            continue
        if not (pid := _is_ours(token, leads=leads, copy=copy)):
            continue
        ended = _end(pid, leads=leads)
        if not ended:
            left.append(pid)
        log_event(
            "agent_left_behind",
            level="WARNING" if ended else "ERROR",
            component="recovery",
            fields={"task_id": task_id, "pid": pid, "ended": ended},
        )
    return left


def _is_ours(token: str, *, leads: bool, copy: str | None) -> int | None:
    """The ID of exactly the process that was noted, if it still runs and has lost its window.

    macOS uses an ID again. So the start time has to be the same, the person has to be the same,
    and the process has to be where such a program is after its window is gone. If only the agent
    has ended, the ID is that of its group.
    """
    number, _, _started = token.partition("@")
    if not number.isdigit() or int(number) <= LAUNCHD:
        return None
    pid = int(number)
    said = ask_ps(pid, "lstart=", "ppid=", "pgid=", "uid=", "stat=")
    if said is None:
        raise BusyError(NO_ANSWER)
    if len(facts := said.rsplit(" ", 4)) != 5:  # It is gone.
        return pid if leads and copy is not None and _others_work_in(pid, copy) else None
    started, parent, group, user, state = facts
    same = f"{pid}@{started}" == token and user == str(os.getuid())
    placed = _lost_its_window(int(parent)) and (not leads or group == number)
    return pid if same and placed and not state.startswith("Z") else None


def _lost_its_window(parent: int) -> bool:
    """Whether this parent is the one that takes over the programs of processes that have ended.

    On a Mac that is the first of all. On Linux the session of the person can have one of its own,
    and in WSL each window of Windows has.
    """
    if parent == LAUNCHD or MAC:
        return parent == LAUNCHD
    name = name_of(parent)
    return name in {"systemd", "init", "SessionLeader"} or name.startswith(("Relay(", "init("))


def _folders_of(group: int) -> list[str]:
    """Where the processes of a group work, as Linux says it."""
    found = []
    for name in os.listdir("/proc"):
        if name.isdigit() and ask_ps(int(name), "pgid=") == str(group):
            with suppress(OSError):  # It has ended, or belongs to somebody else.
                found.append(os.readlink(f"/proc/{name}/cwd"))
    return found


def _others_work_in(group: int, copy: str) -> bool:
    """Whether something that an agent has started goes on in its copy, now that it is gone.

    Most agents end when their window does, but not what they had started. macOS gives no new
    process the ID of a group in which somebody is left, only after a restart. So it also has to be
    a group that works in the copy of this step.
    """
    try:
        os.killpg(group, 0)
    except OSError:
        return False  # Nobody is left in it, or it is not ours.
    if not MAC:
        return any(place == copy or place.startswith(f"{copy}/") for place in _folders_of(group))
    try:
        found = subprocess.run(  # noqa: S603 - a fixed program and a number
            ["/usr/sbin/lsof", "-a", "-g", str(group), "-d", "cwd", "-n", "-P", "-w", "-Fn"],
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=10,
            env={"LC_ALL": "en_US.UTF-8"},  # Else it writes codes in place of some letters.
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BusyError(NO_ANSWER) from exc
    folders = [line[1:] for line in found.stdout.splitlines() if line.startswith("n")]
    return any(folder == copy or folder.startswith(f"{copy}/") for folder in folders)


def _end(pid: int, *, leads: bool) -> bool:
    """Ask it to end, and after a moment make it end, with everything in its group."""
    for number in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pid, number) if leads else os.kill(pid, number)
        except (ProcessLookupError, PermissionError):
            pass  # Looked at below: it may have ended just now.
        until = time.monotonic() + PATIENCE
        while time.monotonic() < until:
            if _is_gone(pid):
                if leads and number == signal.SIGTERM:
                    _end_the_rest(pid)
                return True
            time.sleep(0.05)
    return _is_gone(pid)


def _end_the_rest(group: int) -> None:
    try:
        os.killpg(group, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass  # Nobody is left in it.


def _is_gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return (ask_ps(pid, "stat=") or "?").startswith("Z")


# -- steps and jobs -----------------------------------------------------------------------------


def is_job(db: Session, task: Task) -> bool:
    """Whether a step or a coding agent handed this to a free model and waits for the answer."""
    rows = db.query(TaskCheckpoint.id).filter_by(task_id=task.id, checkpoint_type=JOB)
    return task.parent_task_id is not None and rows.first() is not None


def close_task(db: Session, task: Task, owner: object, to: TaskStatus, why: str) -> bool:
    """Settle what ``owner`` left at work, unless another window has done so or has taken it."""
    try:
        with alone(db):
            db.refresh(task)
            if task.status not in AT_WORK or owner_of(db, task.id, RUNS) != owner:
                return False
            before = task.status
            transition_task(before, to)
            task.status, task.error_message = to.value, why
            if to is TaskStatus.INTERRUPTED:
                db.add(
                    TaskCheckpoint(
                        task_id=task.id,
                        checkpoint_type="interrupted_on_restart",
                        payload_json={"previous_status": before},
                    )
                )
            open_ones = db.query(SessionRow).filter(
                SessionRow.task_id == task.id,
                SessionRow.status.in_(("created", "running", "active")),
            )
            for session in open_ones:
                session.status, session.closed_at = "interrupted", datetime.now(UTC)
            _end_requests(db, task.id)
    except BusyError:
        return False  # Somebody is saving right now. The next look settles it.
    return True


def close_jobs(db: Session, task: Task) -> None:
    """The jobs of a step end with it, as they do when a run ends in order."""
    jobs = db.query(Task).filter(Task.parent_task_id == task.id, Task.status.in_(AT_WORK))
    for job in jobs.all():
        if is_job(db, job):
            close_task(db, job, owner_of(db, job.id, RUNS), TaskStatus.FAILED, NOBODY_WAITS)


def _end_requests(db: Session, task_id: str) -> None:
    """Requests to free models that nobody sends any more counted as running for good."""
    db.query(WorkerRun).filter(
        WorkerRun.task_id == task_id, WorkerRun.execution_status.in_(("queued", "running"))
    ).update(
        {WorkerRun.execution_status: "cancelled", WorkerRun.completed_at: datetime.now(UTC)},
        synchronize_session=False,
    )


def was_cut_off(
    db: Session, task: Task, session_id: str | None, *, but_not_by_api: bool = False
) -> bool:
    """Whether a run was stopped in the middle, and none has finished since.

    One in between that failed, such as at a limit, has not cleared up what it found. With
    ``but_not_by_api`` runs of API models do not count.
    """
    before = (
        db.query(SessionRow.status, Provider.provider_type)
        .join(ProviderTurn, ProviderTurn.session_id == SessionRow.id)
        .outerjoin(Provider, SessionRow.provider_id == Provider.id)
        .filter(SessionRow.task_id == task.id, SessionRow.id != session_id)
        .order_by(ProviderTurn.started_at.desc())
    )
    found = (s for s, agent in before if not (but_not_by_api and ":" in (agent or "")))
    return "interrupted" in takewhile(lambda status: status != "completed", found)
