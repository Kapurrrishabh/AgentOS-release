"""Starts ``bwrap`` with a filter for system calls. It runs alone, without the rest of AgentOS.

    python fence_run.py '["/usr/bin/bwrap", ...]' program and its words

The filter closes what the world of its own leaves open. The most important one: in WSL a program
could talk to Windows itself through a socket that no network of its own keeps back, and Windows
would start anything for it, outside of the sandbox.

If AgentOS opened a door to a few addresses for this program (``app/security/egress.py``), the door
stands on a port outside, where the program does not get to. This file then passes the bytes on:
from a port inside through a socket that is a file, and from there to the door. Only the door
decides.
"""

import ctypes
import json
import os
import platform
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading

_EPERM, _ENOSYS = 1, 38
_AF_VSOCK = 40
_NEW_USER = 0x10000000  # A child with users of its own could become an administrator in there.
# The number of each call, and which computer it is about: socket, clone, clone3, and what is shut.
_CALLS = {
    "x86_64": (0xC000003E, 41, 56, 435,
               (246, 248, 249, 250, 272, 298, 308, 321, 323, 425, 426, 427)),
    "aarch64": (0xC00000B7, 198, 220, 435,
                (104, 217, 218, 219, 97, 241, 268, 280, 282, 425, 426, 427)),
}  # fmt: skip
# kexec_load, add_key, request_key, keyctl, unshare, perf_event_open, setns, bpf, userfaultfd, and
# io_uring, which opens sockets without the call for it.
_LOAD, _EQUAL, _AT_LEAST, _ANY_BIT, _RETURN = 0x20, 0x15, 0x35, 0x45, 0x06
_ALLOW, _REFUSE = 0x7FFF0000, 0x00050000


def rules(machine: str) -> bytes:
    """The filter, as the kernel reads it. Raises ``KeyError`` for a computer it does not know."""
    kind, open_socket, clone, clone3, shut = _CALLS[machine]
    steps = [(_LOAD, 0, 0, 4), (_EQUAL, "", "refuse", kind), (_LOAD, 0, 0, 0)]
    if machine == "x86_64":  # The same calls again under other numbers.
        steps.append((_AT_LEAST, "refuse", "", 0x40000000))
    steps += [(_EQUAL, "refuse", "", number) for number in shut]
    steps += [
        (_EQUAL, "unknown", "", clone3),  # Its flags cannot be seen here. Programs then take clone.
        (_EQUAL, "clone", "", clone), (_EQUAL, "socket", "", open_socket), (_RETURN, 0, 0, _ALLOW),
        "clone", (_LOAD, 0, 0, 16), (_ANY_BIT, "refuse", "", _NEW_USER), (_RETURN, 0, 0, _ALLOW),
        "socket", (_LOAD, 0, 0, 16), (_EQUAL, "refuse", "", _AF_VSOCK), (_RETURN, 0, 0, _ALLOW),
        "unknown", (_RETURN, 0, 0, _REFUSE | _ENOSYS),
        "refuse", (_RETURN, 0, 0, _REFUSE | _EPERM),
    ]  # fmt: skip
    places, plain = {}, []
    for step in steps:
        if isinstance(step, str):
            places[step] = len(plain)
        else:
            plain.append(step)
    said = b""
    for at, (code, yes, no, value) in enumerate(plain):
        jumps = [places[to] - at - 1 if to else 0 for to in (yes, no)]
        said += struct.pack("=HBBI", code, *jumps, value)
    return said


def _as_a_file(said: bytes) -> int:
    handle = os.memfd_create("agentos-filter", 0)  # Inherited by ``bwrap``.
    os.write(handle, said)
    os.lseek(handle, 0, os.SEEK_SET)
    return handle


def _pass_on(here: socket.socket, there: socket.socket) -> None:
    try:
        while said := here.recv(65536):
            there.sendall(said)
    except OSError:
        pass
    finally:
        try:
            there.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _join(one: socket.socket, reach) -> None:  # type: ignore[no-untyped-def]
    try:
        other = reach()
    except OSError:
        one.close()
        return
    back = threading.Thread(target=_pass_on, args=(other, one), daemon=True)
    back.start()
    _pass_on(one, other)
    back.join()
    one.close()
    other.close()


def _serve(listening: socket.socket, reach) -> None:  # type: ignore[no-untyped-def]
    while True:
        try:
            one, _ = listening.accept()
        except OSError:
            return
        threading.Thread(target=_join, args=(one, reach), daemon=True).start()


def _reach(kind: int, where: object):  # type: ignore[no-untyped-def]
    def reach() -> socket.socket:
        there = socket.socket(kind, socket.SOCK_STREAM)
        there.connect(where)  # type: ignore[arg-type]
        return there

    return reach


def door_in(env) -> int:  # type: ignore[no-untyped-def]
    """The port of the door that AgentOS opened for this program, or 0."""
    said = env.get("HTTPS_PROXY", "")
    if said.startswith("http://agentos:") and "@127.0.0.1:" in said:
        port = said.rpartition(":")[2]
        return int(port) if port.isdigit() else 0
    return 0


