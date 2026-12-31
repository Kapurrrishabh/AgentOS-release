"""The installer, the release tool and the settings page, as they are used: real files and programs.

The packages that AgentOS needs are borrowed from the Python that runs the tests, so nothing is
downloaded. ``scripts/release.py --check clean_install --check upgrade`` does the same with the
packages of the lock file.

On a Mac, the tests about Linux run with stand-ins for the programs that only Linux has. On Linux,
all others run there for real. PowerShell is only looked at here. The workflow runs it on Windows.
"""

from __future__ import annotations

import fcntl
import importlib.util
import json
import os
import pty
import re
import select
import shutil
import sqlite3
import subprocess
import sys
import termios
import time
import tomllib
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from app.database.schema import SCHEMA_REVISION
from app.tests.pty_terminal import BACKEND

ROOT = BACKEND.parent
SCRIPTS = ROOT / "scripts"
MAC = sys.platform == "darwin"
DATA = "Library/Application Support/AgentOS" if MAC else ".local/share/AgentOS"
only_on_a_mac = pytest.mark.skipif(not MAC, reason="Linux has one place for the command")
pytestmark = pytest.mark.skipif(
    not (SCRIPTS / "install.sh").exists() or not (BACKEND / "app" / "config.py").exists(),
    reason="the scripts and the source are not part of the package",
)


def load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"scripts_{name}", SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def older_schema() -> tuple[str, str]:
    """The newest migration and the revision before it."""
    for path in (BACKEND / "alembic" / "versions").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if re.search(rf'^revision\b.*= "{SCHEMA_REVISION}"', text, re.M):
            before = re.search(r'^down_revision\b.*= "(\w+)"', text, re.M)
            assert before is not None
            return path.name, before[1]
    raise AssertionError("no migration for this schema")


def pack(
    target: Path, version: str, *, older: bool = False, swap: tuple[str, str, str] | None = None
) -> Path:
    """A real wheel of this source. ``older`` leaves out the newest change of the database.

    ``swap`` puts a fault into it: the end of a file name, a text in it, and what stands there then.
    """
    newest, before = older_schema()
    wheel = target / f"agentos-{version}-py3-none-any.whl"
    about = f"agentos-{version}.dist-info"
    target.mkdir(parents=True, exist_ok=True)
    packages = next(path for path in sys.path if path.endswith("site-packages"))
    parts = {
        "borrowed.pth": f"{packages}\n",
        f"{about}/METADATA": f"Metadata-Version: 2.1\nName: agentos\nVersion: {version}\n",
        f"{about}/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        f"{about}/entry_points.txt": "[console_scripts]\nagentos = agentos_console:main\n",
    }
    for name in load("release").shipped_files(ROOT):
        text = (BACKEND / name).read_text(encoding="utf-8")
        if older and name.endswith(f"versions/{newest}"):
            continue
        if swap is not None and name.endswith(swap[0]):
            assert swap[1] in text
            text = text.replace(swap[1], swap[2])
        if older and name == "app/database/schema.py":
            text = text.replace(SCHEMA_REVISION, before)
        inside = f"agentos-{version}.data/data/share/agentos/{name}"
        parts[inside if name.startswith("alembic") else name] = text
    listed = "".join(f"{name},,\n" for name in [*parts, f"{about}/RECORD"])
    with zipfile.ZipFile(wheel, "w", zipfile.ZIP_DEFLATED) as packed:
        for name, text in {**parts, f"{about}/RECORD": listed}.items():
            if name != "pyproject.toml":
                packed.writestr(name, text)
    return wheel


class Mac:
    """A home folder of its own, with one folder on the PATH that can be written to."""

    def __init__(self, folder: Path) -> None:
        self.home = folder / "home"
        self.links = self.home / "bin" if MAC else self.home / ".local" / "bin"
        self.links.mkdir(parents=True)
        self.tools = self.links  # Where a test puts its stand-ins.
        # The installer reads the lock beside it. An empty one: the packages are borrowed.
        self.source = folder / "source"
        shutil.copytree(SCRIPTS, self.source / "scripts")
        (self.source / "backend").mkdir()
        for lock in ("requirements.lock", "requirements-extras.lock"):
            (self.source / "backend" / lock).write_text("# nothing\n")
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{self.links}:/usr/bin:/bin:/usr/sbin:/sbin",
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
            "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
            "AGENTOS_PROVIDER_PATH": "",
            "OLLAMA_HOST": "http://127.0.0.1:9",
        }
        self.data = self.home / DATA
        self.link = self.links / "agentos"

    def run(
        self, script: str, *args: object, cwd: Path | None = None, **env: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/bash", str(self.source / "scripts" / script), *map(str, args)],
            cwd=cwd, env={**self.env, **env}, stdin=subprocess.DEVNULL, capture_output=True,
            text=True, timeout=300,
        )  # fmt: skip

    def install(self, *args: object, **more: Any) -> subprocess.CompletedProcess[str]:
        return self.run("install.sh", "--python", sys.executable, *args, **more)

    def at_terminal(self, script: str, *args: object, answer: str, after: str, **env: str) -> str:
        """The same with a person who types ``answer`` when ``after`` is shown."""
        words = ["/bin/bash", str(self.source / "scripts" / script), *map(str, args)]
        return self.typed(words, answer=answer, after=after, **env)

    def typed(self, words: list[str], *, answer: str, after: str, **env: str) -> str:
        """In a terminal of its own, which is /dev/tty there as well."""
        master, slave = pty.openpty()
        process = subprocess.Popen(
            words, env={**self.env, **env}, stdin=slave, stdout=slave, stderr=slave,
            start_new_session=True, preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),
        )  # fmt: skip
        os.close(slave)
        said, answered, end = "", False, time.monotonic() + 300
        try:
            while time.monotonic() < end:
                if select.select([master], [], [], 0.2)[0]:
                    try:
                        data = os.read(master, 65536)
                    except OSError:
                        break
                    if not data:
                        break
                    said += data.decode("utf-8", "replace")
                elif process.poll() is not None:
                    break
                if not answered and after in said:
                    os.write(master, f"{answer}\n".encode())
                    answered = True
        finally:
            if process.poll() is None and not answered:
                process.kill()
            os.close(master)
            process.wait(timeout=60)
        return said

    def tree(self) -> list[str]:
        return sorted(str(path.relative_to(self.home)) for path in self.home.rglob("*"))

    def agentos(self, *args: str) -> str:
        done = subprocess.run(
            [str(self.link), *args], env=self.env, cwd=self.home, capture_output=True, text=True
        )
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    def database(self, sql: str) -> list[tuple]:
        connection = sqlite3.connect(self.data / "agentos.db")
        try:
            found = connection.execute(sql).fetchall()
            connection.commit()
            return found
        finally:
            connection.close()

    def add_project(self, name: str) -> None:
        self.database(
            "INSERT INTO projects (id, name, root_path, default_branch, created_at, updated_at) "
            f"VALUES ('{name}', '{name}', '/{name}', 'main', '2026-01-01', '2026-01-01')"
        )

    def projects(self) -> set[str]:
        return {name for (name,) in self.database("SELECT name FROM projects")}

    def schema(self) -> str:
        return self.database("SELECT version_num FROM alembic_version")[0][0]


