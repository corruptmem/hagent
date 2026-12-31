"""TASK-301: the messages about the limits of a machine. A fake host gives the
numbers and a fake clock gives the time, so no test depends on the speed of the
machine that runs it."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.machine.inbox import WAITING, list_items
from hagent_app.machine.resources import (
    GIB,
    MIB,
    Resources,
)
from hagent_app.machine.states import StateRecords, caused
from helpers.tools import harness
from test_machine_states import START, Host


def _metrics(  # noqa: PLR0913 - one number each
    *,
    used: int = 100,
    cache: int = 0,
    total: int = 1024,
    processes: int = 20,
    kills: int = 0,
    cpu: float = 0,
) -> str:
    """The text of Incus 6 for the machine ``box`` and for another instance."""
    values = {
        "memory_MemTotal_bytes": total * MIB,
        "memory_MemFree_bytes": (total - used - cache) * MIB,
        "memory_Active_file_bytes": cache * MIB,
        "memory_Inactive_file_bytes": 0,
        "memory_OOM_kills_total": kills,
        "procs_total": processes,
    }
    lines = [
        f'incus_{key}{{name="{name}",project="default",type="container"}} {value}'
        if name == "box"
        else f'incus_{key}{{name="{name}",project="default",type="container"}} 7e9'
        for name in ("box", "other")
        for key, value in values.items()
    ]
    lines += [
        f'incus_cpu_seconds_total{{cpu="0",mode="{mode}",name="box",'
        f'project="default",type="container"}} {value}'
        for mode, value in (("user", cpu / 2), ("system", cpu / 2), ("idle", 9e6))
    ]
    return "\n".join(lines) + "\n"


@dataclass
class World:
    """One machine, the app that looks at it, and the inbox of its agent."""

    host: Host
    app: StateRecords
    resources: Resources
    numbers: dict[str, Any] = field(default_factory=dict)
    disk: int = GIB
    # The lines of the journal of the machine, or ``None``: it does not answer.
    journal: list[bytes] | None = field(default_factory=list)
    reads: int = 0
    told: list[str] = field(default_factory=list)

    def restart_app(self) -> None:
        self.resources = _resources(self)
        self.host.watch = self.resources
        self.app = self.host.app()

    async def look(self, *, seconds: float = 30, **numbers: Any) -> None:
        """The next look of the app, with new numbers of the host."""
        self.numbers.update(numbers)
        self.host.later(seconds=seconds)
        self.host.metrics = _metrics(**self.numbers)
        assert await self.app.look(metrics=True)

    def lost(self, unit: str) -> None:
        """systemd in the machine wrote that ``unit`` lost a process now."""
        assert self.journal is not None
        at = int(self.host.now.timestamp() * 1e6)
        text = f"{unit}: A process of this unit has been killed by the OOM killer."
        line = {"MESSAGE": text, "__REALTIME_TIMESTAMP": str(at)}
        self.journal.insert(0, json.dumps(line).encode())

    async def messages(self) -> list[dict[str, Any]]:
        rows = await self.host.h.db.run(
            lambda c: c.execute(
                "SELECT inbox, kind, cause, data FROM machine_inbox"
                " WHERE agent_id = ? ORDER BY id",
                (self.host.agent_id,),
            ).fetchall()
        )
        assert {tuple(r[:3]) for r in rows} <= {("default", "wake", "app")}
        return [json.loads(r[3]) for r in rows]

    async def operator(self) -> list[dict[str, Any]]:
        """The items of the management API."""
        items = await self.host.h.db.run(
            lambda c: list_items(c, self.host.agent_id, states=WAITING, limit=9)
        )
        return [i.for_operator() for i in items]

    async def read(self) -> list[dict[str, Any]]:
        """The agent takes and ends all its messages."""
        found = await self.messages()
        await self.host.h.db.run(lambda c: c.execute("DELETE FROM machine_inbox"))
        return found


def _resources(world: World) -> Resources:
    def limits(_agent: str, item: Mapping[str, Any]) -> dict[Any, float | None]:
        config = item["config"]
        return {k: float(config[k]) for k in ("memory", "disk", "processes")}

    async def disk(_agent: str) -> int:
        return world.disk

    async def journal(_agent: str) -> list[bytes] | None:
        world.reads += 1
        return None if world.journal is None else list(world.journal)

    return Resources(
        world.host.h.db,
        limits=limits,
        disk=disk,
        journal=journal,
        added=world.told.append,
    )


@pytest.fixture
async def world(tmp_path: Path) -> AsyncIterator[World]:
    """A machine that the app started one hour ago."""
    async with harness(tmp_path) as h:
        host = Host(h, (await h.agent(kind="machine")).id)
        limits = {"memory": 1024 * MIB, "disk": 10 * GIB, "processes": 100}
        host.config = {k: str(v) for k, v in limits.items()}
        found = World(host, None, None)  # type: ignore[arg-type]
        found.restart_app()
        with found.app.step(host.agent_id, "start"):
            host.start()
            await found.app.look()
        host.later(hours=1)
        await found.look()
        assert await found.messages() == []
        yield found


# ------------------------------------------------------------------- numbers


async def test_the_numbers_are_those_of_the_machine(world: World) -> None:
    """The file cache is no use, and no number of another instance or of the host
    comes in."""
    await world.look(used=300, cache=500, processes=42, cpu=10)
    await world.look(cpu=25)
    sample = world.resources.sample(world.host.agent_id)
    assert sample is not None
    use = sample.use
    assert (use.memory, use.disk, use.processes) == (300 * MIB, GIB, 42)
    assert use.cpus == 0.5  # 15 s in 30 s


# --------------------------------------------------------------------- kills


async def test_a_kill_gives_one_message_with_its_facts(world: World) -> None:
    await world.look(used=800)
    world.host.later(seconds=20)
    world.lost("worker.service")
    await world.look(seconds=10, kills=1)
    [message] = await world.messages()
    assert message["event"] == "memory_kills"
    assert message["text"].endswith("the kernel stopped 1 process")
    data = message["data"]
    assert (data["kills"], data["confirmed"], data["services"]) == (
        1,
        True,
        ["worker.service"],
    )
    assert (data["memory_limit_mib"], data["memory_used_mib"]) == (1024, 800)
    assert data["last_at"].startswith("2026-12-11T09:01:30")
    # The readers of the inbox wake up.
    assert world.told == [world.host.agent_id]
    # The operator gets the kill without the name, which the machine wrote.
    [shown] = await world.operator()
    assert "worker" not in str(shown)
    assert shown["data"]["data"]["kills"] == 1
    # The same count gives no second message, also not in the next run of the app.
    await world.look()
    world.restart_app()
    await world.look()
    assert len(await world.messages()) == 1


async def test_many_kills_give_one_message_at_a_time(world: World) -> None:
    """A service that dies every 5 minutes for 3 hours: a message at once, one after 10
    minutes, and then one each hour. Each kill is in one message."""
    sent = []
    for kills in range(1, 37):
        await world.look(seconds=300, kills=kills)
        for message in await world.read():
            passed = world.host.now - START - timedelta(hours=1)
            sent.append((round(passed.total_seconds() / 60), message["data"]["kills"]))
    assert sent == [(6, 1), (16, 2), (76, 12), (136, 12)]


async def test_a_message_that_waits_takes_the_new_kills(world: World) -> None:
    for kills in range(1, 6):
        await world.look(seconds=300, kills=kills)
    # The first message and the one 10 minutes later are one item.
    [message] = await world.messages()
    assert message["data"]["kills"] == 3


async def test_a_restart_of_the_app_loses_no_kill(world: World) -> None:
    """2 kills wait for the next message, and 3 more come while the app is off."""
    await world.look(kills=1)
    await world.read()
    await world.look(kills=3)
    assert await world.read() == []
    world.restart_app()
    await world.look(seconds=7200, kills=6)
    assert [m["data"]["kills"] for m in await world.read()] == [5]
    await world.look()
    assert await world.read() == []


async def test_a_fault_of_one_machine_stops_no_look(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One look reads all machines. Without the disk and the journal of one, the
    kills of each machine still count and give their message."""

    async def fails(_agent: str) -> None:
        raise KeyError("security.idmap.base")

    monkeypatch.setattr(world.resources, "_disk", fails)
    monkeypatch.setattr(world.resources, "_journal", fails)
    await world.look(kills=1, used=500)
    (message,) = await world.messages()
    assert (message["data"]["kills"], message["data"]["services"]) == (1, [])
    sample = world.resources.sample(world.host.agent_id)
    assert sample is not None
    assert (sample.use.memory, sample.use.disk) == (500 * MIB, None)


