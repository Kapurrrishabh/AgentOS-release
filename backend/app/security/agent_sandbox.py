"""Where a coding agent runs that can use tools: macOS itself holds the whole program back.

The agents have sandboxes of their own, but only around the commands that they start. Their file
tools and the program itself had all rights of the person. In here everything is forbidden that is
not named: it reads macOS, its own program, its own settings and the copy it works in. It writes in
that copy, in its own records and in a folder for temporary files. It reaches one port of this Mac,
where AgentOS lets through the addresses of its vendor. See ``docs/ARCHITECTURE.md``.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.here import MAC, as_said_here
from app.security import linux_fence
from app.security.egress import Door, Passed
from app.security.file_policy import (
    TOOL_SETTINGS,
    behind_links,
    sets_up_tools,
)
from app.security.sandbox import (
    SANDBOX,
    NoSandboxHereError,
    anywhere_in,
    as_pattern,
    closed_ports,
    has_sandbox,
    interpreter_of,
    needed_by,
    quoted,
    reachable_path,
)

# What macOS and the tools of developers are made of. No place here holds anything of a person.
_SYSTEM = (
    "/System", "/usr", "/bin", "/sbin", "/opt", "/Library/Apple", "/Library/Developer",
    "/Library/Frameworks", "/Library/Fonts", "/Library/ColorSync", "/Library/Preferences",
    "/Library/Keychains", "/Applications/Xcode.app/Contents", "/private/etc",
    "/private/var/db/dyld", "/private/var/db/timezone", "/private/var/db/mds",
    "/private/var/select",
)  # fmt: skip
# Servers that a person often has on their Mac, mostly without a password: databases, notebooks and
# what they are developing. No agent has any business with them. Tests may need them.
_OF_THE_PERSON = (1433, 3000, 3306, 4200, 5000, 5173, 5432, 5601, 5984, 6333, 6379, 7474, 8000,
                  8080, 8081, 8443, 8888, 9000, 9090, 9092, 9200, 11211, 15672, 27017)  # fmt: skip
_NAME = "agentos-agent-"
_FORGOTTEN = 86_400  # Seconds after which the folder of a run that was killed is taken away.


class AgentHome(BaseModel):
    """What one agent needs besides the copy that it works in, below the home folder.

    It writes only its records. All else there it can only read: programs, plugins and settings that
    it obeys the next time, when it is perhaps started without AgentOS and without a sandbox.
    """

    model_config = ConfigDict(frozen=True)

    reads: tuple[str, ...] = ()
    folders: tuple[str, ...] = ()  # Written, with all that is in them.
    files: tuple[str, ...] = ()  # Written, with their locks and their temporary versions.
    # Its sign-in lies in the Keychain. Access to that cannot be limited to one entry.
    keychain: bool = False
    # It asks for its sign-in with the program ``security`` of macOS.
    asks_security: bool = False
    # It consists of two programs that talk over a port of this Mac, a new one each time. So every
    # port of this Mac is open for it, except for a few that are named.
    talks_to_itself: bool = False
    # The addresses of its vendor. A dot in front means: and everything below it.
    hosts: tuple[str, ...] = Field(default=())


HOMES: dict[str, AgentHome] = {
    "copilot": AgentHome(
        reads=(".copilot", "Library/Caches/copilot"),
        folders=(
            ".copilot/chats", ".copilot/logs", ".copilot/session-state",
            ".copilot/sidebar-sessions-state",
        ),
        files=(
            ".copilot/command-history-state.json", ".copilot/open-sessions-state.json",
            ".copilot/session-store.db", "Library/Caches/copilot/copilot-user-cache.json",
            "Library/Caches/copilot/exp-cache.json",
            "Library/Caches/copilot/memory-enablement-cache-config.json",
        ),
        keychain=True,
        # Not github.com itself: whoever has a key for a project there could send files to it. The
        # second one takes files too, from whoever brings a key, but nothing works without it.
        hosts=(".githubcopilot.com", "api.github.com"),
    ),
    "antigravity": AgentHome(
        reads=(".gemini/config", ".gemini/antigravity-cli"),
        folders=tuple(f".gemini/antigravity-cli/{name}" for name in (
            "annotations", "brain", "cache", "conversations", "crashes", "daemon", "implicit",
            "log", "mcp", "media_cas")),
        files=tuple(f".gemini/antigravity-cli/{name}" for name in (
            "cli.log", "conversation_summaries.db", "jetski_state.pbtxt", "last_check.timestamp")),
        keychain=True,
        asks_security=True,
        talks_to_itself=True,
        # Not all of googleapis.com: anybody can keep files there, and take in some from others.
        hosts=("cloudcode-pa.googleapis.com", "daily-cloudcode-pa.googleapis.com",
               "oauth2.googleapis.com", "accounts.google.com"),
    ),
}  # fmt: skip


class NoSandboxError(NoSandboxHereError):
    """The agent does not start then. It never falls back to running without one."""


def agent_profile(
    agent: str,
    program: Path,
    copy: Path,
    temp: Path,
    *,
    port: int | None,
    may_write: bool = True,
    named: Sequence[str] = (),
    path: str = "",
    home: Path | None = None,
) -> str:
    """The rules for ``agent`` that works in ``copy``. ``port`` is the filter for addresses.

    ``named``: the files that the person released. Later rules count more than earlier ones.
    """
    needs, home = HOMES[agent], home or Path.home()
    system = " ".join(f'(subpath "{place}")' for place in _SYSTEM)
    reads, writes = _own_places(needs, program.resolve(), home)
    looks = " ".join(f"(subpath {quoted(place)})" for place in reads)
    own = " ".join(
        [f"(subpath {quoted(place)})" for place in writes]
        + [_with_its_locks(home / name) for name in needs.files]
    )
    started = " ".join(f"(literal {quoted(p)}) (literal {quoted(p.resolve())})"
                       for p in (program, interpreter_of(program, path)) if p)  # fmt: skip
    written = f"(subpath {quoted(copy)})" if may_write else ""  # A review changes nothing.
    ways = f'(allow network-outbound (remote ip "localhost:{port}"))' if port else ""
    if needs.talks_to_itself:
        shut = sorted({*closed_ports(), *_OF_THE_PERSON})
        closed = " ".join(f'(remote ip "localhost:{number}")' for number in shut)
        ways = (
            '(allow network-bind network-inbound (local ip "localhost:*"))'
            f'(allow network-outbound (remote ip "localhost:*"))(deny network-outbound {closed})'
        )
    # A key of AgentOS in the Keychain opens without a question for the program that saved it. That
    # is this very Python, so no agent that reaches the Keychain may start or copy it.
    this = " ".join(_this_python()) if needs.keychain else ""
    keys = (
        '(allow mach-lookup (global-name "com.apple.SecurityServer")'
        ' (global-name "com.apple.securityd") (global-name "com.apple.securityd.xpc"))'
        f"(allow file-read* (subpath {quoted(home / 'Library/Keychains')}))"
        + (f"(deny process-exec* file-read-data file-map-executable {this})" if this else "")
        if needs.keychain
        else ""
    )
    never = ["/usr/bin/osascript", "/usr/bin/open", "/bin/launchctl", "/usr/local/bin/docker",
             "/opt/homebrew/bin/docker"]  # fmt: skip
    if not needs.asks_security:
        never.append("/usr/bin/security")
    # Also not in its other folders: from there one could be moved into the copy with a folder
    # around it, and macOS sees only the outer name of what is moved.
    steers = " ".join(
        [anywhere_in(place, name) for place in (copy, temp, *writes) for name in TOOL_SETTINGS]
        + [f"(subpath {quoted(place)})" for place in behind_links(copy)]
    )
    wanted = _wanted(copy, named) if may_write else ""
    return (
        '(version 1)(deny default)(import "system.sb")'
        # Services that work outside of this sandbox.
        '(deny mach-lookup (xpc-service-name-prefix ""))'
        "(allow process-fork)(allow signal (target same-sandbox))(allow sysctl-read)"
        '(deny sysctl-read (sysctl-name-prefix "kern.procargs"))'
        "(deny process-info*)(allow process-info* (target same-sandbox))"
        "(allow ipc-posix-sem)(allow ipc-posix-shm)(allow pseudo-tty)"
        # Names and sizes of files, not what is in them. Without it no path can be followed.
        "(allow file-read-metadata)"
        f"(allow process-exec* file-read* file-map-executable {system} {started}"
        f" (subpath {quoted(program.resolve().parent)}))"
        '(deny file-read* (subpath "/System/Volumes/Data") (subpath "/opt/homebrew/var")'
        ' (subpath "/usr/local/var") (subpath "/opt/homebrew/etc") (subpath "/usr/local/etc"))'
        f"(allow process-exec* file-read* file-map-executable (subpath {quoted(copy)})"
        f" (subpath {quoted(temp)}) {looks} {own})"
        '(allow file-read* (literal "/") (literal "/dev/null") (literal "/dev/zero")'
        ' (literal "/dev/random") (literal "/dev/urandom") (subpath "/dev/fd")'
        ' (literal "/dev/tty") (literal "/dev/ptmx") (regex #"^/dev/ttys[0-9]+$"))'
        f"(allow file-write* {written} (subpath {quoted(temp)}) {own}"
        ' (literal "/dev/null") (literal "/dev/tty") (literal "/dev/ptmx")'
        ' (regex #"^/dev/ttys[0-9]+$"))'
        "(allow file-ioctl)"
        f"{keys}(deny network*){ways}"
        "(deny appleevent-send)(deny lsopen)(deny job-creation)(deny file-link)"
        f"(deny process-exec {' '.join(f'(literal "{name}")' for name in never)})"
        f"(deny file-write* {steers})"
        + (f"(allow file-write* {wanted})" if wanted else "")
        # Whatever was named: Git outside of the sandbox does what stands in there.
        + f"(deny file-write* {anywhere_in(copy, '.git')} {anywhere_in(copy, '.gitmodules')})"
    )


def _named_settings(copy: Path, named: Sequence[str]) -> list[str]:
    """The settings files and folders that the person named, as a place in the copy.

    Only what stands before the first ``*`` is a name. ``**/AGENTS.md`` begins with none, and must
    not open the whole copy.
    """
    found = []
    for item in named:
        name, half = item.split("*")[0], False
        if "*" in item and not name.endswith("/"):  # ``.github/work*``: the folder is the name.
            name, half = name.rpartition("/")[0], True
        name = name.rstrip("/")
        if not name or name.startswith(("/", "~")) or ".." in Path(name).parts:
            continue
        if not sets_up_tools(name) and (half or name.casefold() != ".github"):
            continue
        # A project can bring ``.vscode`` as a link to a folder of the person. The rule would then
        # open that folder, because rules hold for the place behind a link.
        if (place := copy.resolve() / name).resolve() != place:
            continue
        found.append(name)
    return found


def _wanted(copy: Path, named: Sequence[str]) -> str:
    """The rules for them, and for the folders above them, which may be made."""
    rules = []
    for name in _named_settings(copy, named):
        rules.append(f"(subpath {quoted(copy / name)})")
        rules += [f"(literal {quoted(copy / up)})" for up in Path(name).parents if up.name]
    return " ".join(dict.fromkeys(rules))


class ClosedRoom:
    """One run of one agent in its sandbox: a folder for temporary files and a door to its vendor.

    Whoever cannot get one does not start the agent. There is no way without it, and no switch.
    """

    def __init__(
        self, agent: str, copy: Path | None, *, may_write: bool, named: Sequence[str] = ()
    ) -> None:
        if not has_sandbox():
            raise NoSandboxError(as_said_here(
                f"macOS offers no sandbox here, so {agent} is not started."
            ))
        if agent not in HOMES:
            raise NoSandboxError(f"There are no rules for {agent}, so it is not started.")
        self.agent, self.may_write, self.named = agent, may_write, tuple(named)
        self.door = Door(hosts_for(agent))
        _take_away_old()
        self._temp = Path(tempfile.mkdtemp(prefix=f"{_NAME}{os.getpid()}-")).resolve()
        # Nothing to work on, for example when only its sign-in is looked up.
        self.copy = copy.resolve() if copy is not None else self._temp
        self._planted: linux_fence.Planted | None = None

    def open(self, argv: list[str], env: Mapping[str, str]) -> tuple[list[str], dict[str, str]]:
        """The command and the environment with which the agent starts."""
        tools = self._temp / "bin"
        tools.mkdir(exist_ok=True)
        path = reachable_path(env.get("PATH", ""))
        if (git := _real_git()) is not None:
            (tools / "git").symlink_to(git)
        self.door.__enter__()
        own = {
            **env, **self.door.env(), "TMPDIR": str(self._temp),
            # The settings of the person for Git can hold keys, and cannot be read in here.
            "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1",
            "PATH": f"{tools}:{path}",
        }  # fmt: skip
        if not MAC:
            return self._on_linux(argv, path), own
        profile = agent_profile(
            self.agent, Path(argv[0]), self.copy, self._temp, port=self.door.port,
            may_write=self.may_write, named=self.named, path=path,
        )  # fmt: skip
        return [SANDBOX, "-p", profile, *argv], own

    def _on_linux(self, argv: list[str], path: str) -> list[str]:
        """The same limits there, see ``linux_fence.py``. Its network holds nothing but the door."""
        program, home = Path(argv[0]), Path.home()
        reads, writes = _own_places(HOMES[self.agent], program.resolve(), home)
        reads = [*reads, program, program.resolve().parent]
        if (runs := interpreter_of(program, path)) is not None:
            reads += needed_by(runs)
        writes = [self._temp, *writes, *(home / name for name in HOMES[self.agent].files)]
        kept: list[Path] = []
        if self.may_write:
            writes.append(self.copy)

            named = [name for name in _named_settings(self.copy, self.named) if not _of_git(name)]
            try:
                kept = linux_fence.kept_as_it_is(self.copy, check=True, named=named)
            except linux_fence.CannotFenceError as exc:
                raise NoSandboxError(str(exc)) from exc
            self._planted = linux_fence.Planted([self.copy], check=True, named=named)
        else:
            reads.append(self.copy)
        try:
            return linux_fence.fenced(argv, reads=reads, writes=writes, keeps=kept)
        except linux_fence.CannotFenceError as exc:
            raise NoSandboxError(str(exc)) from exc

    def close(self) -> list[Passed]:
        """End it, and say which addresses were tried."""
        self.door.__exit__()
        if self._planted is not None:
            self._planted.take_away()
        shutil.rmtree(self._temp, ignore_errors=True)
        return self.door.seen


def _of_git(name: str) -> bool:
    """Whatever was named: Git outside of the sandbox does what stands in there."""
    return not {".git", ".gitmodules"}.isdisjoint(part.casefold() for part in Path(name).parts)


def hosts_for(agent: str) -> tuple[str, ...]:
    """The addresses of its vendor. A company can have a GitHub of its own; the person names it."""
    hosts = HOMES[agent].hosts
    if agent == "copilot":
        for own in (os.environ.get("COPILOT_GH_HOST"), os.environ.get("GH_HOST")):
            name = (own or "").strip().casefold()
            if name.endswith(".ghe.com") and re.fullmatch(r"[a-z0-9-]+\.ghe\.com", name):
                hosts += (name, f".{name}")
    return hosts


def _take_away_old() -> None:
    """The folders of runs that were killed: old, and of a window that is gone."""
    with suppress(OSError):
        for old in Path(tempfile.gettempdir()).glob(f"{_NAME}*"):
            with suppress(OSError, ValueError):
                window = int(old.name.removeprefix(_NAME).partition("-")[0])
                if time.time() - old.lstat().st_mtime > _FORGOTTEN and not _is_there(window):
                    shutil.rmtree(old, ignore_errors=True)


def _is_there(process: int) -> bool:
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _real_git() -> Path | None:
    """``/usr/bin/git`` only looks it up, and wants to write that down where it may not."""
    places = ("/Library/Developer/CommandLineTools", "/Applications/Xcode.app/Contents/Developer")
    return next((p for place in places if (p := Path(place, "usr/bin/git")).is_file()), None)


# Not the one of Apple, which nobody installs AgentOS with.
_OTHER_PYTHONS = '(regex #"^/(opt|usr/local|Library/Frameworks)/.*Python[.]app/Contents/MacOS/")'


def _this_python() -> list[str]:
    """The files that are this Python for the Keychain, as rules."""
    real = Path(getattr(sys, "_base_executable", None) or sys.executable).resolve()
    # A Python for macOS starts a second program in its own folder, and that one saves the keys.
    # Also of other versions: before an update of Python, AgentOS ran with one of them.
    return [f"(literal {quoted(real)})", f"(literal {quoted(Path(sys.base_prefix) / 'Python')})",
            _OTHER_PYTHONS]  # fmt: skip


def _with_its_locks(file: Path) -> str:
    """This file, and names that only add something to it: ``x.db-wal``, ``x.json.lock``."""
    place = as_pattern(str(file.parent.resolve()))
    return f'(regex #"^{place}/{as_pattern(file.name)}([.-][^/]*)?$")'


def _own_places(needs: AgentHome, _program: Path, home: Path) -> tuple[list[Path], list[Path]]:
    """What it only reads, and what it also writes. Tests give their stand-ins more here."""
    return [home / name for name in needs.reads], [home / name for name in needs.folders]
