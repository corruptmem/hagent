"""The machine lifecycle of the outer shell: provision, start, stop and
remove (design-machine sections 3, 6 and 17).

A machine is an unprivileged Incus system container:

- no profile, so no network interface except ``lo``;
- an isolated idmap with a pinned base, so that the owner of the channel
  socket stays correct after a restart (spike section 2);
- limits from outside: ``limits.memory``, ``limits.cpu.allowance``,
  ``limits.processes`` and the root disk size. The root disk size adds the
  image size, because the btrfs quota counts the shared image data;
- the channel: a read-only directory device of the host endpoint directory
  at ``/hagent/ipc``, and a proxy device from ``127.0.0.1:3180`` in the
  machine to the host socket;
- the egress: a proxy device from ``127.0.0.1:3128`` in the machine to the
  egress socket in the same host directory (``egress.py``);
- ``/hagent/bin``: a read-only directory device with the tools of the app,
  the same for each machine;
- ``/hagent/run``: a read-only directory device with the env file and the
  metadata of the agent (``metadata.py``).

Each value comes from the machine settings and the machine name, never
from agent input. The allowlist checks each write (``allowlist.py``).
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import os
import re
import shutil
import stat
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass, replace
from http import HTTPStatus
from pathlib import Path
from typing import Any, Literal

import aiohttp

from hagent_app.machine.allowlist import (
    AGENT_KEY,
    BROKEN_DEVICE,
    CHANNEL_DEVICE,
    CHANNEL_SOCKET,
    CHANNEL_TCP,
    EGRESS_DEVICE,
    EGRESS_SOCKET,
    INSTALLATION_KEY,
    IPC_DEVICE,
    LIMITS_KEY,
    MANAGED_KEY,
    NESTING_KEY,
    PORT_DEVICE_PREFIX,
    RAW_SECCOMP,
    RESERVE_KEY,
    RETIRED_DEVICES,
    RETIRED_PORT_MODES,
    ROOT_DEVICE,
    ROOT_SETTING,
    ForbiddenConfigError,
    MachinePaths,
    broken_device,
    broken_snapshot,
    check_config,
    check_devices,
    egress_device,
    folder_devices,
    is_former_device,
    is_port_device,
    old_mount,
    paths_for,
)
from hagent_app.machine.allowlist import port_device_name as port_device
from hagent_app.machine.allowlist import port_socket_name as port_socket
from hagent_app.machine.client_dir import write_env
from hagent_app.machine.config import IDMAP_SIZE, MachineConfig
from hagent_app.machine.images import Image, ImageError
from hagent_app.machine.incus import IncusClient, IncusError
from hagent_app.machine.limits import (
    FIELDS,
    SHRINK_SHARE,
    Limits,
    effective,
    in_incus,
    kept_config,
    size_bytes,
)
from hagent_app.machine.pool import DiskUse, Pool
from hagent_app.machine.states import Change, StateRecords, caused, start_time
from hagent_app.maintenance.gate import RunGate

_LOG = logging.getLogger(__name__)
# The count of the memory kills in a machine, and the time to read it.
KILLS_FILE = b"/sys/fs/cgroup/memory.events"
KILLS_SECONDS = 3.0
# The tries of a restore that Incus refuses with "In use". On the VM, three
# reverts in a row got it at once after the stop (TASK-210.7), then the
# error did not come back; the cause is not known.
RESTORE_TRIES = 5
RESTORE_WAIT_SECONDS = 2.0
# The tries of a write after a failed start. Incus cleans up with its own
# "stop" operation and refuses writes until it ends (TASK-210.21).
BUSY_TRIES = 60
BUSY_WAIT_SECONDS = 0.5

type MachineState = Literal["running", "stopped", "missing", "error"]


class MachineError(RuntimeError):
    """The outer shell could not do a lifecycle step."""


@dataclass(frozen=True, slots=True)
class Machine:
    """One machine as the outer shell knows it."""

    name: str
    agent_id: str
    idmap_base: int
    paths: MachinePaths


# The cause of the restart of a machine that runs without the seccomp filter
# (TASK-210.43). The state record shows it.
FILTER_RESTART = "The app restarted it to load the disk filter"


@dataclass(frozen=True, slots=True)
class StartResult:
    """The result of a start. ``grew`` is true when Incus could not write to
    the full root disk and the outer shell added the reserve. This happens
    only while the host switch ``quota_override`` is off (``pool.py``).
    ``started`` is false when the machine ran already."""

    grew: bool = False
    started: bool = True


def machine_name(config: MachineConfig, agent_id: str) -> str:
    """The Incus name of the machine of ``agent_id``. Incus names take
    letters, digits and hyphens, at most 63 characters."""
    clean = re.sub(r"[^a-z0-9-]", "-", agent_id.lower()).strip("-")
    name = f"{config.name_prefix}{clean}"[:63].rstrip("-")
    if not clean:
        msg = f"no machine name for the agent ID {agent_id!r}"
        raise MachineError(msg)
    return name


async def _no_image(_agent_id: str) -> Image:
    msg = "no image source is bound"
    raise MachineError(msg)


def _already(err: IncusError, state: str) -> bool:
    """True for the Incus error "The instance is already <state>"."""
    return f"already {state}" in err.message.lower()


async def _when_idle[T](write: Callable[[], Awaitable[T]]) -> T:
    """Run ``write`` after a failed start. Run it again while Incus is
    busy with the instance."""
    for _ in range(BUSY_TRIES - 1):
        try:
            return await write()
        except IncusError as err:
            if not err.busy:
                raise
        await asyncio.sleep(BUSY_WAIT_SECONDS)
    return await write()


@dataclass(frozen=True, slots=True)
class IdmapRange:
    """The host user IDs of one isolated instance."""

    instance: str
    project: str
    base: int
    size: int
    managed: bool


def _overlap(base: int, size: int, other: IdmapRange) -> bool:
    return other.base < base + size and other.base + other.size > base


def _range_size(config: Mapping[str, Any], base: int) -> int:
    """The size of the range at ``base``: ``security.idmap.size``, else the
    ``volatile.idmap.next`` entry at ``base``, else the Incus default."""
    value = config.get("security.idmap.size")
    if isinstance(value, str) and value.isdigit():
        return int(value)
    with contextlib.suppress(ValueError, TypeError):
        entries = json.loads(str(config.get("volatile.idmap.next") or "[]"))
        sizes = [
            int(e["Maprange"])
            for e in entries
            if isinstance(e, dict) and int(e.get("Hostid", -1)) == base
        ]
        if sizes:
            return max(sizes)
    return IDMAP_SIZE


def used_idmap_ranges(instances: list[dict[str, Any]]) -> list[IdmapRange]:
    """The host ranges of the isolated instances of the server.

    An instance without ``security.idmap.isolated`` uses the shared map of
    Incus. That map spans the whole range of Incus, so it overlaps every
    range by design. Only isolated ranges must not overlap each other."""
    found: list[IdmapRange] = []
    for item in instances:
        config: Mapping[str, Any] = item.get("config") or {}
        if config.get("security.idmap.isolated") != "true":
            continue
        bases = {
            int(v)
            for k in ("security.idmap.base", "volatile.idmap.base")
            if isinstance(v := config.get(k), str) and v.isdigit()
        }
        found.extend(
            IdmapRange(
                instance=str(item.get("name", "")),
                project=str(item.get("project", "")),
                base=base,
                size=_range_size(config, base),
                managed=config.get(MANAGED_KEY) == "true",
            )
            for base in bases
        )
    return found


def foreign_overlaps(
    config: MachineConfig, instances: list[dict[str, Any]]
) -> list[IdmapRange]:
    """The isolated ranges outside hagent that reach into the hagent range."""
    size = config.idmap_slots * IDMAP_SIZE
    return [
        r
        for r in used_idmap_ranges(instances)
        if not r.managed and _overlap(config.idmap_base_first, size, r)
    ]


def _port_file(name: str) -> bool:
    """True for the file name of the socket of a port device."""
    key = name.removeprefix("port-").removesuffix(".sock")
    return name == port_socket(key) and (
        is_port_device(port_device(key)) or key in RETIRED_PORT_MODES
    )


def _idmap_base(data: Mapping[str, Any]) -> int:
    """The host ID of root in the machine of the instance ``data``."""
    return int(data["config"]["security.idmap.base"])


def _remove_strangers(folder: Path) -> None:
    """Remove each entry of a channel directory that is no socket of the app or
    of a port device (TASK-259). Nothing here follows a link."""
    found: list[tuple[str, os.stat_result]] = []
    with os.scandir(folder) as entries:
        for entry in entries:
            # The app can replace one of its sockets at the same time.
            with contextlib.suppress(FileNotFoundError):
                found.append((entry.name, entry.stat(follow_symlinks=False)))
    strangers = [
        (name, stat.S_ISDIR(info.st_mode))
        for name, info in found
        if not stat.S_ISSOCK(info.st_mode)
        or not (
            name in {CHANNEL_SOCKET, EGRESS_SOCKET}
            # Incus makes the socket of a port as host root.
            or (_port_file(name) and info.st_uid == os.geteuid())
        )
    ]
    for name, is_folder in strangers:
        path = folder / name
        try:
            if is_folder:
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
        except OSError as err:
            _LOG.warning("cannot remove an unknown file in %s: %s", folder, err)
    if strangers:
        _LOG.warning("removed %d unknown files in %s", len(strangers), folder)


def _port_device(paths: MachinePaths, key: str, port: int) -> dict[str, str]:
    return {
        "type": "proxy",
        "bind": "host",
        "listen": f"unix:{paths.channel_dir}/{port_socket(key)}",
        "connect": f"tcp:127.0.0.1:{port}",
    }


def _resized(
    paths: MachinePaths, now: Mapping[str, Any], root: Mapping[str, str]
) -> dict[str, str]:
    """The root disk ``now`` with the size of ``root``. A patch replaces the whole
    device, so the settings of a person must be in it."""
    kept = {k: str(v) for k, v in now.items() if ROOT_SETTING.fullmatch(k)}
    if lost := sorted(now.keys() - kept.keys() - root.keys()):
        _LOG.warning(
            "the new disk size of %s removes these settings of its root disk: %s",
            paths.machine,
            ", ".join(lost),
        )
    return {**kept, **root}


def _limit_config(values: Mapping[str, float]) -> dict[str, str]:
    """The Incus config of the limits ``values``. The disk is no config key."""
    forms = {
        "memory_mib": ("limits.memory", "MiB"),
        "cpu_percent": ("limits.cpu.allowance", "ms/100ms"),
        "processes": ("limits.processes", ""),
    }
    return {
        key: f"{values[name]:.0f}{unit}"
        for name, (key, unit) in forms.items()
        if name in values
    }


def foreign_text(machine: str) -> str:
    return (
        f"the machine {machine} belongs to another installation of hagent. System"
        " health shows it: a person can adopt it there"
    )


def foreign(config: MachineConfig, keys: Mapping[str, Any]) -> bool:
    """The machine with the config ``keys`` belongs to another install. A machine
    with no ID is from before TASK-292.8, so nobody knows its install."""
    return keys.get(INSTALLATION_KEY) not in {None, "", config.installation_id}


@dataclass(frozen=True, slots=True)
class Found:
    """One machine of hagent as Incus lists it, of each install. ``agent_id`` is
    empty when the key is missing. ``named``: it has the name that this install
    gives the machine of ``agent_id``."""

    name: str
    agent_id: str
    running: bool
    foreign: bool
    named: bool
    item: Mapping[str, Any]

    @property
    def installation_id(self) -> str:
        return str((self.item.get("config") or {}).get(INSTALLATION_KEY) or "")


async def all_machines(incus: IncusClient, config: MachineConfig) -> list[Found]:
    """The machines of hagent in the project. An instance between two states, or
    with a state that Incus does not know, counts as running."""
    found = []
    for item in await incus.instances():
        keys = item.get("config") or {}
        if item.get("project") != config.project or keys.get(MANAGED_KEY) != "true":
            continue
        name, agent_id = str(item.get("name")), str(keys.get(AGENT_KEY) or "")
        try:
            named = name == machine_name(config, agent_id)
        except MachineError:
            named = False
        running = str(item.get("status")).lower() != "stopped"
        found.append(Found(name, agent_id, running, foreign(config, keys), named, item))
    return found


async def running_machines(incus: IncusClient, config: MachineConfig) -> dict[str, str]:
    """Each machine that is not off, as Incus lists it now: the agent ID by the name.
    A machine of another install is not in it."""
    return {
        m.name: m.agent_id
        for m in await all_machines(incus, config)
        if m.running and not m.foreign
    }


class Machines:
    """The lifecycle of the machines of one install."""

    def __init__(
        self, config: MachineConfig, incus: IncusClient, pool: Pool | None = None
    ) -> None:
        self._config = config
        self._incus = incus
        self.pool = pool or Pool(config.pool_dir)
        # One lock for each machine: lifecycle steps of one machine run one
        # after the other.
        self._locks: dict[str, asyncio.Lock] = {}
        # One lock for the install around the choice of an idmap base and
        # the create: two provisions must not take the same base. Take the
        # machine lock first, then this one.
        self._create_lock = asyncio.Lock()
        # The machines with the disk reserve in use, by agent ID.
        self.reserve_used: set[str] = set()
        # The machines whose last start failed for a full disk, by agent ID.
        self.start_disk_full: set[str] = set()
        # The maintenance mode closes it: then no machine starts (TASK-288).
        self.gate = RunGate()
        # Writes a record of each start and stop (TASK-210.9).
        self.records: StateRecords | None = None
        # The machines whose devices below ``/hagent`` this app run checked.
        self._meta_checked: set[str] = set()
        # The agents whose machine runs since before TASK-259. It needs a restart
        # to get the present mounts (``MachineComponent.problems``).
        self.restart_needed: set[str] = set()
        # The same for the device of the egress proxy.
        self._egress_checked: set[str] = set()
        # A reconnect and later invocations can check the same machine.
        self._layout_warned: set[str] = set()
        # The app calls it when the machine of an agent went off.
        self.stopped: Callable[[str], None] | None = None
        # The app holds it around each stop and restart of the machine of an
        # agent (TASK-239): it ends the reads of the file browser first, and
        # refuses new ones until the stop is done. An open SFTP session keeps
        # the machine busy, and Incus kills it only after 30 s.
        self.stopping: Callable[[str], AbstractContextManager[None]] = lambda _id: (
            contextlib.nullcontext()
        )
        # Runs before a machine that is off starts (``RoomService.forget_hearing``).
        self.starting: Callable[[str], Awaitable[None]] | None = None
        # Runs when the machine runs after a start (``RoomService.woke``).
        self.started: Callable[[str], Awaitable[None]] | None = None
        # The limits of the machine of an agent (TASK-210.30): the definition
        # field ``machine.limits`` under the settings. The app binds it; the
        # default gives the settings.
        self.limits_of: Callable[[str], Limits] = lambda _id: effective(config, None)
        # The image of a new machine, and its disk space in MiB (TASK-264.2).
        # ``None``: a machine with no image record has the size of the settings.
        # The app binds both. A machine that exists never needs its image.
        self.image_of: Callable[[str], Awaitable[Image]] = _no_image
        self.image_mib_of: Callable[[str], int | None] = lambda _id: None

    @property
    def config(self) -> MachineConfig:
        return self._config

    def _lock(self, name: str) -> asyncio.Lock:
        return self._locks.setdefault(name, asyncio.Lock())

    def paths(self, agent_id: str) -> MachinePaths:
        return paths_for(self._config, machine_name(self._config, agent_id))

    # ------------------------------------------------------------ reads

    async def find(self, agent_id: str) -> Machine | None:
        """The machine of ``agent_id``, or ``None``. It changes no state, so
        the caller needs no lock."""
        found = await self._find(agent_id)
        return None if found is None else found[0]

    async def get(self, agent_id: str) -> Machine | None:
        """The machine of ``agent_id``, or ``None``. It also sets
        ``reserve_used``."""
        found = await self._find(agent_id)
        if found is None:
            return None
        machine, data = found
        # The root size tells whether the reserve is in use, also after an
        # app restart.
        if self._has_reserve(agent_id, machine.paths, data):
            self.reserve_used.add(agent_id)
        else:
            self.reserve_used.discard(agent_id)
        return machine

    def _has_reserve(
        self, agent_id: str, paths: MachinePaths, data: Mapping[str, Any]
    ) -> bool:
        root = (data.get("devices") or {}).get(ROOT_DEVICE) or {}
        with_reserve = {
            # An app before TASK-301 wrote no key.
            self._root(paths, reserve=True, agent_id=agent_id)["size"],
            (data.get("config") or {}).get(RESERVE_KEY),
        }
        return root.get("size") is not None and root["size"] in with_reserve

    async def _find(self, agent_id: str) -> tuple[Machine, dict[str, Any]] | None:
        """The machine of ``agent_id`` and its data from Incus."""
        paths = self.paths(agent_id)
        try:
            data = await self._incus.instance(paths.machine)
        except IncusError as err:
            if err.not_found:
                return None
            raise
        config = data.get("config") or {}
        if config.get(MANAGED_KEY) != "true" or config.get(AGENT_KEY) != agent_id:
            msg = f"the instance {paths.machine} is not the machine of {agent_id}"
            raise MachineError(msg)
        self._note_former(agent_id, paths, data)
        self._refuse_foreign(paths, config)
        machine = Machine(
            paths.machine, agent_id, int(config["security.idmap.base"]), paths
        )
        return machine, data

    def _refuse_foreign(self, paths: MachinePaths, config: Mapping[str, Any]) -> None:
        """The app never changes a machine of another install (TASK-292.8)."""
        if foreign(self._config, config):
            raise MachineError(foreign_text(paths.machine))

    async def check_own(self, agent_id: str) -> None:
        """``_refuse_foreign`` for a write that did not read the machine yet. A
        missing machine passes."""
        await self._find(agent_id)

    async def state(self, agent_id: str) -> MachineState:
        """The state of the machine of ``agent_id``."""
        name = machine_name(self._config, agent_id)
        try:
            data = await self._incus.state(name)
        except IncusError as err:
            if err.not_found:
                return "missing"
            raise
        status = str(data.get("status", "")).lower()
        if status == "running":
            return "running"
        if status == "stopped":
            return "stopped"
        return "error"

    async def owner(self, agent_id: str) -> tuple[str, str | None]:
        """The installation ID of the machine, or an empty text, and the time of its
        last start in Incus (``states.start_time``)."""
        data = await self._incus.instance(self.paths(agent_id).machine)
        found = (data.get("config") or {}).get(INSTALLATION_KEY) or ""
        return str(found), start_time(data.get("last_used_at"))

    async def disk_use(self, agent_id: str) -> DiskUse | None:
        """The live disk use of the machine, or ``None`` when the kernel
        shows none (``pool.Pool.use``)."""
        volume = self._config.volume_dir(machine_name(self._config, agent_id))
        return await asyncio.to_thread(self.pool.use, volume)

    async def managed(self) -> dict[str, str]:
        """The machines of this install: agent ID by machine name."""
        return {str(i["name"]): a for a, i in (await self.listing()).items()}

    async def listing(self) -> dict[str, dict[str, Any]]:
        """The machines of this install, as Incus shows them, by agent ID."""
        return {
            m.agent_id: dict(m.item)
            for m in await self.everything()
            if m.named and not m.foreign
        }

    async def everything(self) -> list[Found]:
        """The machines of each install (``all_machines``)."""
        return await all_machines(self._incus, self._config)

    # ------------------------------- machines with no agent (TASK-292.8)

    def _unknown_paths(self, machine: Found) -> MachinePaths:
        return paths_for(self._config, machine.name)

    def writable(self, name: str) -> bool:
        """The client changes only a machine with the name prefix of this
        install (``IncusClient._target``)."""
        return name.startswith(self._config.name_prefix)

    async def stop_unknown(self, machine: Found) -> None:
        """Stop a machine that no agent of the database has. Its disk and its
        versions stay."""
        paths = self._unknown_paths(machine)
        async with self._lock(paths.machine):
            self._refuse_foreign(paths, machine.item.get("config") or {})
            await self._stop_locked(paths, force=False)

    async def unknown_versions(self, name: str) -> list[dict[str, Any]]:
        """The snapshots of the machine ``name``, as Incus lists them."""
        return await self._incus.snapshots(name)

    async def delete_unknown(self, machine: Found) -> None:
        """Delete a machine with its versions. Only a person asks for it, so it
        also takes a machine of another install."""
        paths = self._unknown_paths(machine)
        async with self._lock(paths.machine):
            await self._stop_locked(paths, force=True)
            await self._incus.delete(paths.machine, paths)
            self._remove_channel_dir(paths)
            await asyncio.to_thread(self._remove_meta_dir, paths)
        _LOG.warning("machine %s deleted by a person", paths.machine)

    async def claim(self, agent_id: str, *, adopt: bool = False) -> bool:
        """Write the ID of this install into the machine of an agent of the
        database. A machine from before TASK-292.8 has none. ``adopt``: a person
        gave the machine of another install to this one. Return true when the
        machine changed."""
        paths = self.paths(agent_id)
        async with self._lock(paths.machine):
            if not adopt and await self._find(agent_id) is None:
                return False
            config = (await self._incus.instance(paths.machine)).get("config") or {}
            own = self._config.installation_id
            if config.get(INSTALLATION_KEY, "") == own:
                return False
            await self._incus.patch(
                paths.machine, {"config": {INSTALLATION_KEY: own}}, paths
            )
        _LOG.info("machine %s belongs to this installation now", paths.machine)
        return True

    # ----------------------------------------------------------- writes

    async def provision(self, agent_id: str) -> Machine:
        """Create the machine of ``agent_id`` if it does not exist. It stays
        stopped."""
        paths = self.paths(agent_id)
        async with self._lock(paths.machine):
            existing = await self.get(agent_id)
            if existing is not None:
                return existing
            # Before the create lock: it can download the image again.
            try:
                image = await self.image_of(agent_id)
            except ImageError as err:
                msg = f"{err.code}: {err.message}"
                raise MachineError(msg) from err
            async with self._create_lock:
                base = await self._free_idmap_base()
                self._host_dirs(paths, base)
                body = {
                    "name": paths.machine,
                    "type": "container",
                    "source": {"type": "image", "fingerprint": image.fingerprint},
                    "profiles": [],
                    "config": self._instance_config(agent_id, base, paths),
                    "devices": self._devices(paths, reserve=False, agent_id=agent_id),
                }
                await self._incus.create(body, paths, image.fingerprint, image.seconds)
            _LOG.info("machine %s provisioned for agent %s", paths.machine, agent_id)
            return Machine(paths.machine, agent_id, base, paths)

    @contextlib.asynccontextmanager
    async def _step(self, agent_id: str, change: Change) -> AsyncIterator[None]:
        """A start or a stop of the app. Its record gets the cause of the app
        (``states.caused``)."""
        if self.records is None:
            yield
            return
        with self.records.step(agent_id, change):
            try:
                yield
            except IncusError:
                await self.records.look()
                raise

    async def _look(self, agent_id: str, change: Change) -> None:
        if self.records is not None:
            await self.records.done(agent_id, change)

    async def start(self, agent_id: str) -> StartResult:
        """Start the machine and write its record. See ``_start_machine``. Raise
        ``MaintenanceError`` in the maintenance mode."""
        with self.gate.enter("start"):
            async with self._step(agent_id, "start"):
                result = await self._start_machine(agent_id)
                if result.started:
                    await self._look(agent_id, "start")
        if self.started is not None:
            await self.started(agent_id)
        return result

    async def _start_machine(self, agent_id: str) -> StartResult:
        """Start the machine. With the host switch ``quota_override``, Incus
        starts a machine with a full disk as each other machine. Without it,
        Incus can refuse the start: the root disk then gets the reserve, and
        the start runs once more. That fails when root in the machine filled
        the reserve too, or when less than 16 KiB are free
        (``start_disk_full``).

        A start that fails for another reason runs once more when Incus is
        idle: after a stop that cut an SFTP session, Incus still holds the
        machine and the first start fails (seen on the VM). When it fails again,
        it runs without the devices below ``/hagent``: root in the machine can put
        a file there that the mount cannot use."""
        paths = self.paths(agent_id)
        async with self._lock(paths.machine):
            data = await self._checked_instance(agent_id, paths)
            await asyncio.to_thread(self._host_dirs, paths, _idmap_base(data))
            # No start without the filter: an Incus error here ends the start.
            # Incus loads the filter only at a start, so a machine that runs
            # without it restarts.
            if await self._add_filter(paths, data) and await self._runs(paths.machine):
                await self._restart_for_filter(agent_id, paths)
            await self._prepare_channel_and_ports(agent_id, paths, data)
            if self.starting is not None and await self._is_off(paths.machine):
                await self.starting(agent_id)
            self.start_disk_full.discard(agent_id)
            try:
                return await self._start(agent_id, paths)
            except IncusError as err:
                if err.disk_full:
                    self.start_disk_full.add(agent_id)
                # After a timeout, Incus goes on with the start. The devices
                # below ``/hagent`` never cause a full disk.
                timeout = err.status == HTTPStatus.GATEWAY_TIMEOUT
                if err.not_found or err.disk_full or timeout:
                    raise
                _LOG.warning(
                    "machine %s did not start: %s; trying again", paths.machine, err
                )
                try:
                    return await self._start_when_idle(agent_id, paths)
                except IncusError as again:
                    if again.disk_full:
                        self.start_disk_full.add(agent_id)
                        raise
                    if again.status == HTTPStatus.GATEWAY_TIMEOUT:
                        raise
                    if again.busy:
                        raise err from again
                result = await self._start_without_metadata(agent_id, paths, err)
                if result is None:
                    raise
                return result

    async def _checked_instance(
        self, agent_id: str, paths: MachinePaths
    ) -> dict[str, Any]:
        """Refuse only the old mounts. A hand edit must not cut the channel."""
        data = await self._incus.instance(paths.machine)
        if mount := old_mount(data):
            msg = f"cannot start {paths.machine} with the old machine layout ({mount})"
            raise MachineError(msg)
        self._note_former(agent_id, paths, data)
        if paths.machine not in self._layout_warned:
            difference = self._layout_difference(agent_id, paths, data)
            if difference:
                _LOG.warning(
                    "machine %s has a different configuration (%s), continuing",
                    paths.machine,
                    difference,
                )
                self._layout_warned.add(paths.machine)
        return data

    def _note_former(
        self, agent_id: str, paths: MachinePaths, data: Mapping[str, Any]
    ) -> None:
        """Note a machine that runs with a mount of an app before TASK-259. A
        machine that is off gets the present mounts at its start."""
        former = bool((data.get("config") or {}).get("raw.lxc")) or any(
            is_former_device(name, device, paths)
            for name, device in (data.get("devices") or {}).items()
        )
        if former and data.get("status") in {"Running", "Frozen"}:
            self.restart_needed.add(agent_id)
        else:
            self.restart_needed.discard(agent_id)

    def _layout_difference(
        self, agent_id: str, paths: MachinePaths, data: Mapping[str, Any]
    ) -> str | None:
        """Report the first difference without logging any config values."""
        devices = data["devices"]
        # Incus adds runtime keys and properties of the image.
        config = {
            k: v
            for k, v in data["config"].items()
            if not k.startswith(("volatile.", "image."))
        }
        try:
            check_devices(
                {k: v for k, v in devices.items() if k not in RETIRED_DEVICES}, paths
            )
            check_config(config, paths, self._config)
        except ForbiddenConfigError as err:
            return str(err)
        reserve = agent_id in self.reserve_used
        expected = self._devices(paths, reserve=reserve, agent_id=agent_id)
        for name, device in expected.items():
            if devices.get(name) != device:
                return name
        base = int(config.get("security.idmap.base", "0"))
        for key, value in self._instance_config(agent_id, base, paths).items():
            # Incus drops a key with an empty value.
            if config.get(key, "") != value:
                return key
        return None

    async def _add_filter(self, paths: MachinePaths, data: Mapping[str, Any]) -> bool:
        """Give the machine the seccomp filter when it lacks it (TASK-210.43):
        an earlier app version made it. The filter refuses the btrfs ioctls
        that make a subvolume, because the data of a new subvolume does not
        count against the disk limit. Incus loads the filter at the start.
        Return true when the key changed."""
        if data["config"].get("raw.seccomp") == RAW_SECCOMP:
            return False
        _LOG.warning("machine %s gets the seccomp filter", paths.machine)
        await self._incus.patch(
            paths.machine, {"config": {"raw.seccomp": RAW_SECCOMP}}, paths
        )
        return True

    async def _restart_for_filter(self, agent_id: str, paths: MachinePaths) -> None:
        """Stop the machine that runs without the filter. The caller holds the
        lock and starts it again. The stop gets a state record with its cause,
        so the operator sees why the machine restarted."""
        _LOG.warning(
            "machine %s runs without the seccomp filter; restarting it",
            paths.machine,
        )
        self._egress_checked.discard(paths.machine)
        with caused("app", FILTER_RESTART):
            async with self._step(agent_id, "stop"):
                with self.stopping(agent_id):
                    await self._stop_locked(paths, force=False)
                if self.stopped is not None:
                    self.stopped(agent_id)
                await self._look(agent_id, "stop")

    async def _start_when_idle(self, agent_id: str, paths: MachinePaths) -> StartResult:
        """Start again after a failed start. Incus first cleans up for about
        1 s, and its answers in that time are not reliable."""
        await asyncio.sleep(2 * BUSY_WAIT_SECONDS)
        return await _when_idle(lambda: self._start(agent_id, paths))

    async def _runs(self, name: str) -> bool:
        try:
            state = await self._incus.state(name)
        except IncusError:
            return False
        return state.get("status") in {"Running", "Frozen"}

    async def _is_off(self, name: str) -> bool:
        """True only when Incus says so: not after an error."""
        try:
            state = await self._incus.state(name)
        except IncusError:
            return False
        return state.get("status") not in {"Running", "Frozen"}

    async def _start(self, agent_id: str, paths: MachinePaths) -> StartResult:
        try:
            await self._incus.set_state(paths.machine, "start", paths)
        except IncusError as err:
            if _already(err, "running"):
                if await self._runs(paths.machine):
                    return StartResult(started=False)
                # Directly after a failed start, Incus says this about a machine
                # that is off.
                raise IncusError(
                    HTTPStatus.CONFLICT,
                    "Instance is busy: Incus says that it runs, but it has no state",
                ) from err
            if not err.disk_full:
                raise
            _LOG.warning(
                "machine %s has a full disk; adding the reserve of %d MiB",
                paths.machine,
                self._config.disk_reserve_mib,
            )
            await _when_idle(lambda: self._grow(paths, agent_id))
            self.reserve_used.add(agent_id)
            await self._incus.set_state(paths.machine, "start", paths)
            return StartResult(grew=True)
        return StartResult()

    async def _start_without_metadata(
        self, agent_id: str, paths: MachinePaths, first: IncusError
    ) -> StartResult | None:
        """Start again after the error ``first``, each time without one more of
        the ``folder_devices``. After a start that works, Incus adds each of them
        to the running machine again. It replaces a file in the place of a folder.
        Only a device that Incus refuses stays away, for example when ``/hagent`` is
        a file. The next ``mount_metadata`` tries it again. ``None`` when the last
        start fails too: then the devices come back at once, so that no version
        lacks them.

        Incus is busy with its own clean-up after a failed start, so each
        write waits for it."""
        devices = folder_devices(paths)
        removed: list[str] = []
        error: IncusError = first
        try:
            for name in devices:
                if not await _when_idle(
                    functools.partial(
                        self._incus.remove_device, paths.machine, name, paths
                    )
                ):
                    continue
                removed.append(name)
                self._meta_checked.discard(paths.machine)
                try:
                    result = await _when_idle(lambda: self._start(agent_id, paths))
                except IncusError as err:
                    error = err
                    continue
                missing = await self._add_folders(paths, removed)
                if not missing:
                    _LOG.warning(
                        "machine %s started only without %s, and Incus then added"
                        " them again; the start with them failed: %s",
                        paths.machine,
                        " and ".join(devices[n]["path"] for n in removed),
                        first,
                    )
                    return result
                _LOG.error(
                    "machine %s started without %s, because the start with it"
                    " failed: %s. Make sure that /hagent and the folders ipc, bin"
                    " and run in it are directories or do not exist, then restart"
                    " the app",
                    paths.machine,
                    " and ".join(devices[n]["path"] for n in missing),
                    first,
                )
                return result
        except IncusError as err:
            error = err
        _LOG.warning(
            "machine %s does not start without the folders below /hagent either: %s",
            paths.machine,
            error,
        )
        if removed:
            back = {name: devices[name] for name in removed}
            try:
                await _when_idle(
                    lambda: self._incus.patch(paths.machine, {"devices": back}, paths)
                )
            except IncusError as again:
                _LOG.warning(
                    "cannot add the folders below /hagent to machine %s again: %s",
                    paths.machine,
                    again,
                )
        return None

    async def stop(self, agent_id: str, *, force: bool = False) -> None:
        """Stop the machine and write its record. See ``_stop_machine``."""
        if not force:
            await self._settle_kills(agent_id)
        async with self._step(agent_id, "stop"):
            await self._stop_machine(agent_id, force=force)
            if self.stopped is not None:
                self.stopped(agent_id)
            await self._look(agent_id, "stop")

    async def _settle_kills(self, agent_id: str) -> None:
        """The host counts the memory kills of this run before it ends (TASK-301):
        the count of Incus is some seconds old, and the next start sets it to 0. The
        machine tells only if there is a kill to wait for. A fault stops nothing: the
        next run then asks the journal (``Resources``)."""
        records = self.records
        if records is None or records.watch is None:
            return
        try:
            async with asyncio.timeout(KILLS_SECONDS):
                kills = await self._kills_inside(agent_id)
            if kills is not None:
                await records.settle(agent_id, kills)
        except Exception as err:
            _LOG.warning("cannot count the memory kills of %s: %r", agent_id, err)

    async def _kills_inside(self, agent_id: str) -> int | None:
        """The memory kills that the kernel shows inside the machine, or ``None``."""
        paths = self.paths(agent_id)
        if await self._stopped(paths.machine):
            return None
        async with self._incus.files(paths.machine, paths) as sftp:
            handle, _ = await sftp.open(KILLS_FILE)
            data = await sftp.read(handle, 0, 4096)
        found = re.search(rb"^oom_kill ([0-9]{1,9})$", data, re.MULTILINE)
        return None if found is None else int(found[1])

    async def _stop_machine(self, agent_id: str, *, force: bool) -> None:
        """Stop the machine. A missing or stopped machine is no error.

        Incus can report an error for a stop that worked: the stop of a
        machine with a full btrfs disk fails to clear the ownership of its
        volume. So an error counts only when the machine still runs."""
        paths = self.paths(agent_id)
        self._egress_checked.discard(paths.machine)
        async with self._lock(paths.machine):
            await self.check_own(agent_id)
            with self.stopping(agent_id):
                await self._stop_locked(paths, force=force)
                self._layout_warned.discard(paths.machine)

    async def _stop_locked(self, paths: MachinePaths, *, force: bool) -> None:
        """The stop of ``_stop_machine``. The caller holds the lock."""
        for hard in (force, True):
            try:
                await self._incus.set_state(paths.machine, "stop", paths, force=hard)
            except IncusError as err:
                if err.not_found or await self._stopped(paths.machine):
                    if not _already(err, "stopped"):
                        _LOG.warning(
                            "machine %s stopped with an error: %s",
                            paths.machine,
                            err,
                        )
                    return
                if hard:
                    raise
                _LOG.warning("machine %s did not stop: %s", paths.machine, err)
            else:
                return

    async def remove(self, agent_id: str) -> bool:
        """Remove the machine and its host endpoint directory. False when
        no machine existed."""
        paths = self.paths(agent_id)
        self._meta_checked.discard(paths.machine)
        self._egress_checked.discard(paths.machine)
        self._layout_warned.discard(paths.machine)
        async with self._lock(paths.machine):
            found = await self.get(agent_id)
        if found is None:
            self._remove_channel_dir(paths)
            await asyncio.to_thread(self._remove_meta_dir, paths)
            return False
        await self.stop(agent_id, force=True)
        async with self._lock(paths.machine):
            await self._incus.delete(paths.machine, paths)
        self._remove_channel_dir(paths)
        await asyncio.to_thread(self._remove_meta_dir, paths)
        self.reserve_used.discard(agent_id)
        self.start_disk_full.discard(agent_id)
        self.restart_needed.discard(agent_id)
        _LOG.info("machine %s removed", paths.machine)
        return True

    # ---------------------------------------------------------- helpers

    async def _stopped(self, name: str) -> bool:
        try:
            data = await self._incus.state(name)
        except IncusError as err:
            return err.not_found
        return str(data.get("status", "")).lower() == "stopped"

    def _instance_config(
        self, agent_id: str, base: int, paths: MachinePaths
    ) -> dict[str, str]:
        config = self._config
        limits = self.limits_of(agent_id)
        return {
            **_limit_config(asdict(limits)),
            "security.idmap.isolated": "true",
            "security.idmap.base": str(base),
            "raw.lxc": "",
            "raw.seccomp": RAW_SECCOMP,
            "boot.autostart": "false",
            "security.guestapi": "false",
            **({NESTING_KEY: "true"} if config.nesting else {}),
            MANAGED_KEY: "true",
            AGENT_KEY: agent_id,
            INSTALLATION_KEY: config.installation_id,
            LIMITS_KEY: limits.mark(),
        }

    def _devices(
        self, paths: MachinePaths, *, reserve: bool, agent_id: str | None = None
    ) -> dict[str, dict[str, str]]:
        """The devices of a machine. With no ``agent_id``, the root takes the
        disk limit of the settings."""
        return {
            ROOT_DEVICE: self._root(paths, reserve=reserve, agent_id=agent_id),
            **folder_devices(paths),
            CHANNEL_DEVICE: {
                "type": "proxy",
                "bind": "instance",
                "listen": CHANNEL_TCP,
                "connect": f"unix:{paths.channel_socket}",
            },
            EGRESS_DEVICE: egress_device(paths),
        }

    def prepare_metadata(self, agent_id: str) -> Path:
        """Make the host source of ``/hagent/run`` and return it. It can
        exist before the machine."""
        return self._meta_dir(self.paths(agent_id))

    async def mount_metadata(self, agent_id: str) -> bool:
        """Give the machine the devices below ``/hagent`` when it lacks them:
        after a start without them. Incus adds them to a machine that runs.
        Return true when one was added.

        A machine that still has a ``raw.lxc`` text has a bind of an earlier app
        at ``/hagent/ipc``. Its next start replaces the bind.

        Incus gets one check for each app run and one after each restore
        and after each start without the devices, not one for each
        invocation. An Incus error ends the check too: root in the machine
        can cause it, and it must not return at each invocation. A device of an
        app before TASK-259 is different: the app tries again until Incus
        replaced it."""
        paths = self.paths(agent_id)
        if paths.machine in self._meta_checked:
            return False
        async with self._lock(paths.machine):
            data = await self._checked_instance(agent_id, paths)
            wanted = folder_devices(paths)
            if data["config"].get("raw.lxc"):
                del wanted[IPC_DEVICE]
            missing = [k for k, v in wanted.items() if data["devices"].get(k) != v]
            if missing:
                await asyncio.to_thread(self._host_dirs, paths, _idmap_base(data))
            faults = await self._add_folders(paths, missing)
            if not any(
                is_former_device(name, data["devices"].get(name, {}), paths)
                for name in faults
            ):
                self._meta_checked.add(paths.machine)
        if faults:
            raise next(iter(faults.values()))
        return bool(missing)

    async def _add_folders(
        self, paths: MachinePaths, names: Iterable[str]
    ) -> dict[str, IncusError]:
        """Add devices below ``/hagent``. Each one has its own request, so a file
        in the place of one folder does not stop the others. Return the errors by
        device name."""
        devices = folder_devices(paths)
        faults: dict[str, IncusError] = {}
        for name in names:
            try:
                await self._incus.patch(
                    paths.machine, {"devices": {name: devices[name]}}, paths
                )
            except IncusError as err:
                faults[name] = err
        return faults

    async def add_egress(self, agent_id: str) -> bool:
        """Give the machine the device of the egress proxy when it has none: an
        earlier app version made it. Incus adds it to a machine that runs.
        Return true when it was added.

        Incus gets one check for each start of the machine by the app, not one
        for each invocation. A program in the machine that listens on port 3128
        ends the check too: the next stop starts a new one, and a machine that
        is off has no such program. After another error, the next call tries
        again."""
        paths = self.paths(agent_id)
        if paths.machine in self._egress_checked:
            return False
        device = egress_device(paths)
        async with self._lock(paths.machine):
            data = await self._incus.instance(paths.machine)
            missing = (data.get("devices") or {}).get(EGRESS_DEVICE) != device
            if missing:
                try:
                    await self._incus.patch(
                        paths.machine, {"devices": {EGRESS_DEVICE: device}}, paths
                    )
                except IncusError as err:
                    if err.port_used:
                        self._egress_checked.add(paths.machine)
                    raise
            self._egress_checked.add(paths.machine)
        return missing

    async def forward_port(self, agent_id: str, key: str, port: int) -> str:
        """Add or replace the proxy device of the port with ``key``
        (design-machine section 7.3). Return the host socket path that the
        app connects to. The allowlist checks the device first."""
        paths = self.paths(agent_id)
        device = _port_device(paths, key, port)
        async with self._lock(paths.machine):
            await self._incus.patch(
                paths.machine, {"devices": {port_device(key): device}}, paths
            )
        return device["listen"].removeprefix("unix:")

    async def unforward_port(self, agent_id: str, key: str) -> bool:
        """Remove the proxy device of the port with ``key``. False when it was
        not there."""
        paths = self.paths(agent_id)
        async with self._lock(paths.machine):
            return await self._incus.remove_device(
                paths.machine, port_device(key), paths
            )

    async def forward_missing(
        self, agent_id: str, ports: Iterable[tuple[str, int]]
    ) -> list[str]:
        """Forward each port of ``ports`` (key, port) that the machine does not
        forward now: a restore brings back the devices of the version. A port
        that is there keeps its connections. Remove each port device that no
        declaration has: a restore can bring back a device of a port that the
        agent deleted later. Skip a stored port that the allowlist refuses. Return
        the keys that changed."""
        wanted = dict(ports)
        paths = self.paths(agent_id)
        devices = (await self._incus.instance(paths.machine)).get("devices") or {}
        missing = [
            (key, port)
            for key, port in wanted.items()
            if devices.get(port_device(key)) != _port_device(paths, key, port)
        ]
        stale = [
            name.removeprefix(PORT_DEVICE_PREFIX)
            for name in devices
            if is_port_device(name)
            and name.removeprefix(PORT_DEVICE_PREFIX) not in wanted
        ]
        changed = []
        for key, port in missing:
            try:
                await self.forward_port(agent_id, key, port)
            except ForbiddenConfigError as err:
                # An earlier version stored it. The other ports still come back.
                _LOG.warning(
                    "cannot forward the port %r of agent %s: %s", key, agent_id, err
                )
            else:
                changed.append(key)
        for key in stale:
            await self.unforward_port(agent_id, key)
        return changed + stale

    async def _prepare_channel_and_ports(
        self, agent_id: str, paths: MachinePaths, data: Mapping[str, Any]
    ) -> None:
        """Replace the ``raw.lxc`` bind of an app before TASK-259 with the device
        of ``/hagent/ipc``, and give each other folder device its present form.
        One request does both, so the machine never has two mounts there.
        A port removal sends the whole instance, including ``raw.lxc``.
        If the mounts need repair, both writes wait for a stopped machine."""
        raw = data["config"].get("raw.lxc", "")
        wanted = {
            name: device
            for name, device in folder_devices(paths).items()
            # A missing device can be one that blocks the start.
            # ``mount_metadata`` adds it.
            if (name in data["devices"] and data["devices"][name] != device)
            or (name == IPC_DEVICE and raw)
        }
        if raw or wanted:
            if not await self._stopped(paths.machine):
                return
            await self._incus.patch(
                paths.machine, {"config": {"raw.lxc": ""}, "devices": wanted}, paths
            )
            self.restart_needed.discard(agent_id)
            _LOG.warning("machine %s got the present /hagent mounts", paths.machine)
        for device in RETIRED_DEVICES:
            if device in data["devices"] and await self._incus.remove_device(
                paths.machine, device, paths
            ):
                _LOG.info(
                    "removed retired port %s from machine %s", device, paths.machine
                )

    # ------------------------------------------------ versions (210.7)

    async def snapshots(self, agent_id: str) -> list[dict[str, Any]]:
        """The Incus snapshots of the machine, oldest first."""
        return await self._incus.snapshots(self.paths(agent_id).machine)

    async def snapshot(self, agent_id: str, snapshot: str) -> bool:
        """Take the snapshot ``snapshot``. When Incus cannot write its
        ``backup.yaml`` to a full root disk (see ``start``), the disk gets
        the reserve, and the snapshot runs once more. Return true when the
        disk grew."""
        paths = self.paths(agent_id)
        async with self._lock(paths.machine):
            await self.check_own(agent_id)
            try:
                await self._incus.snapshot_create(paths.machine, snapshot, paths)
            except IncusError as err:
                if not err.disk_full:
                    raise
                _LOG.warning(
                    "machine %s has a full disk; adding the reserve for a version",
                    paths.machine,
                )
                await self._grow(paths, agent_id)
                self.reserve_used.add(agent_id)
                await self._incus.snapshot_create(paths.machine, snapshot, paths)
                return True
        return False

    async def delete_snapshot(self, agent_id: str, snapshot: str) -> None:
        """Remove a snapshot. Take ``/mnt/broken`` away first when it shows
        this snapshot: a device with a missing source stops the next start."""
        paths = self.paths(agent_id)
        async with self._lock(paths.machine):
            await self.check_own(agent_id)
            if await self._mounted(paths) == snapshot:
                await self._incus.remove_device(paths.machine, BROKEN_DEVICE, paths)
            try:
                await self._incus.snapshot_delete(paths.machine, snapshot, paths)
            except IncusError as err:
                if not err.not_found:
                    raise

    async def restore(self, agent_id: str, snapshot: str) -> None:
        """Restore ``snapshot`` into the stopped machine (the Incus restore
        only). Then call ``reset_after_restore``."""
        paths = self.paths(agent_id)
        async with self._lock(paths.machine):
            await self._restore(paths, snapshot)

    async def reset_after_restore(
        self, agent_id: str, before: str | None = None
    ) -> None:
        """Set the values of the outer shell again after a restore. The
        restore brings back the config and devices of the snapshot. Reset
        the mounts, remove retired ports and drop the broken
        version mount because its source can be gone.

        The limits are no part of a version: a person can have set them in Incus
        (TASK-301). ``before`` is the snapshot from directly before the restore, and
        the machine gets its limits back. Without it, the limits stay."""
        paths = self.paths(agent_id)
        async with self._lock(paths.machine):
            data = await self._incus.instance(paths.machine)
            base = int((data.get("config") or {})["security.idmap.base"])
            devices = data.get("devices") or {}
            if mount := old_mount(data):
                msg = f"cannot reset the old machine layout ({mount})"
                raise ForbiddenConfigError(msg)
            await asyncio.to_thread(self._host_dirs, paths, base)
            source = data
            if before is not None:
                found = await self._incus.snapshots(paths.machine)
                source = next((s for s in found if s.get("name") == before), data)
            old = source.get("config") or {}
            config = self._instance_config(agent_id, base, paths)
            kept = kept_config(old)
            config |= kept
            if old.get(LIMITS_KEY):
                config[LIMITS_KEY] = old[LIMITS_KEY]
            new_devices = self._devices(paths, reserve=False, agent_id=agent_id)
            size, reserve = await self._size_after_restore(
                agent_id, paths, data, source
            )
            if size is not None:
                new_devices[ROOT_DEVICE]["size"] = f"{size}B"
            await self._incus.patch(
                paths.machine,
                {"config": config, "devices": new_devices},
                paths,
                kept=kept,
            )
            for name in RETIRED_DEVICES:
                if name in devices:
                    await self._incus.remove_device(paths.machine, name, paths)
            await self._incus.remove_device(paths.machine, BROKEN_DEVICE, paths)
        if reserve:
            self.reserve_used.add(agent_id)
        else:
            self.reserve_used.discard(agent_id)

    async def _size_after_restore(
        self,
        agent_id: str,
        paths: MachinePaths,
        data: Mapping[str, Any],
        source: Mapping[str, Any],
    ) -> tuple[int | None, bool]:
        """The size of the root disk after a restore, and whether it has the reserve:
        the size of ``source`` without the reserve. The restored disk ``data`` keeps
        its larger size when its files do not fit, or when the kernel shows no use."""

        def root_size(item: Mapping[str, Any]) -> int | None:
            root = (item.get("devices") or {}).get(ROOT_DEVICE) or {}
            return size_bytes(root.get("size"))

        size, live = root_size(source), root_size(data)
        if size is None:
            return live, False
        if self._has_reserve(agent_id, paths, source):
            size -= self._config.disk_reserve_mib * 2**20
        if live is None or size >= live:
            return size, False
        use = await self.disk_use(agent_id)
        if use is not None and use.used <= SHRINK_SHARE * size:
            return size, False
        _LOG.warning(
            "the disk of machine %s keeps %d bytes and does not go back to %d: %s",
            paths.machine,
            live,
            size,
            "its use is not known" if use is None else f"it uses {use.used} bytes",
        )
        return live, self._has_reserve(agent_id, paths, data)

    async def _restore(self, paths: MachinePaths, snapshot: str) -> None:
        # The restore brings back the devices of the version.
        self._meta_checked.discard(paths.machine)
        self._egress_checked.discard(paths.machine)
        self._layout_warned.discard(paths.machine)
        for attempt in range(1, RESTORE_TRIES + 1):
            try:
                await self._incus.snapshot_restore(paths.machine, snapshot, paths)
            except IncusError as err:
                if "in use" not in err.message.lower() or attempt == RESTORE_TRIES:
                    raise
                _LOG.warning(
                    "Incus refused the restore of %s (%s); try %d of %d",
                    paths.machine,
                    err.message,
                    attempt + 1,
                    RESTORE_TRIES,
                )
                await asyncio.sleep(RESTORE_WAIT_SECONDS)
            else:
                return

    async def mount_broken(self, agent_id: str, snapshot: str) -> None:
        """Show the version ``snapshot`` read-only at ``/mnt/broken``. A
        restart keeps the device."""
        paths = self.paths(agent_id)
        async with self._lock(paths.machine):
            await self._incus.patch(
                paths.machine,
                {"devices": {BROKEN_DEVICE: broken_device(paths, snapshot)}},
                paths,
            )

    async def unmount_broken(self, agent_id: str) -> bool:
        """Take ``/mnt/broken`` away. False when it was not there."""
        paths = self.paths(agent_id)
        async with self._lock(paths.machine):
            await self.check_own(agent_id)
            return await self._incus.remove_device(paths.machine, BROKEN_DEVICE, paths)

    async def mounted(self, agent_id: str) -> str | None:
        """The version at ``/mnt/broken``, or ``None``."""
        return await self._mounted(self.paths(agent_id))

    async def _mounted(self, paths: MachinePaths) -> str | None:
        data = await self._incus.instance(paths.machine)
        device = (data.get("devices") or {}).get(BROKEN_DEVICE)
        return broken_snapshot(device) if isinstance(device, Mapping) else None

    def port_path(self, agent_id: str, key: str) -> str:
        """The host socket of the port with ``key``."""
        return f"{self.paths(agent_id).channel_dir}/{port_socket(key)}"

    def _root(
        self, paths: MachinePaths, *, reserve: bool, agent_id: str | None
    ) -> dict[str, str]:
        # Set the size, never add to it: a second recovery gives the same
        # size as the first.
        disk = None if agent_id is None else self.limits_of(agent_id).disk_gib
        image = None if agent_id is None else self.image_mib_of(agent_id)
        size = self._config.root_size_bytes(
            reserve=reserve, disk_gib=disk, image_mib=image
        )
        return {"type": "disk", "path": "/", "pool": paths.pool, "size": f"{size}B"}

    async def _grow(self, paths: MachinePaths, agent_id: str) -> None:
        """Add the reserve to the disk that the machine has now: a person can have
        set another size with Incus (TASK-301). The disk gets it one time."""
        data = await self._incus.instance(paths.machine)
        now = (data.get("devices") or {}).get(ROOT_DEVICE) or {}
        root = self._root(paths, reserve=True, agent_id=agent_id)
        size = size_bytes(now.get("size"))
        if size is not None:
            if not self._has_reserve(agent_id, paths, data):
                size += self._config.disk_reserve_mib * 2**20
            root["size"] = f"{size}B"
        await self._incus.patch(
            paths.machine,
            {
                "config": {RESERVE_KEY: root["size"]},
                "devices": {ROOT_DEVICE: _resized(paths, now, root)},
            },
            paths,
        )

    async def apply_limits(self, agent_id: str) -> bool:
        """Set the memory, the CPU time, the processes and the root disk of the
        machine to the limits of the agent (TASK-210.30). Incus applies them to a
        machine that runs. The reserve of a full disk stays. Return true when the
        machine changed.

        The machine keeps the limits that the app wanted last
        (``user.hagent.limits``). The app writes only a limit whose wanted value
        is another one since then (TASK-301): a person can change a limit with
        Incus, and it stays. A write that failed did not change the key, so the
        next call writes again (TASK-292.22). A machine with no such key is from an
        older app: it keeps each limit that Incus has."""
        paths = self.paths(agent_id)
        limits = self.limits_of(agent_id)
        async with self._lock(paths.machine):
            data = await self._incus.instance(paths.machine)
            config = data.get("config") or {}
            if config.get(LIMITS_KEY) == limits.mark():
                return False
            values = self._values_to_write(limits, config, data)
            applied = limits.applied(config.get(LIMITS_KEY))
            if values and applied and config[LIMITS_KEY] != applied.mark():
                # The decision of the two marks ended. Say so also when the write of
                # ``values`` fails: later, the two marks could mean the other end.
                settled = {"config": {LIMITS_KEY: applied.mark()}}
                await self._incus.patch(paths.machine, settled, paths)
            body = self._limits_body(agent_id, paths, data, values)
            body["config"][LIMITS_KEY] = limits.mark()
            await self._incus.patch(paths.machine, body, paths)
        _LOG.info("machine %s has new limits: %s", paths.machine, values)
        return True

    async def set_limits(
        self,
        agent_id: str,
        expected: Mapping[str, float],
        values: Mapping[str, float],
        wanted: tuple[Limits, Limits],
    ) -> None:
        """Set the limits ``values`` of a decision, which the caller saves after this.
        ``expected`` holds the live values that the decision starts from. Raise
        ``MachineError`` when Incus has another one, and change nothing.

        ``wanted`` are the wanted limits before and after the decision. The machine
        keeps two marks: the one that it has, and the same one with the fields of the
        decision. So the live values stay when the app stops before the save, and also
        after it. A field that the decision does not touch keeps its mark: ``repair``
        still writes an earlier change that failed."""
        async with self._lock(self.paths(agent_id).machine):
            machine = await self.get(agent_id)
            if machine is None:
                msg = "the agent has no machine"
                raise MachineError(msg)
            data = await self._incus.instance(machine.name)
            now = in_incus(data, self.image_bytes(agent_id))
            if any(now[name] != old for name, old in expected.items()):
                msg = "a person changed a limit of the machine just now"
                raise MachineError(msg)
            before, after = wanted
            old = before.applied((data.get("config") or {}).get(LIMITS_KEY)) or before
            touched = before.changed(after) | values.keys()
            new = replace(old, **{name: getattr(after, name) for name in touched})
            body = self._limits_body(agent_id, machine.paths, data, values)
            body["config"][LIMITS_KEY] = "; ".join(
                dict.fromkeys((old.mark(), new.mark()))
            )
            await self._incus.patch(machine.name, body, machine.paths)
        _LOG.info("a person gave machine %s the limits %s", machine.name, values)

    @staticmethod
    def _values_to_write(
        limits: Limits, config: Mapping[str, Any], data: Mapping[str, Any]
    ) -> dict[str, float]:
        """The limits that the app must write."""
        applied = limits.applied(config.get(LIMITS_KEY))
        if applied is None:
            now = in_incus(data, 0)
            fields = {name for name in FIELDS if now[name] is None}
        else:
            fields = applied.changed(limits)
        return {name: getattr(limits, name) for name in FIELDS if name in fields}

    def _limits_body(
        self,
        agent_id: str,
        paths: MachinePaths,
        data: Mapping[str, Any],
        values: Mapping[str, float],
    ) -> dict[str, Any]:
        """The patch that sets ``values``. It names no other limit."""
        body: dict[str, Any] = {"config": _limit_config(values)}
        if (disk := values.get("disk_gib")) is not None:
            size = round(disk * 2**30) + self.image_bytes(agent_id)
            root = {"type": "disk", "path": "/", "pool": paths.pool, "size": f"{size}B"}
            now = (data.get("devices") or {}).get(ROOT_DEVICE) or {}
            if agent_id in self.reserve_used:
                body["config"][RESERVE_KEY] = root["size"]
            if size_bytes(now.get("size")) != size:
                body["devices"] = {ROOT_DEVICE: _resized(paths, now, root)}
        return body

    def image_bytes(self, agent_id: str) -> int:
        """The part of the root disk that is no disk of the agent: its image, and
        the reserve of a full disk."""
        size = self._config.root_size_bytes(
            reserve=agent_id in self.reserve_used,
            disk_gib=1,
            image_mib=self.image_mib_of(agent_id),
        )
        return size - 2**30

    async def limits_now(self, agent_id: str) -> dict[str, float | None]:
        """The limits in the Incus config of the machine, for ``GET /self``
        (TASK-292.22). While Incus does not answer, the app does not know them:
        each one is ``None``."""
        paths = self.paths(agent_id)
        try:
            data = await self._incus.instance(paths.machine)
        except (OSError, aiohttp.ClientError, IncusError, TimeoutError) as err:
            _LOG.warning("cannot read the limits of %s: %s", paths.machine, err)
            return in_incus({}, 0)
        return in_incus(data, self.image_bytes(agent_id))

    async def _free_idmap_base(self) -> int:
        """The lowest free pinned idmap base. Each isolated instance of the
        server counts, also in other projects (``used_idmap_ranges``)."""
        used = used_idmap_ranges(await self._incus.instances())
        first = self._config.idmap_base_first
        for slot in range(self._config.idmap_slots):
            base = first + slot * IDMAP_SIZE
            if not any(_overlap(base, IDMAP_SIZE, r) for r in used):
                return base
        msg = "no free idmap range for a new machine"
        raise MachineError(msg)

    def _host_dirs(self, paths: MachinePaths, base: int) -> None:
        """Make the two host folders of a machine. Incus refuses a disk device
        with no source, and such a device stops the start. ``base`` is the host ID
        of root in the machine."""
        self._channel_dir(paths, base)
        self._meta_dir(paths)

    def prepare_channel(self, machine: Machine) -> None:
        """Make sure that the host endpoint directory of ``machine`` exists
        with its owner and mode. A start of the app calls it for each
        machine before it opens the channel."""
        self._channel_dir(machine.paths, machine.idmap_base)

    def _channel_dir(self, paths: MachinePaths, base: int) -> None:
        """Make the host endpoint directory. Never replace it: the mount keeps
        the inode of the directory.

        Only host root and the machine may reach the socket. A host user
        who reaches it counts as the agent of that machine (review S4).

        - ``channels/``: mode 0711, host root. Each user may pass, none may
          list it.
        - ``channels/<machine>/``: mode 0710, host root, and the group of root in
          the machine (TASK-259). So root in the machine passes to the sockets, and
          only host root writes there. No other user of the host passes.
        - The mode and the owner of each socket are the second rule
          (``sockets.py``).

        The app sets the owner and the mode each time, and removes what is no socket
        of the app or of Incus.

        ``mkdir`` applies the umask and does not change an existing
        directory, so the mode is set after it."""
        channels = self._config.channels_dir
        channels.mkdir(mode=0o711, parents=True, exist_ok=True)
        os.chmod(channels, 0o711)  # noqa: PTH101, S103 - traverse only
        os.makedirs(paths.channel_dir, mode=0o710, exist_ok=True)  # noqa: PTH103
        # The owner comes first, then the mode and the entries.
        try:
            os.chown(paths.channel_dir, os.geteuid(), base)
        except PermissionError as err:
            # Only an app that is not root, for example in a test.
            os.chown(paths.channel_dir, os.geteuid(), os.getegid())
            _LOG.warning("cannot give the group %d %s: %s", base, paths.machine, err)
        os.chmod(paths.channel_dir, 0o710)  # noqa: PTH101, S103 - traverse only
        _remove_strangers(Path(paths.channel_dir))

    def _meta_dir(self, paths: MachinePaths) -> Path:
        """Make the host source of ``/hagent/run`` with its env file. Never
        replace the directory: the mount keeps its inode.

        ``run/`` has mode 0711, so no host user can list the agents. The
        directory of the machine has mode 0755: each user of the machine
        reads it. It holds no secret.

        The env file comes from here and not from the metadata refresh, so a
        failed refresh never starts a machine without it."""
        metas = self._config.metas_dir
        metas.mkdir(mode=0o711, parents=True, exist_ok=True)
        os.chmod(metas, 0o711)  # noqa: PTH101, S103 - traverse only
        folder = Path(paths.meta_dir)
        folder.mkdir(mode=0o755, exist_ok=True)
        os.chmod(folder, 0o755)  # noqa: PTH101, S103 - the machine reads it
        write_env(folder)
        return folder

    def _remove_meta_dir(self, paths: MachinePaths) -> None:
        """Remove the host source of ``/hagent/run``, also the one of an app before
        TASK-259, and only a directory of a machine of this install directly below
        ``run/`` or ``meta/``."""
        for folder, parent in (
            (Path(paths.meta_dir), self._config.metas_dir),
            (Path(paths.former_meta_dir), self._config.former_metas_dir),
        ):
            if (
                folder.parent != parent
                or not folder.name.startswith(self._config.name_prefix)
                or folder.is_symlink()
            ):
                msg = f"not a metadata directory: {folder}"
                raise MachineError(msg)
            try:
                shutil.rmtree(folder)
            except FileNotFoundError:
                pass
            except OSError as err:
                _LOG.warning("metadata directory %s stays: %s", folder, err)

    def _remove_channel_dir(self, paths: MachinePaths) -> None:
        """Remove the socket files, then the empty directory. Nothing else."""
        try:
            names = os.listdir(paths.channel_dir)  # noqa: PTH208
        except FileNotFoundError:
            names = []
        socks = [
            paths.channel_socket,
            paths.egress_socket,
            *(f"{paths.channel_dir}/{name}" for name in names if _port_file(name)),
        ]
        for sock in socks:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(sock)  # noqa: PTH108
        try:
            os.rmdir(paths.channel_dir)  # noqa: PTH106
        except FileNotFoundError:
            pass
        except OSError as err:
            _LOG.warning("channel directory %s stays: %s", paths.channel_dir, err)
