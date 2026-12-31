#!/usr/bin/env python3
"""Build the AgentOS package, run the checks of a release, and write down what came out.

    python3 scripts/release.py --check all --previous <older wheel or commit>
    python3 scripts/release.py --check tests --check lint
    python3 scripts/release.py --verify dist/release-manifest.json --wheel <file>

The same source gives the same wheel, byte for byte: the packing tool has a fixed version, and all
files get the time of the last commit. The manifest says what ran and what did not. A check that did
not run is never counted as passed.

It needs only Python 3.12 or later and Git. It changes nothing in the repository but ``dist/``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
import zipfile
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCKS = ("requirements.lock", "requirements-extras.lock", "requirements-build.lock")
CHECKS = ("tests", "lint", "audit", "clean_install", "upgrade")
MANIFEST = "release-manifest.json"
# The first moment a zip file can hold. For a source without a Git history.
NO_TIME = 315_532_800
ASK_VERSION = "import platform; print(platform.python_version())"
_REVISION = re.compile(r'^SCHEMA_REVISION = "([0-9a-z]+)"$', re.M)
PASSED, FAILED, NOT_RUN = "passed", "failed", "not_run"


class ReleaseError(RuntimeError):
    """Something that has to be put right first."""


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def git(root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
    except OSError:
        return None
    return done.stdout if done.returncode == 0 else None


# -- the wheel ---------------------------------------------------------------------------------


def shipped_files(root: Path) -> list[str]:
    """What goes into the wheel, relative to ``backend``. Left-overs of older builds do not."""
    backend = root / "backend"
    listed = git(backend, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    if listed is not None:
        names = [name for name in listed.split("\0") if name]
    else:
        names = [str(path.relative_to(backend)) for path in backend.rglob("*") if path.is_file()]
    wanted = [
        name
        for name in names
        if name in {"pyproject.toml", "agentos_console.py", "alembic.ini"}
        or name.startswith(("app/", "alembic/"))
        if not name.startswith("app/tests/") and "__pycache__" not in name.split("/")
        # Such as what Finder leaves in a folder: it tells the names of files that lay there.
        and not any(part.startswith(".") for part in name.split("/"))
    ]
    return sorted({name for name in wanted if (backend / name).is_file()})


def source_state(root: Path) -> tuple[str | None, bool | None]:
    """The commit, and whether the files are exactly those of it. ``None`` without Git."""
    commit = (git(root, "rev-parse", "HEAD") or "").strip() or None
    changed = git(root, "status", "--porcelain")
    return commit, None if changed is None else not changed.strip()


def source_time(root: Path) -> int:
    said = git(root, "log", "-1", "--format=%ct")
    return max(int(said), NO_TIME) if said and said.strip() else NO_TIME


def _copy(root: Path, target: Path, moment: int) -> str:
    """Copy the source with the same rights and times everywhere. Returns its fingerprint."""
    total = hashlib.sha256()
    for name in shipped_files(root):
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = (root / "backend" / name).read_bytes()
        path.write_bytes(data)
        path.chmod(0o644)
        os.utime(path, (moment, moment))
        total.update(f"{name}\0{hashlib.sha256(data).hexdigest()}\n".encode())
    return total.hexdigest()


def _run(command: list[str], what: str, **options: object) -> str:
    done = subprocess.run(command, capture_output=True, text=True, check=False, **options)  # type: ignore[call-overload]
    if done.returncode != 0:
        said = (done.stderr or done.stdout).strip()[-1500:]
        raise ReleaseError(f"{what} did not work:\n{said}")
    return str(done.stdout)


def build(root: Path, out: Path, python: str = sys.executable) -> tuple[Path, str]:
    """Pack the source below ``root`` into a wheel in ``out``. Returns it and the fingerprint."""
    out.mkdir(parents=True, exist_ok=True)
    # The one of an earlier build says nothing about this wheel, and the installer would refuse it.
    (out / MANIFEST).unlink(missing_ok=True)
    moment = source_time(root)
    with tempfile.TemporaryDirectory(prefix="agentos-release-") as folder:
        work = Path(folder)
        fingerprint = _copy(root, work / "source", moment)
        _run([python, "-m", "venv", str(work / "tools")], "A fresh Python environment")
        pip = [str(work / "tools" / "bin" / "python"), "-m", "pip", "--disable-pip-version-check"]
        lock = root / "backend" / "requirements-build.lock"
        _run([*pip, "install", "--quiet", "--require-hashes", "-r", str(lock)], "The packing tool")
        _run(
            [
                *pip, "wheel", "--quiet", "--no-deps", "--no-index", "--no-build-isolation",
                "--no-cache-dir", "--wheel-dir", str(work / "made"), str(work / "source"),
            ],
            "Packing",
            env={
                **os.environ,
                "SOURCE_DATE_EPOCH": str(moment),
                "PYTHONHASHSEED": "0",
                "LC_ALL": "C",
                "TZ": "UTC",
            },
            umask=0o022,
        )  # fmt: skip
        made = list((work / "made").glob("agentos-*.whl"))
        if len(made) != 1:
            raise ReleaseError("Packing gave no wheel, or more than one.")
        wheel = out / made[0].name
        shutil.copyfile(made[0], wheel)
    return wheel, fingerprint


def about_wheel(wheel: Path) -> dict[str, str]:
    """The version and the database schema of a wheel, read from the wheel itself."""
    with zipfile.ZipFile(wheel) as packed:
        schema = _REVISION.search(packed.read("app/database/schema.py").decode())
    if schema is None:
        raise ReleaseError(f"{wheel.name} does not say which database schema it needs.")
    return {"version": wheel.name.split("-")[1], "schema_revision": schema[1]}


# -- checks ------------------------------------------------------------------------------------


def _alone(home: Path) -> dict[str, str]:
    """An environment in which nothing of this Mac's own AgentOS, Keychain or agents is used."""
    links = home / "links"
    links.mkdir(parents=True, exist_ok=True)
    # Named one by one: a key of a provider in this window would otherwise be used.
    kept = ("LANG", "LC_ALL", "TERM", "TMPDIR", "SSL_CERT_FILE", "HTTPS_PROXY", "https_proxy",
            "NO_PROXY", "no_proxy", "PIP_INDEX_URL")  # fmt: skip
    return {
        **{name: os.environ[name] for name in kept if name in os.environ},
        "HOME": str(home),
        "PATH": f"{links}:/usr/bin:/bin:/usr/sbin:/sbin",
        "PIP_CACHE_DIR": _pip_cache(),
        "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
        "AGENTOS_PROVIDER_PATH": "",
        "OLLAMA_HOST": "http://127.0.0.1:9",
    }


