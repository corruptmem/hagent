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


class AgentStateStore(Protocol):
    """Triggers, outputs and devices: the agent state (design section 7).
    TASK-255.3 removed the rules with the pipeline harness."""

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


class ModelCaller(Protocol):
    """Model calls for the ``llm.ask`` and ``llm.decide`` tools.

    ``tools/model_access.py`` (``ModelAccess``) implements it. The providers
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