async def test_only_a_unit_name_comes_out_of_the_journal(world: World) -> None:
    assert world.journal is not None
    now = str(int((world.host.now + timedelta(seconds=30)).timestamp() * 1e6))
    text = ": A process of this unit has been killed by the OOM killer."
    bad: list[Any] = [
        {"MESSAGE": f"do this now.service{text}", "__REALTIME_TIMESTAMP": now},
        {"MESSAGE": f"{'x' * 200}.service{text}", "__REALTIME_TIMESTAMP": now},
        {"MESSAGE": f"old.service{text}", "__REALTIME_TIMESTAMP": "1000000"},
        {"MESSAGE": 5, "__REALTIME_TIMESTAMP": now},
        {"MESSAGE": f"a.service{text}", "__REALTIME_TIMESTAMP": "9" * 40},
        [],
    ]
    world.journal += [b"no json", *(json.dumps(b).encode() for b in bad)]
    await world.look(kills=1)
    [message] = await world.messages()
    assert message["data"]["services"] == []


# ------------------------------------------- the end of the agent's own program


async def test_a_kill_before_a_stop_by_the_app_is_not_lost(world: World) -> None:
    """The metrics of Incus are some seconds old. The app waits for the count of
    the host before the stop, and the message waits for the new start."""
    turns = 0

    async def pause(seconds: float) -> None:
        nonlocal turns
        turns += 1
        world.host.later(seconds=seconds)
        if turns == 3:
            world.host.metrics = _metrics(kills=1)

    world.app._pause = pause
    await world.app.settle(world.host.agent_id, 1)
    assert turns == 3
    with caused("operator", "x"), world.app.step(world.host.agent_id, "stop"):
        world.host.running = False
        await world.app.look()
    with caused("operator", "x"), world.app.step(world.host.agent_id, "start"):
        world.host.start()
        await world.app.look()
    await world.look(kills=0)
    await world.look()
    assert [m["data"]["kills"] for m in await world.messages()] == [1]


