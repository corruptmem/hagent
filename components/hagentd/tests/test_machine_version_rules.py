"""The rules of the versions, over random sequences of steps.

Each step is a save, a clock step, a revert, the hourly task and so on, and each can
fail or stop in the middle. After each step, ``World.check`` looks at every version
that is gone and asks for the reason.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

import pytest
from hagent_app.machine import versions as rules
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.incus import IncusError
from hagent_app.machine.versions import (
    MachineVersions,
    Reason,
    VersionError,
    _pending_revert,
    _Snap,
    reason_of,
    retention_victims,
    snapshot_name,
)
from test_machine_versions import AGENT, START, Box, box

__all__ = ["box"]

COUNTS: dict[Reason, int] = {
    "operator": 2,
    "agent": 2,
    "schedule": 1,
    "definition_change": 2,
}
DAYS = 30
FAULTS = (
    *("none",) * 5,
    *("no snapshot", "cut before", "cut after", "no answer"),
    *("not confirmed", "no delete", "late delete"),
)


class _Cut(BaseException):
    """The app stops."""


@dataclass
class World:
    box: Box
    dice: random.Random
    log: list[str] = field(default_factory=list)
    # The versions in the order of Incus, and the good saves.
    made: list[str] = field(default_factory=list)
    good: set[str] = field(default_factory=set)
    # The versions that a person deleted.
    deleted: set[str] = field(default_factory=set)
    exports: set[str] = field(default_factory=set)
    readers: list[tuple[str, AsyncExitStack[Any]]] = field(default_factory=list)
    fault: str = "none"

    def __post_init__(self) -> None:
        self.real = self.box.machines.snapshot, self.box.machines.delete_snapshot
        self.real_restore = self.box.machines.restore
        self.box.machines.snapshot = self._snapshot  # type: ignore[method-assign, assignment]
        self.box.machines.delete_snapshot = self._delete  # type: ignore[method-assign, assignment]
        self.box.machines.restore = self._restore  # type: ignore[method-assign, assignment]
        self.new_app()

    def new_app(self) -> None:
        """The app starts again: nothing in its memory stays."""
        old = self.box.versions
        self.box.versions = MachineVersions(
            self.box.db,
            replace(
                self.box.config,
                versions_operator=COUNTS["operator"],
                versions_agent=COUNTS["agent"],
                versions_scheduled=COUNTS["schedule"],
                versions_definition=COUNTS["definition_change"],
                version_days=DAYS,
                version_agent_saves=10_000,
            ),
            self.box.machines,
            old._lock,
            agent_on=old._agent_on,
            clock=self.box.clock,
        )

    # ----------------------------------------------------- the faults

    async def _snapshot(self, agent_id: str, name: str) -> bool:
        fault = self.fault
        if fault == "no snapshot":
            raise IncusError(500, "disk quota exceeded")
        if fault == "cut before":
            raise _Cut
        grew = await self.real[0](agent_id, name)
        self.made.append(name)
        if fault == "cut after":
            raise _Cut
        if fault == "no answer":
            raise TimeoutError
        return grew

    async def _delete(self, agent_id: str, name: str) -> None:
        if self.fault == "no delete":
            raise IncusError(500, "busy")
        await self.real[1](agent_id, name)
        if self.fault == "late delete":
            raise TimeoutError

    async def _restore(self, agent_id: str, name: str) -> None:
        if self.fault == "cut before the restore":
            raise _Cut
        await self.real_restore(agent_id, name)
        if self.fault == "cut after the restore":
            raise _Cut

    async def attempt(self, work: Awaitable[Any]) -> Any:
        """The result, or ``None`` when the step failed."""
        try:
            return await work
        except (IncusError, VersionError, TimeoutError, sqlite3.Error, _Cut) as err:
            self.log.append(f"  {type(err).__name__} {err}")
            return None

    # ------------------------------------------------------ the steps

    async def save(self) -> None:
        reason = self.dice.choice(list(COUNTS))
        self.fault = self.dice.choice(FAULTS)
        self.log.append(f"save {reason}, {self.fault}")
        saved = await self.attempt(self.box.versions.save(AGENT, reason, "x"))
        if saved is not None:
            self.good.add(saved.id)

    async def tick(self) -> None:
        self.fault = self.dice.choice(("none", "none", "no delete", "late delete"))
        self.log.append(f"tick, {self.fault}")
        await self.box.versions.tick([AGENT])
        # The task saves a scheduled version itself.
        rows = await self.box.db.run(
            lambda c: c.execute(
                "SELECT snapshot FROM machine_versions"
                " WHERE reason = 'schedule' AND confirmed = 1"
            ).fetchall()
        )
        self.good |= {r["snapshot"] for r in rows} & set(self.made[-1:])

    async def clock(self) -> None:
        seconds = self.dice.choice((1, 60, 3600, 86_400, -1, -60, -86_400, 0.2))
        self.log.append(f"clock {seconds}")
        self.box.clock.now += timedelta(seconds=seconds)

    async def revert(self) -> None:
        if not (names := self.box.snaps()):
            return
        cuts = ("cut before the restore", "cut after the restore")
        self.fault = self.dice.choice(("none", "cut after", *cuts, *cuts))
        name = self.dice.choice([n for n in names if n not in self.exports] or [""])
        self.log.append(f"revert to {name}, {self.fault}")
        await self.attempt(self.box.versions.revert(AGENT, name, mount_broken=False))
        self.good |= {n for n in self.made if reason_of(n) == "before_revert"}

    async def recover(self) -> None:
        pending = await self.pending()
        self.log.append(f"recover {sorted(pending)}")
        assert pending <= set(self.box.snaps())
        self.fault = "none"
        await self.box.versions.finish_revert(AGENT)
        assert await self.pending() == set()

    async def delete(self) -> None:
        if not (names := self.box.snaps()):
            return
        name = self.dice.choice(names)
        self.log.append(f"delete {name}")
        busy = await self.pending() | {n for n, _ in self.readers} | self.exports
        try:
            await self.box.versions.delete(AGENT, name)
        except VersionError as err:
            assert name in busy, (name, err)
        else:
            assert name not in busy
            self.deleted.add(name)

    async def read(self) -> None:
        """An export of the browser begins or ends."""
        if self.readers and self.dice.random() < 0.5:
            name, stack = self.readers.pop(self.dice.randrange(len(self.readers)))
            self.log.append(f"end of the read of {name}")
            await stack.aclose()
            return
        names = [n for n in self.box.snaps() if n not in self.exports]
        if names:
            name = self.dice.choice(names)
            self.log.append(f"read {name}")
            stack = AsyncExitStack()
            await stack.enter_async_context(self.box.versions.reading(AGENT, name))
            self.readers.append((name, stack))

    async def export(self) -> None:
        """An export with the machines takes a snapshot or ends."""
        if self.exports and self.dice.random() < 0.5:
            name = self.exports.pop()
            self.log.append(f"end of {name}")
            await self.box.versions.delete_export(AGENT, name)
            self.deleted.add(name)
            return
        name, _ = await self.box.versions.save_export(AGENT)
        self.log.append(name)
        self.exports.add(name)

    async def restart(self) -> None:
        self.log.append("the app starts again")
        for _, stack in self.readers:
            await stack.aclose()
        self.readers.clear()
        self.new_app()

    async def old_database(self) -> None:
        """The record of a version is gone, as with an older copy of the database."""
        if names := sorted(self.good & set(self.box.snaps())):
            name = self.dice.choice(names)
            self.log.append(f"no record of {name}")
            self.good.discard(name)
            await self.box.db.run(
                lambda c: c.execute(
                    "DELETE FROM machine_versions WHERE snapshot = ?", (name,)
                )
            )

    # ------------------------------------------------------ the rules

    async def pending(self) -> set[str]:
        row = await self.box.db.run(lambda c: _pending_revert(c, AGENT))
        return set() if row is None else {row.version, row.broken}

    def newer(self, name: str) -> int:
        """The good versions of the same reason after ``name`` that Incus has."""
        there = set(self.box.snaps())
        after = self.made[self.made.index(name) + 1 :]
        return sum(
            n in there and n in self.good and reason_of(n) == reason_of(name)
            for n in after
        )

    async def step(self) -> None:
        self.fault = "none"
        before, held = set(self.box.snaps()), await self.pending()
        held |= {n for n, _ in self.readers} | self.exports
        steps: list[tuple[Callable[[], Awaitable[None]], int]] = [
            *((self.save, 10), (self.clock, 4), (self.tick, 3), (self.revert, 2)),
            *((self.recover, 1), (self.delete, 1), (self.read, 2), (self.export, 1)),
            *((self.restart, 1), (self.old_database, 1)),
        ]
        await self.dice.choices([s for s, _ in steps], [w for _, w in steps])[0]()
        held &= await self.pending() | {n for n, _ in self.readers} | self.exports
        self.check(before, held)

    def check(self, before: set[str], held: set[str]) -> None:
        there = set(self.box.snaps())
        assert held <= there, f"in use: {held - there}"
        for name in before - there - self.deleted:
            reason = reason_of(name)
            assert reason is not None, name
            old = self.box.clock.now - rules.time_of(name) > timedelta(days=DAYS)
            if old and reason in {"definition_change", "before_revert"}:
                continue
            assert reason in COUNTS, name
            assert self.newer(name) >= COUNTS[reason], f"{name} went too early"

    async def settle(self) -> None:
        """Without faults, the rules bring each count down."""
        await self.recover()
        await self.restart()
        self.fault = "none"
        for reason, count in COUNTS.items():
            for _ in range(count):
                saved = await self.box.versions.save(AGENT, reason)
                self.good.add(saved.id)
        there = self.box.snaps()
        for reason, count in COUNTS.items():
            assert len([n for n in there if reason_of(n) == reason]) == count
        assert self.exports <= set(there)


@pytest.mark.parametrize("seed", range(24))
async def test_no_version_goes_too_early(box: Box, seed: int) -> None:
    world = World(box, random.Random(seed))  # noqa: S311 - a test
    real = rules._confirm

    def confirm(conn: sqlite3.Connection, agent_id: str, snapshot: str) -> None:
        if world.fault == "not confirmed":
            msg = "database or disk is full"
            raise sqlite3.OperationalError(msg)
        real(conn, agent_id, snapshot)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(rules, "_confirm", confirm)
        try:
            for _ in range(70):
                await world.step()
            await world.settle()
        except AssertionError as err:
            err.add_note("\n".join(world.log[-40:]))
            raise


@pytest.mark.parametrize("seed", range(40))
def test_the_cap_keeps_the_newest_versions(seed: int) -> None:
    """The same rules with sizes: the plan of a save and of the hourly task."""
    dice = random.Random(seed)  # noqa: S311 - a test
    config = MachineConfig(
        versions_operator=2, versions_agent=3, versions_scheduled=2, version_cap_gib=1
    )
    for _ in range(50):
        snaps = [_random(dice, n) for n in range(dice.randrange(14))]
        in_use = {s.name for s in snaps if dice.random() < 0.1}
        dice.shuffle(snaps)
        for adding in (None, "agent", "schedule", "operator", "definition_change"):
            plan = retention_victims(
                snaps, now=START, config=config, adding=adding, in_use=in_use
            )
            left = [s for s in snaps if s.name not in plan.victims]
            assert not in_use & set(plan.victims)
            assert len(plan.victims) == len(set(plan.victims))
            assert plan.used == sum(s.bytes for s in left)
            for reason in ("agent", "schedule", "operator"):
                good = sorted(
                    (s for s in snaps if s.reason == reason and s.confirmed),
                    key=rules._age,
                )
                if good and not (adding == reason and len(good) >= 1):
                    assert good[-1] in left
            cap = config.version_cap_bytes
            if plan.used > cap:
                # Only versions that the cap must keep, or it could not help.
                assert plan.kept <= plan.used
                assert plan.kept > cap or adding is not None or plan.kept == plan.used


def _random(dice: random.Random, number: int) -> _Snap:
    reason = dice.choice([*COUNTS, "before_revert"])
    at = START - timedelta(hours=dice.randrange(24 * 40))
    known = dice.random() < 0.8
    return _Snap(
        snapshot_name(reason, at),
        reason,
        at,
        dice.randrange(400) * 1024**2,
        seq=number if known else None,
        confirmed=known and dice.random() < 0.8,
        created=at,
    )
