"""The composition root of the app.

``App`` opens the database, starts the HA client and the state cache, and
then starts each component. A component is one area of the app, for example
the management API or the scheduler. It implements ``Component``.

To add a component, add it to ``default_components``. See ``app/README.md``.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app.agents import AgentsComponent
from hagent_app.agents.definition import DefaultJob, ModelRef
from hagent_app.agents.job_models import JobDefaults
from hagent_app.backup import BackupComponent
from hagent_app.backup.snapshot import (
    database_files,
    prepare_start,
    refresh_snapshots,
)
from hagent_app.code import CodeComponent
from hagent_app.code.capabilities import (
    MENU_USAGE_DAYS,
    MENU_USAGE_WINDOW,
    PURPOSE_SUB_AGENT,
    menu_fact,
)
from hagent_app.code.definition_writer import AcceptedDefinitionWriter
from hagent_app.code.retention import CodeRetentionComponent
from hagent_app.common.reviews import SYSTEM_SOURCE, FollowUp
from hagent_app.config import Config
from hagent_app.diagnostics import DiagnosticsComponent
from hagent_app.envs import EnvsComponent
from hagent_app.github import GitHubComponent
from hagent_app.ha import HAClient, StateCache, StatesConfig
from hagent_app.ha_catalog import CatalogComponent
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.harness.kinds import CODE, MACHINE, PIPELINE
from hagent_app.http import HttpServer
from hagent_app.ingress import IngressGuard, UiComponent
from hagent_app.ingress.origin import OriginGuard
from hagent_app.radio.store import RadioStore
from hagent_app.repos.component import ReposComponent
from hagent_app.storage import Database, transaction
from hagent_app.storage.modes import secure_data_folder
from hagent_app.tools import ToolsComponent

if TYPE_CHECKING:
    from aiohttp import web

    from hagent_app.providers.meter import DueHold, SpentBudget
    from hagent_app.providers.service import ProvidersComponent
    from hagent_app.router import RouterComponent
    from hagent_app.settings import SettingsComponent

_LOG = logging.getLogger(__name__)

# The stop budget of the app (TASK-135), counted from the stop signal. The
# watchdog of ``__main__`` ends the process 5 s after it, and the Supervisor
# waits the ``timeout`` of ``config.yaml``. s6-rc sets no limit of its own.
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


class _LazyHolds:
    """The budget holds of the meter for the waker (TASK-164). The meter
    exists only after the providers start, so each call reads it then."""

    def __init__(self, providers: ProvidersComponent) -> None:
        self._providers = providers

    async def due_holds(self) -> list[DueHold]:
        return await self._providers.meter.due_holds()

    async def payers(self, agent_id: str) -> list[str]:
        return await self._providers.meter.payers(agent_id)

    async def spent_budgets(self, agent_id: str) -> Sequence[SpentBudget]:
        return await self._providers.meter.spent_budgets(agent_id)

    async def settle_hold(self, hold: DueHold, needed_pusd: int | None) -> bool | None:
        return await self._providers.meter.settle_hold(hold, needed_pusd)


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
    from hagent_app.builtin import BuiltinComponent  # noqa: PLC0415 - import cycle
    from hagent_app.chat import ChatComponent  # noqa: PLC0415 - import cycle
    from hagent_app.chat.model_choice import ModelChoiceCheck  # noqa: PLC0415
    from hagent_app.code.harness import CodeHarness  # noqa: PLC0415 - import cycle
    from hagent_app.code.inspect_view import CodeTraceView  # noqa: PLC0415
    from hagent_app.inputs import InputsComponent  # noqa: PLC0415 - import cycle
    from hagent_app.inspection import InspectComponent  # noqa: PLC0415 - import cycle
    from hagent_app.knowledge import KnowledgeComponent  # noqa: PLC0415 - import cycle
    from hagent_app.link import LinkComponent  # noqa: PLC0415 - import cycle
    from hagent_app.machine.chat_api import (  # noqa: PLC0415 - import cycle
        MachineChatApi,
    )
    from hagent_app.machine.component import (  # noqa: PLC0415 - import cycle
        MachineComponent,
    )
    from hagent_app.machine.decisions import (  # noqa: PLC0415 - import cycle
        RequestDecisions,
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
    from hagent_app.manage import (  # noqa: PLC0415 - import cycle
        ManageComponent,
        ManageWriterComponent,
    )
    from hagent_app.outputs import OutputsComponent  # noqa: PLC0415 - import cycle
    from hagent_app.pins.component import (  # noqa: PLC0415 - import cycle
        PinsComponent,
    )
    from hagent_app.pipeline.backtest import BacktestComponent  # noqa: PLC0415 - import cycle
    from hagent_app.pipeline.backtest import store as backtest_store  # noqa: PLC0415
    from hagent_app.pipeline.component import (  # noqa: PLC0415 - import cycle
        PipelineComponent,
    )
    from hagent_app.pipeline.guardrails import (  # noqa: PLC0415 - import cycle
        GuardrailsComponent,
    )
    from hagent_app.pipeline.harness import (  # noqa: PLC0415 - import cycle
        PipelineHarness,
    )
    from hagent_app.pipeline.retention import (  # noqa: PLC0415 - import cycle
        PipelineRetentionComponent,
    )
    from hagent_app.pipeline.rules import RulesComponent  # noqa: PLC0415 - import cycle
    from hagent_app.pipeline.rules.checks import (  # noqa: PLC0415 - import cycle
        PipelineRuleChecks,
    )
    from hagent_app.pipeline.tools import PIPELINE_TOOLS  # noqa: PLC0415 - import cycle
    from hagent_app.pipeline.turns import TurnsComponent  # noqa: PLC0415 - import cycle
    from hagent_app.pipeline.turns.component import (  # noqa: PLC0415 - import cycle
        provider_chat_model,
    )
    from hagent_app.providers import ProvidersComponent  # noqa: PLC0415 - import cycle
    from hagent_app.providers.api import (  # noqa: PLC0415 - import cycle
        catalogue_listing,
    )
    from hagent_app.providers.meter import (  # noqa: PLC0415 - import cycle
        blocking_budget,
    )
    from hagent_app.router import (  # noqa: PLC0415 - import cycle
        RetryingChatModels,
        RouterComponent,
    )
    from hagent_app.sandbox import SandboxComponent  # noqa: PLC0415 - import cycle
    from hagent_app.scheduler import SchedulerComponent  # noqa: PLC0415 - import cycle
    from hagent_app.settings import SettingsComponent  # noqa: PLC0415 - import cycle
    from hagent_app.settings.component import (  # noqa: PLC0415 - import cycle
        HarnessSettings,
    )
    from hagent_app.skills.component import (  # noqa: PLC0415 - import cycle
        SkillsComponent,
    )
    from hagent_app.subagents import (  # noqa: PLC0415 - import cycle
        SubAgentsComponent,
    )
    from hagent_app.workspace import (  # noqa: PLC0415 - import cycle
        WorkspacesComponent,
    )

    http = HttpServer()
    # The integration link connects from HA Core, not through Ingress. The
    # guard exempts only the link path; the link checks the shared secret.
    guard = IngressGuard(exempt_paths=LinkComponent.exempt_paths)
    http.add_middleware(guard.middleware)
    # The Origin and Host check of the API (TASK-210.5): no cross-site
    # request and no DNS rebinding on a standalone install.
    origin = OriginGuard(exempt_paths=LinkComponent.exempt_paths)
    http.add_middleware(origin.middleware)
    settings = SettingsComponent(http.events)
    http.add_routes(settings.routes())
    # TASK-208.4: each harness reads only its own harness settings.
    code_settings = settings.harness(CODE.kind)
    pipeline_settings = settings.harness(PIPELINE.kind)
    providers = ProvidersComponent(settings=settings)
    settings.model_known = providers.model_known
    http.add_routes(providers.routes())
    # A new agent takes its daily budget from the settings of its harness
    # (task-20, TASK-208.4). A save checks the cache lifetime against the
    # lifetime table (task-29).
    agents = AgentsComponent(
        http.events,
        default_budget=lambda kind: settings.harness(kind).agent_daily_budget_usd(),
        cache_table=providers.cache_table,
        default_cache_lifetime=lambda kind: settings.harness(
            kind
        ).default_cache_lifetime(),
        prompt_settings=lambda kind: settings.harness(kind).prompt_text,
        allowed_models=lambda kind: settings.harness(kind).allowed_models(),
        library_default=lambda kind: settings.harness(kind).library_skills_default(),
        model_known=providers.model_known,
    )
    # The settings read the harness of an agent from its kind.
    settings.kind_of = agents.kinds
    http.add_routes(agents.routes())
    # The agent repositories of code agents (task-66.2). It does nothing
    # while no code agent exists.
    repos = ReposComponent(
        http.events, git_warning_mb=code_settings.repo_git_warning_mb
    )
    http.add_routes(repos.routes())
    # TASK-66.11.1: the GitHub App of the installation. It gives the push
    # secret of each code agent with a remote: an installation token.
    github = GitHubComponent()
    # Bound to the events only: ``inspect_secrets`` reaches this component,
    # and no tool may reach the HTTP server (tests/test_tools_no_writer.py).
    github.on_change = partial(http.events.publish, "github", "updated", "github")
    http.add_routes(github.routes())
    repos.push_secret = github.push_secret
    # The token of a push covers only the repository of the remote (L4).
    github.remote = repos.remote
    tools = ToolsComponent(http.events)
    # Managed outputs (task-64): the kind output of the self tools, the
    # values of output.set and rule writes, and the user routes.
    outputs = OutputsComponent(http.events)
    tools.outputs = outputs
    http.add_routes(outputs.routes())
    # The declared inputs of code agents (TASK-83): their values, for the
    # link and the invocation data.
    inputs = InputsComponent(http.events)
    # One analysis workspace for each agent (task-35). It removes the
    # folder when the agent is deleted.
    workspaces = WorkspacesComponent(
        http.events,
        default_quota_mb=pipeline_settings.workspace_quota_mb,
        max_entries=pipeline_settings.workspace_max_entries,
    )
    tools.workspaces = workspaces.handle
    http.add_routes(workspaces.routes())
    # The code sandbox (task-36). It runs the probe at start. The sandbox
    # tool group runs code in the workspace of the agent.
    # The sandbox tool group runs for pipeline agents. Code agents pass
    # their own limits to their runs.
    sandbox = SandboxComponent(
        settings_limits=pipeline_settings.sandbox_limits,
        min_free_disk_mb=pipeline_settings.sandbox_min_free_disk_mb,
        memory_guard=settings.sandbox_memory_guard,
    )
    tools.sandbox = sandbox.handle
    http.add_routes(sandbox.routes())
    # The Python environment of each code agent (task-66.3). With the
    # setting code_agents off, it does nothing.
    envs = EnvsComponent(http.events, sandbox=sandbox.handle)

    async def env_sync(agent_id: str) -> object:
        # Render env/ as operator after a new client wheel (TASK-93).
        service = repos.service
        return None if service is None else await service.sync(agent_id)

    envs.sync = env_sync
    # The warm workers of code agents (task-66.4). With the setting
    # code_agents off, it starts no worker. It starts after the sandbox, the
    # repositories, the environments and the outputs, and before the router,
    # so the router stops its jobs before the workers stop.
    code = CodeComponent(
        http.events,
        sandbox_limits=code_settings.sandbox_limits,
        sandbox_min_free_disk_mb=code_settings.sandbox_min_free_disk_mb,
        workspace_quota_mb=code_settings.workspace_quota_mb,
        workspace_max_entries=code_settings.workspace_max_entries,
        refusal_fallback=code_settings.refusal_fallback_model,
        commit_reminder_hours=code_settings.commit_reminder_hours,
        sandbox=sandbox.handle,
        repos=repos,
        envs=envs,
        outputs=outputs,
        tools=tools,
        inputs=inputs,
    )
    code.definition_check = agents.definition_check

    async def menu_facts() -> Callable[[str, str], str | None]:
        # TASK-222: the operator tier (TASK-223) and the sub-agent cost of
        # each model for the delegate_task menu. The cost is as of the first
        # read of the day (prompt cache); a tier change applies at once.
        usage = await providers.model_usage_daily(MENU_USAGE_WINDOW)

        def fact(provider: str, model: str) -> str | None:
            row = (
                None
                if usage is None
                else usage.purpose(provider, model, PURPOSE_SUB_AGENT)
            )
            tier = providers.model_label(provider, model)["tier"]
            return menu_fact(tier, row, MENU_USAGE_DAYS)

        return fact

    code.menu_facts = menu_facts
    code.model_usable = lambda provider, model: (
        providers.model_known(provider, model)
        and providers.model_allowed(provider, model, CODE.kind)
    )

    def job_defaults_of(harness: HarnessSettings) -> JobDefaults:
        # TASK-168: the default of each job model of the harness. A default
        # that the app does not know, that allowed_models of the harness
        # refuses or whose provider has no API key falls back to the chat
        # model.
        return JobDefaults(
            harness.job_model,
            lambda provider, model: (
                providers.model_known(provider, model)
                and providers.model_allowed(provider, model, harness.kind)
                and providers.has_key(provider)
            ),
        )

    code_job_defaults = job_defaults_of(code_settings)
    code.job_default = code_job_defaults
    code.model_efforts = lambda provider, model: (
        ()
        if (entry := providers.catalogue.get(provider, model)) is None
        else entry.reasoning_efforts
    )
    code.definitions = AcceptedDefinitionWriter(agents.service, lambda: repos.service)
    http.add_routes(code.routes())
    # The background prune of the audit and trace rows of code agents
    # (TASK-66.16).
    code_retention = CodeRetentionComponent(code_settings.code_retention)
    # The background prune of the pipeline rows: the rows of deleted agents,
    # and the old turns of live pipeline agents (TASK-219).
    pipeline_retention = PipelineRetentionComponent(
        pipeline_settings.pipeline_retention, events=http.events
    )
    knowledge = KnowledgeComponent(
        http.events, providers=providers, registry=tools.registry_handle
    )
    tools.knowledge = knowledge.tools_store
    tools.entities = knowledge.entity_search
    http.add_routes(knowledge.routes())
    # The skill library (task-51.2): the skill tools and the fallback
    # skills of the prompt read it through ``tools.skills``.
    skills = SkillsComponent(http.events)
    tools.skills = skills.access
    # TASK-230: a code agent selects a shared skill by name, as a skill of
    # the shipped library.
    agents.use_shared_skills(skills.shared_names, skills.selectable)
    settings.shared_skills = skills.shared_names
    code.shared_skills = skills.shared_files
    http.add_routes(skills.routes())
    # Sub-agents (task-51.5): the sub-agent tools, the sub-agent handler and
    # the skill lineage use the service. A sub-agent sees the agent-written
    # skills of its ancestors.
    sub_agents = SubAgentsComponent(agents)
    tools.sub_agents = sub_agents.service
    # Messages between peer agents (task-55): the peer tools.
    tools.peers = sub_agents.peers
    skills.lineage = sub_agents.service.lineage
    # The reference store (task-31.3), and the removal of the old built-in
    # agent (TASK-69). It starts after the agents and knowledge components,
    # and before the router and the link.
    builtin = BuiltinComponent(agents, knowledge)
    # Chat models retry a failed request with backoff (design section 18).
    models = RetryingChatModels(
        lambda ref, agent_id, cache_lifetime: provider_chat_model(
            providers, ref, agent_id, cache_lifetime
        )
    )
    # TurnsComponent plugs its history into tools.history.
    turns = TurnsComponent(providers, tools, model_for=models)
    # The review prompt and summary instructions of the settings (task-26).
    # TASK-208.4: the turn runner also compacts code agents (``/compact``),
    # so it reads the settings of the agent's own harness.
    turns.prompt_settings = lambda kind: settings.harness(kind).prompt_text
    # One JobDefaults for each kind, so that each warns once.
    job_defaults: dict[str, JobDefaults] = {CODE.kind: code_job_defaults}

    def harness_job_default(kind: str, job: DefaultJob) -> ModelRef | None:
        found = job_defaults.get(kind)
        if found is None:
            found = job_defaults[kind] = job_defaults_of(settings.harness(kind))
        return found(job)

    turns.job_default = harness_job_default
    # The default threshold for large tool results (task-37).
    turns.tool_result_threshold = pipeline_settings.tool_result_threshold_chars
    turns.tool_result_retention = pipeline_settings.tool_result_retention_days
    turns.history.index = knowledge.history_index
    turns.knowledge_context = knowledge.turn_context
    # The rule store serves the rule kind of the scheduler's state store.
    # The backtest component records each decision answer, wraps the rule
    # stage (records and trials) and serves the rule routes.
    backtest = BacktestComponent(tools, providers, http.events)
    backtest.script_limits = pipeline_settings.rule_backtest_limits
    rules = RulesComponent(tools, backtest.decision_source())
    # Model-call handlers and the self.ask_model and self.decide tools
    # (task-51.3): metered chat models with retries, the decision client,
    # the turn history for the trace, and the skill library.
    rules.models.model_for = models
    rules.models.decisions = lambda: providers.decisions
    rules.models.history = turns.history
    rules.models.skills = lambda: skills.access
    # The model catalogue for self.list_models and llm.list_models (TASK-157).
    rules.models.catalogue = partial(catalogue_listing, providers)
    # A pipeline write refuses a model that the app does not know (TASK-157).
    rules.models.known = providers.model_known
    tools.models = rules.models
    # The pipeline tools and the rule checks of the self state tools
    # (TASK-208.5).
    tools.harness_tools = PIPELINE_TOOLS
    tools.rule_checks = PipelineRuleChecks()
    backtest.rules = rules
    backtest.turns = turns
    http.add_routes(backtest.routes())
    turns.history.rules = rules.store
    router = RouterComponent(tools=tools, models=models)
    # The app binds the pipeline harness and the code harness (TASK-208.5),
    # as it binds the code runtime.
    pipeline_harness = PipelineHarness(router, turns, rules=backtest)
    router.harnesses.bind(pipeline_harness)
    router.harnesses.bind(CodeHarness(lambda: router.code))
    # The output overview reads the required outputs through the harness of
    # each agent (TASK-220).
    outputs.harnesses = router.harnesses
    # "Check again" of a harness asks whether its runtime is bound
    # (TASK-210.10).
    agents.bind_harness_runs(lambda kind: kind in router.harnesses.kinds())
    router.code = code
    sub_agents.service.router = router
    # The forks of the self.fork tool and of fork handlers (task-58).
    tools.forks = pipeline_harness.forks
    router.agent_events = http.events
    # The machine harness (TASK-210.3). It binds its runtime to the router
    # only when its availability check passed at start.
    machine_settings = settings.harness("machine")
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
    # The MCP Apps views of a machine agent (TASK-210.5).
    http.add_routes(machine.routes())
    # The New machine agent page (TASK-210.30): the create route, the limits of
    # the machine settings in each save, and the default skills.
    http.add_routes(machine.new_agent_routes(agents))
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
    rules.forks = pipeline_harness.forks
    sub_agents.peers.use_router(router)
    # A SendMessage of a machine agent to an agent of another kind becomes a
    # peer invocation (TASK-210.6).
    machine.submit = router.submit
    # The managed outputs of the channel path /outputs (TASK-241.4).
    machine.outputs = outputs
    sub_agents.service.history = turns.history
    rules.sub_agents = sub_agents.service
    pipeline_harness.prompt_settings = pipeline_settings.prompt_text
    # The checker holds only the cache table, not the agents component.
    router.definition_check = agents.definition_check
    http.add_routes(router.routes())
    turns.review_queue = review_queue(router)
    # A handler can answer the review after a change of instructions (task-59).
    pipeline_harness.clear_review = turns.history.clear_review
    # The scheduler holds the agent state of the self tools and sees each
    # agent service call, to find own writes (design section 12).
    scheduler = SchedulerComponent(router, tools, http.events)
    tools.agent_state = scheduler.state_store
    scheduler.state_store.rules = rules.agent_state
    scheduler.state_store.outputs = outputs
    # The declared triggers of code agents (task-66.6), and the conversation
    # delivery of a trigger to a code agent (TASK-160).
    code.scheduler = scheduler
    scheduler.conversation = code.wake_trigger
    tools.calls = scheduler.calls
    # The /subscriptions panel of a machine agent (TASK-210.28): its
    # triggers, and the switch that pauses one.
    http.add_routes(
        SubscriptionsApi(
            machine.db_parts, lambda: scheduler.state_store, scheduler.next_due
        ).routes()
    )
    # The agent-owned pipeline (task-51.1): its routes, and the service of
    # the self pipeline tools. It shows the live triggers of the scheduler.
    pipeline = PipelineComponent(http.events)
    pipeline.prompt_settings = pipeline_settings.prompt_text
    pipeline.service.items = scheduler.list_public
    tools.pipeline = pipeline.service
    http.add_routes(pipeline.routes())
    # The guardrails at runtime (task-51.4): the automatic pipeline rollback
    # after each router result, and its notice to the next fallback turn.
    guardrails = GuardrailsComponent(router, pipeline.service)
    http.add_routes(guardrails.routes())

    async def agent_cost(agent_id: str) -> tuple[Decimal, Decimal]:
        state = await providers.meter.budget_state(agent_id)
        return state.spent_usd, state.remaining_usd

    async def agent_spent(agent_id: str) -> Decimal | None:
        return (await agent_cost(agent_id))[0]

    # The conversation turns of code agents (TASK-66.8.2): the metered chat
    # models with retries, and the cost of today for the turn state.
    code.models = models
    code.cost = agent_spent

    async def agent_left(agent_id: str) -> Decimal | None:
        # 0 while a budget that the agent pays from is spent: its own, an
        # ancestor's or the installation's (TASK-131). A refusal of today
        # counts, so a turn does not start only to fail at its first call.
        # It counts until the budget check of the waker deletes it (TASK-164).
        if await providers.meter.spent_budgets(agent_id):
            return Decimal(0)
        return (await agent_cost(agent_id))[1]

    async def spent_budgets(agent_id: str) -> list[dict[str, Any]]:
        return [b.to_data() for b in await providers.meter.spent_budgets(agent_id)]

    async def operator_left(agent_id: str) -> Decimal | None:
        # An operator turn skips the budgets of the agent and of its
        # ancestors (TASK-142): only the budget of its harness holds it.
        spent = await providers.meter.spent_budgets(agent_id)
        if any(b.scope == "installation" for b in spent):
            return Decimal(0)
        return (await providers.meter.harness_state(agent_id)).remaining_usd

    async def budget_wait(agent_id: str, operator: bool) -> dict[str, Any] | None:
        # The budget that a waiting chat message shows (TASK-199).
        spent = await providers.meter.spent_budgets(agent_id)
        found = blocking_budget(spent, operator=operator)
        return None if found is None else found.wait_data()

    code.budget_left = agent_left
    code.budget_wait = budget_wait
    code.operator_left = operator_left
    code.holds = _LazyHolds(providers)
    code.cache_table = providers.cache_table

    link = LinkComponent(
        http.events,
        router,
        cost=agent_cost,
        outputs=outputs,
        blocked=code.blocked,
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
    # TASK-186: the low credit balance of OpenRouter goes to HA as a repair
    # issue.
    link.credit = lambda: (
        providers.credits.status() if providers.credits is not None else None
    )
    providers.on_credit_change = link.credit_changed

    async def installation_budgets() -> list[dict[str, Any]]:
        # TASK-208.6: the spent budgets of the harnesses go to HA as repair
        # issues.
        return [b.to_data() for b in await providers.meter.installation_spent()]

    link.installation_budgets = installation_budgets
    # TASK-66.21: the git size warning of a code agent goes to HA as a
    # repair issue.
    link.repo_size = repos.size_warning
    # TASK-210.9: the state of the machine goes to the status sensor.
    link.status = machine.sensor_status
    repos.on_size_change = link.repo_size_changed

    def output_entity(unique_id: str) -> str | None:
        # The HA entity of a managed output, from the last registry snapshot
        # (best effort: the Outputs tab only shows it).
        registry = tools.registry_handle.registry
        snapshot = None if registry is None else registry.last()
        if snapshot is None:
            return None
        for entry in snapshot.entities.values():
            if entry.platform == "hagent" and entry.unique_id == unique_id:
                return entry.entity_id
        return None

    outputs.entity_id = output_entity

    def inspect_secrets() -> list[str]:
        # The link secret, the HA access token and every API key.
        # TASK-66.11.1: the private key of the GitHub App and its tokens.
        return [link.secret, *settings.secret_values(), *github.secret_values()]

    # The inspect views of the harnesses (TASK-243): the conversation turns
    # of code agents and the inbox items of machine agents. The inspect area
    # and the manage tools show the same data.
    trace_views = (CodeTraceView(), MachineTraceView())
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
    # The chat screen: real chat turns through the router, a review and a
    # manual compaction on request (task-23).
    chat = ChatComponent(router, turns, secrets=inspect_secrets)
    # The conversation transcript of code agents redacts the same values.
    code.secrets = inspect_secrets
    chat.code_state = code.chat_state
    chat.code_operator = code.chat_operator
    chat.budget_wait = budget_wait
    # The checks of the model choice of a chat message (TASK-161).
    chat.model_check = ModelChoiceCheck(
        known=providers.model_known,
        allowed=providers.model_allowed,
        efforts=code.model_efforts,
    )
    http.add_routes(chat.routes())
    # The pins of chat messages of code agents (TASK-158): the self pin
    # tools, the reply routes, the notice of a new pin and the HA sensor.
    pins = PinsComponent(chat, http.events)
    tools.pins = pins
    link.pins = pins.link_pins
    pins.targets = settings.pin_targets
    code.pins = pins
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
            trust_any_peer=pins.trust_any_peer,
        ).routes()
    )
    # The turns and the traces of machine agents (TASK-210.18).
    http.add_routes(MachineTraceApi(chat, secrets=inspect_secrets).routes())
    catalog = CatalogComponent()
    http.add_routes(catalog.routes())
    # The read view of the manage tools (task-31). It uses the service code
    # of the management API, and it redacts the same secrets as Inspect. It
    # must not hold the link component, which can turn agents on and off.
    manage = ManageComponent(
        settings=settings,
        catalog=catalog,
        knowledge=knowledge,
        history=turns.history,
        rules=rules.store,
        backtests=backtest_store,
        views=trace_views,
    )
    manage.next_due = scheduler.next_due
    tools.manage = manage
    # The write path of the manage change tools (task-31.2). Only those
    # tools use it, and the executor refuses them for an agent without the
    # manage group.
    manage_writer = ManageWriterComponent(
        agents=agents,
        settings=settings,
        knowledge=knowledge,
        agent_state=lambda: scheduler.state_store,
    )
    tools.manage_writer = manage_writer
    ui = UiComponent()
    http.add_routes(ui.routes())
    # The backup control socket (TASK-135). It stops late: its stop ends a
    # backup pause of the git writes.
    backup = BackupComponent()
    # The stall watch and the memory report (TASK-180). It starts first and
    # stops last, so that the watch sees the start and the stop of the
    # other components.
    diagnostics = DiagnosticsComponent(
        runtime=lambda: code.runtime,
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
    diagnostics.radio = link.radio_stats
    diagnostics.on_database_change = link.database_changed
    http.add_routes(diagnostics.routes())
    return [
        diagnostics,
        backup,
        settings,
        github,
        providers,
        guard,
        origin,
        agents,
        repos,
        pins,
        outputs,
        inputs,
        workspaces,
        sandbox,
        envs,
        code,
        code_retention,
        pipeline_retention,
        tools,
        knowledge,
        skills,
        builtin,
        turns,
        rules,
        backtest,
        machine,
        router,
        sub_agents,
        scheduler,
        pipeline,
        guardrails,
        inspect_area,
        chat,
        radio,
        link,
        catalog,
        manage,
        manage_writer,
        ui,
        http,
    ]


async def _save_stall_threshold(
    settings: SettingsComponent, ms: int, request: web.Request
) -> None:
    """Store the stall threshold of the old diagnostics key
    ``stall_seconds`` as the setting ``stall_threshold_ms`` (TASK-231.1)."""
    from hagent_app.settings.api import (  # noqa: PLC0415 - import cycle
        apply_settings_change,
        request_actor,
    )

    await apply_settings_change(
        settings, {"stall_threshold_ms": ms}, request_actor(request)
    )


def review_queue(
    router: RouterComponent,
) -> Callable[[str, Mapping[str, Any]], Awaitable[None]]:
    """Queue a review invocation after a change of instructions (task-24).

    ``TurnsComponent.start_epoch`` uses it: a manual epoch runs outside a
    router job. It submits a follow-up (queued semantics in every mode) and
    does not wait for the result.
    """

    async def queue(agent_id: str, data: Mapping[str, Any]) -> None:
        reason = data.get("review", {}).get("reason")
        await router.submit_follow_up(
            agent_id, FollowUp(SYSTEM_SOURCE, data, {"review": reason})
        )

    return queue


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
        # The sandbox users must pass through the data folder, and nothing
        # more (review-36 M2).
        secure_data_folder(self.config.data_dir)
        # After a restore of a hot backup, the snapshots replace the live
        # files (TASK-135). This goes before the first open.
        await asyncio.to_thread(
            prepare_start, self.config.data_dir, database_files(self.config)
        )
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
            # The stop during or after a backup: the snapshots get each
            # write up to now (``hagent_app.backup.snapshot``).
            await asyncio.to_thread(
                refresh_snapshots,
                self.config.data_dir,
                database_files(self.config),
                max(deadline, time.monotonic() + 1.0),
            )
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
