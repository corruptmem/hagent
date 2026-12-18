"""The tools component: the registry, the scope monitor and the executor."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from hagent_app.agents import AgentReader
from hagent_app.http.events import ChangeEvents
from hagent_app.tools.audit import AuditLog
from hagent_app.tools.base import (
    SandboxSource,
    ServiceCallObserver,
    Tool,
    ToolEnv,
    WorkspaceSource,
)
from hagent_app.tools.executor import ToolExecutor, tools_with
from hagent_app.tools.manage import ManageReader
from hagent_app.tools.manage_change import ManageWriter
from hagent_app.tools.monitor import ScopeMonitor
from hagent_app.tools.registry import HARegistry, RegistryHandle
from hagent_app.tools.shadow import ShadowLog
from hagent_app.tools.stores import (
    AgentStateStore,
    EntitySearch,
    ForkAccess,
    HistoryStore,
    KnowledgeStores,
    ModelCaller,
    OutputAccess,
    PeerAccess,
    PinAccess,
    PipelineStore,
    RadioAccess,
    RuleChecks,
    SkillAccess,
    SubAgentAccess,
)

if TYPE_CHECKING:
    from hagent_app.app import AppContext


class ToolsUnavailableError(RuntimeError):
    """The tools component has not started."""


class ToolsComponent:
    """Owns the tool executor. Later tasks plug in their stores here.

    Task-10 calls ``executor()`` in each agent turn. Task-11, task-10 and
    task-13 to task-15 set ``knowledge``, ``history`` and ``agent_state``
    before the app starts. Task-11 also sets ``entities``, the ranked entity
    search of ``ha.find_entities``. Task-15 sets
    ``calls``, which sees each agent service call (own-write detection).
    Task-31 sets ``manage``, the read view of the ``manage`` tools, and
    ``manage_writer``, the write path of the ``manage`` change tools.
    Task-35 sets ``workspaces``, the analysis workspace of each agent.
    Task-36 sets ``sandbox``, the code sandbox. Task-51.1 sets ``pipeline``,
    the pipeline service of the ``self`` pipeline tools. Task-51.2 sets
    ``skills``, the skill library of the ``skill`` tools and the prompt.
    """

    name = "tools"

    def __init__(self, events: ChangeEvents | None = None) -> None:
        self._events = events
        self.knowledge: KnowledgeStores | None = None
        self.history: HistoryStore | None = None
        self.agent_state: AgentStateStore | None = None
        self.pipeline: PipelineStore | None = None
        self.entities: EntitySearch | None = None
        self.calls: ServiceCallObserver | None = None
        self.manage: ManageReader | None = None
        self.manage_writer: ManageWriter | None = None
        self.workspaces: WorkspaceSource | None = None
        self.sandbox: SandboxSource | None = None
        self.skills: SkillAccess | None = None
        # The model calls of self.ask_model and self.decide (task-51.3).
        self.models: ModelCaller | None = None
        # The sub-agents of the invocation agent (task-51.5).
        self.sub_agents: SubAgentAccess | None = None
        # The messages to peer agents (task-55).
        self.peers: PeerAccess | None = None
        # The pins of chat messages (TASK-158).
        self.pins: PinAccess | None = None
        # The forks of ``self.fork`` (task-58): the pipeline harness.
        self.forks: ForkAccess | None = None
        # The tools of the harnesses and the rule checks of the self state
        # tools (TASK-208.5): ``app.py`` gives those of the pipeline harness.
        self.harness_tools: tuple[Tool, ...] = ()
        self.rule_checks: RuleChecks | None = None
        # The managed outputs of ``output.set`` (task-64).
        self.outputs: OutputAccess | None = None
        # The reads of the radio store (TASK-254.3).
        self.radio: RadioAccess | None = None
        self.registry: HARegistry | None = None
        # The narrow view of the registry for other components.
        self.registry_handle = RegistryHandle()
        self.audit: AuditLog | None = None
        self.monitor: ScopeMonitor | None = None
        self._executor: ToolExecutor | None = None

    def executor(self) -> ToolExecutor:
        """The running executor. Raise before start."""
        if self._executor is None:
            msg = "the tools component is not running"
            raise ToolsUnavailableError(msg)
        return self._executor

    async def start(self, ctx: AppContext) -> None:
        """Start the registry and the monitor, and build the executor."""
        self.registry = HARegistry(ctx.ha)
        self.registry_handle.registry = self.registry
        # The HA outage ends only when the registry loaded too (TASK-136).
        ctx.states.attach_registry(self.registry)
        self.audit = AuditLog(ctx.db)
        self.monitor = ScopeMonitor(
            ctx.db,
            AgentReader(ctx.db),
            ctx.ha,
            self._events,
            known_entities=_StateIds(ctx),
        )
        self.registry.add_reload_listener(self.monitor.on_reload)
        shadow_log = ShadowLog(ctx.db)
        env = ToolEnv(
            ha=ctx.ha,
            states=ctx.states,
            registry=self.registry,
            knowledge=self.knowledge,
            history=self.history,
            agent_state=self.agent_state,
            pipeline=self.pipeline,
            entities=self.entities,
            calls=self.calls,
            manage=self.manage,
            manage_writer=self.manage_writer,
            workspaces=self.workspaces,
            sandbox=self.sandbox,
            skills=self.skills,
            models=self.models,
            sub_agents=self.sub_agents,
            peers=self.peers,
            pins=self.pins,
            forks=self.forks,
            rule_checks=self.rule_checks,
            outputs=self.outputs,
            shadow=shadow_log,
            shadow_overlay=shadow_log,
            radio=self.radio,
        )
        self._executor = ToolExecutor(
            env, self.audit, tools=tools_with(self.harness_tools)
        )
        await self.registry.start()

    async def stop(self) -> None:
        """Stop the registry."""
        self._executor = None
        if self.registry is not None:
            await self.registry.stop()
            self.registry = None


class _StateIds:
    """An iterable view of the entity IDs in the state cache."""

    def __init__(self, ctx: AppContext) -> None:
        self._states = ctx.states

    def __iter__(self) -> Iterator[str]:
        return (state.entity_id for state in self._states)
