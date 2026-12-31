"""Run a program that agents wrote where it can do no harm: the system itself holds it back.

Everything is forbidden that is not named here. A program reads macOS, its own Python and the
folders it is given. It writes only in those folders, reaches no network and no other app, and
cannot make links to files elsewhere. This is the sandbox that macOS uses for its own services. It
is a second wall. The first one stays: nothing runs without a yes of the person.

On Linux the same limits are made in another way, see ``linux_fence.py``.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path, PurePosixPath

from app.here import MAC, as_said_here
from app.security import linux_fence
from app.security.env_policy import EnvProfile, SubprocessEnvSanitizer
from app.security.file_policy import TOOL_SETTINGS, behind_links

SANDBOX = "/usr/bin/sandbox-exec"
_PROBE = (
    "import importlib,json,sys\n"
    "ok=[]\n"
    "for name in sys.argv[1:]:\n"
    "    try:\n"
    "        importlib.import_module(name)\n"
    "        ok.append(name)\n"
    "    except BaseException:\n"
    "        pass\n"
    "print('\\n'+json.dumps(ok))\n"
)
PROBE_SECONDS = 25


class NoSandboxHereError(OSError):
    """Whoever wanted a program closed in does not get it started open."""


def has_sandbox() -> bool:
    return os.access(SANDBOX, os.X_OK) if MAC else linux_fence.works()


def sandboxed(
    argv: list[str],
    writable: list[Path],
    *,
    scratch: bool = False,
    check: bool = False,
    readable: Sequence[Path] = (),
    thrown_away: Sequence[Path] = (),
) -> list[str]:
    """``argv`` inside the sandbox. Raises if there is none on this system.

    ``scratch`` is for programs of macOS that insist on the temporary folder of the person: they
    may use hidden files there and those whose name is nothing but a random number, no others.
    ``check`` is for the tests of a project: they may also read the tools of the person and talk
    to a server on this Mac, which they often start themselves. The internet stays closed, and so
    are Ollama, Docker and the doors through which browsers are steered.
    ``readable``: files and folders that the program needs besides, such as a script of the person.
    ``thrown_away``: more folders to write in. They are gone afterwards, so nobody obeys a file in
    there later, and a test may make a repository of its own, as many do. Never beside a folder
    that stays: macOS sees only the outer name of a folder that is moved, not what is in it.
    """
    if writable and thrown_away:
        raise ValueError("What stays and what is thrown away may not be in one sandbox.")
    if not has_sandbox():
        raise NoSandboxHereError(as_said_here(
            "macOS offers no sandbox here, so this is not started."
        ))
    if not MAC:
        return _on_linux(
            argv, writable, scratch=scratch, check=check, readable=readable, thrown_away=thrown_away
        )
    own = " ".join(f"(subpath {quoted(place)})" for place in [*writable, *thrown_away])
    # The file that says where the history of a copy is. Changed, it would mislead Git later.
    links = " ".join(f"(subpath {quoted(place / '.git')})" for place in writable)
    # A program of the person that works on a copy makes no file there that an editor or an agent
    # obeys later. Nor in its other folders: from there it could be moved in with a folder around.
    steers = "" if not (check and writable) else "(deny file-write* " + " ".join(
        [anywhere_in(place, name) for place in writable for name in TOOL_SETTINGS]
        + [f"(subpath {quoted(real)})" for place in writable for real in behind_links(place)]
    ) + ")"  # fmt: skip
    system = " ".join(f'(subpath "{place}")' for place in _SYSTEM)
    also = [
        f"({'subpath' if place.is_dir() else 'literal'} {quoted(place)})" for place in readable
    ]
    for script in readable:
        if (runs := interpreter_of(script, os.environ.get("PATH", ""))) is not None:
            also += _of_program(runs) + (_of_check(runs) if check else [])
    starts = {Path(argv[0]), _behind_env(argv)}
    program = " ".join(
        [rule for item in starts for rule in _of_program(item) + (_of_check(item) if check else [])]
        + also
    )
    profile = (
        '(version 1)(deny default)(import "system.sb")'
        # What system.sb brings along and a program that makes a file does not need: services that
        # work outside of this sandbox, or that load something from the network for it.
        '(deny mach-lookup (xpc-service-name-prefix "") (global-name "com.apple.trustd")'
        ' (global-name "com.apple.trustd.agent"))'
        "(allow process-fork)(allow signal (target same-sandbox))(allow sysctl-read)"
        # The arguments and the environment of other programs can hold keys.
        # Only both rules together stop that, neither one alone.
        '(deny sysctl-read (sysctl-name-prefix "kern.procargs"))'
        "(deny process-info*)(allow process-info* (target self))"
        "(allow ipc-posix-sem)(allow ipc-posix-shm)(allow file-read-metadata)"
        f"(allow process-exec* file-read* file-map-executable {system})"
        # Another name for the whole disk, and what services of the person keep.
        '(deny file-read* (subpath "/System/Volumes/Data") (subpath "/opt/homebrew/var")'
        ' (subpath "/usr/local/var") (subpath "/opt/homebrew/etc") (subpath "/usr/local/etc"))'
        f"(allow process-exec* file-read* file-map-executable {program} {own})"
        '(allow file-read* (literal "/") (literal "/dev/null") (literal "/dev/zero")'
        ' (literal "/Library/Preferences/com.apple.dt.Xcode.plist")'  # For the python3 of macOS.
        ' (literal "/dev/random") (literal "/dev/urandom") (subpath "/dev/fd"))'
        f'(deny file-write*)(allow file-write* {own} (literal "/dev/null"))'
        # What system.sb allows of these is not needed. Asking another program would be a way out.
        "(deny network*)(deny file-link)(deny appleevent-send)(deny lsopen)(deny job-creation)"
        '(deny process-exec (literal "/usr/bin/osascript") (literal "/usr/bin/open")'
        ' (literal "/bin/launchctl") (literal "/usr/bin/security"))'
        f"{_scratch() if scratch else ''}{_local(own) if check else ''}"
        f"{steers}{f'(deny file-write* {links})' if links else ''}"
        # A child in a session of its own would go on after the program has ended. There are other
        # ways to get one, so a program also has nothing in reach that is still used then.
        "(deny syscall-unix (syscall-number SYS_setsid) (syscall-number SYS_setpgid))"
    )
    return [SANDBOX, "-p", profile, *argv]


def _on_linux(
    argv: list[str],
    writable: list[Path],
    *,
    scratch: bool,
    check: bool,
    readable: Sequence[Path],
    thrown_away: Sequence[Path],
) -> list[str]:
    """The same limits there. A server that a test starts can be reached, and no other one."""
    if scratch:
        raise NoSandboxHereError("Only programs of macOS need that.")
    programs = [Path(argv[0]), _behind_env(argv)]
    programs += [
        runs
        for script in readable
        if (runs := interpreter_of(script, os.environ.get("PATH", ""))) is not None
    ]
    reads = [*readable]
    for program in programs:
        reads += [*needed_by(program), *(tools_for_check(program) if check else [])]
    try:
        kept = [place for one in writable for place in linux_fence.kept_as_it_is(one, check=check)]
        return linux_fence.fenced(argv, reads=reads, writes=[*writable, *thrown_away], keeps=kept)
    except linux_fence.CannotFenceError as exc:
        raise NoSandboxHereError(str(exc)) from exc


# Models, Docker and the debugging doors of browsers. No test needs them, and each is a way out: a
# model reads the text it is given, Docker starts anything, and a browser is signed in everywhere.
NOT_FOR_PROGRAMS = (11434, 2375, 2376, 9222, 9229)


def closed_ports() -> set[int]:
    ports = {*NOT_FOR_PROGRAMS}
    with suppress(ValueError):  # Ollama can be told to listen somewhere else.
        port = int(os.environ.get("OLLAMA_HOST", "").rstrip("/").rpartition(":")[2])
        ports |= {port} if 0 < port < 65_536 else set()
    return ports


def _local(own: str) -> str:
    closed = " ".join(f'(remote ip "localhost:{port}")' for port in sorted(closed_ports()))
    return _LOCAL.format(own=own, temp=_temp(), closed=closed)


def _temp() -> str:
    """The temporary folder of the person."""
    return os.path.realpath(os.confstr(65537) or "/nowhere")


def _scratch() -> str:
    place = re.escape(_temp())
    names = " ".join(
        f'(require-all (regex #"^{place}/{name}$") (vnode-type REGULAR-FILE))'
        for name in ("[0-9A-F-]+", "[.][^/]*")
    )
    return f"(allow file-read* file-write* {names})"


_SYSTEM = (
    "/System",
    "/usr",
    "/bin",
    "/sbin",
    "/opt",
    "/Library/Frameworks",
    "/Library/Developer",
    "/Library/Fonts",
    "/Library/Apple",
    "/Library/ColorSync",
    "/Applications/Xcode.app/Contents",  # The python3 of macOS lies there.
    "/private/etc",
    "/private/var/db/dyld",
    "/private/var/db/timezone",
    "/private/var/select",
)


def _of_program(program: Path) -> list[str]:
    first, *folders = needed_by(program)
    return [f"(literal {quoted(first)})", *(f"(subpath {quoted(place)})" for place in folders)]


_OF_A_PYTHON = ("bin", "include", "lib", "lib64", "ssl")


def needed_by(program: Path) -> list[Path]:
    """What the program itself needs to start: its file, and the folder of its Python."""
    needed = [program]
    if (program.parent.parent / "pyvenv.cfg").is_file():
        needed.append(program.parent.parent)
    whole = program.resolve().parent.parent
    home = Path.home().resolve()
    if any(whole.glob("lib/python3*")) and not home.is_relative_to(whole):
        if MAC or not whole.is_relative_to(home):
            needed.append(whole)
        else:  # ``~/.local`` holds the data of AgentOS and of other programs there.
            needed += [part for name in _OF_A_PYTHON if (part := whole / name).exists()]
    return needed


def _behind_env(argv: list[str]) -> Path:
    """``env PYTHONPATH=src /x/python -m pytest`` starts Python, wherever that lies."""
    if Path(argv[0]).name == "env":
        words = [word for word in argv[1:] if "=" not in word and not word.startswith("-")]
        if words and (found := shutil.which(words[0])):
            return Path(found)
    return Path(argv[0])


def interpreter_of(script: Path, folders: str) -> Path | None:
    """The program that the first line of a script names, also through ``env`` as with Node."""
    with suppress(OSError):
        with script.open("rb") as file:
            first = file.readline(300)
        if first.startswith(b"#!") and (words := first[2:].decode("utf-8", "replace").split()):
            if Path(words[0]).name == "env":
                names = [word for word in words[1:] if not word.startswith("-") and "=" not in word]
                found = shutil.which(names[0], path=folders or None) if names else None
                return Path(found) if found else None
            return Path(words[0]) if words[0].startswith("/") else None
    return None


# Tests start servers on this Mac and ask them. Sockets that are files have to lie in the copy.
_LOCAL = (
    '(allow network-bind network-inbound (local ip "localhost:*"))'
    '(allow network-outbound (remote ip "localhost:*"))(deny network-outbound {closed})'
    "(allow network-bind network-inbound network-outbound {own})"
    # Where the Git of macOS looks up its own place. Without it each call takes a second.
    '(allow file-read* (literal "{temp}/xcrun_db"))'
)
# Where the tools of developers lie in the home folder. None of these holds a key; what lies
# beside them can, such as ``.cargo/credentials.toml`` or ``.m2/settings.xml``.
_TOOLS_AT_HOME = (
    ".asdf/installs",
    ".bun/bin",
    ".cargo/bin",
    ".cargo/git",
    ".cargo/registry",
    ".local/share/fnm/node-versions",
    ".local/share/mise/installs",
    ".local/share/uv/python",
    ".m2/repository",
    ".nvm/versions",
    ".pyenv/versions",
    ".rbenv/versions",
    ".rustup/settings.toml",
    ".rustup/toolchains",
    ".volta/bin",
    ".volta/tools",
    "Library/Python",
    "go/pkg",
    *(() if MAC else (".local/lib",)),  # What ``pip install --user`` puts there.
)


def _of_check(program: Path) -> list[str]:
    return [f"(subpath {quoted(place)})" for place in tools_for_check(program)]


def tools_for_check(program: Path) -> list[Path]:
    """What a tool of the person needs besides its own file: where it was installed."""
    needed = [Path.home() / name for name in _TOOLS_AT_HOME]
    for folder in {*program.parents, *program.resolve().parents}:
        if folder.name == "node_modules":
            needed.append(folder)
    settings = program.parent.parent / "pyvenv.cfg"
    with suppress(OSError, UnicodeDecodeError):
        # An environment has only links to the Python that it was made from.
        if made_from := re.search(r"^home\s*=\s*(\S.*)$", settings.read_text("utf-8"), re.M):
            base = Path(made_from[1].strip()).resolve().parent
            home = Path.home().resolve()
            # Only a real Python. An agent could have written the name of any folder there.
            if any(base.glob("lib/python3*")) and not home.is_relative_to(base):
                # ``~/.local`` can hold one too, and keys of other programs beside it.
                parts = ("bin", "include", "lib") if base.is_relative_to(home) else ("",)
                needed += [base / part for part in parts]
    return [place for place in needed if place.exists()]


def with_own_home(env: dict[str, str], folder: Path) -> dict[str, str]:
    """An empty home folder for the tests of a project, with links to the tools of the person.

    Without it Git and others give up, because they may not read the settings in the real one.
    """
    home = folder / "home"
    home.mkdir(exist_ok=True)
    for name in _TOOLS_AT_HOME:
        if (real := Path.home() / name).exists():
            (home / name).parent.mkdir(parents=True, exist_ok=True)
            (home / name).symlink_to(real)
    own = with_own_temp(env, folder)
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        own.pop(name, None)
    return {**own, "HOME": str(home.resolve()), "PATH": reachable_path(own.get("PATH", ""))}


def reachable_path(folders: str) -> str:
    """The places for programs without those in the home folder that stay closed in the sandbox.

    A shell takes the first program of a name that it sees. If it may not start that one, it does
    not look for the next, so ``rm`` or ``node`` were missing although macOS has them.
    """
    home = Path.home().resolve()
    tools = [home / name for name in _TOOLS_AT_HOME]
    kept = []
    for folder in filter(None, folders.split(":")):
        place = Path(folder).resolve()
        if (
            not place.is_relative_to(home)
            or any(place.is_relative_to(tool) for tool in tools)
            or (place.parent / "pyvenv.cfg").is_file()
        ):
            kept.append(folder)
    return ":".join(kept) or "/usr/bin:/bin"


def with_own_temp(env: dict[str, str], folder: Path) -> dict[str, str]:
    """Programs that keep a cache or temporary files get a place where they may write."""
    names = ("TMPDIR", "MPLCONFIGDIR", "XDG_CACHE_HOME", "NUMBA_CACHE_DIR")
    # Homebrew puts settings for Git into a folder that stays closed, and Git gives up over that.
    own = dict.fromkeys(names, str(folder.resolve()))
    return {**env, **own, "GIT_CONFIG_NOSYSTEM": "1"}


def anywhere_in(copy: Path, name: str) -> str:
    """This name in any folder of the copy. For macOS, ``.VSCode`` is the same as ``.vscode``."""
    letters = "".join(f"[{c}{c.upper()}]" if c.isalpha() else as_pattern(c) for c in name)
    return f'(regex #"^{as_pattern(str(copy.resolve()))}/(.*/)?{letters}(/|$)")'


def as_pattern(text: str) -> str:
    """This text for a rule that is a pattern. Raises if no such rule can hold it."""
    if set('"\n\r') & set(text):
        raise NoSandboxHereError(f"The sandbox cannot tell a folder named {text!r} apart.")
    special = {"^": r"\^", "\\": r"\\"}
    # Brackets hold single bytes. A letter outside of ASCII has several, and never matched in them.
    return "".join(
        c if c.isalnum() or c in "/_-" or not c.isascii() else special.get(c, f"[{c}]")
        for c in text
    )


def quoted(path: Path) -> str:
    # ``resolve``: the sandbox knows only real paths, and /var is a link.
    text = str(path.resolve()).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{text}"'


def working_packages(python: Path, names: list[str], env: dict[str, str]) -> list[str] | None:
    """Which packages really start. ``None`` if that cannot be found out safely.

    Nobody is asked for this, so it only ever starts a Python that the person installed for all
    projects. One that a project or a plan brings along could be any program.
    """
    if not has_sandbox() or not names or not _is_the_persons(python, env):
        return None
    with tempfile.TemporaryDirectory(prefix="agentos-probe-") as folder:
        try:
            done = subprocess.run(  # noqa: S603 - no shell, and only a Python of the person
                sandboxed([str(python), "-I", "-c", _PROBE, *names], [Path(folder)]),
                capture_output=True,
                text=True,
                timeout=PROBE_SECONDS,
                cwd=folder,
                env=with_own_temp(env, Path(folder)),
                check=False,
            )
            found = json.loads(done.stdout.strip().splitlines()[-1])
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            return None
    return [name for name in names if name in found]


def _is_the_persons(python: Path, env: dict[str, str]) -> bool:
    folders = {part.rstrip("/") for part in env.get("PATH", "").split(":") if part.startswith("/")}
    # The environment of a project is in the PATH too while it is active.
    own = (python.parent.parent / "pyvenv.cfg").exists() or python.is_relative_to(Path.cwd())
    return str(python.parent) in folders and not own


def _catches_import(handler: ast.ExceptHandler) -> bool:
    caught = ast.unparse(handler.type) if handler.type is not None else "Exception"
    return re.search(r"\b(?:ImportError|ModuleNotFoundError|Exception)\b", caught) is not None


def missing_imports(script: str, python: Path, own: set[str]) -> list[str]:
    """What a script imports and this Python cannot. Nothing of the script itself is run."""
    try:
        parsed = ast.parse(script)
    except (SyntaxError, ValueError):
        return []  # That is found and said elsewhere.
    names: dict[str, None] = {}
    optional = {
        id(inner)
        for node in ast.walk(parsed)
        if isinstance(node, ast.Try) and any(_catches_import(item) for item in node.handlers)
        for step in node.body
        for inner in ast.walk(step)
    }
    for node in ast.walk(parsed):
        if id(node) in optional:
            continue  # It goes on without it.
        if isinstance(node, ast.Import):
            names |= dict.fromkeys(item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names[node.module] = None
    local = {PurePosixPath(name).stem for name in own} | {PurePosixPath(n).parts[0] for n in own}
    asked = [
        name
        for name in names
        if name.split(".")[0] not in sys.stdlib_module_names and name.split(".")[0] not in local
    ]
    env = SubprocessEnvSanitizer().sanitize(EnvProfile.VERIFICATION)
    works = working_packages(python, asked[:30], env)
    if works is None:
        # A Python that may not be started without a yes. Its folder shows what is not there.
        there = _installed(python)
        return [name for name in asked if there and name.split(".")[0] not in there]
    return [name for name in asked if name not in works]


def _installed(python: Path) -> set[str]:
    """The names that can be imported, as far as the folders of this Python show them."""
    places = [python.parent.parent]
    settings = places[0] / "pyvenv.cfg"
    with suppress(OSError, UnicodeDecodeError):
        if re.search(r"system-site-packages\s*=\s*true", settings.read_text("utf-8"), re.I):
            places.append(python.resolve().parent.parent)
    found = set()
    for place in places:
        for site in place.glob("lib/python3*/*-packages"):
            found |= {item.name.split(".")[0] for item in site.iterdir()}
            if any(item.suffix == ".pth" for item in site.iterdir()):
                return set()  # Packages can lie anywhere then.
    return found
