"""TASK-210.24 and TASK-210.25: the live values and the log of a machine.

The fake Incus gives the state and the output of the log command. The fake SFTP
server of ``test_machine_browse.py`` gives ``/proc``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

import pytest
from aiohttp import ClientSession
from hagent_app.http.errors import ApiError
from hagent_app.http.server import HttpServer
from hagent_app.machine import browse_api
from hagent_app.machine.allowlist import ForbiddenConfigError, check_exec
from hagent_app.machine.browse import BrowseError
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.incus import IncusClient
from hagent_app.machine.journal import (
    LogLimits,
    MachineLogs,
    command,
    parse_line,
    source_of,
)
from hagent_app.machine.lifecycle import Machine, Machines, machine_name
from hagent_app.machine.monitor import (
    MIB,
    MachineMonitor,
    MonitorLimits,
    listening_ports,
    parse_stat,
)
from hagent_app.machine.pool import DiskUse
from hagent_app.machine.states import MachineStatus
from hagent_app.machine.status_api import StatusApi, StatusParts
from helpers.fake_incus import FakeIncus, fake_incus, short_dir
from helpers.wait import wait_until
from test_machine_browse import AGENT, FIFO, ZERO, Disk, Node, _front, _Reader

if TYPE_CHECKING:
    from hagent_app.app import AppContext

# A key that the machine puts in a process argument and in a log line.
SECRET = "sk-test-1234567890"
CURSOR = "s=53cb;i=e7f0a;b=97cd;m=cfc1;t=6625;x=26f8"


def kernel_file(data: bytes) -> Node:
    """A file of ``/proc``: it has content and the size 0."""
    return Node(0o100444, 0, lambda at, n: data[at : at + n])


def stat_line(pid: int, name: str, ticks: int, pages: int, started: int = 50) -> bytes:
    head = f"{pid} ({name}) S 1 {pid} {pid} 0 -1 4194560 100 0 0 0"
    return f"{head} {ticks} 0 0 0 20 0 1 0 {started} 1000000 {pages} 18446744".encode()


@dataclass
class Values:
    """The parts of the component that the routes use."""

    move: str | None = None
    steps: list[str] = field(default_factory=list)
    refuse: ApiError | None = None
    ports: list[dict[str, Any]] = field(default_factory=list)
    secrets: dict[str, dict[str, str]] = field(default_factory=dict)
    found: MachineStatus = field(
        default_factory=lambda: MachineStatus("up", held=False, failed=None)
    )
    live: list[str] = field(default_factory=list)

    async def open_ports(self, _agent: str) -> list[dict[str, Any]]:
        return self.ports

    async def hook_secrets(self, _agent: str) -> dict[str, dict[str, str]]:
        return self.secrets

    async def origin_port(self, _agent: str) -> int | None:
        return 18000

    async def sub_agents(self, _agent: str) -> list[dict[str, Any]]:
        return []

    async def status(self, _agent: str, live: str) -> MachineStatus:
        self.live.append(live)
        return self.found

    async def step(self, _agent: str, action: str) -> None:
        if self.refuse is not None:
            raise self.refuse
        self.steps.append(action)


class Reader(_Reader):
    async def get(self, agent_id: str) -> Any:
        agent = await super().get(agent_id)
        if agent is not None:
            agent.enabled = True
        return agent


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class Env:
    disk: Disk
    fake: FakeIncus
    incus: IncusClient
    machines: Machines
    monitor: MachineMonitor
    logs: MachineLogs
    clock: Clock
    values: Values
    reader: _Reader
    api: ClientSession

    @property
    def name(self) -> str:
        return machine_name(self.machines.config, AGENT)

    def set_live(self, cpu: int, memory: int) -> None:
        self.fake.live[self.name] = {
            "cpu": {"usage": cpu},
            "memory": {"usage": memory},
        }

    def process(self, pid: int, name: str, line: bytes, ticks: int, pages: int) -> None:
        self.disk.add(
            b"/proc/%d/stat" % pid, kernel_file(stat_line(pid, name, ticks, pages))
        )
        self.disk.add(b"/proc/%d/cmdline" % pid, kernel_file(line))

    async def get(self, path: str, **params: str) -> tuple[int, Any]:
        async with self.api.get(
            f"/api/agents/{AGENT}/machine/{path}", params=params
        ) as got:
            assert got.status >= 400 or got.headers["Cache-Control"] == "no-store"
            return got.status, await got.json()

    def says(self, *chunks: bytes, code: int = 0) -> None:
        """The answer of the log command."""

        async def source() -> AsyncIterator[bytes]:
            for chunk in chunks:
                yield chunk

        self.fake.output = lambda _command: (source(), code)

    def places(self) -> int:
        return self.logs.places()


LIMITS = MonitorLimits(processes=20, shown=5, entries=200, chars=40)
LOG_LIMITS = LogLimits(lines=5, out_bytes=4000, chars=50)


@pytest.fixture
async def env() -> AsyncIterator[Env]:
    disk = Disk()
    async with short_dir() as base, fake_incus(base) as fake:
        socket = str(base / "front.sock")
        config = MachineConfig(incus_socket=socket, root_dir=str(base / "m"))
        incus = IncusClient(config)
        machines = Machines(config, incus)
        clock, values, reader = Clock(), Values(), Reader()

        async def running(agent_id: str) -> Machine:
            machine = await machines.get(agent_id)
            assert machine is not None
            if (state := await machines.state(agent_id)) != "running":
                raise BrowseError(
                    "machine_not_running", "the machine does not run", {"state": state}
                )
            return machine

        async with _front(socket, fake.socket, disk):
            await machines.provision(AGENT)
            await machines.start(AGENT)
            monitor = MachineMonitor(
                incus, machines, lambda _agent: values.move, LIMITS, clock
            )
            logs = MachineLogs(incus, running, lambda: 14, LOG_LIMITS)
            parts = StatusParts(cast("Any", reader), cast("Any", values), monitor, logs)
            http = HttpServer(host="127.0.0.1", port=0)
            http.add_routes(StatusApi(lambda: parts).routes())
            await http.start(cast("AppContext", None))
            try:
                async with ClientSession(f"http://127.0.0.1:{http.port}") as api:
                    fake.requests.clear()
                    yield Env(
                        disk,
                        fake,
                        incus,
                        machines,
                        monitor,
                        logs,
                        clock,
                        values,
                        reader,
                        api,
                    )
            finally:
                await http.stop()
                await monitor.close()
                await incus.close()


# ------------------------------------------------------------ the live values


async def test_the_state_has_the_values_and_the_limits(env: Env) -> None:
    env.fake.instances[env.name]["config"].update(
        {
            "image.os": "Debian",
            "image.release": "trixie",
            "volatile.base_image": "8f4d45a0c1d2e3f4",
        }
    )
    env.set_live(5_000_000_000, 300 * MIB)
    status, body = await env.get("state")
    assert status == 200
    assert body["state"] == "running"
    assert body["started_at"].startswith("20")
    assert body["image"] == {"name": "Debian trixie", "fingerprint": "8f4d45a0c1d2"}
    assert body["memory"] == {"used": 300 * MIB, "limit": 1024 * MIB}
    # One reading gives no rate.
    assert body["cpu"] == {"used": None, "limit": 1.0}
    assert body["disk"] == {"used": None, "limit": 10 * 1024 * MIB}
    # 2 s later the machine used 1 s of CPU time: 0.5 CPU.
    env.clock.now += 2
    env.set_live(6_000_000_000, 300 * MIB)
    _, body = await env.get("state")
    assert body["cpu"]["used"] == 0.5


@pytest.mark.parametrize(
    ("used", "shown"), [(400, 400), (9000, 9000), (10 * 1024 + 300, 10 * 1024)]
)
async def test_the_disk_use_counts_the_base_system(
    env: Env, monkeypatch: pytest.MonkeyPatch, used: int, shown: int
) -> None:
    """Seen on the VM: a machine with 400 MiB of data showed 0 bytes."""

    async def use(_self: object, _agent_id: str) -> DiskUse:
        return DiskUse(used * MIB, (10 * 1024 + 512) * MIB)

    monkeypatch.setattr(Machines, "disk_use", use)
    _, body = await env.get("state")
    assert body["disk"] == {"used": shown * MIB, "limit": 10 * 1024 * MIB}


@pytest.mark.parametrize(
    ("root", "used", "limit"),
    [
        ({"usage": 170 * MIB, "total": 2048 * MIB}, 170 * MIB, 2048 * MIB),
        ({"usage": 170 * MIB, "total": 0}, 170 * MIB, 10 * 1024 * MIB),
        # Incus gives 0 for a use that it does not know.
        ({"usage": 0, "total": 2048 * MIB}, None, 2048 * MIB),
        ({"usage": "1"}, None, 10 * 1024 * MIB),
        # The limit does not need a use, and a known use does not make a limit.
        ({"total": 2048 * MIB}, None, 2048 * MIB),
        ({"usage": 170 * MIB, "total": None}, 170 * MIB, None),
        (None, None, 10 * 1024 * MIB),
    ],
)
async def test_the_disk_use_of_incus_counts_when_the_kernel_shows_none(
    env: Env, root: Any, used: int | None, limit: int | None
) -> None:
    env.set_live(0, 0)
    env.fake.live[env.name]["disk"] = {"root": root}
    _, found = await env.get("state")
    assert found["disk"] == {"used": used, "limit": limit}


async def test_no_limit_is_null_and_not_zero(env: Env) -> None:
    config = env.fake.instances[env.name]["config"]
    del config["limits.memory"], config["limits.cpu.allowance"]
    env.set_live(1, 1)
    _, body = await env.get("state")
    assert body["cpu"]["limit"] is None
    assert body["memory"]["limit"] is None


async def test_a_restart_of_the_machine_gives_no_odd_cpu_rate(env: Env) -> None:
    env.set_live(9_000_000_000, 1)
    await env.get("state")
    env.fake.started(env.name)
    env.clock.now += 2
    env.set_live(10_000_000, 1)
    _, body = await env.get("state")
    assert body["cpu"]["used"] is None


async def test_all_open_panels_share_one_read(env: Env) -> None:
    env.set_live(1, 1)
    state = f"/1.0/instances/{env.name}/state"

    def reads() -> int:
        return sum(1 for _, path, _ in env.fake.requests if path == state)

    await asyncio.gather(*(env.get("state") for _ in range(6)))
    assert reads() == 1
    await env.get("state")
    assert reads() == 1
    env.clock.now += 2
    await env.get("state")
    assert reads() == 2
    # With no panel, nothing reads: no task stays.
    assert all(e.task is None for e in env.monitor._entries.values())


async def test_a_machine_that_stops_shows_a_state_and_no_error(env: Env) -> None:
    """Incus answers "Invalid PID" for a moment (TASK-210.14)."""
    env.fake.invalid_pid = True
    status, body = await env.get("state")
    assert (status, body["state"]) == (200, "stopping")
    assert body["processes"] is None
    env.fake.invalid_pid = False
    env.fake.instances[env.name]["status"] = "Stopped"
    env.clock.now += 2
    status, body = await env.get("state")
    assert (status, body["state"], body["started_at"]) == (200, "stopped", None)


@pytest.mark.parametrize(
    ("move", "status", "state"),
    [
        ("stopping", "Running", "stopping"),
        ("stopping", "Stopped", "stopped"),
        ("starting", "Stopped", "starting"),
        ("starting", "Running", "running"),
        ("restarting", "Running", "restarting"),
    ],
)
async def test_the_state_shows_the_step_that_runs(
    env: Env, move: str, status: str, state: str
) -> None:
    env.values.move = move
    env.fake.instances[env.name]["status"] = status
    _, body = await env.get("state")
    assert body["state"] == state


@pytest.mark.parametrize(
    ("now", "found", "fault"),
    [
        ("Running", MachineStatus("up", held=True, failed="stop"), False),
        ("Stopped", MachineStatus("error", held=False, failed="start"), True),
        ("Stopped", MachineStatus("stopped", held=True, failed=None), False),
        # The last look is older than this read.
        ("Running", MachineStatus("error", held=False, failed=None), False),
    ],
)
async def test_the_panel_has_the_status_of_the_sensor(
    env: Env, now: str, found: MachineStatus, fault: bool
) -> None:
    """Review I2: the route gives the result of the one status function."""
    env.fake.instances[env.name]["status"] = now
    env.values.found = found
    _, body = await env.get("state")
    assert (body["fault"], body["held"], body["failed"]) == (
        fault,
        found.held,
        found.failed,
    )
    assert env.values.live == [now.lower()]


async def test_a_step_during_a_read_makes_its_value_old(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review minor 6: the read began before the step, so the next panel reads
    again."""
    real, gate, inside = env.monitor._inside, asyncio.Event(), asyncio.Event()

    async def slow(machine: Machine) -> Any:
        inside.set()
        await gate.wait()
        return await real(machine)

    env.set_live(1, 1)
    monkeypatch.setattr(env.monitor, "_inside", slow)
    first = asyncio.create_task(env.get("state"))
    await inside.wait()
    env.fake.instances[env.name]["status"] = "Stopped"
    env.monitor.forget(AGENT)
    gate.set()
    await first
    assert (await env.get("state"))[1]["state"] == "stopped"
    assert not env.monitor._tasks


