"""The delivery of ``output_event`` messages (link revision 21, TASK-272).

An event output has its own message, because the app can leave out a snapshot
that a newer one replaces. The message fires the event entity once. A snapshot
never fires.

The entity can be missing for a short time: HA adds it after the snapshot. The
inbox holds the events of such an output in their order, for at most
``EVENT_WAIT`` seconds after their receipt. It never fires an event later. Each
event gets one ``output_event_result`` message, which has no response.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .link import LinkError
from .values import text

if TYPE_CHECKING:
    from .runtime import HagentRuntime

# The longest time from the receipt of an event to the state write, in seconds.
EVENT_WAIT = 3.0
# The number of handled event IDs that the inbox remembers.
MAX_HANDLED = 1000
# The most events that wait for one entity.
MAX_WAITING = 100

UNKNOWN_OUTPUT = "unknown_output"
ENTITY_DISABLED = "entity_disabled"
NOT_READY = "not_ready"
INVALID_EVENT = "invalid_event"

MESSAGES = {
    UNKNOWN_OUTPUT: "the integration knows no such event output",
    ENTITY_DISABLED: "the event entity is disabled in Home Assistant",
    NOT_READY: "the event entity is not ready",
    INVALID_EVENT: "the event is not valid for the entity",
}


class EventTarget(Protocol):
    """The entity of an event output."""

    @property
    def ready(self) -> bool:
        """True if the entity can fire now."""

    def fire(self, event_type: str, attributes: Any, context_id: str | None) -> bool:
        """Fire one event. False for an event that the entity does not have."""


@dataclass
class _Waiting:
    """The events of one output that wait for its entity."""

    events: list[tuple[float, Mapping[str, Any]]] = field(default_factory=list)
    cancel: Callable[[], None] | None = None


class EventInbox:
    """The events of all outputs of one config entry."""

    def __init__(self, runtime: HagentRuntime) -> None:
        self._runtime = runtime
        self._targets: dict[str, EventTarget] = {}
        self._waiting: dict[str, _Waiting] = {}
        # A dictionary keeps the order, so the oldest ID goes first.
        self._handled: dict[str, None] = {}

    # ---------------------------------------------------------- entities

    @callback
    def add_target(self, unique_id: str, target: EventTarget) -> Callable[[], None]:
        """Register the entity of an output. Return the function that removes
        it again."""
        self._targets[unique_id] = target

        def remove() -> None:
            if self._targets.get(unique_id) is target:
                del self._targets[unique_id]

        return remove

    @callback
    def flush(self, unique_id: str) -> None:
        """Fire the waiting events of an output whose entity is ready."""
        target = self._targets.get(unique_id)
        if target is None or not target.ready:
            return
        waiting = self._waiting.pop(unique_id, None)
        if waiting is None:
            return
        if waiting.cancel is not None:
            waiting.cancel()
        now = self._runtime.hass.loop.time()
        for deadline, event in waiting.events:
            if now > deadline:
                self._answer(event, NOT_READY)
            else:
                self._fire(target, event)

    # ---------------------------------------------------------- messages

    @callback
    def receive(self, event: Mapping[str, Any]) -> None:
        """Handle one ``output_event`` message."""
        event_id = text(event.get("id"))
        if event_id is None or event_id in self._handled:
            return
        self._handled[event_id] = None
        if len(self._handled) > MAX_HANDLED:
            del self._handled[next(iter(self._handled))]
        unique_id = self._runtime.event_output(event.get("agent_id"), event.get("key"))
        if unique_id is None:
            self._answer(event, UNKNOWN_OUTPUT)
            return
        if self._disabled(unique_id):
            self._answer(event, ENTITY_DISABLED)
            return
        target = self._targets.get(unique_id)
        waiting = self._waiting.get(unique_id)
        if waiting is None and target is not None and target.ready:
            self._fire(target, event)
            return
        if waiting is None:
            waiting = self._waiting[unique_id] = _Waiting()
        if len(waiting.events) >= MAX_WAITING:
            self._answer(event, NOT_READY)
            return
        waiting.events.append((self._runtime.hass.loop.time() + EVENT_WAIT, event))
        if waiting.cancel is None:
            self._arm(unique_id, waiting)

    @callback
    def drop(self) -> None:
        """Forget the waiting events. After a link drop, the app counts their
        delivery as unknown and does not wait for an answer."""
        found, self._waiting = self._waiting, {}
        for waiting in found.values():
            if waiting.cancel is not None:
                waiting.cancel()

    def _arm(self, unique_id: str, waiting: _Waiting) -> None:
        """Wake at the deadline of the oldest event."""
        timer = self._runtime.hass.loop.call_at(
            waiting.events[0][0], self._expire, unique_id
        )
        waiting.cancel = timer.cancel

    @callback
    def _expire(self, unique_id: str) -> None:
        waiting = self._waiting.get(unique_id)
        if waiting is None:
            return
        waiting.cancel = None
        # An entity that HA disabled when it added it never gets ready.
        code = ENTITY_DISABLED if self._disabled(unique_id) else NOT_READY
        now = self._runtime.hass.loop.time()
        late = [event for deadline, event in waiting.events if deadline <= now]
        waiting.events = waiting.events[len(late) :]
        for event in late:
            self._answer(event, code)
        if waiting.events:
            self._arm(unique_id, waiting)
        else:
            del self._waiting[unique_id]

    def _disabled(self, unique_id: str) -> bool:
        entities = er.async_get(self._runtime.hass)
        entity_id = entities.async_get_entity_id("event", DOMAIN, unique_id)
        entry = None if entity_id is None else entities.async_get(entity_id)
        return entry is not None and entry.disabled

    def _fire(self, target: EventTarget, event: Mapping[str, Any]) -> None:
        kind = text(event.get("event_type"))
        attributes = event.get("attributes")
        ok = (
            kind is not None
            and (attributes is None or isinstance(attributes, dict))
            and target.fire(kind, attributes, text(event.get("context_id")))
        )
        self._answer(event, None if ok else INVALID_EVENT)

    def _answer(self, event: Mapping[str, Any], code: str | None) -> None:
        message: dict[str, Any] = {
            "type": "output_event_result",
            "id": event["id"],
            "ok": code is None,
        }
        if code is not None:
            message["error"] = {"code": code, "message": MESSAGES[code]}
        self._runtime.entry.async_create_task(
            self._runtime.hass, self._send(message), "hagent event result"
        )

    async def _send(self, message: dict[str, Any]) -> None:
        client = self._runtime.client
        if client is None:
            return
        try:
            await client.send(message)
        except LinkError:
            # The app counts the delivery as unknown.
            return