def _pip_cache() -> str:
    said = os.environ.get("PIP_CACHE_DIR")
    usual = "Library/Caches/pip" if sys.platform == "darwin" else ".cache/pip"
    return said or str(Path.home() / usual)


def _install_script(root: Path, wheels: list[Path], python: str, home: Path) -> str:
    """Install one wheel after the other with the real installer, and use the result."""
    install = shlex.quote(str(root / "scripts" / "install.sh"))
    agentos = shlex.quote(str(home / "links" / "agentos"))
    where = f"--python {shlex.quote(python)} --link-dir {shlex.quote(str(home / 'links'))}"
    steps = [f"/bin/bash {install} --wheel {shlex.quote(str(wheel))} {where}" for wheel in wheels]
    lines = ["set -eu"]
    for number, step in enumerate(steps):
        lines += [step, f"{agentos} status"]
        if number == 0 and len(wheels) > 1:
            # Something that has to be there after the upgrade, too.
            lines += [
                "mkdir project && cd project && git init -q",
                f"{agentos} tasks plan 'Add a function with a test'",
                f"{agentos} tasks > ../before.txt",
            ]
    mac = sys.platform == "darwin"
    data = "Library/Application Support/AgentOS" if mac else ".local/share/AgentOS"
    if len(wheels) > 1:
        same = f"{agentos} tasks > ../after.txt\ncmp ../before.txt ../after.txt"
        lines += [
            "test -s ../before.txt",
            same,
            f'test -n "$(ls "$HOME/{data}/backups")"',
            # There has to be a way back, and from there forward again.
            f"/bin/bash {install} --back --yes",
            same,
            steps[-1],
            same,
        ]
    lines.append(f"{agentos} db upgrade")
    return "\n".join(lines)