@pytest.fixture
def mac(tmp_path: Path) -> Mac:
    return Mac(tmp_path)


# -- installer ---------------------------------------------------------------------------------


def test_install_upgrade_and_the_way_back(mac: Mac, tmp_path: Path) -> None:
    old, new = pack(tmp_path / "old", "0.1.9", older=True), pack(tmp_path / "new", "0.2.0")
    before = mac.tree()
    plan = mac.install("--wheel", old, "--plan")
    assert plan.returncode == 0 and "venv-0.1.9" in plan.stdout, plan.stderr
    assert mac.tree() == before, "a plan changes nothing"

    first = mac.install("--wheel", old)
    assert first.returncode == 0, first.stdout + first.stderr
    base = mac.home / ".agentos"
    assert os.readlink(mac.link) == str(base / "venv-0.1.9" / "bin" / "agentos")
    assert base.stat().st_mode & 0o777 == 0o700
    assert (base / "installed").stat().st_mode & 0o777 == 0o600
    older = mac.schema()
    assert older != SCHEMA_REVISION
    mac.add_project("from-before")

    # A new version that does not get through changes nothing that is in use, whether it stops
    # while it brings the database up to date or after that.
    begins = "def upgrade() -> None:"
    looks = "    service = _get_provider_onboarding(session)\n"
    for number, swap in enumerate((
        (f"versions/{older_schema()[0]}", begins, f"{begins}\n    1 / 0"),
        ("app/cli.py", looks, "    raise SystemExit(1)\n"),
    )):  # fmt: skip
        wheel = pack(tmp_path / f"bad{number}", f"0.2.{number + 1}", swap=swap)
        bad = mac.install("--wheel", wheel)
        assert bad.returncode == 1 and "was not changed" in bad.stderr, bad.stdout
        assert ("as it was before the upgrade" in bad.stdout) is bool(number), bad.stdout
        assert os.readlink(mac.link).endswith("venv-0.1.9/bin/agentos") and mac.schema() == older
        assert mac.projects() == {"from-before"} and "Projects" in mac.agentos("status")

    upgraded = mac.install("--wheel", new)
    assert upgraded.returncode == 0, upgraded.stdout + upgraded.stderr
    named = re.search(r"^Backup of the database: (.+)$", upgraded.stdout, re.M)
    assert named is not None and Path(named[1]).is_file()
    assert os.readlink(mac.link).endswith("venv-0.2.0/bin/agentos")
    assert mac.schema() == SCHEMA_REVISION and mac.projects() == {"from-before"}

    # Again: nothing to install, and the way back is not forgotten.
    notes = (base / "installed").read_text()
    again = mac.install("--wheel", new)
    assert again.returncode == 0 and "already" in again.stdout
    assert (base / "installed").read_text() == notes

    mac.add_project("since-then")
    # Neither a damaged backup nor a newer version that does not start is in the way.
    (mac.data / "backups" / "agentos.zzz.db").write_text("no database, but of the right length" * 9)
    newer = base / "venv-0.2.0" / "bin" / "python"
    newer.rename(newer.with_name("python-gone"))
    silent = mac.run("install.sh", "--back")
    assert silent.returncode == 2 and "Nobody can answer" in silent.stderr
    assert mac.projects() == {"from-before", "since-then"}
    refused = mac.at_terminal("install.sh", "--back", answer="no", after="Type yes")
    assert "Nothing was changed" in refused and mac.schema() == SCHEMA_REVISION
    accepted = mac.at_terminal("install.sh", "--back", answer="yes", after="Type yes")
    assert "is the version before again" in accepted, accepted
    assert os.readlink(mac.link).endswith("venv-0.1.9/bin/agentos")
    assert mac.schema() == older and mac.projects() == {"from-before"}
    kept = []
    for path in (mac.data / "backups").glob("*.db"):
        if path.name == "agentos.zzz.db":
            continue
        connection = sqlite3.connect(path)
        kept.append(connection.execute("SELECT count(*) FROM projects").fetchone()[0])
        connection.close()
    assert 2 in kept, "the newer database is kept as a backup"

    # Installed again, the newer version is made anew, because its Python is gone.
    healed = mac.install("--wheel", new)
    assert healed.returncode == 0 and "Installing into" in healed.stdout, healed.stderr
    assert mac.schema() == SCHEMA_REVISION and mac.projects() == {"from-before"}


def test_a_folder_of_somebody_else_runs_nothing(mac: Mac, tmp_path: Path) -> None:
    """The installer is started where the person happens to be, perhaps in a cloned project."""
    cloned, ran = tmp_path / "cloned", tmp_path / "ran"
    cloned.mkdir()
    for name in ("platform", "venv", "pip", "contextlib", "app"):
        (cloned / f"{name}.py").write_text(f"open({str(ran)!r}, 'a').write('{name} ')\n")
    done = mac.install("--wheel", pack(tmp_path / "new", "0.2.0"), cwd=cloned)
    assert done.returncode == 0, done.stderr
    assert mac.run("install.sh", "--back", cwd=cloned).returncode == 1
    assert not ran.exists()


def test_removing_keeps_the_data_until_it_is_typed_out(mac: Mac, tmp_path: Path) -> None:
    assert mac.install("--wheel", pack(tmp_path / "new", "0.2.0")).returncode == 0
    foreign = mac.links / "other"
    foreign.symlink_to("/bin/ls")
    before = mac.tree()
    assert "venv-0.2.0" in mac.run("uninstall.sh", "--plan", "--data").stdout
    silent = mac.run("uninstall.sh", "--data")
    assert silent.returncode == 2 and "Only a person" in silent.stderr
    typed = mac.at_terminal("uninstall.sh", "--data", answer="yes", after="type: delete my data")
    assert "Nothing was removed" in typed
    assert mac.tree() == before

    assert mac.run("uninstall.sh").returncode == 0
    assert not mac.link.is_symlink() and not (mac.home / ".agentos").exists()
    assert (mac.data / "agentos.db").is_file() and foreign.is_symlink()

    done = mac.at_terminal(
        "uninstall.sh", "--data", answer="delete my data", after="type: delete my data"
    )
    assert "all data are removed" in done and not mac.data.exists()

    # Only a folder that holds data of AgentOS, whatever the environment says. The home folder is
    # never one, also not if AGENTOS_HOME led there before, and however it is written.
    (mac.home / "agentos.db").write_text("")
    for place in (mac.home, mac.links, "/", f"{mac.home}/", f"{mac.home}/.", f"{mac.links}/.."):
        wrong = mac.run("uninstall.sh", "--data", "--plan", AGENTOS_HOME=str(place))
        assert wrong.returncode == 2 and "not touched" in wrong.stderr, place

    # Whatever else lies in a folder that the person chose is named, and nobody may be using it.
    chosen = mac.home / "Documents"
    chosen.mkdir()
    (chosen / "taxes.txt").write_text("")
    with (chosen / "agentos.db").open("w"):
        shown = mac.run("uninstall.sh", "--data", "--plan", AGENTOS_HOME=str(chosen))
        assert shown.returncode == 0 and "taxes.txt" in shown.stdout
        used = mac.run("uninstall.sh", "--data", AGENTOS_HOME=str(chosen))
        assert used.returncode == 1 and "in use" in used.stderr


