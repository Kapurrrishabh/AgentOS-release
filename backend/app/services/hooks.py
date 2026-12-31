"""Commands of the person that AgentOS runs at fixed moments of the work, for one project.

They are kept in the app data of the project. Nothing in the project's own folder can add one: it
could come from a stranger, and agents write there. Each command is confirmed at the terminal when
it is added, and again when the file behind it has changed.

A hook gets facts as JSON on its standard input: names and numbers, no contents of files and no
keys. It runs without a shell, in a process group and a clean environment of its own, in the copy
of the project where the step works, and only for a limited time. macOS keeps it in that copy and
off the internet, because a hook such as ``npm test`` runs what an agent has written. One that has
to do more, such as sending a message, gets the rights of the person only if they say so.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any, Literal, NamedTuple
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.models import AuditLog, Project, Task, Workspace
from app.here import as_said_here
from app.observability.logger import log_event
from app.paths import resolve_app_paths
from app.security.display import visible
from app.security.env_policy import EnvProfile, SubprocessEnvSanitizer
from app.security.linux_fence import CannotFenceError, nothing_planted
from app.security.private_json import ControlError, ProjectList, UnreadableError
from app.security.redaction import SecretRedactor
from app.security.sandbox import NoSandboxHereError, has_sandbox, sandboxed, with_own_home
from app.security.typed_secrets import without_typed_secrets

FILENAME = "hooks.json"
Moment = Literal["before_change", "after_change", "before_merge", "after_merge", "step_failed"]
MOMENTS: dict[str, str] = {
    "before_change": "before an agent begins to change files",
    "after_change": "after an agent has changed files, before you see the change",
    "before_merge": "before a change is merged",
    "after_merge": "after a change was merged",
    "step_failed": "when a step has failed",
}
MAY_REFUSE = frozenset({"before_change", "before_merge"})
REFUSES = 2  # The exit code.
USUAL_SECONDS, MAX_SECONDS = 60, 600
MAX_HOOKS = 20
MAX_OUTPUT = 64_000  # Bytes of each stream. The rest is read and thrown away.
GRACE = 2.0  # Seconds between the polite end and the hard one.
# Their first word that is no option names a file, and that file is what really runs.
_RUNS_A_FILE = re.compile(
    r"(?:python|pypy)[0-9.]*|(?:ba|z|da|k|c|tc|fi)?sh|(?:lua|tclsh)[0-9.]*|"
    r"node|ruby|perl|php|osascript|Rscript"
)
_HOLDS_THE_PROGRAM = frozenset({"-c", "-e", "-m", "--eval"})  # No file follows then.
_LOADS_MORE = re.compile(r"-r.*|--(?:require|import|loader|experimental-loader)(?:=.*)?")
# What they start would not be looked at when it changes.
_STARTS_ANOTHER = frozenset({"caffeinate", "env", "nice", "nohup", "sudo", "time", "xargs"})
Say = Callable[[str], None]
Ask = Callable[[str], bool]


class HookError(ControlError):
    pass


class HookRefusedError(RuntimeError):
    """The person's own hook does not want this change or merge."""


