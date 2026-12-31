"""Texts that went to a model, by their hash, so that later only what changed has to go there.

Packed, readable only by the person, and bounded in size. A missing one costs only a little: the
file is then sent whole again.
"""

from __future__ import annotations

import os
import zlib
from pathlib import Path
from uuid import uuid4

from app.memory.markdown_store import sha256_text
from app.paths import resolve_project_state_dir
from app.security.redaction import SecretRedactor

MOST_BYTES = 64 * 1024 * 1024  # For each project.
LONGEST = 400_000  # Characters of one text.


class Snapshots:
    def __init__(self, project_id: str) -> None:
        self.project_id = project_id

    def _folder(self) -> Path:
        return resolve_project_state_dir(self.project_id, create=True) / "snapshots"

    def _path(self, digest: str) -> Path:
        return self._folder() / digest[:2] / digest

    def keep(self, text: str) -> str:
        """Store ``text`` and return its hash. What holds a secret is not stored."""
        digest = sha256_text(text)
        if len(text) > LONGEST or SecretRedactor().redact_text(text) != text:
            return digest
        path = self._path(digest)
        try:
            if path.is_file():
                os.utime(path)  # The oldest go first, and this one is in use.
                return digest
            for folder in (path.parent.parent, path.parent):
                folder.mkdir(mode=0o700, exist_ok=True)
            part = path.with_name(f".{uuid4().hex}")
            with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
                out.write(zlib.compress(text.encode()))
            os.replace(part, path)
        except OSError:
            pass  # A full disk, for example. It is only the shorter way that is lost.
        return digest

    def text(self, digest: str) -> str | None:
        """The text with this hash, or ``None`` if it is gone or was damaged."""
        try:
            said = zlib.decompress(self._path(digest).read_bytes()).decode()
        except (OSError, zlib.error, UnicodeDecodeError):
            return None
        return said if sha256_text(said) == digest else None

    def trim(self, most: int = MOST_BYTES) -> int:
        """Take away the oldest until ``most`` bytes are left. Returns how many went."""
        found = []
        for path in self._folder().glob("??/*"):
            try:
                about = path.stat()
            except OSError:
                continue
            found.append((about.st_mtime, about.st_size, path))
        left, gone = sum(size for _time, size, _path in found), 0
        for _time, size, path in sorted(found, key=lambda item: item[0]):
            if left <= most:
                break
            path.unlink(missing_ok=True)
            left, gone = left - size, gone + 1
        return gone
