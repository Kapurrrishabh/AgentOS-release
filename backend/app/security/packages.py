"""Getting packages: the one check that needs the internet, and so the one with the fewest rights.

It reaches the index of its packages and nothing else, and what a package wants to run while it is
installed does not run. That was the way in of most attacks through packages. The tests come after
it and have no internet.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict

# Only options that change nothing about where packages come from and what they may do. With
# ``--ignore-scripts=false`` or ``--registry`` in the command it would be another step.
_HARMLESS = frozenset({
    "--ignore-scripts", "--no-package-lock", "--no-audit", "--no-fund", "--prefer-offline",
    "--omit=dev", "--omit=optional", "--include=dev", "--legacy-peer-deps", "--silent", "--quiet",
})  # fmt: skip


class PackageStep(BaseModel):
    model_config = ConfigDict(frozen=True)

    hosts: tuple[str, ...]
    env: dict[str, str]


def package_step(argv: Sequence[str]) -> PackageStep | None:
    """What this command may reach, if all it does is to get packages. Else ``None``.

    Only npm, which puts them into the copy. pip and uv put them where the next check does not find
    them, and build packages on the way.
    """
    if len(argv) < 2 or PurePosixPath(argv[0]).name != "npm" or argv[1] not in {"ci", "install"}:
        return None
    if not set(argv[2:]) <= _HARMLESS:  # Also a name: a package that the project does not ask for.
        return None
    return PackageStep(
        hosts=("registry.npmjs.org",),
        env={
            # These count more than what an ``.npmrc`` of the project says.
            "npm_config_ignore_scripts": "true",
            "npm_config_registry": "https://registry.npmjs.org/",
            "npm_config_audit": "false",
            "npm_config_fund": "false",
            "npm_config_update_notifier": "false",
        },
    )
