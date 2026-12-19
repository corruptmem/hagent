"""The store interfaces that the knowledge, memory and self tools use.

Other tasks build the stores: task-11 the knowledge stores, task-10 the
history, task-13 to task-15 the rules and the triggers (TASK-160). The
tools depend only on these protocols, so that each store plugs in later.

The executor checks the scope before it calls a store. It passes the agent
ID from the invocation, never from the model arguments, and it passes only
attached store IDs.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, Protocol

if TYPE_CHECKING:
    from hagent_app.providers.catalogue import CatalogueSort
    from hagent_app.providers.usage import UsageWindow
    from hagent_app.tools.base import ShadowEntry, ToolContext

type StateKind = Literal[
    "rule", "trigger", "output", "device", "schedule", "subscription"
]
type WriteMode = Literal["create", "append", "replace"]
# A check that runs in the same database call as a write, before it. It
# raises ``StoreError`` with the code ``stale`` when the state that a change
# depends on changed. The database runs one call at a time, so the check
# and the write are atomic (the ``manage`` change tools, task-31.2).
type Guard = Callable[[sqlite3.Connection], None]


class StoreError(Exception):
    """A store refused a call, for example on a version conflict.

    The executor returns ``code`` to the model as the ``error_code``.
    ``retry_after`` is the wait in seconds before a retry can pass, if the
    store knows it (for example for ``rate_limited``).
    """

    def __init__(
        self, code: str, message: str, *, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after = retry_after


class EntitySearch(Protocol):
    """Ranked search over the HA entity catalogue (design section 13.3)."""

    async def rank_entities(
        self,
        query: str,
        entity_ids: Sequence[str],
        limit: int,
        *,
        kind: str,
        agent_id: str | None = None,
    ) -> list[str]:
        """The IDs from ``entity_ids`` that match ``query``, best first.
        ``kind`` is the type of the calling agent.

        The caller passes only entities in the agent's scope. The result
        holds no other ID. The query embedding counts towards the budget of
        ``agent_id``, or towards the installation if it is ``None``.
        """
        ...


class KnowledgeStores(Protocol):
    """The stores of each agent type. A tool names the type of its agent
    first, so no call can skip the check of the type (TASK-231.6)."""

    def for_kind(self, kind: str) -> KnowledgeStore:
        """The stores that an agent of the type ``kind`` reaches."""
        ...


class KnowledgeStore(Protocol):
    """Knowledge store content (design section 13.4).

    Each method refuses a store of another agent type (``store_type``).
    """

    async def describe(self, store_ids: Sequence[str]) -> list[dict[str, Any]]:
        """Name, description and size of each store."""
        ...

    async def private_owner(self, store_id: str) -> str | None:
        """The ID of the agent that owns the store, when the store is
        private, else ``None``. A shadow write runs only on such a store of
        the invocation agent (task-66.7)."""
        ...

    async def list_items(self, store_id: str) -> list[dict[str, Any]]:
        """The files and documents in one store."""
        ...

    async def read(
        self, store_id: str, path: str, section: str | None, *, full: bool = False
    ) -> dict[str, Any]:
        """One file or document, or one section of it.

        With ``full``, the result holds the whole content in one part
        (``output_file`` of ``knowledge.read``, design section 13.5).
        """
        ...

    async def search(
        self, store_ids: Sequence[str], query: str, limit: int, *, agent_id: str
    ) -> list[dict[str, Any]]:
        """Hybrid search across the named stores only.

        ``agent_id`` is the invocation agent. The query embedding counts
        towards its budget.
        """
        ...

    async def write(  # noqa: PLR0913
        self,
        store_id: str,
        path: str,
        mode: WriteMode,
        content: str,
        *,
        old_text: str | None,
        base_version: int | None,
        actor_agent_id: str,
    ) -> dict[str, Any]:
        """Create, append to or change a file. Fail on a version conflict."""
        ...

    async def delete_file(
        self, store_id: str, path: str, *, base_version: int | None, actor_agent_id: str
    ) -> None:
        """Delete a file. Documents cannot be deleted this way."""
        ...


class HistoryStore(Protocol):
    """Invocation history and rule statistics (design sections 10.4, 13.3)."""

    async def search(
        self, agent_id: str, query: str, filters: Mapping[str, Any], limit: int
    ) -> list[dict[str, Any]]:
        """Search the history of one agent."""
        ...

    async def turn_owner(self, turn_id: str) -> str | None:
        """The ID of the agent that owns the turn, or ``None``."""
        ...

    async def read_turn(
        self, agent_id: str, turn_id: str, *, full: bool = False
    ) -> dict[str, Any] | None:
        """One turn of the agent in full, or ``None``.

        The tool results are clipped, unless ``full`` is true.
        """
        ...

    async def invocations(
        self, agent_id: str, since: str, until: str | None, limit: int
    ) -> list[dict[str, Any]]:
        """The agent's own invocations that were created in the time range.

        Test invocations are left out. Each record holds the source, the
        times, the input, the result, the status, the cost in USD and the
        tool calls of its agent turns.
        """
        ...

    async def rule_owner(self, rule_id: str) -> str | None:
        """The ID of the agent that owns the rule, or ``None``."""
        ...

    async def rule_stats(self, agent_id: str, rule_id: str) -> dict[str, Any]:
        """The statistics of one rule."""
        ...

    async def rule_coverage(self, agent_id: str, days: int) -> dict[str, Any]:
        """The share of the agent's invocations that rules answered."""
        ...


