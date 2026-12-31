"""Recognise the tests and the build that a project has already, and save them as its checks.

Only files are read here, nothing of the project is started. What is found is a proposal: the
person sees the commands before they are saved, and each one still needs its own yes to run.
"""

from __future__ import annotations

import itertools
import json
import os
import re
import shlex
import shutil
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from sqlalchemy.orm import Session

from app.database.models import AuditLog, Project
from app.here import GET_PYTEST, MAC
from app.security.env_policy import EnvProfile, SubprocessEnvSanitizer
from app.security.git import run_git
from app.services.outcomes import python_with_pytest
from app.workspaces.verification import VerificationRunner

SETTINGS = ".agentos.json"
DECLINED = "checks_declined"
MAX_READ = 200_000
MAX_FILES = 20_000
_PYTHON_SETTINGS = ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini")
_NAMES_PYTEST = ("pyproject.toml", "setup.py", "setup.cfg", "Pipfile", "tox.ini")
_NO_TEST = "no test specified"  # What `npm init` writes if nobody names one.
_OTHER_LOCKS = ("yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb")
MAX_SCRIPT = 300
# What npm runs of the project itself when it only gets the packages.
_WITH_INSTALL = ("preinstall", "install", "postinstall", "preprepare", "prepare", "postprepare")
_BUILDS_INTO = ("dist", "build", "out", ".next", "target", "public/build")


@dataclass(frozen=True)
class KnownCheck:
    name: str  # As it is called in the settings file.
    argv: list[str]
    why: str

    @property
    def command(self) -> str:
        return shlex.join(self.argv)


@dataclass
class Recognised:
    checks: list[KnownCheck] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # Found, but it could not run as it is.


class ChecksNotSavedError(RuntimeError):
    """The checks were not saved, or only in part. The message says what to do."""


def has_settings(db: Session, root: Path) -> bool:
    """Whether the project says itself how it is checked, also if that is not valid."""
    if (root / SETTINGS).exists() or (root / SETTINGS).is_symlink():
        return True
    found, _sources, _digest, problem = VerificationRunner(db).discover_commands_with_digest(root)
    return bool(found) or problem is not None


def recognise(root: Path) -> Recognised:
    """What of the usual tests and builds this project has, in the order in which they run."""
    root, found = root.resolve(), Recognised()
    names = _listed(root)
    _python(root, names, found)
    _node(root, found)
    if (root / "Cargo.toml").is_file():
        _add(found, "tests", _through_env("cargo", "test"), "Cargo.toml")
    if (root / "go.mod").is_file():
        _add(found, "tests", ["go", "test", "./..."], "go.mod")
    _make(root, found)
    return found


def _listed(root: Path) -> list[str]:
    """The files of the project, without what Git ignores."""
    listed = run_git(
        root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", check=False
    )
    if listed.returncode == 0:
        return [name for name in listed.stdout.split("\0") if name][:MAX_FILES]
    skip = {".venv", "venv", "node_modules", "__pycache__", "site-packages"}
    names: list[str] = []
    for path in root.rglob("*"):
        parts = path.relative_to(root).parts
        if not skip.intersection(parts) and path.is_file():
            names.append("/".join(parts))
        if len(names) >= MAX_FILES:
            break
    return names


def _text(path: Path) -> str:
    try:
        if path.is_symlink() or path.stat().st_size > MAX_READ:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _add(found: Recognised, name: str, argv: list[str], why: str) -> None:
    """Keep a check if its program is there. Tests of a second kind get a name of their own."""
    program = argv[1] if argv[0] == "env" and "=" not in argv[1] else argv[0]
    if _program(program) is None:
        found.notes.append(
            f"{why}: `{shlex.join(argv)}` was not taken, because {program} is not installed here."
        )
        return
    taken = {check.name for check in found.checks}
    options = (name, "integration_tests", "custom") if name == "tests" else (name,)
    free = next((option for option in options if option not in taken), None)
    if free is not None:
        found.checks.append(KnownCheck(free, argv, why))


