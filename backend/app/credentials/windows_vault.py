"""Keys in WSL: Windows itself protects them.

WSL has no key store of its own. So the keys lie in a file of AgentOS, locked with AES-256-GCM. The
key to that file is locked by Windows (DPAPI) for the account that is signed in: without that
account, on this computer, nobody can open it, also not with a copy of both. Windows is asked once
per window, because each time takes about a second.

As with the key stores of other systems, a program that runs with all your rights can ask for a key
as AgentOS does. Programs that AgentOS starts for agents and checks cannot: neither the file nor
Windows is there in their sandbox.
"""

from __future__ import annotations

import base64
import fcntl
import json
import os
import re
import secrets
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any

from app.credentials.security import SecureBackendError
from app.here import WSL, windows_disks
from app.paths import resolve_app_paths

_POWERSHELL = "System32/WindowsPowerShell/v1.0/powershell.exe"
# Only the one of Windows, never a file of this name in a project or a folder of the person.
_OF_WINDOWS = re.compile(rf"^(?:/[^/]+)?/[a-z]/windows/{re.escape(_POWERSHELL.casefold())}$")
_REFUSED = 9  # Said by the script below, and by nothing else.
_WAITS = 60  # Seconds. The first time after a start, Windows can take long.
_PURPOSE = b"AgentOS keys 1"
_ASK = """\
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Security
$line = [Console]::In.ReadLine()
if (-not $line) { $line = @($input)[0] }
$given = [Convert]::FromBase64String($line)
$purpose = [Text.Encoding]::ASCII.GetBytes('%s')
try {
  $done = [Security.Cryptography.ProtectedData]::%s($given, $purpose, 'CurrentUser')
} catch { exit 9 }
[Console]::Out.Write([Convert]::ToBase64String($done))
"""


class VaultError(SecureBackendError):
    """The keys cannot be read or saved. What is there stays as it is."""


def powershell() -> Path | None:
    """The PowerShell that belongs to Windows, if this Linux may start it."""
    if not WSL:
        return None
    for disk in windows_disks():
        place = disk / "Windows" / _POWERSHELL
        with suppress(OSError):
            if place.is_file() and _OF_WINDOWS.match(str(place.resolve()).casefold()):
                return place
    return None


class RefusedError(VaultError):
    """Windows has answered, and does not open it for this account."""


def _ask_windows(what: str, given: bytes) -> bytes:
    program = powershell()
    if program is None:
        raise VaultError(
            "Windows does not answer. AgentOS keeps keys only where Windows protects them. In "
            "/etc/wsl.conf, interop and automount have to be on"
        )
    script = _ASK % (_PURPOSE.decode(), what)
    words = ["-NoProfile", "-NonInteractive", "-EncodedCommand",
             base64.b64encode(script.encode("utf-16-le")).decode()]  # fmt: skip
    try:
        done = subprocess.run(  # noqa: S603 - the program of Windows, and the key is no argument
            [str(program), *words], input=base64.b64encode(given) + b"\n", capture_output=True,
            timeout=_WAITS, check=False, cwd="/",
        )  # fmt: skip
        if done.returncode == _REFUSED:
            raise RefusedError("Windows could not open or lock the keys of AgentOS.")
        if done.returncode != 0:  # WSL ends like this, too, if it does not reach Windows.
            raise VaultError("Windows did not answer when it was asked about the keys.")
        return base64.b64decode(done.stdout.strip(), validate=True)
    except (OSError, subprocess.SubprocessError, ValueError):
        # Never with what Windows said: it could repeat what it was given.
        raise VaultError("Windows did not answer when it was asked about the keys.") from None


_opened: dict[Path, tuple[str, bytes]] = {}
_one_at_a_time = threading.RLock()


