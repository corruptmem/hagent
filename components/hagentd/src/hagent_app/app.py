"""The composition root of the app.

``App`` opens the database, starts the HA client and the state cache, and
then starts each component. A component is one area of the app, for example
the management API or the scheduler. It implements ``Component``.

To add a component, add it to ``default_components``. See
``components/hagentd/README.md``.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app.agents import AgentsComponent
from hagent_app.agents.record_retention import RecordRetentionComponent
from hagent_app.agents.retention import AgentRetentionComponent
from hagent_app.backup import BackupComponent, machines
from hagent_app.config import Config
from hagent_app.diagnostics import DiagnosticsComponent
from hagent_app.github import GitHubComponent
from hagent_app.ha import HAClient, StateCache, StatesConfig
from hagent_app.ha_catalog import CatalogComponent
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.harness.kinds import MACHINE
from hagent_app.health import HEALTH_PATH
from hagent_app.http import HttpServer
from hagent_app.ingress import IngressGuard, UiComponent
from hagent_app.ingress.origin import OriginGuard
from hagent_app.login import LOGIN_PATH, LoginComponent
from hagent_app.push import PushComponent
from hagent_app.radio.store import RadioStore
from hagent_app.storage import Database, transaction
from hagent_app.storage.modes import secure_data_folder
from hagent_app.tools import ToolsComponent

if TYPE_CHECKING:
    from hagent_app.settings import SettingsComponent

_LOG = logging.getLogger(__name__)

# The stop budget of the app (TASK-135), counted from the stop signal. The
# watchdog of ``__main__`` ends the process 5 s after it. Podman waits the
# ``StopTimeout`` of ``deploy/standalone/hagent.container``. s6-rc sets no
# limit of its own.
STOP_SECONDS = 15.0
# The most seconds of one component stop. A component that takes longer is
# left behind, so that the database still closes inside the budget.
COMPONENT_STOP_SECONDS = 5.0
# The stop log names the components whose stop took this long or longer.
SLOW_STOP_SECONDS = 0.5


@dataclass(frozen=True, slots=True)
class AppContext:
    """The shared services that each component receives on start."""

    config: Config
    db: Database
    ha: HAClient
    states: StateCache
    installation_id: str


class Component(Protocol):
    """One area of the app with its own start and stop."""

    name: str

    async def start(self, ctx: AppContext) -> None:
        """Start the component. Return when it is ready."""

    async def stop(self) -> None:
        """Stop the component and release its resources."""


def default_components() -> list[Component]:  # noqa: PLR0915 - one wiring list
    """The components that a normal app start runs, in start order.

    Build ``HttpServer`` first, so that each component can add its routes
    before the server starts. Keep ``http`` last in the list: ``App`` then
    starts it after the components that serve its routes, and stops it
    before them.

    ``IngressGuard`` checks the source address of every request (design
    section 6.1), except on the integration link path. ``UiComponent``
    serves the UI files on every path that does not start with ``api/``.
    """
    from hagent_app.chat import ChatComponent  # noqa: PLC0415 - import cycle
    from hagent_app.inputs.component import (  # noqa: PLC0415 - import cycle
        InputsComponent,
    )
    from hagent_app.inspection import InspectComponent  # noqa: PLC0415 - import cycle
    from hagent_app.link import LinkComponent  # noqa: PLC0415 - import cycle
    from hagent_app.machine.chat_api import (  # noqa: PLC0415 - import cycle
        MachineChatApi,
    )
    from hagent_app.machine.chats_api import (  # noqa: PLC0415 - import cycle
        CHATS_TOPIC,
        ChatsApi,
    )
    from hagent_app.machine.component import (  # noqa: PLC0415 - import cycle
        MachineComponent,
    )
    from hagent_app.machine.decisions import (  # noqa: PLC0415 - import cycle
        RequestDecisions,
    )
    from hagent_app.machine.export_control import (  # noqa: PLC0415 - import cycle
        ExportControl,
    )
    from hagent_app.machine.hooks import (  # noqa: PLC0415 - import cycle
        ROUTES as HOOK_ROUTES,
    )
    from hagent_app.machine.inspect_view import (  # noqa: PLC0415 - import cycle
        MachineTraceView,
    )
    from hagent_app.machine.subscriptions_api import (  # noqa: PLC0415 - import cycle
        SubscriptionsApi,
    )
    from hagent_app.machine.trace_api import (  # noqa: PLC0415 - import cycle
        MachineTraceApi,
    )
    from hagent_app.machine.traffic_api import (  # noqa: PLC0415 - import cycle
        TrafficApi,
    )
    from hagent_app.maintenance import RunGate  # noqa: PLC0415 - import cycle
    from hagent_app.maintenance.api import (  # noqa: PLC0415 - import cycle
        MaintenanceApi,
    )
    from hagent_app.maintenance.control import (  # noqa: PLC0415 - import cycle
        COMMAND as MAINTENANCE_COMMAND,
    )
    from hagent_app.maintenance.control import (  # noqa: PLC0415 - import cycle
        MaintenanceControl,
    )
    from hagent_app.maintenance.service import (  # noqa: PLC0415 - import cycle
        Maintenance,
    )
    from hagent_app.maintenance.service import (  # noqa: PLC0415 - import cycle
        Runner as MaintenanceRunner,
    )
    from hagent_app.outputs import OutputsComponent  # noqa: PLC0415 - import cycle
    from hagent_app.outside import OutsideComponent  # noqa: PLC0415 - import cycle
    from hagent_app.peers.component import (  # noqa: PLC0415 - import cycle
        PeersComponent,
    )
    from hagent_app.pins.component import (  # noqa: PLC0415 - import cycle
        PinsComponent,
    )
    from hagent_app.providers import ProvidersComponent  # noqa: PLC0415 - import cycle
    from hagent_app.providers.chat_factory import (  # noqa: PLC0415 - import cycle
        provider_chat_model,
    )
    from hagent_app.rooms.api import RoomsApi  # noqa: PLC0415 - import cycle
    from hagent_app.rooms.component import (  # noqa: PLC0415 - import cycle
        RoomsComponent,
    )
    from hagent_app.router import (  # noqa: PLC0415 - import cycle
        RetryingChatModels,
        RouterComponent,
    )
    from hagent_app.scheduler import SchedulerComponent  # noqa: PLC0415 - import cycle
    from hagent_app.settings import SettingsComponent  # noqa: PLC0415 - import cycle
    from hagent_app.skills.component import (  # noqa: PLC0415 - import cycle
        SkillsComponent,
    )

    http = HttpServer()
    # The integration link connects from HA Core, which is not in the
    # allowed addresses. The guard exempts the link path; the link checks the
    # shared secret. It also exempts the health route, which tells nothing:
    # 127.0.0.1 of the health command is often not an allowed address.
    guard = IngressGuard(exempt_paths=(*LinkComponent.exempt_paths, HEALTH_PATH))
    http.add_middleware(guard.middleware)
    # The Origin and Host check of the API (TASK-210.5): no cross-site
    # request and no DNS rebinding.
    origin = OriginGuard(
        exempt_paths=LinkComponent.exempt_paths, own_scheme_paths=(LOGIN_PATH,)
    )
    http.add_middleware(origin.middleware)
    # The login (TASK-267.1). Each route needs a session, but not these: they
    # check their caller themselves, or they tell nothing (the health route).
    login = LoginComponent(
        open_routes={
            HEALTH_PATH,
            *LinkComponent.exempt_paths,
            *HOOK_ROUTES,
            *OutsideComponent.open_routes,
        }
    )
    http.add_middleware(login.middleware)
    http.add_routes(login.routes())
    # The Web Push notices (TASK-267.4). A device belongs to a login session.
    push = PushComponent(lambda: login.sessions)
    http.add_routes(push.routes())
    settings = SettingsComponent(http.events)
    http.add_routes(settings.routes())
    providers = ProvidersComponent(settings=settings)
    http.add_routes(providers.routes())
    # A new agent takes its daily budget from the settings of its harness
    # (task-20, TASK-208.4).
    agents = AgentsComponent(
        http.events,
        default_budget=lambda kind: settings.harness(kind).agent_daily_budget_usd(),
    )
    # The settings read the harness of an agent from its kind.
    settings.kind_of = agents.kinds
    http.add_routes(agents.routes())
    # TASK-66.11.1: the GitHub App of the installation. It gives the push
    # secret of a machine repository with a remote: an installation token.
    github = GitHubComponent()
    # Bound to the events only: ``inspect_secrets`` reaches this component,
    # and no tool may reach the HTTP server (tests/test_tools_no_writer.py).
    github.on_change = partial(http.events.publish, "github", "updated", "github")
    http.add_routes(github.routes())
    tools = ToolsComponent(http.events)
    # Managed outputs (task-64): the kind output of the self tools, the
    # values of output.set and rule writes, and the user routes.
    outputs = OutputsComponent(http.events)
    tools.outputs = outputs
    http.add_routes(outputs.routes())
    # Managed inputs (TASK-271): entities that an agent defines and that a
    # person changes in HA.
    inputs = InputsComponent(http.events)
    outputs.inputs = inputs.overview
    http.add_routes(inputs.routes())
    # The background prune of the rows of deleted agents and of the machine
    # inbox (TASK-219; TASK-255.3 moved it out of the pipeline harness).
    agent_retention = AgentRetentionComponent(events=http.events)
    # The skill library (task-51.2).
    skills = SkillsComponent(http.events)
    settings.shared_skills = skills.shared_names
    http.add_routes(skills.routes())
    # Messages between peer agents (task-55): the peer tools.
    peers = PeersComponent(agents)
    tools.peers = peers.service
    # Chat models retry a failed request with backoff (design section 18).
    models = RetryingChatModels(
        lambda ref, agent_id: provider_chat_model(providers, ref, agent_id)
    )
    router = RouterComponent(models=models)
    # The output overview reads the required outputs through the harness of
    # each agent (TASK-220).
    outputs.harnesses = router.harnesses
    # "Check again" of a harness asks whether its runtime is bound
    # (TASK-210.10).
    agents.bind_harness_runs(lambda kind: kind in router.harnesses.kinds())
    router.agent_events = http.events
    # The machine harness (TASK-210.3). It binds its runtime to the router
    # only when its availability check passed at start.
    machine_settings = settings.harness(MACHINE.kind)
    machine = MachineComponent(
        router.harnesses,
        default_budget=machine_settings.agent_daily_budget_usd,
        trace_limits=machine_settings.trace_limits,
        refused_networks=machine_settings.egress_refused_networks,
        providers=providers,
        tools=tools,
        events=http.events,
        skills=skills.running,
    )
    # A sandbox origin gets the cookies of the UI host, so it checks the
    # session too (TASK-267.1).
    machine.login = login.enter
    # The people that an agent can name in a message (TASK-267.5).
    machine.people = login.people
    # The background prune of the audit rows and of the chat rows
    # (TASK-66.16).
    record_retention = RecordRetentionComponent(machine_settings.record_retention)
    # The MCP Apps views of a machine agent (TASK-210.5).
    http.add_routes(machine.routes())
    # The New machine agent page (TASK-210.30): the create route, the limits of
    # the machine settings in each save, and the default skills.
    new_agents = machine.new_agent_api(agents)
    http.add_routes(new_agents.routes())
    agents.bind_new_agents(MACHINE.kind, new_agents.create, new_agents.copy)
    # TASK-292.8: the machines that no agent has.
    http.add_routes(machine.unknown_api(agents).routes())
    # TASK-264.2: the image of a new machine agent.
    machine.default_image = machine_settings.default_image
    settings.image_origins = machine.image_origins
    machine.type_budget = machine_settings.daily_budget_usd
    # TASK-241.7: the push secret of the mirror of a machine repository: an
    # installation token of the GitHub App for the one repository of its
    # remote.
    machine.repo_secret = github.push_secret_for
    # TASK-210.40: a change of the refused networks closes the open
    # connections of the egress proxy to an address that they refuse now.
    settings.subscribe(machine.settings_changed)
    machine.default_skills = machine_settings.library_skills_default
    # The check holds the settings only, not the machine component: the
    # checker is in the tool env (test_tools_no_writer.py).
    agents.definition_check.kind_checks[MACHINE.kind] = machine.limit_check
    peers.service.use_router(router)
    # A SendMessage of a machine agent to an agent of another kind becomes a
    # peer invocation (TASK-210.6).
    machine.submit = router.submit
    # The rooms (TASK-268.2). One lock and one count serve the hourly limit of
    # a pair on each path: peer messages, A2A and mentions.
    rooms = RoomsComponent(router, http.events, peers.service.lock)
    machine.peer_lock = peers.service.lock
    machine.rooms = rooms.service
    # The managed outputs of the channel path /outputs (TASK-241.4).
    machine.outputs = outputs
    # The managed inputs of the channel path /inputs, and the way of a change
    # from HA into an inbox (TASK-271).
    machine.inputs = inputs
    inputs.submit = router.submit
    inputs.room = machine.input_refusal
    # The scheduler holds the agent state of the self tools and sees each
    # agent service call, to find own writes (design section 12).
    scheduler = SchedulerComponent(router, tools, http.events)
    scheduler.state_store.outputs = outputs
    tools.calls = scheduler.calls
    # The /subscriptions panel of a machine agent (TASK-210.28): its
    # triggers, and the switch that pauses one.
    http.add_routes(
        SubscriptionsApi(
            machine.db_parts, lambda: scheduler.state_store, scheduler.next_due
        ).routes()
    )

    async def agent_cost(agent_id: str) -> tuple[Decimal, Decimal, datetime]:
        state = await providers.meter.budget_state(agent_id)
        # The start of the day of this spend, also at midnight.
        start = providers.meter.day_start(state.day)
        return state.spent_usd, state.remaining_usd, start

    async def spent_budgets(agent_id: str) -> list[dict[str, Any]]:
        return [b.to_data() for b in await providers.meter.spent_budgets(agent_id)]

    link = LinkComponent(
        http.events,
        router,
        cost=agent_cost,
        outputs=outputs,
        inputs=inputs,
        budgets=spent_budgets,
    )
    http.add_routes(link.routes())
    # TASK-254.2: the radio store keeps the records of the radio tap. It
    # starts before the link and stops after it.
    radio = RadioStore()
    link.radio_sink = radio
    # TASK-254.3: the radio tools and the channel routes read it, and the
    # scheduler runs the radio triggers on its derived events.
    tools.radio = radio
    scheduler.radio = radio
    # TASK-254.4: the live radio streams of the machine channel.
    machine.radio = radio
    outputs.link_state = link.output_state
    # TASK-300: the config files of HA.
    tools.files = link
    machine.files_link = link
    outputs.send_event = link.send_event
    outputs.integration_revision = link.integration_revision
    inputs.integration_revision = link.integration_revision
    # TASK-186: the low credit balance of OpenRouter goes to HA as a repair
    # issue.
    link.credit = lambda: (
        providers.credits.status() if providers.credits is not None else None
    )
    providers.on_credit_change = link.credit_changed
    # TASK-293.12: so does a provider spend above the recorded spend.
    link.spend = providers.spend_status
    providers.on_spend_change = link.spend_changed

    async def installation_budgets() -> list[dict[str, Any]]:
        # TASK-208.6: the spent budgets of the harnesses go to HA as repair
        # issues.
        return [b.to_data() for b in await providers.meter.installation_spent()]

    link.installation_budgets = installation_budgets
    # TASK-210.9: the state of the machine goes to the status sensor.
    link.status = machine.sensor_status

    def output_entity(unique_id: str) -> str | None:
        # The HA entity of a managed output or input, from the last registry snapshot
        # (best effort: the Outputs tab only shows it).
        registry = tools.registry_handle.registry
        snapshot = None if registry is None else registry.last()
        return None if snapshot is None else snapshot.own_entities.get(unique_id)

    outputs.entity_id = output_entity
    inputs.entity_id = output_entity

    def inspect_secrets() -> list[str]:
        # The link secret, the HA access token and every API key.
        # TASK-66.11.1: the private key of the GitHub App and its tokens.
        # TASK-267.4: the private key of Web Push.
        return [
            link.secret,
            *settings.secret_values(),
            *github.secret_values(),
            *push.secret_values(),
        ]

    # The messages between two agents (TASK-268.1). No record and no answer
    # holds a secret that the app knows.
    machine.secrets = inspect_secrets
    http.add_routes(TrafficApi(machine.db_parts, inspect_secrets).routes())
    http.add_routes(RoomsApi(rooms.service, inspect_secrets).routes())

    # The connected programs (TASK-274): OAuth, the MCP endpoint and their page.
    outside = OutsideComponent(
        http.events,
        submit=router.submit,
        cancel=router.cancel,
        machine=machine,
        secrets=inspect_secrets,
    )
    login.followers.append(outside)
    machine.owner = outside.branches.owner
    http.add_routes(outside.routes())

    # The inspect views of the harnesses (TASK-243): the inbox items of
    # machine agents.
    trace_views = (MachineTraceView(),)
    # The inspect area reads the tables of other areas and publishes the
    # invocations change events from the router listeners. Its responses
    # never hold an API key or the link secret.
    inspect_area = InspectComponent(
        http.events,
        tools=tools,
        router=router,
        secrets=inspect_secrets,
        next_due=scheduler.next_due,
        views=trace_views,
    )
    http.add_routes(inspect_area.routes())
    # The chat screen: real chat turns through the router (task-23).
    chat = ChatComponent(router, secrets=inspect_secrets)
    http.add_routes(chat.routes())
    # The pins of chat messages (TASK-158): the pin tools, the reply routes,
    # the notice of a new pin and the HA sensor.
    pins = PinsComponent(chat, http.events)
    tools.pins = pins
    link.pins = pins.link_pins
    pins.targets = settings.pin_targets
    pins.push = push
    http.add_routes(pins.routes())
    # The machine chat (TASK-210.16): the messages and the inbox. A message
    # of a machine agent uses the pin notices; a chat message becomes an
    # inbox item.
    machine.pins = pins
    chat.machine = machine
    pins.machine_unpin = machine.unpin
    http.add_routes(
        MachineChatApi(
            machine,
            chat,
            # Only this object leads to the decisions of the harness
            # requests, which write definitions (TASK-210.17).
            decisions=RequestDecisions(machine, agents.service),
            secrets=inspect_secrets,
        ).routes()
    )
    # The newest message and the unread count of each chat (TASK-267.3).
    http.add_routes(
        ChatsApi(
            machine.db_parts,
            partial(http.events.publish, CHATS_TOPIC, "read"),
            inspect_secrets,
        ).routes()
    )
    # The turns and the traces of machine agents (TASK-210.18).
    http.add_routes(MachineTraceApi(chat, secrets=inspect_secrets).routes())
    catalog = CatalogComponent()
    http.add_routes(catalog.routes())
    ui = UiComponent()
    http.add_routes(ui.routes())
    # The planned shutdown and the maintenance mode (TASK-288). One gate blocks
    # the machines, the model calls and the channel. The component loads the gate
    # before one of them starts, and the runner moves the state on after them.
    maintenance = Maintenance(RunGate(), machine, http.events)
    machine.gate = providers.gate = maintenance.gate
    machine.shutdown = maintenance
    machine.wanted = maintenance.wanted
    machine.seen_running = maintenance.seen_running
    maintenance.added = machine.item_added
    http.add_routes(MaintenanceApi(maintenance, inspect_secrets).routes())
    # The control socket of the export (TASK-135) and of the maintenance mode. It
    # stops late.
    backup = BackupComponent()
    backup.handlers[MAINTENANCE_COMMAND] = MaintenanceControl(maintenance)
    backup.handlers[machines.COMMAND] = ExportControl(machine.export_parts)
    # The stall watch and the memory report (TASK-180). It starts first and
    # stops last, so that the watch sees the start and the stop of the
    # other components.
    diagnostics = DiagnosticsComponent(
        database_warning_mb=settings.database_warning_mb,
        stall_threshold_ms=settings.stall_threshold_ms,
        save_stall_threshold_ms=partial(_save_stall_threshold, settings),
    )
    # TASK-231.1: the stall threshold is a setting, and the event
    # WebSocket carries the pulse of the stall watch.
    settings.when_loaded(diagnostics.apply_stall_threshold)
    settings.subscribe(
        lambda names: (
            diagnostics.apply_stall_threshold()
            if "stall_threshold_ms" in names
            else None
        )
    )
    http.pulse = diagnostics.pulse
    http.pulse_history = diagnostics.pulse_history
    # TASK-219: a large database goes to HA as a repair issue.
    link.database = diagnostics.database_state
    # TASK-303: the true ``last_reported`` of the states.
    link.true_last_reported = settings.true_last_reported
    settings.subscribe(
        lambda names: (
            link.last_reported_changed() if "true_last_reported" in names else None
        )
    )
    diagnostics.radio = link.radio_stats

    def registry_status() -> dict[str, Any] | None:
        registry = tools.registry_handle.registry
        return None if registry is None else registry.status()

    diagnostics.ha_registry = registry_status
    diagnostics.on_database_change = link.database_changed
    http.add_routes(diagnostics.routes())
    return [
        diagnostics,
        backup,
        maintenance,
        settings,
        github,
        providers,
        guard,
        origin,
        login,
        push,
        agents,
        pins,
        outputs,
        inputs,
        record_retention,
        agent_retention,
        tools,
        skills,
        machine,
        router,
        rooms,
        peers,
        scheduler,
        inspect_area,
        chat,
        outside,
        radio,
        link,
        catalog,
        ui,
        MaintenanceRunner(maintenance),
        http,
    ]


async def _save_stall_threshold(settings: SettingsComponent, ms: int) -> None:
    """Store the stall threshold of the old diagnostics key
    ``stall_seconds`` as the setting ``stall_threshold_ms`` (TASK-231.1)."""
    from hagent_app.settings.api import (  # noqa: PLC0415 - import cycle
        apply_settings_change,
    )
    from hagent_app.settings.model import OPERATOR  # noqa: PLC0415 - import cycle

    await apply_settings_change(settings, {"stall_threshold_ms": ms}, OPERATOR)


class App:
    """The hagent app."""

    def __init__(
        self,
        config: Config,
        components: Sequence[Component] | None = None,
        *,
        client: HAClient | None = None,
    ) -> None:
        self.config = config
        self._components = (
            list(components) if components is not None else default_components()
        )
        self._client = client
        self._started: list[Component] = []
        self.ctx: AppContext | None = None
        # The ``time.monotonic`` time of the stop signal. The stop budget
        # counts from it (``__main__`` sets it; else the stop start).
        self.stop_requested_at: float | None = None

    async def start(self, stop: asyncio.Event | None = None) -> AppContext:
        """Start the app. The HA connection continues in the background.

        When ``stop`` is set during the start, the start ends after the
        component that starts now: the stop then has its full budget.
        """
        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        # The data folder and its files are private (``storage/modes.py``).
        secure_data_folder(self.config.data_dir)
        db = await Database.open(self.config.database_path)
        installation_id = await db.run(_installation_id)
        ha = self._client or HAClient(self.config.ha_url, self.config.ha_token)
        states_config = self.config.section("states", StatesConfig)
        states = StateCache(ha, states_config.report_refresh_seconds)
        await states.start()
        await ha.start()
        self.ctx = AppContext(self.config, db, ha, states, installation_id)
        _LOG.info("hagent installation %s started", installation_id)
        # The prerequisite check of each harness (TASK-208.3). The router
        # refuses an agent of an unavailable harness.
        DESCRIPTORS.check(self.config)
        for component in self._components:
            if stop is not None and stop.is_set():
                _LOG.info("the stop signal came during the start")
                break
            await component.start(self.ctx)
            self._started.append(component)
        return self.ctx

    async def stop(self) -> None:
        """Stop the components in reverse order, then the core services.

        The stop keeps to ``STOP_SECONDS`` after the stop signal (TASK-135).
        Each component has ``COMPONENT_STOP_SECONDS`` at most. The app logs a
        component that takes longer and continues with the next one. The
        database closes last, after a checkpoint of its WAL file.
        """
        started = time.monotonic()
        deadline = (self.stop_requested_at or started) + STOP_SECONDS
        slow: list[str] = []
        while self._started:
            component = self._started.pop()
            await self._stop_one(component.name, component.stop(), deadline, slow)
        if self.ctx is not None:
            ctx = self.ctx
            await self._stop_one("states", ctx.states.stop(), deadline, slow)
            await self._stop_one("ha", ctx.ha.stop(), deadline, slow)
            await ctx.db.close()
            self.ctx = None
            _LOG.info(
                "hagent stopped in %.1f s%s",
                time.monotonic() - started,
                f"; slow: {', '.join(slow)}" if slow else "",
            )

    @staticmethod
    async def _stop_one(
        name: str, stop: Awaitable[None], deadline: float, slow: list[str]
    ) -> None:
        """Run one stop step inside its time limit. Log a failure."""
        begin = time.monotonic()
        limit = max(0.1, min(COMPONENT_STOP_SECONDS, deadline - begin))
        timed_out = False
        try:
            async with asyncio.timeout(limit):
                await stop
        except TimeoutError:
            timed_out = True
            _LOG.warning("component %s did not stop in %.1f s", name, limit)
        except Exception:
            _LOG.exception("component %s failed to stop", name)
        took = time.monotonic() - begin
        if timed_out or took >= SLOW_STOP_SECONDS:
            slow.append(f"{name} {took:.1f} s")

    async def run(
        self,
        stop: asyncio.Event,
        after_start: Callable[[AppContext, asyncio.Event], Awaitable[None]]
        | None = None,
    ) -> None:
        """Start the app, wait for ``stop``, then stop the app.

        ``after_start`` runs once after the start, unless the stop signal
        came during the start.
        """
        try:
            ctx = await self.start(stop)
            if after_start is not None and not stop.is_set():
                await after_start(ctx, stop)
            await stop.wait()
        finally:
            await self.stop()


def _installation_id(conn: sqlite3.Connection) -> str:
    """Return the installation ID. Create it on the first start."""
    with transaction(conn):
        row = conn.execute(
            "SELECT value FROM app_info WHERE key = 'installation_id'"
        ).fetchone()
        if row is not None:
            return str(row[0])
        value = uuid.uuid4().hex
        conn.executemany(
            "INSERT INTO app_info (key, value) VALUES (?, ?)",
            [
                ("installation_id", value),
                ("created_at", datetime.now(UTC).isoformat()),
            ],
        )
        return value
