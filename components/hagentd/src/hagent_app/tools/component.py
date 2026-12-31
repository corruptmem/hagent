"""The tools component: the registry, the scope monitor and the executor."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from hagent_app.agents import AgentReader
from hagent_app.ha.config_api import HAConfigApi
from hagent_app.http.events import ChangeEvents
from hagent_app.tools.audit import AuditLog
from hagent_app.tools.base import (
    ServiceCallObserver,
    Tool,
    ToolEnv,
)
from hagent_app.tools.basis import Definitions, Grounds
from hagent_app.tools.executor import ToolExecutor, tools_with
from hagent_app.tools.monitor import ScopeMonitor
from hagent_app.tools.notes import EntityNotes, NoteBook
from hagent_app.tools.registry import HARegistry, RegistryHandle
from hagent_app.tools.stores import (
    OutputAccess,
    PeerAccess,
    PinAccess,
    RadioAccess,
)

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.ha.config_files import FilesLink


class ToolsUnavailableError(RuntimeError):
    """The tools component has not started."""


class ToolsComponent:
    """Owns the tool executor. Other components plug in their stores here
    before the app starts.

    Task-15 sets ``calls``, which sees each agent
    service call (own-write detection). Task-55 sets ``peers``. TASK-158 sets
    ``pins``. Task-64 sets ``outputs``.
    """

    name = "tools"

    def __init__(self, events: ChangeEvents | None = None) -> None:
        self._events = events
        self.calls: ServiceCallObserver | None = None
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
        # The notes of entities and devices (TASK-291).
        self.notes: NoteBook | None = None
        # The config files of HA (TASK-300). ``app.py`` sets it.
        self.files: FilesLink | None = None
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
        self.notes = NoteBook(EntityNotes(ctx.ha, lambda: self.registry), ctx.ha)
        await self.notes.start()
        env = ToolEnv(
            ha=ctx.ha,
            states=ctx.states,
            registry=self.registry,
            grounds=Grounds(
                Definitions(AgentReader(ctx.db), self._events),
                ctx.ha,
                lambda: self.registry,
            ),
            calls=self.calls,
            peers=self.peers,
            pins=self.pins,
            outputs=self.outputs,
            radio=self.radio,
            notes=self.notes,
            config=HAConfigApi(ctx.config.ha_url, ctx.config.ha_token),
            files=self.files,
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
