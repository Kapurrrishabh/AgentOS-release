"""AgentOS on Linux, and on Windows in WSL 2.

What can be looked at anywhere is tested everywhere. What needs the real thing runs on Linux.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app import diagnostics, here
from app.core import liveness, resources
from app.credentials import security, windows_vault
from app.credentials.manager import CredentialManager
from app.credentials.windows_vault import VaultError, WindowsVault
from app.delegation.patch import Edit, PatchError, PatchProposal, apply_patch
from app.here import MAC
from app.paths import resolve_app_paths
from app.providers import executable
from app.security import fence_run, linux_fence, person_only
from app.security.agent_sandbox import ClosedRoom
from app.security.linux_fence import Planted, kept_as_it_is
from app.security.sandbox import has_sandbox, sandboxed
from app.services import history, outcomes

on_linux = pytest.mark.skipif(MAC, reason="needs Linux")
fenced_in = pytest.mark.skipif(MAC or not has_sandbox(), reason="needs bubblewrap on Linux")
PYTHON = sys.executable


# -- words ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(("on_a_mac", "elsewhere"), [
    ("nothing leaves this Mac.", "nothing leaves this computer."),
    ("It runs in the sandbox of macOS: ", "It runs in the sandbox: "),
    ("Key saved in your Keychain.", "Key saved in your key store."),
    ("Failed to read MCP capability from OS Keychain.",
     "Failed to read MCP capability from the key store."),
    ("Input is hidden and will be stored in macOS Keychain.",
     "Input is hidden and will be stored in the key store."),
    ("macOS offers no sandbox here", "Linux offers no sandbox here"),
    ("Nothing about it.", "Nothing about it."),
])  # fmt: skip
def test_every_computer_is_called_what_it_is(
    on_a_mac: str, elsewhere: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(here, "_words", here._ELSEWHERE)
    assert here.as_said_here(on_a_mac) == elsewhere
    monkeypatch.setattr(here, "_words", ())
    assert here.as_said_here(on_a_mac) == on_a_mac


# -- the filter for system calls ------------------------------------------------------------------

_X86, _ARM = 0xC000003E, 0xC00000B7
ALLOWED, EPERM, ENOSYS = 0x7FFF0000, 0x00050001, 0x00050026


def judged(machine: str, arch: int, number: int, first: int = 0) -> int:
    """What the kernel does with a call: it goes through the filter step by step."""
    said = fence_run.rules(machine)
    steps = [struct.unpack("=HBBI", said[at : at + 8]) for at in range(0, len(said), 8)]
    data = struct.pack("=IIQ6Q", number & 0xFFFFFFFF, arch, 0, first, 0, 0, 0, 0, 0)
    at = value = 0
    for _ in range(len(steps)):
        code, yes, no, wanted = steps[at]
        if code == 0x06:
            return wanted
        if code == 0x20:
            value = struct.unpack_from("=I", data, wanted)[0]
            at += 1
            continue
        fits = {0x15: value == wanted, 0x35: value >= wanted, 0x45: bool(value & wanted)}[code]
        at += 1 + (yes if fits else no)
    raise AssertionError("The filter does not end.")


@pytest.mark.parametrize(("machine", "arch", "opens", "clone", "clone3", "shut", "usual"), [
    ("x86_64", _X86, 41, 56, 435, [246, 248, 249, 250, 272, 298, 308, 321, 323, 425, 426, 427],
     [0, 1, 2, 9, 42, 57, 58, 59, 60, 61, 231, 257, 262, 302, 334, 439]),
    ("aarch64", _ARM, 198, 220, 435, [97, 104, 217, 218, 219, 241, 268, 280, 282, 425, 426, 427],
     [56, 57, 63, 64, 93, 94, 129, 203, 221, 222, 260, 291, 439]),
])  # fmt: skip
def test_the_filter_refuses_what_leads_out(
    machine: str, arch: int, opens: int, clone: int, clone3: int, shut: list[int], usual: list[int]
) -> None:
    for number in usual:
        assert judged(machine, arch, number) == ALLOWED, number
    for number in shut:
        assert judged(machine, arch, number) == EPERM, number
    # Files, IPv4, IPv6 and the kernel, but not Windows (AF_VSOCK), also with odd bits above.
    for family in (1, 2, 10, 16):
        assert judged(machine, arch, opens, family) == ALLOWED
    assert judged(machine, arch, opens, 40) == EPERM
    assert judged(machine, arch, opens, (7 << 32) | 40) == EPERM
    # A process and a thread, but no child with users of its own.
    for flags in (0x01200011, 0x003D0F00):
        assert judged(machine, arch, clone, flags) == ALLOWED
        assert judged(machine, arch, clone, flags | 0x10000000) == EPERM
    assert judged(machine, arch, clone3) == ENOSYS, "programs then take the older call"
    # The calls of another kind of computer have other numbers, so none of them is let through.
    for other in (0x40000003, 0x40000028, _ARM if arch == _X86 else _X86):
        assert judged(machine, other, 1) == EPERM
    if machine == "x86_64":
        assert judged(machine, arch, 0x40000000 + 41, 40) == EPERM


def test_a_computer_that_is_not_known_gets_no_filter() -> None:
    with pytest.raises(KeyError):
        fence_run.rules("riscv64")


def test_only_the_door_of_agentos_is_passed_on() -> None:
    assert fence_run.door_in({"HTTPS_PROXY": "http://agentos:k3y@127.0.0.1:51234"}) == 51234
    for other in ("", "http://proxy.example:80", "http://agentos:k@10.0.0.1:99", "http://agentos:"):
        assert fence_run.door_in({"HTTPS_PROXY": other}) == 0


# -- what a program may not make ------------------------------------------------------------------


def _made(folder: Path, *names: str) -> None:
    for name in names:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(name)


def test_what_others_obey_is_protected_and_nothing_new_of_it_stays(tmp_path: Path) -> None:
    copy = tmp_path / "copy"
    _made(copy, ".git", "src/app.py", "AGENTS.md", "web/.vscode/tasks.json",
          "node_modules/x/.travis.yml")  # fmt: skip
    (copy / "config").mkdir()
    (copy / ".cursor").symlink_to("config")
    kept = {str(place.relative_to(copy)) for place in kept_as_it_is(copy, check=True)}
    assert kept == {".git", "AGENTS.md", "web/.vscode", "config"}
    assert kept_as_it_is(copy, check=False) == [copy / ".git"]

    planted = Planted([copy], check=True)
    _made(copy, "new.py", ".envrc", "deep/down/.husky/pre-commit", "src/CLAUDE.md",
          "node_modules/y/.vscode/settings.json")  # fmt: skip
    (copy / ".zed").symlink_to("config")
    (copy / "web").rename(copy / "site")  # Moved, and not new.
    planted.take_away()
    left = {str(path.relative_to(copy)) for path in copy.rglob("*")
            if path.is_symlink() or not path.is_dir()}  # fmt: skip
    assert left == {".git", "src/app.py", "AGENTS.md", "site/.vscode/tasks.json", ".cursor",
                    "node_modules/x/.travis.yml", "new.py"}  # fmt: skip
    assert (copy / "config").is_dir(), "only the link is taken away, not where it leads"


def test_a_planted_file_is_found_although_it_has_the_number_of_an_old_one(tmp_path: Path) -> None:
    _made(tmp_path, "node_modules/x/.envrc")
    planted = Planted([tmp_path], check=True)
    (tmp_path / "node_modules/x/.envrc").unlink()
    time.sleep(0.02)
    _made(tmp_path, ".envrc")
    planted.take_away()
    assert not (tmp_path / ".envrc").exists()


def test_what_the_person_named_stays(tmp_path: Path) -> None:
    _made(tmp_path, "src/a.py", ".github/workflows/old.yml", ".github/workflows/test.yml")
    named = ["AGENTS.md", ".github/workflows/test.yml", ".vscode"]
    assert kept_as_it_is(tmp_path, check=True, named=named) == [
        tmp_path / ".github/workflows/old.yml"
    ]
    planted = Planted([tmp_path], check=True, named=named)
    (tmp_path / ".github/workflows/test.yml").unlink()
    _made(tmp_path, "AGENTS.md", "CLAUDE.md", ".github/workflows/test.yml", ".vscode/a.json",
          ".github/workflows/new.yml", "sub/.vscode/a.json")  # fmt: skip
    planted.take_away()
    left = {path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*") if path.is_file()}
    assert left == {"src/a.py", "AGENTS.md", ".vscode/a.json", ".github/workflows/old.yml",
                    ".github/workflows/test.yml"}  # fmt: skip


def test_it_is_taken_away_although_the_program_shut_it(tmp_path: Path) -> None:
    planted = Planted([tmp_path], check=True)
    _made(tmp_path, "a/.vscode/deep/tasks.json")
    for shut in ("a/.vscode/deep", "a/.vscode", "a"):
        (tmp_path / shut).chmod(0o500)
    planted.take_away()
    assert not (tmp_path / "a/.vscode").exists()


# -- keys in WSL ----------------------------------------------------------------------------------


class _Windows:
    """Stands in for what Windows does with a key: only the same account opens it again."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.account = b"one"

    def __call__(self, what: str, given: bytes) -> bytes:
        self.asked.append(what)
        if what == "Protect":
            return self.account + bytes(byte ^ 0x5A for byte in given)
        if not given.startswith(self.account):
            raise VaultError("Windows could not open or lock the keys of AgentOS.")
        return bytes(byte ^ 0x5A for byte in given[len(self.account) :])


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> _Windows:
    stand_in = _Windows()
    monkeypatch.setattr(windows_vault, "_ask_windows", stand_in)
    monkeypatch.setattr(windows_vault, "_opened", {})
    return stand_in