def _program(name: str) -> str | None:
    """Where the checks will find a program. Not in the folders of the person's own shell."""
    trusted = SubprocessEnvSanitizer().sanitize(EnvProfile.VERIFICATION).get("PATH", "")
    return shutil.which(name, path=trusted)


def _through_env(program: str, *rest: str) -> list[str]:
    """Some programs are links to one that looks at the name it was started by, as with rustup.

    Checks are started as the file behind a link, which would not know that name.
    """
    place = _program(program)
    linked = place is not None and Path(place).resolve().name != program
    return ["env", program, *rest] if linked else [program, *rest]


# -- Python ---------------------------------------------------------------------------------


def _python(root: Path, names: list[str], found: Recognised) -> None:
    tests = [name for name in names if _is_python_test(name)]
    if not tests:
        return
    if (part := _part_of_its_own(root, names, tests)) is not None:
        found.notes.append(
            f"The tests in {part} need that folder as their starting point. Name them yourself in "
            f'{SETTINGS}, with "command" and "working_dir": "{part}".'
        )
        return
    in_src = _has_source_folder(root, names)
    needs_pytest = _written_for_pytest(root, tests)
    if needs_pytest or _names_pytest(root, names):
        python = python_with_pytest(root)
        if python is None and needs_pytest:
            found.notes.append(
                "The tests of this project need pytest, and no Python here has it. "
                + ("Install it in the .venv of the project" if MAC else f"Run: {GET_PYTEST}")
                + ", then: agentos checks setup"
            )
            return
        if python is not None:
            own = python.is_relative_to(root)
            # The copy of the change has to win over a version of the project that is installed.
            # Not as an option of pytest: version 7 ends with an error if there is no settings file,
            # and every change looked as if it had broken the tests.
            source = ["env", "PYTHONPATH=src"] if in_src and not _sets_path(root) else []
            argv = [*source, str(python) if own else "python3", "-m", "pytest", "-q"]
            _add(found, "tests", argv, f"{_counted(tests)} for pytest")
            return
    where = _where_unittest_looks(root, tests)
    if where is None:
        found.notes.append(
            f"Found {_counted(tests)} for unittest, but in folders where it does not look by "
            f"itself. Name the command yourself in {SETTINGS}."
        )
        return
    python = next((root / f for f in (".venv", "venv") if (root / f / "bin/python").exists()), None)
    program = str(python / "bin/python") if python is not None else "python3"
    argv = [*(["env", "PYTHONPATH=src"] if in_src else []), program, "-m", "unittest", "discover"]
    argv += where
    if not any(PurePosixPath(name).name.startswith("test") for name in tests):
        argv += ["-p", "*_test.py"]
    _add(found, "tests", argv, f"{_counted(tests)} for unittest")


def _part_of_its_own(root: Path, names: list[str], tests: list[str]) -> str | None:
    """A folder such as ``backend`` with its own code and tests. From above it, every test fails."""
    start = os.path.commonpath([str(PurePosixPath(name).parent) for name in tests])
    steps = PurePosixPath(start or ".").parts
    part = PurePosixPath(*itertools.takewhile(lambda step: not step.startswith("test"), steps))
    if len(part.parts) == len(steps) or str(part) in {".", "src"} or _sets_path(root):
        return None
    # A package is found from above, and pytest looks beside each conftest.py.
    if any((root / part / name).exists() for name in ("__init__.py", "conftest.py")):
        return None
    for name in set(names) - set(tests):
        if name.endswith(".py") and PurePosixPath(name).is_relative_to(part):
            inside = PurePosixPath(name).relative_to(part).parts
            if len(inside) <= 2 and not inside[0].startswith("test"):
                return str(part)
    return None


