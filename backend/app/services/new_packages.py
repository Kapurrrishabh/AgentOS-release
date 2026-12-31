"""Packages that a change adds. Whoever installs them runs what strangers have written.

The checks run without the internet, so a new package shows itself only when the person installs it,
long after the merge. A model can also invent a name, and somebody else can have taken that name.
In doubt something is named that is no package. That costs a look, and a missed one can cost more.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import PurePosixPath

from app.security.display import visible

MOST_NAMED = 12
EVERYTHING = "everything"
_FILES = re.compile(
    r"[\w.-]*(?:requirements|constraints)[\w.-]*\.(?:txt|in)|pyproject\.toml|setup\.(?:py|cfg)|"
    r"Pipfile|environment[\w.-]*\.ya?ml|package\.json|Cargo\.toml|go\.mod|Gemfile|composer\.json",
    re.I,
)
_NAME = r"@?[A-Za-z0-9][\w.-]*(?:/[\w.-]+)*"
# What a line of such a file names, by the kind of file. A comment or an option names nothing.
_LINE = re.compile(rf"\s*({_NAME})(?:\[[\w, -]*\])?\s*(?:[=<>!~;@ ].*)?\Z")
_FROM_AN_ADDRESS = re.compile(r"(?:-e\s+|--editable[ =])?((?:git|hg|svn|bzr)\+\S+|https?://\S+)")
_OTHER_SOURCE = re.compile(
    r"(?:-i|-f|--index-url|--extra-index-url|--find-links)[ =]+(\S+)", re.I
)
_QUOTED = re.compile(rf"[\"']({_NAME})(?:\[[\w, -]*\])?\s*(?:[=<>!~;@][^\"']*)?[\"']")
_KEY = re.compile(rf"\s*[\"']?({_NAME})[\"']?\s*[=:]\s*[\"'{{]")
# ``evil = "^1.0"`` and ``evil = {git = "..."}`` of Poetry. A setting has other values.
_POETRY = re.compile(
    rf"\s*({_NAME})\s*=\s*(?:[\"'](?:[\^~*<>=]|\d+(?:\.|[\"']))|\{{.*\b(?:version|git|path|url)\b)"
)
# In package.json and its like a script has a value, too. That of a package is a version, a place
# on the internet, or ``user/repository``.
_PAIR = re.compile(rf"[\"']({_NAME})[\"']\s*:\s*[\"']([^\"']*)[\"']")
_VERSION = re.compile(
    r"[\^~*<>=\d]|x\Z|latest\b|next\b|(?:git|file|npm|workspace|link|https?|github|gitlab|bitbucket|"
    r"git\+\w+)[:]|[\w.-]+/[\w.-]+(?:#\S+)?\Z"
)
_ADDRESS = re.compile(r"\A(?:[\w+]+:|[\w.-]+/[\w.-]+)")
_A_FILE = re.compile(r"\A[^:]*\.(?:[cm]?[jt]sx?|json|s?css|html?)\Z")  # "main": "src/x.js"
_IN_ITS_OWN_TABLE = re.compile(r"\[(?:.*\.)?(?:dev-|build-)?dependencies\.([\w-]+)\]")
_RUNS_BY_ITSELF = re.compile(
    r"[\"'](?:(?:pre|post)?install|(?:pre|post)?prepare|prepublish|prepack|postpack)[\"']\s*:"
)
_NPM_FACTS = frozenset(
    "version node npm yarn pnpm vscode homepage url bugs repository funding registry "
    "$schema".split()
)
_SETTINGS = frozenset(
    "testpaths select ignore exclude include packages extend-select extend-ignore extend-exclude "
    "per-file-ignores fixable unfixable markers addopts classifiers keywords files plugins omit "
    "source known-first-party known-third-party py-modules target-version filterwarnings where "
    "pythonpath norecursedirs disable enable authors maintainers license-files dynamic".split()
)
_NO_PACKAGE = frozenset(
    "name version description readme license authors author requires-python python packages script "
    "scripts main type private keywords homepage repository url email build-backend requires "
    "dependencies devdependencies optional-dependencies engines node module go edition types "
    "typings bin browser style sideeffects test start build dev lint format prepare watch exports "
    "files directory python_version python-version target-version minversion line-length "
    "rust-version resolver channels conda-forge defaults pip prefix".split()
)


Found = set[tuple[str, str]]  # The name, and where it comes from if that is no usual register.


def _named(names: Iterable[str]) -> Found:
    return {(name, "") for name in names if name.lower() not in _NO_PACKAGE}


def _names(file: str, line: str, block: str) -> Found:
    """``block`` is the table or the object in which the line stands, as far as the diff shows."""
    kind = PurePosixPath(file).name.lower()
    text = line.split(" #")[0].strip()
    if not text or text.startswith(("#", "//")):
        return set()
    if kind == "cargo.toml" and (table := _IN_ITS_OWN_TABLE.match(text)):
        return {(table.group(1), "")}
    if text.startswith("[") and "\"" not in text and "'" not in text:
        return set()
    if kind.startswith("environment"):
        return _named(re.findall(rf"\A-\s+[\"']?({_NAME})", text))
    if "requirements" in kind or "constraints" in kind or "requirements/" in file.lower():
        if (place := _FROM_AN_ADDRESS.match(text)) is not None:
            return {("", place.group(1))}
        if (source := _OTHER_SOURCE.match(text)) is not None:
            return {(EVERYTHING, source.group(1))}
        found = None if text.startswith("-") else _LINE.match(text)
        address = re.search(r"@\s*(\S+:\S+)", text)
        return {(found.group(1), address.group(1) if address else "")} if found else set()
    if kind in {"package.json", "composer.json"}:
        told: Found = set()
        listed = "dependencies" in block.lower() or "dependencies\"" in text.lower()
        for name, value in _PAIR.findall(text):
            if (listed or name.lower() not in _NPM_FACTS) and _VERSION.match(value):
                if listed or not _A_FILE.search(value):
                    told.add((name, value if _ADDRESS.search(value) else ""))
        return told
    if kind in {"pyproject.toml", "cargo.toml", "pipfile"}:
        url = re.match(r"(?:url|index-url|extra-index-url)\s*=\s*\[?[\"']([^\"']+)", text)
        if url and (re.search(r"source|index|registr", block, re.I) or "index" in text):
            return {(EVERYTHING, url.group(1))}
        address = re.search(r"\b(?:git|url)\s*=\s*[\"']([^\"']+)", text)
        found = (_POETRY if kind == "pyproject.toml" else _KEY).match(text)
        if found is not None:
            names = _named([found.group(1)])
            return {(name, address.group(1) if address else "") for name, _none in names}
        if kind != "pyproject.toml":
            return set()
    if kind == "go.mod":
        moved = re.match(r"replace\s+(\S+).*=>\s*(\S+)", text)
        if moved:
            return {(moved.group(1), moved.group(2))}
        return _named(re.findall(r"\A(?:require\s+)?([\w.-]+\.[\w.-]+/\S+)\s+v", text))
    if kind == "gemfile":
        if source := re.match(r"source\s+[\"']([^\"']+)", text):
            return {(EVERYTHING, source.group(1))}
        address = re.search(r"\b(?:git|github|source)(?::|\s*=>)\s*[\"']([^\"']+)", text)
        gems = re.findall(r"\Agem\s+[\"']([\w.-]+)", text)
        return {(name, address.group(1) if address else "") for name in gems}
    if kind == "setup.cfg":
        if not line[:1].isspace():
            return set()
        return _named(re.findall(rf"\A({_NAME})(?:\[[\w, -]*\])?\s*[=<>!~]=", text))
    names = set(_QUOTED.findall(text))
    key = re.match(r"([\w.-]+)\s*=", text)
    if key is not None and not re.search(r"requir|depend", f"{key.group(1)} {block}", re.I):
        # A setting such as ``testpaths = ["tests"]``. But ``gpu = ["torch"]`` is a group of
        # packages, and the heading above it is often not in the few lines that a diff shows.
        if block or key.group(1).lower() in _SETTINGS:
            names = set()
    if key is not None and "[" not in text:
        names = set()
    told = _named(names)
    for name, place in re.findall(rf"[\"']({_NAME})(?:\[[\w, -]*\])?\s*@\s*([^\"'\s]+)", text):
        told = {item for item in told if item[0] != name} | {(name, place)}
    return told


def _is_one(name: str) -> bool:
    path = PurePosixPath(name)
    in_folder = path.suffix.lower() in {".txt", ".in"} and "requirements" in path.parts[:-1]
    return in_folder or _FILES.fullmatch(path.name) is not None


def _block(file: str, line: str, before: str) -> str:
    """The table of a TOML file, or the object of a JSON file, that begins with this line."""
    text = line.strip()
    if file.endswith((".toml", "Pipfile")) and text.startswith("["):
        return text
    if file.endswith(".json"):
        if (opened := re.match(r"\"([^\"]+)\"\s*:\s*\{\s*\Z", text)) is not None:
            return opened.group(1)
        if text.startswith("}"):
            return ""
    return before


def new_packages(diff: str) -> list[str]:
    """What a change adds to files with dependencies and does not take away elsewhere.

    One that stays and comes from another place now is named, too: a new address is new code.
    """
    added: dict[tuple[str, str], None] = {}
    gone: set[tuple[str, str]] = set()
    file = block = ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            name = line[4:].strip().strip('"').removeprefix("b/")
            file, block = name if _is_one(name) else "", ""
        elif file and line[:1] in "+- " and not line.startswith("---"):
            block = _block(file, line[1:], block)
            names = _names(file, line[1:], block)
            if line[0] == "+":
                added.update(dict.fromkeys(sorted(names)))
            elif line[0] == "-":
                gone |= {(name.lower(), place) for name, place in names}
        elif line.startswith("@@"):
            block = ""
    return [
        name if not place else f"{name} from {place}" if name else place
        for name, place in added if (name.lower(), place) not in gone
    ]  # fmt: skip


def install_scripts(diff: str) -> bool:
    """Whether a change makes a program run by itself when somebody installs the project."""
    inside = False
    for line in diff.splitlines():
        if line.startswith("+++ "):
            inside = PurePosixPath(line[4:].strip().strip('"')).name.lower() == "package.json"
        elif inside and line.startswith("+") and _RUNS_BY_ITSELF.search(line):
            return True
    return False


def said_about(diff: str) -> list[str]:
    """For the person, before they decide about the change."""
    lines = []
    if names := new_packages(diff):
        shown = ", ".join(visible(name[:90]) for name in names[:MOST_NAMED])
        more = f" and {len(names) - MOST_NAMED} more" if len(names) > MOST_NAMED else ""
        lines.append(
            f"It adds packages: {shown}{more}. Nobody has looked at them. Make sure that each one "
            "exists and is the one you mean before you install it."
        )
    if install_scripts(diff):
        lines.append("It adds a program that runs by itself when the project is installed.")
    return lines


__all__ = ["install_scripts", "new_packages", "said_about"]