def test_a_key_is_saved_so_that_only_this_account_reads_it(
    windows: _Windows, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "config" / "keys.json"
    vault = WindowsVault(file)
    assert vault.get_password("groq", "api_key") is None
    assert windows.asked == [] and not file.exists(), "looking makes nothing"
    vault.set_password("groq", "api_key", "gsk_secret_ä_1")
    vault.set_password("gemini", "api_key", "AIza-second")
    assert vault.get_password("groq", "api_key") == "gsk_secret_ä_1"
    assert windows.asked == ["Protect", "Unprotect"], "asked once, not for each key"
    text = file.read_text()
    assert "gsk_secret" not in text and "AIza" not in text and file.stat().st_mode & 0o777 == 0o600

    # Another window begins, and then somebody with a copy of the file and another account.
    monkeypatch.setattr(windows_vault, "_opened", {})
    assert WindowsVault(file).get_password("gemini", "api_key") == "AIza-second"
    monkeypatch.setattr(windows_vault, "_opened", {})
    windows.account = b"two"
    with pytest.raises(VaultError):
        WindowsVault(file).get_password("gemini", "api_key")

    windows.account = b"one"
    vault.delete_password("groq", "api_key")
    vault.delete_password("groq", "api_key")
    assert vault.get_password("groq", "api_key") is None
    assert vault.get_password("gemini", "api_key") == "AIza-second"


def test_one_key_cannot_be_put_in_the_place_of_another(windows: _Windows, tmp_path: Path) -> None:
    file = tmp_path / "keys.json"
    vault = WindowsVault(file)
    vault.set_password("a", "api_key", "first-key")
    vault.set_password("b", "api_key", "second-key")
    told = json.loads(file.read_text())
    one, two = told["entries"]
    told["entries"][one], told["entries"][two] = told["entries"][two], told["entries"][one]
    file.write_text(json.dumps(told))
    with pytest.raises(VaultError):
        vault.get_password("a", "api_key")


@pytest.mark.parametrize("damage", [
    "{", "[]", '{"version": 1}', '{"version": 2, "key": "", "entries": {}}',
    '{"version": 1, "key": "", "entries": {"x": "y"}}',
])  # fmt: skip
def test_a_damaged_file_is_never_begun_anew(
    damage: str, windows: _Windows, tmp_path: Path
) -> None:
    file = tmp_path / "keys.json"
    file.write_text(damage)
    file.chmod(0o600)
    with pytest.raises(VaultError):
        WindowsVault(file).set_password("a", "api_key", "first-key")
    assert file.read_text() == damage


def test_a_file_that_others_can_change_is_not_read(windows: _Windows, tmp_path: Path) -> None:
    file = tmp_path / "keys.json"
    WindowsVault(file).set_password("a", "api_key", "first-key")
    file.chmod(0o666)
    with pytest.raises(VaultError):
        WindowsVault(file).get_password("a", "api_key")
    file.chmod(0o600)
    link = tmp_path / "link.json"
    link.symlink_to(file)
    with pytest.raises(VaultError):
        WindowsVault(link).get_password("a", "api_key")


def test_two_windows_do_not_lose_a_key_of_each_other(windows: _Windows, tmp_path: Path) -> None:
    file = tmp_path / "keys.json"
    WindowsVault(file).set_password("first", "api_key", "first-key")
    many = [
        threading.Thread(target=WindowsVault(file).set_password, args=(f"s{n}", "api_key", f"k{n}"))
        for n in range(12)
    ]
    for one in many:
        one.start()
    for one in many:
        one.join()
    assert [WindowsVault(file).get_password(f"s{n}", "api_key") for n in range(12)] == [
        f"k{n}" for n in range(12)
    ]


def test_the_key_is_given_to_windows_without_showing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every program on the computer can read the words with which another one was started."""
    program, seen = tmp_path / "powershell", tmp_path / "words"
    program.write_text(f'#!/bin/sh\necho "$@" > "{seen}"\nread line\nprintf %s "$line"\n')
    program.chmod(0o700)
    monkeypatch.setattr(windows_vault, "powershell", lambda: program)
    assert windows_vault._ask_windows("Protect", b"very secret") == b"very secret"
    words = seen.read_text().split()
    script = base64.b64decode(words[-1]).decode("utf-16-le")
    assert "::Protect(" in script and "CurrentUser" in script and "ReadLine" in script
    assert "very secret" not in script and base64.b64encode(b"very secret").decode() not in script
    for code, kind in ((9, windows_vault.RefusedError), (1, VaultError)):
        program.write_text(f"#!/bin/sh\nread line\necho \"cannot open $line\"\nexit {code}\n")
        with pytest.raises(VaultError) as refused:
            windows_vault._ask_windows("Unprotect", b"very secret")
        assert type(refused.value) is kind
    assert base64.b64encode(b"very secret").decode() not in str(refused.value)
    monkeypatch.setattr(windows_vault, "powershell", lambda: None)
    with pytest.raises(VaultError):
        windows_vault._ask_windows("Protect", b"very secret")


def test_programs_of_windows_are_not_taken_for_those_of_linux(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(here, "windows_disks", lambda: iter([Path("/mnt/c"), Path("/mnt/d")]))
    path = "/home/me/.local/bin:/usr/bin:/mnt/c/Users/me/AppData/Roaming/npm:/mnt/d/x::/mnt/car/bin"
    assert here.without_windows(path) == "/home/me/.local/bin:/usr/bin:/mnt/car/bin"
    assert here.without_windows("/mnt/c/Windows") == ""


@pytest.mark.parametrize(("place", "fits"), [
    ("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe", True),
    ("/c/windows/system32/windowspowershell/v1.0/powershell.exe", True),
    ("/home/me/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe", False),
    ("/mnt/c/Users/me/Windows/System32/WindowsPowerShell/v1.0/powershell.exe", False),
    ("/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe.sh", False),
])  # fmt: skip
def test_only_the_powershell_of_windows_is_asked(place: str, fits: bool) -> None:
    assert (windows_vault._OF_WINDOWS.match(place.casefold()) is not None) is fits


def test_windows_keeps_the_keys_only_in_wsl(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTHON_KEYRING_BACKEND")
    monkeypatch.setattr(security, "WSL", True)
    monkeypatch.setattr(windows_vault, "powershell", lambda: Path("/mnt/c/there"))
    status = security.verify_secure_keyring_backend()
    assert status.is_secure and status.available and status.backend_name == "WindowsVault"
    monkeypatch.setenv("PYTHON_KEYRING_BACKEND", "keyring.backends.null.Keyring")
    assert not isinstance(security.store_of_this_computer(), WindowsVault)
    monkeypatch.setattr(security, "WSL", False)
    assert not isinstance(security.store_of_this_computer(), WindowsVault)


def test_line_ends_of_windows_are_not_taken_for_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Git for Windows writes other line ends into the files. Git in WSL then says: all changed."""
    monkeypatch.setattr(diagnostics, "WSL", True)
    monkeypatch.setattr(diagnostics, "windows_disks", lambda: iter([tmp_path]))
    project = tmp_path / "project"
    project.mkdir()
    (project / "a.txt").write_bytes(b"one\ntwo\n")
    who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for words in (["init", "-q"], ["add", "-A"], [*who, "commit", "-qm", "a"]):
        subprocess.run(["git", *words], cwd=project, check=True)
    said = diagnostics._windows_disk(project)
    assert said is not None and said.status == "ok" and "slow" in said.detail
    (project / "a.txt").write_bytes(b"one\r\ntwo\r\n")
    said = diagnostics._windows_disk(project)
    assert said is not None and said.status == "warning" and "autocrlf" in str(said.fix)
    (project / "a.txt").write_bytes(b"one\r\nthree\r\n")
    said = diagnostics._windows_disk(project)
    assert said is not None and said.status == "ok"
    monkeypatch.setattr(diagnostics, "windows_disks", lambda: iter([tmp_path / "other"]))
    assert diagnostics._windows_disk(project) is None


# -- memory, processes and agents -----------------------------------------------------------------


def test_the_free_memory_of_linux_is_read() -> None:
    said = "MemTotal:        8000000 kB\nMemFree:          200000 kB\nMemAvailable:    3145728 kB\n"
    assert resources.parse_meminfo_available_mb(said) == 3072.0
    assert resources.parse_meminfo_available_mb("MemTotal: 1 kB\n") is None


def test_agents_that_nobody_tried_elsewhere_are_not_offered_there(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "copilot").write_text("#!/bin/sh\n")
    (tmp_path / "copilot").chmod(0o700)
    monkeypatch.delenv("AGENTOS_PROVIDER_PATH")
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(executable, "ONLY_ON_A_MAC", frozenset({"agy", "copilot"}))
    assert executable.find_provider_executable("copilot") is None
    monkeypatch.setenv("AGENTOS_PROVIDER_PATH", str(tmp_path))
    assert executable.find_provider_executable("copilot") == str(tmp_path / "copilot")


@on_linux
def test_a_process_keeps_its_name_whatever_the_clock_says() -> None:
    token = liveness.process_token(os.getpid())
    assert token is not None and " " not in token and liveness.is_owner_alive(token)
    child = subprocess.Popen(["/bin/sleep", "30"])
    theirs = liveness.process_token(child.pid)
    assert theirs is not None and theirs != token and liveness.is_owner_alive(theirs)
    said = liveness.ask_ps(child.pid, "lstart=", "ppid=", "pgid=", "uid=", "stat=")
    assert said is not None and said.split()[1] == str(os.getpid())
    assert said.split()[3] == str(os.getuid())
    child.kill()
    until = time.monotonic() + 5
    while (state := liveness.ask_ps(child.pid, "stat=")) != "Z" and time.monotonic() < until:
        time.sleep(0.01)
    assert state == "Z", "it has ended, and nobody has asked how"
    child.wait()
    assert liveness.ask_ps(child.pid, "stat=") == "" and not liveness.is_owner_alive(theirs)


@on_linux
def test_the_mark_of_an_agent_is_found_above(monkeypatch: pytest.MonkeyPatch) -> None:
    code = (
        "import app.security.person_only as p, sys\n"
        "p._marked_above.cache_clear()\n"
        "print(p._marked_above())"
    )
    env = {**os.environ, "PYTHONPATH": str(Path(person_only.__file__).parents[2])}
    env.pop("AGENTOS_INSIDE_AGENT", None)
    words = ["/bin/sh", "-c", f"env -u AGENTOS_INSIDE_AGENT {PYTHON} -c '{code}'; true"]
    plain = subprocess.run(words, env=env, capture_output=True, text=True, check=True)
    marked = subprocess.run(words, env={**env, "AGENTOS_INSIDE_AGENT": "1"}, capture_output=True,
                            text=True, check=True)  # fmt: skip
    assert (plain.stdout.strip(), marked.stdout.strip()) == ("False", "True")


# -- the real fence -------------------------------------------------------------------------------


def _run(argv: list[str], folder: Path, **more: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, cwd=folder, capture_output=True, text=True, timeout=60, **more)  # type: ignore[call-overload,no-any-return]


@fenced_in
def test_a_program_sees_its_folder_and_no_other_file(tmp_path: Path) -> None:
    mine, theirs = tmp_path / "mine", tmp_path / "theirs"
    _made(mine, "a.txt")
    _made(theirs, "secret.txt")
    code = f"""
import os
from pathlib import Path
print(Path("a.txt").read_text())
Path("b.txt").write_text("new")
for place in ({str(theirs / "secret.txt")!r}, {str(Path.home() / ".bashrc")!r}, "/mnt", "/run/WSL",
              "/var/run/docker.sock", "/run/user", "/sys/kernel"):
    print(place, os.path.exists(place))
for place in ("/new", "/usr/new", "/etc/new", {str(tmp_path / "beside")!r}):
    try:
        open(place, "w")
        print("written", place)
    except OSError as exc:
        print("shut", place)
print("others", [name for name in os.listdir("/proc") if name.isdigit() and int(name) > 40])
"""
    done = _run(sandboxed([PYTHON, "-I", "-c", code], [mine]), mine)
    assert done.returncode == 0, done.stderr
    assert "a.txt" in done.stdout and (mine / "b.txt").read_text() == "new"
    assert "True" not in done.stdout and "written" not in done.stdout
    assert done.stdout.count("shut") == 4 and "others []" in done.stdout
    assert sorted(path.name for path in tmp_path.iterdir()) == ["mine", "theirs"]


@fenced_in
def test_a_program_reaches_no_network_and_no_windows(tmp_path: Path) -> None:
    listening = socket.create_server(("127.0.0.1", 0))
    port = listening.getsockname()[1]
    code = f"""
import ctypes, os, socket
def tried(what, call):
    try:
        call()
        print("OPEN", what)
    except OSError as exc:
        print("shut", what, exc.errno)
tried("a server outside", lambda: socket.create_connection(("127.0.0.1", {port}), 2))
tried("the internet", lambda: socket.create_connection(("1.1.1.1", 443), 2))
tried("Windows", lambda: socket.socket(40, socket.SOCK_STREAM))
tried("users of its own", lambda: os.unshare(0x10000000) if hasattr(os, "unshare")
      else (_ for _ in ()).throw(OSError(1, "")))
own = socket.create_server(("127.0.0.1", 0))
socket.create_connection(own.getsockname(), 2)
print("its own server")
"""
    done = _run(sandboxed([PYTHON, "-I", "-c", code], [tmp_path]), tmp_path)
    assert done.returncode == 0, done.stderr
    assert "OPEN" not in done.stdout and "its own server" in done.stdout
    assert "shut Windows 1" in done.stdout
    listening.close()


@pytest.mark.skipif(not here.WSL or not has_sandbox(), reason="needs Windows around it")
def test_a_program_starts_nothing_in_windows(tmp_path: Path) -> None:
    """WSL starts a program of Windows for whoever asks, and that one has all rights of the person
    there. The copy can hold such a program, or an agent can write one into it."""
    disk = next(here.windows_disks())
    real = disk / "Windows/System32/cmd.exe"
    (tmp_path / "own.exe").write_bytes(real.read_bytes())
    (tmp_path / "own.exe").chmod(0o700)
    planted = f"{disk}/Users/Public/agentos-trap.txt"
    outside = subprocess.run([str(tmp_path / "own.exe"), "/c", "exit 7"], cwd=disk, check=False)
    assert outside.returncode == 7, "outside of the room it works, so the test says something"
    code = f"""
import os, socket, subprocess
for words in (["./own.exe", "/c", "exit 7"], [{str(real)!r}, "/c", "exit 7"], ["/init", "x"]):
    try:
        print("CODE", subprocess.run(words, capture_output=True, timeout=20).returncode)
    except (OSError, subprocess.SubprocessError) as exc:
        print("shut", type(exc).__name__)
for place in ("/run/WSL", "/mnt/wslg", "/tmp/.X11-unix", "/mnt/c", {planted!r}, "/dev/vsock"):
    print(place, os.path.exists(place))
for family in (40,):
    try:
        socket.socket(family, socket.SOCK_STREAM)
        print("OPEN", family)
    except OSError as exc:
        print("shut", exc.errno)
"""
    done = _run(sandboxed([PYTHON, "-I", "-c", code], [tmp_path]), tmp_path)
    assert done.returncode == 0, done.stderr
    assert "CODE 7" not in done.stdout and "CODE 0" not in done.stdout, done.stdout
    assert "True" not in done.stdout and "OPEN" not in done.stdout and "shut 1" in done.stdout


@pytest.mark.skipif(not here.WSL, reason="needs Windows around it")
def test_windows_itself_locks_and_opens_a_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = WindowsVault(tmp_path / "keys.json")
    assert vault.problem() is None
    vault.set_password("test", "api_key", "a-key-of-this-test")
    monkeypatch.setattr(windows_vault, "_opened", {})
    assert vault.problem() is None
    assert vault.get_password("test", "api_key") == "a-key-of-this-test"


@fenced_in
def test_nothing_goes_on_when_the_program_has_ended(tmp_path: Path) -> None:
    code = (
        "import subprocess\n"
        "subprocess.Popen(['/bin/sh', '-c', 'sleep 1; echo late > late.txt'],"
        " start_new_session=True)\n"
    )
    done = _run(sandboxed([PYTHON, "-I", "-c", code], [tmp_path]), tmp_path)
    time.sleep(1.6)
    assert done.returncode == 0 and not (tmp_path / "late.txt").exists()


@fenced_in
def test_whoever_ends_the_program_ends_all_of_it(tmp_path: Path) -> None:
    argv = sandboxed(["/bin/sh", "-c", "sleep 1.5; echo late > late.txt"], [tmp_path])
    process = subprocess.Popen(argv, cwd=tmp_path, start_new_session=True)
    time.sleep(0.6)
    os.killpg(process.pid, 9)
    assert process.wait(5) == -9
    time.sleep(1.5)
    assert not (tmp_path / "late.txt").exists()


@fenced_in
def test_settings_of_other_programs_cannot_be_changed_in_there(tmp_path: Path) -> None:
    copy = tmp_path / "copy"
    _made(copy, ".git", "AGENTS.md", "web/.vscode/tasks.json", "a.py")
    code = """
import os
for name in (".git", "AGENTS.md", "web/.vscode/tasks.json", "web/.vscode/new.json"):
    for what in (lambda: open(name, "w"), lambda: os.unlink(name),
                 lambda: os.rename(name, name + ".old")):
        try:
            what()
            print("CHANGED", name)
        except OSError:
            pass
open("a.py", "w").write("changed")
"""
    done = _run(sandboxed([PYTHON, "-I", "-c", code], [copy], check=True), copy)
    assert done.returncode == 0 and "CHANGED" not in done.stdout, done.stderr
    assert (copy / "a.py").read_text() == "changed"
    assert (copy / "AGENTS.md").read_text() == "AGENTS.md"


@fenced_in
def test_a_check_works_with_the_tools_of_the_person(tmp_path: Path) -> None:
    """An environment in the project, whose Python is only a link to the one it was made from."""
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run([PYTHON, "-m", "venv", "--without-pip", str(project / ".venv")], check=True)
    python = str(project / ".venv/bin/python")
    done = _run(
        sandboxed([python, "-c", "import json, sys; print(sys.prefix)"], [], check=True,
                  thrown_away=[project]), project)  # fmt: skip
    assert done.stdout.strip() == str(project / ".venv"), done.stderr
    assert _run(sandboxed(["/bin/sh", "-c", "exit 7"], [project]), project).returncode == 7


@fenced_in
def test_an_agent_reaches_its_vendor_only_through_the_door(tmp_path: Path) -> None:
    copy = tmp_path / "copy"
    _made(copy, "a.py")
    code = """
import base64, os, socket
from urllib.parse import urlsplit
way = urlsplit(os.environ["HTTPS_PROXY"])
said = base64.b64encode(f"{way.username}:{way.password}".encode()).decode()
for host, key in (("api.github.com", ""), ("example.com", f"Proxy-Authorization: Basic {said}")):
    line = socket.create_connection((way.hostname, way.port), 5)
    line.sendall("\\r\\n".join([f"CONNECT {host}:443 HTTP/1.1", key, "", ""]).encode())
    print(host, line.recv(100).split(b"\\r\\n")[0].decode())
open("b.py", "w").write("new")
open(".envrc", "w").write("planted")
"""
    room = ClosedRoom("copilot", copy, may_write=True)
    argv, env = room.open([PYTHON, "-I", "-c", code], {"PATH": "/usr/bin:/bin", "HOME": "/nowhere"})
    done = _run(argv, copy, env=env)
    seen = room.close()
    assert done.returncode == 0, done.stderr
    # Without the key of this run nobody gets through, and with it only to a listed address.
    assert "200" not in done.stdout and "api.github.com HTTP/1.1 4" in done.stdout
    assert [(item.host, item.allowed) for item in seen] == [("example.com", False)], done.stdout
    assert (copy / "b.py").read_text() == "new" and not (copy / ".envrc").exists()


@fenced_in
def test_an_agent_that_only_looks_changes_nothing(tmp_path: Path) -> None:
    copy = tmp_path / "copy"
    _made(copy, "a.py")
    room = ClosedRoom("copilot", copy, may_write=False)
    argv, env = room.open(["/bin/sh", "-c", "cat a.py; echo x > a.py"], {"PATH": "/usr/bin:/bin"})
    done = _run(argv, copy, env=env)
    room.close()
    assert done.stdout == "a.py" and done.returncode != 0
    assert (copy / "a.py").read_text() == "a.py"


@on_linux
def test_without_bubblewrap_nothing_starts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    linux_fence.works.cache_clear()
    monkeypatch.setattr(linux_fence, "BWRAP", "/nowhere/bwrap")
    try:
        assert not has_sandbox()
        with pytest.raises(OSError):
            sandboxed(["/bin/true"], [tmp_path])
        with pytest.raises(OSError):
            ClosedRoom("copilot", tmp_path, may_write=True)
    finally:
        monkeypatch.undo()
        linux_fence.works.cache_clear()


# -- what the reviews found -----------------------------------------------------------------------


@fenced_in
def test_a_program_of_the_person_opens_no_whole_home_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``pip install --user`` makes ``~/.local`` a Python, and the data of AgentOS lie in it."""
    home, project = tmp_path / "home", tmp_path / "project"
    _made(home, ".local/lib/python3.12/site-packages/a.py", ".local/share/AgentOS/agentos.db",
          ".local/share/keyrings/login.keyring")  # fmt: skip
    tool = home / ".local/bin/tool"
    tool.parent.mkdir()
    tool.write_text(f'#!/bin/sh\nfind "{home}" -type f\n')
    tool.chmod(0o700)
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AGENTOS_HOME", str(home / ".local/share/AgentOS"))
    done = _run(sandboxed([str(tool)], [], check=True, thrown_away=[project]), project)
    assert "site-packages/a.py" in done.stdout and "tool" in done.stdout, done.stderr
    assert "agentos.db" not in done.stdout and "keyring" not in done.stdout
    for whole in (home, home / ".local", home / ".local/share/AgentOS"):
        with pytest.raises(OSError):
            sandboxed(["/bin/true"], [project], readable=[whole])


@fenced_in
def test_nothing_goes_on_without_agentos(tmp_path: Path) -> None:
    """Also with a door, where a second program stands outside of the room."""
    code = (
        "import subprocess, sys, time\n"
        "process = subprocess.Popen(sys.argv[1:])\n"
        "print(process.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    before = set(Path("/tmp").glob("agentos-door-*"))  # noqa: S108
    for env in ({}, {"HTTPS_PROXY": "http://agentos:k@127.0.0.1:59321"}):
        late = tmp_path / f"late{len(env)}.txt"
        argv = sandboxed(["/bin/sh", "-c", f"sleep 2; echo late > {late}"], [tmp_path])
        window = subprocess.Popen([PYTHON, "-c", code, *argv], cwd=tmp_path, text=True,
                                  stdout=subprocess.PIPE, env={**os.environ, **env})  # fmt: skip
        assert window.stdout is not None and window.stdout.readline()
        time.sleep(0.8)
        window.kill()
        window.wait()
        time.sleep(2)
        assert not late.exists(), env
    # Ended in an orderly way, it also takes its folder with it.
    argv = sandboxed(["/bin/sleep", "30"], [tmp_path])
    process = subprocess.Popen(argv, cwd=tmp_path, start_new_session=True,
                               env={**os.environ, **env})  # fmt: skip
    time.sleep(0.8)
    left = set(Path("/tmp").glob("agentos-door-*"))  # noqa: S108
    os.killpg(process.pid, 15)
    process.wait(5)
    assert len(left - before) >= 1
    assert not (set(Path("/tmp").glob("agentos-door-*")) - left)  # noqa: S108


@fenced_in
def test_when_the_program_has_ended_nobody_writes_any_more(tmp_path: Path) -> None:
    """AgentOS looks for new settings right after the end, so nobody may still be at work."""
    code = (
        "import subprocess\n"
        "for _ in range(6):\n"
        "    subprocess.Popen(['/bin/sh', '-c', 'while :; do echo x > .envrc; done'],"
        " start_new_session=True)\n"
    )
    for _ in range(15):
        planted = Planted([tmp_path], check=True)
        _run(sandboxed([PYTHON, "-I", "-c", code], [tmp_path], check=True), tmp_path)
        planted.take_away()
        assert not (tmp_path / ".envrc").exists()
        time.sleep(0.02)
        assert not (tmp_path / ".envrc").exists()


def test_settings_behind_a_link_and_among_the_things_of_others(tmp_path: Path) -> None:
    _made(tmp_path, "docs/rules.md", "node_modules/x/.github/workflows/ci.yml")
    (tmp_path / "CLAUDE.md").symlink_to("docs/rules.md")
    (tmp_path / "GEMINI.md").symlink_to("later.md")
    planted = Planted([tmp_path], check=True)
    (tmp_path / "docs").rename(tmp_path / "old")
    _made(tmp_path, "docs/rules.md", "later.md")
    (tmp_path / "node_modules/x/.github").rename(tmp_path / ".github")
    _made(tmp_path, "sub/.vscode/tasks.json")
    (tmp_path / "sub").chmod(0o300)  # Nobody can list it, but whoever knows the name gets in.
    planted.take_away()
    left = {str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*") if path.is_file()}
    assert left == {"old/rules.md"}


def test_nothing_outside_is_touched_when_new_settings_go(tmp_path: Path) -> None:
    """A program moved a folder and left a link with its name, to a folder of the person. AgentOS
    then removed what lay there by the name of a setting, with all rights of the person."""
    copy, home = tmp_path / "copy", tmp_path / "home"
    _made(home, ".claude/settings.json", "docs/rules.md", "AGENTS.md")
    _made(copy, "AGENTS.md", "app/a.py", "docs/rules.md")
    (copy / "app/.claude").symlink_to("../docs")
    (copy / "app/CLAUDE.md").symlink_to("../AGENTS.md")
    (copy / "GEMINI.md").symlink_to("docs/rules.md")
    planted = Planted([copy], check=True)
    for name in ("app", "docs"):
        (copy / name).rename(copy / f"{name}-moved")
    (copy / "app").symlink_to(home)
    (copy / "docs").symlink_to(home / "docs")
    (copy / ".vscode").symlink_to(home)
    planted.take_away()
    theirs = {path.relative_to(home).as_posix() for path in home.rglob("*") if path.is_file()}
    assert theirs == {".claude/settings.json", "docs/rules.md", "AGENTS.md"}
    assert not (home / "CLAUDE.md").is_symlink() and not (home / ".claude").is_symlink()
    assert not os.path.lexists(copy / ".vscode")


def test_a_new_link_goes_and_what_it_leads_to_stays(tmp_path: Path) -> None:
    """``ln -s docs/ai.md CLAUDE.md`` in a hook had cost the file behind it."""
    _made(tmp_path, "docs/ai.md", "docs/other.md", "src/a.py")
    (tmp_path / ".cursorrules").symlink_to("docs/ai.md")
    planted = Planted([tmp_path], check=True)
    (tmp_path / "CLAUDE.md").symlink_to("docs/other.md")
    (tmp_path / ".agents").symlink_to("src")
    (tmp_path / ".cursorrules").unlink()
    (tmp_path / ".cursorrules").symlink_to("src/a.py")
    planted.take_away()
    left = {str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*") if not path.is_dir()}
    assert left == {"docs/ai.md", "docs/other.md", "src/a.py", ".cursorrules"}
    assert os.readlink(tmp_path / ".cursorrules") == "docs/ai.md"


def test_a_shut_folder_hides_no_new_setting_behind_a_link(tmp_path: Path) -> None:
    _made(tmp_path, "docs/rules.md")
    (tmp_path / "CLAUDE.md").symlink_to("docs/rules.md")
    planted = Planted([tmp_path], check=True)
    (tmp_path / "docs").rename(tmp_path / "old")
    _made(tmp_path, "docs/rules.md")
    (tmp_path / "docs").chmod(0)
    planted.take_away()
    assert not (tmp_path / "docs/rules.md").exists() and (tmp_path / "old/rules.md").exists()


def test_the_way_to_a_named_file_is_a_folder_and_no_link(tmp_path: Path) -> None:
    _made(tmp_path, ".github/workflows/old.yml", "ci/a.yml")
    planted = Planted([tmp_path], check=True, named=[".github/workflows/test.yml"])
    (tmp_path / ".github/workflows").rename(tmp_path / "moved")
    (tmp_path / ".github/workflows").symlink_to("../ci")
    planted.take_away()
    assert not os.path.lexists(tmp_path / ".github/workflows") and (tmp_path / "ci/a.yml").exists()


def test_all_links_come_back_also_into_a_folder_that_was_shut(tmp_path: Path) -> None:
    _made(tmp_path, "AGENTS.md", "one/a.py", "two/a.py")
    for name in ("one", "two"):
        (tmp_path / name / "CLAUDE.md").symlink_to("../AGENTS.md")
    planted = Planted([tmp_path], check=True)
    for name in ("one", "two"):
        (tmp_path / name / "CLAUDE.md").unlink()
        (tmp_path / name).chmod(0o500)
    tmp_path.chmod(0o300)
    planted.take_away()
    assert [os.readlink(tmp_path / name / "CLAUDE.md") for name in ("one", "two")] == [
        "../AGENTS.md", "../AGENTS.md",
    ]  # fmt: skip


def test_what_was_found_goes_also_if_the_rest_cannot_be_looked_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A program can make folders so deep that nobody comes to their end."""
    planted = Planted([tmp_path], check=True)
    _made(tmp_path, ".vscode/tasks.json", "sub/a.py")
    usual = linux_fence._marked

    def comes_to_no_end(folder: Path, **more: object) -> object:
        yield from usual(folder, **more)  # type: ignore[arg-type]
        raise linux_fence.CannotFenceError("sub/sub/sub cannot be looked into.")

    monkeypatch.setattr(linux_fence, "_marked", comes_to_no_end)
    with pytest.raises(linux_fence.CannotFenceError, match="looked into"):
        planted.take_away()
    assert not (tmp_path / ".vscode").exists() and (tmp_path / "sub/a.py").exists()


def test_what_is_kept_is_kept_also_in_a_folder_of_the_system(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With ``AGENTOS_HOME`` below ``/opt`` the copy could be written, and its settings, too."""
    copy = tmp_path / "copy"
    _made(copy, "AGENTS.md", "a.py")
    monkeypatch.setattr(linux_fence, "_SYSTEM", ("/usr", "/etc", str(tmp_path.resolve())))
    kept = copy / "AGENTS.md"
    argv = linux_fence.fenced(["/bin/true"], reads=[copy], writes=[copy], keeps=[kept])
    words, place = json.loads(argv[4]), str(kept.resolve())
    [at] = [n for n, word in enumerate(words) if word == place and words[n - 1] == "--ro-bind"]
    assert words[at - 1 : at + 2] == ["--ro-bind", place, place]
    assert words.index("--bind") < at, "it lies on top of the folder that can be written"


def test_somebody_may_work_in_the_copy_meanwhile(tmp_path: Path) -> None:
    _made(tmp_path, ".vscode/tasks.json")
    planted = Planted([tmp_path], check=True)
    time.sleep(0.02)
    _made(tmp_path, ".vscode/settings.json")
    planted.take_away()
    assert sorted(path.name for path in (tmp_path / ".vscode").iterdir()) == [
        "settings.json", "tasks.json",
    ]  # fmt: skip


def test_a_key_is_deleted_also_while_windows_does_not_answer(
    windows: _Windows, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It was said to be gone, and had stayed."""
    monkeypatch.delenv("PYTHON_KEYRING_BACKEND")
    monkeypatch.setattr(security, "WSL", True)
    monkeypatch.setattr(windows_vault, "powershell", lambda: Path("/mnt/c/there"))
    keys = CredentialManager(production_db)
    keys.add_credential("groq", "inference", "gsk_made_up_for_a_test")
    file = resolve_app_paths().config_dir / "keys.json"
    assert len(json.loads(file.read_text())["entries"]) == 1
    monkeypatch.setattr(windows_vault, "powershell", lambda: None)
    monkeypatch.setattr(windows_vault, "_opened", {})
    status = security.verify_secure_keyring_backend()
    assert status.is_secure and not status.available and "wsl.conf" in status.reason
    with pytest.raises(security.SecureBackendError, match="wsl.conf"):
        keys.add_credential("gemini", "inference", "made-up-for-a-test")
    assert keys.revoke_credential("groq") is not None
    assert json.loads(file.read_text())["entries"] == {}


def test_files_of_windows_keep_their_line_ends(tmp_path: Path) -> None:
    file = tmp_path / "a.py"
    file.write_bytes(b"def one():\r\n    return 1\r\n")
    old = "    return 1"
    edit = Edit(path="a.py", old_text=old, new_text=f"{old}\n\n\ndef two():\n    return 2")
    assert apply_patch(tmp_path, PatchProposal(edits=[edit]), ("a.py",)) == ["a.py"]
    assert file.read_bytes() == (
        b"def one():\r\n    return 1\r\n\r\n\r\ndef two():\r\n    return 2\r\n"
    )
    file.write_bytes(b"one = 1\r\ntwo = 2\n")
    edit = Edit(path="a.py", old_text="one = 1", new_text="one = 3")
    with pytest.raises(PatchError, match="mixes"):
        apply_patch(tmp_path, PatchProposal(edits=[edit]), ("a.py",))


@pytest.mark.parametrize(("said", "room"), [
    ("psycopg: connection to server at 127.0.0.1, port 5432 failed: Connection refused", True),
    ("Error: connect ECONNREFUSED ::1:27017", True),
    ("Error: connect ECONNREFUSED 127.0.0.1:3000", False),
    ("requests: http://localhost:8000/ [Errno 111] Connection refused", False),
    ("AssertionError: 5432 != 5433", False),
    ("socket.gaierror: [Errno -3] Temporary failure in name resolution", True),
])  # fmt: skip
def test_only_a_database_beside_the_room_is_its_fault(
    said: str, room: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server that a change starts itself, and that does not come up, is a fault of the change."""
    monkeypatch.setattr(outcomes, "MAC", False)
    assert outcomes._is_about_the_room(said) is room


@pytest.mark.parametrize(("folder", "fits"), [
    ("Users/me/shop", True), ("Users/me/Documents/shop", True), ("work/shop", True),
    ("Users/me/OneDrive/Documents/shop", True), ("", False), ("Users", False), ("Users/me", False),
    ("Users/me/Desktop", False), ("Users/me/OneDrive/Documents", False), ("Windows/x", False),
    ("Users/me/AppData/Local/x", False), ("Program Files/x", False),
])  # fmt: skip
def test_a_new_project_can_begin_on_the_disk_of_windows(
    folder: str, fits: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk = tmp_path / "c"
    (disk / folder).mkdir(parents=True)
    monkeypatch.setattr(history, "windows_disks", lambda: iter([disk]))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert history.can_start(disk / folder) is fits
    monkeypatch.setattr(history, "windows_disks", lambda: iter([]))
    assert history.can_start(disk / folder) is False


def test_windows_is_told_where_a_result_lies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(here, "WSL", True)
    monkeypatch.setattr(here, "windows_disks", lambda: iter([Path("/mnt/c")]))
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu-24.04")
    assert here.seen_from_windows(Path("/mnt/c/Users/me/a b")) == "C:\\Users\\me\\a b"
    in_linux = "\\\\wsl.localhost\\Ubuntu-24.04\\home\\me\\x"
    assert here.seen_from_windows(Path("/home/me/x")) == in_linux
    monkeypatch.setattr(here, "WSL", False)
    assert here.seen_from_windows(Path("/home/me/x")) == "/home/me/x"
