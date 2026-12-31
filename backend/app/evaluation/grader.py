"""Runs the hidden checks on a copy of the finished work: closed in, with nothing of the person."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from pydantic import BaseModel, Field

from app.evaluation.schemas import TaskSpec
from app.security.sandbox import has_sandbox, sandboxed, with_own_home

_KEPT = ("PATH", "LANG", "LC_ALL", "TZ")


class Grade(BaseModel):
    passed: list[str]
    failed: list[str]
    unknown: list[str] = Field(default_factory=list)  # Checks that nobody has announced.
    accepted: bool
    critical_failed: list[str]
    problem: str | None = None  # Why nothing or not everything could be checked.


def _bare(folder: Path, project: Path) -> dict[str, str]:
    """No key, no token and no setting of the person reaches what a model has written."""
    env = {name: os.environ[name] for name in _KEPT if name in os.environ}
    env |= {"PROJECT": str(project), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONHASHSEED": "0"}
    return with_own_home(env, folder)


def _results(report: Path) -> dict[str, bool]:
    found: dict[str, bool] = {}
    for case in ET.parse(report).getroot().iter("testcase"):
        inner = {child.tag for child in case}
        module = (case.get("classname") or "").rsplit(".", 1)[-1]
        name = f"{module}::{case.get('name')}" if module else str(case.get("name"))
        # A check that is skipped has not shown anything.
        found[name] = found.get(name, True) and not inner & {"failure", "error", "skipped"}
    return found


def judge(spec: TaskSpec, results: dict[str, bool], problem: str | None = None) -> Grade:
    passed = [name for name in spec.checks if results.get(name) is True]
    failed = [name for name in spec.checks if name not in set(passed)]
    if problem is None and (lost := [n for n in spec.checks if n not in results]):
        problem = f"{len(lost)} of {len(spec.checks)} checks gave no result"
    return Grade(
        passed=passed, failed=failed, unknown=sorted(results.keys() - set(spec.checks)),
        accepted=not set(spec.must_pass) & set(failed),
        critical_failed=[name for name in spec.critical if name in set(failed)], problem=problem,
    )  # fmt: skip


def run_checks(
    hidden: Path, work: Path, *, python: str | None = None, seconds: int = 300
) -> tuple[dict[str, bool], str | None]:
    """The result of each check by name, and what kept it from being complete."""
    folder = Path(tempfile.mkdtemp(prefix="agentos-grade-")).resolve()
    try:
        project = folder / "project"
        shutil.copytree(work, project, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        checks, report = folder / "checks", folder / "report.xml"
        shutil.copytree(hidden, checks)
        argv = [
            python or sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=no",
            "-c", "/dev/null", "--rootdir", str(checks), "--confcutdir", str(checks),
            f"--junitxml={report}", str(checks),
        ]  # fmt: skip
        if not has_sandbox():
            return {}, "no sandbox here, so nothing that a model wrote is started"
        env = _bare(folder, project)
        process = subprocess.Popen(
            sandboxed(argv, [], thrown_away=[folder], check=True), cwd=project, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            start_new_session=True,
        )  # fmt: skip
        try:
            _, said = process.communicate(timeout=seconds)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate()
            return {}, f"the checks did not end within {seconds} seconds"
        finally:
            _end_all(process.pid)
        if not report.exists():
            return {}, "the checks could not start: " + said.decode("utf-8", "replace")[-300:]
        return _results(report), None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _end_all(group: int) -> None:
    try:
        os.killpg(group, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        return


def grade(spec: TaskSpec, hidden: Path, work: Path) -> Grade:
    results, problem = run_checks(hidden, work, python=spec.python, seconds=spec.seconds)
    return judge(spec, results, problem)
