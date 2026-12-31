"""Is what the memory gives out right, complete and current? Measured on a long random history.

Files are edited, taken back and deleted, findings are made and settled, decisions are accepted,
replaced and withdrawn, in two projects with the same file names. After each step the memory is
asked, and the answer is compared with a reckoning of its own that knows the whole history.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.database.models import MemoryProposal, Project
from app.memory import board, decisions
from app.memory.board import Board, versions
from app.memory.ledger import CHANGES, SENIOR, WHOLE, Item, Ledger

FILES = [f"src/part{n}.py" for n in range(12)]
STEPS = 400


@dataclass
class World:
    """What is true, reckoned without the memory."""

    project: Project
    root: Path
    text: dict[str, str] = field(default_factory=dict)
    # Finding: its words, and the texts of its files when it was made.
    found: dict[str, tuple[str, dict[str, str | None]]] = field(default_factory=dict)
    settled: set[str] = field(default_factory=set)
    decided: dict[str, str] = field(default_factory=dict)
    seen: dict[str, dict[str, str]] = field(default_factory=dict)

    def write(self, name: str, text: str | None) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            path.unlink(missing_ok=True)
            self.text.pop(name, None)
        else:
            path.write_text(text, encoding="utf-8")
            self.text[name] = text

    def holds(self, names: set[str]) -> set[str]:
        return {
            key
            for key, (_said, then) in self.found.items()
            if key not in self.settled
            and names & set(then)
            and all(self.text.get(name) == was for name, was in then.items())
        }


def _world(db: Session, root: Path) -> World:
    root.mkdir()
    project = Project(name=root.name, root_path=str(root))
    db.add(project)
    db.commit()
    world = World(project, root)
    for name in FILES:
        world.write(name, f"# {name}\nx = 0\n")
    return world


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_what_the_memory_gives_out_is_right_complete_and_current(
    production_db: Session, tmp_path: Path, seed: int
) -> None:
    luck = random.Random(seed)
    worlds = [_world(production_db, tmp_path / name) for name in ("one", "two")]
    given = right = expected = stale = 0
    for step in range(STEPS):
        world = luck.choice(worlds)
        shared = Board(production_db, world.project.id)
        what = luck.random()
        name = luck.choice(FILES)
        if what < 0.35:
            # Few different texts, so that a file often comes back to what it was.
            world.write(name, luck.choice([None, *(f"# {name}\nx = {n}\n" for n in range(4))]))
        elif what < 0.75:
            about = luck.sample(FILES, luck.choice([1, 1, 1, 2]))
            said = f"Point {step} of {world.project.name}"
            key = shared.add(
                luck.choice([board.FACT, board.ATTEMPT]), said, versions(world.root, about),
                source=luck.choice([board.SENIOR, board.CHECK]), author="codex",
            )  # fmt: skip
            world.found[key] = (said, {item: world.text.get(item) for item in about})
        elif world.found:
            key = luck.choice([*world.found])
            if key not in world.settled and shared.settle(key, 1, board.REFUTED, "not so"):
                world.settled.add(key)
        asked = set(luck.sample(FILES, 3))
        got = shared.about(world.root, asked, most=1000)
        gold = world.holds(asked)
        ids = {row.id for row in got}
        given, right, expected = given + len(ids), right + len(ids & gold), expected + len(gold)
        stale += len(ids - gold)
        assert all(world.project.name in row.text for row in got), "a point of the other project"
    assert expected > 500, "the history has to ask for something"
    precision, recall = right / given, right / expected
    assert stale == 0 and precision == 1.0 and recall == 1.0, (precision, recall, stale)


def test_only_decisions_that_hold_are_given_out(production_db: Session, tmp_path: Path) -> None:
    luck = random.Random(5)
    worlds = [_world(production_db, tmp_path / name) for name in ("one", "two")]
    for step in range(120):
        world = luck.choice(worlds)
        row = MemoryProposal(
            project_id=world.project.id, target_file=".agentos/memory/DECISIONS.md",
            proposed_content=f"Rule {step} of {world.project.name}", status="merged",
            resolved_at=datetime.now(UTC),
        )  # fmt: skip
        production_db.add(row)
        production_db.commit()
        if world.decided and luck.random() < 0.6:
            old = luck.choice([*world.decided])
            if luck.random() < 0.5:
                decisions.replace(production_db, production_db.get(MemoryProposal, old), row)
            else:
                decisions.withdraw(production_db, production_db.get(MemoryProposal, old), "over")
            del world.decided[old]
        world.decided[row.id] = row.proposed_content
        for each in worlds:
            held = decisions.current(production_db, each.project)
            assert {item.row.id: item.text for item in held} == each.decided


@pytest.mark.parametrize("seed", [1, 2])
def test_a_session_is_never_said_to_know_what_it_does_not(
    production_db: Session, tmp_path: Path, seed: int
) -> None:
    luck = random.Random(seed)
    world = _world(production_db, tmp_path / "one")
    ledger = Ledger(production_db, world.project.id)
    for step in range(200):
        thread, name = luck.choice(["t1", "t2", "t3"]), luck.choice(FILES)
        mine = world.seen.setdefault(thread, {})
        what = luck.random()
        if what < 0.4:
            world.write(name, f"# {name}\nx = {luck.randrange(5)}\n")
        elif what < 0.9:
            text = world.text[name]
            form = CHANGES if name in mine else WHOLE
            if luck.random() < 0.3:  # A part tells nobody the rest.
                form = "part"
            ledger.note([Item(name, 5, text, form)], message=f"m{step}", reader="codex",
                        reader_kind=SENIOR, thread=thread)  # fmt: skip
            if form != "part":
                mine[name] = text
        else:
            ledger.forget(thread, "codex")
            mine.clear()
        assert ledger.known_to(thread) == mine
