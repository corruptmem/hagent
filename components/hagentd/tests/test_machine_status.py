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
from hagent_app.machine.allowlist import ForbiddenConfigError, check_exec
from hagent_app.machine.browse import BrowseError
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.incus import IncusClient
from hagent_app.machine.journal import (
    LogLimits,
    MachineLogs,
    command,
)
from hagent_app.machine.lifecycle import Machine, Machines, machine_name
from hagent_app.machine.manifest import Manifest
from hagent_app.machine.monitor import (
    MIB,
    MachineMonitor,
    MonitorLimits,
)
from hagent_app.machine.process_commands import SCAN, SNAPSHOT, STOP
from hagent_app.machine.states import MachineStatus
from hagent_app.machine.status_api import StatusApi, StatusParts
from helpers.fake_incus import FakeIncus, fake_incus, short_dir
from helpers.wait import wait_until
from test_machine_browse import AGENT, FIFO, Disk, Node, _front, _Reader
from test_machine_terminal import Audit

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

    audit: Audit = field(default_factory=Audit)
    manifest: Manifest | None = None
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
            agent.version = 1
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
        """The response of a read. A successful stop has no output."""

        async def source(command: list[str]) -> AsyncIterator[bytes]:
            if command[: len(STOP)] == list(STOP):
                return
            for chunk in chunks:
                yield chunk

        self.fake.output = lambda command: (source(command), code)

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
                incus,
                machines,
                lambda _agent: values.move,
                LIMITS,
                clock,
                manifest_of=lambda _: values.manifest,
            )
            logs = MachineLogs(incus, running, lambda: 14, LOG_LIMITS)
            parts = StatusParts(
                cast("Any", reader),
                cast("Any", values),
                monitor,
                logs,
                lambda: cast("Any", values.audit),
            )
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


# -------------------------------------------------------------- the processes


async def test_only_command_roots_can_stop_their_tree(env: Env) -> None:
    def row(pid: int, parent: int, cmd: str, unit: str = "custom") -> dict[str, Any]:
        return {
            "pid": pid,
            "parent": parent,
            "started": 50,
            "cmd": cmd,
            "unit": unit + ".service",
            "name": "test",
            "pages": 1,
            "ticks": 0,
        }

    rows = [
        row(2, 1, "supervisor"),
        row(3, 2, "custom\0--primary"),
        row(4, 3, "sh\0-c\0limit() {\n  ulimit\n}"),
        row(6, 1, "detached"),
        row(7, 1, "web", "views@1"),
        row(8, 1, "log", "system@2"),
    ]
    rows[4]["ports"] = [8080]

    def snapshot() -> None:
        env.says(
            json.dumps(
                {
                    "rows": rows,
                    "uptime": 1000,
                    "more": False,
                    "descriptions": {"views@1.service": "Graphs\x1b daily"},
                }
            ).encode()
        )
        env.clock.now += 2

    snapshot()
    _, body = await env.get("state")
    old = body["processes"]["groups"]
    assert not old["commands"] and not old["services_known"]
    assert [e["command"] for e in env.fake.execs] == [list(SNAPSHOT)]
    assert env.disk.connections == 0
    env.values.manifest = Manifest(
        manifest=1,
        name="Test",
        agent_service="custom.service",
        agent_worker=("--primary",),
        image_services=("system@.service",),
    )
    rows[2]["ticks"] = 150
    rows.extend(row(n, 1, "system", "system@2") for n in range(10, 32))
    rows += [
        row(33, 4, "sh\0-c\0export TRACEPARENT=00\n# Gather\x1b data\nsleep 9"),
        row(34, 2, "sh\0-c\0limit() {\n  ulimit\n}"),
        row(35, 34, "newest"),
    ]
    snapshot()
    _, body = await env.get("state")
    groups = body["processes"]["groups"]
    assert body["processes"]["more"]
    assert [p["pid"] for p in groups["program"]["items"]] == [2, 3]
    jobs = {j["pid"]: j for j in groups["commands"]}
    assert set(jobs) == {4, 6, 34} and not jobs[6]["stoppable"]
    assert jobs[4]["memory"] == 8192 and jobs[4]["title"] == "Gather  data"
    assert jobs[4]["cpu"] == 0.75
    assert jobs[34]["title"] == "newest"
    assert groups["services"][0]["description"] == "Graphs  daily"
    assert [(s["title"], s["ports"]) for s in groups["services"]] == [
        ("views@1.service", [8080])
    ]

    async def stop(pid: int, started: int = 50) -> str:
        async with env.api.post(
            f"/api/agents/{AGENT}/machine/processes/stop",
            json={"pid": pid, "started": started},
        ) as response:
            body = await response.json()
            return "ok" if response.status == 200 else str(body["error"]["code"])

    env.fake.execs.clear()
    for pid in (2, 3, 6, 7, 8, 33):
        assert await stop(pid) == "command_changed"
    assert await stop(4, 51) == "command_changed"
    assert all(e["command"] == list(SCAN) for e in env.fake.execs)
    assert await stop(4) == "ok"
    assert env.fake.execs[-1]["command"] == [*STOP, "custom.service", "4:50:3"]
    assert env.values.audit.calls[-1].request == {"pid": 4, "started": 50}
    assert env.values.audit.ends[-1][1] == "ok"
    rows[1]["cmd"] = "custom --changed"
    snapshot()
    _, body = await env.get("state")
    assert not any(j["stoppable"] for j in body["processes"]["groups"]["commands"])
    assert await stop(3) == "processes_unknown"
    env.says(b"", code=127)
    assert await stop(4) == "stop_unavailable"
    await env.machines.stop(AGENT)
    env.fake.execs.clear()
    assert await stop(4) == "machine_not_running"
    assert not env.fake.execs and not env.disk.connections


async def test_hostile_processes_cannot_grow_the_answer(env: Env) -> None:
    env.says(b'{"rows":[{"pid":true}]}')  # Invalid guest data falls back to SFTP.
    for pid in range(100, 400):
        env.process(pid, "a) S (b", b"x" * 100_000, 1, 10**18)
    _, body = await env.get("state")
    found = body["processes"]
    assert "groups" not in found
    assert found["more"] is True
    assert len(found["items"]) == LIMITS.shown
    assert found["count"] == LIMITS.processes
    for item in found["items"]:
        assert item["command"] == "x" * LIMITS.chars + "…"
        assert item["memory"] <= 2**53 - 1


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


# ------------------------------------------------------------------ the steps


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
