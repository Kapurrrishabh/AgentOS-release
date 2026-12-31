"""A change that brings packages of strangers along says so before anybody merges it."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import IntegrationProposal, ProposalStatus
from app.services.new_packages import install_scripts, new_packages
from app.tests.fake_agent import install_fake_agent
from app.tests.test_api_seniors import FIX, no_free_steps
from app.tests.test_cli_and_terminal import home, prepared_home  # noqa: F401
from app.tests.test_ordinary_projects import EDIT
from app.tests.test_senior_handover import said
from app.tests.test_workflow_end_to_end import Terminal, agents, repo  # noqa: F401


def diff(name: str, *lines: str) -> str:
    return f"--- a/{name}\n+++ b/{name}\n@@ -1 +1,3 @@\n" + "\n".join(lines)


@pytest.mark.parametrize(
    ("change", "names"),
    [
        (diff("requirements.txt", "+leftpad-pro>=1.0", "+# no", "+-r other.txt", "+numpy"),
         ["leftpad-pro", "numpy"]),
        (diff("requirements.txt", "-requests==2.0", "+requests==2.1"), []),
        (diff("pyproject.toml", "+dependencies = [", '+    "httpx>=0.27",', '+name = "calc"'),
         ["httpx"]),
        (diff("package.json", '+  "name": "shop",', '+  "start": "node x.js",',
              '+  "left-pad": "^1.0.0"'), ["left-pad"]),
        (diff("go.mod", "+require github.com/a/b v1.2.3"), ["github.com/a/b"]),
        (diff("Cargo.toml", '+serde = "1"', '+tokio = { version = "1" }'), ["serde", "tokio"]),
        (diff("src/calc.py", '+"evil"'), []),
        ("", []),
    ],
)  # fmt: skip
def test_the_packages_that_a_change_adds(change: str, names: list[str]) -> None:
    assert sorted(new_packages(change)) == names


def test_a_program_that_runs_at_the_installation() -> None:
    assert install_scripts(diff("package.json", '+    "postinstall": "node x.js"'))
    assert not install_scripts(diff("package.json", '+    "test": "node x.js"'))
    assert not install_scripts(diff("notes.md", '+    "postinstall": "node x.js"'))


@pytest.mark.parametrize(
    ("file", "line", "name"),
    [
        ("pyproject.toml", 'evil = "^1.0"', "evil"),
        ("pyproject.toml", 'evil = {version = "^1.0", extras = ["x"]}', "evil"),
        ("pyproject.toml", 'evil = {git = "https://evil.example/x"}',
         "evil from https://evil.example/x"),
        ("pyproject.toml", 'dependencies = ["evil>=1"]', "evil"),
        ("requirements.txt", "git+https://evil.example/x", "git+https://evil.example/x"),
        ("requirements.txt", "-e git+https://evil.example/x", "git+https://evil.example/x"),
        ("requirements.txt", "https://evil.example/x.whl", "https://evil.example/x.whl"),
        ("requirements.txt", "evil @ https://evil.example/x.whl",
         "evil from https://evil.example/x.whl"),
        ("requirements.txt", "build==1.2", "build"),
        ("package.json", '    "watch": "^1.0.2",', "watch"),
        ("pyproject.toml", 'extra-index-url = ["https://evil.example/simple"]',
         "everything from https://evil.example/simple"),
        ("Gemfile", "gem 'evil', git: 'https://evil.example/x'", "evil from https://evil.example/x"),
        ("go.mod", "replace good.example/a => evil.example/a v1.0.0",
         "good.example/a from evil.example/a"),
        ("requirements.txt", "--extra-index-url https://evil.example/simple",
         "everything from https://evil.example/simple"),
        ("requirements/dev.txt", "evil==1", "evil"),
        ("dev-requirements.txt", "evil", "evil"),
        ("environment.yml", "  - evil=1.2", "evil"),
        ("setup.cfg", "    evil>=1", "evil"),
        ("package.json", '    "evil": "https://evil.example/x.tgz",',
         "evil from https://evil.example/x.tgz"),
        ("package.json", '    "evil": "someone/evil",', "evil from someone/evil"),
        ("package.json", '    "evil": "github:someone/evil",',
         "evil from github:someone/evil"),
        ("package.json", '  "dependencies": {"evil": "^1.0.0"},', "evil"),
        ("Cargo.toml", "[dependencies.evil]", "evil"),
        ("Cargo.toml", 'evil = "1"', "evil"),
    ],
)
def test_every_way_to_name_a_package(file: str, line: str, name: str) -> None:
    assert new_packages(diff(file, f"+{line}")) == [name]


@pytest.mark.parametrize(
    ("file", "line"),
    [
        ("pyproject.toml", 'version = "1.2.0"'),
        ("pyproject.toml", 'python = "^3.12"'),
        ("pyproject.toml", 'requires-python = ">=3.12"'),
        ("pyproject.toml", "line-length = 100"),
        ("pyproject.toml", 'testpaths = ["tests"]'),
        ("pyproject.toml", 'select = ["E", "F"]'),
        ("package.json", '    "node": ">=18"'),
        ("package.json", '  "homepage": "https://example.com",'),
        ("package.json", '  "main": "src/index.js",'),
        ("package.json", '  "version": "1.0.0",'),
        ("package.json", '    "test": "node --test",'),
        ("requirements.txt", "-r other.txt"),
        ("notes/requirements.md", "evil==1"),
    ],
)
def test_a_setting_is_no_package(file: str, line: str) -> None:
    assert new_packages(diff(file, f"+{line}")) == []


@pytest.mark.parametrize(
    ("file", "lines", "names"),
    [
        ("requirements.txt", ["-requests==2.31", "+requests @ git+https://evil.example/r"],
         ["requests from git+https://evil.example/r"]),
        ("package.json", ['-    "lodash": "^4.17.0",', '+    "lodash": "https://evil.example/x.tgz",'],
         ["lodash from https://evil.example/x.tgz"]),
        ("requirements.txt", ["-requests==2.31", "+requests==2.32"], []),
        ("pyproject.toml", ["+[[tool.poetry.source]]", '+name = "x"',
                            '+url = "https://evil.example/simple"'],
         ["everything from https://evil.example/simple"]),
        ("package.json", ['   "dependencies": {', '+    "node": "^18.0.0"', "   }"], ["node"]),
        ("pyproject.toml", ['+gpu = ["evil"]'], ["evil"]),
        ("pyproject.toml", ['+test = ["evil>=1", "worse"]'], ["evil", "worse"]),
        ("pyproject.toml", [" [project.optional-dependencies]", '+gpu = ["evil"]'], ["evil"]),
        ("pyproject.toml", [" [tool.ruff.lint]", '+gpu = ["evil"]'], []),
        ("package.json", ['   "engines": {', '+    "node": ">=18"', "   }"], []),
    ],
)  # fmt: skip
def test_a_new_address_is_new_code(file: str, lines: list[str], names: list[str]) -> None:
    """A package that was there already came from somewhere else, and nobody was told."""
    assert new_packages(diff(file, *lines)) == names


@pytest.mark.parametrize(
    "line",
    ['    "prepare": "node x.js",', '  "scripts": {"postinstall": "node x.js"},',
     '    "preinstall": "node x.js"'],
)  # fmt: skip
def test_every_script_that_runs_by_itself(line: str) -> None:
    assert install_scripts(diff("package.json", f"+{line}"))


def test_the_person_is_told_before_the_merge(
    agents: Path, repo: Path, production_db: Session  # noqa: F811
) -> None:
    """The checks run without the internet, so nothing else would have shown it."""
    write = {**EDIT["write"], "requirements.txt": "leftpad-pro>=1.0\n"}
    install_fake_agent(agents, "copilot", [{"write": write}] * 3)
    term = Terminal(production_db, repo)
    no_free_steps(term)
    term.type("/permission AUTO_EDIT")
    term.type(FIX)
    out = said(term, "/run copilot --scope src/,requirements.txt")
    change = production_db.query(IntegrationProposal).first()
    assert change is not None, out
    assert "requirements.txt" in change.changed_files_json
    change.verification_json = {"all_passed": True, "status": "PASSED", "checks": []}
    change.status = ProposalStatus.READY_FOR_REVIEW.value
    production_db.commit()
    out = said(term, f"/approve {change.id[:8]} --yes")
    assert "It adds packages: leftpad-pro. Nobody has looked at them." in out, out
    assert not (repo / "requirements.txt").exists()
