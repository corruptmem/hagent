"""The machine lifecycle of the outer shell: provision, start, stop and
remove (design-machine sections 3, 6 and 17).

A machine is an unprivileged Incus system container:

- no profile, so no network interface except ``lo``;
- an isolated idmap with a pinned base, so that the owner of the channel
  socket stays correct after a restart (spike section 2);
- limits from outside: ``limits.memory``, ``limits.cpu.allowance``,
  ``limits.processes`` and the root disk size. The root disk size adds the
  image size, because the btrfs quota counts the shared image data;
- the channel: a ``raw.lxc`` tmpfs on ``/run`` and the host endpoint
  directory at ``/run/hagent``, and a proxy device from
  ``127.0.0.1:3180`` in the machine to the host socket;
- ``/opt/hagent``: a read-only directory device.

Each value comes from the machine settings and the machine name, never
from agent input. The allowlist checks each write (``allowlist.py``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from hagent_app.machine.allowlist import (
    AGENT_KEY,
    CHANNEL_DEVICE,
    CHANNEL_TCP,
    MANAGED_KEY,
    OPT_DEVICE,
    ROOT_DEVICE,
    MachinePaths,
    paths_for,
)
from hagent_app.machine.config import IDMAP_SIZE, MachineConfig
from hagent_app.machine.incus import IncusClient, IncusError

_LOG = logging.getLogger(__name__)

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


@dataclass(frozen=True, slots=True)
class StartResult:
    """The result of a start. ``grew`` is true when the root disk was full
    and the outer shell added the reserve (spike, "Pool on the second
    disk")."""

    grew: bool = False


def machine_name(config: MachineConfig, agent_id: str) -> str:
    """The Incus name of the machine of ``agent_id``. Incus names take
    letters, digits and hyphens, at most 63 characters."""
    clean = re.sub(r"[^a-z0-9-]", "-", agent_id.lower()).strip("-")
    name = f"{config.name_prefix}{clean}"[:63].rstrip("-")
    if not clean:
        msg = f"no machine name for the agent ID {agent_id!r}"
        raise MachineError(msg)
    return name


def _already(err: IncusError, state: str) -> bool:
    """True for the Incus error "The instance is already <state>"."""
    return f"already {state}" in err.message.lower()


class Machines:
    """The lifecycle of the machines of one install."""

    def __init__(self, config: MachineConfig, incus: IncusClient) -> None:
        self._config = config
        self._incus = incus
        # One lock for each machine: lifecycle steps of one machine run one
        # after the other.
        self._locks: dict[str, asyncio.Lock] = {}
        # The machines with the disk reserve in use, by agent ID.
        self.reserve_used: set[str] = set()

    @property
    def config(self) -> MachineConfig:
        return self._config

    def _lock(self, name: str) -> asyncio.Lock:
        return self._locks.setdefault(name, asyncio.Lock())

    def paths(self, agent_id: str) -> MachinePaths:
        return paths_for(self._config, machine_name(self._config, agent_id))

    # ------------------------------------------------------------ reads

    async def get(self, agent_id: str) -> Machine | None:
        """The machine of ``agent_id``, or ``None``."""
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
        return Machine(
            paths.machine, agent_id, int(config["security.idmap.base"]), paths
        )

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

    async def managed(self) -> dict[str, str]:
        """The machines of this install: agent ID by machine name."""
        found: dict[str, str] = {}
        for item in await self._incus.instances():
            config = item.get("config") or {}
            if (
                item.get("project") == self._config.project
                and config.get(MANAGED_KEY) == "true"
                and isinstance(config.get(AGENT_KEY), str)
            ):
                found[str(item["name"])] = config[AGENT_KEY]
        return found

    # ----------------------------------------------------------- writes

    async def provision(self, agent_id: str) -> Machine:
        """Create the machine of ``agent_id`` if it does not exist. It stays
        stopped."""
        paths = self.paths(agent_id)
        async with self._lock(paths.machine):
            existing = await self.get(agent_id)
            if existing is not None:
                return existing
            base = await self._free_idmap_base()
            self._channel_dir(paths)
            body = {
                "name": paths.machine,
                "type": "container",
                "source": {"type": "image", "alias": paths.image},
                "profiles": [],
                "config": self._instance_config(agent_id, base, paths),
                "devices": self._devices(paths, reserve=False),
            }
            await self._incus.create(body, paths)
            _LOG.info("machine %s provisioned for agent %s", paths.machine, agent_id)
            return Machine(paths.machine, agent_id, base, paths)

    async def start(self, agent_id: str) -> StartResult:
        """Start the machine. A full root disk gets the reserve, then the
        start runs once more."""
        paths = self.paths(agent_id)
        async with self._lock(paths.machine):
            try:
                await self._incus.set_state(paths.machine, "start")
            except IncusError as err:
                if _already(err, "running"):
                    return StartResult()
                if not err.disk_full:
                    raise
                _LOG.warning(
                    "machine %s has a full disk; adding the reserve of %d MiB",
                    paths.machine,
                    self._config.disk_reserve_mib,
                )
                await self._grow(paths)
                self.reserve_used.add(agent_id)
                await self._incus.set_state(paths.machine, "start")
                return StartResult(grew=True)
            return StartResult()

    async def stop(self, agent_id: str, *, force: bool = False) -> None:
        """Stop the machine. A missing or stopped machine is no error.

        Incus can report an error for a stop that worked: the stop of a
        machine with a full btrfs disk fails to clear the ownership of its
        volume. So an error counts only when the machine still runs."""
        paths = self.paths(agent_id)
        async with self._lock(paths.machine):
            for hard in (force, True):
                try:
                    await self._incus.set_state(paths.machine, "stop", force=hard)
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
        if await self.get(agent_id) is None:
            self._remove_channel_dir(paths)
            return False
        await self.stop(agent_id, force=True)
        async with self._lock(paths.machine):
            await self._incus.delete(paths.machine)
        self._remove_channel_dir(paths)
        self.reserve_used.discard(agent_id)
        self._locks.pop(paths.machine, None)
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
        return {
            "limits.memory": f"{config.memory_mib}MiB",
            "limits.cpu.allowance": f"{config.cpu_percent}ms/100ms",
            "limits.processes": str(config.processes),
            "security.idmap.isolated": "true",
            "security.idmap.base": str(base),
            "raw.lxc": paths.raw_lxc(),
            "boot.autostart": "false",
            MANAGED_KEY: "true",
            AGENT_KEY: agent_id,
        }

    def _devices(
        self, paths: MachinePaths, *, reserve: bool
    ) -> dict[str, dict[str, str]]:
        return {
            ROOT_DEVICE: self._root(paths, reserve=reserve),
            OPT_DEVICE: {
                "type": "disk",
                "source": paths.opt_dir,
                "path": "/opt/hagent",
                "readonly": "true",
                "shift": "true",
            },
            CHANNEL_DEVICE: {
                "type": "proxy",
                "bind": "instance",
                "listen": CHANNEL_TCP,
                "connect": f"unix:{paths.channel_socket}",
            },
        }

    def _root(self, paths: MachinePaths, *, reserve: bool) -> dict[str, str]:
        # Set the size, never add to it: a second recovery gives the same
        # size as the first.
        size = self._config.root_size_bytes(reserve=reserve)
        return {"type": "disk", "path": "/", "pool": paths.pool, "size": f"{size}B"}

    async def _grow(self, paths: MachinePaths) -> None:
        await self._incus.patch(
            paths.machine,
            {"devices": {ROOT_DEVICE: self._root(paths, reserve=True)}},
            paths,
        )

    async def _free_idmap_base(self) -> int:
        """The lowest free pinned idmap base. Each instance of the server
        counts, also in other projects."""
        used: set[int] = set()
        for item in await self._incus.instances():
            config: Mapping[str, Any] = item.get("config") or {}
            for key in ("security.idmap.base", "volatile.idmap.base"):
                value = config.get(key)
                if isinstance(value, str) and value.isdigit():
                    used.add(int(value))
        first = self._config.idmap_base_first
        for slot in range(self._config.idmap_slots):
            base = first + slot * IDMAP_SIZE
            if not any(base <= u < base + IDMAP_SIZE for u in used):
                return base
        msg = "no free idmap range for a new machine"
        raise MachineError(msg)

    def _channel_dir(self, paths: MachinePaths) -> None:
        """Make the host endpoint directory. Never replace it: the bind
        mount keeps the inode of the directory."""
        self._config.channels_dir.mkdir(mode=0o755, parents=True, exist_ok=True)
        os.makedirs(paths.channel_dir, mode=0o755, exist_ok=True)  # noqa: PTH103

    def _remove_channel_dir(self, paths: MachinePaths) -> None:
        """Remove the socket file, then the empty directory. Nothing else."""
        sock = paths.channel_socket
        with contextlib.suppress(FileNotFoundError):
            os.unlink(sock)  # noqa: PTH108
        try:
            os.rmdir(paths.channel_dir)  # noqa: PTH106
        except FileNotFoundError:
            pass
        except OSError as err:
            _LOG.warning("channel directory %s stays: %s", paths.channel_dir, err)
