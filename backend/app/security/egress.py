"""The one door through which a sandboxed agent reaches its vendor.

A small proxy on a port of this Mac. The sandbox lets the agent reach this port and nothing else, so
a program that ignores the proxy reaches nothing. It passes on encrypted connections to listed names
and does not look into them. Names are looked up here, after the decision, and never by the agent.
An empty list lets nothing through. Each run has a key of its own, because tests may reach ports of
this Mac as well and must not use this one.

The same door leads to the server for free workers. An agent starts such a server itself, so it
would run in the sandbox of the agent, without the database. Here it runs outside, and the agent
gets only a small program that passes words on.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import ipaddress
import secrets
import signal
import socket
import threading
from collections.abc import Iterable, Mapping
from contextlib import suppress
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.here import MAC
from app.providers import own_group
from app.security.env_policy import INSIDE_AN_AGENT, EnvProfile, SubprocessEnvSanitizer

HELLO_BYTES = 16_384  # The first message of TLS, with the name of the server in it.
WAITS = 15.0  # Seconds, for a connection and for that first message.
MOST_AT_ONCE = 64  # Open connections of one agent.
KEY = "AGENTOS_DOOR_KEY"
# From the agent to the door and back, with nothing but programs of macOS. The Python of AgentOS may
# not run in there: for the Keychain it is the program that saved the keys.
_RELAY = (
    "{ printf 'WORKERS %s HTTP/1.1\\r\\nProxy-Authorization: Basic %s\\r\\n\\r\\n' \"$1\" \"$"
    + KEY
    # When the server is gone, the agent has to hear it. The shell alone would wait for ``cat``.
    + "\"; exec cat; } | { /usr/bin/nc 127.0.0.1 \"$2\"; kill $$; }"
)
# Linux does not always have ``nc``, but the shell itself can do it there.
_RELAY_ON_LINUX = (
    # What runs beside the shell gets no input by itself, so that is given another number first.
    'exec 3<>"/dev/tcp/127.0.0.1/$2" 4<&0 || exit 1; '
    "{ printf 'WORKERS %s HTTP/1.1\\r\\nProxy-Authorization: Basic %s\\r\\n\\r\\n' \"$1\" \"$"
    + KEY
    + '"; exec cat <&4; } >&3 & cat <&3; kill $!'
)
SERVERS_AT_ONCE = 2  # Of the server for free workers. Each is a program with a memory of its own.
KEPT = 500  # Attempts that are remembered. A program can try without end.


_NO_KEY = "without the key of this run"


class Passed(BaseModel):
    """One attempt to reach an address, and what became of it."""

    model_config = ConfigDict(extra="forbid")

    host: str
    allowed: bool
    why: str = ""
    sent: int = 0
    received: int = 0


def is_listed(host: str, listed: Iterable[str]) -> bool:
    """Whether ``host`` is named. ``.example.com`` means everything below it, not itself."""
    name = host.rstrip(".").casefold()
    if not name or not name.isascii() or _is_address(name):
        return False
    return any(
        name.endswith(item) and len(name) > len(item) if item.startswith(".") else name == item
        for item in (entry.strip().casefold() for entry in listed)
        if item.strip(".")
    )


def _is_address(text: str) -> bool:
    with suppress(ValueError):
        ipaddress.ip_address(text.strip("[]"))
        return True
    # "2130706433" and "0x7f.1" are addresses for some programs.
    return all(part.isdigit() or part.startswith("0x") for part in text.split("."))


def named_in_hello(data: bytes) -> str | None:
    """The server that a TLS client asks for. ``None`` if this is no such message.

    Whoever is let through to a listed name could ask there for another one.
    """
    try:
        if data[0] != 22 or data[5] != 1:
            return None
        at = 5 + 4 + 2 + 32  # Record, handshake, version, random.
        at += 1 + data[at]  # Session.
        at += 2 + int.from_bytes(data[at : at + 2])  # Ciphers.
        at += 1 + data[at]  # Compression.
        end = at + 2 + int.from_bytes(data[at : at + 2])
        at += 2
        while at + 4 <= end:
            kind, size = int.from_bytes(data[at : at + 2]), int.from_bytes(data[at + 2 : at + 4])
            if kind == 0:
                length = int.from_bytes(data[at + 7 : at + 9])
                return data[at + 9 : at + 9 + length].decode("ascii")
            at += 4 + size
    except (IndexError, UnicodeDecodeError):
        return None
    return None


class Door:
    """The proxy for one run of one agent. ``with Door(hosts) as door: door.env()``.

    It has a thread of its own: while AgentOS waits for an answer of the person, the connections
    of the agent must not stand still.
    """

    def __init__(self, hosts: Iterable[str]) -> None:
        self.hosts = tuple(hosts)
        self.seen: list[Passed] = []
        self.port = 0
        self._key = secrets.token_urlsafe(24)
        self._servers: dict[str, dict[str, Any]] = {}
        self._serving = 0
        self._open: set[asyncio.Task[None]] = set()
        self._ready, self._over = threading.Event(), asyncio.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._failed: BaseException | None = None
        self._thread = threading.Thread(target=self._run, name="agentos-door", daemon=True)

    def __enter__(self) -> Door:
        try:
            self._thread.start()
        except RuntimeError as exc:  # The Mac gives no more threads.
            raise OSError("The filter for addresses did not start.") from exc
        self._ready.wait(WAITS)
        if self._failed is not None or not self.port:
            raise OSError("The filter for addresses did not start.") from self._failed
        return self

    def __exit__(self, *_error: object) -> None:
        if self._loop is not None:
            with suppress(RuntimeError):  # Its loop has ended already.
                self._loop.call_soon_threadsafe(self._over.set)
        if self._thread.ident is not None:
            self._thread.join(3.0)  # A name that is still looked up does not hold up the window.

    def _run(self) -> None:
        try:
            asyncio.run(self._stand_open())
        except Exception as exc:  # noqa: BLE001 - said by whoever waits for the port
            self._failed = exc
        finally:
            self.port = 0
            self._ready.set()

    async def _stand_open(self) -> None:
        self._loop = asyncio.get_running_loop()
        server = await asyncio.start_server(self._meet, "127.0.0.1", 0, limit=HELLO_BYTES * 2)
        self.port = server.sockets[0].getsockname()[1]
        self._ready.set()
        await self._over.wait()
        server.close()
        for task in tuple(self._open):
            task.cancel()
        await asyncio.gather(*self._open, return_exceptions=True)

    def leads_to(self, servers: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """The same servers for the agent, which now run outside of its sandbox."""
        given = []
        for server in servers:
            name = str(server["name"])
            self._servers[name.casefold()] = dict(server)
            given.append(
                {
                    "name": name,
                    "command": "/bin/sh" if MAC else "/bin/bash",
                    "args": [
                        "-c", _RELAY if MAC else _RELAY_ON_LINUX, "relay", name, str(self.port)
                    ],
                    "env": [{"name": KEY, "value": self._said()}],
                }
            )
        return given

    def _said(self) -> str:
        return base64.b64encode(f"agentos:{self._key}".encode()).decode()

    def env(self) -> dict[str, str]:
        """What tells a program to take this way. It holds the key, so it goes to nobody else."""
        way = f"http://agentos:{self._key}@127.0.0.1:{self.port}"
        return {
            "HTTPS_PROXY": way, "https_proxy": way, "HTTP_PROXY": way, "http_proxy": way,
            "NO_PROXY": "", "no_proxy": "", "NODE_USE_ENV_PROXY": "1",
        }  # fmt: skip

    async def _meet(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is None or len(self._open) >= MOST_AT_ONCE:
            writer.close()
            return
        self._open.add(task)
        note = Passed(host="?", allowed=False)
        try:
            await self._serve(reader, writer, note)
        except (OSError, TimeoutError, EOFError, ValueError, asyncio.LimitOverrunError) as exc:
            note.why = note.why or type(exc).__name__
        finally:
            self._open.discard(task)
            # Without the key of this run it was somebody else, and nothing of the agent.
            if note.why != _NO_KEY and len(self.seen) < KEPT:
                self.seen.append(note)
            writer.close()

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, note: Passed
    ) -> None:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), WAITS)
        first, *lines = head.decode("latin-1").split("\r\n")
        method, _, rest = first.partition(" ")
        target = rest.split(" ")[0]
        host, _, port = target.rpartition(":")
        note.host = (host or target)[:200]
        fields = {key.strip().lower(): value.strip() for key, _, value in
                  (line.partition(":") for line in lines)}  # fmt: skip
        if not self._knows(fields.get("proxy-authorization", "")):
            if method == "WORKERS":  # Its answer would be read as words of the server.
                note.why = _NO_KEY
                return None
            return self._refuse(writer, note, 407, _NO_KEY)
        if method == "WORKERS":
            own = self._servers.get(target.casefold())
            if own is None or self._serving >= SERVERS_AT_ONCE:
                note.why = "no such server of this run" if own is None else "too many at once"
                return None
            note.allowed = True
            return await self._serve_own(own, reader, writer, note)
        if method != "CONNECT" or port != "443":
            return self._refuse(writer, note, 403, "only encrypted connections to port 443")
        if not is_listed(host, self.hosts):
            return self._refuse(writer, note, 403, "not on the list")
        found = await self._look_up(host)
        if not found:
            return self._refuse(writer, note, 502, "no public address for it")
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await writer.drain()
        hello = await asyncio.wait_for(self._hello(reader), WAITS)
        asked = named_in_hello(hello)
        if asked is None or asked.casefold() != host.rstrip(".").casefold():
            note.why = f"asked there for {asked or 'nothing that can be read'}"
            return None
        there, back = await self._connect(found)
        note.allowed = True
        try:
            back.write(hello)
            note.sent += len(hello)
            await asyncio.gather(
                self._pass_on(reader, back, note, "sent"),
                self._pass_on(there, writer, note, "received"),
            )
        finally:
            back.close()
        return None

    async def _serve_own(
        self,
        server: Mapping[str, Any],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        note: Passed,
    ) -> None:
        self._serving += 1  # Before the first wait, or many at once would all get in.
        try:
            await self._run_own(server, reader, writer, note)
        finally:
            self._serving -= 1

    async def _run_own(
        self,
        server: Mapping[str, Any],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        note: Passed,
    ) -> None:
        env = SubprocessEnvSanitizer().sanitize(EnvProfile.BASE)
        env |= {INSIDE_AN_AGENT: "1"} | {str(e["name"]): str(e["value"]) for e in server["env"]}
        process = await asyncio.create_subprocess_exec(
            server["command"], *server["args"], env=env,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, start_new_session=True,
        )  # fmt: skip
        own_group.begun(process.pid)
        assert process.stdin is not None and process.stdout is not None
        try:
            await asyncio.gather(
                self._pass_on(reader, process.stdin, note, "sent"),
                self._pass_on(process.stdout, writer, note, "received"),
            )
        finally:
            own_group.send(process.pid, signal.SIGKILL)
            own_group.over(process.pid)
            with suppress(TimeoutError):
                await asyncio.wait_for(process.wait(), 1.0)

    def _knows(self, field: str) -> bool:
        kind, _, value = field.partition(" ")
        try:
            said = base64.b64decode(value, validate=True).decode()
        except ValueError:
            return False
        right = f"agentos:{self._key}".encode()
        return kind.lower() == "basic" and hmac.compare_digest(said.encode(), right)

    @staticmethod
    def _refuse(writer: asyncio.StreamWriter, note: Passed, code: int, why: str) -> None:
        note.why = why
        said = "Proxy Authentication Required" if code == 407 else "Refused by AgentOS"
        more = "Proxy-Authenticate: Basic\r\n" if code == 407 else ""
        writer.write(f"HTTP/1.1 {code} {said}\r\n{more}Content-Length: 0\r\n\r\n".encode())

    @staticmethod
    async def _look_up(host: str) -> list[str]:
        """Its public addresses. A listed name that points into this network is not followed."""
        loop = asyncio.get_running_loop()
        rows = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        found = [str(address[0]) for *_kind, address in rows]
        return list(dict.fromkeys(ip for ip in found if ipaddress.ip_address(ip).is_global))

    @staticmethod
    async def _connect(
        addresses: list[str],
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        """The first one that answers. Often there is an address of a kind this network lacks."""
        for ip in addresses[:4]:
            with suppress(OSError, TimeoutError):
                return await asyncio.wait_for(asyncio.open_connection(ip, 443), WAITS / 3)
        raise OSError("none of its addresses answers")

    @staticmethod
    async def _hello(reader: asyncio.StreamReader) -> bytes:
        data = await reader.readexactly(5)
        size = int.from_bytes(data[3:5])
        if data[0] != 22 or size > HELLO_BYTES:
            return data
        return data + await reader.readexactly(size)

    @staticmethod
    async def _pass_on(
        source: asyncio.StreamReader, target: asyncio.StreamWriter, note: Passed, what: str
    ) -> None:
        with suppress(OSError):
            while data := await source.read(65_536):
                target.write(data)
                setattr(note, what, getattr(note, what) + len(data))
                await target.drain()
        with suppress(OSError, RuntimeError):
            if target.can_write_eof():
                target.write_eof()

