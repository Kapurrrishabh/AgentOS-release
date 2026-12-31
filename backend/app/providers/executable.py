import os
import shutil
from pathlib import Path

from app.here import MAC

# These were tried only on a Mac, with a real account and in the sandbox of macOS. Elsewhere nobody
# knows yet what they need of the home folder, so AgentOS does not offer them.
ONLY_ON_A_MAC = frozenset() if MAC else frozenset({"agy", "copilot"})


def only_on_a_mac(provider: str) -> bool:
    """Whether this coding agent, by the name that AgentOS has for it, cannot be used here."""
    return {"antigravity": "agy"}.get(provider, provider) in ONLY_ON_A_MAC


def find_provider_executable(name: str) -> str | None:
    """Find a coding agent's program.

    ``AGENTOS_PROVIDER_PATH`` replaces the search with your own list of folders.
    """
    override = os.environ.get("AGENTOS_PROVIDER_PATH")
    if override is not None:
        return shutil.which(name, path=override) if override else None
    if name in ONLY_ON_A_MAC:
        return None
    candidates = (
        f"/opt/homebrew/bin/{name}",
        f"/usr/local/bin/{name}",
        f"$HOME/.local/bin/{name}",
    )
    for candidate in candidates:
        candidate = candidate.replace("$HOME", str(Path.home()))
        if Path(candidate).is_file():
            return candidate
    resolved = shutil.which(name)
    if resolved:
        resolved_path = Path(resolved)
        if "globalStorage/github.copilot-chat" not in str(resolved_path):
            return str(resolved_path)
    return None