async def test_a_missing_machine_is_a_state(env: Env) -> None:
    del env.fake.instances[env.name]
    status, body = await env.get("state")
    assert (status, body["state"]) == (200, "missing")


# -------------------------------------------------------------- the processes


async def test_the_processes_with_their_cpu_and_memory(env: Env) -> None:
    env.process(1, "systemd", b"/sbin/init\0", 100, 1000)
    env.process(40, "python3", b"python3\0-m\0agent\0", 200, 5000)
    env.process(2, "kthread", b"", 0, 0)
    _, body = await env.get("state")
    found = body["processes"]
    assert (found["count"], found["more"]) == (3, False)
    assert [p["command"] for p in found["items"]] == [
        "python3 -m agent",
        "/sbin/init",
        "[kthread]",
    ]
    assert found["items"][0]["memory"] == 5000 * 4096
    assert found["items"][0]["cpu"] is None
    env.clock.now += 2
    env.process(1, "systemd", b"/sbin/init\0", 150, 1000)
    _, body = await env.get("state")
    # 50 ticks of 10 ms in 2 s: 0.25 CPU. The busy one comes first.
    first = body["processes"]["items"][0]
    assert (first["pid"], first["cpu"]) == (1, 0.25)
    # The app only reads: no command runs in the machine.
    assert env.fake.execs == []
    assert {kind for kind, _ in env.disk.calls} <= {3, 11}


