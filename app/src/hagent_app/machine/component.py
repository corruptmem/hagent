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
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp import web

from hagent_app import __version__
from hagent_app.agents import AgentReader
from hagent_app.agui_runs.store import Runs
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.harness.kinds import MACHINE
from hagent_app.machine import agui
from hagent_app.machine.allowlist import PORT_MODES
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.check import machine_config
from hagent_app.machine.client_dir import write_client_dir
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.endpoint import (
    EndpointBusyError,
    Endpoints,
    EndpointTakenError,
)
from hagent_app.machine.ha_api import HAFailure, HAGateway, HAServices
from hagent_app.machine.harness import MachineHarness
from hagent_app.machine.incus import IncusClient, IncusError
from hagent_app.machine.lifecycle import Machines
from hagent_app.machine.origins import SandboxOrigins
from hagent_app.machine.ui import MachineUi
from hagent_app.machine.version_api import VersionApi
from hagent_app.machine.versions import MachineVersions
from hagent_app.machine.view_routes import ViewRoutes

if TYPE_CHECKING:
    from hagent_app.agents import AgentDefinition
    from hagent_app.app import AppContext
    from hagent_app.harness.interface import HarnessRuntimes
    from hagent_app.http.events import ChangeEvents
    from hagent_app.providers import ProvidersComponent
    from hagent_app.providers.relay import ModelRelay
    from hagent_app.tools.component import ToolsComponent
    from hagent_app.tools.executor import ToolExecutor

_LOG = logging.getLogger(__name__)

# The file that the host timer of the qgroup check writes (deploy/machine).
QGROUP_STATUS = "qgroup-status.json"
QGROUP_CHECK_SECONDS = 3600.0
# A status older than this means the host timer stopped.
QGROUP_STALE_SECONDS = 3 * 3600.0
# The upkeep of the versions: retention, the cap and the scheduled saves.
VERSION_TICK_SECONDS = 3600.0
# The waits before each try of the ``reverted`` wake run: the agent needs
# time to boot and declare its port.
WAKE_RETRY_SECONDS = (10.0, 30.0, 60.0, 300.0)


