"""What a run costs this Mac, and whether anything of it is left behind."""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path

from pydantic import BaseModel


class Used(BaseModel):
    peak_rss_mb: float = 0.0
    cpu_seconds: float = 0.0
    most_processes: int = 0
    samples: int = 0


def _seconds(text: str) -> float:
    days, _, rest = text.rpartition("-")
    whole = 0.0
    for part in rest.split(":"):
        whole = whole * 60 + float(part)
    return whole + (int(days) * 86_400 if days else 0)


def table() -> dict[int, tuple[int, int, float, float]]:
    """Process: its parent, its group, its memory in MB and the seconds it has worked."""
    said = subprocess.run(
        ["/bin/ps", "-axo", "pid=,ppid=,pgid=,rss=,time="], capture_output=True, text=True,
        check=False, env={"LC_ALL": "C"},
    ).stdout  # fmt: skip
    rows = [line.split() for line in said.splitlines()]
    return {
        int(r[0]): (int(r[1]), int(r[2]), int(r[3]) / 1024, _seconds(r[4]))
        for r in rows if len(r) == 5
    }  # fmt: skip


def family(root: int, seen: set[int] | None = None) -> set[int]:
    """``root``, everything that came from it, and what was seen of it before and still lives."""
    now, mine = table(), {root} | (seen or set())
    while more := {pid for pid, (parent, *_rest) in now.items() if parent in mine} - mine:
        mine |= more
    return mine & now.keys()


class Sampler:
    """Watches one process and all that it starts, until ``stop``."""

    def __init__(self, root: int, every: float = 0.5) -> None:
        self.root, self.every, self.used = root, every, Used()
        self._seen: set[int] = {root}
        self._cpu: dict[int, float] = {}
        self._over = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def __enter__(self) -> Sampler:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._over.set()
        self._thread.join(timeout=10)

    def look(self) -> None:
        now = table()
        mine = self._seen & now.keys()
        while more := {p for p, (parent, *_r) in now.items() if parent in mine} - mine:
            mine |= more
        self._seen |= mine
        self._cpu |= {pid: now[pid][3] for pid in mine}
        self.used = Used(
            peak_rss_mb=round(max(self.used.peak_rss_mb, sum(now[p][2] for p in mine)), 1),
            cpu_seconds=round(sum(self._cpu.values()), 2),
            most_processes=max(self.used.most_processes, len(mine)), samples=self.used.samples + 1,
        )  # fmt: skip

    def _watch(self) -> None:
        while not self._over.is_set():
            self.look()
            self._over.wait(self.every)

    def left(self, grace: float = 3.0) -> list[int]:
        """What still lives after the end, although it had time to go."""
        until = time.monotonic() + grace
        while (still := self._seen & table().keys()) and time.monotonic() < until:
            time.sleep(0.1)
        return sorted(still)


def disk_mb(folder: Path) -> float:
    sizes = (p.lstat().st_size for p in folder.rglob("*") if p.is_file() and not p.is_symlink())
    return round(sum(sizes) / 1_048_576, 2)
