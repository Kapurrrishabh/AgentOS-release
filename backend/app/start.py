"""The first thing that runs: looks at the settings, then starts the program.

The database is opened while the program is loaded. So a wrong setting has to be found before that,
or it ends in a page of Python errors instead of one sentence.
"""

from __future__ import annotations

import json
import os
import sys

from pydantic import ValidationError

from app.config import get_settings
from app.here import WSL, without_windows
from app.paths import DatabaseConfigError, validate_sqlite_database_url


def wrong_setting() -> tuple[str, str] | None:
    """The name of what is wrong and a sentence about it. The value is never shown."""
    try:
        validate_sqlite_database_url(get_settings().database_url, source="AGENTOS_DATABASE_URL")
    except ValidationError as exc:
        first = exc.errors()[0]
        name = "AGENTOS_" + "_".join(str(part) for part in first["loc"]).upper()
        return "INVALID_SETTING", (
            f"The setting {name} cannot be used: {first['msg']}. Correct it, or remove it with: "
            f"unset {name}"
        )
    except DatabaseConfigError as exc:
        return exc.reason_code, f"{exc} To use the usual database: unset AGENTOS_DATABASE_URL"
    return None


def main() -> None:
    if WSL:
        os.environ["PATH"] = without_windows(os.environ.get("PATH", "")) or "/usr/bin:/bin"
    if (wrong := wrong_setting()) is not None:
        code, message = wrong
        if "--json" in sys.argv[1:]:
            print(json.dumps({"ok": False, "code": code, "message": message}, indent=2))
        else:
            print(f"{code}: {message}")
        raise SystemExit(2)
    from app.cli import main as start

    start()