class WindowsVault:
    """Has the methods of ``keyring``, so that the rest of AgentOS sees no difference."""

    priority = 9

    def __init__(self, file: Path | None = None) -> None:
        self._file = file or resolve_app_paths().config_dir / "keys.json"

    def problem(self) -> str | None:
        """Whether Windows really locks and opens something here. ``None`` if it does."""
        try:
            told = self._read()
            if told["key"]:
                _opened.pop(self._file, None)  # Asked anew, and not what this window remembers.
                self._key(told)
            elif _ask_windows("Unprotect", _ask_windows("Protect", _PURPOSE)) != _PURPOSE:
                return "Windows could not open what it has locked"
        except VaultError as exc:
            return str(exc)
        return None

    def get_password(self, service: str, username: str) -> str | None:
        with _one_at_a_time, self._alone():
            told = self._read()
            entry = told["entries"].get(_name(service, username))
            if entry is None:
                return None
            return self._unlock(self._key(told), entry, service, username)

    def set_password(self, service: str, username: str, password: str) -> None:
        with _one_at_a_time, self._alone():
            told = self._read()
            key = self._key(told)
            told["entries"][_name(service, username)] = self._lock(key, password, service, username)
            self._write(told)

    def delete_password(self, service: str, username: str) -> None:
        with _one_at_a_time, self._alone():
            told = self._read()
            if told["entries"].pop(_name(service, username), None) is not None:
                self._write(told)

    # -- the file ----------------------------------------------------------------------------

    @contextmanager
    def _alone(self) -> Iterator[None]:
        """Two windows never write at the same time: one would lose what the other saved."""
        self._file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock = os.open(f"{self._file}.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield
        finally:
            os.close(lock)

    def _read(self) -> dict[str, Any]:
        try:
            handle = os.open(self._file, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return {"version": 1, "key": "", "entries": {}}
        except OSError:
            raise VaultError(f"{self._file} cannot be read") from None
        with open(handle, encoding="utf-8") as file:
            facts = os.fstat(file.fileno())
            if facts.st_uid != os.geteuid() or facts.st_mode & 0o022:
                raise VaultError(f"{self._file} can be changed by others")
            try:
                told = json.load(file)
                fits = told["version"] == 1 and isinstance(told["key"], str)
                fits = fits and isinstance(told["entries"], dict)
            except (ValueError, KeyError, TypeError, RecursionError):
                fits = False
        if not fits:
            # Never begun anew by itself: that would throw away every key that is in there.
            raise VaultError(f"{self._file} is damaged. Move it away, and save your keys again")
        return told

    def _write(self, told: dict[str, Any]) -> None:
        new = self._file.with_name(f"{self._file.name}.{secrets.token_hex(6)}")
        try:
            handle = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with open(handle, "w", encoding="utf-8") as file:
                json.dump(told, file)
                file.flush()
                os.fsync(file.fileno())
            os.replace(new, self._file)
        except OSError:
            with suppress(OSError):
                new.unlink()
            raise VaultError(f"{self._file} cannot be written") from None

    # -- the locks ---------------------------------------------------------------------------

    def _key(self, told: dict[str, Any]) -> bytes:
        """The key to the entries. The first time one is made, and Windows locks it."""
        if not told["key"]:
            if told["entries"]:
                raise VaultError(f"{self._file} is damaged. Move it away, and save your keys again")
            key = secrets.token_bytes(32)
            told["key"] = base64.b64encode(_ask_windows("Protect", key)).decode()
            # Only what can be opened again is of use.
            if _ask_windows("Unprotect", base64.b64decode(told["key"])) != key:
                raise VaultError("Windows could not open what it has locked")
            _opened[self._file] = told["key"], key
        known = _opened.get(self._file)
        if known is None or known[0] != told["key"]:
            try:
                locked = base64.b64decode(told["key"], validate=True)
            except ValueError:
                raise VaultError(f"{self._file} is damaged") from None
            try:
                known = told["key"], _ask_windows("Unprotect", locked)
            except RefusedError as exc:  # Not if it only took too long: the keys are good then.
                raise VaultError(
                    f"{str(exc).rstrip('.')}. If somebody else has set your password of Windows "
                    f"anew, these keys are lost: move {self._file} away, and save them again"
                ) from None
            if len(known[1]) != 32:
                raise VaultError(f"{self._file} is damaged")
            _opened[self._file] = known
        return known[1]

    def _lock(self, key: bytes, password: str, service: str, username: str) -> str:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce = secrets.token_bytes(12)
        # Locked together with its name, so that nobody can put one key in the place of another.
        locked = AESGCM(key).encrypt(nonce, password.encode(), _name(service, username).encode())
        return base64.b64encode(nonce + locked).decode()

    def _unlock(self, key: bytes, entry: object, service: str, username: str) -> str:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        try:
            raw = base64.b64decode(str(entry), validate=True)
            name = _name(service, username).encode()
            return AESGCM(key).decrypt(raw[:12], raw[12:], name).decode()
        except (InvalidTag, ValueError):
            raise VaultError("A saved key cannot be opened. Save it again") from None


def _name(service: str, username: str) -> str:
    return json.dumps([service, username])
