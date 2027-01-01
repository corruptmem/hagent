"""The live values of a machine for the status panel (TASK-210.25).

- **One reader.** Status panels and visible idle chats of one agent share a
  read for ``fresh_seconds``. The monitor does not poll by itself.
- **CPU** is a rate: the CPU time of two reads, divided by the time between
  them. The first read has no rate.
- **The state, CPU, memory and disk** come from Incus and the kernel of the
  host. The machine cannot change them.
- **The processes and the open ports** come from ``/proc`` of the machine,
  through a fixed program or the SFTP fallback. The machine controls both. The app
  limits the bytes, the number and the time, and shows text only.

An argument of a process can hold a key. No log and no table of the app gets
it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aiohttp import ClientError

from hagent_app.machine.grants import RequestError
from hagent_app.machine.incus import IncusError
from hagent_app.machine.process_commands import SCAN, SNAPSHOT, STOP
from hagent_app.machine.process_groups import (
    Process,
    clean,
    groups,
    system_unit,
    trees,
)
from hagent_app.machine.sftp import SftpClient, SftpError, SftpProtocolError
from hagent_app.machine.snapshot import MAX_OUTPUT, Snapshot
from hagent_app.machine.states import start_time

if TYPE_CHECKING:
    from hagent_app.machine.incus import IncusClient
    from hagent_app.machine.lifecycle import Machine, Machines
    from hagent_app.machine.manifest import Manifest
    from hagent_app.machine.pool import DiskUse

_LOG = logging.getLogger(__name__)

MIB = 1024 * 1024
# The kernel gives the CPU time of a process in 1/100 s, and its memory in
# pages of 4 KiB (x86-64 and arm64 of Debian).
_TICKS = 100
_PAGE = 4096
# A larger number is no real value, and JavaScript cannot hold it.
_MAX = 2**53 - 1
_NANO = 1_000_000_000


@dataclass(frozen=True, slots=True)
class MonitorLimits:
    """``seconds`` is the time of the read of ``/proc``. ``state_seconds`` is
    the time of the calls of Incus."""

    fresh_seconds: float = 1.5
    # An older read gives no CPU rate.
    rate_seconds: float = 60.0
    state_seconds: float = 5.0
    seconds: float = 4.0
    entries: int = 5000
    processes: int = 400
    shown: int = 50
    chars: int = 300
    net_bytes: int = 64 * 1024
    # The reads of ``/proc`` of all machines at the same time.
    reads: int = 4


@dataclass(frozen=True, slots=True)
class Inside:
    """What ``/proc`` of the machine tells."""

    processes: list[Process]
    more: bool
    listening: frozenset[int] | None
    at: float
    uptime: int | None
    descriptions: dict[str, str]
    ports: dict[int, set[int]]
    grouped: bool = True


@dataclass(slots=True)
class _Entry:
    value: dict[str, Any] | None = None
    at: float = 0.0
    task: asyncio.Task[dict[str, Any]] | None = None
    # The last CPU time: the start of the machine, the time and the value.
    cpu: tuple[str | None, float, int] | None = None
    inside: Inside | None = None


def memory_limit(config: Mapping[str, Any]) -> int | None:
    """The memory limit of the instance in bytes, or ``None``: no limit."""
    found = re.fullmatch(r"([0-9]{1,9})MiB", str(config.get("limits.memory", "")))
    return int(found[1]) * MIB if found else None


def cpu_limit(config: Mapping[str, Any]) -> float | None:
    """The CPU limit of the instance in CPUs, or ``None``: no limit."""
    found = re.fullmatch(
        r"([0-9]{1,6})ms/([1-9][0-9]{0,5})ms",
        str(config.get("limits.cpu.allowance", "")),
    )
    return int(found[1]) / int(found[2]) if found else None


def parse_stat(data: bytes) -> tuple[int, int, int, str, int] | None:
    """The start, CPU time, memory, name and parent of a process from its
    ``stat`` file. The name can hold spaces and brackets."""
    head, bracket, rest = data.rpartition(b")")
    fields = rest.split()
    try:
        parent = int(fields[1])
        ticks = int(fields[11]) + int(fields[12])
        started, pages = int(fields[19]), int(fields[21])
    except ValueError, IndexError:
        return None
    if (
        not bracket
        or min(ticks, started, pages, parent) < 0
        or started > _MAX
        or fields[0] in {b"Z", b"X"}
    ):
        return None
    name = head.partition(b"(")[2].decode("utf-8", "replace")
    return started, min(ticks, _MAX), min(pages * _PAGE, _MAX), name, parent


def listening_ports(table: bytes) -> set[int]:
    """The TCP ports of ``/proc/<pid>/net/tcp`` or ``tcp6`` that answer on
    127.0.0.1."""
    found: set[int] = set()
    for line in table.split(b"\n")[1:]:
        parts = line.split()
        if len(parts) < 4 or parts[3] != b"0A":  # noqa: PLR2004 - the fields
            continue
        address, _, port = parts[1].partition(b":")
        loopback = address in {
            b"00000000",
            b"0100007F",
            b"0" * 32,
            b"0000000000000000FFFF00000100007F",
        }
        with contextlib.suppress(ValueError):
            if loopback:
                found.add(int(port, 16))
    return found


async def _file(sftp: SftpClient, path: bytes, limit: int) -> bytes:
    """The first ``limit`` bytes of a file of the kernel. It gives no size."""
    handle, _ = await sftp.open(path)
    try:
        return await _read_bytes(sftp, handle, limit)
    finally:
        await sftp.close(handle)


async def _read_bytes(sftp: SftpClient, handle: bytes, limit: int) -> bytes:
    data = b""
    while len(data) < limit:
        part = await sftp.read(handle, len(data), limit - len(data))
        if not part:
            break
        data += part
    return data


async def _process(
    sftp: SftpClient, pid: bytes, limits: MonitorLimits
) -> Process | None:
    """One process, or ``None`` when it is gone."""
    try:
        found = parse_stat(await _file(sftp, b"/proc/" + pid + b"/stat", 1024))
        if found is None:
            return None
        line = await _file(sftp, b"/proc/" + pid + b"/cmdline", 4 * limits.chars)
    except SftpError:
        return None
    started, ticks, memory, name, parent = found
    args = tuple(line.rstrip(b"\0").decode("utf-8", "replace").split("\0"))
    command = clean(" ".join(args) or f"[{name}]", limits.chars)
    return Process(int(pid), started, ticks, memory, command, parent, "", args, command)


async def read_inside(
    sftp: SftpClient, limits: MonitorLimits, clock: Callable[[], float]
) -> Inside:
    """The processes of the machine, and its open ports."""
    pids: list[bytes] = []
    more = False
    entries = 0
    async with contextlib.aclosing(sftp.entries(b"/proc")) as found:
        async for name, _ in found:
            entries += 1
            if entries > limits.entries:
                more = True
                break
            if len(name) <= 7 and name.isdigit():  # noqa: PLR2004 - the largest PID
                pids.append(name)
    if len(pids) > limits.processes:
        more = True
        pids = sorted(pids, key=int)[-limits.processes :]
    at = clock()
    processes = [
        process
        for pid in pids
        if (process := await _process(sftp, pid, limits)) is not None
    ]
    listening: set[int] | None = set()
    for file in (b"tcp", b"tcp6"):
        try:
            # ``self`` is no process: Incus reads from outside.
            table = await _file(sftp, b"/proc/1/net/" + file, limits.net_bytes)
        except SftpError:
            if file == b"tcp":
                listening = None
                break
            continue
        if listening is not None:
            listening |= listening_ports(table)
    return Inside(
        processes,
        more,
        None if listening is None else frozenset(listening),
        at,
        None,
        {},
        {},
        grouped=False,
    )


def _decode(
    output: bytes, at: float, limits: MonitorLimits, manifest: Manifest | None
) -> Inside:
    data = Snapshot.model_validate_json(output, strict=True)
    image = set(manifest.image_services or ()) if manifest else set()
    agent = manifest.agent_service if manifest else None
    processes = []
    system = []
    seen: set[int] = set()
    for row in data.rows:
        if row.pid in seen:
            raise ValueError
        seen.add(row.pid)
        process = row.process(limits.chars)
        if process.unit != agent and system_unit(process.unit, image):
            system.append(process)
        else:
            processes.append(process)
    # Never spend the command budget on system processes. Retain all commands
    # and services within the independent wire limit.
    return Inside(
        processes + system[: limits.processes],
        data.more or len(system) > limits.processes,
        None if data.listening is None else frozenset(data.listening),
        at,
        data.uptime,
        {k: clean(v, 100) for k, v in data.descriptions.items()},
        {r.pid: set(r.ports) for r in data.rows if r.ports},
    )


def _image(config: Mapping[str, Any]) -> dict[str, Any] | None:
    """The image of the machine, as Incus knows it."""
    name = " ".join(
        str(config[key])[:60]
        for key in ("image.os", "image.release")
        if isinstance(config.get(key), str)
    )
    digest = config.get("volatile.base_image")
    if not name and not isinstance(digest, str):
        return None
    return {
        "name": name or None,
        "fingerprint": digest[:12] if isinstance(digest, str) else None,
    }


class MachineMonitor:
    """The values of each machine. ``moving`` tells the step of the app that
    runs for an agent: ``starting``, ``stopping`` or ``restarting``."""

    def __init__(  # noqa: PLR0913 - sources and test limits
        self,
        incus: IncusClient,
        machines: Machines,
        moving: Callable[[str], str | None],
        limits: MonitorLimits | None = None,
        clock: Callable[[], float] = time.monotonic,
        *,
        manifest_of: Callable[[str], Manifest | None] = lambda _: None,
    ) -> None:
        self._incus = incus
        self._machines = machines
        self._moving = moving
        self._limits = limits or MonitorLimits()
        self._clock = clock
        self._manifest_of = manifest_of
        self._entries: dict[str, _Entry] = {}
        # Also the reads of the entries that ``forget`` replaced.
        self._tasks: set[asyncio.Task[dict[str, Any]]] = set()
        self._reads = 0

    async def read(self, agent_id: str) -> dict[str, Any]:
        """The values now. Each caller at the same time gets the same read."""
        now = self._clock()
        for old in [
            a
            for a, e in self._entries.items()
            if e.task is None and now - e.at > self._limits.rate_seconds
        ]:
            del self._entries[old]
        entry = self._entries.setdefault(agent_id, _Entry(at=now))
        fresh = now - entry.at < self._limits.fresh_seconds
        if entry.value is None or not fresh:
            if entry.task is None:
                entry.task = asyncio.create_task(
                    self._read(agent_id, entry), name=f"machine-monitor-{agent_id}"
                )
                self._tasks.add(entry.task)
                entry.task.add_done_callback(lambda task: self._done(entry, task))
            # A panel that closes does not end the read of the others.
            entry.value = await asyncio.shield(entry.task)
        # A step of the app can start between two reads. A step that has its
        # result already shows the result.
        moving = self._moving(agent_id)
        done = {"starting": "running", "stopping": "stopped"}
        if moving is None or entry.value["state"] == done.get(moving):
            return entry.value
        return {**entry.value, "state": moving}

    async def stop(self, agent_id: str, pid: int, started: int) -> None:
        """Check membership again without reading ports or unit files."""
        async with asyncio.timeout(self._limits.state_seconds):
            machine = await self._machines.find(agent_id)
            if machine is None or await self._machines.state(agent_id) != "running":
                raise RequestError("machine_not_running", "The machine does not run.")
            try:
                inside = await self._snapshot(machine, SCAN)
            except ValueError:
                raise RequestError(
                    "processes_unknown",
                    "The machine did not give a usable process list.",
                ) from None
            except IncusError:
                raise _unavailable() from None
            program, commands, identified = trees(
                inside.processes, self._manifest_of(agent_id)
            )
            if not identified:
                raise RequestError(
                    "processes_unknown", "The app cannot identify the agent program."
                )
            parents = {p.pid for p in program}
            for tree in commands:
                root = tree[0]
                if (root.pid, root.started) == (
                    pid,
                    started,
                ) and root.parent in parents:
                    await self._signal(machine, root)
                    self.forget(agent_id)
                    return
            raise _changed()

    async def _signal(self, machine: Machine, root: Process) -> None:
        command = (*STOP, root.unit, f"{root.pid}:{root.started}:{root.parent}")
        try:
            result = await self._incus.run_fixed(
                machine.name, machine.paths, command, 1024
            )
        except IncusError:
            raise _unavailable() from None
        if result.code == 2:  # noqa: PLR2004 - identity changed
            raise _changed()
        if result.code != 0:
            raise _unavailable()

    async def _snapshot(self, machine: Machine, command: tuple[str, ...]) -> Inside:
        at = self._clock()
        result = await self._incus.run_fixed(
            machine.name, machine.paths, command, MAX_OUTPUT
        )
        if result.cut:
            raise ValueError
        if result.code != 0:
            raise _unavailable()
        return _decode(
            result.output, at, self._limits, self._manifest_of(machine.agent_id)
        )

    def forget(self, agent_id: str) -> None:
        """The state changed: the next read asks Incus. A read that runs now can
        have the old state. It goes on for its own callers only."""
        if (old := self._entries.get(agent_id)) is not None:
            self._entries[agent_id] = _Entry(
                at=self._clock(), cpu=old.cpu, inside=old.inside
            )

    def _done(self, entry: _Entry, task: asyncio.Task[dict[str, Any]]) -> None:
        self._tasks.discard(task)
        entry.task = None
        entry.at = self._clock()
        if not task.cancelled():
            task.exception()  # each caller has it

    async def close(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._entries.clear()

    async def _read(self, agent_id: str, entry: _Entry) -> dict[str, Any]:
        async with asyncio.timeout(self._limits.state_seconds):
            machine = await self._machines.find(agent_id)
            if machine is None:
                return _off("missing")
            data = await self._incus.instance(machine.name)
            live = await self._state(machine.name)
            disk = await self._machines.disk_use(agent_id)
        config: Mapping[str, Any] = data.get("config") or {}
        status = str((live or data).get("status", "")).lower()
        if status == "running" and live is None:
            # Incus has no values for a moment while a machine stops or starts
            # ("Invalid PID").
            state = "stopping"
        elif status in {"running", "stopped"}:
            state = status
        else:
            state = "error"
        started = start_time(data.get("last_used_at"))
        limit = self._machines.limits_of(agent_id).disk_gib * 1024 * MIB
        answer = {
            **_off(state),
            "started_at": started if state == "running" else None,
            "image": _image(config),
            "cpu": {"used": None, "limit": cpu_limit(config)},
            "memory": {"used": None, "limit": memory_limit(config)},
            "disk": _disk(disk, limit, live),
        }
        if state != "running" or live is None:
            entry.cpu = entry.inside = None
            return answer
        answer["cpu"]["used"] = self._cpu(entry, started, live)
        answer["memory"]["used"] = _number(live.get("memory"), "usage")
        inside = await self._inside(machine)
        if inside is not None:
            answer["processes"] = _processes(
                inside, entry.inside, self._limits, self._manifest_of(agent_id)
            )
            answer["listening"] = (
                None if inside.listening is None else sorted(inside.listening)
            )
        entry.inside = inside
        return answer

    async def _state(self, name: str) -> dict[str, Any] | None:
        try:
            return await self._incus.state(name)
        except IncusError:
            return None

    def _cpu(
        self, entry: _Entry, started: str | None, live: Mapping[str, Any]
    ) -> float | None:
        """The CPU use in CPUs since the last read."""
        usage, now = _number(live.get("cpu"), "usage"), self._clock()
        last = entry.cpu
        if usage is None:
            return None
        if last is not None and now <= last[1]:
            return None
        entry.cpu = (started, now, usage)
        if last is None or last[0] != started or usage < last[2]:
            return None
        if now - last[1] > self._limits.rate_seconds:
            return None
        return round((usage - last[2]) / _NANO / (now - last[1]), 4)

    async def _inside(self, machine: Machine) -> Inside | None:
        """``/proc`` of the machine, or ``None``: the machine gave no usable
        answer, or too many reads run."""
        if self._reads >= self._limits.reads:
            return None
        self._reads += 1
        try:
            with contextlib.suppress(
                TimeoutError, RequestError, IncusError, OSError, ClientError, ValueError
            ):
                async with asyncio.timeout(self._limits.seconds):
                    return await self._snapshot(machine, SNAPSHOT)
            # Old images may have no Python. The flat list needs only SFTP.
            async with (
                asyncio.timeout(self._limits.seconds),
                self._incus.files(machine.name, machine.paths) as sftp,
            ):
                return await read_inside(sftp, self._limits, self._clock)
        except (
            TimeoutError,
            SftpError,
            SftpProtocolError,
            IncusError,
            EOFError,
            OSError,
            ClientError,
        ) as err:
            # Its text can hold a name of the machine.
            _LOG.debug("no processes of %s: %s", machine.name, type(err).__name__)
            return None
        finally:
            self._reads -= 1


def _changed() -> RequestError:
    return RequestError(
        "command_changed",
        "The command changed or is protected. Check the process list again.",
    )


def _unavailable() -> RequestError:
    return RequestError(
        "stop_unavailable",
        "Stop needs Python 3 and process descriptor support in the machine.",
    )


def _off(state: str) -> dict[str, Any]:
    return {
        "state": state,
        "started_at": None,
        "image": None,
        "cpu": None,
        "memory": None,
        "disk": None,
        "processes": None,
        "listening": None,
    }


def _disk(
    use: DiskUse | None, limit: int, live: Mapping[str, Any] | None
) -> dict[str, int | None]:
    """The disk use, from the kernel. It counts the data of the image too, as the
    limit of the kernel does. The kernel gives a small reserve above ``limit``.

    When the app cannot see the quota of the pool, the state of Incus counts. Its
    ``total`` is the whole limit of the root disk. Incus gives 0 for a value that it
    does not know, and then ``limit`` counts. A total of ``null`` says that the disk
    has no known limit."""
    if use is not None:
        return {"used": min(use.used, limit), "limit": limit}
    disks = (live or {}).get("disk")
    root = disks.get("root") if isinstance(disks, Mapping) else None
    if not isinstance(root, Mapping):
        return {"used": None, "limit": limit}
    unknown = "total" in root and root["total"] is None
    return {
        "used": _number(root, "usage") or None,
        "limit": None if unknown else _number(root, "total") or limit,
    }


def _number(part: Any, key: str) -> int | None:
    value = part.get(key) if isinstance(part, Mapping) else None
    return value if isinstance(value, int) and value >= 0 else None


def _processes(
    now: Inside, last: Inside | None, limits: MonitorLimits, manifest: Manifest | None
) -> dict[str, Any]:
    """The processes with the most CPU, then the most memory."""
    before = (
        {} if last is None else {(p.pid, p.started): p.ticks for p in last.processes}
    )
    seconds = 0.0 if last is None else now.at - last.at
    rows: list[dict[str, Any]] = []
    for process in now.processes:
        ticks = before.get((process.pid, process.started))
        if (
            ticks is None
            and last
            and last.uptime is not None
            and process.started > last.uptime
        ):
            ticks = 0
        rate = (
            None
            if ticks is None or seconds <= 0 or process.ticks < ticks
            else round((process.ticks - ticks) / _TICKS / seconds, 4)
        )
        rows.append(
            {
                "pid": process.pid,
                "command": process.command,
                "cpu": rate,
                "memory": process.memory,
            }
        )
    rows.sort(key=lambda r: (-(r["cpu"] or 0), -r["memory"], r["pid"]))
    return {
        "items": rows[: limits.shown],
        **(
            {"groups": groups(now, manifest, rows, limits.shown)} if now.grouped else {}
        ),
        "count": len(rows),
        "more": now.more,
    }