def _where_unittest_looks(root: Path, tests: list[str]) -> list[str] | None:
    """The options with which unittest finds all of these files. It only goes into packages."""

    def is_package(folder: PurePosixPath) -> bool:
        return (root / folder / "__init__.py").is_file()

    parents = {PurePosixPath(name).parent for name in tests}
    start = PurePosixPath(os.path.commonpath([str(folder) for folder in parents]) or ".")
    for folder in parents:
        while folder != start:
            if not is_package(folder):
                return None
            folder = folder.parent
    if start == PurePosixPath("."):
        return []
    top = start
    while top != PurePosixPath(".") and is_package(top):
        top = top.parent
    return ["-s", str(start), *([] if top == start else ["-t", str(top)])]


def _counted(tests: list[str]) -> str:
    return f"{len(tests)} test file{'' if len(tests) == 1 else 's'}"


def _is_python_test(name: str) -> bool:
    return re.fullmatch(r"test.*\.py|.*_test\.py", PurePosixPath(name).name) is not None


def _has_source_folder(root: Path, names: list[str]) -> bool:
    return not (root / "src" / "__init__.py").exists() and any(
        name.startswith("src/") and name.endswith(".py") and name.count("/") <= 2
        and not _is_python_test(name)
        for name in names
    )  # fmt: skip


def _names_pytest(root: Path, names: list[str]) -> bool:
    if (root / "pytest.ini").is_file() or any(n.rsplit("/", 1)[-1] == "conftest.py" for n in names):
        return True
    asked = [*_NAMES_PYTEST, *(n for n in names if re.fullmatch(r"requirements[\w.-]*\.txt", n))]
    return any(re.search(r"\bpytest\b", _text(root / name)) for name in asked)


def _written_for_pytest(root: Path, tests: list[str]) -> bool:
    """Whatever the settings say: unittest would find nothing in these files."""
    plain = re.compile(r"^(?:async )?def test_|^(?:import|from) pytest\b", re.M)
    return any(plain.search(_text(root / name)) for name in tests[:50])


def _sets_path(root: Path) -> bool:
    return any(re.search(r"^\s*pythonpath\s*=", _text(root / n), re.M) for n in _PYTHON_SETTINGS)


# -- JavaScript, make -----------------------------------------------------------------------


def _node(root: Path, found: Recognised) -> None:
    text = _text(root / "package.json")
    try:
        facts = json.loads(text) if text else {}
    except ValueError:
        found.notes.append("package.json cannot be read, so nothing in it was recognised.")
        return
    scripts = facts.get("scripts") if isinstance(facts, dict) else None
    if not isinstance(scripts, dict):
        return
    test, build = str(scripts.get("test") or ""), str(scripts.get("build") or "")
    has_test = bool(test.strip()) and _NO_TEST not in test
    if not has_test and not build.strip():
        return
    if any(facts.get(kind) for kind in ("dependencies", "devDependencies")):
        if not _ignored(root, "node_modules/x"):
            found.notes.append(
                "package.json: the packages would become a part of each change. Put node_modules/ "
                "into .gitignore, then: agentos checks setup"
            )
            return
        locked = (root / "package-lock.json").is_file()
        other = next((name for name in _OTHER_LOCKS if (root / name).is_file()), None)
        if other is not None and not locked:
            found.notes.append(
                f"{other}: this project does not get its packages with npm, which would take other "
                f"versions. Name its commands yourself in {SETTINGS}."
            )
            return
        install = ["npm", "ci"] if locked else ["npm", "install", "--no-package-lock"]
        # In the sandbox nothing runs along with it. Without the sandbox it does.
        also = f". Without the sandbox it runs: {own}" if (
            own := _what_runs(scripts, *_WITH_INSTALL)) else ""  # fmt: skip
        _add(found, "custom", install, f"The copy of a change has no node_modules{also}")
    if has_test:
        runs = _what_runs(scripts, "pretest", "test", "posttest")
        _add(found, "tests", ["npm", "test"], f"package.json runs: {runs}")
    if build.strip():
        runs = _what_runs(scripts, "prebuild", "build", "postbuild")
        _add(found, "build", ["npm", "run", "build"], f"package.json runs: {runs}")
        _say_where_it_goes(root, found)


