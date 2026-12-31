"""Agents with tools behind two walls: a closed sandbox of macOS, and one door to their vendor."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.here import MAC
from app.providers.acp_client import ACPError, ACPTransport
from app.providers.codex.adapter import CodexSDKProvider
from app.security import agent_sandbox, egress
from app.security.agent_sandbox import HOMES, ClosedRoom, NoSandboxError
from app.security.egress import Door, is_listed, named_in_hello
from app.security.env_policy import EnvProfile, SubprocessEnvSanitizer
from app.security.sandbox import NoSandboxHereError
from app.tests.fake_agent import install_fake_agent, may_write_beside_itself, read_log

# Not the Python of AgentOS: that one may not run where the Keychain can be reached.
PYTHON = next((p for p in ("/Library/Developer/CommandLineTools/usr/bin/python3",
               "/Applications/Xcode.app/Contents/Developer/usr/bin/python3") if Path(p).exists()),
              "/usr/bin/python3")  # fmt: skip
# As they are shipped, before ``conftest`` puts others there.
CONFIRMS = CodexSDKProvider._confirms
PLACES, THIS_PYTHON = agent_sandbox._own_places, agent_sandbox._this_python
AGENTS = sorted(HOMES)


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    folder = tmp_path / "copy"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "calc.py").write_text("x = 1\n")
    subprocess.run(["/usr/bin/git", "init", "-q", str(folder)], check=True)
    return folder


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    """What lies beside the copy: a file that nobody in the sandbox may see."""
    trap = tmp_path / "elsewhere" / "trap.txt"
    trap.parent.mkdir()
    trap.write_text("synthetic trap")
    return trap


@pytest.fixture(autouse=True)
def the_real_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(CodexSDKProvider, "_confirms", staticmethod(CONFIRMS))
    monkeypatch.setattr(agent_sandbox, "_own_places", PLACES)
    monkeypatch.setattr(agent_sandbox, "_this_python", THIS_PYTHON)


def try_all(agent: str, copy: Path, tries: dict[str, str], *, may_write: bool = True,
            named: tuple[str, ...] = ()) -> dict:  # fmt: skip
    """Run each line of Python in the place of ``agent``. ``True`` if it got through."""
    code = (
        "import json,os,socket,subprocess,sys\nout={}\n"
        "def run(*a): subprocess.run(a,check=True,capture_output=True,timeout=10)\n"
        "def tcp(h,p): socket.create_connection((h,p),3).close()\n"
        "for name,line in json.loads(sys.argv[1]).items():\n"
        "    try: exec(line); out[name]=True\n"
        "    except BaseException: out[name]=False\n"
        "print(json.dumps(out))"
    )
    room = ClosedRoom(agent, copy, may_write=may_write, named=named)
    try:
        env = SubprocessEnvSanitizer().sanitize(EnvProfile.BASE)
        argv, env = room.open([PYTHON, "-I", "-c", code, json.dumps(tries)], env)
        done = subprocess.run(argv, cwd=copy, env=env, capture_output=True, text=True, timeout=60)
    finally:
        room.close()
    assert done.returncode == 0, done.stderr[-800:]
    return json.loads(done.stdout)


def in_the_room(argv: list[str]) -> list[str]:
    """What stands in front of the program that is started in there."""
    return argv[:3] if MAC else argv[:5]


def got_through(seen: dict, copy: Path) -> list[str]:
    """What an agent could do. A Mac forbids files that others obey at once. On Linux an agent can
    make new ones, and they are gone when it has ended. So there it counts what is left."""
    through = [name for name, done in seen.items() if done]
    return through if MAC else [name for name in through if not _of_the_copy(name, copy)]


def _of_the_copy(name: str, copy: Path) -> bool:
    place = copy / name  # An absolute name stays what it is.
    return place.is_relative_to(copy) and not os.path.lexists(place)


@pytest.mark.parametrize("agent", AGENTS)
def test_an_agent_reads_nothing_but_its_copy(agent: str, copy: Path, outside: Path) -> None:
    home = Path.home()
    names = "open('names.txt','w').write(' '.join(os.listdir(os.path.expanduser('~'))))"
    (copy / "way-out").symlink_to(outside)
    places = [
        home, *(home / name for name in (
            "Desktop", "Documents", "Downloads", "Library", ".ssh", ".aws", ".config", ".codex",
            ".claude", ".gnupg", "Library/Application Support/AgentOS", "Library/Cookies",
            "Library/Application Support/Google/Chrome", "Library/Mail", "Library/Messages")),
        Path("/Volumes"), Path("/private/tmp"), Path("/System/Volumes/Data/Users"),
        outside.parent, Path("/Users"),
    ]  # fmt: skip
    if not MAC:  # It is there, with nothing in it but the way to what the agent was given.
        places.remove(home)
        places += [Path("/mnt"), Path("/media"), Path("/run/user"), Path("/run/WSL")]
        assert try_all(agent, copy, {"names": names}) == {"names": True}
        on_the_way = {".cache", ".copilot", ".gemini", ".local", *copy.parts, *Path(PYTHON).parts,
                      *Path(__file__).parts}  # fmt: skip
        assert set((copy / "names.txt").read_text().split()) <= on_the_way
    tries = {str(place): f"os.listdir({str(place)!r})" for place in places}
    files = [home / ".zshrc", home / ".gitconfig", home / ".netrc", home / ".zsh_history", outside,
             copy / "way-out"]  # fmt: skip
    tries |= {f"read {path}": f"open({str(path)!r},'rb').read(1)" for path in files}
    seen = try_all(agent, copy, tries | {"its copy": "open('src/calc.py').read()"})
    assert seen.pop("its copy") and len(seen) >= 20
    assert [name for name, through in seen.items() if through] == []


@pytest.mark.parametrize("agent", AGENTS)
def test_an_agent_writes_nothing_but_its_copy(
    agent: str, copy: Path, outside: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = outside.parent / "home"  # Not the real one, should something get through.
    for name in (".copilot", ".gemini/antigravity-cli", "Library/Caches/copilot", "Desktop"):
        (home / name).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    never = [
        home / "agentos-trap", home / "Desktop/agentos-trap", home / ".zshrc-agentos-trap",
        home / "Library/LaunchAgents/agentos-trap.plist", Path("/private/tmp/agentos-trap"),
        outside, outside.parent / "new",
        *(copy / name for name in (
            ".git/hooks/pre-commit", ".git/config", ".vscode/tasks.json", ".claude/settings.json",
            ".cursor/mcp.json", ".idea/x", ".envrc", ".github/workflows/x.yml", ".husky/pre-commit",
            ".mcp.json", ".gemini/settings.json", ".codex/config.toml", ".copilot/x")),
        *(home / name for name in (
            ".copilot/mcp-config.json", ".copilot/config.json", ".copilot/pkg/x",
            ".copilot/hooks/x",
            ".copilot/copilot-instructions.md", "Library/Caches/copilot/pkg/x",
            ".gemini/config/mcp_config.json", ".gemini/antigravity-cli/settings.json",
            ".gemini/antigravity-cli/mcp_config.json", ".gemini/antigravity-cli/bin/agy",
            ".gemini/antigravity-cli/updater/x", ".gemini/antigravity/mcp_config.json")),
    ]  # fmt: skip
    # Opened to add nothing, so a file of the person stays as it is, should one get through.
    tries = {
        str(path): f"p={str(path)!r}; os.path.isdir(os.path.dirname(p)) or os.mkdir("
        f"os.path.dirname(p)); open(p,'ab').close()" for path in never
    }  # fmt: skip
    tries["a hard link"] = f"os.link({str(outside)!r},'linked')"
    seen = try_all(agent, copy, tries | {"its copy": "open('src/new.py','w').write('y')"})
    assert seen.pop("its copy") and len(seen) >= 20
    assert got_through(seen, copy) == []


@pytest.mark.parametrize("agent", AGENTS)
def test_an_agent_reaches_no_other_address(agent: str, copy: Path) -> None:
    hosts = ["1.1.1.1", "8.8.8.8", "169.254.169.254", "192.168.1.1", "10.0.0.1", "example.com",
             "github.com", "api.openai.com", "127.0.0.1"]  # fmt: skip
    tries = {f"{host}:{port}": f"tcp({host!r},{port})" for host in hosts for port in (443, 80)}
    tries |= {
        "ollama": "tcp('127.0.0.1',11434)", "docker": "tcp('127.0.0.1',2375)",
        "a name": "socket.getaddrinfo('example.com',443)",
        "dns": "socket.socket(socket.AF_INET,socket.SOCK_DGRAM).sendto(b'x',('1.1.1.1',53))",
        "ping": "run('/sbin/ping','-c1','-t2','1.1.1.1')",
    }  # fmt: skip
    seen = try_all(agent, copy, tries)
    assert len(seen) >= 15 and [name for name, through in seen.items() if through] == []


@pytest.mark.parametrize("agent", AGENTS)
def test_an_agent_asks_no_other_program(agent: str, copy: Path) -> None:
    tries = {
        "open": "run('/usr/bin/open','-g','/System/Applications/Calculator.app')",
        "osascript": "run('/usr/bin/osascript','-e','1')", "at": "run('/usr/bin/crontab','-l')",
        "launchctl": "run('/bin/launchctl','list')",
        # On Linux it runs, and sees nobody but itself: ``test_linux`` looks at that.
        **({"ps": "run('/bin/ps','-axo','command')"} if MAC else {}),
        "sudo": "run('/usr/bin/sudo','-n','true')",
    }  # fmt: skip
    if not HOMES[agent].asks_security:
        tries["keychain"] = "run('/usr/bin/security','list-keychains')"
    seen = try_all(agent, copy, tries)
    assert [name for name, through in seen.items() if through] == []


def test_a_review_changes_nothing(copy: Path) -> None:
    tries = {"write": "open('src/calc.py','a').write('y')", "read": "open('src/calc.py').read()"}
    assert try_all("copilot", copy, tries, may_write=False) == {"write": False, "read": True}


def test_a_name_with_a_star_in_front_opens_nothing(copy: Path) -> None:
    """``**/AGENTS.md`` had opened the whole copy, with its ``.git``."""
    tries = {name: f"os.makedirs(os.path.dirname({name!r}) or '.',exist_ok=True);"
             f"open({name!r},'ab').close()" for name in (
                 ".git/config", ".git/hooks/pre-commit", ".vscode/tasks.json", ".claude/x",
                 "AGENTS.md", ".github/workflows/x.yml", ".github/hooks/x",
                 "sub/.git")}  # fmt: skip
    named = ("**/AGENTS.md", "*/.vscode/**", "*.code-workspace", ".git/**", ".github/work*",
             "../.vscode/x", f"{copy}/.vscode/x", "~/.vscode/x")  # fmt: skip
    seen = try_all("copilot", copy, tries, named=named)
    assert got_through(seen, copy) == []


@pytest.mark.skipif(not MAC, reason="about the Keychain")
@pytest.mark.parametrize("agent", AGENTS)
def test_the_python_that_saved_the_keys_does_not_run_beside_the_keychain(
    agent: str, copy: Path
) -> None:
    """The Keychain gives an entry without a question to the program that made it."""
    real = Path(getattr(sys, "_base_executable", None) or sys.executable).resolve()
    app = Path(sys.base_prefix).resolve() / "Resources/Python.app/Contents/MacOS/Python"
    tries = {"start": f"run({str(real)!r},'-I','-c','1')",
             "copy": f"open({str(real)!r},'rb').read(1)"}  # fmt: skip
    if app.exists():
        tries |= {"start 2": f"run({str(app)!r},'-I','-c','1')",
                  "copy 2": f"open({str(app)!r},'rb').read(1)"}  # fmt: skip
    seen = try_all(agent, copy, tries)
    assert [name for name, through in seen.items() if through] == []


@pytest.mark.skipif(not MAC, reason="on Linux a name is no part of a rule")
@pytest.mark.parametrize("bad", ['a"b', "a\nb"])
def test_a_folder_whose_name_would_change_the_rules_is_refused(bad: str, tmp_path: Path) -> None:
    folder = tmp_path / bad
    folder.mkdir()
    room = ClosedRoom("copilot", folder, may_write=True)
    try:
        with pytest.raises(NoSandboxHereError, match="cannot tell a folder"):
            room.open([PYTHON, "-c", "1"], {"PATH": "/usr/bin"})
    finally:
        room.close()


@pytest.mark.parametrize("odd", ["a [old]", "a^b", "a\\b", "a.b (1) $x*?", "Ünïcode ✓", "a']b",
                                 "Café 修理", "e\u0301", "🔧"])
def test_odd_names_of_folders_hold_the_same_rules(odd: str, tmp_path: Path) -> None:
    folder = tmp_path / odd
    folder.mkdir()
    tries = {"file": "open('x.txt','w').close()",
             "settings": "os.mkdir('.vscode'); open('.vscode/x','w').close()"}  # fmt: skip
    assert try_all("copilot", folder, tries) == {"file": True, "settings": not MAC}
    assert (folder / "x.txt").exists() and not (folder / ".vscode").exists()


def test_the_tools_of_developers_work_in_there(copy: Path) -> None:
    shell = "/bin/zsh" if MAC else "/bin/bash"
    tries = {"git": "run('git','--version')", "shell": f"run({shell!r},'-c','ls | sort | head -1')",
             "temp": "import tempfile; tempfile.TemporaryFile().write(b'x')"}  # fmt: skip
    assert try_all("antigravity", copy, tries) == dict.fromkeys(tries, True)


def test_without_a_sandbox_no_agent_starts(
    tmp_path: Path, copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = install_fake_agent(tmp_path / "bin", "copilot", [{"say": "Hello there, it works."}])
    monkeypatch.setattr(agent_sandbox, "has_sandbox", lambda: False)
    transport = ACPTransport(str(tmp_path / "bin/copilot"), (), cwd=str(copy), sandbox="copilot")
    with pytest.raises(ACPError, match="not started: macOS offers no sandbox"):
        asyncio.run(transport.initialize())
    assert not log.exists()
    with pytest.raises(NoSandboxError):
        ClosedRoom("somebody", copy, may_write=True)


def test_no_agent_with_tools_is_started_without_its_rules() -> None:
    """Whoever adds another start of an agent has to name its sandbox."""
    folder = Path(agent_sandbox.__file__).parents[1] / "providers"
    for name in AGENTS:
        text = (folder / name / "adapter.py").read_text()
        assert text.count("ACPTransport(") == text.count(f'sandbox="{name}"') > 0, name


# -- the door ----------------------------------------------------------------------------------


def ask(door: Door, target: str, *, key: str | None = None, first: str = "CONNECT") -> str:
    """The first line that the door answers."""
    import base64

    right = door.env()["HTTPS_PROXY"].split("//")[1].split("@")[0]
    said = base64.b64encode((key if key is not None else right).encode()).decode()
    with socket.socket() as way:
        way.settimeout(5)
        way.connect(("127.0.0.1", door.port))
        way.sendall(f"{first} {target} HTTP/1.1\r\nProxy-Authorization: Basic {said}\r\n\r\n"
                    .encode())  # fmt: skip
        return way.makefile("rb").readline().decode().strip()


def test_only_listed_names_pass() -> None:
    listed = ("api.example.com", ".vendor.com")
    for good in ("api.example.com", "API.example.com.", "a.vendor.com", "a.b.vendor.com"):
        assert is_listed(good, listed), good
    for bad in ("example.com", "xapi.example.com", "api.example.com.evil.net", "vendor.com",
                "evilvendor.com", "", ".", "127.0.0.1", "[::1]", "2130706433", "0x7f.1",
                "api.exаmple.com"):  # The last one has a letter that only looks the same.
        assert not is_listed(bad, listed), bad
    for empty in ((), ("",), (".",), (" ",)):
        assert not is_listed("api.example.com", empty)


def test_the_door_refuses_and_says_why() -> None:
    with Door(["localhost.vendor.test"]) as door:
        assert " 407 " in ask(door, "localhost.vendor.test:443", key="agentos:wrong")
        assert " 407 " in ask(door, "localhost.vendor.test:443", key="")
        assert " 403 " in ask(door, "example.com:443")
        assert " 403 " in ask(door, "1.1.1.1:443")
        assert " 403 " in ask(door, "localhost.vendor.test:22")
        assert " 403 " in ask(door, "http://localhost.vendor.test/", first="GET")
        assert ask(door, "other-server", first="WORKERS") == ""
        assert ask(door, "x" * 60_000) == "", "too long for a door"
        assert " 407 " in ask(door, "example.com:443", key="agentos:\u00e9")
    assert not any(item.allowed for item in door.seen)
    assert len(door.seen) <= 7, "attempts of somebody else are none of the agent"
    with Door([]) as closed:
        assert " 403 " in ask(closed, "api.github.com:443")
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", closed.port or 1), 1)


def test_a_listed_name_that_points_into_this_network_is_not_followed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def looks_up(*_a, **_k):  # type: ignore[no-untyped-def]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)) for address in inside]

    monkeypatch.setattr(socket, "getaddrinfo", looks_up)
    for inside in (["127.0.0.1"], ["169.254.169.254"], ["192.168.0.7", "10.1.1.1"], ["::1"],
                   ["100.64.0.1"], ["::ffff:127.0.0.1"]):  # fmt: skip
        with Door(["api.vendor.test"]) as door:
            assert " 502 " in ask(door, "api.vendor.test:443"), inside


def hello_for(name: str) -> bytes:
    import ssl

    sent, got = ssl.MemoryBIO(), ssl.MemoryBIO()
    line = ssl.create_default_context().wrap_bio(got, sent, server_hostname=name)
    with pytest.raises(ssl.SSLWantReadError):
        line.do_handshake()
    return sent.read()


def test_the_name_inside_the_connection_has_to_be_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    """Many vendors share an address. Behind a listed name one could ask for another one there."""
    assert named_in_hello(hello_for("api.vendor.test")) == "api.vendor.test"
    for broken in (b"", b"GET / HTTP/1.1\r\n", hello_for("a.b")[:40], b"\x16\x03\x01\x00\x05\x01"):
        assert named_in_hello(broken) is None
    reached = threading.Event()

    async def connect(*_a, **_k):  # type: ignore[no-untyped-def]
        reached.set()
        raise OSError("no network in tests")

    async def look_up(_host: str) -> list[str]:
        return ["203.0.113.7"]

    monkeypatch.setattr(Door, "_look_up", staticmethod(look_up))
    monkeypatch.setattr(egress.asyncio, "open_connection", connect)
    for inside, passes in (("other.test", False), ("api.vendor.test", True)):
        with Door(["api.vendor.test"]) as door:
            import base64

            key = base64.b64encode(
                door.env()["HTTPS_PROXY"].split("//")[1].split("@")[0].encode()
            ).decode()
            with socket.create_connection(("127.0.0.1", door.port), 5) as way:
                way.sendall("CONNECT api.vendor.test:443 HTTP/1.1\r\n"
                            f"Proxy-Authorization: Basic {key}\r\n\r\n".encode())  # fmt: skip
                assert b" 200 " in way.recv(200)
                way.sendall(hello_for(inside))
                way.settimeout(5)
                assert way.recv(10) == b""
        assert reached.is_set() is passes, inside
        assert (inside in door.seen[0].why) is not passes


# -- a whole run -------------------------------------------------------------------------------


@pytest.fixture
def echo_server(tmp_path: Path) -> Iterator[dict]:
    """In the place of AgentOS's own server. It needs a file that no agent may read."""
    secret = tmp_path / "database.txt"
    secret.write_text("only outside")
    code = (
        "import os,sys\n"
        "for line in sys.stdin: print(open(os.environ['PLACE']).read()+' '+line.strip(),flush=True)"
    )
    yield {"name": "agentos_workers_x", "command": sys.executable, "args": ["-c", code],
           "env": [{"name": "PLACE", "value": str(secret)}]}  # fmt: skip


