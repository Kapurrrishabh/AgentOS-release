"""The two lists in docs/USER_GUIDE.md that are made from the program itself."""

from __future__ import annotations

from pathlib import Path

GUIDE = Path(__file__).resolve().parents[1] / "docs" / "USER_GUIDE.md"


def _around(name: str, text: str) -> tuple[str, str, str]:
    begin, end = f"<!-- {name}:begin -->\n", f"<!-- {name}:end -->"
    before, found, rest = text.partition(begin)
    inside, closed, after = rest.partition(end)
    if not found or not closed:
        raise SystemExit(f"{GUIDE.name} needs the lines {begin.strip()} and {end}.")
    return before + begin, inside, end + after


def written(name: str) -> str:
    """What stands there now."""
    return _around(name, GUIDE.read_text(encoding="utf-8"))[1]


def write(name: str, text: str) -> None:
    before, _old, after = _around(name, GUIDE.read_text(encoding="utf-8"))
    GUIDE.write_text(before + text + after, encoding="utf-8")