def _what_runs(scripts: dict[str, object], *names: str) -> str:
    """The commands behind a script. `npm test` alone would not say what a yes is for."""
    runs = " && ".join(str(scripts[name]) for name in names if scripts.get(name))
    if len(runs) <= MAX_SCRIPT:
        return runs
    # A command at the end must not be cut off unseen.
    return f"{runs[:MAX_SCRIPT]} ... (too long to show, so read it in package.json first)"


def _make(root: Path, found: Recognised) -> None:
    files = [root / name for name in ("GNUmakefile", "makefile", "Makefile")]
    text = next((_text(path) for path in files if path.is_file()), "")
    taken = {check.name for check in found.checks}
    # Mostly it calls what was found already, so it only counts if nothing was.
    if re.search(r"^test\s*:(?!=)", text, re.M) and not taken & {"tests", "integration_tests"}:
        _add(found, "tests", ["make", "test"], 'Makefile: target "test"')
    if re.search(r"^build\s*:(?!=)", text, re.M) and "build" not in taken:
        _add(found, "build", ["make", "build"], 'Makefile: target "build"')
        _say_where_it_goes(root, found)


def _ignored(root: Path, name: str) -> bool:
    # This command cannot do with plain names, which AgentOS asks Git for everywhere else.
    asked = ("--no-literal-pathspecs", "check-ignore", "-q", "--", name)
    return run_git(root, *asked, check=False).returncode == 0


def _say_where_it_goes(root: Path, found: Recognised) -> None:
    if found.checks and found.checks[-1].name == "build":
        if not any(_ignored(root, f"{folder}/x") for folder in _BUILDS_INTO):
            found.notes.append(
                "The build writes files. Put its folder into .gitignore, so that they do not "
                "become a part of a change."
            )


# -- saving ---------------------------------------------------------------------------------


def as_settings(checks: list[KnownCheck]) -> str:
    named = {check.name: check.command for check in checks}
    return json.dumps({"verification": named}, indent=2, ensure_ascii=False) + "\n"


def save(root: Path, checks: list[KnownCheck]) -> str | None:
    """Write the settings file and record only this file in Git. Returns the commit, if any.

    Changes are checked in a copy that Git makes, so a file that Git does not know has no effect.
    """
    path = root / SETTINGS
    try:
        with path.open("x", encoding="utf-8") as stream:  # Never replaces what the person wrote.
            stream.write(as_settings(checks))
    except FileExistsError:
        raise ChecksNotSavedError(f"{SETTINGS} is there already, so nothing was saved.") from None
    except OSError as exc:
        raise ChecksNotSavedError(f"{SETTINGS} could not be written: {exc.strerror}") from exc
    if run_git(root, "rev-parse", "--verify", "HEAD", check=False).returncode != 0:
        return None
    message = "Set up the checks of this project"
    for args in (
        ("add", "--", SETTINGS),
        ("commit", "--quiet", "-m", message, "--only", "--", SETTINGS),
    ):
        done = run_git(root, *args, check=False)
        if done.returncode != 0:
            raise ChecksNotSavedError(
                f"{SETTINGS} is written, but Git did not record it: "
                f"{(done.stderr or done.stdout).strip()[:300]} The checks count once it is "
                f"recorded: git add {SETTINGS} && git commit"
            )
    return run_git(root, "rev-parse", "HEAD").stdout.strip()


def decline(db: Session, project: Project, actor: str) -> None:
    """The person does not want to be asked again in this project."""
    db.add(
        AuditLog(
            actor_type="user",
            actor_id=actor,
            action=DECLINED,
            resource_type="project",
            resource_id=project.id,
            result="declined",
        )
    )
    db.commit()


def was_declined(db: Session, project: Project) -> bool:
    return (
        db.query(AuditLog.id).filter_by(action=DECLINED, resource_id=project.id).first() is not None
    )