async def test_hostile_processes_cannot_grow_the_answer(env: Env) -> None:
    for pid in range(100, 400):
        env.process(pid, "a) S (b", b"x" * 100_000, 1, 10**18)
    _, body = await env.get("state")
    found = body["processes"]
    assert found["more"] is True
    assert len(found["items"]) == LIMITS.shown
    assert found["count"] == LIMITS.processes
    for item in found["items"]:
        assert item["command"] == "x" * LIMITS.chars + "…"
        assert item["memory"] <= 2**53 - 1


@pytest.mark.parametrize(
    "data", [b"", b"1", b"1 (a) S", b"x" * 900, b"1 (a) " + b"-5 " * 40, b"1 a b) c"]
)
def test_a_bad_stat_file_is_no_process(data: bytes) -> None:
    assert parse_stat(data) is None


async def test_a_proc_that_hangs_leaves_the_other_values(env: Env) -> None:
    """The time limit of the read of ``/proc`` is its own. The read never ends,
    so the short limit always applies, also on a slow host."""
    env.disk.add(b"/proc/7/stat", FIFO)
    env.set_live(1, 5 * MIB)
    monitor = MachineMonitor(
        env.incus, env.machines, lambda _a: None, MonitorLimits(seconds=0.2), env.clock
    )
    body = await monitor.read(AGENT)
    await monitor.close()
    assert body["state"] == "running"
    assert body["memory"]["used"] == 5 * MIB
    assert body["processes"] is None
    await wait_until(lambda: env.disk.live == 0)