class MachineComponent:
    """The outer shell. ``harnesses`` is the runtime registry of the router.
    ``default_budget`` reads the setting for ``GET /self``. ``providers``
    serves the model paths, the model list of ``GET /self`` and the budget
    spend; ``tools`` serves the HA paths (TASK-210.4). Without them, those
    paths answer that the service does not run."""

    name = "machine"

    def __init__(
        self,
        harnesses: HarnessRuntimes,
        *,
        default_budget: Callable[[], float] | None = None,
        providers: ProvidersComponent | None = None,
        tools: ToolsComponent | None = None,
        events: ChangeEvents | None = None,
    ) -> None:
        self._harnesses = harnesses
        self._events = events
        self.runs: Runs | None = None
        self.endpoints: Endpoints | None = None
        self.ui: MachineUi | None = None
        self.origins: SandboxOrigins | None = None
        self._providers = providers
        self._tools = tools
        self._relay: ModelRelay | None = None
        self.ha: HAGateway | None = None
        self._default_budget = default_budget
        self._incus: IncusClient | None = None
        self.machines: Machines | None = None
        self.versions: MachineVersions | None = None
        self.channel: ChannelServer | None = None
        # The definition version that each machine agent had at its last
        # converge: a higher one is a definition change (TASK-210.7).
        self._reader: AgentReader | None = None
        self._config: MachineConfig | None = None
        self._tasks: list[asyncio.Task[None]] = []
        # One lock for each agent: each step of one agent runs from end to
        # end before the next. The locks stay: a lock that goes away while
        # a task waits on it lets a second task run beside the first.
        self._agent_locks: dict[str, asyncio.Lock] = {}

    async def start(self, ctx: AppContext) -> None:
        # The runs of an earlier process end first, also when the harness
        # is not available: the prune of a deleted agent waits for them.
        if stale := await Runs(ctx.db).end_stale():
            _LOG.info("ended %d machine runs of an earlier app process", stale)
        reason = DESCRIPTORS.unavailable_reason(MACHINE.kind)
        if reason is not None:
            _LOG.info("the machine harness is unavailable: %s", reason)
            return
        config = machine_config(ctx.config)
        self._config = config
        self._reader = AgentReader(ctx.db)
        self._incus = IncusClient(config)
        self.machines = Machines(config, self._incus)
        self.ha = HAGateway(
            HAServices(
                reader=self._reader,
                ha=ctx.ha,
                states=ctx.states,
                executor=self._executor,
                registry=lambda: None if self._tools is None else self._tools.registry,
                audit=lambda: None if self._tools is None else self._tools.audit,
            )
        )
        self.runs = Runs(ctx.db, self._publish)
        machines = self.machines
        self.endpoints = Endpoints(ctx.db, self.runs, machines.port_path)
        self.ui = MachineUi(ctx.db, self.runs, machines.forward_port)
        self.origins = SandboxOrigins(ctx.db, config)
        self.versions = MachineVersions(
            ctx.db,
            config,
            machines,
            self._agent_lock,
            agent_on=self._agent_on,
            wake=self._wake_reverted,
            reforward=self._reforward,
        )
        self.channel = ChannelServer(
            self._facts,
            ChannelServices(
                relay=self._model_relay,
                ha=self.ha if self._tools is not None else None,
                ha_client=ctx.ha,
                scope=self._scope,
                ui=self.ui,
                versions=self.versions,
            ),
        )
        try:
            await asyncio.to_thread(write_client_dir, config.opt_dir)
            managed = await self.machines.managed()
        except (OSError, aiohttp.ClientError, IncusError, TimeoutError) as err:
            # An Incus fault after the check must not stop the app: the
            # other harnesses go on. The machine harness stays unbound.
            _LOG.exception("the machine harness did not start")
            DESCRIPTORS.mark_unavailable(
                MACHINE.kind,
                f"incus_unreachable: The Incus API failed at app start ({err}).",
            )
            await self._incus.close()
            self._incus = self.machines = self.channel = None
            self.runs = self.endpoints = self.ui = self.origins = None
            self.versions = None
            return
        await self.origins.start()
        self._harnesses.bind(MachineHarness(self))
        self._tasks = [
            asyncio.create_task(self._reconcile(managed), name="machine-reconcile"),
            asyncio.create_task(self._qgroup_watch(), name="machine-qgroup"),
            asyncio.create_task(self._version_upkeep(), name="machine-versions"),
        ]
        _LOG.info("the machine harness is bound (pool %s)", config.pool)

    async def stop(self) -> None:
        self._harnesses.unbind(MACHINE.kind)
        for task in self._tasks:
            task.cancel()
        for task in self._tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._tasks = []
        if self.versions is not None:
            await self.versions.close()
        if self.channel is not None:
            await self.channel.close_all()
        if self.origins is not None:
            await self.origins.stop()
            self.origins = None
        if self._incus is not None:
            await self._incus.close()

    def routes(self) -> list[web.RouteDef]:
        """The management routes of the MCP Apps views (TASK-210.5) and of
        the versions (TASK-210.7)."""
        return [
            *ViewRoutes(
                self._view_parts,
                lambda: None if self._tools is None else self._tools.audit,
            ).routes(),
            *VersionApi(self._version_parts).routes(),
        ]

    def _version_parts(self) -> tuple[AgentReader, MachineVersions] | None:
        if self._reader is None or self.versions is None:
            return None
        return self._reader, self.versions

    def _view_parts(self) -> tuple[AgentReader, SandboxOrigins, Endpoints] | None:
        if self._reader is None or self.origins is None or self.endpoints is None:
            return None
        return self._reader, self.origins, self.endpoints

    # ------------------------------------------------- MachineRuntime

    async def ensure(self, agent_id: str) -> None:
        """Make the machine run: an invocation needs it. The agent is on,
        else the router does not invoke it."""
        async with self._agent_lock(agent_id):
            await self._run_machine(agent_id)

    async def deliver(  # noqa: PLR0913
        self,
        agent_id: str,
        *,
        thread: str,
        text: str,
        hagent: dict[str, Any],
        invocation_id: str | None,
        source: str,
    ) -> agui.RunState:
        """One AG-UI run on the ``agui`` port of the agent (section 7.1).
        It runs outside the lock of the agent: a run can take an hour."""
        if self.endpoints is None:
            msg = "the machine harness is not running"
            raise RuntimeError(msg)
        return await self.endpoints.run(
            agent_id,
            thread=thread,
            text=text,
            hagent=hagent,
            invocation_id=invocation_id,
            source=source,
        )

    def _publish(self, agent_id: str, action: str) -> None:
        """A change of a run: the chat and Inspect read again."""
        if self._events is not None:
            self._events.publish(
                "invocations", f"machine_run_{action}", agent_id, {"agent_id": agent_id}
            )

    async def halt(self, agent_id: str) -> None:
        async with self._agent_lock(agent_id):
            await self._machines().stop(agent_id)

    async def converge(self, agent_id: str, *, updated: bool = False) -> None:
        """Make the machine of ``agent_id`` match the agent as it is now:
        no agent, no machine; agent off, machine stopped; agent on, machine
        running. The step reads the agent under the lock of the agent, so a
        later change always wins (review S2, S3).

        A saved change with a higher definition version first saves a
        machine version (design-machine section 11). The save runs before
        the outer shell applies the change to the machine. A turn on or
        off keeps the definition version and saves nothing."""
        if self.ha is not None:
            # A definition change can change the HA scope at once.
            self.ha.invalidate(agent_id)
        async with self._agent_lock(agent_id):
            agent = None if self._reader is None else await self._reader.get(agent_id)
            if agent is None:
                await self._remove(agent_id)
                return
            if not MACHINE.owns(agent.definition):
                return
            await self._version_before_change(agent_id, agent.version, updated)
            if agent.enabled:
                await self._run_machine(agent_id)
            elif await self._machines().get(agent_id) is not None:
                await self._open_channel(agent_id)
                await self._machines().stop(agent_id)

    # ---------------------------------------------------------- helpers

    async def _version_before_change(
        self, agent_id: str, version: int, updated: bool
    ) -> None:
        # ``definition_changed`` compares with the version records in the
        # database, so a restart loses nothing (review N2).
        if not updated or self.versions is None:
            return
        try:
            await self.versions.definition_changed(agent_id, version)
        except Exception:
            _LOG.exception(
                "no machine version before the definition change of agent %s",
                agent_id,
            )

    async def _agent_on(self, agent_id: str) -> bool:
        agent = None if self._reader is None else await self._reader.get(agent_id)
        return agent is not None and agent.enabled

    async def _reforward(self, agent_id: str) -> None:
        """Forward the declared ports again: a restore brings back the
        port devices of the version."""
        if self.ui is None:
            return
        for port in await self.ui.ports(agent_id):
            if port.get("mode") in PORT_MODES:
                await self._machines().forward_port(
                    agent_id, str(port["mode"]), int(port["port"])
                )

    async def _wake_reverted(self, agent_id: str, event: dict[str, Any]) -> None:
        """The AG-UI wake run with the ``reverted`` event (section 11). The
        agent needs time to boot, so a port that does not answer gets more
        tries."""
        frame = {"source": "system", "event": "reverted", "data": event}
        hagent = {
            "source": "wake",
            "invocation_id": None,
            "result_schema": None,
            "trigger": None,
            "peer": None,
            "event": event,
        }
        for wait in (*WAKE_RETRY_SECONDS, None):
            try:
                state = await self.deliver(
                    agent_id,
                    thread=f"hagent-wake-{uuid.uuid4().hex}",
                    text=json.dumps(frame),
                    hagent=hagent,
                    invocation_id=None,
                    source="wake",
                )
            except EndpointTakenError as err:
                # The agent can have taken the run: no second send.
                _LOG.warning(
                    "the reverted wake run of agent %s got no answer: %s",
                    agent_id,
                    err,
                )
                return
            except EndpointBusyError as err:
                if wait is None:
                    _LOG.warning(
                        "the reverted wake run of agent %s found no port: %s",
                        agent_id,
                        err,
                    )
                    return
                await asyncio.sleep(wait)
            else:
                if state.status == "error":
                    _LOG.warning(
                        "the reverted wake run of agent %s failed: %s",
                        agent_id,
                        state.error,
                    )
                return

    async def _version_upkeep(self) -> None:
        """Retention, the cap and the scheduled versions of each machine,
        once an hour."""
        while True:
            await asyncio.sleep(VERSION_TICK_SECONDS)
            if self.versions is None or self.machines is None:
                return
            try:
                managed = await self.machines.managed()
            except OSError, aiohttp.ClientError, IncusError, TimeoutError:
                _LOG.exception("the version upkeep cannot list the machines")
                continue
            await self.versions.tick(list(managed.values()))

    def _agent_lock(self, agent_id: str) -> asyncio.Lock:
        return self._agent_locks.setdefault(agent_id, asyncio.Lock())

    async def _run_machine(self, agent_id: str) -> None:
        machines = self._machines()
        await machines.provision(agent_id)
        await self._open_channel(agent_id)
        result = await machines.start(agent_id)
        if result.grew:
            _LOG.warning(
                "the disk of the machine of agent %s is full; the reserve is in use",
                agent_id,
            )

    async def _remove(self, agent_id: str) -> None:
        if self.channel is not None:
            await self.channel.close(agent_id)
        # The store deleted the origin row with the agent: free its port
        # for the next agent (TASK-210.5).
        if self.origins is not None:
            await self.origins.close(agent_id)
        await self._machines().remove(agent_id)

    async def _reconcile(self, managed: dict[str, str]) -> None:
        """At start, converge each machine agent and each machine of the
        install. A machine agent made or changed while the harness was
        unbound gets its machine now; a machine without an agent goes
        (review S2). It runs as a task: an image unpack must not hold the
        app start."""
        if self._reader is None:
            return
        agents = [
            a.id for a in await self._reader.list_agents() if MACHINE.owns(a.definition)
        ]
        for agent_id in dict.fromkeys([*agents, *managed.values()]):
            try:
                await self.converge(agent_id)
            except Exception:
                _LOG.exception("cannot converge the machine of agent %s", agent_id)

    def _machines(self) -> Machines:
        if self.machines is None:
            msg = "the machine harness is not running"
            raise RuntimeError(msg)
        return self.machines

    async def _open_channel(self, agent_id: str) -> None:
        machine = await self._machines().get(agent_id)
        if machine is None or self.channel is None:
            return
        await asyncio.to_thread(self._machines().prepare_channel, machine)
        await self.channel.open(
            agent_id, Path(machine.paths.channel_socket), machine.idmap_base
        )

    def _executor(self) -> ToolExecutor | None:
        if self._tools is None:
            return None
        try:
            return self._tools.executor()
        except RuntimeError:
            return None

    def _model_relay(self) -> ModelRelay | None:
        """The model relay, made at the first model call after the
        providers started."""
        if self._relay is None and self._providers is not None:
            try:
                self._relay = self._providers.relay()
            except RuntimeError:
                return None
        return self._relay

    def _chat_model(self, agent_id: str, definition: AgentDefinition) -> dict[str, Any]:
        """The chat model part of ``GET /self``: the chat model of the
        definition, and ``problem``, the reason why the agent cannot call it
        now (None when it can). The default agent uses only this model
        (TASK-210.12)."""
        chat = definition.models.chat
        key = f"{chat.provider}/{chat.model}"
        relay = self._model_relay()
        if relay is None:
            problem: str | None = "the model providers of the app have not started"
        else:
            problem = relay.model_problem(key, agent_id)
        return {"key": key, "problem": problem}

    def _models(self, chat: dict[str, Any]) -> list[str]:
        """The model keys of ``GET /self``: the models that the agent may
        call now, its chat model first (TASK-210.12). ``allowed_models``
        holds patterns (the default is ``*``), so the list comes from the
        catalogue, never from the patterns. When the agent cannot call its
        chat model, the list is empty: an agent that takes the first key
        must not fall back to a model that the operator did not choose."""
        relay = self._model_relay()
        if relay is None or chat["problem"] is not None:
            return []
        keys = relay.models(MACHINE.kind)
        first = chat["key"]
        if first in keys:
            keys.remove(first)
        return [first, *keys]

    async def _budget(self, agent_id: str, daily: float | None) -> dict[str, Any]:
        """The budget part of ``GET /self``."""
        data: dict[str, Any] = {"daily_usd": daily}
        if self._providers is None:
            return data
        try:
            meter = self._providers.meter
        except RuntimeError:
            return data
        state = await meter.budget_state(agent_id)
        data["daily_usd"] = float(state.budget_usd)
        data["spent_today_usd"] = float(state.spent_usd)
        data["day_ends"] = meter.resets_at().isoformat()
        return data

    async def _ha_facts(self, agent_id: str, level: str) -> dict[str, Any]:
        data: dict[str, Any] = {"level": level}
        if self.ha is None or self._tools is None:
            return data
        try:
            scoped = await self.ha.scoped(agent_id)
        except HAFailure:
            return data
        data["entities"] = self.ha.entity_count(scoped.scope)
        return data

    async def _scope(self, agent_id: str) -> dict[str, Any] | None:
        """``GET /self/scope``: the resolved read and control scope as lists
        of known entity IDs, and the services that the agent may call."""
        if self.ha is None or self._tools is None:
            return None
        try:
            return await self.ha.scope_lists(agent_id)
        except HAFailure:
            return None

    async def _facts(self, agent_id: str) -> dict[str, Any] | None:
        """The facts of ``GET /self`` (design-machine section 5.4). The
        egress list and the ports come with TASK-210.6."""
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
        chat = self._chat_model(agent_id, definition)
        return {
            "name": agent.name,
            "kind": definition.kind,
            "app_version": __version__,
            "operator_instructions": definition.operator_instructions,
            "budget": await self._budget(agent_id, daily),
            "chat_model": chat,
            "models": self._models(chat),
            "limits": {
                "memory_mib": config.memory_mib,
                "cpu_percent": config.cpu_percent,
                "processes": config.processes,
                "disk_gib": config.disk_gib,
                "disk_full": agent_id in machines.reserve_used,
            },
            "ha": await self._ha_facts(agent_id, definition.tools.ha.level),
            "egress": {"allow": []},
            "ports": [],
            "peers": {
                "send_to": list(definition.peers.send_to),
                "accept_from": list(definition.peers.accept_from),
            },
        }

    async def _qgroup_watch(self) -> None:
        """Read the result of the host qgroup check and log a problem. The
        app container has no btrfs tools and only a read-only pool mount, so
        a timer on the host runs the check and the rescan (deploy/machine)."""
        if self._config is None:
            return
        path = Path(self._config.root_dir) / QGROUP_STATUS
        while True:
            problem = await asyncio.to_thread(qgroup_problem, path, time.time())
            if problem is not None:
                _LOG.warning("machine pool quota: %s", problem)
            await asyncio.sleep(QGROUP_CHECK_SECONDS)


# The message of each state of the qgroup check except "consistent".
QGROUP_PROBLEMS = {
    "rescan_failed": "the qgroups are inconsistent and the rescan failed",
    "rescanned": "the qgroups were inconsistent; the host timer ran a rescan",
    "quota_off": "quotas are not enabled on the machine pool; no disk limit holds",
    "check_failed": "the host qgroup check failed; check the pool path of the timer",
}


def qgroup_problem(path: Path, now: float) -> str | None:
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
    state = data.get("state")
    if state == "consistent":
        return None
    return QGROUP_PROBLEMS.get(
        str(state), f"the qgroup check reports the unknown state {state!r}"
    )
