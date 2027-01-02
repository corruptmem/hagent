"""The outer shell of the machine harness as an app component
(TASK-210.3).

At start, the component reads the result of the availability check. When
the check failed, it binds nothing: the router then refuses each machine
agent with ``harness_unavailable`` and the reason of the check. When the
check passed, it writes ``/hagent/bin``, opens the channel of each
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
import functools
import logging
import os
import sqlite3
import time
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import aiohttp
from aiohttp import web

from hagent_app import __version__
from hagent_app.agents import AgentReader
from hagent_app.agents.definition import MachineFields
from hagent_app.common.egress_hosts import IPNetwork, parse_entry
from hagent_app.common.inboxes import DEFAULT_INBOX
from hagent_app.common.people import Person
from hagent_app.config import Config
from hagent_app.ha.config_api import HAConfigApi
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response
from hagent_app.http.events import TEXT_TOPIC
from hagent_app.ingress.client import Clients, parse_networks
from hagent_app.ingress.config import IngressConfig
from hagent_app.ingress.origin import origin_ports, ui_hosts
from hagent_app.login import SessionCheck, check_without_login
from hagent_app.machine import chat_sends, egress_log, ports, states
from hagent_app.machine.a2a import A2a, A2aParts, Submit
from hagent_app.machine.apis import ApiParts, PeerApis
from hagent_app.machine.automations import AutomationParts, Automations
from hagent_app.machine.bodies import Total
from hagent_app.machine.browse import BrowseError, MachineFiles
from hagent_app.machine.browse_api import BrowseApi
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.check import own_config
from hagent_app.machine.client_dir import write_tools
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.config_files import ConfigFileChanges, FileParts
from hagent_app.machine.definition_wake import put_wake
from hagent_app.machine.directory import Directory
from hagent_app.machine.egress import Egress, EgressLimits, HostNetworks
from hagent_app.machine.endpoint import Endpoints
from hagent_app.machine.evidence import note_machine
from hagent_app.machine.export_control import ExportParts
from hagent_app.machine.files import Files, Limits
from hagent_app.machine.grants import HAView, RequestError
from hagent_app.machine.ha_api import HAFailure, HAGateway, HAServices
from hagent_app.machine.harness import INBOX_FULL, Delivery, MachineHarness, item_spec
from hagent_app.machine.header import HeaderLinks
from hagent_app.machine.hold import hold_state, read_hold
from hagent_app.machine.hooks import HookParts, Hooks
from hagent_app.machine.images import WORK_DIR, Image, Images
from hagent_app.machine.inbox import (
    Inbox,
    InboxError,
    Item,
    Load,
    insert_item,
    iso,
    item_id,
    leased,
    limit_hits,
    loads,
)
from hagent_app.machine.incus import IncusClient, IncusError
from hagent_app.machine.journal import MachineLogs
from hagent_app.machine.lifecycle import (
    Found,
    Machine,
    MachineError,
    Machines,
    running_machines,
)
from hagent_app.machine.limit_facts import (
    FIELDS,
    NAMES,
    UNKNOWN_HOST,
    Field,
    Host,
    HostReader,
    limits_by_field,
    most,
    peak_by_field,
    settings_by_field,
    sums,
    use_by_field,
)
from hagent_app.machine.limit_grants import MachineView, for_incus
from hagent_app.machine.limits import LimitCheck, effective, in_incus
from hagent_app.machine.limits import Limits as MachineLimits
from hagent_app.machine.live_texts import text_for_reader
from hagent_app.machine.messages import MessageError, Messages, PinHooks
from hagent_app.machine.metadata import Metadata, egress_facts
from hagent_app.machine.mirror import Mirror
from hagent_app.machine.monitor import MachineMonitor
from hagent_app.machine.new_agent_api import NewAgentApi, NewAgentParts
from hagent_app.machine.note_api import NoteApi
from hagent_app.machine.options import Options, OptionsError
from hagent_app.machine.origin_news import BranchOwner, NewsDesk
from hagent_app.machine.origins import OriginError, SandboxOrigins, admission
from hagent_app.machine.panel_values import PanelValues
from hagent_app.machine.pool import (
    QGROUP_STATUS,
    PoolProblem,
    has_other_limit,
    pool_problems,
    status_problem,
)
from hagent_app.machine.problems import (
    BEHIND_ITEMS,
    START_LOOK_AGE,
    START_LOOK_KEEP,
    EffortChecks,
    Problem,
    behind_problem,
    budget_problems,
    choice_problem,
    disk_problem,
    first_problems,
    inbox_problem,
    kill_problem,
    last_call,
    limit_problems,
    public_remote_problems,
    refused_call,
    restart_problem,
    start_problem,
)
from hagent_app.machine.radio_routes import RadioChannel
from hagent_app.machine.radio_stream import RadioFeed, RadioStreams
from hagent_app.machine.releases import (
    DOWNLOAD_SECONDS,
    MAX_BUNDLE_BYTES,
    TemplateReleases,
)
from hagent_app.machine.repo_api import RepoApi
from hagent_app.machine.repos import MachineRepos, SecretFor
from hagent_app.machine.requests import Requests
from hagent_app.machine.resources import (
    GIB,
    MIB,
    Resource,
    Resources,
    Sample,
    kills_of,
    kills_since,
    read_row,
)
from hagent_app.machine.restores import RESTORE_DIR, MachineRestores
from hagent_app.machine.shutdown_routes import ShutdownPort
from hagent_app.machine.states import (
    OPERATOR,
    Action,
    Failure,
    MachineStatus,
    Record,
    StateRecords,
    caused,
    error_text,
    read_mark,
)
from hagent_app.machine.status_api import StatusApi, StatusParts
from hagent_app.machine.terminal_api import TerminalApi, TerminalParts
from hagent_app.machine.traces import Traces
from hagent_app.machine.traffic import Traffic
from hagent_app.machine.ui import MachineUi
from hagent_app.machine.unknown import UnknownApi, UnknownMachines, agent_rows, deleted
from hagent_app.machine.version_api import VersionApi
from hagent_app.machine.versions import MachineVersions, pending_reverts
from hagent_app.machine.view_routes import ViewParts, ViewRoutes
from hagent_app.machine.views import Views
from hagent_app.maintenance.gate import CODE, TEXT, MaintenanceError, RunGate
from hagent_app.pins import store as pin_store
from hagent_app.providers.meter import HOLD_CHECK_INTERVAL
from hagent_app.providers.prices import to_pusd
from hagent_app.providers.provider_tools import ProviderAccess
from hagent_app.redact import clean
from hagent_app.router.models import MAX_WAITING_INPUTS
from hagent_app.skills.fetch import HttpFetcher
from hagent_app.storage.database import transaction
from hagent_app.tools.basis import Definitions, Grounds

if TYPE_CHECKING:
    from hagent_app.agents import Agent, AgentDefinition
    from hagent_app.agents.component import AgentsComponent
    from hagent_app.app import AppContext
    from hagent_app.ha.config_files import FilesLink
    from hagent_app.harness.interface import HarnessRuntimes
    from hagent_app.http.events import ChangeEvents
    from hagent_app.inputs.component import InputsComponent
    from hagent_app.outputs.component import OutputsComponent
    from hagent_app.providers import ProvidersComponent
    from hagent_app.providers.meter import Meter, SpentBudget
    from hagent_app.providers.relay import ModelRelay
    from hagent_app.rooms.service import RoomService
    from hagent_app.router.models import InvocationRequest
    from hagent_app.skills.service import SkillLibrary
    from hagent_app.storage import Database
    from hagent_app.tools.audit import AuditLog
    from hagent_app.tools.component import ToolsComponent
    from hagent_app.tools.executor import ToolExecutor
    from hagent_app.tools.registry import HARegistry

_LOG = logging.getLogger(__name__)
# The most time that a decision on limits waits for another step of the machine.
LIMITS_WAIT_SECONDS = 15.0
# The scoped name of the refused networks of the egress proxy (TASK-210.40).
REFUSED_NETWORKS = "machine.egress_refused_networks"
# The scoped name of the standard list of developer hosts (TASK-321).
STANDARD_HOSTS = "machine.egress_standard_hosts"

# The time between two log checks of the machine pool.
POOL_CHECK_SECONDS = 3600.0
# The upkeep of the versions: retention, the cap and the scheduled saves.
VERSION_TICK_SECONDS = 3600.0
# The upkeep of the inbox and the messages: deadlines, failed items, idle
# drafts and expired questions (TASK-210.16).
UPKEEP_SECONDS = 5.0
# The check of the sources of ``/hagent/run`` that change with no new definition
# version, for example a skill (design-machine section 3.6).
METADATA_SECONDS = 60.0
# Leave room for a short lease even when a machine operation holds the files.
METADATA_DELIVERY_SECONDS = 2.0
# How often the app compares the machines with the agents (TASK-292.22), the
# longest time between two repairs of one agent, and the repairs at one time.
REPAIR_SECONDS = 60.0
REPAIR_MAX_SECONDS = 900.0
REPAIR_MACHINES = 4
type Repair = Literal["stop", "delete", "start", "limits"]
# The steps that end the work of a machine. They go before the others.
_ENDS: frozenset[Repair] = frozenset({"stop", "delete"})
# The machines that the start of the app converges at one time.
CONVERGE_MACHINES = 4
_monotonic = time.monotonic
# The prune of unused and orphaned attachments.
FILE_PRUNE_SECONDS = 3600.0
FILES_DIR = "machine-files"
# The mirrors of the registered git repositories (TASK-241.7).
MIRROR_DIR = "machine-repos"
# The prune of the spans: the retention and the size limits (TASK-210.18).
TRACE_PRUNE_SECONDS = 3600.0
# How long the chat route waits for the inbox item of a message.
CHAT_ITEM_SECONDS = 10.0
# The change topic of the machine chat: the chat and Inspect read again.
CHAT_TOPIC = "machine_chat"
# The wait of Stop, Start and Restart for another step of the same machine (a
# version, a revert or a start). After it, the operator gets ``busy``.
STEP_WAIT_SECONDS = 5.0


# The cause of a stop for the maintenance mode, in the state records.
MAINTENANCE = "The maintenance mode began"
UNREADABLE = "The app cannot read the definition of the agent"


class MachineComponent:
    """The outer shell. ``harnesses`` is the runtime registry of the router.
    ``default_budget`` reads the setting for ``GET /self``. ``providers``
    serves the model paths, the model list of ``GET /self`` and the budget
    spend; ``tools`` serves the HA paths (TASK-210.4). Without them, those
    paths answer that the service does not run. ``skills`` gives the skill
    library for ``/hagent/run`` (TASK-210.21)."""

    name = "machine"

    def __init__(  # noqa: PLR0913, PLR0915 - the services and the state of the app
        self,
        harnesses: HarnessRuntimes,
        *,
        default_budget: Callable[[], float] | None = None,
        trace_limits: Callable[[], Mapping[str, int]] | None = None,
        refused_networks: Callable[[], Collection[IPNetwork]] = tuple,
        standard_hosts: Callable[[], tuple[str, ...]] = tuple,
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
        self.views: Views | None = None
        self.inbox: Inbox | None = None
        self.messages: Messages | None = None
        self.options: Options | None = None
        # The links in the header of the agent page (TASK-297.5).
        self.header: HeaderLinks | None = None
        self.files: Files | None = None
        # The files on the disk of a machine, for the operator only: no
        # channel service holds it (TASK-210.14).
        self.browse: MachineFiles | None = None
        # The state records, the live values and the log of the machines
        # (TASK-210.9, TASK-210.24, TASK-210.25), for the operator only.
        self.records: StateRecords | None = None
        self.resources: Resources | None = None
        self._host: HostReader | None = None
        self.monitor: MachineMonitor | None = None
        self.logs: MachineLogs | None = None
        self.terminals = TerminalApi(self._terminal_parts)
        # The way of the machines to the web (TASK-210.39).
        self.egress: Egress | None = None
        # The step that runs for a machine now: starting, stopping or
        # restarting, and the tasks of the steps of the operator.
        self._moves: dict[str, str] = {}
        self._steps: dict[str, asyncio.Task[None]] = {}
        # The agents with a step of the operator that waits for the lock.
        self._asked: set[str] = set()
        # The last step that failed, by agent ID: a step of the operator, or a
        # start of the app. It ends when the machine reaches the state.
        self._failed: dict[str, Failure] = {}
        # The limits that Incus did not take (TASK-292.22).
        self._limit_faults: dict[str, Failure] = {}
        # The agents whose last converge failed, and whether it was for a saved
        # change. ``repair`` runs it again.
        self._unsettled: dict[str, bool] = {}
        # The failed repairs of an agent, and the time of the next one.
        self._repairs: dict[tuple[str, Repair], tuple[int, float]] = {}
        # The steps that wait for a repair task, the ones that run, and the tasks.
        self._due: dict[str, Repair] = {}
        self._repairing: dict[str, Repair] = {}
        self._repairers: set[asyncio.Task[None]] = set()
        self._resting: asyncio.Task[None] | None = None
        # The last time that the app saw a spent budget of an agent. Such an
        # agent can stop its reads on purpose (TASK-210.33).
        # The agents whose last known budget was spent, with the start of the
        # next budget day, and the time since which the budget is free again.
        self._spent_until: dict[str, datetime] = {}
        self._free_at: dict[str, datetime] = {}
        # The last look at the journal of an agent that reads nothing: its time, the
        # start of its window and the answer.
        self._start_looks: dict[str, tuple[datetime, datetime, Problem | None]] = {}
        # The last refused call of each agent for each payer: the budget day, the
        # time and the amount. The holds of the meter do not name the agent. They
        # end at a start of the app, as this does.
        self._refusals: dict[tuple[str, str], tuple[str, datetime, int]] = {}
        # The effort caps leave no record in the meter (``_effort_checked``).
        self._efforts = EffortChecks()
        # The work after a start that the app did not make.
        self._after: set[asyncio.Task[None]] = set()
        self._metadata_deliveries: dict[str, asyncio.Task[int | None]] = {}
        # The harness requests of the agents (TASK-210.17). Their decisions
        # are in ``decisions.py``, which only the management API holds.
        self.requests: Requests | None = None
        # The automations of HA (TASK-290). ``RequestDecisions`` approves them.
        self.automations: Automations | None = None
        # The config files of HA (TASK-300). ``RequestDecisions`` approves a change.
        # ``app.py`` sets the link.
        self.config_files: ConfigFileChanges | None = None
        self.files_link: FilesLink | None = None
        # The pin notices and the pin change events (``PinsComponent``).
        # The app binds it; without it a message sends no notice.
        self.pins: PinHooks | None = None
        # The managed outputs of ``/outputs`` (TASK-241.4). The app binds
        # them; without them the channel has no ``/outputs`` routes.
        self.outputs: OutputsComponent | None = None
        # The managed inputs of ``/inputs`` (TASK-271), as for the outputs.
        self.inputs: InputsComponent | None = None
        # The registered git repositories and their push (TASK-241.7).
        # ``repo_secret`` gives the push secret of a remote URL: the app
        # binds the GitHub App. Without it no mirror is pushed.
        self.repos: MachineRepos | None = None
        self.repo_secret: SecretFor | None = None
        # The names of the program behind a branch (TASK-299.2). The app binds it.
        self.owner: BranchOwner = lambda _agent_id, _branch: None
        self._trace_limits = trace_limits
        # The refused networks of the egress proxy (TASK-210.40).
        self._refused_networks = refused_networks
        # The standard list of developer hosts (TASK-321).
        self._standard_hosts = standard_hosts
        self.traces: Traces | None = None
        self.ui: MachineUi | None = None
        self.origins: SandboxOrigins | None = None
        # The session check of the login (TASK-267.1). ``app.py`` sets it.
        self.login: SessionCheck | None = None
        # The people that an agent can name (TASK-267.5). ``app.py`` sets it.
        self.people: Callable[[], Sequence[Person]] = tuple
        # The agent calls over A2A (TASK-210.6), and the submit of the router
        # that the app binds: a SendMessage to an agent of another kind becomes
        # a peer invocation.
        self.a2a: A2a | None = None
        self.submit: Submit | None = None
        # The calls to the api ports of peers (TASK-268.4).
        self.apis: PeerApis | None = None
        # The record of what the agents send to each other (TASK-268.1), and
        # the secrets that it must not hold. ``app.py`` binds them.
        self.traffic: Traffic | None = None
        # The lock of the hourly limit of a pair, one for all paths, and the
        # rooms (TASK-268.2). ``app.py`` sets both.
        self.peer_lock = asyncio.Lock()
        # The gate of the maintenance mode, the planned shutdown for the channel,
        # the note that an agent wants a start, and the news that a machine started
        # while the gate is closed (TASK-288). ``app.py`` binds them.
        self.gate = RunGate()
        self.shutdown: ShutdownPort | None = None
        self.wanted: Callable[[str], Awaitable[bool]] | None = None
        self.seen_running: Callable[[], None] = lambda: None
        self.rooms: RoomService | None = None
        self.secrets: Callable[[], Iterable[str]] = tuple
        # The webhook route of the main HTTP port (TASK-210.6). It keeps the
        # call counts of the ports, so it lives as long as the component.
        self.hooks = Hooks(self._hook_parts)
        self._providers = providers
        self._tools = tools
        self._relay: ModelRelay | None = None
        self.ha: HAGateway | None = None
        self.panel_values: PanelValues | None = None
        self._default_budget = default_budget
        self._incus: IncusClient | None = None
        self.machines: Machines | None = None
        self.versions: MachineVersions | None = None
        self.restores: MachineRestores | None = None
        self.channel: ChannelServer | None = None
        # The radio store that the app binds (TASK-254.4), and the hub of the
        # live radio streams of the channel.
        self.radio: RadioFeed | None = None
        self.radio_streams: RadioStreams | None = None
        # The definition version that each machine agent had at its last
        # converge: a higher one is a definition change (TASK-210.7).
        self._reader: AgentReader | None = None
        self._ha_services: HAServices | None = None
        self._db: Database | None = None
        self._config: MachineConfig | None = None
        self._app_config: Config | None = None
        self._installation_id = ""
        # The machines that no agent has (TASK-292.8).
        self.unknown: UnknownMachines | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._harness: MachineHarness | None = None
        # The images of new machine agents (TASK-264.2). The component holds no
        # agents component: the app passes it to ``new_agent_api``.
        self.images: Images | None = None
        # The check of the limits in each save of a definition. It holds the
        # daily budget of all machine agents together (``type_budget``).
        self.limit_check = LimitCheck()
        self.default_skills: Callable[[], tuple[str, ...]] = tuple
        # The address of the default image (TASK-264.2). The app binds the
        # setting.
        self.default_image: Callable[[], str] = lambda: ""
        # The limits of the machine of each agent at its last converge.
        self._limits: dict[str, MachineLimits] = {}
        # One lock for each agent: each step of one agent runs from end to
        # end before the next. The locks stay: a lock that goes away while
        # a task waits on it lets a second task run beside the first.
        self._agent_locks: dict[str, asyncio.Lock] = {}

    async def start(self, ctx: AppContext) -> None:
        try:
            await self._start(ctx)
        except BaseException:
            # The app stops only components that finished their start.
            await self.stop()
            raise

    async def _start(self, ctx: AppContext) -> None:  # noqa: PLR0915 - one wiring
        self._app_config = ctx.config
        self._installation_id = ctx.installation_id
        reason = DESCRIPTORS.unavailable_reason(MACHINE.kind)
        if reason is not None:
            _LOG.info("the machine harness is unavailable: %s", reason)
            return
        config = own_config(ctx.config, ctx.installation_id)
        self._config = config
        self.limit_check.config = config
        self._db = ctx.db
        self._reader = AgentReader(ctx.db)
        self._incus = IncusClient(config)
        self.machines = Machines(config, self._incus)
        self.machines.gate = self.gate
        self.unknown = UnknownMachines(ctx.db, self.machines, self._agent_lock)
        self.machines.limits_of = self._limits_of
        data_dir = Path(ctx.config.data_dir)
        self.images = Images(
            ctx.db, self._incus, data_dir / WORK_DIR, origins=config.image_origins
        )
        await self.images.load()
        self._metadata = Metadata(
            ctx.db,
            self._reader,
            self._skills,
            self._daily_usd,
            self.images.manifest_of,
            self._standard_hosts,
        )
        self.restores = MachineRestores(
            self._incus, data_dir / RESTORE_DIR, Path(config.pool_dir)
        )
        self.machines.image_of = self._image_of
        self.machines.image_mib_of = self.images.size_mib_of

        def registry() -> HARegistry | None:
            return None if self._tools is None else self._tools.registry

        definitions = Definitions(self._reader, self._events)
        grounds = Grounds(definitions, ctx.ha, registry)
        services = self._ha_services = HAServices(
            reader=self._reader,
            ha=ctx.ha,
            states=ctx.states,
            grounds=grounds,
            executor=self._executor,
            registry=registry,
            audit=lambda: None if self._tools is None else self._tools.audit,
        )
        self.ha = HAGateway(services)
        self.panel_values = PanelValues(
            ctx.db, self.ha, ctx.states, self._events, registry()
        )
        directory = Directory(services, self.ha)
        machines = self.machines
        self.browse = MachineFiles(
            self._incus, machines, self._starting, version_root=self._version_root
        )
        # Each stop and restart ends the reads of the file browser first.
        machines.stopping = self.browse.stopping
        self._host = HostReader(self._incus, config.pool)
        self.resources = Resources(
            ctx.db,
            limits=self._limit_bytes,
            disk=self._disk_use,
            journal=self._memory_kills,
            added=self._resources_told,
            project=config.project,
        )
        self.records = machines.records = StateRecords(
            ctx.db,
            machines.listing,
            metrics=self._incus.metrics,
            events=self._incus.events,
            project=config.project,
            changed=self._state_changed,
            watch=self.resources,
        )
        self.monitor = MachineMonitor(
            self._incus, machines, self._moves.get, manifest_of=self.images.manifest_of
        )
        self.logs = MachineLogs(
            self._incus,
            self._running_machine,
            self._log_days,
            secrets=self._known_secrets,
        )
        self.egress = self._make_egress(
            ctx.db,
            config,
            self._incus,
            ctx.config.port,
            origin_ports(ctx.config.section("ingress", IngressConfig).ui_origins),
        )
        machines.stopped = self.egress.cut
        # The memory of the open requests of all agents together.
        total = Total(config.held_mib * 1024 * 1024)
        self.endpoints = Endpoints(ctx.db, machines.port_path, total)
        self.views = Views(self.endpoints, lambda: self.messages)
        self.header = HeaderLinks(ctx.db, self._publish)
        self.ui = MachineUi(
            ctx.db,
            machines.forward_port,
            machines.unforward_port,
            declared=self._open_origin,
            changed=self.header.changed,
        )
        self.traces = Traces(ctx.db, self._trace_limits, self._publish)
        self.inbox = Inbox(ctx.db, self._publish)
        await self.inbox.end_lost_calls()
        self.messages = Messages(
            ctx.db,
            self.inbox,
            pins=lambda: self.pins,
            publish=self._publish,
            # The app or a test can set it after the start.
            people=lambda: self.people(),  # noqa: PLW0108
            grew=self._grew,
            secrets=self._known_secrets,
            view=self.views.prepare,
        )
        await self.messages.forget_sends()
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
            ctx.db, self._reader, self.messages, self.inbox, self._request_view
        )
        self.requests.machine = self.machine_view
        self.requests.turn = self.limits_turn
        if self._tools is not None:
            self.automations = Automations(
                AutomationParts(
                    reader=self._reader,
                    ha=ctx.ha,
                    states=ctx.states,
                    config=HAConfigApi(ctx.config.ha_url, ctx.config.ha_token),
                    grounds=grounds,
                    audit=self._audit,
                    messages=self.messages,
                    requests=self.requests,
                    count=self._count_ha,
                )
            )
        if self._tools is not None and self.files_link is not None:
            self.config_files = ConfigFileChanges(
                FileParts(
                    reader=self._reader,
                    link=self.files_link,
                    ha=ctx.ha,
                    audit=self._audit,
                    messages=self.messages,
                    requests=self.requests,
                    count=self._count_ha,
                )
            )
        ingress = ctx.config.section("ingress", IngressConfig)
        self.origins = SandboxOrigins(
            ctx.db,
            config,
            admit=admission(
                Clients.of(ingress),
                parse_networks(ingress.allowed_addresses),
                ui_hosts(ctx),
            ),
            session=self.login or check_without_login(ctx.config),
            port_of=self._origin_target,
        )
        self.traffic = Traffic(ctx.db, self.secrets)
        await self.traffic.start()
        self.a2a = A2a(
            A2aParts(
                db=ctx.db,
                reader=self._reader,
                socket_of=machines.port_path,
                ensure=self.ensure,
                submit=lambda: self.submit,
                held=self._kept_off,
                traffic=self.traffic,
                lock=self.peer_lock,
            )
        )
        self.apis = PeerApis(
            ApiParts(
                db=ctx.db,
                reader=self._reader,
                socket_of=machines.port_path,
                held=self._kept_off,
                traffic=self.traffic,
            )
        )
        self.repos = MachineRepos(
            ctx.db,
            Mirror(data_dir / MIRROR_DIR),
            self.browse.reader,
            secret_for=self._repo_secret,
            resting=lambda: self.gate.closed,
            news=NewsDesk(
                self._wake_moved,
                self._redacted,
                self._owner_of,
            ),
        )
        self.repos.releases = TemplateReleases(
            self.repos.origins,
            HttpFetcher(
                max_bytes=MAX_BUNDLE_BYTES,
                timeout=DOWNLOAD_SECONDS,
                origins=config.image_origins,
            ),
            data_dir / WORK_DIR,
            # The app binds ``default_image`` after the start of the parts.
            image=lambda: self.default_image(),  # noqa: PLW0108 - bound later
            started=self._image_address,
        )
        self.versions = MachineVersions(
            ctx.db,
            config,
            machines,
            self._agent_lock,
            agent_on=self._may_start,
            wake=self._wake_reverted,
            woken=self.inbox.added,
            start=self._run_machine,
        )
        self.radio_streams = (
            RadioStreams(
                lambda: self.radio,
                self._reader,
                lambda: None if self._tools is None else self._tools.audit,
            )
            if self._tools is not None
            else None
        )
        self.channel = ChannelServer(
            self._facts,
            ChannelServices(
                relay=self._model_relay,
                ha=self.ha if self._tools is not None else None,
                ha_client=ctx.ha,
                directory=directory if self._tools is not None else None,
                scope=self._scope,
                limits=self.limit_facts,
                budget=self._own_budget,
                ui=self.ui,
                header=self.header,
                traces=self.traces,
                versions=self.versions,
                messages=self.messages,
                inbox=self.inbox,
                before_delivery=self._metadata_before_delivery,
                options=self.options,
                files=self.files,
                requests=self.requests,
                a2a=self.a2a,
                automations=self.automations,
                config_files=self.config_files,
                executor=self._executor,
                apis=self.apis,
                outputs=self.outputs,
                inputs=self.inputs,
                repos=self.repos,
                radio=(
                    RadioChannel(self._reader, self._executor)
                    if self._tools is not None
                    else None
                ),
                radio_streams=self.radio_streams,
                rooms=self.rooms,
                shutdown=self.shutdown,
                agent_on=self._reader.enabled,
                gate=self.gate,
            ),
            total,
        )
        try:
            await asyncio.to_thread(write_tools, config.bin_dir)
            managed = await self.machines.managed()
        except (OSError, aiohttp.ClientError, IncusError, TimeoutError) as err:
            self.unknown = None
            # An Incus fault after the check must not stop the app: the
            # other harnesses go on. The machine harness stays unbound.
            _LOG.exception("the machine harness did not start")
            DESCRIPTORS.mark_unavailable(
                MACHINE.kind,
                f"incus_unreachable: The Incus API failed at app start ({err}).",
            )
            await self._incus.close()
            self._incus = self.machines = self.channel = self.browse = None
            self.images = self.restores = None
            self.records = self.monitor = self.logs = self.egress = None
            self.resources = None
            self.endpoints = self.ui = self.origins = self.a2a = None
            self.views = None
            self.header = None
            self.apis = None
            self.traces = None
            self.versions = None
            self.inbox = self.messages = self.options = None
            self.files = self.requests = self.automations = None
            self.config_files = None
            self.repos = None
            return
        await self.origins.start()
        self._harness = MachineHarness(self)
        self._harnesses.bind(self._harness)
        self._bind_rooms(ctx.db)
        self._tasks = [
            asyncio.create_task(self._reconcile(managed), name="machine-reconcile"),
            asyncio.create_task(self._repair_watch(), name="machine-repair"),
            asyncio.create_task(self._pool_watch(), name="machine-pool"),
            asyncio.create_task(self._trace_upkeep(), name="machine-traces"),
            asyncio.create_task(self._version_upkeep(), name="machine-versions"),
            asyncio.create_task(self._inbox_upkeep(), name="machine-inbox"),
            asyncio.create_task(self._metadata_upkeep(), name="machine-metadata"),
            asyncio.create_task(self.records.run(), name="machine-states"),
            asyncio.create_task(self.records.follow(), name="machine-events"),
            asyncio.create_task(self.egress.run(), name="machine-egress"),
            asyncio.create_task(self.repos.run(), name="machine-repos"),
        ]
        _LOG.info("the machine harness is bound (pool %s)", config.pool)

    def _bind_rooms(self, db: Database) -> None:
        """Connect the news of the rooms with the inbox and the machines
        (TASK-276)."""
        rooms, inbox, harness = self.rooms, self.inbox, self._harness
        if rooms is None or inbox is None or harness is None:
            return
        inbox.room_changed = rooms.activity
        # The program of the next start can be an older one, so it must say again
        # that it can hear.
        self._machines().starting = functools.partial(rooms.forget_hearing, db)
        self._machines().started = functools.partial(rooms.woke, db)
        rooms.deliver = inbox.added
        rooms.wake = harness.wake

    def _make_egress(
        self,
        db: Database,
        config: MachineConfig,
        incus: IncusClient,
        main_port: int,
        ui_ports: Collection[int],
    ) -> Egress:
        # The ports of hagent itself: a machine must not reach them through
        # the proxy (TASK-210.6). The ports of the UI origins count too: a
        # reverse proxy in front of the app can listen there.
        protected = {
            main_port,
            *ui_ports,
            *range(config.origin_port_first, config.origin_port_last + 1),
        }
        return Egress(
            db,
            HostNetworks(incus.host_networks),
            self._today,
            EgressLimits(day_bytes=config.egress_day_gib * 1024**3),
            protected=frozenset(protected),
            refused=self._refused_networks,
            standard=self._standard_hosts,
        )

    def _request_view(self) -> HAView:
        """What the app knows now, for the harness requests."""
        if self.ha is None:
            msg = "the machine harness is not running"
            raise RuntimeError(msg)
        return replace(self.ha.view(), standard_hosts=self._standard_hosts())

    def settings_changed(self, names: Collection[str]) -> None:
        """A settings listener. A change of ``egress_refused_networks``
        (TASK-210.40) or ``egress_standard_hosts`` (TASK-321) closes the open
        connections that the settings do not permit now. New connections read the
        settings at once. The files of the machines get a changed standard list. No
        agent wakes: its definition did not change."""
        if self.egress is None or not {REFUSED_NETWORKS, STANDARD_HOSTS} & set(names):
            return
        steps = [self.egress.check_again()]
        if STANDARD_HOSTS in names:
            steps.append(self.check_metadata(wait=True))
        for step in steps:
            self._run_after(step, "egress-settings")

    def _run_after(self, step: Coroutine[Any, Any, None], name: str) -> None:
        """Run ``step`` in the background, until the stop of the component."""
        task = asyncio.create_task(step, name=name)
        self._after.add(task)
        task.add_done_callback(self._after.discard)

    async def stop(self) -> None:
        try:
            await self._stop()
        finally:
            # The app can cancel a slow stop when its time limit expires.
            if self._incus is not None:
                await self._incus.close()

    async def _stop(self) -> None:
        self._harnesses.unbind(MACHINE.kind)
        tasks = [
            *self._tasks,
            *self._steps.values(),
            *self._after,
            *self._metadata_deliveries.values(),
            *self._repairers,
        ]
        for task in tasks:
            task.cancel()
        # Only the children can ignore cancellation. The app can time out
        # this stop while a child cleans up.
        await asyncio.gather(*tasks, return_exceptions=True)
        for task in tasks:
            if not task.cancelled():
                task.result()
        self._tasks = []
        if self.monitor is not None:
            await self.monitor.close()
        if self._harness is not None:
            await self._harness.close()
            self._harness = None
        if self.panel_values is not None:
            await self.panel_values.close()
        if self.radio_streams is not None:
            await self.radio_streams.stop()
        if self.channel is not None:
            await self.channel.close_all()
        if self.traffic is not None:
            # After the channel: the end of an open call makes a record.
            await self.traffic.close()
        if self.egress is not None:
            await self.egress.close_all()
        if self.repos is not None:
            await self.repos.stop()
        if self.origins is not None:
            await self.origins.stop()
            self.origins = None

    def routes(self) -> list[web.RouteDef]:
        """The management routes of the MCP Apps views (TASK-210.5), of the
        versions (TASK-210.7), of the files (TASK-210.14), of the state and
        the log (TASK-210.24, TASK-210.25), of the machine pool
        (TASK-210.32) and of the terminal (TASK-258)."""
        return [
            *ViewRoutes(
                self._view_parts,
                lambda: None if self._tools is None else self._tools.audit,
                self._known_secrets,
            ).routes(),
            *VersionApi(self._version_parts).routes(),
            *BrowseApi(self._browse_parts).routes(),
            *StatusApi(self._status_parts).routes(),
            *self.terminals.routes(),
            *RepoApi(self._repo_parts).routes(),
            *NoteApi(self._note_parts, self._known_secrets).routes(),
            web.get("/api/machine/pool", self._pool_route),
            # The webhook ports (TASK-210.6): on the main HTTP port, outside
            # /api/.
            *self.hooks.routes(),
        ]

    def _known_secrets(self) -> Iterable[str]:
        """The secrets of now: ``app.py`` binds ``secrets`` after the routes."""
        return self.secrets()

    def _note_parts(self) -> tuple[HAServices, Database] | None:
        if self._ha_services is None or self._db is None:
            return None
        return self._ha_services, self._db

    def _repo_parts(self) -> tuple[AgentReader, MachineRepos] | None:
        if self._reader is None or self.repos is None:
            return None
        return self._reader, self.repos

    def _repo_secret(self) -> SecretFor:
        """The push secret source of the mirrors (TASK-241.7)."""
        bound = self.repo_secret
        if bound is not None:
            return bound

        async def none(_url: str) -> None:
            return None

        return none

    def _hook_parts(self) -> HookParts | None:
        if self._db is None or self._reader is None or self.machines is None:
            return None
        config = self.machines.config
        return HookParts(
            self._db,
            self._reader,
            self.machines.port_path,
            range(config.origin_port_first, config.origin_port_last + 1),
        )

    def db_parts(self) -> tuple[Database, AgentReader] | None:
        """The database and the agent reader, while the harness runs."""
        if self._db is None or self._reader is None:
            return None
        return self._db, self._reader

    def image_origins(self) -> Sequence[str]:
        """The option ``image_origins``: no origin while the harness is off."""
        return () if self._config is None else self._config.image_origins

    def new_agent_api(self, agents: AgentsComponent) -> NewAgentApi:
        """The API of the New machine agent page (TASK-210.30). Only the
        API holds ``agents``: the machine component is in the tool env of
        each agent, and the tools must not reach the agent service
        (``test_tools_no_writer.py``)."""
        return NewAgentApi(functools.partial(self._new_agent_parts, agents))

    def unknown_api(self, agents: AgentsComponent) -> UnknownApi:
        """The API of the machines that no agent has (TASK-292.8). Only the API
        holds ``agents``, as in ``new_agent_api``."""
        return UnknownApi(lambda: self.unknown, agents.service, self._settle)

    def _settle(self, agent_id: str) -> None:
        """Converge the agent in the background."""

        async def run() -> None:
            try:
                await self.converge(agent_id)
            except Exception:
                _LOG.exception("cannot converge the machine of agent %s", agent_id)

        task = asyncio.create_task(run(), name="machine-settle")
        self._after.add(task)
        task.add_done_callback(self._after.discard)

    def _new_agent_parts(self, agents: AgentsComponent) -> NewAgentParts | None:
        if self._reader is None or self._config is None or self.images is None:
            return None

        async def shared() -> list[dict[str, Any]]:
            library = self._skills()
            return [] if library is None else await library.selectable()

        return NewAgentParts(
            config=self._config,
            images=self.images,
            reader=self._reader,
            service=agents.service,
            agent_json=agents.agent_json,
            agent_budget=self._default_budget or (lambda: 0.0),
            type_budget=self.type_budget or (lambda: 0.0),
            default_skills=self.default_skills,
            default_image=self.default_image,
            shared_skills=shared,
        )

    @property
    def type_budget(self) -> Callable[[], float] | None:
        """The daily budget of all machine agents together."""
        return self.limit_check.type_budget

    @type_budget.setter
    def type_budget(self, value: Callable[[], float] | None) -> None:
        self.limit_check.type_budget = value

    def limit_errors(self, definition: AgentDefinition) -> list[dict[str, Any]]:
        """The errors of ``machine.limits`` against the machine settings, and
        of the daily budget against the budget of all machine agents
        (TASK-210.30, ``LimitCheck``)."""
        return self.limit_check(definition)

    def _limits_of(self, agent_id: str) -> MachineLimits:
        found = self._limits.get(agent_id)
        if found is not None:
            return found
        assert self._config is not None  # noqa: S101 - set at start
        return effective(self._config, None)

    def _version_parts(self) -> tuple[AgentReader, MachineVersions] | None:
        if self._reader is None or self.versions is None:
            return None
        return self._reader, self.versions

    async def _image_of(self, agent_id: str) -> Image:
        """The image of a new machine: of its export when a restore brought one
        (TASK-293.20), else the published one of its agent."""
        assert self.restores is not None  # noqa: S101 - set at start
        assert self.images is not None  # noqa: S101 - set at start
        restored = await self.restores.image(agent_id)
        return restored or await self.images.of_agent(agent_id)

    def export_parts(self) -> ExportParts | None:
        """For an export with the machines (``export_control.py``)."""
        if (
            self._db is None
            or self._reader is None
            or self.machines is None
            or self.versions is None
            or self.restores is None
        ):
            return None
        return ExportParts(
            self._reader,
            self.machines,
            self.versions,
            self.restores,
            self._db,
            self._agent_lock,
        )

    async def _version_root(self, agent_id: str, version: str) -> Path | None:
        """The folder of a version for the file browser (TASK-293.18)."""
        if self.versions is None:
            return None
        return await self.versions.folder(agent_id, version)

    def _browse_parts(self) -> tuple[AgentReader, MachineFiles] | None:
        if self._reader is None or self.browse is None:
            return None
        return self._reader, self.browse

    def _status_parts(self) -> StatusParts | None:
        if self._reader is None or self.monitor is None or self.logs is None:
            return None
        return StatusParts(self._reader, self, self.monitor, self.logs, self._audit)

    def _terminal_parts(self) -> TerminalParts | None:
        if self._reader is None or self._incus is None or self.machines is None:
            return None
        audit = None if self._tools is None else self._tools.audit
        return TerminalParts(self._reader, self._incus, self._running_machine, audit)

    def _view_parts(self) -> ViewParts | None:
        if self._reader is None or self.origins is None or self.views is None:
            return None
        return self._reader, self.origins, self.views

    # ------------------------------------------------- MachineRuntime

    async def ensure(self, agent_id: str, reason: str = "The agent has work") -> None:
        """Make the machine run: an invocation or news needs it. The machine of
        an agent that a person turned off a moment ago stays off, and so does a
        machine that the operator stopped: its inbox items wait (TASK-210.25). In
        the maintenance mode, the start waits for the end of the mode."""
        async with self._agent_lock(agent_id):
            if not await self._may_start(agent_id):
                return
            with caused("app", reason):
                await self._run_machine(agent_id)

    # ----------------------------------------- maintenance mode (TASK-288)

    def starting(self) -> set[str]:
        """The agents whose machine starts now."""
        return {
            a for a, move in self._moves.items() if move in {"starting", "restarting"}
        }

    async def instances(self) -> dict[str, str] | None:
        """The machines of hagent that are not off: the agent ID by the name. The
        answer comes from Incus itself, so it also has the machine of a deleted agent
        and a machine with no state record. It leaves out the machines of another
        install. It needs no machine harness. ``None``: no
        Incus is set up, so the app has no socket that it can open. Raise an error when
        Incus gives no list."""
        if self._app_config is None:
            msg = "the machine harness did not start yet"
            raise MachineError(msg)
        config = own_config(self._app_config, self._installation_id)
        if not await asyncio.to_thread(os.access, config.incus_socket, os.W_OK):
            return None
        client = IncusClient(config)
        try:
            return await running_machines(client, config)
        finally:
            await client.close()

    async def resend(self, agent_id: str, item_id: str) -> Item:
        """Send a failed inbox item again, and start the machine for it: the new
        item has no invocation that does it (TASK-293.7)."""
        if self.inbox is None or self._harness is None:
            msg = "the machine harness does not run"
            raise MachineError(msg)
        item = await self.inbox.resend(agent_id, item_id)
        self._harness.wake(agent_id)
        return item

    def item_added(self, agent_id: str) -> None:
        """An item went into the inbox in the transaction of another area."""
        if self.inbox is not None:
            self.inbox.added(agent_id)

    async def rest(self, agent_id: str) -> None:
        """Stop the machine for the maintenance mode, in the normal clean way."""
        async with self._agent_lock(agent_id):
            if not self.gate.closed or self.machines is None:
                return
            with caused("app", MAINTENANCE):
                await self._stop_machine(agent_id)
            await self._cut_drafts(agent_id)

    async def resume(self, agent_id: str) -> None:
        """Start the machine after the end of the maintenance mode."""
        await self.ensure(agent_id, "The maintenance mode ended")

    async def _may_start(self, agent_id: str) -> bool:
        """``_may_run`` for a caller that starts the machine now."""
        while not await self._may_run(agent_id):
            if not await self._want(agent_id):
                return False
        return True

    async def _want(self, agent_id: str) -> bool:
        """Note that the machine must start after the maintenance mode. True: the mode
        ended meanwhile, so the end does not know this wish. Start now."""
        if not await self._agent_on(agent_id) or await self.held(agent_id):
            return False
        if not self.gate.closed:
            return True
        return self.wanted is not None and not await self.wanted(agent_id)

    def delivery(self) -> Delivery | None:
        """The inbox and the messages of the harness (section 7.1)."""
        if self.inbox is None or self.messages is None or self._config is None:
            return None
        seconds = self._config.invocation_seconds
        return Delivery(self.inbox, self.messages, lambda: seconds, peer_port=self.a2a)

    async def input_refusal(self, request: InvocationRequest) -> tuple[str, str] | None:
        """Why the agent cannot get the item of an input change now (code,
        message), or ``None``. The app asks before it takes the change, so that
        HA can show the refusal (TASK-271)."""
        delivery, spec = self.delivery(), item_spec(request, "none")
        if delivery is None or spec is None:
            return "harness_unavailable", "the machine harness does not run"
        if await delivery.inbox.has_input_room(
            request.agent_id, request.inbox, spec.merge_key
        ):
            return None
        return INBOX_FULL, (
            f"{MAX_WAITING_INPUTS} changes wait for the agent, the limit. Try again "
            "when the agent has read them"
        )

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
            # With the labels of now: a later declaration must not change them.
            "chips": declaration.chips(values),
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
            # The chat shows the quote, and a cut secret does not match any more.
            text = text_for_reader(
                str(found.get("text") or ""), found["state"], self._known_secrets()
            )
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

    async def answer_inbox(self, agent_id: str, message_id: str | None) -> str:
        """The inbox of an operator message (section 5.7.6): the inbox of the
        question ``message_id`` that it answers, else ``default``."""
        if message_id is None or self.messages is None:
            return DEFAULT_INBOX
        return await self.messages.question_inbox(agent_id, message_id)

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

    async def sent_message(
        self, agent_id: str, client_id: str
    ) -> dict[str, Any] | None:
        """The answer of the send that made a message with this client ID."""
        if self.inbox is None or self._db is None:
            return None
        db = self._db
        found = await db.run(lambda c: chat_sends.find(c, agent_id, client_id))
        if found is None:
            return None
        ident = None if found.item is None else item_id(found.item)
        if ident is None and found.pending:
            ident = await self.chat_item(found.invocation_id, lambda: False)
        elif ident is None:
            # The delivery ended with no item: the ID is free for a new send.
            await db.run(
                lambda c: chat_sends.release(
                    c, agent_id, client_id, found.invocation_id
                )
            )
            return None
        return {
            "invocation_id": found.invocation_id,
            "item_id": ident,
            "options": found.options,
        }

    def claim_send(
        self, agent_id: str, client_id: str, options: dict[str, Any]
    ) -> Callable[[sqlite3.Connection, str], bool]:
        """The claim of the client ID, for ``RouterComponent.submit``."""
        now = iso(datetime.now(UTC))
        return lambda conn, invocation_id: chat_sends.claim(
            conn, agent_id, client_id, invocation_id, options, now
        )

    def _publish(self, agent_id: str, action: str) -> None:
        """A change of the chat or the inbox: the chat and Inspect read
        again."""
        if self._events is not None:
            self._events.publish(CHAT_TOPIC, action, agent_id, {"agent_id": agent_id})

    def _grew(self, agent_id: str, data: Mapping[str, Any]) -> None:
        if self._events is not None:
            self._events.publish(TEXT_TOPIC, "grew", agent_id, data)

    async def halt(self, agent_id: str) -> None:
        async with self._agent_lock(agent_id):
            with caused("app", "The app stopped the agent"):
                await self._stop_machine(agent_id)
        await self._cut_drafts(agent_id)

    # --------------------------------- state and steps (TASK-210.9, .25)

    async def held(self, agent_id: str) -> bool:
        """The operator stopped the machine. It stays off until the operator
        starts it or turns the agent off."""
        if self._db is None:
            return False
        return await self._db.run(lambda c: states.held(c, agent_id))

    async def _kept_off(self, agent_id: str) -> bool:
        """The machine must not start now: the operator stopped it, or the app is
        in the maintenance mode. A message to it waits in the inbox."""
        return self.gate.closed or await self.held(agent_id)

    async def step(self, agent_id: str, action: Action) -> None:
        """Start a step of the operator: stop, start or restart. It returns
        when the step runs, not when it is done: a machine that does not stop
        takes up to 30 s, then Incus kills it.

        The step holds the lock of the agent. So it never runs at the same
        time as a version, a revert or an update of this machine. After
        ``STEP_WAIT_SECONDS`` the operator gets ``busy``. In the maintenance mode,
        the operator can only stop a machine: it then stays off after the mode."""
        if action != "stop" and self.gate.closed:
            raise ApiError(409, CODE, TEXT)
        if agent_id in self._steps or agent_id in self._asked:
            raise ApiError(409, "busy", "another step of this machine runs now")
        lock = self._agent_lock(agent_id)
        # A second request that waits for the same lock would run the step again
        # after the first one.
        self._asked.add(agent_id)
        try:
            async with asyncio.timeout(STEP_WAIT_SECONDS):
                await lock.acquire()
        except TimeoutError:
            raise ApiError(
                409, "busy", "another step of this machine runs now"
            ) from None
        finally:
            self._asked.discard(agent_id)
        try:
            on = await self._agent_on(agent_id)
            # The database keeps the word of the operator before the step: a
            # stop of the app in the step does not lose it.
            if on and self._db is not None:
                now = datetime.now(UTC)
                await self._db.run(
                    lambda c: states.begin_step(c, agent_id, action, now)
                )
        except BaseException:
            lock.release()
            raise
        if not on:
            lock.release()
            raise ApiError(409, "agent_off", "the agent is turned off")
        self._failed.pop(agent_id, None)
        task = asyncio.create_task(
            self._step(agent_id, action), name=f"machine-step-{agent_id}"
        )
        self._steps[agent_id] = task

        def done(_: asyncio.Task[None]) -> None:
            lock.release()
            del self._steps[agent_id]
            self._moves.pop(agent_id, None)
            self._moved(agent_id)

        task.add_done_callback(done)
        self._moves[agent_id] = {"stop": "stopping", "start": "starting"}.get(
            action, "restarting"
        )
        self._moved(agent_id)

    async def _step(self, agent_id: str, action: Action) -> None:
        try:
            with caused("operator", OPERATOR[action]):
                if action != "start":
                    await self._machines().stop(agent_id)
                    await self._cut_drafts(agent_id)
                if action != "stop":
                    await self._run_machine(agent_id)
        except Exception as err:
            _LOG.exception("%s of the machine of agent %s failed", action, agent_id)
            self._failed[agent_id] = Failure.of(action, err)
            if self.records is not None:
                # The status comes from the last look.
                self.records.poke()
        # A stop of the app cancels this task, so the step stays in the database.
        # The next run of the app then knows who caused the change.
        if self._db is not None:
            await self._db.run(lambda c: states.end_step(c, agent_id))
        if self.rooms is not None:
            # A failed start of the operator ended the hold: the news tries again.
            self.rooms.poke()

    @contextlib.contextmanager
    def _moving(self, agent_id: str, move: str) -> Iterator[None]:
        """The state that the panel shows while this step runs. A step of the
        operator keeps its own."""
        if agent_id in self._moves:
            yield
            return
        self._moves[agent_id] = move
        try:
            yield
        finally:
            del self._moves[agent_id]
            if self.monitor is not None:
                self.monitor.forget(agent_id)

    def _moved(self, agent_id: str) -> None:
        if self.monitor is not None:
            self.monitor.forget(agent_id)
        self._publish(agent_id, "state")

    def _state_changed(self, agent_id: str, found: list[Record]) -> None:
        for record in found:
            if record.kind == "start":
                self._ended(agent_id, running=True)
                if self.gate.closed:
                    self.seen_running()
                if record.cause not in {"operator", "app"}:
                    task = asyncio.create_task(
                        self._started_outside(agent_id),
                        name=f"machine-after-{agent_id}",
                    )
                    self._after.add(task)
                    task.add_done_callback(self._after.discard)
            elif record.kind in {"stop", "crash"}:
                self._ended(agent_id, running=False)
                if self.egress is not None and record.cause not in {"operator", "app"}:
                    self.egress.cut(agent_id)
        self._moved(agent_id)

    def _ended(self, agent_id: str, *, running: bool) -> None:
        """The machine reached a state: the failure that is about it ends."""
        failed = self._failed.get(agent_id)
        if failed is not None and (failed.step != "stop") == running:
            del self._failed[agent_id]

    async def _started_outside(self, agent_id: str) -> None:
        """A program on the host started the machine: do the work after a start."""
        if self.gate.closed:
            # No agent runs in the maintenance mode, also not from the host.
            await self.rest(agent_id)
            return
        async with self._agent_lock(agent_id):
            await self._after_start(agent_id)

    async def _stop_machine(self, agent_id: str) -> None:
        try:
            with self._moving(agent_id, "stopping"):
                await self._machines().stop(agent_id)
        except Exception as err:
            self._failed[agent_id] = Failure.of("stop", err)
            self._moved(agent_id)
            raise
        self._ended(agent_id, running=False)

    async def status(self, agent_id: str, live: str | None = None) -> MachineStatus:
        """The status of a machine, for the status sensor and for the panel
        (``states.status_of``). ``live`` is the state that a panel read now: when
        the last look saw another one, the app looks soon."""
        if self._db is None:
            return MachineStatus("up", held=False, failed=None)

        def read(conn: sqlite3.Connection) -> tuple[states.Mark | None, bool]:
            return states.read_mark(conn, agent_id), states.held(conn, agent_id)

        mark, held = await self._db.run(read)
        runs = mark is not None and mark.running
        if (
            live in {"running", "stopped"}
            and runs != (live == "running")
            and self.records is not None
        ):
            self.records.poke()
        failure = self._failed.get(agent_id)
        step = None if failure is None else failure.step
        status = states.status_of(mark, step, held=held)
        if status.failed is None:
            failure = self._limit_faults.get(agent_id)
        if failure is None:
            return status
        return replace(status, failed=failure.step, error=failure.error)

    async def state_records(
        self, agent_id: str, limit: int, before: int | None
    ) -> list[Record]:
        """The state records of the agent, newest first."""
        if self._db is None:
            return []
        return await self._db.run(lambda c: states.records(c, agent_id, limit, before))

    async def egress_records(
        self, agent_id: str, limit: int, before: int | None, *, refused: bool | None
    ) -> dict[str, Any]:
        """The web requests of the machine, newest first, and the bytes of the
        budget day."""
        db, egress = self._db, self.egress
        if db is None or egress is None:
            return {"items": [], "used_bytes": 0, "limit_bytes": 0}
        await egress.flush()
        day = self._today()

        def read(conn: sqlite3.Connection) -> tuple[list[dict[str, Any]], int]:
            return (
                egress_log.records(conn, agent_id, limit, before, refused=refused),
                egress_log.used_bytes(conn, agent_id, day),
            )

        items, used = await db.run(read)
        return {
            "items": items,
            "used_bytes": used,
            "limit_bytes": egress.limits.day_bytes,
        }

    def _today(self) -> str:
        """The budget day."""
        if self._providers is not None:
            with contextlib.suppress(RuntimeError):
                return self._providers.meter.today()
        return datetime.now(UTC).date().isoformat()

    async def open_ports(self, agent_id: str) -> list[dict[str, Any]]:
        return [] if self.ui is None else await self.ui.ports(agent_id)

    async def header_links(self, agent_id: str) -> list[dict[str, Any]]:
        return [] if self.header is None else await self.header.get(agent_id)

    async def hook_secrets(self, agent_id: str) -> dict[str, dict[str, str]]:
        """How a call shows the secret of each webhook port that has one."""
        return {} if self.ui is None else await self.ui.hook_secrets(agent_id)

    async def origin_port(self, agent_id: str) -> int | None:
        """The port of the sandbox origin of the agent, or ``None`` before the
        app gave one."""
        if self._db is None:
            return None
        row = await self._db.run(
            lambda c: c.execute(
                "SELECT port FROM machine_origins WHERE agent_id = ?", (agent_id,)
            ).fetchone()
        )
        return None if row is None else int(row["port"])

    async def decide_port(
        self, agent_id: str, name: str, seen: Any, *, open_port: bool
    ) -> dict[str, Any]:
        """The opt-in of the operator on a webhook port (TASK-210.6)."""
        if self.ui is None:
            raise ApiError(
                503, "harness_unavailable", "the machine harness does not run"
            )
        return await self.ui.decide(agent_id, name, seen, open_port=open_port)

    async def port_calls(
        self, agent_id: str, kind: str | None, limit: int, before: int | None
    ) -> list[dict[str, Any]]:
        """The records of the webhook and A2A calls of the agent, newest
        first: the calls that it received, and the A2A calls that it sent."""
        if self._db is None:
            return []
        sql = (
            "SELECT * FROM machine_port_calls WHERE (agent_id = ? OR sender_id = ?)"
            " AND (? IS NULL OR kind = ?) AND (? IS NULL OR id < ?)"
            " ORDER BY id DESC LIMIT ?"
        )
        rows = await self._db.run(
            lambda c: c.execute(
                sql, (agent_id, agent_id, kind, kind, before, before, limit)
            ).fetchall()
        )
        return [
            {
                "id": r["id"],
                "kind": r["kind"],
                "at": r["at"],
                "direction": "in" if r["agent_id"] == agent_id else "out",
                "port": r["port"],
                "peer": r["sender_id"] if r["agent_id"] == agent_id else r["agent_id"],
                "method": r["method"],
                "path": r["path"],
                "status": r["status"],
                "code": r["code"],
            }
            for r in rows
        ]

    async def sensor_status(self, agent: Agent) -> str | None:
        """The status of a machine agent that is on, for the status sensor
        (section 13): ``unavailable``, ``stopped``, ``error``, ``running`` (the
        agent works on an item of the inbox ``default``) or ``idle``. ``None``
        for an agent of another harness."""
        if not MACHINE.owns(agent.definition):
            return None
        if self._db is None or self.machines is None:
            return "unavailable"

        status = await self.status(agent.id)
        if status.value != "up":
            return status.value
        now = datetime.now(UTC)
        busy = await self._db.run(lambda c: leased(c, agent.id, now))
        return "running" if busy else "idle"

    # ------------------------------------- the use of the limits (TASK-301)

    def _limit_bytes(
        self, agent_id: str, data: Mapping[str, Any]
    ) -> dict[Resource, float | None]:
        """The limits of the instance ``data``, in bytes and processes."""
        now = in_incus(data, self._machines().image_bytes(agent_id))
        memory, disk = now["memory_mib"], now["disk_gib"]
        return {
            "memory": None if memory is None else memory * MIB,
            "disk": None if disk is None else disk * GIB,
            "processes": now["processes"],
        }

    async def _disk_use(self, agent_id: str) -> int | None:
        """The disk use of the agent in bytes, without the image."""
        machines = self._machines()
        use = await machines.disk_use(agent_id)
        return (
            None if use is None else max(0, use.used - machines.image_bytes(agent_id))
        )

    async def host(self) -> Host:
        """What the host has now, or nothing known."""
        if self._host is None:
            return UNKNOWN_HOST
        try:
            return await self._host.read()
        except (OSError, aiohttp.ClientError, IncusError, TimeoutError) as err:
            _LOG.warning("cannot read the resources of the host: %r", err)
            return UNKNOWN_HOST

    async def machine_view(
        self, agent_id: str, *, live: bool = False
    ) -> MachineView | None:
        """The machine of the agent for a request for limits, or ``None`` while the
        app cannot read it. ``live`` reads the use now and not from the last look:
        a limit goes down next."""
        config, resources = self._config, self.resources
        if self._db is None or config is None or resources is None:
            return None
        machines = self._machines()
        since = datetime.now(UTC) - timedelta(days=1)
        try:
            everything = await machines.everything()
        except (OSError, aiohttp.ClientError, IncusError, TimeoutError) as err:
            _LOG.warning("cannot read the limits of the machines: %r", err)
            return None
        now, host, (row, mark, (day, last)) = await asyncio.gather(
            machines.limits_now(agent_id),
            self.host(),
            self._db.run(
                lambda c: (
                    read_row(c, agent_id),
                    read_mark(c, agent_id),
                    kills_since(c, agent_id, since),
                )
            ),
        )
        if all(value is None for value in now.values()):
            return None
        sample = resources.sample(agent_id)
        if live:
            sample = await self._sample_now(resources, agent_id, everything)
        use = use_by_field(sample)
        return MachineView(
            now=limits_by_field(now),
            settings=settings_by_field(config),
            use=use,
            peak=peak_by_field(row, use),
            host=host,
            sums=sums(
                in_incus(m.item, machines.image_bytes(m.agent_id)) for m in everything
            ),
            kills=kills_of(mark),
            kills_day=day,
            last_kill_at=last,
        )

    async def _sample_now(
        self, resources: Resources, agent_id: str, machines: Iterable[Found]
    ) -> Sample | None:
        """The use directly now, or ``None``."""
        items = (m.item for m in machines if m.agent_id == agent_id and m.named)
        try:
            assert self._incus is not None  # noqa: S101 - it listed the machines
            metrics = await self._incus.metrics()
        except (OSError, aiohttp.ClientError, IncusError, TimeoutError) as err:
            _LOG.warning("cannot read the use of the machines: %r", err)
            return None
        return await resources.measure(
            agent_id, next(items, {}), metrics, datetime.now(UTC)
        )

    async def limit_facts(self, agent_id: str) -> dict[str, Any] | None:
        """``GET /self/limits`` and the limits in the settings of the agent: the
        numbers of this machine, and nothing else about the host."""
        config, resources = self._config, self.resources
        if self._db is None or config is None or resources is None:
            return None
        if await self._own_agent(agent_id) is None:
            return None
        now, host, (row, mark) = await asyncio.gather(
            self._machines().limits_now(agent_id),
            self.host(),
            self._db.run(lambda c: (read_row(c, agent_id), read_mark(c, agent_id))),
        )
        limits = limits_by_field(now)
        can = most(limits, settings_by_field(config), host)
        sample = resources.sample(agent_id)
        use = use_by_field(sample)
        peak = peak_by_field(row, use)
        return {
            "limits": [
                {
                    "resource": NAMES[field][0],
                    "limit": limits[field],
                    "used": use[field],
                    "peak": peak[field],
                    "most": can[field],
                    "unit": NAMES[field][1],
                    "field": field,
                }
                for field in FIELDS
            ],
            "memory_kills": kills_of(mark),
            "last_kill_at": row.kills.last_at,
            "started_at": None if mark is None else mark.started_at,
            "measured_at": None if sample is None else sample.at.isoformat(),
        }

    async def _memory_kills(self, agent_id: str) -> list[bytes] | None:
        return None if self.logs is None else await self.logs.memory_kills(agent_id)

    def _resources_told(self, agent_id: str) -> None:
        if self.inbox is not None:
            self.inbox.added(agent_id)

    async def _running_machine(self, agent_id: str) -> Machine:
        """The machine of the agent if it runs, else the ``BrowseError`` with
        its state."""
        machines = self._machines()
        machine = await machines.find(agent_id)
        state: str = "missing"
        if machine is not None:
            try:
                state = await machines.state(agent_id)
            except IncusError:
                # Incus has no state for a moment while a machine stops.
                state = "stopping"
        if machine is None or state != "running":
            raise BrowseError(
                "machine_not_running",
                "the machine does not run",
                {"state": self._moves.get(agent_id, state)},
            )
        return machine

    def _log_days(self) -> int:
        """The age of the oldest log line: the retention of the traces."""
        return 30 if self.traces is None else self.traces.limits().retention_days

    async def converge(
        self,
        agent_id: str,
        *,
        updated: bool = False,
        at_start: bool = False,
        resting: bool = False,
    ) -> None:
        """Make the machine of ``agent_id`` match the agent as it is now:
        agent deleted, no machine; agent off, machine stopped; agent on, machine
        running. An ID that the database never had changes nothing (TASK-292.8).
        The step reads the agent under the lock of the agent, so a
        later change always wins (review S2, S3).

        A saved change with a higher definition version first saves a
        machine version (design-machine section 11). The save runs before
        the outer shell applies the change to the machine. A turn on or
        off keeps the definition version and saves nothing.

        In the maintenance mode, the machine stays off. A change of the agent
        starts it after the mode, but the start of the app (``at_start``) does
        not. ``resting``: the app started in this mode. When the mode ends
        meanwhile, its end alone starts the machines."""
        if self.channel is not None and not await self._agent_on(agent_id):
            # First, and before the lock: the machine can still run for a minute,
            # and the agent must do nothing more (TASK-292.12).
            await self.channel.cut(agent_id)
        if self.ha is not None:
            # A definition change can change the HA scope at once.
            self.ha.invalidate(agent_id)
        if self.radio_streams is not None:
            # And the radio scope: end the streams that it no longer permits.
            self.radio_streams.recheck(agent_id)
        if self.rooms is not None:
            # The agent can be on again: its news waited.
            self.rooms.poke()
        if self.egress is not None:
            # Before the lock: a step of the machine can hold it for minutes.
            await self.egress.apply(agent_id)
        async with self._agent_lock(agent_id):
            agent = None if self._reader is None else await self._reader.get(agent_id)
            try:
                await self._settle_agent(
                    agent_id, agent, updated=updated, at_start=at_start, resting=resting
                )
            except Exception as err:
                self._note_unsettled(agent_id, agent, err, updated=updated)
                raise
            # In the maintenance mode, an agent that is on still waits for its
            # machine: a start that failed before the mode is not done.
            if agent is None or not agent.enabled or not self.gate.closed:
                self._unsettled.pop(agent_id, None)
                self._failed.pop(agent_id, None)
                self._keep_delay(agent_id, None)
        # Also at the app start: a change just before a stop has no wake yet.
        if agent is not None and MACHINE.owns(agent.definition):
            await self._wake_changed(agent_id, agent.version)

    async def _settle_agent(
        self,
        agent_id: str,
        agent: Agent | None,
        *,
        updated: bool,
        at_start: bool,
        resting: bool,
    ) -> None:
        """The part of ``converge`` under the lock of the agent."""
        if agent is None:
            if self._db is not None and await self._db.run(
                lambda c: deleted(c, agent_id)
            ):
                await self._remove(agent_id)
            elif self._reader is not None and await self._reader.exists(agent_id):
                # The app cannot read its definition (TASK-292.20): the machine
                # must not run, and only a delete removes it.
                await self._keep_off(agent_id, caused("app", UNREADABLE))
            return
        if not MACHINE.owns(agent.definition):
            return
        if self.versions is not None:
            await self.versions.finish_revert(agent_id)
        await self._machines().claim(agent_id)
        if self.repos is not None:
            await self.repos.set_remotes(agent_id, agent.definition.machine.repos)
        if self._config is not None:
            self._limits[agent_id] = effective(
                self._config, agent.definition.machine.limits
            )
            await self._apply_limits(agent_id)
        await self._version_before_change(agent_id, agent.version, updated)
        held = await self.held(agent_id)
        if held and not agent.enabled and self._db is not None:
            await self._db.run(lambda c: states.end_hold(c, agent_id))
        await self._match(agent, held=held, at_start=at_start, resting=resting)

    # ----------------------------------------------------------- repair

    def _note_unsettled(
        self, agent_id: str, agent: Agent | None, err: Exception, *, updated: bool
    ) -> None:
        """Keep a failed converge for ``repair`` and for the status."""
        self._unsettled[agent_id] = updated or self._unsettled.get(agent_id, False)
        if agent is None:
            self._keep_delay(agent_id, "delete")
        else:
            self._keep_delay(agent_id, "start" if agent.enabled else "stop")
        if agent is None:
            # A deleted agent has no page: System health shows its machine.
            if self.unknown is not None:
                self.unknown.faults[agent_id] = error_text(err)
            return
        if agent_id not in self._failed:
            step: Action = "start" if agent.enabled else "stop"
            self._failed[agent_id] = Failure.of(step, err)
        self._moved(agent_id)

    def _keep_delay(self, agent_id: str, step: Repair | None) -> None:
        """The agent wants ``step`` now. The delay of another step of its machine
        ends: a new stop does not wait for the failures of an old start. The
        limits have their own delay."""
        for key in [k for k in self._repairs if k[0] == agent_id]:
            if key[1] not in {step, "limits"}:
                del self._repairs[key]

    async def _repair_watch(self) -> None:
        while True:
            await asyncio.sleep(REPAIR_SECONDS)
            try:
                await self.repair()
            except Exception:
                _LOG.exception("the repair of the machines failed")

    async def repair(self) -> None:
        """Compare the agents with the machines in Incus, and give each step that
        failed to the repair tasks (TASK-292.22). It runs each ``REPAIR_SECONDS``
        and does not wait for the tasks: one slow machine must not hold the next
        look. After each failure of one step, the next try of it waits longer.

        The tasks stop the machine of an agent that is off, delete the machine of
        a deleted agent, and set the limits. They start a machine only when a
        start of the app failed, and never in the maintenance mode. A machine
        that crashed stays off. They skip an agent whose lock is held."""
        if self.machines is None or self._reader is None or self._db is None:
            return
        if self._resting is None or self._resting.done():
            task = asyncio.create_task(self._rest_unknown(), name="machine-unknown")
            self._resting = task
            self._after.add(task)
            task.add_done_callback(self._after.discard)
        found = [
            m for m in await self.machines.everything() if m.named and not m.foreign
        ]
        gone = {a for a, row in (await self._db.run(agent_rows)).items() if row.deleted}
        off = {a.id for a in await self._reader.list_agents() if not a.enabled}
        again = {*self._unsettled, *await self._db.run(pending_reverts)}
        stops = {
            *(a for a, failure in self._failed.items() if failure.step == "stop"),
            *(m.agent_id for m in found if m.running and m.agent_id in off),
            *(again & off),
        }
        # A later line wins. The stops and the deletes come first in the queue.
        due: dict[str, Repair] = {
            **dict.fromkeys(self._limit_faults, "limits"),
            **dict.fromkeys(again, "start"),
            **dict.fromkeys(stops, "stop"),
            **dict.fromkeys({*(m.agent_id for m in found), *again} & gone, "delete"),
        }
        self._due = dict(sorted(due.items(), key=lambda item: item[1] not in _ENDS))
        for agent_id, step in list(self._repairs):
            limits = step == "limits" and agent_id in self._limit_faults
            if due.get(agent_id) != step and not limits:
                del self._repairs[agent_id, step]
        for _ in range(min(len(due), REPAIR_MACHINES - len(self._repairers))):
            task = asyncio.create_task(self._repair_next(), name="machine-repair-one")
            self._repairers.add(task)
            task.add_done_callback(self._repairers.discard)

    async def _repair_next(self) -> None:
        """One of the ``REPAIR_MACHINES`` tasks: it works until no step waits."""
        while (job := self._next_due()) is not None:
            agent_id, step = job
            self._repairing[agent_id] = step
            try:
                await self._repair_agent(agent_id, step)
            finally:
                del self._repairing[agent_id]

    def _next_due(self) -> tuple[str, Repair] | None:
        """The next step. The starts and the limits take at most half of the tasks,
        so a stop or a delete does not wait for them."""
        others = sum(step not in _ENDS for step in self._repairing.values())
        for agent_id, step in self._due.items():
            if agent_id not in self._repairing and (
                step in _ENDS or others < REPAIR_MACHINES // 2
            ):
                del self._due[agent_id]
                return agent_id, step
        return None

    async def _repair_agent(self, agent_id: str, step: Repair) -> None:
        after = self._repairs.get((agent_id, step), (0, 0.0))[1]
        lock = self._agent_lock(agent_id)
        if lock.locked() or _monotonic() < after:
            return
        try:
            if step == "limits":
                async with lock:
                    await self._apply_limits(agent_id)
            else:
                await self.converge(
                    agent_id,
                    updated=self._unsettled.get(agent_id, False),
                    at_start=True,
                )
        except Exception as err:
            _LOG.warning(
                "the repair of the machine of agent %s failed: %s",
                agent_id,
                error_text(err),
            )
            self._repair_later(agent_id, step)
        else:
            if step == "limits" and agent_id in self._limit_faults:
                self._repair_later(agent_id, step)
            else:
                self._repairs.pop((agent_id, step), None)

    def _repair_later(self, agent_id: str, step: Repair) -> None:
        failures = self._repairs.get((agent_id, step), (0, 0.0))[0]
        wait = min(REPAIR_SECONDS * 2**failures, REPAIR_MAX_SECONDS)
        self._repairs[agent_id, step] = (failures + 1, _monotonic() + wait)

    # ---------------------------------------------------------- helpers

    async def _match(
        self, agent: Agent, *, held: bool, at_start: bool, resting: bool
    ) -> None:
        """Start or stop the machine, as ``converge`` says."""
        on = agent.enabled and not held
        if on and at_start:
            start = not self.gate.closed and not resting
        else:
            start = on and await self._may_start(agent.id)
        if start:
            with caused("app", "The agent is on"):
                await self._run_machine(agent.id)
        elif not on or self.gate.closed:
            if not agent.enabled:
                cause = caused("app", "The agent is off")
            elif held:
                cause = caused("operator", OPERATOR["stop"])
            else:
                cause = caused("app", MAINTENANCE)
            await self._keep_off(agent.id, cause)

    async def _keep_off(
        self, agent_id: str, cause: contextlib.AbstractContextManager[None]
    ) -> None:
        """Stop the machine of an agent that must not run now."""
        if await self._machines().get(agent_id) is None:
            return
        await self._open_channel(agent_id)
        with cause:
            await self._stop_machine(agent_id)
        await self._cut_drafts(agent_id)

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
        return self._reader is not None and await self._reader.enabled(agent_id)

    async def _may_run(self, agent_id: str) -> bool:
        """The agent is on, the operator did not stop its machine, and the app is
        not in the maintenance mode."""
        return await self._agent_on(agent_id) and not await self._kept_off(agent_id)

    async def _starting(self, agent_id: str) -> bool:
        """A step of the outer shell runs for an agent that is on: its
        machine starts. It looks at the lock and does not take it."""
        lock = self._agent_locks.get(agent_id)
        return lock is not None and lock.locked() and await self._may_run(agent_id)

    async def _after_start(self, agent_id: str) -> None:
        """The work after each start, whoever started the machine. The caller
        holds the lock of the agent. A restore brings back the port devices of
        the version, so the declared ports can be missing. A fault here does not
        make the start a failure: the next start tries again."""
        if self.ui is None:
            return
        try:
            modes = await self.ui.restore_ports(
                agent_id, self._machines().forward_missing
            )
        except Exception:
            _LOG.exception("cannot forward the ports of agent %s again", agent_id)
            return
        if modes:
            _LOG.info(
                "forwarded the ports of agent %s again: %s", agent_id, ", ".join(modes)
            )

    async def _origin_target(
        self, agent_id: str, name: str
    ) -> tuple[str, ports.Port] | None:
        """The socket and the row of the ui or api port ``name`` of the agent,
        for its sandbox origin (TASK-210.6)."""
        if self._db is None or self.machines is None:
            return None
        found = await self._db.run(lambda c: ports.named(c, agent_id, name))
        if found is None or found.mode not in {"ui", "api"}:
            return None
        return self.machines.port_path(agent_id, found.key), found

    async def _open_origin(self, agent_id: str) -> None:
        """Open the sandbox origin of the agent after a declaration of a ui or
        api port (TASK-210.6). A fault does not undo the declaration: the
        status panel shows no link until the origin opens."""
        if self.origins is None:
            return
        try:
            await self.origins.port(agent_id)
        except OriginError:
            _LOG.exception("no sandbox origin for agent %s", agent_id)

    def _wake_reverted(
        self, conn: sqlite3.Connection, agent_id: str, event: dict[str, Any]
    ) -> None:
        """The ``wake`` item with the ``reverted`` event (section 11), in the
        transaction of the end of the revert. The inbox keeps it until the agent
        acks it. It goes in also at the limit: the agent must know."""
        if self.inbox is None:
            msg = "the machine harness is not running"
            raise RuntimeError(msg)
        insert_item(
            conn,
            agent_id,
            "wake",
            "revert",
            f"Reverted to version {event['version']}",
            event,
            now=self.inbox.now(),
            over_limit=True,
        )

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

    async def _wake_moved(self, agent_id: str, event: dict[str, Any]) -> bool:
        """The ``wake`` item with the ``origin_moved`` event (``origin_news.py``).
        False: the inbox is full, or the app stops."""
        inbox, db = self.inbox, self._db
        if inbox is None or db is None:
            return False
        text = f"The origin of {event['repository']} moved"
        now = inbox.now()

        def put(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                insert_item(conn, agent_id, "wake", "app", text, event, now=now)

        try:
            await db.run(put)
        except InboxError as err:
            _LOG.warning("no message about the origin of agent %s: %s", agent_id, err)
            return False
        inbox.added(agent_id)
        return True

    async def _image_address(self, agent_id: str) -> tuple[str, str] | None:
        """The address of the image that the agent started from, and of its file."""
        found = None if self.images is None else await self.images.record(agent_id)
        return None if found is None else (found.source.address, found.source.url)

    def _owner_of(self, agent_id: str, branch: str) -> Mapping[str, str] | None:
        # The app binds ``owner`` after the start of the parts.
        return self.owner(agent_id, branch)

    def _redacted(self, text: str) -> str:
        return clean(text, [*self.secrets()])

    async def _cut_drafts(self, agent_id: str) -> None:
        """A machine that stops leaves no open draft (section 5.7.2)."""
        if self.messages is not None:
            await self.messages.cut_drafts(agent_id)

    def _audit(self) -> AuditLog | None:
        return None if self._tools is None else self._tools.audit

    def _count_ha(self, agent_id: str) -> None:
        """Count one HA call of the automation paths, with the other ones."""
        if self.ha is None:
            raise RequestError("ha_unavailable", "the machine harness does not run")
        try:
            self.ha.count(agent_id)
        except HAFailure as err:
            raise RequestError(err.code, err.message) from None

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
                if self.automations is not None:
                    await self.automations.settle()
                if self.config_files is not None:
                    await self.config_files.settle()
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
        """Retention, the cap and the scheduled versions of the machine of each
        agent, once an hour."""
        while True:
            await asyncio.sleep(VERSION_TICK_SECONDS)
            await self.check_versions()

    async def check_versions(self) -> None:
        """One round of ``_version_upkeep``. A machine that no agent has keeps
        all its versions (TASK-292.8)."""
        if self.versions is None or self.machines is None or self._reader is None:
            return
        try:
            managed = set((await self.machines.managed()).values())
        except OSError, aiohttp.ClientError, IncusError, TimeoutError:
            _LOG.exception("the version upkeep cannot list the machines")
            return
        agents = await self._reader.list_agents()
        await self.versions.tick([a.id for a in agents if a.id in managed])

    def _agent_lock(self, agent_id: str) -> asyncio.Lock:
        return self._agent_locks.setdefault(agent_id, asyncio.Lock())

    def _daily_usd(self, definition: AgentDefinition) -> float | None:
        """The daily budget: of the definition, else of the settings."""
        daily = definition.budget.daily_usd
        if daily is None and self._default_budget is not None:
            return self._default_budget()
        return daily

    async def _metadata_before_delivery(self, agent_id: str) -> None:
        """An item delivered after a save sees at least that definition version."""
        if self._metadata is None or self._reader is None:
            return
        try:
            async with asyncio.timeout(METADATA_DELIVERY_SECONDS):
                await self._ensure_delivery_metadata(
                    agent_id, self._metadata, self._reader
                )
        except TimeoutError:
            _LOG.warning(
                "delivering an item to agent %s before its metadata update", agent_id
            )
        except Exception:
            _LOG.exception(
                "cannot check the metadata before delivery to agent %s", agent_id
            )

    async def _ensure_delivery_metadata(
        self, agent_id: str, metadata: Metadata, reader: AgentReader
    ) -> None:
        agent = await reader.get(agent_id)
        if agent is None or not MACHINE.owns(agent.definition):
            return
        folder = Path(self._machines().paths(agent_id).meta_dir)
        if await metadata.has_version(folder, agent.version):
            return
        while True:
            work = self._metadata_deliveries.get(agent_id)
            if work is None or work.done():
                work = asyncio.create_task(
                    self._write_delivery_metadata(agent_id, folder)
                )
                self._metadata_deliveries[agent_id] = work
                work.add_done_callback(
                    functools.partial(self._delivery_metadata_done, agent_id)
                )
            # A caller that runs out of time leaves the write to finish under
            # the lock. Another delivery can wait for that same write.
            version = await asyncio.shield(work)
            if version is None or version >= agent.version:
                return

    def _delivery_metadata_done(
        self, agent_id: str, work: asyncio.Task[int | None]
    ) -> None:
        if self._metadata_deliveries.get(agent_id) is work:
            del self._metadata_deliveries[agent_id]

    async def _write_delivery_metadata(self, agent_id: str, folder: Path) -> int | None:
        """The channel already belongs to this install. The lifecycle lock keeps
        a removal from deleting the directory while the app writes the set."""
        if self._metadata is None or self._reader is None:
            return None
        try:
            async with self._agent_lock(agent_id):
                agent = await self._reader.get(agent_id)
                if agent is None or not MACHINE.owns(agent.definition):
                    return None
                # The channel opens after the app has made the host directory.
                # A read never needs to ask Incus or create a directory.
                await self._metadata.refresh(agent, folder)
                return agent.version
        except Exception:
            _LOG.exception(
                "cannot write the metadata files before delivery to agent %s", agent_id
            )
            return None

    async def _refresh_metadata(self, agent_id: str) -> None:
        """Make the files of ``/hagent/run`` match the agent (section 3.6). The
        caller holds the lock of the agent. An error keeps the old files,
        and the next check tries again: the machine runs in any case. The files
        are on the host, so Incus does not protect the ones of another install:
        look at the machine first."""
        if self._metadata is None or self._reader is None:
            return
        try:
            agent = await self._reader.get(agent_id)
            if agent is None or not MACHINE.owns(agent.definition):
                return
            await self._machines().check_own(agent_id)
            folder = self._machines().prepare_metadata(agent_id)
            await self._metadata.refresh(agent, folder)
        except MachineError as err:
            _LOG.debug("no metadata files for agent %s: %s", agent_id, err)
        except Exception:
            _LOG.exception("cannot write the metadata files of agent %s", agent_id)

    async def _mount_metadata(self, agent_id: str) -> None:
        try:
            if await self._machines().mount_metadata(agent_id):
                _LOG.info(
                    "added the folders below /hagent to the machine of agent %s",
                    agent_id,
                )
        except MachineError:
            raise
        except Exception:
            _LOG.exception(
                "cannot add the folders below /hagent to the machine of agent %s",
                agent_id,
            )

    async def _add_egress(self, agent_id: str) -> None:
        """A fault here does not stop the machine: it only has no web."""
        try:
            if await self._machines().add_egress(agent_id):
                _LOG.info("added the egress proxy to the machine of %s", agent_id)
        except Exception:
            _LOG.exception("cannot add the egress proxy to the machine of %s", agent_id)

    async def _metadata_upkeep(self) -> None:
        """Check the files of each agent that is on, every
        ``METADATA_SECONDS``."""
        while True:
            await asyncio.sleep(METADATA_SECONDS)
            await self.check_metadata()

    async def check_metadata(self, *, wait: bool = False) -> None:
        """One check of ``_metadata_upkeep``. It skips an agent with a held
        lock: a long Incus operation of one machine must not delay the
        others. The next check sees that agent again. With ``wait``, a task of its
        own waits for that lock and then reads the newest state (TASK-321)."""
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
            if not lock.locked():
                await self._refresh_when_free(agent.id)
            elif wait:
                self._run_after(self._refresh_when_free(agent.id), "metadata")

    async def _refresh_when_free(self, agent_id: str) -> None:
        async with self._agent_lock(agent_id):
            await self._refresh_metadata(agent_id)

    async def _run_machine(self, agent_id: str) -> None:
        """Make the machine run. The caller holds the lock of the agent."""
        try:
            with self._moving(agent_id, "starting"):
                await self._make_run(agent_id)
        except MaintenanceError:
            # The mode began after the caller asked: the start waits for its end.
            if await self._want(agent_id):
                await self._run_machine(agent_id)
        except (
            OSError,
            aiohttp.ClientError,
            IncusError,
            MachineError,
            TimeoutError,
        ) as err:
            self._failed[agent_id] = Failure.of("start", err)
            # A start that fails gives no record, so nothing else tells the
            # sensor and the panel.
            self._moved(agent_id)
            raise

    async def _apply_limits(self, agent_id: str) -> None:
        """Give an existing machine the new limits of its agent. A fault here
        does not stop the converge: the status shows it, and ``repair`` tries
        again."""
        machines = self._machines()
        try:
            # ``get`` also reads whether the reserve of a full disk is in use.
            if await machines.get(agent_id) is not None:
                await machines.apply_limits(agent_id)
        except (
            OSError,
            aiohttp.ClientError,
            IncusError,
            MachineError,
            TimeoutError,
        ) as err:
            _LOG.exception("cannot set the limits of the machine of %s", agent_id)
            self._limit_faults[agent_id] = Failure.of("limits", err)
            self._moved(agent_id)
        else:
            if self._limit_faults.pop(agent_id, None) is not None:
                self._moved(agent_id)

    @contextlib.asynccontextmanager
    async def limits_turn(self, agent_id: str) -> AsyncIterator[None]:
        """The lock of the agent for a decision on its limits. Raise
        ``RequestError`` when another step has it for long."""
        lock = self._agent_lock(agent_id)
        try:
            async with asyncio.timeout(LIMITS_WAIT_SECONDS):
                await lock.acquire()
        except TimeoutError:
            msg = "the app works on the machine now; try again"
            raise RequestError("conflict", msg) from None
        try:
            yield
        finally:
            lock.release()

    async def write_limits(
        self,
        agent_id: str,
        definitions: tuple[AgentDefinition, AgentDefinition],
        expected: Mapping[Field, float],
        values: Mapping[Field, float],
    ) -> None:
        """Give Incus the limits of a decision that the caller then saves.
        ``definitions`` are the one before the decision and the one after it. The
        caller has ``limits_turn``. Raise ``RequestError``."""
        if self._config is None:
            msg = "the machine harness does not run"
            raise RequestError("machine_unavailable", msg)
        old, new = (effective(self._config, d.machine.limits) for d in definitions)
        try:
            await self._machines().set_limits(
                agent_id, for_incus(expected), for_incus(values), (old, new)
            )
        except MachineError as err:
            msg = f"{err}. The app saved nothing; look at the request again"
            raise RequestError("conflict", msg) from err
        except (OSError, aiohttp.ClientError, IncusError, TimeoutError) as err:
            _LOG.warning("Incus did not set the limits of %s: %r", agent_id, err)
            msg = (
                "Incus did not confirm the new limits, and the app saved nothing. Look"
                " at the limits of the machine and try again"
            )
            raise RequestError("machine_unavailable", msg) from err

    async def limits_saved(self, agent_id: str) -> None:
        """The decision of ``write_limits`` is in the database: Incus keeps only its
        wanted limits. A fault here changes no limit, and ``repair`` tries again."""
        agent = await self._own_agent(agent_id)
        if agent is not None and self._config is not None:
            self._limits[agent_id] = effective(
                self._config, agent.definition.machine.limits
            )
            await self._apply_limits(agent_id)

    async def _make_run(self, agent_id: str) -> None:
        machines = self._machines()
        if self.versions is not None:
            await self.versions.finish_revert(agent_id)
        await self._refresh_metadata(agent_id)
        machine = await machines.provision(agent_id)
        await self._note_machine(agent_id)
        await self._mount_metadata(agent_id)
        await self._open_channel(agent_id)
        await self._add_egress(agent_id)
        result = await machines.start(agent_id)
        # Not before: Incus can take back a machine whose create fails late.
        if self.restores is not None:
            await self.restores.finish(agent_id, machine.name)
        self._ended(agent_id, running=True)
        await self._after_start(agent_id)
        if result.grew:
            _LOG.warning(
                "the disk of the machine of agent %s is full; the reserve is in use",
                agent_id,
            )

    async def _note_machine(self, agent_id: str) -> None:
        """The database knows of the machine before the agent can write to it
        (``evidence.py``)."""
        if self._db is None:
            return
        try:
            await self._db.run(lambda c: note_machine(c, agent_id))
        except sqlite3.Error as err:
            msg = f"the app cannot note the machine in its database: {err}"
            raise MachineError(msg) from err

    async def _remove(self, agent_id: str) -> None:
        if self.channel is not None:
            await self.channel.close(agent_id)
        if self.egress is not None:
            await self.egress.close(agent_id)
        # The store deleted the origin row with the agent: free its port
        # for the next agent (TASK-210.5).
        if self.origins is not None:
            await self.origins.close(agent_id)
        machines = self._machines()
        await machines.remove(agent_id)
        self._failed.pop(agent_id, None)
        self._limit_faults.pop(agent_id, None)
        self._limits.pop(agent_id, None)
        if self.repos is not None:
            await self.repos.forget(agent_id)
        if self.restores is not None:
            await self.restores.forget(agent_id)
        if self.images is not None:
            self.images.forget(agent_id)
            await self._clean_images()
        if self._metadata is not None:
            self._metadata.forget(Path(machines.paths(agent_id).meta_dir))
        if self.unknown is not None:
            self.unknown.faults.pop(agent_id, None)

    async def _reconcile(self, managed: dict[str, str]) -> None:
        """At start, converge each machine agent and each machine of the
        install. A machine agent made or changed while the harness was
        unbound gets its machine now; the machine of a deleted agent goes
        (review S2). A machine that no agent ever had stops and stays
        (TASK-292.8). It runs as a task: an image unpack must not hold the
        app start.

        A machine that runs gets its channel first, and the agents do not wait
        for each other (TASK-292.34). At most ``CONVERGE_MACHINES`` machines
        start at the same time."""
        if self._reader is None:
            return
        agents = [
            a.id for a in await self._reader.list_agents() if MACHINE.owns(a.definition)
        ]
        resting = self.gate.closed
        room = asyncio.Semaphore(CONVERGE_MACHINES)

        async def one(agent_id: str) -> None:
            try:
                await self._open_early(agent_id)
            except Exception:
                _LOG.exception("cannot open the channel of agent %s yet", agent_id)
            async with room:
                try:
                    await self.converge(agent_id, at_start=True, resting=resting)
                except Exception:
                    _LOG.exception("cannot converge the machine of agent %s", agent_id)

        # A group: the stop of the app ends each of them.
        async with asyncio.TaskGroup() as group:
            for agent_id in dict.fromkeys([*agents, *managed.values()]):
                group.create_task(one(agent_id))
        await self._rest_unknown()
        await self._clean_images()

    async def _open_early(self, agent_id: str) -> None:
        """Open the channel of a machine that runs, before the steps that can take
        long. A machine that does not run gets it at its start: the inbox counts
        the time that an agent does not read from the moment of the open."""
        if self._db is None or self.gate.closed:
            return
        async with self._agent_lock(agent_id):
            if (
                await self._agent_on(agent_id)
                and agent_id not in await self._db.run(pending_reverts)
                and await self._machines().state(agent_id) == "running"
            ):
                await self._open_channel(agent_id)

    async def _rest_unknown(self) -> None:
        if self.unknown is None:
            return
        try:
            await self.unknown.rest()
        except Exception:
            _LOG.exception("cannot look for machines that no agent has")

    async def _clean_images(self) -> None:
        """Remove the unused images of hagent. A fault stops nothing: the next
        delete of an agent or start of the app tries again."""
        if self.images is None:
            return
        try:
            await self.images.clean_up()
        except Exception:
            _LOG.exception("cannot remove the unused machine images")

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
        fresh = not self.channel.is_open(agent_id)
        await self.channel.open(
            agent_id, Path(machine.paths.channel_socket), machine.idmap_base
        )
        if self.egress is not None:
            await self.egress.open(
                agent_id, Path(machine.paths.egress_socket), machine.idmap_base
            )
        if fresh and self.inbox is not None:
            self.inbox.opened(agent_id)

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
            self._relay.on_budget_refused = self._budget_refused
            self._relay.effort_cap = self._effort_cap
            self._relay.provider_access = self._provider_access
            self._relay.on_effort_checked = self._effort_checked
        return self._relay

    async def _machine_fields(self, agent_id: str) -> MachineFields:
        """The current definition of the agent of the socket, for each model call."""
        agent = None if self._reader is None else await self._reader.get(agent_id)
        if agent is None or not MACHINE.owns(agent.definition):
            msg = "the machine agent is not available"
            raise RuntimeError(msg)
        return agent.definition.machine

    async def _effort_cap(self, agent_id: str, key: str) -> str | None:
        return (await self._machine_fields(agent_id)).effort_caps.get(key)

    async def _provider_access(self, agent_id: str) -> ProviderAccess:
        fields = await self._machine_fields(agent_id)
        return ProviderAccess(
            frozenset(fields.provider_tools),
            tuple(
                map(
                    parse_entry,
                    fields.reach(datetime.now(UTC), self._standard_hosts()),
                )
            ),
        )

    def _effort_checked(self, agent_id: str, key: str, cause: str | None) -> None:
        """The relay compared a call of the agent with the effort cap of ``key``."""
        self._efforts.add(agent_id, key, cause, datetime.now(UTC))

    async def _saved_model(self, agent_id: str) -> sqlite3.Row | None:
        """The model and the effort from before TASK-247, or ``None``."""
        if self._db is None:
            return None
        row: sqlite3.Row | None = await self._db.run(
            lambda c: c.execute(
                "SELECT model_key, effort FROM machine_legacy_models"
                " WHERE agent_id = ?",
                (agent_id,),
            ).fetchone()
        )
        return row

    async def model_facts(
        self, agent: Agent, *, spent: bool | None = None
    ) -> dict[str, Any]:
        """The allowed models plus the compatibility fields for older images."""
        if spent is None:
            spent = bool(
                (await self._budget(agent.id, agent.definition.budget.daily_usd)).get(
                    "spent"
                )
            )
        saved = await self._saved_model(agent.id)
        previous = saved["model_key"] if saved else None
        relay = self._model_relay()
        keys = relay.allowed_keys(MACHINE.kind, previous) if relay else []
        key = previous or (keys[0] if keys else "")
        problem = (
            relay.model_problem(key, agent.id)
            if relay
            else "the model providers of the app have not started"
        )
        # Do not add price or budget to this old contract. An empty list
        # prevents older clients from switching past a blocked choice.
        chat = {
            "key": key,
            "problem": problem,
            "reasoning_effort": saved["effort"] if saved else None,
        }
        models = []
        if relay and not problem:
            models = list(dict.fromkeys([key, *relay.models(MACHINE.kind)]))
        rows = []
        if relay:
            for name in keys:
                reason = relay.call_problem(name, agent.id)
                code = "model_not_callable" if reason else None
                # A spent budget passes with no action, so it has its own code.
                if not reason and spent:
                    code, reason = "budget_spent", "daily budget is spent"
                rows.append(
                    {
                        "key": name,
                        "callable": reason is None,
                        "problem": reason,
                        "problem_code": code,
                        "effort_cap": agent.definition.machine.effort_caps.get(name),
                        "price": relay.price(name),
                        "price_tiers": relay.price_tiers(name),
                        **relay.listing(MACHINE.kind, name),
                        "context_window": relay.context_window(name),
                    }
                )
        return {
            "allowed_models": rows,
            "model_problem": problem if previous and previous not in keys else None,
            "models": models,
            "chat_model": chat,
        }

    async def problems(self, agent: Agent, *, waiting: bool) -> list[Problem]:
        """What stops the work of the agent now (section 18.8): a full disk
        first, then each inbox that no program reads or where items build up,
        then the causes of no model call, then the limits that refused its inbox
        items, then each public remote of a repository, then a restart that an
        update needs. ``waiting`` is true when its inbox
        ``default`` has items that did not end."""
        found = await self._model_problems(agent, waiting=waiting)
        spent = any(p.code == "budget_spent" for p in found)
        self._saw_budget(agent.id, spent=spent)
        inboxes = await self._inbox_problems(agent, spent=spent)
        found = [*inboxes, *found, *await self._limit_problems(agent.id)]
        if self.repos is not None:
            public = await self.repos.public_remotes(agent.id)
            found += public_remote_problems(public, datetime.now(UTC))
        if self.machines is None or self._config is None:
            return found
        use = await self.machines.disk_use(agent.id)
        disk = disk_problem(
            start_failed=agent.id in self.machines.start_disk_full,
            full=use is not None and use.full,
            disk_gib=self.machines.limits_of(agent.id).disk_gib,
        )
        restart = restart_problem(needed=agent.id in self.machines.restart_needed)
        kills = await self._kill_problem(agent.id)
        return [p for p in (disk, kills, *found, restart) if p is not None]

    async def hold(self, agent: Agent, problems: Sequence[Problem]) -> str | None:
        """What the agent does with the items of ``default`` that it holds
        (``hold.py``). ``None``: it holds no item."""
        if self._db is None or self.inbox is None:
            return None
        now = self.inbox.now()
        today = now.date().isoformat()
        if self._providers is not None:
            with contextlib.suppress(RuntimeError):
                today = self._providers.meter.today()
        found = await self._db.run(lambda c: read_hold(c, agent.id, today))
        if found is None:
            return None
        return hold_state(found, problems, self.inbox.opened_at(agent.id), now)

    async def _kill_problem(self, agent_id: str) -> Problem | None:
        """The memory kills of the last day, from the records of the host."""
        if self._db is None:
            return None
        since = datetime.now(UTC) - timedelta(days=1)
        count, last = await self._db.run(lambda c: kills_since(c, agent_id, since))
        if not count:
            return None
        limit = (await self._machines().limits_now(agent_id))["memory_mib"]
        return kill_problem(count=count, last_at=last, limit_mib=limit)

    def _saw_budget(self, agent_id: str, *, spent: bool) -> None:
        """Note the budget of the agent. An agent can stop its reads while it is
        spent. So the first look at a free budget gives it some minutes, or the
        start of the budget day when the day made it free. A later look changes
        nothing, so no look can hide the warning again."""
        if self.inbox is None or self._providers is None:
            return
        if spent:
            self._spent_until[agent_id] = self._providers.meter.resets_at()
        elif (until := self._spent_until.pop(agent_id, None)) is not None:
            self._free_at[agent_id] = min(until, self.inbox.now())

    def _budget_refused(self, agent_id: str, payer: str, needed: int) -> None:
        """The relay refused a model call of the agent for the budget of
        ``payer``."""
        if self.inbox is None or self._providers is None:
            return
        day = self._providers.meter.today()
        self._refusals[agent_id, payer] = (day, self.inbox.now(), needed)
        self._saw_budget(agent_id, spent=True)

    async def _spent_budgets(self, agent_id: str, meter: Meter) -> list[SpentBudget]:
        """The budgets that stop the calls of this agent. The meter also names a
        budget with a rest, when the last refused call of any agent needed more.
        Such a budget counts only for the agent whose own call it refused, and
        as long as a hold of the meter (``HOLD_CHECK_INTERVAL``). Else an agent
        could stop the others with a large call that costs nothing."""
        found = []
        for budget in await meter.spent_budgets(agent_id):
            payer = budget.payer or agent_id
            state = await meter.budget_state(payer, budget.day)
            rest = to_pusd(state.remaining_usd)
            day, at, needed = self._refusals.get(
                (agent_id, payer), ("", datetime.min.replace(tzinfo=UTC), 0)
            )
            own = (
                self.inbox is not None
                and day == budget.day
                and needed > rest
                and self.inbox.now() - at < HOLD_CHECK_INTERVAL
            )
            if rest <= 0 or own:
                found.append(budget)
        return found

    async def _limit_problems(self, agent_id: str) -> list[Problem]:
        """The limits that refused an inbox item of the machine."""
        if self._db is None or self.inbox is None:
            return []
        now = self.inbox.now()
        return limit_problems(
            await self._db.run(lambda c: limit_hits(c, agent_id, now))
        )

    async def _inbox_problems(self, agent: Agent, *, spent: bool) -> list[Problem]:
        """The inboxes of a running machine that no program reads, and the
        inboxes where items build up. The state of the machine comes from the
        last look at Incus (``states.py``), so this reads only the database.

        ``spent``: a budget of the agent is spent. The agent can then stop its
        reads of ``default``. A service gets its items with no budget, so an
        inbox of a service that nobody reads is still a problem. But the service
        can call the model too, so no inbox shows a build-up."""
        inbox = self.inbox
        if self._db is None or inbox is None or not agent.enabled:
            return []
        opened, now = inbox.opened_at(agent.id), inbox.now()
        if opened is None or agent.id in self._moves:
            return []

        def read(
            conn: sqlite3.Connection,
        ) -> tuple[states.Mark | None, bool, list[Load]]:
            return (
                states.read_mark(conn, agent.id),
                states.held(conn, agent.id),
                loads(conn, agent.id, now, BEHIND_ITEMS),
            )

        mark, held, found = await self._db.run(read)
        if mark is None or not mark.running or held:
            return []
        ready = [opened]
        if mark.started_at is not None:
            ready.append(datetime.fromisoformat(mark.started_at))
        free = self._free_at.get(agent.id)
        budget = ready if free is None else [*ready, free]
        problems = []
        failed = await self._start_problem(agent.id, ready, now)
        if failed is not None:
            problems.append(failed)
        for load in found:
            name = load.inbox
            default = name == DEFAULT_INBOX
            if default and failed is not None:
                continue
            problem = None
            quiet = inbox.quiet_since(agent.id, name)
            if quiet is not None and not (default and spent):
                since = [quiet, *(budget if default else ready)]
                last = inbox.last_read(agent.id, name)
                problem = inbox_problem(load.waits, since, last, now, name)
            if problem is None and not spent:
                problem = behind_problem(load, budget, now)
            if problem is not None:
                problems.append(problem)
        return first_problems(problems)

    async def _start_problem(
        self, agent_id: str, ready: list[datetime], now: datetime
    ) -> Problem | None:
        """The journal of an agent that ends again and again. The app reads it only
        when no program reads the inbox ``default``."""
        if self.inbox is None or self.logs is None:
            return None
        quiet = self.inbox.quiet_since(agent_id)
        if quiet is None or now - (since := max(quiet, *ready)) < START_LOOK_AGE:
            self._start_looks.pop(agent_id, None)
            return None
        kept = self._start_looks.get(agent_id)
        if kept is not None and kept[1] == since and now - kept[0] < START_LOOK_KEEP:
            return kept[2]
        try:
            lines = await self.logs.of_agent(agent_id)
        except BrowseError as err:
            # The other problems must still show.
            _LOG.info("cannot read the log of agent %s: %s", agent_id, err)
            found = None
        else:
            found = start_problem(lines, since, self.inbox.last_read(agent_id))
        self._start_looks[agent_id] = (now, since, found)
        return found

    async def _model_problems(self, agent: Agent, *, waiting: bool) -> list[Problem]:
        relay = self._model_relay()
        if self._db is None or self._providers is None or relay is None:
            return [
                Problem(
                    "model_not_callable",
                    "the model providers of the app have not started",
                )
            ]
        meter = self._providers.meter
        problems = budget_problems(await self._spent_budgets(agent.id, meter))
        # The app does not know the model of a program with its own setting. So it
        # checks the one that a program with no setting must use.
        saved = await self._saved_model(agent.id)
        previous = saved["model_key"] if saved else None
        keys = [previous] if previous else relay.allowed_keys(MACHINE.kind)
        cause = relay.call_problem(keys[0], agent.id) if keys else "no model is allowed"
        if cause is not None:
            problems = [choice_problem(cause), *problems]
        if not agent.enabled:
            return problems
        now, day = datetime.now(UTC), meter.today()

        def read(conn: sqlite3.Connection) -> tuple[Problem | None, datetime | None]:
            changed = agent.updated_at
            return (
                refused_call(conn, agent.id, changed, now, day, waiting=waiting),
                last_call(conn, agent.id, day),
            )

        refused, last = await self._db.run(read)
        caps = agent.definition.machine.effort_caps
        capped = self._efforts.problem(
            agent.id, caps, agent.updated_at, last, now, waiting=waiting
        )
        return [*problems, *(p for p in (refused, capped) if p is not None)]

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
        # One fact for all budgets that the agent pays from. The amounts of the
        # others stay out: they tell the costs of other agents (TASK-238).
        data["spent"] = bool(await self._spent_budgets(agent_id, meter))
        self._saw_budget(agent_id, spent=data["spent"])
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

    async def _own_agent(self, agent_id: str) -> Agent | None:
        """The machine agent that asks for its facts."""
        if self._reader is None or self._config is None:
            return None
        agent = await self._reader.get(agent_id)
        if agent is None or not MACHINE.owns(agent.definition):
            return None
        return agent

    async def _own_budget(self, agent_id: str) -> dict[str, Any] | None:
        """``GET /self?only=budget``."""
        agent = await self._own_agent(agent_id)
        if agent is None:
            return None
        return await self._budget(agent_id, self._daily_usd(agent.definition))

    async def _facts(self, agent_id: str) -> dict[str, Any] | None:
        """The facts of ``GET /self`` (design-machine section 5.4). The ports
        come with TASK-210.6."""
        agent = await self._own_agent(agent_id)
        if agent is None:
            return None
        definition = agent.definition
        daily = self._daily_usd(definition)
        machines = self._machines()
        budget = await self._budget(agent_id, daily)
        use = await machines.disk_use(agent_id)
        return {
            "name": agent.name,
            "kind": definition.kind,
            "app_version": __version__,
            # The agent can send messages before its answer, and name one as the answer
            # (``Messages.patch``). An older app does not say so.
            "early_replies": True,
            "operator_instructions": definition.operator_instructions,
            "budget": budget,
            **await self.model_facts(agent, spent=bool(budget.get("spent"))),
            "limits": {
                # The values of Incus, not of the definition: a change can still
                # wait for its repair (TASK-292.22).
                **await machines.limits_now(agent_id),
                "disk_full": agent_id in machines.reserve_used
                or (use is not None and use.full),
            },
            "ha": await self._ha_facts(agent_id, definition.tools.ha.access_level),
            "egress": egress_facts(
                definition.machine, datetime.now(UTC), self._standard_hosts()
            ),
            "provider_tools": list(definition.machine.provider_tools),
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
            now = time.time()
            return pool_problems(
                machines.pool.state(),
                status_problem(path, now),
                other_limit=has_other_limit(path, now),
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