async def test_only_some_reads_of_proc_run_at_the_same_time(env: Env) -> None:
    """Review minor 12 (2): the limit is for all machines together."""
    env.disk.add(b"/proc/7/stat", FIFO)
    machine = await env.machines.get(AGENT)
    assert machine is not None
    limits = MonitorLimits(seconds=60, reads=2)
    monitor = MachineMonitor(
        env.incus, env.machines, lambda _a: None, limits, env.clock
    )
    running = [asyncio.create_task(monitor._inside(machine)) for _ in range(2)]
    await wait_until(lambda: monitor._reads == 2)
    # The third read gives up at once: it does not wait for a place.
    third = asyncio.create_task(monitor._inside(machine))
    done, _ = await asyncio.wait({third}, timeout=10)
    assert done == {third}
    assert third.result() is None
    assert monitor._reads == 2
    for task in running:
        task.cancel()
    await asyncio.gather(*running, return_exceptions=True)
    assert monitor._reads == 0


async def test_an_endless_proc_file_has_a_limit(env: Env) -> None:
    env.disk.add(b"/proc/7/stat", ZERO)
    env.disk.add(b"/proc/1/net/tcp", ZERO)
    _, body = await env.get("state")
    assert body["processes"]["items"] == []


def test_the_open_ports_of_the_kernel_table() -> None:
    table = (
        b"  sl  local_address rem_address   st tx_queue\n"
        b"   0: 0100007F:1F90 00000000:0000 0A 00000000\n"
        b"   1: 00000000:0050 00000000:0000 0A 00000000\n"
        b"   2: 0100007F:2328 0100007F:9999 01 00000000\n"
        b"   3: 0A00000A:2329 00000000:0000 0A 00000000\n"
        b"garbage\n"
        b"   4: 0100007F:zz 0 0A\n"
    )
    assert listening_ports(table) == {8080, 80}


