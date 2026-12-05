"""The parts that every tool shares.

A tool has two steps:

1. ``authorize`` checks the arguments against the scope and returns a
   ``Prepared`` request. It must not change anything.
2. ``run`` acts on the prepared request only, never on the raw arguments.

The executor runs ``authorize``, the approval check and the audit write
before ``run``. A tool reaches HA or a store only in ``run``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Protocol

from pydantic import BaseModel, ConfigDict

from hagent_app.agents.models import Agent

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.ha import HAClient, State
    from hagent_app.sandbox.service import EffectiveLimits, Sandbox
    from hagent_app.tools.manage import ManageReader
    from hagent_app.tools.manage_change import ManageWriter
    from hagent_app.tools.registry import HARegistry
    from hagent_app.tools.shadow_overlay import OverlaySource
    from hagent_app.tools.stores import (
        AgentStateStore,
        EntitySearch,
        ForkAccess,
        HistoryStore,
        KnowledgeStore,
        ModelCaller,
        OperatorAccess,
        OutputAccess,
        PeerAccess,
        PinAccess,
        PipelineStore,
        ShadowRecorder,
        SkillAccess,
        SubAgentAccess,
    )
    from hagent_app.workspace.files import AgentWorkspace


class Args(BaseModel):
    """The base of tool argument models. Unknown arguments fail."""

    model_config = ConfigDict(extra="forbid", frozen=True)


# The denial codes of an approval gate. They live here, not in the
# executor, so that the approvals package can import them without an
# import cycle (tools.executor -> ha_tools -> ... -> approvals).
# The source of each call of a code turn, also of a command of the turn
# (``code/conversation.py`` ``SOURCE``, TASK-86).
TURN_SOURCE = "code_turn"
APPROVAL_DENIAL_CODES = frozenset(
    {
        "approval_rejected",
        "approval_timeout",
        "approval_unavailable",
        "approval_stale",
        # TASK-86: the gate filed an asynchronous request; the call did not
        # run, and the decision reaches the agent later.
        "approval_pending",
        # TASK-86 review S1: the agent has too many open requests; the gate
        # filed nothing.
        "request_limit",
    }
)


@dataclass(frozen=True, slots=True)
class ApprovalOutcome:
    """The answer of an approval gate.

    ``accepted`` is True only if an approver accepted the call. For a
    denial, ``code`` is one of ``APPROVAL_DENIAL_CODES``. The executor maps
    any other code to ``approval_rejected``. For an accept, ``request_id``
    and ``approver`` name the approval request and the HA user who
    accepted it, if the gate knows them.
    """

    accepted: bool
    code: str = "approval_rejected"
    message: str = "the approver did not accept the call"
    request_id: str | None = None
    approver: str | None = None


@dataclass(frozen=True, slots=True)
class ToolContext:
    """One tool call's view of its invocation.

    ``agent`` is the definition snapshot that the invocation keeps from
    start to end (design section 9.6). The executor takes the agent ID from
    here, never from the model arguments. With ``dry_run``, the executor
    checks and records a change but does not make it (a test invocation,
    design section 7.2). ``source`` is the invocation source of the turn
    (design section 9.1), from ``TurnInput.source`` only. The approval
    gate sends a request of a ``chat`` turn to the chat, not to a phone.
    ``origin`` is ``code`` for a call from the code of a code agent through
    the client library (design-code-first 10.2), else ``None``. The
    executor then records each call in the audit log, and it refuses a call
    that needs approval with ``approval_required``: the code cannot wait for
    a person. ``shadow`` marks a call of a code agent in shadow mode
    (design-code-first 16): the executor runs the scope and approval checks,
    and then acts on each call of a write tool as ``Tool.shadow_action``
    says. ``shadow`` comes from the definition of the snapshot, so each
    context of a shadow agent is a shadow context, also one that a caller
    makes without the flag (fail closed). ``force_shadow`` makes a shadow
    context for an agent whose snapshot says ``live``: the code runtime sets
    it when the current definition says ``shadow`` (a switch during an
    invocation). ``record_own`` makes a shadow call record a write to the
    agent's own private store too, instead of running it: the default call
    of a command of the conversation (design-code-first 10.4) changes no
    data. ``live`` is the choice of such a call (``hagent --live`` or
    ``HAGENT_LIVE=1``), or ``None`` for every other call. The audit request
    of the call keeps it.

    Asynchronous approvals (TASK-86): with ``deferred``, the approval gate
    files a request and returns ``approval_pending`` at once, so that a code
    turn goes on. ``tool_call_id`` is the call ID of the model, and
    ``arguments`` the raw arguments of the call (the executor sets it for
    the gate). ``approved_request`` names the accepted request when the app
    runs an accepted call again: the gate accepts only that call.
    """

    agent: Agent
    invocation_id: str | None = None
    dry_run: bool = False
    source: str | None = None
    origin: str | None = None
    force_shadow: bool = False
    record_own: bool = False
    live: bool | None = None
    deferred: bool = False
    tool_call_id: str | None = None
    arguments: Mapping[str, Any] | None = None
    approved_request: str | None = None

    @property
    def definition(self) -> AgentDefinition:
        """The agent definition of the snapshot."""
        return self.agent.definition

    @property
    def shadow(self) -> bool:
        """True for a call in shadow mode (design-code-first 16)."""
        return self.force_shadow or self.agent.definition.mode == "shadow"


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


class WorkspaceSource(Protocol):
    """Gives the analysis workspace of an agent (design section 13.5)."""

    def for_agent(self, agent: Agent) -> AgentWorkspace:
        """The workspace of the agent snapshot, with its quota."""
        ...


class SandboxSource(Protocol):
    """Gives the code sandbox and the limits of a run (design section 19.1)."""

    def service(self) -> Sandbox:
        """The running sandbox service. Raise ``ToolUnavailableError``."""
        ...

    def limits_for(self, definition: AgentDefinition) -> EffectiveLimits:
        """The limits of a run for this definition."""
        ...


@dataclass(frozen=True, slots=True)
class ToolEnv:
    """The services that tools can use.

    ``manage`` is the read-only view of the management data for the
    ``manage`` read tools (task-31.1). ``manage_writer`` is the write path
    of the ``manage`` change tools (task-31.2). It is the only handle in
    the tool services that is meant to change agent definitions, the rules
    of any agent, stores and settings. Each tool gets the same env. The
    gate is this: only the change tools in ``tools/manage_change.py`` use
    ``manage_writer`` (a test checks the source), and the executor refuses
    each of them with ``tool_off`` when the definition does not turn on the
    ``manage`` group. ``workspaces`` gives the analysis workspace of the
    invocation agent (design section 13.5). ``sandbox`` runs code for the
    ``sandbox`` tool group (design section 19.1). ``skills`` is the skill
    library (design section 13.7): the ``skill`` tools and the fallback
    skills of the prompt read it. ``models`` sends the model calls of the
    ``self.ask_model`` and ``self.decide`` tools (ADR 2026-11-22).
    ``sub_agents`` serves the sub-agent tools (task-51.5): the second
    deliberate path to a definition writer. Only
    ``tools/sub_agent_tools.py`` uses it (a test checks the source), and it
    acts only on the sub-agents of the invocation agent, inside the bounds
    of its core. ``peers`` serves the peer tools (task-55): only
    ``tools/peer_tools.py`` uses it (a test checks the source), and it sends
    only the messages that both cores allow. ``forks`` starts the forks
    of the ``self.fork`` tool (task-58), always for the invocation agent.
    ``outputs`` stores the values of ``output.set`` (task-64), always for
    the invocation agent. ``shadow`` stores the would-be writes of code
    agents in shadow mode (task-66.7). ``shadow_overlay`` gives the read
    tools of a shadow agent its own would-be writes (TASK-79,
    ``tools/shadow_overlay.py``). It is not ``shadow``: a conversation copy
    of the executor replaces ``shadow`` and keeps the overlay.
    """

    ha: HAClient
    states: StateView
    registry: HARegistry
    knowledge: KnowledgeStore | None = None
    history: HistoryStore | None = None
    agent_state: AgentStateStore | None = None
    pipeline: PipelineStore | None = None
    entities: EntitySearch | None = None
    calls: ServiceCallObserver | None = None
    manage: ManageReader | None = None
    manage_writer: ManageWriter | None = None
    workspaces: WorkspaceSource | None = None
    sandbox: SandboxSource | None = None
    skills: SkillAccess | None = None
    models: ModelCaller | None = None
    sub_agents: SubAgentAccess | None = None
    peers: PeerAccess | None = None
    operator: OperatorAccess | None = None
    # The pins of chat messages of code agents (TASK-158).
    pins: PinAccess | None = None
    forks: ForkAccess | None = None
    outputs: OutputAccess | None = None
    shadow: ShadowRecorder | None = None
    shadow_overlay: OverlaySource | None = None


@dataclass(frozen=True, slots=True)
class Prepared:
    """A request that passed the scope check.

    ``request`` is the JSON form for the audit log. ``payload`` is what
    ``run`` uses. ``services`` and ``entities`` are for the approval check.
    ``previous`` is the previous version of an ``admin`` change.
    ``approval_required`` marks a writing call for approval, for example
    when the entity scan of an ``admin`` call could not finish.

    ``diff`` is the change of a ``manage`` change tool against the current
    state (task-31.2). The approval request stores it, so the approver sees
    the change that ``run`` makes. ``recheck`` returns why the target of
    the call changed after ``authorize``, or ``None``. The approval flow
    runs it after an accept: a reason denies the call with
    ``approval_stale``. The executor sets ``approval_id`` and
    ``approved_by`` after an accept. They do not change ``payload``.

    ``read_only`` marks one call of a tool that ``writes`` as a read, for
    example a response-only service on the read path of
    ``ha.call_service``. The executor then handles it as a read: no audit
    row as a change, and a dry run runs it. Service and entity approval
    still applies to it.

    ``recorded_only`` (TASK-147) marks the request to the approver of a
    shadow call that the app records and does not carry out. The executor
    sets it before the approval. The approval request tells the approver,
    and the run of an accepted request stays recorded only. The agent
    never sees it.
    """

    request: Mapping[str, Any]
    payload: Any = None
    services: frozenset[str] = frozenset()
    entities: frozenset[str] = frozenset()
    previous: Any = None
    previous_note: str | None = None
    approval_required: bool = False
    diff: Any = None
    recheck: Callable[[], Awaitable[str | None]] | None = None
    approval_id: str | None = None
    approved_by: str | None = None
    read_only: bool = False
    recorded_only: bool = False
    # The path that the call took, for the audit log. ``None`` keeps the
    # level of the tool (``Tool.level``).
    audit_level: str | None = None


def call_writes(tool: Tool, prepared: Prepared) -> bool:
    """True if this call changes HA or a store (``Tool.writes``)."""
    return tool.writes and not prepared.read_only


def call_changes_ha(tool: Tool, prepared: Prepared) -> bool:
    """True if this call changes HA (``Tool.changes_ha``)."""
    return tool.changes_ha and not prepared.read_only


# What the executor does with a write in shadow mode (design-code-first 16):
# ``record`` stores it as a would-be write and does not run it, ``run`` runs
# it for real (a write that stays in the agent's own data), ``refuse`` fails
# it with ``read_only``, as a store with read access only does.
type ShadowAction = Literal["record", "run", "refuse"]
# The kinds of a would-be write.
type ShadowKind = Literal["ha_write", "output", "peer_message", "write"]


@dataclass(frozen=True, slots=True)
class ShadowEntry:
    """One would-be write of a shadow call, for one target.

    ``target`` names what the write acts on: the service, the admin command,
    the output key or the peer agent ID. ``arguments`` is the JSON form of
    the call, in the form of the audit request. ``value`` is the value of an
    output. ``entities`` are the HA entities that the call names.
    """

    kind: ShadowKind
    target: str | None
    arguments: Mapping[str, Any]
    value: Any = None
    entities: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class ToolResult:
    """The result of one tool call, for the model.

    ``recorded`` is the audit request of a write of a shadow call that the
    executor recorded and did not run (design-code-first 16), else
    ``None``. It is for the app only: the JSON form (``to_data``) never has
    it, so the agent sees the same result in shadow mode and in live mode
    (TASK-146). The channel of a command uses it for the reply of a dry run
    (``code/cli_channel.py``).
    """

    ok: bool
    data: Any = None
    error_code: str | None = None
    error: str | None = None
    audit_id: int | None = None
    recorded: Mapping[str, Any] | None = None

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
    # The text of the client library of code agents, when it differs from
    # ``description`` (design-code-first 6: agent.toml owns some items).
    code_description: ClassVar[str | None] = None
    args_model: ClassVar[type[Args]]
    # True if the tool changes HA. The executor writes the audit log for it.
    changes_ha: ClassVar[bool] = False
    # True if the tool changes HA or a store. A dry run skips ``run``.
    writes: ClassVar[bool] = False
    # True if the audit log records each permitted call, also a read. The
    # executor then writes the audit row before ``run``, as for a change.
    audited: ClassVar[bool] = False
    # Other tool groups and tool names whose approval rules also apply to
    # this tool, for example ``knowledge.write`` for a tool that writes to
    # a store from another group.
    approval_refs: ClassVar[tuple[str, ...]] = ()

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
            return definition.tools.ha.level
        return self.group

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        """What a shadow call of this write does (design-code-first 16).

        The default records the call and never runs it: a new write tool
        never reaches HA in shadow mode unless it says otherwise.
        """
        return "record"

    async def recorded_result(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> Any:
        """The result of a recorded shadow call (TASK-146).

        Shadow mode is invisible to the agent: the result must have the
        shape and the values of the result of ``run``, as far as the app can
        know them without the write. A write tool that records overrides
        it. The default is the result of a write with no data.
        """
        return None

    def shadow_entries(self, prepared: Prepared) -> list[ShadowEntry]:
        """The would-be writes of one recorded shadow call."""
        services = sorted(prepared.services)
        return [
            ShadowEntry(
                kind="ha_write" if self.changes_ha else "write",
                target=services[0] if len(services) == 1 else None,
                arguments=dict(prepared.request),
                entities=prepared.entities,
            )
        ]

    @abstractmethod
    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: Any) -> Prepared:
        """Check the scope. Raise ``ScopeDeniedError``. Change nothing."""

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