def _built_in(
    name: str, root: Path, wheel: Path, previous: Path | None, python: str, home: Path
) -> tuple[list[str], Path, dict[str, str] | None] | str:
    """The command of a check, or the reason why it cannot run."""
    backend = root / "backend"
    if name == "tests":
        return [python, "-m", "pytest", "-q", "-p", "no:cacheprovider"], backend, None
    if name == "lint":
        return [python, "-m", "ruff", "check", "--no-cache", "app"], backend, None
    if name == "audit":
        tool = shutil.which("pip-audit")
        if tool is None:
            return "pip-audit is not installed. Name another one: --check audit='<command>'"
        every = " && ".join(
            f"{shlex.quote(tool)} --require-hashes --disable-pip -r {lock}" for lock in LOCKS
        )
        return ["/bin/sh", "-c", every], backend, None
    if name == "upgrade" and previous is None:
        return "No older version was named. Add --previous <wheel or commit>"
    wheels = [previous, wheel] if name == "upgrade" and previous is not None else [wheel]
    script = _install_script(root, wheels, python, home)
    return ["/bin/sh", "-c", script], home, _alone(home)


def run_check(name: str, command: list[str], folder: Path, env: dict[str, str] | None,
              log: Path) -> dict[str, object]:  # fmt: skip
    started = time.monotonic()
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as file:
        try:
            code = subprocess.run(
                command, cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=file,
                stderr=subprocess.STDOUT, check=False,
            ).returncode  # fmt: skip
        except OSError as exc:
            file.write(f"It could not start: {exc}\n".encode())
            code = 127
    said = [line.strip() for line in log.read_text("utf-8", "replace").splitlines() if line.strip()]
    return {
        "result": PASSED if code == 0 else FAILED,
        "exit_code": code,
        "seconds": round(time.monotonic() - started, 1),
        "last_line": said[-1][:200] if said else "",
        "log": f"{log.parent.name}/{log.name}",
        "log_sha256": sha256(log),
    }


def _previous(root: Path, named: str | None, work: Path, python: str) -> Path | None:
    """An older wheel, or one that is packed from an older commit."""
    if named is None:
        return None
    if named.endswith(".whl"):
        if not Path(named).is_file():
            raise ReleaseError(f"There is no file {named}.")
        return Path(named).resolve()
    commit = (git(root, "rev-parse", "--verify", f"{named}^{{commit}}") or "").strip()
    if not commit:
        raise ReleaseError(f"{named} is neither a wheel nor a commit of this repository.")
    old = work / "older"
    old.mkdir()
    packed = work / "older.tar"
    _run(["git", "archive", "-o", str(packed), commit], "Reading the older commit", cwd=root)
    shutil.unpack_archive(packed, old, filter="data")
    lock = "backend/requirements-build.lock"
    shutil.copyfile(root / lock, old / lock)
    return build(old, work / "older-wheel", python)[0]