async def test_the_ports_show_their_health(env: Env) -> None:
    env.disk.add(
        b"/proc/1/net/tcp",
        kernel_file(b"head\n 0: 0100007F:1F90 00000000:0000 0A 0\n"),
    )
    common = {"title": None, "state": "active", "methods": None, "peers": None}
    env.values.ports = [
        {"name": "views", "mode": "mcp", "port": 8080, "path": "/mcp", **common},
        {"name": "old", "mode": "ui", "port": 9000, "path": "/a", **common},
        {"name": "in", "mode": "webhook", "port": 9001, "path": "/", **common},
    ]
    # A port that left the mode ``webhook`` shows no secret (TASK-293.17).
    secret = {"way": "header", "header": "X-Secret"}
    env.values.secrets = {"in": secret, "old": secret}
    _, body = await env.get("state")
    url = "http://127.0.0.1:18000/old/a"
    *others, hook = body["ports"]
    assert (hook["name"], hook["secret"]) == ("in", secret)
    assert others == [
        {
            "name": "views",
            "mode": "mcp",
            "port": 8080,
            "path": "/mcp",
            "listening": True,
            "secret": None,
            "url": None,
            **common,
        },
        {
            "name": "old",
            "mode": "ui",
            "port": 9000,
            "path": "/a",
            "listening": False,
            "secret": None,
            "url": url,
            **common,
        },
    ]
    # With no table, the app does not say that a port is closed.
    del env.disk.nodes[b"/proc/1/net/tcp"]
    env.clock.now += 2
    _, body = await env.get("state")
    assert [p["listening"] for p in body["ports"]] == [None] * 3


# ------------------------------------------------------------------ the steps


async def test_the_step_route_checks_its_body(env: Env) -> None:
    path = f"/api/agents/{AGENT}/machine/state"
    for body in ({}, {"action": "kill"}, [1], {"action": ["stop"]}):
        async with env.api.post(path, json=body) as got:
            assert got.status == 400
    assert env.values.steps == []
    async with env.api.post(path, json={"action": "restart"}) as got:
        assert (got.status, await got.json()) == (202, {"action": "restart"})
    assert env.values.steps == ["restart"]
    env.values.refuse = ApiError(409, "busy", "another step runs")
    async with env.api.post(path, json={"action": "stop"}) as got:
        assert got.status == 409


@pytest.mark.parametrize("route", ["state", "states", "logs"])
async def test_the_routes_are_for_machine_agents_only(env: Env, route: str) -> None:
    env.reader.kind = "other"
    status, body = await env.get(route)
    assert (status, body["error"]["code"]) == (404, "agent_not_found")


# -------------------------------------------------------------------- the log


def entry(text: Any, number: int = 1, **fields: Any) -> bytes:
    data = {
        "__CURSOR": f"s=53cb;i={number:x};b=97cd;m=1;t=1;x=1",
        "__REALTIME_TIMESTAMP": str(1_765_000_000_000_000 + number * 1_000_000),
        "MESSAGE": text,
        "PRIORITY": "6",
        "_SYSTEMD_UNIT": "hagent-agent.service",
        **fields,
    }
    return json.dumps(data).encode() + b"\n"