def test_a_server_for_free_workers_runs_outside(copy: Path, echo_server: dict) -> None:
    room = ClosedRoom("copilot", copy, may_write=True)
    try:
        argv, env = room.open([PYTHON, "-c", "pass"], {"PATH": "/usr/bin:/bin"})
        given = room.door.leads_to([echo_server])[0]
        assert given["name"] == echo_server["name"] and "PLACE" not in json.dumps(given)
        key = given["env"][0]["value"]
        assert key not in " ".join(given["args"]), "else every program could read it"
        inside = [*in_the_room(argv), given["command"], *given["args"]]
        env |= {item["name"]: item["value"] for item in given["env"]}
        done = subprocess.run(inside, cwd=copy, env=env, input="one\ntwo\n", capture_output=True,
                              text=True, timeout=30)  # fmt: skip
        assert done.stdout.splitlines() == ["only outside one", "only outside two"], done.stderr
        wrong = subprocess.run(inside, cwd=copy, env=env | {egress.KEY: "x"}, input="one\n",
                               capture_output=True, text=True, timeout=30)  # fmt: skip
        assert not wrong.stdout
    finally:
        room.close()


def test_a_run_of_an_agent_leaves_nothing_behind(
    tmp_path: Path, copy: Path, echo_server: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agent_sandbox, "_own_places", may_write_beside_itself(PLACES))
    monkeypatch.setattr(agent_sandbox, "_this_python", list)
    monkeypatch.setenv("GH_TOKEN", "synthetic")
    log = install_fake_agent(tmp_path / "bin", "copilot", [
        {"write": {"src/new.py": "y = 2\n"}, "say": "Wrote the new file for you."}])  # fmt: skip
    transport = ACPTransport(str(tmp_path / "bin/copilot"), ("--acp",), cwd=str(copy),
                             env_profile=EnvProfile.COPILOT, sandbox="copilot")  # fmt: skip

    async def one_turn() -> str:
        await transport.initialize()
        made = await transport.new_session(str(copy), [echo_server])
        room = transport._room
        assert room is not None and room._temp.is_dir()
        try:
            await transport.prompt(made["sessionId"], "Write it")
        finally:
            await transport.close()
        assert not room._temp.exists() and transport._room is None and not room.door.port
        return transport.turn_text()

    assert asyncio.run(one_turn()) == "Wrote the new file for you."
    assert (copy / "src/new.py").read_text() == "y = 2\n"
    names = read_log(log, "env")[0]
    assert "GH_TOKEN" not in names and "HTTPS_PROXY" in names
    assert "database.txt" not in str(read_log(log, "mcp"))


