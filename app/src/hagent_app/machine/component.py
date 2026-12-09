"""The outer shell of the machine harness as an app component
(TASK-210.3).

At start, the component reads the result of the availability check. When
the check failed, it binds nothing: the router then refuses each machine
agent with ``harness_unavailable`` and the reason of the check. When the
check passed, it writes ``/opt/hagent``, opens the channel of each
machine of the install, binds ``MachineHarness`` to the router and starts
the periodic qgroup check.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hagent_app import __version__
from hagent_app.agents import AgentReader
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.harness.kinds import MACHINE
from hagent_app.machine.channel import ChannelServer
from hagent_app.machine.check import machine_config
from hagent_app.machine.client_dir import write_client_dir
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.harness import MachineHarness
from hagent_app.machine.incus import IncusClient
from hagent_app.machine.lifecycle import Machines

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.harness.interface import HarnessRuntimes

_LOG = logging.getLogger(__name__)

# The file that the host timer of the qgroup check writes (deploy/machine).
QGROUP_STATUS = "qgroup-status.json"
QGROUP_CHECK_SECONDS = 3600.0
# A status older than this means the host timer stopped.
QGROUP_STALE_SECONDS = 3 * 3600.0


class MachineComponent:
    """The outer shell. ``harnesses`` is the runtime registry of the router.
    ``default_budget`` and ``allowed_models`` read the settings for
    ``GET /self``."""

    name = "machine"

    def __init__(
        self,
        harnesses: HarnessRuntimes,
        *,
        default_budget: Callable[[], float] | None = None,
        allowed_models: Callable[[], tuple[str, ...]] | None = None,
    ) -> None:
        self._harnesses = harnesses
        self._default_budget = default_budget
        self._allowed_models = allowed_models
        self._incus: IncusClient | None = None
        self.machines: Machines | None = None
        self.channel: ChannelServer | None = None
        self._reader: AgentReader | None = None
        self._config: MachineConfig | None = None
        self._task: asyncio.Task[None] | None = None

    async def start(self, ctx: AppContext) -> None:
        reason = DESCRIPTORS.unavailable_reason(MACHINE.kind)
        if reason is not None:
            _LOG.info("the machine harness is unavailable: %s", reason)
            return
        config = machine_config(ctx.config)
        self._config = config
        self._reader = AgentReader(ctx.db)
        await asyncio.to_thread(write_client_dir, config.opt_dir)
        self._incus = IncusClient(config)
        self.machines = Machines(config, self._incus)
        self.channel = ChannelServer(self._facts)
        for name, agent_id in (await self.machines.managed()).items():
            try:
                await self._open_channel(agent_id)
            except Exception:
                _LOG.exception("cannot open the channel of machine %s", name)
        self._harnesses.bind(MachineHarness(self))
        self._task = asyncio.create_task(self._qgroup_watch(), name="machine-qgroup")
        _LOG.info("the machine harness is bound (pool %s)", config.pool)

    async def stop(self) -> None:
        self._harnesses.unbind(MACHINE.kind)
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self.channel is not None:
            await self.channel.close_all()
        if self._incus is not None:
            await self._incus.close()

    # ------------------------------------------------- MachineRuntime

    async def ensure(self, agent_id: str) -> None:
        machines = self._machines()
        await machines.provision(agent_id)
        await self._open_channel(agent_id)
        result = await machines.start(agent_id)
        if result.grew:
            _LOG.warning(
                "the disk of the machine of agent %s is full; the reserve is in use",
                agent_id,
            )

    async def halt(self, agent_id: str) -> None:
        await self._machines().stop(agent_id)

    async def remove(self, agent_id: str) -> None:
        if self.channel is not None:
            await self.channel.close(agent_id)
        await self._machines().remove(agent_id)

    # ---------------------------------------------------------- helpers

    def _machines(self) -> Machines:
        if self.machines is None:
            msg = "the machine harness is not running"
            raise RuntimeError(msg)
        return self.machines

    async def _open_channel(self, agent_id: str) -> None:
        machine = await self._machines().get(agent_id)
        if machine is None or self.channel is None:
            return
        await self.channel.open(
            agent_id, Path(machine.paths.channel_socket), machine.idmap_base
        )

    async def _facts(self, agent_id: str) -> dict[str, Any] | None:
        """The facts of ``GET /self`` (design-machine section 5.4). The
        budget spend, the HA entity count, the egress list and the ports
        come with TASK-210.4 and TASK-210.6."""
        if self._reader is None or self._config is None:
            return None
        agent = await self._reader.get(agent_id)
        if agent is None or not MACHINE.owns(agent.definition):
            return None
        definition = agent.definition
        daily = definition.budget.daily_usd
        if daily is None and self._default_budget is not None:
            daily = self._default_budget()
        config = self._config
        machines = self._machines()
        return {
            "name": agent.name,
            "kind": definition.kind,
            "app_version": __version__,
            "operator_instructions": definition.operator_instructions,
            "budget": {"daily_usd": daily},
            "models": list(self._allowed_models()) if self._allowed_models else [],
            "limits": {
                "memory_mib": config.memory_mib,
                "cpu_percent": config.cpu_percent,
                "processes": config.processes,
                "disk_gib": config.disk_gib,
                "disk_full": agent_id in machines.reserve_used,
            },
            "ha": {"level": definition.tools.ha.level},
            "egress": {"allow": []},
            "ports": [],
            "peers": {
                "send_to": list(definition.peers.send_to),
                "accept_from": list(definition.peers.accept_from),
            },
        }

    async def _qgroup_watch(self) -> None:
        """Read the result of the host qgroup check and log a problem. The
        app container has no btrfs tools and no pool mount, so a timer on
        the host runs the check and the rescan (deploy/machine)."""
        if self._config is None:
            return
        path = Path(self._config.root_dir) / QGROUP_STATUS
        while True:
            problem = await asyncio.to_thread(qgroup_problem, path, time.time())
            if problem is not None:
                _LOG.warning("machine pool quota: %s", problem)
            await asyncio.sleep(QGROUP_CHECK_SECONDS)


def qgroup_problem(path: Path, now: float) -> str | None:  # noqa: PLR0911 - one return per problem
    """The problem in the qgroup status file, or ``None``."""
    try:
        data = json.loads(path.read_text())
    except FileNotFoundError:
        return f"no qgroup check result at {path}; install the host timer"
    except (OSError, ValueError) as err:
        return f"cannot read the qgroup check result: {err}"
    if not isinstance(data, dict):
        return "the qgroup check result is not an object"
    checked = data.get("checked_at")
    if not isinstance(checked, (int, float)) or now - checked > QGROUP_STALE_SECONDS:
        return "the qgroup check result is stale; check the host timer"
    if data.get("state") == "rescan_failed":
        return "the qgroups are inconsistent and the rescan failed"
    if data.get("state") == "rescanned":
        return "the qgroups were inconsistent; the host timer ran a rescan"
    return None