async def test_the_log_has_the_newest_lines_the_oldest_first(env: Env) -> None:
    # The command gives the newest line first.
    env.says(
        entry("boom", 3, PRIORITY="3"),
        entry("slow", 2, PRIORITY="4", _SYSTEMD_UNIT="web.service"),
        entry("hello", 1, PRIORITY="5", _SYSTEMD_UNIT="systemd-logind.service"),
    )
    status, body = await env.get("logs")
    assert status == 200
    assert [(e["source"], e["level"], e["text"]) for e in body["lines"]] == [
        ("system", "info", "hello"),
        ("web", "warn", "slow"),
        ("agent", "error", "boom"),
    ]
    assert body["next"] == body["lines"][-1]["cursor"]
    assert body["more"] is False
    sent = env.fake.execs[0]
    assert sent["command"] == list(command("info", LOG_LIMITS.lines, 14, None))
    assert "--since=-14d" in sent["command"]
    assert sent["wait-for-websocket"] is True
    # Incus stores no output on the disk of the host.
    assert "record-output" not in sent
    assert (sent["interactive"], "user" in sent) == (False, False)


async def test_the_log_shows_no_secret_of_the_app(env: Env) -> None:
    """Also at the place where the app cuts a long line."""
    secret = "token-0123456789"
    env.logs.secrets = lambda: [secret, "20261230"]
    head = "x" * (LOG_LIMITS.chars - 5)
    env.says(
        entry(head + secret, 3),
        entry("day 20261230", 2),
        entry(f"key={secret}!", 1, _SYSTEMD_UNIT=f"{secret}.service"),
    )
    status, body = await env.get("logs")
    assert status == 200
    first, day, last = body["lines"]
    assert (first["text"], first["source"]) == ("key=[redacted]!", "[redacted]")
    assert day["text"] == "day [redacted]"
    assert last["text"] == (head + "[redacted]")[: LOG_LIMITS.chars]
    assert last["cut"] is True
    assert "token" not in str(body)
    # The place in the log and the time are no text of the machine.
    assert body["next"] == last["cursor"]


async def test_the_log_filters_and_follows_in_the_machine(env: Env) -> None:
    env.says(entry("one", 5, PRIORITY="4"), entry("two", 6, PRIORITY="3"))
    _, body = await env.get("logs", level="warn", source="agent", after=CURSOR)
    assert [e["text"] for e in body["lines"]] == ["one", "two"]
    sent = env.fake.execs[0]["command"]
    assert "--priority=warning" in sent
    assert sent[-5:] == [
        f"--lines=+{LOG_LIMITS.lines}",
        f"--after-cursor={CURSOR}",
        "_SYSTEMD_UNIT=agentd.service",
        "_SYSTEMD_UNIT=hagent-agent.service",
        "_SYSTEMD_UNIT=hagent-template-agent.service",
    ]
    # No new line: the place stays.
    env.says()
    _, body = await env.get("logs", after=CURSOR)
    assert (body["lines"], body["next"]) == ([], CURSOR)
    # The system has no unit of its own. Its filter keeps the place of the
    # lines that it drops.
    env.says(entry("a", 7), entry("k", 8, _SYSTEMD_UNIT=None), entry("b", 9))
    _, body = await env.get("logs", source="system", after=CURSOR)
    assert [e["text"] for e in body["lines"]] == ["k"]
    assert ";i=9;" in body["next"]
    assert not any("_SYSTEMD_UNIT=" in a[:14] for a in env.fake.execs[-1]["command"])


@pytest.mark.parametrize(
    "query",
    [
        {"level": "debug"},
        {"after": "s=1"},
        {"after": f"{CURSOR} --vacuum-size=1"},
        {"after": f"{CURSOR}\n"},
        {"source": "a b"},
        {"source": "-x"},
        {"source": "a/../b"},
        {"source": ""},
        {"source": "x" * 101},
    ],
)
async def test_a_bad_query_runs_no_command(env: Env, query: dict[str, str]) -> None:
    env.says(entry("x"))
    status, _ = await env.get("logs", **query)
    assert status == 400
    assert env.fake.execs == []


