"""The parts that every tool shares.

A tool has two steps:

1. ``authorize`` checks the arguments against the scope and returns a
   ``Prepared`` request. It must not change anything.
2. ``run`` acts on the prepared request only, never on the raw arguments.

The executor runs ``authorize`` and the audit write before ``run``. A tool
reaches HA or a store only in ``run``. When something that the check read
changed during the audit write, the executor runs ``authorize`` again.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Protocol

from pydantic import BaseModel, ConfigDict

from hagent_app.agents.models import Agent

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.ha import HAClient, State
    from hagent_app.ha.config_api import HAConfigApi
    from hagent_app.ha.config_files import FilesLink
    from hagent_app.tools.basis import Grounds
    from hagent_app.tools.notes import NoteBook
    from hagent_app.tools.registry import HARegistry
    from hagent_app.tools.stores import (
        OutputAccess,
        PeerAccess,
        PinAccess,
        RadioAccess,
    )


class Args(BaseModel):
    """The base of tool argument models. Unknown arguments fail."""

    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True, slots=True)
class ToolContext:
    """One tool call's view of its invocation.

    ``agent`` is the definition snapshot that the invocation keeps from
    start to end (design section 9.6). The executor takes the agent ID from
    here, never from the model arguments. With ``dry_run``, the executor
    checks and records a change but does not make it. ``source`` is the
    invocation source of the call (design section 9.1). ``origin`` is
    ``machine`` for a call from the channel of a machine (design-machine
    section 5.2), else ``None``. The executor then records each call in the
    audit log. ``tool_call_id`` is the call ID of the model.
    """

    agent: Agent
    invocation_id: str | None = None
    dry_run: bool = False
    source: str | None = None
    origin: str | None = None
    tool_call_id: str | None = None

    @property
    def definition(self) -> AgentDefinition:
        """The agent definition of the snapshot."""
        return self.agent.definition


class StateView(Protocol):
    """The read interface of the state cache that tools use.

    ``StateCache`` implements it. A test invocation gives the executor an
    overlay with sample states (``ToolExecutor.with_states``).
    """

    def get(self, entity_id: str) -> State | None:
        """The state of one entity, or ``None``."""

    def __iter__(self) -> Iterator[State]:
        """Every state."""

    @property
    def ready(self) -> bool:
        """True after the first full load of the states."""

    @property
    def stale(self) -> bool:
        """True while the states may not match HA."""


class ServiceCallObserver(Protocol):
    """Sees each service call that an agent makes (design section 12).

    The scheduler (task-15) uses it to link state changes to the agent that
    caused them. ``call_started`` runs before the call goes to HA.
    ``call_finished`` runs after it, with the context ID of the result, or
    ``None`` if the call failed.
    """

    def call_started(self, agent_id: str) -> int:
        """Record a call that starts. Return a token for the call."""
        ...

    def call_finished(self, token: int, context_id: str | None) -> None:
        """Record the end of the call with ``token``."""
        ...


@dataclass(frozen=True, slots=True)
class ToolEnv:
    """The services that tools can use.

    Each tool gets the same env. No handle in it changes an agent
    definition. ``peers`` serves the peer tools (task-55):
    only ``tools/peer_tools.py`` uses it (a test checks the source), and it
    sends only the messages that both cores allow. ``outputs`` stores the
    values of ``output.set`` (task-64), always for the invocation agent.
    """

    ha: HAClient
    states: StateView
    registry: HARegistry
    # Tells if a permission still holds after a wait (``tools/basis.py``).
    grounds: Grounds
    calls: ServiceCallObserver | None = None
    peers: PeerAccess | None = None
    # The pins of chat messages (TASK-158).
    pins: PinAccess | None = None
    outputs: OutputAccess | None = None
    # The reads of the radio store (TASK-254.3): only the radio tools use it.
    radio: RadioAccess | None = None
    # The notes of entities and devices (TASK-291).
    notes: NoteBook | None = None
    # For ``Tool.run`` only: check the permission of this call again when it can
    # have changed. It raises ``ScopeDeniedError``. A tool that waits before it changes
    # something calls it directly before the change.
    check: Callable[[], Awaitable[object]] | None = None
    # The automations in the files of HA (TASK-290): only the automation tools
    # use it, and only to read.
    config: HAConfigApi | None = None
    # The config files of HA (TASK-300): only the config file tools use it, and only
    # to read.
    files: FilesLink | None = None


@dataclass(frozen=True, slots=True)
class Prepared:
    """A request that passed the scope check.

    ``request`` is the JSON form for the audit log. ``payload`` is what
    ``run`` uses. ``services`` and ``entities`` are the HA services and
    entities that the call names. ``previous`` is the previous version of an
    ``admin`` change.

    ``diff`` is the change of a ``manage`` change tool against the current
    state (task-31.2). A dry run returns it.

    ``read_only`` marks one call of a tool that ``writes`` as a read, for
    example a response-only service on the read path of
    ``ha.call_service``. The executor then handles it as a read: no audit
    row as a change, and a dry run runs it.
    """

    request: Mapping[str, Any]
    payload: Any = None
    services: frozenset[str] = frozenset()
    entities: frozenset[str] = frozenset()
    previous: Any = None
    previous_note: str | None = None
    diff: Any = None
    read_only: bool = False
    # The path that the call took, for the audit log. ``None`` keeps the
    # level of the tool (``Tool.level``).
    audit_level: str | None = None


def call_writes(tool: Tool, prepared: Prepared) -> bool:
    """True if this call changes HA or a store (``Tool.writes``)."""
    return tool.writes and not prepared.read_only


def call_changes_ha(tool: Tool, prepared: Prepared) -> bool:
    """True if this call changes HA (``Tool.changes_ha``)."""
    return tool.changes_ha and not prepared.read_only


@dataclass(frozen=True, slots=True)
class ToolResult:
    """The result of one tool call, for the model."""

    ok: bool
    data: Any = None
    error_code: str | None = None
    error: str | None = None
    audit_id: int | None = None

    def to_data(self) -> dict[str, Any]:
        """The JSON form of the result."""
        if self.ok:
            return {"ok": True, "data": self.data}
        return {"ok": False, "error": {"code": self.error_code, "message": self.error}}


class ToolUnavailableError(Exception):
    """A store that the tool needs is not installed."""


class Tool(ABC):
    """One tool. Subclasses set the class variables and the two steps."""

    name: ClassVar[str]
    group: ClassVar[str]
    description: ClassVar[str]
    args_model: ClassVar[type[Args]]
    # True if the tool changes HA. The executor writes the audit log for it.
    changes_ha: ClassVar[bool] = False
    # True if the tool changes HA or a store. A dry run skips ``run``.
    writes: ClassVar[bool] = False
    # True if the audit log records each permitted call, also a read. The
    # executor then writes the audit row before ``run``, as for a change.
    audited: ClassVar[bool] = False
    # False if ``authorize`` reads only the definition, not the HA
    # registries. A change of the registries then needs no new check.
    checks_registry: ClassVar[bool] = True
    # True if ``run`` reads HA in pages. Each page is a new read, so the
    # executor gives the tool a client that checks before each command.
    paged: ClassVar[bool] = False
    # True if the answer is private content that ``run`` waited for. The
    # executor then checks the permission again before it gives the answer.
    checks_answer: ClassVar[bool] = False

    def audit_request(self, arguments: Mapping[str, Any]) -> dict[str, Any] | None:
        """The audit form of the raw arguments of a call, before the scope
        check. The executor uses it for the audit row of a call that fails
        before ``authorize`` returns. A tool whose arguments hold large text
        returns a digest (review 66.8.3 S1). It never raises."""
        return dict(arguments)

    def available(self, definition: AgentDefinition) -> bool:
        """True if the definition turns on this tool."""
        return definition.tools.enabled(self.group)

    def level(self, definition: AgentDefinition) -> str:
        """The scope level, for the audit log."""
        if self.group == "ha":
            return definition.tools.ha.access_level
        return self.group

    @abstractmethod
    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: Any) -> Prepared:
        """Check the scope. Raise ``ScopeDeniedError``. Change nothing.

        The executor can call it again for one call, with the same
        arguments (``tools/basis.py``)."""

    @abstractmethod
    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        """Act on the prepared request. Return JSON data."""


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool's description for a model provider."""

    name: str
    group: str
    description: str
    parameters: dict[str, Any] = field(default_factory=dict)