def _ended(code: int) -> int:
    return code if code >= 0 else 128 - code


def _this_python() -> list[str]:
    """What the relay needs inside, if this Python does not belong to Linux itself."""
    this = os.path.realpath(sys.executable)
    if this.startswith("/usr/"):
        return []
    whole = os.path.dirname(os.path.dirname(this))
    parts = (os.path.join(whole, name) for name in ("bin", "lib", "lib64"))
    return [word for part in parts if os.path.exists(part) for word in ("--ro-bind", part, part)]


def _first_inside(told: int) -> int:
    """A handle for the first process in there, or -1. Its number alone could soon mean another."""
    said = b""
    while part := os.read(told, 4096):
        said += part
    os.close(told)
    try:
        return os.pidfd_open(json.loads(said)["child-pid"])
    except (OSError, ValueError, KeyError):
        return -1  # ``bwrap`` did not get that far.


def _end_all(process: subprocess.Popen[bytes], first: int) -> None:
    """Come back only when nothing is left in there: AgentOS looks at the files next.

    With its first process the kernel ends all others in there. This one has asked to become the
    parent of whoever loses theirs, so it can wait for the first one.
    """
    if process.poll() is None:
        process.kill()
    if first >= 0:
        try:
            signal.pidfd_send_signal(first, signal.SIGKILL)
        except OSError:
            pass  # It has ended.
    while True:
        try:
            os.wait()
        except ChildProcessError:
            return


def outside(words: list, argv: list) -> int:
    """Start it, look after its door if it has one, and end all of it."""
    system = ctypes.CDLL(None)
    system.prctl(1, signal.SIGKILL)  # PR_SET_PDEATHSIG: without AgentOS it ends as well.
    system.prctl(36, 1)  # PR_SET_CHILD_SUBREAPER, see ``_end_all``.
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda number, _frame: sys.exit(128 + number))
    handle = _as_a_file(rules(platform.machine()))
    told, tells = os.pipe()
    begins = [words[0], "--seccomp", str(handle), "--info-fd", str(tells), *words[1:-1]]
    if not (port := door_in(os.environ)):
        return _run([*begins, "--", *argv], handle, told, tells, lambda: None)
    with tempfile.TemporaryDirectory(prefix="agentos-door-", dir="/tmp") as folder:  # noqa: S108
        place = os.path.join(folder, "door")
        listening = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listening.bind(place)
        listening.listen(64)
        this = os.path.realpath(__file__)
        # ``--remount-ro /`` is the last of them, and has to stay behind these.
        more = ["--ro-bind", folder, folder, "--ro-bind", this, this, *_this_python()]
        inside = [os.path.realpath(sys.executable), "-I", "-S", this, "--inside", str(port), place]
        way = _reach(socket.AF_INET, ("127.0.0.1", port))
        serves = threading.Thread(target=_serve, args=(listening, way), daemon=True)
        return _run(
            [*begins[:-2], *more, *begins[-2:], "--", *inside, *argv], handle, told, tells,
            serves.start,
        )  # fmt: skip


def _run(line: list, handle: int, told: int, tells: int, begun) -> int:  # type: ignore[no-untyped-def]
    process = subprocess.Popen(line, pass_fds=(handle, tells))  # noqa: S603 - put together above
    first = -1
    try:
        os.close(tells)
        begun()
        first = _first_inside(told)
        return _ended(process.wait())
    finally:
        _end_all(process, first)


def inside(port: int, place: str, argv: list) -> int:
    """The other half: the same port again, in the network of the program."""
    listening = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listening.bind(("127.0.0.1", port))
    listening.listen(64)
    way = _reach(socket.AF_UNIX, place)
    threading.Thread(target=_serve, args=(listening, way), daemon=True).start()
    return _ended(subprocess.call(argv))  # noqa: S603 - it is in the sandbox already


def workers(name: str, port: int, key: str) -> int:
    """From the agent to the server for free workers and back. It runs outside, behind the door."""
    there = socket.create_connection(("127.0.0.1", port))
    said = f"WORKERS {name} HTTP/1.1\r\nProxy-Authorization: Basic {os.environ[key]}\r\n\r\n"
    there.sendall(said.encode())

    def ask() -> None:
        while words := os.read(0, 65536):
            there.sendall(words)
        there.shutdown(socket.SHUT_WR)

    threading.Thread(target=ask, daemon=True).start()
    while words := there.recv(65536):
        os.write(1, words)
    # When the server is gone the agent has to hear it, also while it waits to say more.
    os._exit(1)


if __name__ == "__main__":
    if sys.argv[1] == "--workers":
        sys.exit(workers(sys.argv[2], int(sys.argv[3]), sys.argv[4]))
    if sys.argv[1] == "--inside":
        sys.exit(inside(int(sys.argv[2]), sys.argv[3], sys.argv[4:]))
    sys.exit(outside(json.loads(sys.argv[1]), sys.argv[2:]))
