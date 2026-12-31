#!/usr/bin/env python3
"""Pack AgentOS for people who try it: one zip file with the program, the installer and the guide.

    python3 scripts/pack_for_testers.py --out dist
    python3 scripts/pack_for_testers.py --out dist --address https://.../agentos-0.3.5-beta.zip

With the address where the file will be, it also writes two scripts, which people start with one
line: ``get.sh`` for macOS and Linux, and ``install.ps1`` for Windows. Both belong beside the zip
file. The checksum of the package stands in ``get.sh``, and the one of ``get.sh`` in
``install.ps1``: so each takes only what belongs to it.

The project folder also holds reports, tests and notes that are nothing for others. So the files
are named here one by one, and each is searched for names of this Mac and for keys. If one is
found, or if there is no licence, nothing is packed.
"""

from __future__ import annotations

import argparse
import pwd
import re
import shutil
import sys
import tempfile
import zipfile
from os import getuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release import LOCKS, ROOT, ReleaseError, _run, about_wheel, build, git, sha256  # noqa: E402

GUIDE = "docs/USER_GUIDE.md"
GET = "scripts/get.sh"
WINDOWS = "scripts/install.ps1"
FIRST = "READ ME FIRST.md"
FILES = (
    "LICENSE", "CHANGELOG.md", "scripts/install.sh", "scripts/uninstall.sh", "scripts/release.py",
    *(f"backend/{name}" for name in LOCKS),
)  # fmt: skip
A_KEY = re.compile(
    r"AIza[\w-]{30,}|sk-[\w-]{20,}|gsk_\w{20,}|gh[pousr]_\w{30,}|nvapi-[\w-]{20,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
AN_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]*[a-z]", re.I)
# Nothing that Bash or PowerShell would read as more than a text between two quotes.
AN_HTTPS_ADDRESS = re.compile(r"https://[\w.-]+(?:/[\w.%+~-]+)+", re.ASCII)
NOBODY = re.compile(r"@(?:[\w-]+\.)*(?:example|test|invalid|localhost)\b|@example\.|^git@", re.I)


def about_this_mac(root: Path) -> tuple[set[str], set[str]]:
    """What would tell a stranger who made this: what may stand nowhere, in no spelling, and the
    single names, as they are written. If one is an ordinary word of the guide as well, nothing is
    packed, and a person has to look."""
    said = {Path.home().name, str(Path.home())}
    said |= {(git(root, "config", key) or "").strip() for key in ("user.name", "user.email")}
    if sys.platform == "darwin":
        full = _run(["id", "-F"], "The name of this account").strip()  # "Jane Roe"
    else:
        full = pwd.getpwuid(getuid()).pw_gecos.split(",")[0]
    whole = {word.casefold() for word in (*said, full) if len(word) > 3}
    return whole, {word for word in full.split() if len(word) > 3}


def private_in(name: str, data: bytes, words: tuple[set[str], set[str]]) -> list[str]:
    """What must not leave this Mac, without repeating it."""
    text = data.decode("utf-8", errors="ignore")
    whole, single = words
    named = any(word in text.casefold() for word in whole) or any(
        re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text) for word in single
    )
    found = ["a name of this Mac or its owner"] if named else []
    if A_KEY.search(text):
        found.append("something like a key")
    if any(not NOBODY.search(one) for one in AN_ADDRESS.findall(text)) and name.endswith(".md"):
        found.append("an e-mail address")
    return found


def pack(root: Path, out: Path, python: str = sys.executable) -> Path:
    if missing := [name for name in (*FILES, GUIDE) if not (root / name).is_file()]:
        raise ReleaseError(f"Missing: {', '.join(missing)}. Nothing was packed.")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="agentos-testers-") as folder:
        work = Path(folder)
        wheel, _fingerprint = build(root, work / "made", python)
        version = about_wheel(wheel)["version"]
        top = work / f"agentos-{version}-beta"
        for name in FILES:
            (top / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(root / name, top / name)
        shutil.copy2(wheel, top / wheel.name)
        guide = (root / GUIDE).read_text(encoding="utf-8")
        # The other documents are for those who work on AgentOS. They are not in the file.
        guide = re.sub(r"\[([^\]]+)\]\((?!http|#)[^)]*\)", r"\1", guide)
        (top / FIRST).write_text(guide, encoding="utf-8")
        words, wrong = about_this_mac(root), []
        for path in sorted(top.rglob("*")):
            if path.suffix == ".whl":
                with zipfile.ZipFile(path) as packed:
                    parts = [(name, packed.read(name)) for name in packed.namelist()]
            else:
                parts = [(str(path.relative_to(top)), path.read_bytes())] if path.is_file() else []
            wrong += [f"{n}: {why}" for n, data in parts for why in private_in(n, data, words)]
        if wrong:
            raise ReleaseError("Nothing was packed, because of:\n  " + "\n  ".join(wrong))
        made = Path(shutil.make_archive(str(work / top.name), "zip", work, top.name))
        done = out / made.name
        shutil.copyfile(made, done)
    return done


def _fill_in(source: Path, target: Path, **values: str) -> Path:
    """Each place, such as ``@VERSION@``, stands there once and between quotes."""
    text = source.read_text(encoding="utf-8")
    for name, value in values.items():
        if len(places := re.findall(rf"([\"'])@{name}@\1", text)) != 1:
            raise ReleaseError(f"{source.name} has no place for {name}.")
        text = text.replace(f"{places[0]}@{name}@{places[0]}", f"{places[0]}{value}{places[0]}")
    target.write_bytes(text.encode())
    target.chmod(0o755)
    return target


def write_get(root: Path, packed: Path, address: str) -> Path:
    """The script for ``curl ... | bash``, for exactly this package at exactly this address."""
    if not AN_HTTPS_ADDRESS.fullmatch(address) or not address.endswith(f"/{packed.name}"):
        raise ReleaseError(f"The address has to begin with https:// and end with /{packed.name}.")
    version = packed.name.removeprefix("agentos-").removesuffix("-beta.zip")
    return _fill_in(
        root / GET, packed.with_name(Path(GET).name),
        VERSION=version, ADDRESS=address, CHECKSUM=sha256(packed),
    )  # fmt: skip


def write_windows(root: Path, get: Path, packed: Path, address: str) -> Path:
    """The script for ``irm ... | iex``. It runs exactly this ``get.sh``, from the same folder."""
    if not (root / WINDOWS).read_bytes().isascii():
        raise ReleaseError(f"{WINDOWS} may only have letters of ASCII. PowerShell 5.1 guesses.")
    version = packed.name.removeprefix("agentos-").removesuffix("-beta.zip")
    return _fill_in(
        root / WINDOWS, packed.with_name(Path(WINDOWS).name), VERSION=version,
        ADDRESS=f"{address.rpartition('/')[0]}/{get.name}", CHECKSUM=sha256(get),
    )  # fmt: skip


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pack AgentOS for testers.")
    parser.add_argument("--out", type=Path, default=ROOT / "dist")
    parser.add_argument(
        "--address", help="where the file will be; then get.sh and install.ps1 are written as well"
    )
    options = parser.parse_args(arguments)
    try:
        done = pack(ROOT, options.out)
        print(f"{done}\nSHA-256: {sha256(done)}")
        if options.address:
            print(get := write_get(ROOT, done, options.address))
            print(write_windows(ROOT, get, done, options.address))
    except ReleaseError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