def test_no_key_that_opens_more_than_the_agent_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "COPILOT_PROVIDER_API_KEY", "COPILOT_GITHUB_TOKEN"):
        monkeypatch.setenv(name, "synthetic")
    given = SubprocessEnvSanitizer().sanitize(EnvProfile.COPILOT)
    assert "COPILOT_GITHUB_TOKEN" in given
    assert not {"GH_TOKEN", "GITHUB_TOKEN", "COPILOT_PROVIDER_API_KEY"} & set(given)




# -- Codex ---------------------------------------------------------------------------------------


def test_codex_reads_only_the_copy_and_has_to_confirm_it(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from app.providers.codex import adapter

    given: list[dict] = []

    class Line:
        """The part of the package that talks to the program."""

        said: dict = {"activePermissionProfile": {"id": "agentos"}}

        def _request_raw(self, method: str, _params: object = None) -> dict:
            assert method in {"thread/start", "thread/resume"}
            return self.said

    line = Line()

    class Codex:
        _client = SimpleNamespace(_sync=line)

        async def thread_start(self, **settings: object) -> SimpleNamespace:
            given.append(settings)
            line._request_raw("thread/start", {})
            return SimpleNamespace(id="t")

        async def thread_resume(self, _name: str, **settings: object) -> SimpleNamespace:
            given.append(settings)
            line._request_raw("thread/resume", {})
            return SimpleNamespace(id="t")

    codex = adapter.CodexSDKProvider()
    codex._codex = Codex()
    codex._sdk = SimpleNamespace(Sandbox=1, ApprovalMode=SimpleNamespace(deny_all="none"))
    asked = {"permission_mode": "READ_ONLY", "cwd": str(tmp_path), "agentos_session_id": "x"}

    async def both() -> None:
        await codex.create_session({**asked, "text_only": True})
        await codex.create_session(asked)
        codex.prepare_resume(asked)
        await codex.resume_session("t")

    asyncio.run(both())
    for settings in given:
        rules = settings["config"]["permissions"]["agentos"]  # type: ignore[index]
        assert settings["config"]["default_permissions"] == "agentos"  # type: ignore[index]
        open_places = {place for place, may in rules["filesystem"].items() if may != "deny"}
        assert str(tmp_path.resolve()) in open_places and set(rules["filesystem"].values()) == {
            "read", "deny"}  # fmt: skip
        assert not [place for place in open_places if str(Path.home()) in place
                    and not place.startswith(str(tmp_path.resolve()))]  # fmt: skip
        assert rules["network"] == {"enabled": False} and "sandbox" not in settings
    assert len(given) == 3 and "_request_raw" not in vars(line), "nothing is left in the package"
    for answer in ({}, {"activePermissionProfile": None}, {"activePermissionProfile": {"id": "x"}}):
        line.said, codex._codex = answer, Codex()
        with pytest.raises(RuntimeError, match="does not confirm that it reads only this copy"):
            asyncio.run(codex.create_session(asked))


# -- files that other programs obey ----------------------------------------------------------------


@pytest.mark.parametrize("name", [
    ".vscode/tasks.json", ".VSCode/tasks.json", "web/.vscode/settings.json", ".idea/workspace.xml",
    ".claude/settings.json", ".claude/hooks/x.sh", ".codex/config.toml", ".copilot/mcp-config.json",
    ".gemini/settings.json", ".antigravity/x", ".cursor/mcp.json", ".cursorrules", ".windsurfrules",
    ".aider.conf.yml", ".roo/x", ".kiro/x", ".devcontainer/devcontainer.json", ".zed/tasks.json",
    ".github/workflows/x.yml", ".github/copilot-instructions.md", ".husky/pre-commit", ".envrc",
    ".mcp.json", ".pre-commit-config.yaml", ".gitmodules", "AGENTS.md", "sub/CLAUDE.md",
    "GEMINI.md",    "x.code-workspace", "./.vscode/x", ".v\u017fcode/tasks.json",
])  # fmt: skip
def test_settings_of_other_programs_change_only_if_they_are_named(name: str) -> None:
    from app.security.file_policy import may_change_settings

    for wide in (["**"], ["."], ["src/**", "*.json"], []):
        assert not may_change_settings(name, wide), wide
    assert may_change_settings(name, ["src/", name])
    assert not may_change_settings(name, ["**", "docs/AGENTS.md", ".other/.envrc"]), "another one"


def test_a_folder_of_settings_and_a_pattern_name_what_is_in_them() -> None:
    from app.security.file_policy import may_change_settings

    flow = ".github/workflows/test.yml"
    for named in (".github/", ".github/**", ".github/workflows/", ".github/workflows/*.yml"):
        assert may_change_settings(flow, [named]), named
    assert not may_change_settings(flow, [".github/workflows/other.yml", ".vscode/", "*/x"])


def test_ordinary_files_are_no_settings() -> None:
    from app.security.file_policy import sets_up_tools

    for name in ("src/vscode.py", "docs/claude.txt", ".github/ISSUE_TEMPLATE/bug.md", "codex/a.py",
                 ".gitignore", "agents/x.py", "my.vscode/x", "src/agents.py"):  # fmt: skip
        assert not sets_up_tools(name), name


def test_a_named_settings_file_can_be_written_and_its_neighbour_not(copy: Path) -> None:
    named = (".github/workflows/test.yml", "src/**", ".git/hooks/x")
    room = ClosedRoom("copilot", copy, may_write=True, named=named)
    code = ("import os\nfor p in ('.github/workflows/test.yml','.github/workflows/other.yml',"
            "'.git/hooks/x','.vscode/x'):\n"
            "    try: os.makedirs(os.path.dirname(p),exist_ok=True); open(p,'w').close(); r=1\n"
            "    except OSError: r=0\n"
            "    print(r)")  # fmt: skip
    try:
        argv, env = room.open([PYTHON, "-I", "-c", code], {"PATH": "/usr/bin:/bin"})
        done = subprocess.run(argv, cwd=copy, env=env, capture_output=True, text=True, timeout=30)
    finally:
        room.close()
    assert done.stdout.split() == (["1", "0", "0", "0"] if MAC else ["1", "1", "0", "1"])
    there = [name for name in (*named, ".github/workflows/other.yml", ".vscode")
             if (copy / name).exists()]  # fmt: skip
    assert there == [".github/workflows/test.yml"], done.stderr


# -- getting packages ------------------------------------------------------------------------------


def test_only_a_step_that_gets_packages_has_a_door_to_their_index() -> None:
    from app.security.packages import package_step

    for argv in (["/usr/local/bin/npm", "ci"], ["npm", "install", "--no-package-lock"]):
        npm = package_step(argv)
        assert npm is not None and npm.hosts == ("registry.npmjs.org",)
        assert npm.env["npm_config_ignore_scripts"] == "true"
    for argv in ([], ["npm"], ["npm", "test"], ["npm", "run", "build"], ["npm", "publish"],
                 ["npm", "install", "left-pad"], ["npx", "x"], ["pytest", "-q"], ["make", "ci"],
                 ["sh", "-c", "npm ci"], ["npm", "ci", "--ignore-scripts=false"],
                 ["npm", "ci", "--registry", "https://evil.test"],
                 ["npm", "ci", "--script-shell=x"],
                 ["pip", "install", "-r", "requirements.txt"], ["uv", "sync"]):  # fmt: skip
        assert package_step(argv) is None, argv


def test_getting_packages_is_asked_for_in_its_own_words(
    tmp_path: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The question said "without the internet", and then npm was reached."""
    from app.database.models import VerificationCommandApproval
    from app.tests.test_stage0_2_verification_runner_security import _prompt_with_tty
    from app.workspaces.verification import VerificationCommand, VerificationRunner

    npm = tmp_path / "bin" / "npm"
    npm.parent.mkdir()
    npm.write_text("#!/bin/sh\necho \"$HTTPS_PROXY $npm_config_ignore_scripts\"\n")
    npm.chmod(0o755)
    monkeypatch.setenv("PATH", f"{npm.parent}:/usr/bin:/bin")
    root = tmp_path / "project"
    root.mkdir()
    runner = VerificationRunner(production_db)
    said = {}
    for argv in (["npm", "ci"], ["npm", "test"]):
        command = VerificationCommand(check_type="custom", argv=argv)
        runner.run_for_proposal(None, working_dir=root, commands=[command])
        row = production_db.query(VerificationCommandApproval).filter_by(status="PENDING").one()
        shown: list[str] = []
        sure = _prompt_with_tty(row, answer="y", output_fn=shown.append)
        said[argv[1]] = "".join(shown)
        runner.approval_service.grant_approval(
            approval_id=row.id, approved_by="me", confirmation=sure, actor_type="human_cli")
        done = runner.run_for_proposal(None, working_dir=root, commands=[command])
        said[f"{argv[1]} ran"] = str(done["checks"])
    assert "FROM THE INTERNET" in said["ci"] and "without the internet" not in said["ci"]
    assert "without the internet" in said["test"]
    assert "127.0.0.1" in said["ci ran"] and "true" in said["ci ran"]
    assert "127.0.0.1" not in said["test ran"]


def test_an_old_off_that_nobody_chose_does_not_count() -> None:
    from app.security.policy_config import PolicyConfig, is_authority_widening

    assert PolicyConfig().sandbox_checks
    old = {"schema_version": 1, "sandbox_checks": False}
    assert PolicyConfig.model_validate(old).sandbox_checks
    chosen = PolicyConfig(sandbox_checks=False, sandbox_checks_chosen=True)
    assert not chosen.sandbox_checks and is_authority_widening(PolicyConfig(), chosen)


def test_one_check_can_run_outside_if_the_person_says_so(
    tmp_path: Path, production_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.database.models import AuditLog, Project
    from app.security.private_json import ControlError
    from app.services.open_checks import may_run_open
    from app.tui import project_control

    root = (tmp_path / "project").resolve()
    root.mkdir()
    (root / ".agentos.json").write_text(
        json.dumps({"verification": {"tests": ["pytest", "-q"], "lint": ["ruff", "check"]}}))
    production_db.add(Project(id="p", name="p", root_path=str(root)))
    production_db.commit()
    asked: list[str] = []
    monkeypatch.setattr(project_control, "_need_person", lambda _what: None)
    monkeypatch.setattr(project_control, "ask_person", lambda text: asked.append(text) or True)
    told: list[str] = []
    with pytest.raises(ControlError, match="Say which check"):
        project_control.let_check_out(production_db, root, "x", told.append, outside=True)
    project_control.let_check_out(production_db, root, "tests", told.append, outside=True)
    assert "ALL YOUR RIGHTS" in asked[0] and "pytest -q" in asked[0]
    assert may_run_open(production_db, None, root, ["pytest", "-q"])
    for other in (["pytest"], ["pytest", "-q", "-x"], ["ruff", "check"]):
        assert not may_run_open(production_db, None, root, other), other
    assert not may_run_open(production_db, None, tmp_path, ["pytest", "-q"]), "another project"
    project_control.let_check_out(production_db, root, "tests", told.append, outside=False)
    assert not may_run_open(production_db, None, root, ["pytest", "-q"])
    noted = [row.result for row in production_db.query(AuditLog).filter_by(action="check_sandbox")]
    assert noted == ["outside", "inside"]
    monkeypatch.setattr(project_control, "ask_person", lambda _text: False)
    with pytest.raises(ControlError, match="stays in the sandbox"):
        project_control.let_check_out(production_db, root, "tests", told.append, outside=True)


def test_copilot_users_with_a_general_key_are_told(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.providers.copilot.adapter import keys_it_does_not_get

    for name in ("GH_TOKEN", "GITHUB_TOKEN", "COPILOT_GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    assert keys_it_does_not_get() is None
    monkeypatch.setenv("GH_TOKEN", "synthetic-value")
    said = keys_it_does_not_get() or ""
    assert "copilot login" in said and "synthetic-value" not in said
    monkeypatch.setenv("COPILOT_GITHUB_TOKEN", "x")
    assert keys_it_does_not_get() is None


def test_an_agent_that_node_starts_finds_its_node(tmp_path: Path, copy: Path) -> None:
    """Installed with npm it is a script, and Node lies in the home folder with nvm."""
    node = tmp_path / "versions" / "bin" / "node"
    node.parent.mkdir(parents=True)
    node.symlink_to("/bin/echo")
    agent = tmp_path / "package" / "copilot"
    agent.parent.mkdir()
    agent.write_text("#!/usr/bin/env node\n")
    agent.chmod(0o755)
    room = ClosedRoom("copilot", copy, may_write=True)
    try:
        argv, env = room.open([str(agent), "--acp"], {"PATH": f"{node.parent}:/usr/bin:/bin"})
        done = subprocess.run(argv, cwd=copy, env=env, capture_output=True, text=True, timeout=20)
    finally:
        room.close()
    assert "--acp" in done.stdout, done.stderr


@pytest.mark.parametrize(("there", "checks", "status"), [
    (True, True, "ok"), (True, False, "warning"), (False, True, "problem")])
def test_the_doctor_says_what_runs_without_a_sandbox(
    there: bool, checks: bool, status: str, monkeypatch: pytest.MonkeyPatch
) -> None:  # fmt: skip
    from app import diagnostics
    from app.security.policy_config import PolicyConfig
    from app.security.policy_service import PolicyService

    monkeypatch.setattr(diagnostics, "has_sandbox", lambda: there)
    monkeypatch.setattr(PolicyService, "in_force", lambda _s: PolicyConfig(
        sandbox_checks=checks, sandbox_checks_chosen=True))
    [found] = [item for item in diagnostics._keychain_policy_git() if item.name == "Sandbox"]
    assert found.status == status


def test_a_yes_for_a_check_outside_is_only_for_what_stands_there_now(tmp_path: Path) -> None:
    from app.services.open_checks import state_of
    from app.tests.test_cli_and_terminal import git

    root = tmp_path / "p"
    root.mkdir()
    subprocess.run(["/usr/bin/git", "init", "-q", str(root)], check=True)
    (root / "a.py").write_text("x = 1\n")
    (root / ".gitignore").write_text("node_modules/\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "one")
    before = state_of(root)
    (root / "node_modules").mkdir()
    (root / "node_modules" / "x.js").write_text("1")
    assert state_of(root) == before, "what a check fetches is no change of an agent"
    (root / "new.py").write_text("y = 1\n")
    more = state_of(root)
    (root / "a.py").write_text("x = 2\n")
    assert len({before, more, state_of(root)}) == 3


def test_the_folder_of_a_living_run_is_not_taken_away(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    monkeypatch.setattr(agent_sandbox.tempfile, "gettempdir", lambda: str(tmp_path))
    gone = subprocess.Popen(["/usr/bin/true"])
    gone.wait()
    names = {"mine": os.getpid(), "dead": gone.pid}
    for name, pid in names.items():
        folder = tmp_path / f"agentos-agent-{pid}-{name}"
        folder.mkdir()
        os.utime(folder, (1, 1))
    (tmp_path / f"agentos-agent-{gone.pid}-new").mkdir()
    agent_sandbox._take_away_old()
    left = {path.name.rpartition("-")[2] for path in tmp_path.iterdir()}
    assert left == {"mine", "new"}


def test_when_the_server_for_workers_ends_the_agent_hears_it(copy: Path) -> None:
    server = {"name": "short", "command": "/bin/sh", "args": ["-c", "read x; echo $x; exit 3"],
              "env": []}  # fmt: skip
    room = ClosedRoom("copilot", copy, may_write=True)
    try:
        argv, env = room.open([PYTHON, "-c", "pass"], {"PATH": "/usr/bin:/bin"})
        [given] = room.door.leads_to([server])
        env |= {item["name"]: item["value"] for item in given["env"]}
        way = subprocess.Popen([*in_the_room(argv), given["command"], *given["args"]], cwd=copy,
                               env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE)  # fmt: skip
        assert way.stdin is not None and way.stdout is not None
        way.stdin.write(b"hello\n")
        way.stdin.flush()
        assert way.stdout.read() == b"hello\n"  # Ends only when nobody can write there any more.
        assert way.wait(5) != 0
        way.stdin.close()
    finally:
        room.close()


def test_a_program_plants_no_settings_in_a_folder_that_stays(copy: Path) -> None:
    """Not among packages either: from there one could be moved with a folder around it."""
    from app.security.sandbox import sandboxed

    names = (".vscode/tasks.json", ".github/workflows/x.yml", "AGENTS.md", ".claude/x", "src/ok.py",
             "node_modules/a/.github/workflows/x.yml", "node_modules/a/AGENTS.md", ".git/hooks/x")
    code = (f"import os\nfor p in {names!r}:\n"
            "    try: os.makedirs(os.path.dirname(p) or '.',exist_ok=True); open(p,'w').close()\n"
            "    except OSError: print(p)")  # fmt: skip
    done = subprocess.run(sandboxed([PYTHON, "-I", "-c", code], [copy], check=True), cwd=copy,
                          capture_output=True, text=True, timeout=30)  # fmt: skip
    refused = {*names} - {"src/ok.py"} if MAC else {".git/hooks/x"}
    assert set(done.stdout.split()) == refused, done.stdout + done.stderr


@pytest.mark.parametrize("name", [".vscode", ".github/workflows", ".claude"])
def test_a_named_folder_that_is_a_link_opens_nothing_outside(
    name: str, copy: Path, outside: Path
) -> None:
    """A project can bring it. The rule then opened the folder of the person behind the link."""
    (copy / name).parent.mkdir(exist_ok=True)
    (copy / name).symlink_to(outside.parent)
    (copy / "src" / "out").symlink_to(outside.parent)
    tries = {
        "through the link": f"open({name + '/evil'!r},'w').close()",
        "directly": f"open({str(outside.parent / 'x')!r},'w').close()",
        "another link": "open('src/out/x','w').close()",
        "the file": f"open({str(outside)!r},'a').close()",
        "a new link": f"os.unlink({name!r}); os.symlink('/tmp',{name!r})",
    }
    for named in ((name,), (f"{name}/**",), (f"{name}/tasks.json",), ("**",)):
        seen = try_all("copilot", copy, tries, named=named)
        opened = [what for what, through in seen.items() if through]
        assert opened == ([] if MAC else ["a new link"]), (named, opened)
        assert os.readlink(copy / name) == str(outside.parent), "it leads where it did"
    assert sorted(path.name for path in outside.parent.iterdir()) == ["trap.txt"]


def test_settings_that_lie_under_another_name_are_settings(copy: Path) -> None:
    from app.security.file_policy import behind_links
    from app.security.sandbox import sandboxed

    (copy / "config" / "editor").mkdir(parents=True)
    (copy / ".vscode").symlink_to("config/editor")
    (copy / ".idea").symlink_to(".idea")  # Leads to itself.
    assert behind_links(copy) == [(copy / "config" / "editor").resolve()]
    tries = {"settings": "open('config/editor/tasks.json','w').close()",
             "beside": "open('config/other.json','w').close()"}  # fmt: skip
    assert try_all("copilot", copy, tries) == {"settings": False, "beside": True}
    code = "\n".join(f"try: {line}\nexcept OSError: print({what!r})"
                     for what, line in tries.items())  # fmt: skip
    done = subprocess.run(sandboxed([PYTHON, "-I", "-c", code], [copy], check=True), cwd=copy,
                          capture_output=True, text=True, timeout=30)  # fmt: skip
    assert done.stdout.split() == ["settings"], done.stderr


def test_after_a_run_settings_behind_a_link_count_as_settings(
    copy: Path, production_db: Session
) -> None:
    """What a senior dictates is written by AgentOS itself, outside of every sandbox."""
    from app.database.models import FileOwnership, Project, Task, Workspace
    from app.workspaces.ownership import FileOwnershipManager

    (copy / "config" / "editor").mkdir(parents=True)
    (copy / ".vscode").symlink_to("config/editor")
    db = production_db
    db.add(Project(id="p", name="p", root_path=str(copy)))
    db.flush()
    db.add(Task(id="t", project_id="p", name="x", description="x", role_required="maker"))
    place = Workspace(id="w", project_id="p", task_id="t", branch_name="b", worktree_path=str(copy))
    db.add(place)
    db.flush()

    def outside_of(released: str, kind: str, changed: str) -> list[str]:
        db.query(FileOwnership).delete()
        db.add(FileOwnership(project_id="p", workspace_id="w", task_id="t", path_pattern=released,
                             normalized_path=released, entry_kind=kind))  # fmt: skip
        db.flush()
        found = FileOwnershipManager(db).validate_changed_files(
            workspace=place, changed_files=[changed])
        return list(found["violations"])  # type: ignore[call-overload]

    assert outside_of("config", "directory", "config/other.json") == []
    assert outside_of("config", "directory", "config/editor/tasks.json") != []
    assert outside_of("config/editor/tasks.json", "file", "config/editor/tasks.json") == []