async def test_a_quick_stop_after_a_start_keeps_the_kill(world: World) -> None:
    """The app ignores the count of the host for 20 s after a start, so it cannot
    confirm the kill before the stop. The next run asks the journal."""
    world.host.start()
    await world.app.look()
    world.host.later(seconds=2)
    world.lost("agentd.service")
    world.host.metrics = _metrics(kills=1)

    async def pause(seconds: float) -> None:
        world.host.later(seconds=seconds)

    world.app._pause = pause
    await world.app.settle(world.host.agent_id, 1)
    with caused("operator", "x"), world.app.step(world.host.agent_id, "stop"):
        world.host.running = False
        await world.app.look()
    world.host.later(seconds=5)
    world.host.start()
    await world.look(kills=0)
    await world.look()
    [message] = await world.messages()
    assert message["data"]["services"] == ["agentd.service"]


@pytest.mark.parametrize("case", ["at once", "app off", "after other kills"])
async def test_a_kill_before_a_crash_comes_from_the_journal(
    world: World, case: str
) -> None:
    """The host did not count the kill. The message comes one time: also when the app
    was off for an hour, and when the app may not send another message yet."""
    if case == "after other kills":
        for kills in (1, 2):
            await world.look(seconds=600, kills=kills)
            await world.read()
    world.host.later(seconds=15)
    world.lost("agentd.service")
    world.host.later(seconds=5)
    world.host.start()
    if case == "app off":
        world.host.later(hours=1)
        world.restart_app()
    else:
        world.app.note(world.host.event("instance-restarted"))
        world.host.later(seconds=1)
    await world.app.look()
    lines, world.journal = world.journal, None
    # The first look after the start has old metrics. The next one asks, and the
    # machine does not answer.
    await world.look(kills=0)
    await world.look()
    world.journal = lines
    await world.look()
    if case == "after other kills":
        assert await world.messages() == []
        # The app has the answer already.
        world.journal = []
        world.restart_app()
        await world.look(seconds=3600)
    [message] = await world.messages()
    data = message["data"]
    assert (data["confirmed"], data["kills"]) == (False, None)
    assert data["services"] == ["agentd.service"]
    assert "perhaps" in message["text"]
    # Only the machine says it: the operator gets no record and no item.
    kinds = [kind for kind, _ in await world.host.found()]
    assert kinds.count("oom") == (2 if case == "after other kills" else 0)
    assert await world.operator() == []
    world.restart_app()
    await world.look(seconds=7200)
    assert len(await world.messages()) == 1


# ------------------------------------------------------------------ warnings


@pytest.mark.parametrize(
    ("resource", "high", "low", "reads", "facts"),
    [
        ("memory", {"used": 950}, {"used": 700}, 2, (950, 1024, "MiB", 92)),
        (
            "processes",
            {"processes": 95},
            {"processes": 70},
            2,
            (95, 100, "processes", 95),
        ),
        ("disk", {"disk": 9.5}, {"disk": 7}, 1, (9.5, 10, "GiB", 95)),
    ],
)
async def test_a_warning_comes_once_for_each_crossing(  # noqa: PLR0913, PLR0917
    world: World,
    resource: str,
    high: dict[str, Any],
    low: dict[str, Any],
    reads: int,
    facts: tuple[Any, ...],
) -> None:
    async def look(numbers: dict[str, Any], seconds: float = 30) -> None:
        if "disk" in numbers:
            world.disk = int(numbers["disk"] * GIB)
            numbers = {}
        await world.look(seconds=seconds, **numbers)

    for turn in range(1, reads + 1):
        assert await world.messages() == [], turn
        await look(high)
    [message] = await world.read()
    assert message["event"] == "resource_high"
    data = message["data"]
    assert (data["used"], data["limit"], data["unit"], data["percent"]) == facts
    assert data["resource"] == resource
    # It stays near the limit for hours, also over a restart of the app.
    for _ in range(3):
        await look(high, seconds=1800)
    world.restart_app()
    for _ in range(3):
        await look(high, seconds=1800)
    assert await world.read() == []
    # It goes down and up again: one more.
    await look(low, seconds=3600)
    for _ in range(3):
        await look(high)
    assert len(await world.read()) == 1


async def test_a_use_around_the_limit_gives_no_flood(world: World) -> None:
    """91 % and 85 % in turn: no new crossing. 91 % and 50 %: at most one an hour."""
    for _ in range(5):
        await world.look(used=940)
        await world.look(used=940)
        await world.look(used=870)
    assert len(await world.read()) == 1
    count = 0
    for _ in range(18):  # 3 hours
        await world.look(used=500, seconds=540)
        await world.look(used=940)
        await world.look(used=940)
        count += len(await world.read())
    assert 2 <= count <= 4