def release(root: Path, out: Path, asked: list[str], previous: str | None, python: str) -> int:
    wanted: dict[str, str | None] = {}
    for item in asked:
        name, _, command = item.partition("=")
        names = CHECKS if name == "all" else (name.replace("-", "_"),)
        if unknown := [one for one in names if one not in CHECKS]:
            raise ReleaseError(f"Unknown check '{unknown[0]}'. Choose: {', '.join(CHECKS)}, all.")
        wanted.update({one: command or wanted.get(one) for one in names})
    # Noted before anything runs: the checks take long, and somebody can commit meanwhile.
    commit, clean = source_state(root)
    moment, locks = source_time(root), {name: sha256(root / "backend" / name) for name in LOCKS}
    wheel, fingerprint = build(root, out, python)
    print(f"Packed {wheel}")
    results: dict[str, dict[str, object]] = {}
    for name in CHECKS:
        if name not in wanted:
            results[name] = {"result": NOT_RUN, "why": "Nobody asked for it."}
            continue
        # The folder is short, because macOS allows no long names for the sockets of some tests.
        with tempfile.TemporaryDirectory(prefix="agentos-check-") as folder:
            home = Path(folder).resolve() / "home"
            home.mkdir()
            own = wanted[name]
            older = _previous(root, previous, home.parent, python) if name == "upgrade" else None
            found = (
                (["/bin/sh", "-c", own], root / "backend", None)
                if own
                else _built_in(name, root, wheel, older, python, home)
            )
            if isinstance(found, str):
                results[name] = {"result": NOT_RUN, "why": found}
            else:
                print(f"Running {name} ...", flush=True)
                command, place, env = found
                log = out / "release-logs" / f"{name}.log"
                results[name] = run_check(name, command, place, env, log)
                results[name]["command"] = shlex.join(command) if own is None else own
        print(f"{name}: {results[name]['result']}  {results[name].get('last_line', '')}")
    done = all(row["result"] == PASSED for row in results.values())
    about = about_wheel(wheel)
    manifest = {
        "name": "agentos",
        "version": about["version"],
        "commit": commit,
        "tree_clean": clean and source_state(root) == (commit, clean),
        "source_sha256": fingerprint,
        "source_date_epoch": moment,
        "schema_revision": about["schema_revision"],
        "python": _run([python, "-c", ASK_VERSION], "This Python").strip(),
        "wheel": {"file": wheel.name, "sha256": sha256(wheel)},
        "locks": locks,
        "checks": results,
        "all_checks_passed": done,
        "written_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    target = out / MANIFEST
    target.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {target}")
    for line in not_ready(manifest):
        print(f"Not ready for a release: {line}")
    return 0 if all(results[name]["result"] == PASSED for name in wanted) else 1


# -- verify ------------------------------------------------------------------------------------


def not_ready(manifest: dict) -> list[str]:
    """Why this is a build and no release yet."""
    missing = [name for name in CHECKS if manifest["checks"][name]["result"] == NOT_RUN]
    failed = [name for name in CHECKS if manifest["checks"][name]["result"] == FAILED]
    return [
        *([f"these checks failed: {', '.join(failed)}"] if failed else []),
        *([f"these checks did not run: {', '.join(missing)}"] if missing else []),
        *([] if manifest["tree_clean"] else ["the source was not exactly one commit all the time"]),
    ]


def verify(path: Path, wheel: Path | None, locks: Path) -> int:
    """Whether a wheel and the lock files are the ones that the manifest is about."""
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        told, wheel = manifest["wheel"], wheel or path.parent / manifest["wheel"]["file"]
        problems = []
        if not wheel.is_file():
            problems.append(f"The wheel {wheel} is missing.")
        elif sha256(wheel) != told["sha256"]:
            problems.append(f"{wheel} is not the wheel that was checked. Its content differs.")
        elif about_wheel(wheel) != {k: manifest[k] for k in ("version", "schema_revision")}:
            problems.append(f"{wheel} has another version or schema than the manifest says.")
        for name, value in manifest["locks"].items():
            if not (locks / name).is_file():
                problems.append(f"The lock file {locks / name} is missing.")
            elif sha256(locks / name) != value:
                problems.append(f"{locks / name} is not the lock file that was checked.")
        for name in CHECKS:
            row = manifest["checks"][name]
            log = path.parent / str(row.get("log", ""))
            if row["result"] != NOT_RUN and log.is_file() and sha256(log) != row["log_sha256"]:
                problems.append(f"The log {log} was changed after the check.")
        notes = not_ready(manifest)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        problems, notes = [f"{path} cannot be read as a manifest: {type(exc).__name__}: {exc}"], []
    for line in problems:
        print(line)
    if problems:
        return 1
    print(f"{wheel} is AgentOS {manifest['version']} from commit {manifest['commit']}.")
    for line in notes:
        print(f"Not ready for a release: {line}")
    return 0


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Build AgentOS, check it, and write dist/release-manifest.json."
    )
    parser.add_argument(
        "--check", action="append", default=[], metavar="NAME[=COMMAND]",
        help=f"run a check: {', '.join(CHECKS)} or all. With a command, that one is used instead",
    )  # fmt: skip
    parser.add_argument("--previous", metavar="WHEEL|COMMIT", help="older version, for upgrade")
    parser.add_argument("--python", default=sys.executable, help="Python with pytest and ruff")
    parser.add_argument("--out", type=Path, default=ROOT / "dist", help="folder for the results")
    parser.add_argument("--build-only", action="store_true", help="only pack, and name the file")
    parser.add_argument("--verify", type=Path, metavar="MANIFEST", help="only compare")
    parser.add_argument("--wheel", type=Path, help="with --verify: this wheel")
    options = parser.parse_args(arguments)
    try:
        if options.verify is not None:
            return verify(options.verify, options.wheel, ROOT / "backend")
        with (ROOT / "backend" / "pyproject.toml").open("rb") as file:
            version = tomllib.load(file)["project"]["version"]
        out = options.out.resolve()
        if options.build_only:
            print(build(ROOT, out, options.python)[0])
            return 0
        print(f"AgentOS {version}")
        return release(ROOT, out, options.check, options.previous, options.python)
    except ReleaseError as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