class AgentStateStore(Protocol):
    """Rules, triggers, outputs and devices: the agent state (design section 7)."""

    async def owner(self, kind: StateKind, item_id: str) -> str | None:
        """The ID of the agent that owns the item, or ``None``."""
        ...

    async def list_items(self, agent_id: str, kind: StateKind) -> list[dict[str, Any]]:
        """The items of one kind that the agent owns."""
        ...

    async def create(
        self,
        agent_id: str,
        kind: StateKind,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Create an item for the agent."""
        ...

    async def update(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Change an item of the agent."""
        ...

    async def set_enabled(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        enabled: bool,
        *,
        guard: Guard | None = None,
    ) -> None:
        """Turn an item of the agent on or off."""
        ...

    async def delete(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        *,
        guard: Guard | None = None,
    ) -> None:
        """Delete an item of the agent."""
        ...

    async def reorder_rules(self, agent_id: str, rule_ids: Sequence[str]) -> list[str]:
        """Set the order of the agent's rules. Each rule appears once."""
        ...

    async def apply_changes(
        self, agent_id: str, changes: Sequence[Mapping[str, Any]], *, reason: str
    ) -> dict[str, Any]:
        """Apply several handler changes as one pipeline version (task-51.3)."""
        ...

    async def rollback_rule(
        self, agent_id: str, rule_id: str, version: int
    ) -> dict[str, Any]:
        """Make an older version of the agent's rule the current version."""
        ...

    async def backtest_rule(
        self, agent: Any, rule_id: str, options: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Run a backtest of one of the agent's rules (design section 10.7).

        ``agent`` is the snapshot of the invocation, for the scope checks.
        ``options`` holds ``version``, ``days``, ``limit`` and ``live``.
        """
        ...

    async def set_rule_state(
        self, agent_id: str, rule_id: str, state: Any, *, guard: Guard | None = None
    ) -> dict[str, Any]:
        """Set the state of the agent's rule: active, shadow or off."""
        ...

    async def invocation_owner(self, invocation_id: str) -> str | None:
        """The ID of the agent of an invocation, or ``None``."""
        ...

    async def test_template(
        self, agent: Any, options: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Render one rule template for the agent (design section 10.9).

        It writes nothing and calls no tool. ``options`` holds ``kind``,
        ``template``, ``rule_id``, ``version``, ``invocation_id`` and
        ``variables``.
        """
        ...


class PipelineStore(Protocol):
    """The pipeline of an agent (ADR 2026-11-22, ``pipeline/service.py``).

    Each method takes the agent ID from the invocation, never from the
    model arguments.
    """

    async def get(self, agent_id: str) -> dict[str, Any]:
        """The current version, its configuration and the live state."""
        ...

    async def history(self, agent_id: str, limit: int = 100) -> list[dict[str, Any]]:
        """The versions, newest first."""
        ...

    async def version(self, agent_id: str, version: int) -> dict[str, Any]:
        """One version with its configuration."""
        ...

    async def diff(
        self, agent_id: str, from_version: int, to_version: int | None
    ) -> dict[str, Any]:
        """The difference between two versions."""
        ...

    async def rollback(
        self, agent_id: str, version: int, *, reason: str, author: str
    ) -> dict[str, Any]:
        """Make an older version current again."""
        ...

    async def set_settings(
        self,
        agent_id: str,
        changes: Mapping[str, Any],
        *,
        reason: str,
        author: str,
    ) -> dict[str, Any]:
        """Change the settings of the pipeline."""
        ...


class ModelCaller(Protocol):
    """Model calls for the ``self.ask_model`` and ``self.decide`` tools.

    ``pipeline/models.py`` (``ModelAccess``) implements it. The providers
    component checks each model before the request (TASK-157). The calls
    are metered and count towards the budget of the agent. ``list_models``
    reads the model catalogue: no model call, no cost.
    """

    async def ask(
        self,
        agent: Any,
        ref: Any,
        *,
        question: str,
        instructions: str | None,
        max_output_tokens: int,
    ) -> dict[str, Any]:
        """Send one question to an allowed chat model."""
        ...

    async def decide(self, agent_id: str, request: Any) -> Any:
        """Send one decision request (``DecisionResult``)."""
        ...

    async def list_models(  # noqa: PLR0913 - keyword-only filters
        self,
        *,
        provider: str | None,
        text: str | None,
        reasoning: bool | None,
        limit: int,
        usage: UsageWindow = "7d",
        purpose: str | None = None,
        sort: CatalogueSort | None = None,
    ) -> dict[str, Any]:
        """The catalogue models that match (``catalogue_listing``), with the
        measured use of each model in the window ``usage`` (TASK-222), in
        the order ``sort`` (TASK-226)."""
        ...

    def model_known(
        self,
        provider: str,
        model: str,
        *,
        decision: bool = False,
        kind: str | None = None,
    ) -> bool:
        """True when the app knows the model (TASK-157). ``kind`` names the
        harness of the caller for a decision model (TASK-208.4)."""
        ...


class SubAgentAccess(Protocol):
    """The sub-agents of a parent agent, for the sub-agent tools (task-51.5).

    ``subagents/service.py`` (``SubAgentService``) implements it. It is the
    second path from a tool to a definition writer, next to the manage
    writer: only ``tools/sub_agent_tools.py`` uses it, and each method acts
    on the live sub-agents of ``parent`` only. ``children`` and
    ``invocation_agent`` are reads of the agent tree for the scope check
    in ``authorize``. The other methods act; a tool calls them only in
    ``run``. A ``SubAgentError`` has a stable ``code``.
    """

    async def children(self, parent_id: str) -> list[Any]:
        """The live sub-agents of the parent (``Agent``)."""
        ...

    async def invocation_agent(self, invocation_id: str) -> str | None:
        """The agent ID of an invocation, or ``None``."""
        ...

    async def create(self, parent: Any, definition: Any) -> Any:
        """Create a sub-agent. Return the ``Agent``."""
        ...

    async def update(
        self, parent: Any, child: Any, definition: Any, enabled: bool | None
    ) -> Any:
        """Change a sub-agent. Return the ``Agent``."""
        ...

    async def delete(self, parent: Any, child: Any, private_store: str) -> list[str]:
        """Delete a sub-agent and its sub-agents."""
        ...

    async def message(  # noqa: PLR0913 - one message, described by its parts
        self,
        parent: Any,
        child: Any,
        *,
        text: str | None,
        data: Mapping[str, Any],
        parent_invocation: str | None,
        wait_seconds: float | None,
    ) -> dict[str, Any]:
        """Send one message to a sub-agent."""
        ...

    async def result(self, parent: Any, invocation_id: str) -> dict[str, Any]:
        """The result of an invocation of a sub-agent."""
        ...

    async def trace(self, parent: Any, invocation_id: str) -> dict[str, Any]:
        """The trace of an invocation of a sub-agent."""
        ...


class PeerAccess(Protocol):
    """Messages to peer agents, for the peer tools (task-55).

    ``peers/service.py`` (``PeerService``) implements it. ``list_peers`` and
    ``check`` are reads for ``authorize``. ``send`` acts; a tool calls it
    only in ``run``. A ``PeerError`` has a stable ``code``.
    """

    async def list_peers(self, sender: Any) -> dict[str, Any]:
        """The peers of the sender and their status."""
        ...

    async def check(self, sender: Any, ref: str, invocation_id: str | None) -> Any:
        """Run every check for one message. Send nothing."""
        ...

    async def send(
        self, sender: Any, ref: str, text: str, invocation_id: str | None
    ) -> dict[str, Any]:
        """Check and send one message. Never wait for an answer."""
        ...


class RadioAccess(Protocol):
    """The reads of the radio store, for the ``radio`` tools (TASK-254.3).

    ``radio/store.py`` (``RadioStore``) implements it. Each method reads
    only. A read of a store that is not open raises ``RuntimeError``.
    """

    async def scanners(self) -> list[dict[str, Any]]:
        """All scanners, with their HA device and area."""
        ...

    async def devices(self, **filters: Any) -> list[dict[str, Any]]:
        """The devices that match the filters, the last heard first."""
        ...

    async def device(self, address: str) -> dict[str, Any] | None:
        """One device in full, or ``None``."""
        ...

    async def history(self, **kwargs: Any) -> dict[str, Any]:
        """The RSSI history of a device, a scanner or a pair."""
        ...

    async def pair_count(self, **kwargs: Any) -> int:
        """The devices that a scanner heard in a range, up to a cap."""
        ...

    async def present(self) -> dict[str, list[dict[str, Any]]]:
        """The present devices and identities."""
        ...


class PinAccess(Protocol):
    """The pins of chat messages of the context agent, for the pin tools
    (TASK-158). ``pins/component.py`` (``PinsComponent``) implements it.
    Each method takes the agent from the tool context, never from the model
    arguments. A tool calls it only in ``run``. A refusal raises
    ``StoreError`` with a stable code (``not_found``, ``pin_limit``)."""

    async def pin(
        self, ctx: Any, *, message_id: str | None, text: str | None, title: str
    ) -> dict[str, Any]:
        """Pin a message of the agent, or post ``text`` and pin it."""
        ...

    async def unpin_own(self, ctx: Any, pin_id: str) -> dict[str, Any]:
        """Unpin a pin of the agent."""
        ...

    async def list_own(self, ctx: Any) -> dict[str, Any]:
        """The open pins of the agent with their replies."""
        ...


class RuleChecks(Protocol):
    """The checks of a rule spec of the ``self`` state tools (task-13).

    The pipeline harness implements it (``pipeline/rules/checks.py``,
    TASK-208.5). ``check`` checks the spec and returns its stored form.
    ``check_refs`` checks the skill references, the sub-agent target and
    the output keys of a handler.
    """

    def check(self, ctx: Any, env: Any, spec: Any) -> dict[str, Any]:
        """Check the spec. Raise ``ScopeDeniedError``."""
        ...

    async def check_refs(self, ctx: Any, env: Any, spec: dict[str, Any]) -> None:
        """Check the references of the spec. Raise ``ScopeDeniedError``."""
        ...


class ForkAccess(Protocol):
    """Forks of the invocation agent, for ``self.fork`` (task-58).

    ``RouterComponent`` implements it. ``fork_room`` is a read for
    ``authorize``. ``start_fork`` acts; the tool calls it only in ``run``.
    It raises an error with a stable ``code`` (``fork_limit``,
    ``agent_off``) when the fork cannot start.
    """

    def fork_room(self, agent_id: str) -> tuple[int, int]:
        """The number of running forks of the agent and the limit."""
        ...

    async def start_fork(
        self, agent_id: str, task: str, *, started_by: str | None
    ) -> dict[str, Any]:
        """Start a fork. Return its fork ID at once."""
        ...


class SkillAccess(Protocol):
    """The skill library as the skill tools and the prompt use it (task-51.2).

    Each method takes the agent ID from the invocation, never from the
    model arguments. ``resolve`` and ``visible`` return only the skills in
    the owner chain of that agent (``skills/service.py``).
    ``read_version`` takes a skill ID that ``resolve`` returned.
    """

    async def visible(self, agent_id: str) -> Sequence[Any]:
        """The skills that the agent sees (``VisibleSkill``)."""
        ...

    async def resolve(self, agent_id: str, name: str) -> Any | None:
        """The skill that ``name`` names for the agent, or ``None``."""
        ...

    async def read_version(self, skill_id: str, version: int | None) -> Any | None:
        """One version (``SkillVersion``) of a resolved skill, or ``None``."""
        ...

    async def agent_write(  # noqa: PLR0913
        self,
        agent_id: str,
        name: str,
        description: str,
        body: str,
        files: Mapping[str, str] | None = None,
        *,
        note: str = "",
        base_version: int | None = None,
    ) -> tuple[Any, bool]:
        """Create or change a skill of the agent (``SkillLibrary``)."""
        ...


class OutputAccess(Protocol):
    """The managed outputs of ``output.set`` (task-64): ``OutputsComponent``.

    Each call takes the agent ID of the invocation. The store reads and
    writes the outputs of that agent only.
    """

    async def output_specs(self, agent_id: str) -> Mapping[str, Any]:
        """The ``OutputSpec`` of each output of the agent, by key."""
        ...

    async def set_values(
        self,
        agent_id: str,
        values: Mapping[str, Any],
        *,
        context_id: str,
        invocation_id: str | None = None,
        attributes: Mapping[str, Mapping[str, Any] | None] | None = None,
    ) -> dict[str, Any]:
        """Store the values. Raise ``StoreError`` for a key or a bad value.
        ``invocation_id`` goes to the write history (TASK-111).
        ``attributes`` holds the attributes of each value (TASK-152)."""
        ...


class ShadowRecorder(Protocol):
    """The would-be writes of code agents in shadow mode (task-66.7):
    ``code.shadow.ShadowLog``.

    The executor calls it for each write of a shadow invocation that it does
    not carry out. Each entry becomes one row with the time, the invocation
    ID and the arguments.
    """

    async def record(
        self,
        ctx: ToolContext,
        tool: str,
        entries: Sequence[ShadowEntry],
        audit_id: int | None,
    ) -> None:
        """Store the entries. Raise on a failure: the call then fails."""
        ...


class ItemStore(Protocol):
    """The item part of ``AgentStateStore``: the store of one kind."""

    async def owner(self, kind: StateKind, item_id: str) -> str | None:
        """The ID of the agent that owns the item, or ``None``."""
        ...

    async def list_items(self, agent_id: str, kind: StateKind) -> list[dict[str, Any]]:
        """The items of one kind that the agent owns."""
        ...

    async def create(
        self,
        agent_id: str,
        kind: StateKind,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Create an item."""
        ...

    async def update(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Change an item."""
        ...

    async def set_enabled(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        enabled: bool,
        *,
        guard: Guard | None = None,
    ) -> None:
        """Turn an item on or off."""
        ...

    async def delete(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        *,
        guard: Guard | None = None,
    ) -> None:
        """Delete an item."""
        ...
