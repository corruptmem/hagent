"""The tools component: the registry, the scope monitor and the executor."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from hagent_app.agents import AgentReader
from hagent_app.http.events import ChangeEvents
from hagent_app.tools.audit import AuditLog
from hagent_app.tools.base import (
    ServiceCallObserver,
    Tool,
    ToolEnv,
    WorkspaceSource,
)
from hagent_app.tools.executor import ToolExecutor, tools_with
from hagent_app.tools.monitor import ScopeMonitor
from hagent_app.tools.registry import HARegistry, RegistryHandle
from hagent_app.tools.shadow import ShadowLog
from hagent_app.tools.stores import (
    EntitySearch,
    KnowledgeStores,
    ModelCaller,
    OutputAccess,
    PeerAccess,
    PinAccess,
    RadioAccess,
)

if TYPE_CHECKING:
    from hagent_app.app import AppContext


class ToolsUnavailableError(RuntimeError):
    """The tools component has not started."""


class ToolsComponent:
    """Owns the tool executor. Other components plug in their stores here
    before the app starts.

    Task-11 sets ``knowledge`` and ``entities``, the ranked entity search
    of ``ha.find_entities``. Task-15 sets ``calls``, which sees each agent
    service call (own-write detection). Task-51.3 sets ``models``, the
    model calls of the ``llm`` tools. Task-55 sets ``peers``. TASK-158 sets
    ``pins``. Task-64 sets ``outputs``.
    """

    name = "tools"

    def __init__(self, events: ChangeEvents | None = None) -> None:
        self._events = events
        self.knowledge: KnowledgeStores | None = None
        self.entities: EntitySearch | None = None
        self.calls: ServiceCallObserver | None = None
        self.workspaces: WorkspaceSource | None = None
        # The model calls of the llm tools (task-51.3).
        self.models: ModelCaller | None = None
        # The messages to peer agents (task-55).
        self.peers: PeerAccess | None = None
        # The pins of chat messages (TASK-158).
        self.pins: PinAccess | None = None
        # The tools of the harnesses (TASK-208.5). No built-in harness has
        # tools of its own since TASK-255.3.
        self.harness_tools: tuple[Tool, ...] = ()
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
            entities=self.entities,
            calls=self.calls,
            workspaces=self.workspaces,
            models=self.models,
            peers=self.peers,
            pins=self.pins,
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