@only_on_a_mac
def test_where_the_command_goes(mac: Mac, tmp_path: Path) -> None:
    wheel = pack(tmp_path / "new", "0.2.0")
    second = mac.home / "second"
    second.mkdir()
    two = {"PATH": f"{second}:{mac.env['PATH']}"}
    before = mac.tree()
    silent = mac.install("--wheel", wheel, **two)
    assert silent.returncode == 2 and "--link-dir" in silent.stderr and str(second) in silent.stderr
    none = mac.install("--wheel", wheel, PATH="/usr/bin:/bin:/usr/sbin:/sbin")
    assert none.returncode == 2 and "mkdir -p ~/.local/bin" in none.stderr
    program = mac.link
    program.write_text("#!/bin/sh\n")
    taken = mac.install("--wheel", wheel)
    assert taken.returncode == 1 and "left alone" in taken.stderr
    program.unlink()
    other = mac.home / "other-agentos"
    other.write_text("#!/bin/sh\n")
    other.chmod(0o755)
    program.symlink_to("../other-agentos")
    linked = mac.install("--wheel", wheel)
    assert linked.returncode == 1 and "another program" in linked.stderr
    program.unlink()
    other.unlink()
    assert mac.tree() == before
    chosen = mac.at_terminal(
        "install.sh", "--python", sys.executable, "--wheel", wheel,
        answer="2", after="Number:", **two,
    )  # fmt: skip
    assert "is installed" in chosen, chosen
    assert mac.link.is_symlink() and not (second / "agentos").exists()


def test_a_mac_that_does_not_fit_is_told_why(mac: Mac, tmp_path: Path) -> None:
    fake = tmp_path / "fake"
    fake.mkdir()

    def pretend(name: str, says: str) -> None:
        (fake / name).write_text(f"#!/bin/sh\n{says}\n")
        (fake / name).chmod(0o755)

    first = {"PATH": f"{fake}:{mac.env['PATH']}"}
    pretend("uname", '[ "$1" = -m ] && echo x86_64 || echo Darwin')
    pretend("sysctl", "echo 0")
    assert "Apple silicon" in mac.install("--plan", **first).stderr
    pretend("uname", "echo FreeBSD")
    assert "runs on macOS" in mac.install("--plan", **first).stderr
    (fake / "uname").unlink()
    pretend("id", "echo 0")
    assert "without sudo" in mac.install("--plan", **first).stderr
    (fake / "id").unlink()
    pretend("old", "exit 1")
    wrong = mac.run("install.sh", "--plan", "--python", fake / "old")
    assert wrong.returncode == 2 and "3.12 or later" in wrong.stderr
    assert mac.run("install.sh", "--bogus").returncode == 2


# -- one line of curl --------------------------------------------------------------------------

AT = "https://example.invalid/releases"