@pytest.mark.parametrize(
    "change",
    [
        lambda c: ["/bin/sh", "-c", "id"],
        lambda c: [],
        lambda c: c[:-1],
        lambda c: [*c, "--vacuum-size=1"],
        lambda c: [*c, "_UID=0"],
        lambda c: [c[0], "--file=/etc/shadow", *c[2:]],
        lambda c: [*c[:-1], f"{c[-1]} --file=/x"],
        lambda c: [*c[:-2], f"{c[-2]} {c[-1]}"],
    ],
)
async def test_only_the_fixed_command_goes_to_incus(
    env: Env, change: Callable[[list[str]], list[str]]
) -> None:
    good = list(command("info", 5, 14, None))
    check_exec(good)
    machine = await env.machines.get(AGENT)
    assert machine is not None
    env.says(b"")
    env.fake.requests.clear()
    with pytest.raises(ForbiddenConfigError):
        await env.incus.run_fixed(machine.name, machine.paths, change(good), 10)
    with pytest.raises(ValueError, match="not the machine"):
        await env.incus.run_fixed("other", machine.paths, good, 10)
    assert env.fake.requests == []


async def test_an_endless_log_stops_at_the_limit_of_the_bytes(env: Env) -> None:
    """AC #1 of TASK-210.24. The program is hostile: it never ends."""
    sent = 0

    async def endless() -> AsyncIterator[bytes]:
        nonlocal sent
        for number in range(10**9):
            part = entry("y" * 500, number + 1)
            sent += len(part)
            yield part
            await asyncio.sleep(0)

    env.fake.output = lambda _command: (endless(), 0)
    status, body = await env.get("logs")
    assert status == 200
    assert body["more"] is True
    assert 0 < len(body["lines"]) <= LOG_LIMITS.lines
    for line in body["lines"]:
        assert (len(line["text"]), line["cut"]) == (LOG_LIMITS.chars, True)
    # The app kills the program and frees its place.
    await wait_until(lambda: len(env.fake.signals) == 1)
    assert json.loads(env.fake.signals[0]) == {"command": "signal", "signal": 9}
    assert env.places() == 0


async def test_more_lines_than_the_limit_are_cut(env: Env) -> None:
    env.says(*(entry("z", n) for n in range(30, 0, -1)))
    _, body = await env.get("logs")
    assert len(body["lines"]) == LOG_LIMITS.lines
    assert body["more"] is True
    # The newest lines stay.
    assert ";i=1e;" in body["next"]


async def test_a_line_without_an_end_is_no_log(env: Env) -> None:
    env.says(b"x" * 50_000)
    status, body = await env.get("logs")
    assert (status, body["error"]["code"]) == (502, "read_failed")


async def test_a_silent_program_ends_at_the_time_limit(env: Env) -> None:
    async def silent() -> AsyncIterator[bytes]:
        await asyncio.Event().wait()
        yield b""

    env.fake.output = lambda _command: (silent(), 0)
    logs = MachineLogs(env.incus, env.logs._running, lambda: 14, LogLimits(seconds=0.2))
    with pytest.raises(BrowseError) as err:
        await logs.read(AGENT)
    assert err.value.code == "timeout"
    assert logs.places() == 0


async def test_too_many_log_reads_are_busy(env: Env) -> None:
    gate = asyncio.Event()

    async def slow() -> AsyncIterator[bytes]:
        await gate.wait()
        yield b""

    env.fake.output = lambda _command: (slow(), 0)
    reads = [asyncio.create_task(env.get("logs")) for _ in range(3)]
    await wait_until(lambda: len(env.fake.execs) == 3)
    status, body = await env.get("logs")
    assert (status, body["error"]["code"]) == (429, "busy")
    gate.set()
    assert [s for s, _ in await asyncio.gather(*reads)] == [200] * 3
    assert env.places() == 0


