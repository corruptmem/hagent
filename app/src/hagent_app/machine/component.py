"""The outer shell of the machine harness as an app component
(TASK-210.3).

At start, the component reads the result of the availability check. When
the check failed, it binds nothing: the router then refuses each machine
agent with ``harness_unavailable`` and the reason of the check. When the
check passed, it writes ``/opt/hagent``, opens the channel of each
machine of the install, binds ``MachineHarness`` to the router and starts
the log of the pool faults (``pool.py``).

The chat and the invocations go through the inbox (TASK-210.16): the
component owns the inbox (``inbox.py``) and the messages
(``messages.py``), serves them on the channel, and runs one upkeep task
for the deadlines, the failed items, the idle drafts and the expired
questions.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp import web

from hagent_app import __version__
from hagent_app.agents import AgentReader
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response
from hagent_app.machine.allowlist import PORT_MODES
from hagent_app.machine.bodies import Total
from hagent_app.machine.browse import MachineFiles
from hagent_app.machine.browse_api import BrowseApi
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.check import machine_config
from hagent_app.machine.client_dir import write_client_dir
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.definition_wake import put_wake
from hagent_app.machine.endpoint import Endpoints
from hagent_app.machine.files import Files, Limits
from hagent_app.machine.ha_api import HAFailure, HAGateway, HAServices
from hagent_app.machine.harness import Delivery, MachineHarness
from hagent_app.machine.inbox import Inbox, InboxError
from hagent_app.machine.incus import IncusClient, IncusError
from hagent_app.machine.lifecycle import Machines
from hagent_app.machine.messages import MessageError, Messages, PinHooks
from hagent_app.machine.metadata import Metadata
from hagent_app.machine.options import Options, OptionsError
from hagent_app.machine.origins import SandboxOrigins
from hagent_app.machine.pool import (
    QGROUP_STATUS,
    PoolProblem,
    pool_problems,
    status_problem,
)
from hagent_app.machine.problems import (
    Problem,
    budget_problems,
    disk_problem,
    refused_call,
)
from hagent_app.machine.requests import Requests
from hagent_app.machine.traces import Traces
from hagent_app.machine.ui import MachineUi
from hagent_app.machine.version_api import VersionApi
from hagent_app.machine.versions import MachineVersions
from hagent_app.machine.view_routes import ViewRoutes
from hagent_app.pins import store as pin_store
from hagent_app.providers.errors import PriceUnknownError
from hagent_app.providers.meter import CallSpec
from hagent_app.providers.prices import TokenUsage

if TYPE_CHECKING:
    from hagent_app.agents import Agent, AgentDefinition
    from hagent_app.app import AppContext
    from hagent_app.harness.interface import HarnessRuntimes
    from hagent_app.http.events import ChangeEvents
    from hagent_app.providers import ProvidersComponent
    from hagent_app.providers.relay import ModelRelay
    from hagent_app.skills.service import SkillLibrary
    from hagent_app.storage import Database
    from hagent_app.tools.component import ToolsComponent
    from hagent_app.tools.executor import ToolExecutor

_LOG = logging.getLogger(__name__)

# The time between two log checks of the machine pool.
POOL_CHECK_SECONDS = 3600.0
# The upkeep of the versions: retention, the cap and the scheduled saves.
VERSION_TICK_SECONDS = 3600.0
# The upkeep of the inbox and the messages: deadlines, failed items, idle
# drafts and expired questions (TASK-210.16).
UPKEEP_SECONDS = 5.0
# The check of the sources of ``/hagent`` that change with no new definition
# version, for example a skill (design-machine section 3.6).
METADATA_SECONDS = 60.0
# The prune of unused and orphaned attachments.
FILE_PRUNE_SECONDS = 3600.0
FILES_DIR = "machine-files"
# The prune of the spans: the retention and the size limits (TASK-210.18).
TRACE_PRUNE_SECONDS = 3600.0
# How long the chat route waits for the inbox item of a message.
CHAT_ITEM_SECONDS = 10.0
# The change topic of the machine chat: the chat and Inspect read again.
CHAT_TOPIC = "machine_chat"


class MachineComponent:
    """The outer shell. ``harnesses`` is the runtime registry of the router.
    ``default_budget`` reads the setting for ``GET /self``. ``providers``
    serves the model paths, the model list of ``GET /self`` and the budget
    spend; ``tools`` serves the HA paths (TASK-210.4). Without them, those
    paths answer that the service does not run. ``skills`` gives the skill
    library for ``/hagent`` (TASK-210.21)."""

    name = "machine"

    def __init__(  # noqa: PLR0913 - the services of the app
        self,
        harnesses: HarnessRuntimes,
        *,
        default_budget: Callable[[], float] | None = None,
        trace_limits: Callable[[], Mapping[str, int]] | None = None,
        providers: ProvidersComponent | None = None,
        tools: ToolsComponent | None = None,
        events: ChangeEvents | None = None,
        skills: Callable[[], SkillLibrary | None] = lambda: None,
    ) -> None:
        self._harnesses = harnesses
        self._events = events
        self._skills = skills
        self._metadata: Metadata | None = None
        self.endpoints: Endpoints | None = None
        self.inbox: Inbox | None = None
        self.messages: Messages | None = None
        self.options: Options | None = None
        self.files: Files | None = None
        # The files on the disk of a machine, for the operator only: no
        # channel service holds it (TASK-210.14).
        self.browse: MachineFiles | None = None
        # The harness requests of the agents (TASK-210.17). Their decisions
        # are in ``decisions.py``, which only the management API holds.
        self.requests: Requests | None = None
        # The pin notices and the pin change events (``PinsComponent``).
        # The app binds it; without it a message sends no notice.
        self.pins: PinHooks | None = None
        self._trace_limits = trace_limits
        self.traces: Traces | None = None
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
        self._db: Database | None = None
        self._config: MachineConfig | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._harness: MachineHarness | None = None
        # One lock for each agent: each step of one agent runs from end to
        # end before the next. The locks stay: a lock that goes away while
        # a task waits on it lets a second task run beside the first.
        self._agent_locks: dict[str, asyncio.Lock] = {}

    async def start(self, ctx: AppContext) -> None:
        reason = DESCRIPTORS.unavailable_reason(MACHINE.kind)
        if reason is not None:
            _LOG.info("the machine harness is unavailable: %s", reason)
            return
        config = machine_config(ctx.config)
        self._config = config
        self._db = ctx.db
        self._reader = AgentReader(ctx.db)
        self._metadata = Metadata(ctx.db, self._reader, self._skills, self._daily_usd)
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
        machines = self.machines
        self.browse = MachineFiles(self._incus, machines, self._starting)
        # The memory of the open requests of all agents together.
        total = Total(config.held_mib * 1024 * 1024)
        self.endpoints = Endpoints(ctx.db, machines.port_path, total)
        self.ui = MachineUi(ctx.db, machines.forward_port)
        self.traces = Traces(ctx.db, self._trace_limits, self._publish)
        self.inbox = Inbox(ctx.db, self._publish)
        self.messages = Messages(
            ctx.db, self.inbox, pins=lambda: self.pins, publish=self._publish
        )
        self.options = Options(ctx.db, self._publish)
        self.files = Files(
            ctx.db,
            Path(ctx.config.data_dir) / FILES_DIR,
            Limits(
                file_bytes=config.file_mib * 1024 * 1024,
                agent_bytes=config.agent_files_gib * 1024**3,
                install_bytes=config.install_files_gib * 1024**3,
                agent_uploads_per_hour=config.agent_uploads_per_hour,
            ),
        )
        self.requests = Requests(
            ctx.db, self._reader, self.messages, self.inbox, self.ha.view
        )
        self.origins = SandboxOrigins(ctx.db, config)
        self.versions = MachineVersions(
            ctx.db,
            config,
            machines,
            self._agent_lock,
            agent_on=self._agent_on,
            wake=self._wake_reverted,
            reforward=self._reforward,
            refresh=self._refresh_metadata,
        )
        self.channel = ChannelServer(
            self._facts,
            ChannelServices(
                relay=self._model_relay,
                ha=self.ha if self._tools is not None else None,
                ha_client=ctx.ha,
                scope=self._scope,
                ui=self.ui,
                traces=self.traces,
                versions=self.versions,
                messages=self.messages,
                inbox=self.inbox,
                options=self.options,
                files=self.files,
                requests=self.requests,
            ),
            total,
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
            self._incus = self.machines = self.channel = self.browse = None
            self.endpoints = self.ui = self.origins = None
            self.traces = None
            self.versions = None
            self.inbox = None
            self.messages = None
            self.options = None
            self.files = None
            self.requests = None
            return
        await self.origins.start()
        self._harness = MachineHarness(self)
        self._harnesses.bind(self._harness)
        self._tasks = [
            asyncio.create_task(self._reconcile(managed), name="machine-reconcile"),
            asyncio.create_task(self._pool_watch(), name="machine-pool"),
            asyncio.create_task(self._trace_upkeep(), name="machine-traces"),
            asyncio.create_task(self._version_upkeep(), name="machine-versions"),
            asyncio.create_task(self._inbox_upkeep(), name="machine-inbox"),
            asyncio.create_task(self._metadata_upkeep(), name="machine-metadata"),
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
        if self._harness is not None:
            await self._harness.close()
            self._harness = None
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
        """The management routes of the MCP Apps views (TASK-210.5), of the
        versions (TASK-210.7), of the files (TASK-210.14) and of the machine
        pool (TASK-210.32)."""
        return [
            *ViewRoutes(
                self._view_parts,
                lambda: None if self._tools is None else self._tools.audit,
            ).routes(),
            *VersionApi(self._version_parts).routes(),
            *BrowseApi(self._browse_parts).routes(),
            web.get("/api/machine/pool", self._pool_route),
        ]

    def _version_parts(self) -> tuple[AgentReader, MachineVersions] | None:
        if self._reader is None or self.versions is None:
            return None
        return self._reader, self.versions

    def _browse_parts(self) -> tuple[AgentReader, MachineFiles] | None:
        if self._reader is None or self.browse is None:
            return None
        return self._reader, self.browse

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

    def delivery(self) -> Delivery | None:
        """The inbox and the messages of the harness (section 7.1)."""
        if self.inbox is None or self.messages is None or self._config is None:
            return None
        seconds = self._config.invocation_seconds
        return Delivery(self.inbox, self.messages, lambda: seconds)

    # ------------------------------------------------- chat (TASK-210.16)

    async def chat_caller(
        self,
        agent_id: str,
        *,
        reply_to: Mapping[str, Any] | None,
        in_reply_to: str | None,
        options: Any,
        attachments: Any,
    ) -> dict[str, Any]:
        """The caller data of an operator message (``ChatComponent``):
        the full map of option values (section 5.7.7), the file
        references (section 5.7.8) and the message that it answers."""
        if self.options is None or self.messages is None:
            raise ApiError(503, "not_ready", "the machine harness does not run")
        declaration = await self.options.get(agent_id)
        try:
            values = declaration.values(options)
        except OptionsError as err:
            raise ApiError(400, err.code, err.message) from None
        caller: dict[str, Any] = {
            "options": values,
            "options_version": declaration.version,
        }
        if attachments is not None:
            try:
                caller["attachments"] = await self.messages.operator_files(
                    agent_id, attachments
                )
            except MessageError as err:
                raise ApiError(400, err.code, err.message) from None
        if reply_to is None and in_reply_to is not None:
            try:
                found = await self.messages.get(agent_id, str(in_reply_to))
            except MessageError:
                raise ApiError(
                    400, "bad_request", "in_reply_to is not a message of the agent"
                ) from None
            text = str(found.get("text") or "")
            caller["reply_to"] = {
                "message_id": found["id"],
                "title": found.get("title"),
                "quote": text[: pin_store.QUOTE_CHARS],
            }
        return caller

    async def unpin(self, agent_id: str, pin_id: str, by: str) -> bool:
        """An operator unpin of a pin of a machine agent (``PinsComponent``):
        an open question of the pin becomes ``withdrawn``."""
        if self.messages is None:
            raise ApiError(503, "not_ready", "the machine harness does not run")
        try:
            return await self.messages.unpin(agent_id, pin_id, by)
        except MessageError as err:
            raise ApiError(404, "pin_not_found", err.message) from None

    async def chat_item(
        self, invocation_id: str, done: Callable[[], bool]
    ) -> str | None:
        """The ID of the inbox item of a chat invocation, once the harness
        put it (it puts the item before anything else)."""
        if self.inbox is None:
            return None
        loop = asyncio.get_running_loop()
        end = loop.time() + CHAT_ITEM_SECONDS
        while True:
            item = await self.inbox.of_invocation(invocation_id)
            if item is not None:
                return item.id
            if done() or loop.time() >= end:
                return None
            await asyncio.sleep(0.02)

    def _publish(self, agent_id: str, action: str) -> None:
        """A change of the chat or the inbox: the chat and Inspect read
        again."""
        if self._events is not None:
            self._events.publish(CHAT_TOPIC, action, agent_id, {"agent_id": agent_id})

    async def halt(self, agent_id: str) -> None:
        async with self._agent_lock(agent_id):
            await self._machines().stop(agent_id)
        await self._cut_drafts(agent_id)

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
                await self._cut_drafts(agent_id)
        # Also at the app start: a change just before a stop has no wake yet.
        await self._wake_changed(agent_id, agent.version)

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

    async def _starting(self, agent_id: str) -> bool:
        """A step of the outer shell runs for an agent that is on: its
        machine starts. It looks at the lock and does not take it."""
        lock = self._agent_locks.get(agent_id)
        return lock is not None and lock.locked() and await self._agent_on(agent_id)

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
        """The ``wake`` item with the ``reverted`` event (section 11). The
        inbox keeps it until the agent acks it, so no retry is needed."""
        if self.inbox is None:
            return
        label = event.get("version") or "an earlier version"
        try:
            await self.inbox.put(
                agent_id, "wake", "revert", f"Reverted to version {label}", event
            )
        except InboxError as err:
            _LOG.warning("no reverted wake item for agent %s: %s", agent_id, err)

    async def _wake_changed(self, agent_id: str, version: int) -> None:
        """The ``wake`` item with the ``definition_changed`` event (section
        11.1) for each change up to ``version`` that the agent does not know
        (``definition_wake.py``)."""
        if self.inbox is None or self._db is None:
            return
        now = self.inbox.now()
        try:
            put = await self._db.run(lambda c: put_wake(c, agent_id, version, now))
        except InboxError as err:
            _LOG.warning("no definition wake item for agent %s: %s", agent_id, err)
        except Exception:
            _LOG.exception("cannot compare the versions of agent %s", agent_id)
        else:
            if put:
                self.inbox.added(agent_id)

    async def _cut_drafts(self, agent_id: str) -> None:
        """A machine that stops leaves no open draft (section 5.7.2)."""
        if self.messages is not None:
            await self.messages.cut_drafts(agent_id)

    async def _inbox_upkeep(self) -> None:
        """The deadlines, the failed items, the idle drafts, and the expired
        questions and requests, at once and then every ``UPKEEP_SECONDS``."""
        pruned = 0.0
        loop = asyncio.get_running_loop()
        while True:
            if self.inbox is None or self.messages is None:
                return
            try:
                await self.inbox.sweep()
                await self.messages.cut_drafts()
                await self.messages.expire_questions()
                if self.requests is not None:
                    await self.requests.expire()
                if (
                    self.files is not None
                    and loop.time() - pruned >= FILE_PRUNE_SECONDS
                ):
                    pruned = loop.time()
                    if gone := await self.files.prune():
                        _LOG.info("removed %d machine chat files", gone)
            except Exception:
                _LOG.exception("the inbox upkeep failed")
            await asyncio.sleep(UPKEEP_SECONDS)

    async def _trace_upkeep(self) -> None:
        """The retention and the size limits of the spans, at once and then
        once an hour."""
        while self.traces is not None:
            try:
                if gone := await self.traces.prune():
                    _LOG.info("removed %d old trace rows", gone)
            except Exception:
                _LOG.exception("the trace upkeep failed")
            await asyncio.sleep(TRACE_PRUNE_SECONDS)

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

    def _daily_usd(self, definition: AgentDefinition) -> float | None:
        """The daily budget: of the definition, else of the settings."""
        daily = definition.budget.daily_usd
        if daily is None and self._default_budget is not None:
            return self._default_budget()
        return daily

    async def _refresh_metadata(self, agent_id: str) -> None:
        """Make the files of ``/hagent`` match the agent (section 3.6). The
        caller holds the lock of the agent. An error keeps the old files,
        and the next check tries again: the machine runs in any case."""
        if self._metadata is None or self._reader is None:
            return
        try:
            agent = await self._reader.get(agent_id)
            if agent is None or not MACHINE.owns(agent.definition):
                return
            folder = self._machines().prepare_metadata(agent_id)
            await self._metadata.refresh(agent, folder)
        except Exception:
            _LOG.exception("cannot write the metadata files of agent %s", agent_id)

    async def _mount_metadata(self, agent_id: str) -> None:
        try:
            if await self._machines().mount_metadata(agent_id):
                _LOG.info("added /hagent to the machine of agent %s", agent_id)
        except Exception:
            _LOG.exception("cannot add /hagent to the machine of agent %s", agent_id)

    async def _metadata_upkeep(self) -> None:
        """Check the files of each agent that is on, every
        ``METADATA_SECONDS``."""
        while True:
            await asyncio.sleep(METADATA_SECONDS)
            await self.check_metadata()

    async def check_metadata(self) -> None:
        """One check of ``_metadata_upkeep``. It skips an agent with a held
        lock: a long Incus operation of one machine must not delay the
        others. The next check sees that agent again."""
        if self._reader is None:
            return
        try:
            agents = await self._reader.list_agents()
        except Exception:
            _LOG.exception("the metadata check cannot list the agents")
            return

        for agent in agents:
            if not agent.enabled or not MACHINE.owns(agent.definition):
                continue
            lock = self._agent_lock(agent.id)
            if lock.locked():
                continue
            async with lock:
                await self._refresh_metadata(agent.id)

    async def _run_machine(self, agent_id: str) -> None:
        machines = self._machines()
        await self._refresh_metadata(agent_id)
        await machines.provision(agent_id)
        await self._mount_metadata(agent_id)
        await self._open_channel(agent_id)
        retired = await machines.drop_retired_ports(agent_id)
        if retired:
            _LOG.info(
                "removed the devices of removed port modes of agent %s: %s",
                agent_id,
                ", ".join(retired),
            )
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
        machines = self._machines()
        await machines.remove(agent_id)
        if self._metadata is not None:
            self._metadata.forget(Path(machines.paths(agent_id).meta_dir))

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
        definition with its reasoning effort, and ``problem``, the reason why
        the agent cannot call it now (None when it can). The default agent uses
        only this model (TASK-210.12)."""
        chat = definition.models.chat
        key = f"{chat.provider}/{chat.model}"
        relay = self._model_relay()
        if relay is None:
            problem: str | None = "the model providers of the app have not started"
        else:
            problem = relay.model_problem(key, agent_id)
        return {
            "key": key,
            "problem": problem,
            "reasoning_effort": chat.reasoning_effort,
        }

    async def problems(self, agent: Agent, *, waiting: bool) -> list[Problem]:
        """What stops the work of the agent now (section 18.8): a full disk
        first, then the causes of no model call. ``waiting`` is true when its
        inbox has items that did not end."""
        found = await self._model_problems(agent, waiting=waiting)
        if self.machines is None or self._config is None:
            return found
        use = await self.machines.disk_use(agent.id)
        disk = disk_problem(
            start_failed=agent.id in self.machines.start_disk_full,
            full=use is not None and use.full,
            disk_gib=self._config.disk_gib,
        )
        return [*([disk] if disk else []), *found]

    async def _model_problems(self, agent: Agent, *, waiting: bool) -> list[Problem]:
        chat = agent.definition.models.chat
        found = self._chat_model(agent.id, agent.definition)["problem"]
        if self._db is None or self._providers is None or self._relay is None:
            return [] if found is None else [Problem("model_not_callable", found)]
        meter = self._providers.meter
        if found is None:
            # The relay refuses a call with no price, with no record of it.
            spec = CallSpec(agent.id, chat.provider, "chat", chat.model, chat.provider)
            try:
                meter.estimate(spec, TokenUsage(input_tokens=1))
            except PriceUnknownError:
                found = f"no price is known for {chat.provider}/{chat.model}"
        problems = budget_problems(await meter.spent_budgets(agent.id))
        if found is not None:
            return [Problem("model_not_callable", found), *problems]
        if not agent.enabled:
            # It makes no call, so the app cannot know if a call works.
            return problems
        key, now, day = (chat.provider, chat.model), datetime.now(UTC), meter.today()
        refused = await self._db.run(
            lambda c: refused_call(
                c, agent.id, key, agent.updated_at, now, day, waiting=waiting
            )
        )
        return [*problems, *([refused] if refused else [])]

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
        daily = self._daily_usd(definition)
        config = self._config
        machines = self._machines()
        chat = self._chat_model(agent_id, definition)
        use = await machines.disk_use(agent_id)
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
                "disk_full": agent_id in machines.reserve_used
                or (use is not None and use.full),
            },
            "ha": await self._ha_facts(agent_id, definition.tools.ha.level),
            "egress": {"allow": []},
            "ports": [],
            "peers": {
                "send_to": list(definition.peers.send_to),
                "accept_from": list(definition.peers.accept_from),
            },
        }

    async def pool_faults(self) -> list[PoolProblem] | None:
        """The faults of the machine pool now, or ``None`` while the harness
        does not run. The app only reads: a service on the host makes the
        repair (``deploy/machine/hagent-qgroup-check.sh``)."""
        machines, config = self.machines, self._config
        if machines is None or config is None:
            return None
        path = Path(config.root_dir) / QGROUP_STATUS

        def read() -> list[PoolProblem]:
            return pool_problems(
                machines.pool.state(), status_problem(path, time.time())
            )

        return await asyncio.to_thread(read)

    async def _pool_route(self, _request: web.Request) -> web.Response:
        """GET: the state of the machine pool for the System health page."""
        found = await self.pool_faults()
        return json_response(
            {
                "available": found is not None,
                "problems": [p.to_json() for p in found or []],
            }
        )

    async def _pool_watch(self) -> None:
        """Log each fault of the machine pool, at once and then each hour."""
        while True:
            for problem in await self.pool_faults() or []:
                _LOG.warning("machine pool: %s", problem.message)
            await asyncio.sleep(POOL_CHECK_SECONDS)