@pytest.fixture
def web(mac: Mac, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Web:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return Web(mac, tmp_path / "web")


class Web:
    """A page of releases. ``curl`` on this Mac takes from it and writes down what was asked."""

    def __init__(self, mac: Mac, folder: Path) -> None:
        self.mac, self.folder, self.tool = mac, folder, load("pack_for_testers")
        folder.mkdir()
        self.asked = folder / "asked"
        curl = mac.tools / "curl"
        curl.write_text(
            f'#!/bin/bash\nprintf "%s\\n" "$*" >>"{self.asked}"\n'
            f'while [ "$1" != --output ]; do shift; done\n'
            f'cp "{folder}/$(basename "$3")" "$2"\n'
        )
        curl.chmod(0o755)

    def release(self, version: str, *, older: bool = False) -> Path:
        """What the packing tool makes, with the wheel and the empty lists of this test."""
        top = self.folder / f"agentos-{version}-beta"
        shutil.copytree(self.mac.source, top)
        (top / "scripts" / "get.sh").unlink()
        (top / "READ ME FIRST.md").write_text("Hello.")
        pack(top, version, older=older)
        packed = Path(shutil.make_archive(str(top), "zip", self.folder, top.name))
        shutil.rmtree(top)
        return self.tool.write_get(ROOT, packed, f"{AT}/{packed.name}")

    def line(self, get: Path, *args: object, half: bool = False) -> list[str]:
        """``curl ... | bash``: the script comes through the input."""
        text = get.read_text()
        (self.folder / "piped").write_text(text[: len(text) // 2] if half else text)
        words = " ".join(map(str, args))
        return ["/bin/bash", "-c", f"cat '{self.folder}/piped' | /bin/bash -s -- {words}"]

    def run(self, get: Path, *args: object, half: bool = False, **env: str) -> Any:
        return subprocess.run(
            self.line(get, "--python", sys.executable, *args, half=half),
            env={**self.mac.env, **env}, capture_output=True, text=True, timeout=300,
            start_new_session=True,  # Without a terminal, also if the tests run in one.
        )  # fmt: skip


def test_one_line_installs_upgrades_goes_back_and_removes(web: Web, mac: Mac) -> None:
    old, before = web.release("0.1.9", older=True), mac.tree()
    planned = web.run(old, "--plan")
    assert planned.returncode == 0 and "Nothing is changed now" in planned.stdout, planned.stderr
    assert mac.tree() == before
    assert "--proto =https --proto-redir =https" in web.asked.read_text()

    first = web.run(old)
    assert first.returncode == 0, first.stdout + first.stderr
    package = mac.home / ".agentos" / "package"
    assert f"bash {package}/scripts/install.sh --back" in first.stdout
    assert package.parent.stat().st_mode & 0o777 == 0o700
    assert "Projects" in mac.agentos("status")
    mac.add_project("from-before")

    upgraded = web.run(web.release("0.2.0"))
    assert upgraded.returncode == 0, upgraded.stdout + upgraded.stderr
    assert os.readlink(mac.link).endswith("venv-0.2.0/bin/agentos")
    assert [path.name for path in package.glob("*.whl")] == ["agentos-0.2.0-py3-none-any.whl"]
    assert not list(package.parent.glob("package.old"))
    (package.parent / "package.old").mkdir()  # Left over from one that was stopped.

    back = ["/bin/bash", str(package / "scripts" / "install.sh"), "--back"]
    said = mac.typed(back, answer="yes", after="Type yes")
    assert "is the version before again" in said and mac.projects() == {"from-before"}, said
    gone = subprocess.run(
        ["/bin/bash", str(package / "scripts" / "uninstall.sh")], env=mac.env, text=True,
        stdin=subprocess.DEVNULL, capture_output=True,
    )  # fmt: skip
    assert gone.returncode == 0 and "The program is removed" in gone.stdout, gone.stderr
    assert not package.parent.exists() and not mac.link.exists() and mac.data.exists()


@only_on_a_mac
def test_a_person_can_answer_although_the_script_comes_through_the_input(
    web: Web, mac: Mac
) -> None:
    second = mac.home / "second"
    second.mkdir()
    two = {"PATH": f"{mac.env['PATH']}:{second}"}
    get = web.release("0.2.0")
    silent = web.run(get, **two)
    assert silent.returncode == 2 and "--link-dir" in silent.stderr
    assert not (mac.home / ".agentos").exists()
    words = web.line(get, "--python", sys.executable)
    said = mac.typed(words, answer="2", after="Number:", **two)
    assert "is installed" in said, said
    assert (second / "agentos").is_symlink() and not mac.link.exists()


@pytest.mark.parametrize(
    ("fault", "why"),
    [
        ("another package", "is not the package that belongs to this file"),
        ("no connection", "The download did not work"),
        ("half", ""),
        ("not released", "belongs to no version yet"),
        ("FreeBSD", "runs on macOS"),
        ("Intel", "Apple silicon"),
        ("sudo", "without sudo"),
        ("--back", "That needs no download"),
        ("--wheel x", "That needs no download"),
    ],
)
def test_one_line_changes_nothing_if_something_is_wrong(
    fault: str, why: str, web: Web, mac: Mac
) -> None:
    get = web.release("0.2.0")
    packed = web.folder / "agentos-0.2.0-beta.zip"
    program = {
        "FreeBSD": ("uname", "echo FreeBSD"), "sudo": ("id", "echo 0"),
        "Intel": ("uname", '[ "$1" = -m ] && echo x86_64 || echo Darwin'),
    }.get(fault)  # fmt: skip
    if fault == "another package":
        packed.write_bytes(packed.read_bytes() + b"x")
    elif fault == "no connection":
        packed.unlink()
    elif fault == "not released":
        get = SCRIPTS / "get.sh"
    elif program is not None:
        (mac.links / program[0]).write_text(f"#!/bin/sh\n{program[1]}\n")
        (mac.links / program[0]).chmod(0o755)
        (mac.links / "sysctl").write_text("#!/bin/sh\necho 0\n")
        (mac.links / "sysctl").chmod(0o755)
    before = mac.tree()
    done = web.run(get, *(fault.split() if fault.startswith("--") else []), half=fault == "half")
    assert done.returncode != 0 and why in done.stderr, done.stdout + done.stderr
    assert mac.tree() == before
    asked = web.asked.exists()
    assert asked is (fault in {"another package", "no connection"}), "it is said before"


def test_a_part_of_the_script_runs_nothing(web: Web, mac: Mac) -> None:
    """Without its end, "main" ran without the options, so "--plan" was lost."""
    get = web.release("0.2.0")
    text, before = get.read_bytes().rstrip(), mac.tree()
    for less in range(1, 90):
        done = subprocess.run(
            ["/bin/bash", "-s", "--", "--plan"], input=text[:-less], env=mac.env,
            capture_output=True,
        )  # fmt: skip
        assert b"Downloading" not in done.stdout and not web.asked.exists(), less
    assert mac.tree() == before


def test_the_address_is_https_and_names_the_package(web: Web) -> None:
    web.release("0.2.0")
    packed = web.folder / "agentos-0.2.0-beta.zip"
    for address in (
        f"http://example.invalid/{packed.name}", f"{AT}/agentos-0.1.0-beta.zip",
        f'{AT}/$(id)/{packed.name}', f'{AT}/";id;"/{packed.name}',
    ):  # fmt: skip
        with pytest.raises(web.tool.ReleaseError, match="has to begin with https"):
            web.tool.write_get(ROOT, packed, address)


# -- Linux ---------------------------------------------------------------------------------------


UNAME = 'case "$1" in -m) echo {kind} ;; -r) echo {kernel} ;; *) echo Linux ;; esac'


class Linux(Mac):
    """A fresh Ubuntu: no ``~/.local/bin`` yet, and only the programs named here on the PATH."""

    USED = (
        "awk", "basename", "bash", "cat", "chmod", "cp", "cut", "date", "dirname", "du", "env",
        "find", "git", "grep", "head", "id", "ln", "ls", "mkdir", "mktemp", "readlink", "rm",
        "rmdir", "sed", "sh", "sleep", "sort", "tr", "unzip", "wc",
    )  # fmt: skip

    def __init__(self, folder: Path) -> None:
        super().__init__(folder)
        shutil.rmtree(self.home)
        self.home.mkdir()
        self.links = self.home / ".local" / "bin"
        self.link, self.data = self.links / "agentos", self.home / ".local/share/AgentOS"
        self.tools = folder / "tools"
        self.tools.mkdir()
        for name in self.USED:
            (self.tools / name).symlink_to(shutil.which(name) or f"/no/{name}")
        self.says("uname", UNAME.format(kind="x86_64", kernel="6.8.0-79-generic"))
        self.says("getconf", "echo glibc 2.39")
        self.says("bwrap", "exit 0")
        self.says("apt-get", "exit 9")  # It is only named, and never started.
        self.says("curl", "exit 9")
        self.says("python3", f'exec "{sys.executable}" "$@"')
        self.says("sha256sum", f'exec "{shutil.which("shasum") or "/usr/bin/shasum"}" -a 256 "$@"')
        # GNU has -T for what is -h on a Mac.
        self.says("mv", 'case $1 in -*h*) exit 9 ;; -fT) shift ;; *) exec /bin/mv "$@" ;; esac\n'
                        f'exec /bin/mv {"-fh" if MAC else "-fT"} "$@"')  # fmt: skip
        self.env |= {"PATH": str(self.tools), "SHELL": "/bin/bash"}
        self.env["AGENTOS_HOME"] = str(self.data)  # Or a Mac would take its own place.
        (self.home / ".profile").write_text('PATH="$HOME/.local/bin:$PATH"\n')

    def says(self, name: str, words: str) -> None:
        (self.tools / name).unlink(missing_ok=True)
        (self.tools / name).write_text(f"#!/bin/sh\n{words}\n")
        (self.tools / name).chmod(0o755)


@pytest.fixture
def linux(tmp_path: Path) -> Linux:
    return Linux(tmp_path)


APT = "sudo apt-get update && sudo apt-get install -y"
WITHOUT_VENV = f"""[ "$1 $2" = "-I -c" ] || exec "{sys.executable}" "$@"
exec "{sys.executable}" -I -c "import sys; sys.modules['ensurepip'] = None
$3\""""


@pytest.mark.parametrize(
    ("name", "says", "told"),
    [
        ("bwrap", None, [f"{APT} bubblewrap\n"]),
        ("unzip", None, [f"{APT} unzip\n"]),
        ("python3", None, [f"{APT} python3-venv\n"]),
        ("python3", WITHOUT_VENV, [f"{APT} python3-venv\n"]),
        ("python3.12", WITHOUT_VENV, [f"{APT} python3.12-venv\n"]),
        ("python3", 'case $* in *-V*) echo Python 3.10.12 ;; *) echo old ;; esac',
         ["Python 3.10.12", "Ubuntu 24.04", "--python FILE"]),
        ("bwrap", "echo setting up uid map: Permission denied >&2; exit 1",
         ["does not let it work: setting up uid map: Permission denied"]),
        ("getconf", "exit 1", ["glibc", "Alpine does not work"]),
        ("uname", UNAME.format(kind="riscv64", kernel="6.8.0"), ["This one is riscv64"]),
        ("uname", UNAME.format(kind="x86_64", kernel="4.4.0-22621-Microsoft"),
         ["wsl --set-version Ubuntu-24.04 2"]),
        ("id", "echo 0", ["without sudo", "adduser NAME",
                          "wsl --manage Ubuntu-24.04 --set-default-user NAME"]),
    ],
)  # fmt: skip
def test_a_linux_that_lacks_something_is_told_the_line_to_type(
    name: str, says: str | None, told: list[str], linux: Linux, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Before anything is downloaded or changed, by the script of one line and by the installer."""
    monkeypatch.syspath_prepend(str(SCRIPTS))
    web = Web(linux, tmp_path / "web")
    get, wheel = web.release("0.2.0"), pack(tmp_path / "new", "0.2.0")
    linux.env["WSL_DISTRO_NAME"] = "Ubuntu-24.04"
    good = linux.run("install.sh", "--wheel", wheel, "--plan")
    assert good.returncode == 0 and str(linux.link) in good.stdout, good.stderr
    if name == "python3.12":  # The one of Linux itself is an old one then.
        linux.says("python3", "echo old")
    if says is None:
        (linux.tools / name).unlink()
    else:
        linux.says(name, says)
    before = linux.tree()
    piped = subprocess.run(
        web.line(get), env=linux.env, capture_output=True, text=True, start_new_session=True
    )
    answers = [piped] if name == "unzip" else [piped, linux.run("install.sh", "--wheel", wheel)]
    for done in answers:
        assert done.returncode != 0 and not done.stdout, done.stdout
        assert all(words in f"{done.stderr}\n" for words in told), done.stderr
    assert linux.tree() == before and not web.asked.exists()


def test_one_line_on_a_new_linux(
    linux: Linux, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    web = Web(linux, tmp_path / "web")
    old = web.release("0.1.9", older=True)
    first = web.run(old)
    assert first.returncode == 0, first.stdout + first.stderr
    assert os.readlink(linux.link).endswith("venv-0.1.9/bin/agentos")
    # The folder is new, so it is not on the PATH. What helps depends on the files of the person.
    assert f'export PATH="{linux.links}:$PATH"' in first.stdout and ">> ~/" not in first.stdout
    (linux.home / ".bash_profile").write_text("")
    again = web.run(old)
    assert f"export PATH=\"{linux.links}:$PATH\"' >> ~/.bashrc" in again.stdout, again.stderr
    linux.add_project("from-before")

    upgraded = web.run(web.release("0.2.0"))
    assert upgraded.returncode == 0, upgraded.stdout + upgraded.stderr
    assert os.readlink(linux.link).endswith("venv-0.2.0/bin/agentos")
    # The way back stays open, also without what a new installation needs.
    linux.says("bwrap", "exit 1")
    package = linux.home / ".agentos" / "package" / "scripts"
    script = ["/bin/bash", str(package / "install.sh"), "--back", "--yes"]
    back = subprocess.run(script, env=linux.env, capture_output=True, text=True)
    assert back.returncode == 0 and linux.projects() == {"from-before"}, back.stderr
    assert os.readlink(linux.link).endswith("venv-0.1.9/bin/agentos")

    del linux.env["AGENTOS_HOME"]
    planned = linux.run("uninstall.sh", "--data", "--plan", WSL_DISTRO_NAME="Ubuntu-24.04")
    assert f"folder  {linux.data.resolve()} (" in planned.stdout, planned.stderr
    assert "Keychain" not in planned.stdout and "agentos on Windows" in planned.stdout
    assert linux.run("uninstall.sh").returncode == 0
    assert not linux.link.is_symlink() and not (linux.home / ".agentos").exists()
    assert (linux.data / "agentos.db").is_file()


def test_nothing_is_removed_while_it_runs(mac: Mac) -> None:
    program = mac.home / ".agentos" / "venv-0.2.0" / "bin" / "agentos"
    program.parent.mkdir(parents=True)
    program.write_text("input()\n")
    window = subprocess.Popen([sys.executable, program], stdin=subprocess.PIPE)
    try:
        refused = mac.run("uninstall.sh")
        assert refused.returncode == 1 and "still running" in refused.stderr, refused.stdout
    finally:
        window.communicate(b"\n")
    assert mac.run("uninstall.sh").returncode == 0 and not program.parent.exists()


def test_both_scripts_look_at_linux_in_the_same_way() -> None:
    """``get.sh`` comes alone, so these lines stand twice."""
    parts = [
        re.search(r"^# -- the same .*: begin -+\n.*^# -- the same .*: end -+$",
                  (SCRIPTS / name).read_text(), re.M | re.S)
        for name in ("get.sh", "install.sh")
    ]  # fmt: skip
    assert parts[0] and parts[1] and parts[0][0] == parts[1][0]


# -- Windows -------------------------------------------------------------------------------------

WINDOWS = SCRIPTS / "install.ps1"


def inside(name: str) -> str:
    """A text for Linux or for cmd.exe that stands in ``install.ps1``."""
    found = re.search(rf"^ *\${name} = @'\n(.*?)\n'@$", WINDOWS.read_text(), re.M | re.S)
    assert found is not None, name
    return found[1]


def windows_words(line: str) -> list[str]:
    """How a program of Windows splits its line (``CommandLineToArgvW``, without the program)."""
    words, word, quoted, at = [], None, False, 0
    while at < len(line):
        slashes = len(line) - at - len(line[at:].lstrip("\\"))
        at += slashes
        if line[at : at + 1] == '"':
            word = (word or "") + "\\" * (slashes // 2)
            if slashes % 2:
                word += '"'
            else:
                quoted = not quoted
            at += 1
            continue
        if slashes:
            word = (word or "") + "\\" * slashes
            continue
        if line[at] in " \t" and not quoted:
            words, word = (words if word is None else [*words, word]), None
        else:
            word = (word or "") + line[at]
        at += 1
    return words if word is None else [*words, word]


def test_the_script_for_windows_can_come_through_iex() -> None:
    text = WINDOWS.read_bytes()
    # PowerShell 5.1 guesses the encoding, and iex stumbles over the mark of a file in UTF-8.
    assert text.isascii() and b"\r" not in text and b"\t" not in text
    code = re.sub(r"@(['\"])\n.*?\n\1@", "''", text.decode(), flags=re.S)
    code = re.sub(r"(^|\s)#.*", "", code)
    assert not re.search(r"(?i)\bexit\b", code), "it would close the window of the person"
    # A part of it runs nothing: all is one block, which ends with the last line.
    assert re.search(r"^& \{$", code, re.M) and re.findall(r"^\S.*", code, re.M)[-1][:3] == "} ("
    for word in ("unregister", "HKLM", "LocalMachine", "'Machine'", "--import", "Verb"):
        assert word not in text.decode(), "nothing of the computer, and no Linux is removed"


def test_powershell_reads_the_script_for_windows() -> None:
    shell = shutil.which("pwsh")
    if shell is None:
        pytest.skip("there is no PowerShell here; the workflow runs the script on Windows")
    parse = (
        "$e = $null; [void] [Management.Automation.Language.Parser]::ParseFile("
        f"'{WINDOWS}', [ref] $null, [ref] $e); $e | Out-String; $e.Count"
    )
    done = subprocess.run([shell, "-NoProfile", "-Command", parse], capture_output=True, text=True)
    assert done.stdout.strip() == "0", done.stdout + done.stderr
    piped = f"Get-Content -Raw '{WINDOWS}' | Invoke-Expression; 'still here'; $LASTEXITCODE"
    done = subprocess.run([shell, "-NoProfile", "-Command", piped], capture_output=True, text=True)
    assert "This is for Windows" in done.stdout and "still here\n1" in done.stdout, done.stderr


@pytest.mark.parametrize("fault", ["", "changed", "gone"])
def test_windows_runs_only_the_script_that_belongs_to_it(
    fault: str, linux: Linux, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    web = Web(linux, tmp_path / "web")
    get = web.release("0.2.0")
    packed = web.folder / "agentos-0.2.0-beta.zip"
    made = web.tool.write_windows(ROOT, get, packed, f"{AT}/{packed.name}").read_text()
    filled = [re.search(rf"^ *\${name} = '(.+)'$", made, re.M)[1]
              for name in ("version", "address", "checksum")]  # fmt: skip
    assert filled == ["0.2.0", f"{AT}/get.sh", web.tool.sha256(get)] and "@VERSION@" not in made
    if fault == "changed":
        get.write_text(get.read_text() + "# x\n")
    elif fault == "gone":
        get.unlink()
    # As Windows hands it on: one line, which is split again before Linux gets it.
    words = [inside("get"), "agentos", *filled[1:], "--plan"]
    quoted = [re.sub(r"(\\+)$", r"\1\1", re.sub(r'(\\*)"', r'\1\1\\"', word)) for word in words]
    assert r"""-replace '(\\*)"', '$1$1\"') -replace '(\\+)$', '$1$1')""" in made, "as above"
    assert windows_words(" ".join(f'"{word}"' for word in quoted)) == words
    done = subprocess.run(
        ["/bin/bash", "-c", *words], env=linux.env, capture_output=True, text=True,
        start_new_session=True,
    )  # fmt: skip
    if not fault:
        assert done.returncode == 0 and "Nothing is changed now" in done.stdout, done.stderr
    else:
        assert done.returncode == 1 and "Nothing was changed".lower() in done.stderr.lower()
        assert "Downloading" not in done.stdout
    assert "--proto =https --proto-redir =https" in web.asked.read_text().splitlines()[0]
    assert not (linux.home / ".agentos").exists()


def test_windows_learns_what_its_linux_lacks(linux: Linux) -> None:
    linux.says("wslpath", 'echo "$HOME/cmd"')
    (linux.home / "cmd").write_text("#!/bin/sh\nexit 7\n")
    (linux.home / "cmd").chmod(0o755)

    def look() -> set[str]:
        words = ["/bin/bash", "-c", inside("look"), "agentos", r"C:\Windows\System32\cmd.exe"]
        done = subprocess.run(words, env=linux.env, capture_output=True, text=True)
        assert done.returncode == 0 and not done.stderr, done.stderr
        return {line.removeprefix("agentos:") for line in done.stdout.splitlines()}

    python = "python={}.{}".format(*sys.version_info[:2])
    assert look() == {f"uid={os.getuid()}", python, "apt=yes", "windows=yes"}
    for name in ("bwrap", "unzip", "apt-get", "python3", "wslpath"):
        (linux.tools / name).unlink()
    lacks = {"lacks=bubblewrap", "lacks=unzip", "lacks=python3-venv"}
    assert look() == {f"uid={os.getuid()}", "python=", *lacks}


def test_the_command_for_windows_hands_on_the_folder_and_all_words(
    linux: Linux, tmp_path: Path
) -> None:
    lines = inside("starter").replace("{distro}", "Ubuntu-24.04").splitlines()
    # cmd.exe goes on with the text after each second quote: nothing there may mean anything to it.
    before, words = lines[-1].split(" --exec ")
    assert before == '"%AGENTOS_WSL%" -d Ubuntu-24.04' and words.endswith("{link} %*")
    assert not re.search(r"[&|<>^()!%]", "".join(words.split('"')[::2]).removesuffix("%*"))

    asked = ["plan", "Add a \"new\" page & 100% more", "", "C:\\my files\\", "it's $HOME `id` *"]
    link, project = linux.home / "agentos", tmp_path / "Jörg & Söhne"
    link.write_text('#!/bin/bash\nprintf "%s\\n" "$PWD" "${AGENTOS_FOLDER-none}" "$@"\nexit 5\n')
    link.chmod(0o755)
    project.mkdir()
    linux.says("wslpath", f'[ "$2" = "D:\\\\x" ] && echo "{project}"')
    typed = words.replace("{link}", str(link)).replace("%*", subprocess.list2cmdline(asked))
    argv = windows_words(typed)
    assert argv[:2] == ["/bin/bash", "-lc"] and argv[4:] == asked
    argv[1] = "-c"  # The login of this Mac would change the PATH.
    done = subprocess.run(
        argv, env={**linux.env, "AGENTOS_FOLDER": "D:\\x"}, capture_output=True, text=True
    )
    assert done.returncode == 5, done.stderr
    assert done.stdout.splitlines() == [str(project), "none", *asked]
    # A drive that Linux does not have. It must not start in another folder instead.
    done = subprocess.run(
        argv, env={**linux.env, "AGENTOS_FOLDER": "Z:\\x"}, capture_output=True, text=True
    )
    assert done.returncode == 1 and "cannot reach" in done.stderr and not done.stdout


# -- release -----------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> list[Path]:
    """Two wheels of the same source, copied at different times and with other rights."""
    release = load("release")
    folder = tmp_path_factory.mktemp("release")
    wheels = []
    for number, (moment, mode) in enumerate(((1_600_000_000, 0o600), (1_700_000_000, 0o755))):
        root = folder / f"copy{number}"
        names = [*release.shipped_files(ROOT), "requirements-build.lock"]
        for name in names if number else reversed(names):
            target = root / "backend" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(BACKEND / name, target)
            target.chmod(mode)
            os.utime(target, (moment, moment))
        left_over = root / "backend" / "build" / "lib" / "app" / "left_over.py"
        left_over.parent.mkdir(parents=True)
        left_over.write_text(f"# {number}\n")
        (root / "backend" / "app" / ".DS_Store").write_text(f"Finder, {number}")
        try:
            wheels.append(release.build(root, folder / f"out{number}")[0])
        except release.ReleaseError as exc:
            if "The packing tool" in str(exc) and "connection" in str(exc).lower():
                pytest.skip("the packing tool cannot be downloaded without a network")
            raise
    return wheels


def test_the_same_source_gives_the_same_wheel(built: list[Path]) -> None:
    release = load("release")
    assert release.sha256(built[0]) == release.sha256(built[1])
    with zipfile.ZipFile(built[0]) as packed:
        names = packed.namelist()
    assert "app/cli.py" in names and "app/automation.py" in names
    assert any(name.endswith("share/agentos/alembic.ini") for name in names)
    assert not [name for name in names if "/tests/" in name or "left_over" in name]
    about = release.about_wheel(built[0])
    project = tomllib.loads((BACKEND / "pyproject.toml").read_text())["project"]
    assert about == {"version": project["version"], "schema_revision": SCHEMA_REVISION}


def test_the_manifest_says_what_ran_and_fits_only_its_wheel(
    built: list[Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    release = load("release")
    out = tmp_path / "dist"
    out.mkdir()

    def packed_before(root: Path, target: Path, python: str = "") -> tuple[Path, str]:
        return Path(shutil.copy(built[0], target)), "fingerprint"

    monkeypatch.setattr(release, "build", packed_before)
    asked = ["tests=echo 3 passed", "lint=echo wrong; exit 4", "audit=no-such-program"]
    assert release.release(ROOT, out, asked, None, sys.executable) == 1
    path = out / release.MANIFEST
    manifest = json.loads(path.read_text())
    checks = manifest["checks"]
    assert (checks["tests"]["result"], checks["tests"]["last_line"]) == ("passed", "3 passed")
    assert (checks["lint"]["result"], checks["lint"]["exit_code"]) == ("failed", 4)
    assert checks["audit"]["result"] == "failed"
    assert checks["upgrade"]["result"] == checks["clean_install"]["result"] == "not_run"
    assert manifest["all_checks_passed"] is False
    assert manifest["wheel"]["sha256"] == release.sha256(built[0])
    assert set(manifest["locks"]) == set(release.LOCKS)
    log = out / checks["tests"]["log"]
    assert release.sha256(log) == checks["tests"]["log_sha256"]

    locks = tmp_path / "locks"
    locks.mkdir()
    for name in release.LOCKS:
        shutil.copy(BACKEND / name, locks)
    assert release.verify(path, None, locks) == 0
    assert "lint" in capsys.readouterr().out
    log.write_text("4 passed\n")
    assert release.verify(path, None, locks) == 1
    log.write_text("3 passed\n")
    (locks / "requirements.lock").write_text("changed")
    assert release.verify(path, None, locks) == 1
    shutil.copy(BACKEND / "requirements.lock", locks)
    wheel = out / manifest["wheel"]["file"]
    with wheel.open("ab") as file:
        file.write(b"x")
    assert release.verify(path, None, locks) == 1
    path.write_text("{}")
    assert release.verify(path, None, locks) == 1
    with pytest.raises(release.ReleaseError, match="Unknown check"):
        release.release(ROOT, out, ["everything"], None, sys.executable)


def test_the_manifest_is_about_the_source_that_was_packed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checks of a release take long. A commit in the meantime was not checked."""
    release = load("release")
    root, out = tmp_path / "source", tmp_path / "dist"
    (root / "backend").mkdir(parents=True)
    for name in release.LOCKS:
        shutil.copy(BACKEND / name, root / "backend")
    save = "git add -A && git -c user.name=T -c user.email=t@example.com commit -q -m x"
    subprocess.run(["/bin/sh", "-c", f"git init -q && {save}"], cwd=root, check=True)
    wheel = tmp_path / "agentos-0.2.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as packed:
        packed.writestr("app/database/schema.py", 'SCHEMA_REVISION = "abc"\n')
    monkeypatch.setattr(release, "build", lambda *_: (Path(shutil.copy(wheel, out)), ""))
    out.mkdir()

    def about(check: str) -> tuple[int, dict]:
        code = release.release(root, out, [check], None, sys.executable)
        return code, json.loads((out / release.MANIFEST).read_text())

    packed_from = release.source_state(root)[0]
    code, manifest = about("tests=true")
    assert code == 0 and manifest["tree_clean"] is True and manifest["commit"] == packed_from
    code, manifest = about(f"tests=echo new > new.txt && {save}")
    assert release.source_state(root)[0] != packed_from
    assert manifest["commit"] == packed_from and manifest["tree_clean"] is False
    # Whoever asks for a check wants to know that it did not run.
    code, manifest = about("upgrade")
    assert code == 1 and manifest["checks"]["upgrade"]["result"] == "not_run"


def test_the_installer_refuses_a_wheel_that_was_changed(mac: Mac, built: list[Path]) -> None:
    release = load("release")
    folder = mac.home.parent / "dist"
    folder.mkdir()
    wheel = Path(shutil.copy(built[0], folder))
    version = tomllib.loads((BACKEND / "pyproject.toml").read_text())["project"]["version"]
    manifest = {
        "version": version, "schema_revision": SCHEMA_REVISION, "commit": None, "locks": {},
        "tree_clean": True, "wheel": {"file": wheel.name, "sha256": release.sha256(wheel)},
        "checks": {name: {"result": "not_run"} for name in release.CHECKS},
    }  # fmt: skip
    (folder / release.MANIFEST).write_text(json.dumps(manifest))
    assert mac.install("--wheel", wheel, "--plan").returncode == 0
    with wheel.open("ab") as file:
        file.write(b"x")
    refused = mac.install("--wheel", wheel)
    assert refused.returncode == 1 and "does not fit" in refused.stderr
    assert not (mac.home / ".agentos").exists()


# -- documents that must not get old -------------------------------------------------------------


def test_the_settings_page_is_current(tmp_path: Path) -> None:
    settings = load("generate_settings_docs")
    assert settings.guide.written(settings.NAME) == settings.render(), "run `make docs`"
    assert settings.EXAMPLE.read_text() == settings.render_example(), "run `make docs`"
    # Whatever is set in the example has to be a comment: nobody should copy it as it is.
    lines = settings.EXAMPLE.read_text().splitlines()
    assert all(line.startswith("#") or not line for line in lines)
    # A new setting without an explanation is noticed.
    source = 'class Settings:\n    # Known.\n    a: int = 1\n    b: int = 2\n'
    assert settings._comments(source) == {"a": "Known.", "b": ""}
    (tmp_path / "x.py").write_text('import os\nos.environ.get("AGENTOS_SOMETHING_NEW")\n')
    assert settings._read_directly(tmp_path) == {"AGENTOS_SOMETHING_NEW"}


def test_the_newest_notes_are_about_this_version() -> None:
    version = tomllib.loads((BACKEND / "pyproject.toml").read_text())["project"]["version"]
    first = re.search(r"^## (\S+)", (ROOT / "CHANGELOG.md").read_text(), re.M)
    assert first is not None and first[1] == version


def test_the_workflow_needs_no_secret_and_can_only_read() -> None:
    text = (ROOT / ".github" / "workflows" / "check.yml").read_text()
    assert "secrets." not in text and "pull_request_target" not in text
    assert re.search(r"^permissions:\n  contents: read\n\n", text, re.M)
    assert text.count("permissions:") == 1 and "write" not in text
    used = re.findall(r"uses: (\S+)", text)
    assert used and all(re.fullmatch(r"actions/[\w-]+@[0-9a-f]{40}", name) for name in used)
    # Its first job runs exactly these commands. If one of them fails, nothing else is checked.
    lint = re.findall(r"- run: python (-m ruff .+)\n +working-directory: (\w+)\n", text)
    assert len(lint) == text.count("-m ruff") == 2
    for words, folder in lint if importlib.util.find_spec("ruff") else []:
        done = subprocess.run(
            [sys.executable, *words.split()], cwd=ROOT / folder, capture_output=True, text=True
        )
        assert done.returncode == 0, done.stdout
    parts = re.search(r"part: \[([\d, ]+)\]", text)
    assert parts is not None and f"NR % {len(parts[1].split(','))} ==" in text


# -- the file for testers ------------------------------------------------------------------------


def a_source(tmp_path: Path) -> Path:
    """What the packing tool takes, in a folder of its own, with a licence."""
    root = tmp_path / "source"
    ignore = shutil.ignore_patterns(".venv", "tests", "__pycache__", "*.db*", "build")
    for name in ("backend", "scripts", "docs/USER_GUIDE.md", "CHANGELOG.md"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        copy = shutil.copytree if (ROOT / name).is_dir() else shutil.copy2
        copy(ROOT / name, root / name, **({"ignore": ignore} if (ROOT / name).is_dir() else {}))
    (root / "LICENSE").write_text("For the test.\n")
    return root


OWNER = ({"jane roeder", "/users/jane", "jane@"}, {"Jane", "Roeder"})


def fake_wheel(root: Path, out: Path, _python: str = "") -> tuple[Path, str]:
    out.mkdir(parents=True, exist_ok=True)
    wheel = out / "agentos-9.9.9-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as packed:
        packed.writestr("app/database/schema.py", 'SCHEMA_REVISION = "abc"\n')
    return wheel, "x"


def test_testers_get_the_program_and_the_guide_and_nothing_else(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    tool, root = load("pack_for_testers"), a_source(tmp_path)
    monkeypatch.setattr(tool, "build", fake_wheel)
    monkeypatch.setattr(tool, "about_this_mac", lambda _root: OWNER)
    for command in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *command], cwd=root, check=True)
    (root / "docs/MY_NOTES.md").write_text("Only for me.\n")
    done = tool.pack(root, tmp_path / "out")
    names = {name.split("/", 1)[1] for name in zipfile.ZipFile(done).namelist() if name[-1] != "/"}
    assert done.name == "agentos-9.9.9-beta.zip"
    assert {"READ ME FIRST.md", "LICENSE", "scripts/install.sh"} <= names
    assert not [name for name in names if "tests" in name or name.startswith("docs/")]
    guide = zipfile.ZipFile(done).read("agentos-9.9.9-beta/READ ME FIRST.md").decode()
    for link in re.findall(r"\]\(([^)#]+\.md)", guide):
        assert link in names, link


@pytest.mark.parametrize(
    ("name", "words", "why"),
    [
        ("CHANGELOG.md", "Installed for Jane Roeder.", "a name of this Mac"),
        ("CHANGELOG.md", "Look into /Users/jane/code", "a name of this Mac"),
        ("CHANGELOG.md", "WRITTEN BY JANE ROEDER", "a name of this Mac"),
        ("docs/USER_GUIDE.md", "Ask Jane.", "a name of this Mac"),
        ("docs/USER_GUIDE.md", "Write to jane@roe-club.org", "an e-mail address"),
        ("CHANGELOG.md", "The key is AIza" + "x" * 35, "something like a key"),
        ("LICENSE", None, "Missing: LICENSE"),
    ],
)
def test_nothing_private_is_packed_for_testers(
    name: str, words: str | None, why: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(SCRIPTS))
    tool, root = load("pack_for_testers"), a_source(tmp_path)
    monkeypatch.setattr(tool, "build", fake_wheel)
    monkeypatch.setattr(tool, "about_this_mac", lambda _root: OWNER)
    if words is None:
        (root / name).unlink()
    else:
        with (root / name).open("a") as file:
            file.write(f"\n{words}\n")
    with pytest.raises(Exception, match=why) as told:
        tool.pack(root, tmp_path / "out")
    assert words is None or words not in str(told.value), "it is not repeated"
    assert not (tmp_path / "out").exists() or not list((tmp_path / "out").iterdir())