async def test_a_closed_browser_ends_the_log_read(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(browse_api, "WATCH_SECONDS", 0.01)

    async def silent() -> AsyncIterator[bytes]:
        await asyncio.Event().wait()
        yield b""

    env.fake.output = lambda _command: (silent(), 0)
    read = asyncio.create_task(env.get("logs"))
    await wait_until(lambda: env.places() == 1)
    read.cancel()
    # The time limit of the read is 10 s: the wait ends before it.
    await wait_until(lambda: env.places() == 0, limit=9)


@pytest.mark.parametrize(
    "line",
    [
        b"not json",
        b"[]",
        b"null",
        b"{}",
        b"[" * 100_000,
        entry("x", __CURSOR="s=1;x=<b>"),
        entry("x", __CURSOR=5),
        entry("x", __REALTIME_TIMESTAMP="1e99"),
        entry("x", __REALTIME_TIMESTAMP="9" * 30),
        entry("x", __REALTIME_TIMESTAMP="-1"),
        entry("x", __REALTIME_TIMESTAMP=1765440000000000),
        entry("x", __REALTIME_TIMESTAMP=float("inf")),
        entry("x", __REALTIME_TIMESTAMP=[1]),
    ],
)
def test_text_that_is_no_journal_entry_is_dropped(line: bytes) -> None:
    assert parse_line(line, 50) is None


@pytest.mark.parametrize(
    ("message", "text", "cut"),
    [
        ([104, 105, 255], "hi�", False),
        (["a", "b"], "a\nb", False),
        (None, "", True),
        ([1, 999], "", True),
        ([-1], "", True),
        ([float("inf")], "", True),
        ([10**40], "", True),
        ([True], "", True),
        ({"a": 1}, "", True),
        ("\ud800", "?", False),
        ("<b>x</b>", "<b>x</b>", False),
        ("y" * 51, "y" * 50, True),
    ],
)
def test_a_message_is_always_text(message: Any, text: str, cut: bool) -> None:
    found = parse_line(entry(message, PRIORITY=["x"]), 50)
    assert found is not None
    assert (found["text"], found["cut"], found["level"]) == (text, cut, "info")


@pytest.mark.parametrize(
    ("unit", "source"),
    [
        ("hagent-agent.service", "agent"),
        ("agent.service", "system"),
        ("my-web.service", "my-web"),
        ("systemd-journald.service", "system"),
        ("init.scope", "system"),
        ("a b.service", "system"),
        ("x" * 200 + ".service", "system"),
        (None, "system"),
        ({"a": 1}, "system"),
    ],
)
def test_the_source_of_a_line(unit: Any, source: str) -> None:
    assert source_of(unit) == source


@pytest.mark.parametrize(
    "bad",
    [
        {"PRIORITY": float("inf")},
        {"PRIORITY": float("nan")},
        {"PRIORITY": 10**400},
        {"PRIORITY": {"a": 1}},
        {"PRIORITY": "-1"},
        {"__REALTIME_TIMESTAMP": float("inf")},
        {"__REALTIME_TIMESTAMP": "9" * 500},
        {"MESSAGE": [float("inf")]},
        {"_SYSTEMD_UNIT": float("inf")},
        {"__CURSOR": float("inf")},
    ],
)
async def test_a_bad_line_never_hides_the_others(
    env: Env, caplog: pytest.LogCaptureFixture, bad: dict[str, Any]
) -> None:
    """Review I4. ``json`` reads ``1e999`` and ``Infinity`` as a number."""
    raw = json.dumps({**json.loads(entry("bad")), **bad}) + "\n"
    for text in (raw, raw.replace("Infinity", "1e999")):
        env.says(entry("first"), text.encode(), entry("last"))
        status, body = await env.get("logs")
        assert status == 200
        texts = [e["text"] for e in body["lines"]]
        # The command gives the newest line first.
        assert (texts[0], texts[-1]) == ("last", "first")
    assert not [r for r in caplog.records if r.exc_info or r.levelname == "ERROR"]


async def test_a_lost_place_tells_the_panel_to_start_again(env: Env) -> None:
    env.says(code=1)
    status, body = await env.get("logs", after=CURSOR)
    assert (status, body["error"]["code"]) == (409, "place_lost")
    status, body = await env.get("logs")
    assert (status, body["error"]["code"]) == (502, "read_failed")


async def test_the_log_of_a_stopped_machine_tells_its_state(env: Env) -> None:
    env.fake.instances[env.name]["status"] = "Stopped"
    status, body = await env.get("logs")
    assert (status, body["error"]["code"]) == (409, "machine_not_running")
    assert body["error"]["details"] == {"state": "stopped"}
    assert env.fake.execs == []


async def test_no_text_of_the_machine_goes_to_the_app_log(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("DEBUG")
    env.process(9, SECRET, f"run\0--key={SECRET}\0".encode(), 1, 1)
    env.disk.add(b"/proc/1/net/tcp", kernel_file(SECRET.encode()))
    _, body = await env.get("state")
    assert SECRET in json.dumps(body)
    env.says(entry(SECRET))
    _, body = await env.get("logs")
    assert SECRET in json.dumps(body)
    env.says(SECRET.encode(), code=1)
    _, body = await env.get("logs")
    assert SECRET not in json.dumps(body)
    assert SECRET not in caplog.text
