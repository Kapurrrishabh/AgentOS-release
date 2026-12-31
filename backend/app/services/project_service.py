"""Map a folder to its one Project row by canonical Git root, never by "first project found"."""

from __future__ import annotations

import math
import re
import subprocess
from collections import Counter
from contextlib import suppress
from pathlib import Path, PurePosixPath

from sqlalchemy.orm import Session

from app.database.models import Project
from app.security.file_policy import FileOperation, FilePolicyConfig, SafeFilePolicy
from app.security.git import ShownFiles, run_git

_COMMON_WORDS = frozenset(
    "add all and any are but can did fix for get has have how its let new not now old one our out "
    "run see set she that the too two use was way who why you "
    "about after also before code does done each each file files from have into just like make "
    "more most only project should some step than that their them then there these they this "
    "using what when where which will with work works would write your".split()
)
MAX_RELEVANT_FILES = 8  # Four left out every second file that a larger change needed.
LEAST_SHARE = 0.3  # Of the best score, for more than four files.
_CODE_WITH_IMPORTS = {".py", ".js", ".mjs", ".ts", ".jsx", ".tsx"}
NEIGHBOUR = 0.4  # Of its score goes to what a file imports, and to what imports it.
_IMPORTS = re.compile(
    r"^[ \t]*(?:from[ \t]+([\w.]+)[ \t]+import[ \t]+([\w, \t(]+)|import[ \t]+([\w., \t]+))"
    r"|(?:from|require\(|import)[ \t]*[\"']([^\"']+)[\"']",
    re.M,
)
MAX_SCANNED_FILES = 3000
MAX_SCANNED_BYTES = 100_000