class Hook(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(default_factory=lambda: uuid4().hex[:8])
    moment: Moment
    command: list[str] = Field(min_length=1, max_length=60)
    # Each file that is started, with the checksum of what the person has agreed to.
    files: dict[str, str] = Field(min_length=1)
    seconds: int = Field(default=USUAL_SECONDS, ge=1, le=MAX_SECONDS)
    # With the rights of the person, outside of the sandbox. Hooks from before there was a choice
    # were agreed to like that, so for them it stays as it is.
    own_rights: bool = True
    added_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @model_validator(mode="after")
    def _program_is_known(self) -> Hook:
        if self.command[0] not in self.files:
            raise ValueError("the program of this hook was never confirmed")
        return self

    def shown(self) -> str:
        return visible(shlex.join(self.command)).replace("\n", " ")


class Ran(NamedTuple):
    code: int | None  # ``None`` if it was stopped or could not start.
    said: str
    problem: str = ""


# -- adding one ----------------------------------------------------------------------------------


def _checksum(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _of_an_agent(path: str) -> bool:
    """Whether it lies in the app data, where the copies are in which agents work."""
    return Path(path).resolve().is_relative_to(resolve_app_paths().root_dir)


def _full_path(word: str, here: Path) -> str:
    return os.path.normpath(here / os.path.expanduser(word))


def new_hook(
    moment: str,
    command: Sequence[str],
    here: Path,
    *,
    seconds: int = USUAL_SECONDS,
    own_rights: bool = False,
) -> Hook:
    """Look up what a command starts, and write it down so that it means the same everywhere."""
    chosen = moment.strip().lower().replace("-", "_")
    if chosen not in MOMENTS:
        raise HookError(f"There is no moment '{moment}'. Choose from: {', '.join(MOMENTS)}.")
    if not command:
        raise HookError(f"Say which command: agentos hooks add {chosen} -- <command>")
    if not 1 <= seconds <= MAX_SECONDS:
        raise HookError(f"A hook may take 1 to {MAX_SECONDS} seconds.")
    if any("\x00" in word for word in command):
        raise HookError("This command holds a character that no command can have.")
    if without_typed_secrets(shlex.join(command))[1]:
        raise HookError(
            as_said_here(
                "This command holds a key or password. Let the program read it from your Keychain."
            )
        )
    word, *rest = command
    program = _full_path(word, here) if "/" in word else shutil.which(word)
    if program is None or not Path(program).is_file() or not os.access(program, os.X_OK):
        raise HookError(f"There is no program '{word}' that could be started.")
    program = os.path.abspath(program)
    if Path(program).name in _STARTS_ANOTHER:
        raise HookError(f"Name the program itself, without {Path(program).name} in front of it.")
    words, files = [program], [program]
    script_follows = _RUNS_A_FILE.fullmatch(Path(program).name) is not None
    for item in rest:
        if script_follows and _LOADS_MORE.fullmatch(item):
            raise HookError(f"{item} loads another file, which AgentOS would not look at. Leave it "
                            "out, and load that file in the script itself.")  # fmt: skip
        if script_follows and item in _HOLDS_THE_PROGRAM:
            script_follows = False
            if item == "-c" and Path(program).name.startswith(("python", "pypy")):
                words.append("-I")  # Else "import json" takes a json.py that lies in the copy.
        elif script_follows and not item.startswith("-"):
            script_follows, name = False, item
            item = _full_path(name, here)
            if not Path(item).is_file():
                raise HookError(f"There is no file '{name}' that could be run.")
            files.append(item)
        elif item.startswith(("/", "~")) and Path(_full_path(item, here)).is_file():
            item = _full_path(item, here)
            files.append(item)
        words.append(item)
    if theirs := next(filter(_of_an_agent, files), None):
        raise HookError(f"{theirs} lies where agents work. Keep the program somewhere else.")
    return Hook(
        moment=chosen,  # type: ignore[arg-type]
        command=words,
        files={path: _checksum(path) for path in files},
        seconds=seconds,
        own_rights=own_rights,
    )


def question_about(hook: Hook) -> str:
    refuses = (
        f"\nIt can refuse that with exit code {REFUSES}"
        + ("." if hook.own_rights else ", and any other error in the sandbox counts as a no.")
        if hook.moment in MAY_REFUSE
        else ""
    )
    return (
        f"AgentOS runs this {MOMENTS[hook.moment]} in this project:\n"
        f"  | {hook.shown()}{refuses}\n"
        f"It runs each time without another question, for up to {hook.seconds} seconds, in the "
        "copy of the project where agents work. A program that runs what stands there, such as "
        "make, npm or python -m, runs what an agent has written.\n"
        + (
            as_said_here(
                "It has YOUR OWN RIGHTS on this Mac: all your files, your keys and the internet.\n"
            )
            if hook.own_rights
            else as_said_here(
                "macOS keeps it in that copy: no other files, no internet, only servers on this "
                "Mac. If it needs more, add "
                "it with --own-rights.\n"
            )
        )
        +        "Add it?"
    )


# -- the hooks of one project --------------------------------------------------------------------


class ProjectHooks:
    def __init__(self, db: Session, project_id: str) -> None:
        self.db = db
        self.project_id = project_id
        self._kept = ProjectList(project_id, FILENAME, "hooks", Hook, "The hooks")

    def all(self) -> list[Hook]:
        """Raises ``UnreadableError`` if nobody can read them."""
        return self._kept.read()

    def at(self, moment: str) -> list[Hook]:
        return [hook for hook in self.all() if hook.moment == moment]

    def _note(self, action: str, hook: Hook) -> None:
        self.db.add(
            AuditLog(
                actor_type="user", actor_id=None, action=action, resource_type="hook",
                resource_id=hook.id, result=hook.moment,
                metadata_json={"project_id": self.project_id, "command": hook.shown()},
            )
        )  # fmt: skip
        self.db.commit()

    def add(self, hook: Hook) -> None:
        """Keep a hook. Whoever calls this has asked the person."""

        def with_it(hooks: list[Hook]) -> list[Hook]:
            if len(hooks) >= MAX_HOOKS:
                raise HookError(f"A project can have {MAX_HOOKS} hooks. Remove one first.")
            return [*hooks, hook]

        self._kept.change(with_it, note=lambda: self._note("hook_added", hook))

    def one(self, identifier: str) -> Hook:
        found = next((hook for hook in self.all() if hook.id == identifier), None)
        if found is None:
            raise HookError(f"There is no hook '{identifier}'. See agentos hooks list")
        return found

    def remove(self, identifier: str) -> Hook:
        hook = self.one(identifier)
        self._kept.change(
            lambda hooks: [item for item in hooks if item.id != identifier],
            note=lambda: self._note("hook_removed", hook),
        )
        return hook

    def confirm(self, now: Hook) -> None:
        """The person has agreed to ``now``, which ``as_it_is`` made before they were asked."""

        def with_it(hooks: list[Hook]) -> list[Hook]:
            if all(item.id != now.id for item in hooks):
                raise HookError("Another window has just removed this hook.")
            return [now if item.id == now.id else item for item in hooks]

        self._kept.change(with_it, note=lambda: self._note("hook_confirmed", now))


def as_it_is(hook: Hook) -> Hook:
    """The hook with the files that lie there now. Made before a question and not after it: a
    file that changes while the person looks at it is not what they have agreed to.
    """
    try:
        files = {path: _checksum(path) for path in hook.files}
    except OSError as exc:
        raise HookError(
            "A file behind this hook is gone. Put it back, or remove the hook: "
            f"agentos hooks remove {hook.id}"
        ) from exc
    return hook.model_copy(update={"files": files})


def changed_files(hook: Hook) -> list[str]:
    """The files behind a hook that are not what the person has agreed to."""

    def same(path: str, checksum: str) -> bool:
        try:
            return _checksum(path) == checksum
        except OSError:
            return False

    return [path for path, checksum in hook.files.items() if not same(path, checksum)]


# -- running them --------------------------------------------------------------------------------


def _keep(stream: IO[bytes], kept: bytearray) -> None:
    with suppress(OSError, ValueError):
        while chunk := stream.read(8192):
            kept += chunk[: max(0, MAX_OUTPUT - len(kept))]


def _end_group(process: subprocess.Popen[bytes]) -> None:
    """End the program and all that it has started."""
    for number in (signal.SIGTERM, signal.SIGKILL):
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(process.pid, number)
        with suppress(subprocess.TimeoutExpired):
            process.wait(GRACE)


def run_command(
    command: Sequence[str],
    *,
    folder: Path,
    facts: Mapping[str, Any],
    seconds: float,
    own_rights: bool = False,
    files: Sequence[str] = (),
) -> Ran:
    """Run one command to its end, or stop it with everything that belongs to it."""
    argv, env = list(command), SubprocessEnvSanitizer().sanitize(EnvProfile.VERIFICATION)
    if not os.access(argv[0], os.X_OK):
        return Ran(None, "", "it could not be started (its program is gone)")
    if own_rights:
        return _run(argv, env, folder=folder, facts=facts, seconds=seconds)
    if not has_sandbox():
        return Ran(None, "", as_said_here(
            "macOS offers no sandbox for it, and it may not run without one"
        ))
    with tempfile.TemporaryDirectory(prefix="a-") as scratch:
        env = with_own_home(env, Path(scratch))
        try:
            argv = sandboxed(
                argv, [folder, Path(scratch)], check=True, readable=[Path(name) for name in files]
            )
        except NoSandboxHereError as exc:
            return Ran(None, "", str(exc))
        try:
            with nothing_planted([folder], check=True):
                ran = _run(argv, env, folder=folder, facts=facts, seconds=seconds)
        except CannotFenceError as exc:
            # Whatever it left there would be obeyed later, so the work does not go on with it.
            raise HookRefusedError(
                f"Your hook left something in the copy that AgentOS could not take away: {exc}"
            ) from exc
    if ran.code not in {0, REFUSES} and not ran.problem:
        more = "It ran in the sandbox, only with the copy. If it needs more: --own-rights"
        return ran._replace(said=f"{ran.said} ({more})".strip())
    return ran


def _run(
    argv: list[str], env: dict[str, str], *, folder: Path, facts: Mapping[str, Any], seconds: float
) -> Ran:
    # A file and no pipe: a program that never reads it cannot hold AgentOS up.
    with tempfile.TemporaryFile() as given:
        given.write(json.dumps(facts).encode())  # In ASCII: Git knows names that are no text.
        given.seek(0)
        try:
            process = subprocess.Popen(  # noqa: S603 - confirmed by the person, and no shell
                argv,
                cwd=folder,
                env=env,
                stdin=given,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except (OSError, ValueError) as exc:
            return Ran(None, "", f"it could not be started ({type(exc).__name__})")
    assert process.stdout is not None and process.stderr is not None
    out, err = bytearray(), bytearray()
    readers = [
        threading.Thread(target=_keep, args=pair, daemon=True)
        for pair in ((process.stdout, out), (process.stderr, err))
    ]
    for reader in readers:
        reader.start()
    problem = ""
    try:
        code: int | None = process.wait(seconds)
    except subprocess.TimeoutExpired:
        code, problem = None, f"it took longer than {seconds:g} seconds and was stopped"
    finally:
        _end_group(process)  # Also after Ctrl+C, and what it has left behind.
        for reader, stream in zip(readers, (process.stdout, process.stderr), strict=True):
            reader.join(GRACE)
            if not reader.is_alive():
                stream.close()
    return Ran(code, _first_words(bytes(err)) or _first_words(bytes(out)), problem)


def _first_words(output: bytes) -> str:
    """What a program said, as one short line that can do nothing to the terminal."""
    text = SecretRedactor().redact_text(output.decode("utf-8", "replace"))
    line = " ".join(visible(text).split())
    return line if len(line) <= 400 else f"{line[:400]} ..."


def is_wanted(db: Session, project: Project, moment: Moment) -> bool:
    """Whether there is anything to run, or something to say because nobody can read it."""
    try:
        return bool(ProjectHooks(db, project.id).at(moment))
    except UnreadableError:
        return True


def run_hooks(
    db: Session,
    project: Project,
    moment: Moment,
    *,
    folder: str | Path,
    facts: Mapping[str, Any],
    say: Say,
    ask: Ask | None = None,
) -> bool:
    """Run what the person has set for this moment, one after the other. Returns whether any ran.

    Raises ``HookRefusedError`` if one does not want it, and also if a hook that could refuse
    cannot be asked because its file has changed: a guard that is not there has not said yes.
    Any other problem is told, and the work goes on.
    """
    may_refuse, hooks = moment in MAY_REFUSE, ProjectHooks(db, project.id)
    try:
        wanted = hooks.at(moment)
    except UnreadableError as exc:
        if may_refuse:
            raise HookRefusedError(str(exc)) from exc
        say(f"No hook has run. {exc}")
        return False
    any_ran = False
    for hook in wanted:
        if changed := changed_files(hook):
            if (hook_now := _agreed_again(hooks, hook, changed, ask)) is None:
                about = (
                    f"The file behind your hook has changed: {visible(changed[0])}. Look at it, "
                    f"then type: agentos hooks confirm {hook.id}"
                )
                if may_refuse:
                    raise HookRefusedError(about)
                say(f"{about}. Until then it does not run.")
                continue
            hook = hook_now
        if not Path(folder).is_dir():
            if may_refuse:
                raise HookRefusedError(
                    f"The copy of the project is gone, so your hook cannot look: {hook.shown()}"
                )
            say(f"Your hook did not run, because the copy of the project is gone: {hook.shown()}")
            continue
        db.commit()  # It can take a while, and other windows want to save something.
        given = {"moment": moment, "project": {"name": project.name, "folder": project.root_path}}
        ran = run_command(
            hook.command,
            folder=Path(folder),
            facts=SecretRedactor().redact_mapping({**given, "copy": str(folder), **facts}),
            seconds=hook.seconds,
            own_rights=hook.own_rights,
            files=list(hook.files),
        )
        any_ran = True
        log_event(
            "hook_ran", component="hooks",
            fields={"hook": hook.id, "moment": moment, "code": ran.code, "problem": ran.problem},
        )  # fmt: skip
        if ran.code == REFUSES and may_refuse:
            raise HookRefusedError(
                f"Your hook does not want it: {ran.said or 'it gave no reason'} ({hook.shown()})"
            )
        if may_refuse and (ran.code is None or (ran.code != 0 and not hook.own_rights)):
            # A guard that could not look has not said yes. In the sandbox any failure can be that.
            why = ran.problem or f"it ended with code {ran.code}"
            raise HookRefusedError(
                f"Your hook could not say yes or no: {why}. {ran.said} ({hook.shown()}). Repair "
                f"it, or remove it: agentos hooks remove {hook.id}"
            )
        if ran.code != 0:
            why = ran.problem or f"it ended with code {ran.code}"
            said = f" It says: {ran.said}" if ran.said else ""
            say(f"Your hook {hook.shown()} failed: {why}.{said} The work goes on.")
    return any_ran


def _agreed_again(
    hooks: ProjectHooks, hook: Hook, changed: list[str], ask: Ask | None
) -> Hook | None:
    if ask is None:
        return None
    try:
        now = as_it_is(hook)
    except HookError:
        return None
    question = (
        f"The file behind your hook has changed since you allowed it: {visible(changed[0])}\n"
        f"It runs {MOMENTS[hook.moment]}, "
        f"{'with YOUR OWN RIGHTS' if hook.own_rights else 'in the sandbox'}:\n"
        f"  | {hook.shown()}\n"
        "Look at the file first if you did not change it yourself. Run it as it is now?"
    )
    if not ask(question):
        return None
    try:
        hooks.confirm(now)
    except (ControlError, UnreadableError, OSError, SQLAlchemyError):
        hooks.db.rollback()
        return None
    return None if changed_files(now) else now


def run_in_step(
    db: Session,
    project: Project,
    task: Task,
    workspace: Workspace,
    moment: Moment,
    *,
    say: Say,
    ask: Ask,
    in_terminal: Callable[[Callable[[], Any]], Any],
    **facts: Any,
) -> bool:
    """The hooks of a moment during a step, with the terminal free. Returns whether any began."""
    if not is_wanted(db, project, moment):
        return False
    try:
        in_terminal(
            lambda: run_hooks(
                db, project, moment, folder=workspace.worktree_path, say=say, ask=ask,
                facts={"step": about_step(task), **facts},
            )
        )  # fmt: skip
    except KeyboardInterrupt:
        if moment in MAY_REFUSE:
            raise  # Nothing has begun yet, so this stops the step.
        from app.tui.stopping import go_on

        go_on()
        say("Your hook was stopped. The work of the step is kept.")
    return True


def about_step(task: Task) -> dict[str, str]:
    """Which step it is. Its description is left out: it can repeat what stands in a file."""
    name = re.sub(r"^\[[^\]]+\]\s*", "", task.name)
    return {"id": task.id, "name": name, "role": task.role_required or ""}


def step_failed(db: Session, task: Task, reason: str | None, say: Say) -> None:
    """The hooks for a step that nobody could finish."""
    project = db.get(Project, task.project_id)
    workspace = db.query(Workspace).filter_by(task_id=task.id).first()
    if project is None or workspace is None:
        return
    try:
        run_hooks(
            db, project, "step_failed", folder=workspace.worktree_path, say=say,
            facts={"step": about_step(task), "reason": reason or "unknown"},
        )  # fmt: skip
    except KeyboardInterrupt:
        say("Your hook was stopped.")
    except HookRefusedError as exc:
        say(str(exc))