def canonical_project_root(path: str | Path) -> Path:
    """Return the main working tree that contains ``path``, or ``path`` itself outside Git.

    A task worktree maps back to the repository it belongs to.
    """
    start = Path(path).expanduser().resolve()
    cwd = start if start.is_dir() else start.parent
    try:
        common = run_git(
            cwd, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False, timeout=5
        )
        top = run_git(cwd, "rev-parse", "--show-toplevel", check=False, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return start
    if common.returncode == 0:
        git_dir = Path(common.stdout.strip())
        if git_dir.name == ".git":
            return git_dir.parent.resolve()
    if top.returncode == 0 and top.stdout.strip():
        return Path(top.stdout.strip()).resolve()
    return start


def detect_default_branch(root: str | Path) -> str:
    """Read the default branch from local refs only; no network access."""
    for args in (
        ("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"),
        # Without a remote, these names say more than the branch that happens to be checked out.
        ("for-each-ref", "--count=1", "--format=%(refname:short)", "refs/heads/main"),
        ("for-each-ref", "--count=1", "--format=%(refname:short)", "refs/heads/master"),
        # Works on a repository with no commits, where rev-parse does not.
        ("symbolic-ref", "--quiet", "--short", "HEAD"),
    ):
        try:
            result = run_git(root, *args, check=False, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            continue
        branch = result.stdout.strip().removeprefix("origin/")
        if result.returncode == 0 and branch:
            return branch
    return "main"


def repository_problem(root: str | Path) -> str | None:
    """Say what is missing before agents can work in ``root``, or return ``None``."""
    path = Path(root)
    if not (path / ".git").exists():
        return (
            f"{path} is not a Git repository. AgentOS needs one, so that every change can be "
            "reviewed and undone. Run: git init && git add . && git commit -m 'Start'"
        )
    if run_git(path, "rev-parse", "--verify", "HEAD", check=False).returncode != 0:
        return f"{path} has no commits yet. Run: git add . && git commit -m 'Start'"
    taken = run_git(path, "rev-parse", "--verify", "--quiet", "refs/heads/agentos", check=False)
    if taken.returncode == 0:
        return (
            "Your branch 'agentos' is in the way: AgentOS keeps its work in branches below that "
            "name. Rename it: git branch -m agentos my-agentos"
        )
    if run_git(path, "var", "GIT_COMMITTER_IDENT", check=False).returncode != 0:
        return (
            "Git does not know your name yet, so no change could be saved. Run: "
            "git config --global user.name 'Your Name' && "
            "git config --global user.email 'you@example.com'"
        )
    return None


def no_branch_problem(root: str | Path) -> str | None:
    """Changes go back to the branch the person is on, so there has to be one."""
    if run_git(root, "symbolic-ref", "--quiet", "HEAD", check=False).returncode == 0:
        return None
    return "Your project is on no branch, so a change could not be merged. Run: git switch <branch>"


def project_at(db: Session, root: str | Path) -> Project | None:
    """The project whose top folder is ``root``, also if it is written in other capitals.

    On a Mac both are the same folder. Taken for another project, it would lose its settings, such
    as ``LOCAL_ONLY``.
    """
    exact = db.query(Project).filter(Project.root_path == str(root)).one_or_none()
    if exact is not None:
        return exact
    for project in db.query(Project):
        if project.root_path.casefold() == str(root).casefold():
            with suppress(OSError):
                if Path(project.root_path).samefile(root):
                    return project
    return None


def find_project(db: Session, path: str | Path) -> Project | None:
    return project_at(db, canonical_project_root(path))


def ensure_project(db: Session, path: str | Path, summary: str = "") -> Project:
    root = canonical_project_root(path)
    project = project_at(db, root)
    if project is None:
        project = Project(
            name=root.name or "project",
            root_path=str(root),
            default_branch=detect_default_branch(root),
            project_summary=summary or f"Project at {root}",
        )
        db.add(project)
        db.commit()
        db.refresh(project)
    return project


def find_relevant_files(root: Path, text: str) -> list[str]:
    """Rank the project's files by how much they are about ``text`` (BM25 plus the file name)."""
    from app.services.surroundings import is_for_agents  # It leads to modules that need this one.

    # A step's description ends with what the person asked for; only that says something.
    wording = text.rsplit("Objective:", 1)[-1]
    asked = wording.lower()
    common = {_stem(word) for word in _COMMON_WORDS}
    # Split like the files below, so that "count_words" finds the file that defines it.
    words = {word for word in _tokens(wording) if len(word) > 2 and word not in common}
    # "io" says something if there is a file named io.py.
    short = {word for word in _tokens(wording) if len(word) == 2}
    if not words and not short:
        return []
    policy, config = SafeFilePolicy(), FilePolicyConfig()
    listed = run_git(
        root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", check=False
    ).stdout.split("\0")
    words |= short & {_stem(Path(name).stem.lower()) for name in listed if name}
    if not words:
        return []
    counts: dict[str, Counter[str]] = {}
    lengths: dict[str, int] = {}
    in_name: dict[str, set[str]] = {}
    imports: dict[str, set[str]] = {}
    shown = ShownFiles(root)
    for relative in [name for name in listed if name][:MAX_SCANNED_FILES]:
        if relative not in shown:
            continue  # A link to a file that Git ignores.
        if is_for_agents(relative, wording):
            continue  # Rules for whoever works here have a way of their own.
        decision = policy.evaluate(root, relative, FileOperation.READ, config)
        if not decision.allowed or decision.resolved_path is None:
            continue
        path = Path(decision.resolved_path)
        try:
            if path.stat().st_size > MAX_SCANNED_BYTES:
                continue
            body = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        tokens = _tokens(body)
        in_name[relative] = set(_tokens(relative)) & words
        counts[relative] = Counter(token for token in tokens if token in words)
        lengths[relative] = len(tokens)
        imports[relative] = _imported(body)
    if not counts:
        return []
    average = sum(lengths.values()) / len(lengths) or 1.0
    spread = Counter(word for found in counts.values() for word in found)
    wants_tests = bool(re.search(r"\btests?\b|\bcoverage\b", asked))
    wants_docs = bool(re.search(r"\bdocs?\b|\bdocument\w*|\breadme\b", asked))
    scores: Counter[str] = Counter()
    for relative, found in counts.items():
        norm = 1.2 * (0.25 + 0.75 * lengths[relative] / average)
        score = 0.0
        for word in words:
            rarity = math.log(1 + len(counts) / (1 + spread[word]))
            frequency = found[word]
            score += rarity * frequency * 2.2 / (frequency + norm) if frequency else 0.0
            score += rarity * 1.5 if word in in_name[relative] else 0.0
        parts = Path(relative).parts
        is_test = Path(relative).name.startswith("test") or "tests" in parts
        is_text = Path(relative).suffix.lower() in {".md", ".rst", ".txt", ".json", ".lock"}
        if (is_test and not wants_tests) or (is_text and not wants_docs):
            score *= 0.5
        if score > 0:
            scores[relative] = score  # type: ignore[assignment]
    if not scores:
        return []
    # What the best ones use, and who uses them, often has to change as well, also if no word of
    # the request stands in it.
    for best, score in scores.most_common(3):
        stem = PurePosixPath(best).stem
        for other in counts:
            near = PurePosixPath(other).stem in imports[best] or stem in imports[other]
            if other != best and near:
                scores[other] += score * NEIGHBOUR  # type: ignore[assignment]
    enough = scores.most_common(1)[0][1] * LEAST_SHARE
    best_ones = scores.most_common(MAX_RELEVANT_FILES)
    return [name for n, (name, score) in enumerate(best_ones) if n < 4 or score >= enough]


def neighbours_of(root: Path, names: list[str]) -> list[str]:
    """What these files import, and what imports them. Without files that Git does not know."""
    listed = run_git(root, "ls-files", "-z", check=False).stdout.split("\0")
    shown, imports = ShownFiles(root), {}
    for name in [item for item in listed if item][:MAX_SCANNED_FILES]:
        path = root / name
        if name not in shown or path.suffix.lower() not in _CODE_WITH_IMPORTS:
            continue
        try:
            if path.stat().st_size <= MAX_SCANNED_BYTES:
                imports[name] = _imported(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
    stems = {PurePosixPath(name).stem for name in names}
    used = {stem for name in names for stem in imports.get(name, ())}
    return [
        name
        for name, its in imports.items()
        if name not in names and (PurePosixPath(name).stem in used or stems & its)
    ]


def what_it_imports(root: Path, texts: list[str]) -> list[str]:
    """The files of the project that these texts import, also if the texts are not saved there."""
    stems = {stem for text in texts for stem in _imported(text)}
    listed = run_git(root, "ls-files", "-z", check=False).stdout.split("\0")
    shown = ShownFiles(root)
    return [
        name for name in listed
        if name and PurePosixPath(name).stem in stems and name in shown
        and PurePosixPath(name).suffix.lower() in _CODE_WITH_IMPORTS
    ]  # fmt: skip


def _imported(body: str) -> set[str]:
    """The last names of all modules that a file imports, in Python or JavaScript."""
    found: set[str] = set()
    for whole, names, plain, path in _IMPORTS.findall(body):
        for item in [whole, *names.split(","), *plain.split(",")]:
            found.add(item.strip(" \t(").partition(" ")[0].rpartition(".")[2])
        found.add(PurePosixPath(path).stem)
    return found - {""}


def _stem(word: str) -> str:
    return word[:-1] if len(word) > 4 and word.endswith("s") else word


def _tokens(text: str) -> list[str]:
    """Split text and identifiers: ``cancelTask`` and ``cancel_task`` both contain "cancel"."""
    spaced = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
    return [_stem(word) for word in re.findall(r"[a-z][a-z0-9]+", spaced.lower())]
