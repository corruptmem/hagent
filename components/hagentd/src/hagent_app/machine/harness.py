"""The machine harness as the router sees it (TASK-210.3, TASK-210.16).

The app binds ``MachineHarness`` only when the availability check passed
(design-machine section 14). Without it, the router refuses each
invocation of a machine agent with ``harness_unavailable``.

The outer shell provisions a machine when the operator creates the agent,
starts it while the agent is on, stops it when the agent is turned off,
and removes it with the agent (``changed``). Each change converges the
machine to the agent as it is at that time.

Delivery goes through the inbox (design-machine section 7.1). Each
invocation puts one inbox item into the inbox of the agent. The agent
reads it from the channel. The steps of ``run``:

1. Put the item. A restarted chat invocation finds its item again.
2. Release the lane of the router: the next chat message or trigger goes
   into the inbox at once, so the chat stays usable and triggers merge.
3. Start the machine if it does not run.
4. Wait for the end of the item: the ack, the result, the deadline or
   the failure.

The invocation ends with the path ``machine``.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

from hagent_app.common.inboxes import ANSWERS
from hagent_app.common.outside import outside_name, outside_note
from hagent_app.common.people import stored_fields
from hagent_app.harness.interface import AgentChange, BaseHarness, HarnessRun, Merged
from hagent_app.harness.kinds import MACHINE
from hagent_app.json_schema import SchemaRefusedError, safe_validator, schema_errors
from hagent_app.machine.a2a import A2aError, Delivered, PeerMessage
from hagent_app.machine.inbox import Ended, Inbox, InboxError, Item
from hagent_app.router.models import (
    INPUT_MADE_KEY,
    INPUT_SOURCE,
    OUTSIDE_KEY,
    PEER_KEY,
    PERSON_KEY,
    ROOM_KEY,
)

if TYPE_CHECKING:
    from hagent_app.agents import Agent
    from hagent_app.harness.descriptor import HarnessDescriptor
    from hagent_app.machine.messages import Messages
    from hagent_app.router.models import InvocationRequest, InvocationResult

_LOG = logging.getLogger(__name__)

# The code of an invocation that the machine did not take in time
# (design-machine section 4.2).
MACHINE_BUSY = "machine_busy"
INBOX_FULL = "inbox_full"
INBOX_FAILED = "inbox_failed"
NO_RESULT = "no_result"
INBOX_REMOVED = "inbox_removed"
# The operator stopped the turn of the item.
INBOX_STOPPED = "inbox_stopped"
# The machine harness does not take Assist requests yet: Assist is not
# designed for machines (no thread for each conversation).
MACHINE_ASSIST_UNSUPPORTED = "machine_assist_unsupported"
PATH = "machine"
# The router sources of each item kind (section 7.1).
TRIGGER_SOURCES = {
    "schedule": "Schedule",
    "event": "Event",
    "review": "Review",
    "input": "Input change",
}
INVOCATION_SOURCES = frozenset({"invoke", "ai_task", "ai_task_evaluate", "parent"})
# The caller keys that name a trigger (``data.trigger`` of a trigger item).
_TRIGGER_KEYS = (
    "trigger",
    "trigger_id",
    "schedule",
    "schedule_id",
    "subscription",
    "subscription_id",
    "review",
    "input",
)
# Keys of the caller data that only the router reads.
_INTERNAL_KEYS = frozenset({"after_invocation", "chat", "draft", INPUT_MADE_KEY})
MAX_PEER_TEXT = 4000
DEFAULT_INVOCATION_SECONDS = 60


class MachineRuntime(Protocol):
    """The outer shell as the harness uses it (``MachineComponent``)."""

    async def ensure(self, agent_id: str) -> None:
        """Provision the machine if needed, open its channel and start it."""
        ...

    async def halt(self, agent_id: str) -> None:
        """Stop the machine. Keep the machine and its channel."""
        ...

    async def converge(self, agent_id: str, *, updated: bool = False) -> None:
        """Make the machine match the agent as it is now. ``updated`` is
        true for a saved change of the agent: a new definition version
        gets a machine version first (TASK-210.7)."""
        ...

    def delivery(self) -> Delivery | None:
        """The inbox and the messages, or ``None`` before the start."""
        ...


class PeerPort(Protocol):
    """The A2A service as the harness uses it (``a2a.A2a``)."""

    async def has_port(self, agent: Agent) -> bool:
        """True when a peer message goes to the ``a2a`` port: the agent has
        one, and the operator did not stop its machine."""
        ...

    async def deliver(
        self, receiver: Agent, peer: PeerMessage, release: Callable[[], None]
    ) -> Delivered | None:
        """Send the message to the ``a2a`` port, or return ``None`` when the
        agent has no ``a2a`` port now. Call ``release`` when the message holds
        its place in the order of its sender. Raise ``A2aError``."""
        ...


@dataclass(frozen=True, slots=True)
class Delivery:
    """The services of the delivery through the inbox."""

    inbox: Inbox
    messages: Messages
    invocation_seconds: Callable[[], int] = lambda: DEFAULT_INVOCATION_SECONDS
    # Peer messages to the ``a2a`` port of the receiver (TASK-210.44).
    peer_port: PeerPort | None = None


@dataclass(frozen=True, slots=True)
class ItemSpec:
    """The inbox item of one invocation."""

    kind: str
    cause: str
    cause_text: str
    data: dict[str, Any]
    merge_key: str | None = None
    deadline: bool = False
    # The app took the change before the put, so the item must not go.
    over_limit: bool = False


def result_problem(schema: Any, result: Any) -> str | None:
    """Why ``result`` fails ``schema``, or ``None``."""
    try:
        errors = schema_errors(safe_validator(schema), result)
    except SchemaRefusedError as err:
        return f"the result schema cannot be applied: {err}"
    if not errors:
        return None
    first = errors[0]
    where = "/".join(str(p) for p in first.absolute_path) or "the result"
    return f"{where}: {first.message}"


def item_result_problem(item: Item, value: Any) -> str | None:
    """The result check of an invocation item (section 7.1): a result type
    ``text`` needs text; a result schema must hold."""
    schema = item.data.get("result_schema")
    if schema is not None:
        return result_problem(schema, value)
    if item.data.get("result_type") == "text" and not isinstance(value, str):
        return "the result type of the agent is text: send a JSON string"
    return None


def _caller(request: InvocationRequest) -> dict[str, Any]:
    return {k: v for k, v in request.caller.items() if k not in _INTERNAL_KEYS}


def _merge_key(request: InvocationRequest) -> str | None:
    """The merge key of a trigger, or ``None`` for a trigger that never merges.

    The changes of one managed input merge (TASK-271): a select, a number, a
    text and a switch hold a state, so only the newest value matters, and a
    slider sends many values. A press of a button is an event: two presses can
    come from two persons, so each one stays an item of its own. So does each
    operation of a to-do list (TASK-272)."""
    caller = request.caller
    for key in ("trigger_id", "schedule_id", "subscription_id"):
        value = caller.get(key)
        if isinstance(value, str | int):
            return f"{request.source}:{key}:{value}"
    if "review" in caller:
        return f"{request.source}:review:{json.dumps(caller['review'], sort_keys=True)}"
    if "input" in caller and request.data.get("platform") not in {"button", "todo"}:
        # An input that the agent deleted and made again is another input.
        made = [caller["input"], caller.get(INPUT_MADE_KEY)]
        return f"{request.source}:input:{json.dumps(made)}"
    return None


def _trigger_text(request: InvocationRequest) -> str:
    title = TRIGGER_SOURCES.get(request.source, "Trigger")
    caller = request.caller
    schedule = request.data.get("schedule")
    note = schedule.get("note") if isinstance(schedule, Mapping) else None
    name = note or caller.get("trigger_id") or caller.get("subscription_id")
    if request.source == INPUT_SOURCE:
        # The name that the agent gave. The value is data of a person or an
        # automation, so it stays out of this text.
        name = request.data.get("name")
    return f"{title} '{name}'" if name else title


def item_spec(  # noqa: PLR0911 - one return for each kind
    request: InvocationRequest, result_type: str
) -> ItemSpec | None:
    """The inbox item of a request (section 7.1), or ``None`` for a source
    that the harness refuses."""
    source = request.source
    caller = request.caller
    if source == "chat":
        # Only the chat has the person of a session. ``user_id`` in the caller
        # data of the integration is another fact: HA names that user.
        person = stored_fields(caller.get(PERSON_KEY))
        answer = caller.get("answer")
        if isinstance(answer, Mapping):
            return ItemSpec(
                "answer",
                "operator",
                f"Answer to '{answer.get('title') or 'a question'}'",
                {
                    "message_id": answer.get("message_id"),
                    "choice": answer.get("choice"),
                    "text": answer.get("text"),
                    **person,
                },
            )
        reply = caller.get("reply_to")
        in_reply_to = answers = None
        if isinstance(reply, Mapping):
            answers = reply.get(ANSWERS)
            in_reply_to = {
                "id": reply.get("message_id"),
                "title": reply.get("title"),
                "quote": reply.get("quote"),
            }
        sent_as = caller.get("client_id")
        return ItemSpec(
            "message",
            "operator",
            "Operator message",
            {
                "text": request.text or "",
                "options": dict(caller.get("options") or {}),
                "options_version": int(caller.get("options_version") or 0),
                "chips": list(caller.get("chips") or []),
                "attachments": list(caller.get("attachments") or []),
                "in_reply_to": in_reply_to,
                **person,
                **({ANSWERS: answers} if answers else {}),
                **({"client_id": sent_as} if sent_as else {}),
            },
        )
    if source == "outside":
        block = caller.get(OUTSIDE_KEY)
        program = dict(block) if isinstance(block, Mapping) else {}
        return ItemSpec(
            "message",
            "outside",
            f"Message from {outside_name(program)}",
            {
                # An older agent shows only this text to its model. So the line
                # that names the sender is a part of it.
                "text": outside_note(program) + (request.text or ""),
                "options": {},
                "options_version": 0,
                "attachments": [],
                "in_reply_to": None,
                # No person of a session wrote it.
                "user_id": None,
                "user_name": None,
                "outside": program,
            },
        )
    if source in TRIGGER_SOURCES:
        trigger = {k: v for k, v in _caller(request).items() if k in _TRIGGER_KEYS}
        return ItemSpec(
            "trigger",
            source,
            _trigger_text(request),
            {"trigger": trigger, "data": dict(request.data)},
            merge_key=_merge_key(request),
            over_limit=source == INPUT_SOURCE,
        )
    if source == "peer":
        block = caller.get(PEER_KEY)
        sender = block if isinstance(block, Mapping) else {}
        name = sender.get("agent_name")
        return ItemSpec(
            "peer",
            "peer",
            f"Message from {name}" if name else "Peer message",
            {
                "sender": {"agent_id": sender.get("agent_id"), "name": name},
                "text": (request.text or "")[:MAX_PEER_TEXT],
            },
        )
    if source == "room":
        block = caller.get(ROOM_KEY)
        mention = block if isinstance(block, Mapping) else {}
        room, sender = mention.get("room") or {}, mention.get("sender") or {}
        name = sender.get("name") or "a person"
        return ItemSpec(
            "room",
            "room",
            f"{name} in {room.get('name')}",
            {
                "room": dict(room),
                "message_id": mention.get("message_id"),
                "sender": dict(sender),
                "text": request.text or "",
            },
        )
    if source == "system":
        return ItemSpec(
            "wake",
            "app",
            "Wake by the app",
            {"event": "app", "data": dict(request.data)},
        )
    if source in INVOCATION_SOURCES:
        return ItemSpec(
            "invocation",
            "invocation",
            f"Invocation ({source})",
            {
                "source": source,
                "text": request.text,
                "data": dict(request.data),
                "result_schema": (
                    None
                    if request.result_schema is None
                    else dict(request.result_schema)
                ),
                "result_type": result_type,
            },
            deadline=True,
        )
    return None


def _end_of_operator(ended: Ended) -> tuple[str, str] | None:
    """The error code and the text of an item that the operator ended."""
    if ended.stopped:
        return INBOX_STOPPED, "the operator stopped the turn"
    if ended.removed:
        return INBOX_REMOVED, "the operator removed the item before the agent got it"
    return None


class MachineHarness(BaseHarness):
    """The machine harness."""

    def __init__(self, runtime: MachineRuntime) -> None:
        self._runtime = runtime
        # The machine starts that run. Each one lives longer than its caller.
        self._starts: set[asyncio.Task[None]] = set()
        # The agents that ``wake`` starts now.
        self._waking: set[str] = set()
        self.now: Callable[[], datetime] = lambda: datetime.now().astimezone()

    @property
    # ty: the base has a writable attribute; this harness has a fixed descriptor.
    def descriptor(self) -> HarnessDescriptor:  # type: ignore[override]  # ty: ignore[incompatible-property-override]
        return MACHINE

    def refusal(
        self, agent: Agent, request: InvocationRequest
    ) -> tuple[str, str] | None:
        del agent
        if request.source == "assist":
            return (
                MACHINE_ASSIST_UNSUPPORTED,
                "A machine agent does not take Assist requests yet.",
            )
        if item_spec(request, "none") is None:
            return (
                "not_supported",
                f"A machine agent does not take {request.source} invocations.",
            )
        return None

    async def resumes(self, request: InvocationRequest, invocation_id: str) -> bool:
        """An invocation waits for its item across an app restart: the item is a
        database row, so the run finds it again, or adds it. Two sources need the
        item: a peer message can have gone to a port of the machine, and the person
        who changed an input got an error."""
        if request.source not in {"peer", INPUT_SOURCE}:
            return True
        delivery = self._runtime.delivery()
        return (
            delivery is not None
            and await delivery.inbox.of_invocation(invocation_id) is not None
        )

    def merge_key(self, agent: Agent, request: InvocationRequest) -> str | None:
        """The inbox and the merge key of the item of a trigger."""
        spec = item_spec(request, agent.definition.result.type)
        if spec is None or spec.merge_key is None:
            return None
        return f"{request.inbox}/{spec.merge_key}"

    async def merge(
        self, agent: Agent, request: InvocationRequest, gone: Collection[str]
    ) -> Merged | None:
        """Merge a new fire of a trigger into its last item, if that one still
        waits in the inbox."""
        spec = item_spec(request, agent.definition.result.type)
        delivery = self._runtime.delivery()
        if delivery is None or spec is None or spec.merge_key is None:
            return None
        item = await delivery.inbox.merge(
            agent.id, spec.kind, spec.data, spec.merge_key, request.inbox, gone
        )
        return None if item is None else Merged(item.invocation_id, "machine")

    def keeps_on_stop(self, run: HarnessRun) -> bool:
        """The invocation stays running when the app stops: its item stays in
        the inbox, and the next start resumes the wait (``resumes``)."""
        del run
        return True

    def deadline(self, agent: Agent, request: InvocationRequest) -> datetime | None:
        spec = item_spec(request, agent.definition.result.type)
        delivery = self._runtime.delivery()
        if delivery is None or spec is None or not spec.deadline:
            return None
        return self.now() + timedelta(seconds=delivery.invocation_seconds())

    async def expire(self, agent_id: str, invocation_id: str) -> None:
        delivery = self._runtime.delivery()
        if delivery is not None:
            await delivery.inbox.cancel(agent_id, invocation_id, leased=True)

    async def cancelled(self, run: HarnessRun) -> None:
        """The operator cancelled the invocation: a queued item ends, so the
        agent never does the work. A leased item stays: the agent has it
        already."""
        delivery = self._runtime.delivery()
        if delivery is None:
            return
        await delivery.inbox.cancel(run.agent.id, run.invocation_id)

    async def run(  # noqa: PLR0911, PLR0912 - one end for each item state
        self, run: HarnessRun
    ) -> InvocationResult:
        agent = run.agent
        request = run.request
        delivery = self._runtime.delivery()
        if delivery is None:
            return await run.fallback(
                "runtime_unavailable", error="the machine harness does not run"
            )
        spec = item_spec(request, agent.definition.result.type)
        if spec is None:
            return await run.refuse(
                "not_supported",
                f"A machine agent does not take {request.source} invocations.",
            )
        item = await delivery.inbox.of_invocation(run.invocation_id)
        if item is None and spec.kind == "peer":
            sent = await self._to_port(run, delivery.peer_port)
            if sent is not None:
                return sent
        if item is None:
            if run.deadline is not None and run.deadline <= self.now():
                return await run.fallback(
                    "runtime_unavailable",
                    error=f"{MACHINE_BUSY}: the deadline passed before the agent"
                    " could get the call",
                )
            try:
                put = await delivery.inbox.put(
                    agent.id,
                    spec.kind,
                    spec.cause,
                    spec.cause_text,
                    spec.data,
                    invocation_id=run.invocation_id,
                    deadline=run.deadline,
                    merge_key=spec.merge_key,
                    over_limit=spec.over_limit,
                    inbox=request.inbox,
                    # The router merged each other trigger when it arrived.
                    merge=request.source == INPUT_SOURCE,
                )
            except InboxError as err:
                if spec.kind == "invocation":
                    return await run.fallback(
                        "runtime_unavailable", error=f"{INBOX_FULL}: {err.message}"
                    )
                return await run.refuse(err.code, err.message)
            if put.item is None:
                return await run.finish(
                    "error",
                    path=PATH,
                    error_code=INBOX_FULL,
                    error="the inbox is full: the item was dropped",
                )
            if put.merged:
                # The trigger merged into a waiting item: that item and its
                # invocation carry the work (section 7.1).
                return await run.finish("ok", path=PATH, result=None)
            item = put.item
            files = [
                str(f.get("id"))
                for f in spec.data.get("attachments") or []
                if isinstance(f, Mapping)
            ]
            if files:
                try:
                    await delivery.messages.attach_operator(agent.id, files, item.id)
                except Exception:
                    _LOG.exception("cannot mark the files of %s as used", item.id)
        # The item is in the inbox: the next message or trigger of the
        # lane may go in now.
        run.release()
        ended_future = await delivery.inbox.watch(item)
        start = self._start(agent.id)
        try:
            # The item can end before the machine runs: the caller does not
            # wait for the start.
            both: set[asyncio.Future[Any]] = {start, ended_future}
            await asyncio.wait(both, return_when=asyncio.FIRST_COMPLETED)
            # A cancelled start: the app stops, and the router ends this run.
            over = start.done() and not start.cancelled()
            failed = start.exception() if over else None
            if failed is not None and not ended_future.done():
                delivery.inbox.forget(item, ended_future)
                # The item stays in the inbox: the agent reads it when its
                # machine runs again.
                return await run.fallback(
                    "runtime_unavailable", error=f"the machine did not start: {failed}"
                )
            ended = await ended_future
        except asyncio.CancelledError:
            delivery.inbox.forget(item, ended_future)
            raise
        if ended.refused is not None:
            return await run.refuse(*ended.refused)
        if (by_operator := _end_of_operator(ended)) is not None:
            # Nobody waits for ever: the caller of an invocation gets the
            # fallback result, and each other invocation is cancelled.
            code, error = by_operator
            if spec.kind == "invocation":
                return await run.fallback(
                    "runtime_unavailable", error=f"{code}: {error}"
                )
            return await run.finish(
                "cancelled", path=PATH, error_code=code, error=error
            )
        if ended.state == "failed":
            return await run.finish(
                "error",
                path=PATH,
                error_code=INBOX_FAILED,
                error=f"the agent did not ack {item.id} after 5 attempts",
            )
        if ended.state == "expired":
            return await run.fallback(
                "runtime_unavailable",
                error=f"{MACHINE_BUSY}: the agent posted no result before the deadline",
            )
        if spec.kind == "invocation":
            latest = await delivery.inbox.get(agent.id, item.id)
            if latest is None or not latest.has_result:
                return await run.finish(
                    "error",
                    path=PATH,
                    error_code=NO_RESULT,
                    error=f"the agent acked {item.id} with no result",
                )
            return await run.finish("ok", path=PATH, result=latest.result)
        if spec.kind in ("message", "answer"):
            reply = await delivery.messages.reply_text(agent.id, item.id)
            return await run.finish("ok", path=PATH, result=reply)
        return await run.finish("ok", path=PATH, result=None)

    async def _to_port(
        self, run: HarnessRun, port: PeerPort | None
    ) -> InvocationResult | None:
        """Send a peer message to the ``a2a`` port of the agent as A2A
        ``SendMessage`` (design-machine section 5.5, TASK-210.44). Return
        ``None`` when the agent has no ``a2a`` port: the message is then an
        inbox item. A failure ends the invocation and never falls back to the
        inbox, so that a message never arrives two times."""
        if port is None or not await port.has_port(run.agent):
            return None
        block = run.request.caller.get(PEER_KEY)
        sender_id = block.get("agent_id") if isinstance(block, Mapping) else None
        if not isinstance(sender_id, str):
            return await run.refuse("peer_not_found", "the message names no sender")
        peer = PeerMessage(sender_id, run.invocation_id, run.request.text or "")
        # The port can need 60 s to come up: ``deliver`` frees the lane when
        # the message holds its place in the order of its sender.
        try:
            sent = await port.deliver(run.agent, peer, run.release)
        except A2aError as err:
            return await run.finish(
                "error", path=PATH, error_code=err.code, error=err.message
            )
        if sent is None:
            # The port went away before the send: nothing reached it, so the
            # message is an inbox item.
            return None
        return await run.finish("ok", path=PATH, result={"a2a": sent.task})

    def _start(self, agent_id: str) -> asyncio.Task[None]:
        """Start the machine in its own task. The end of an invocation never
        cancels it: that would leave a half-started machine."""
        task = asyncio.create_task(
            self._runtime.ensure(agent_id), name=f"machine-start-{agent_id}"
        )
        self._starts.add(task)

        def done(task: asyncio.Task[None]) -> None:
            self._starts.discard(task)
            if not task.cancelled() and (err := task.exception()) is not None:
                _LOG.error("machine of agent %s did not start", agent_id, exc_info=err)

        task.add_done_callback(done)
        return task

    def wake(self, agent_id: str) -> None:
        """Start the machine for the news of a room, which has no invocation.
        One start at a time: the next try comes later (``rooms/news.py``)."""
        if agent_id in self._waking:
            return
        self._waking.add(agent_id)
        self._start(agent_id).add_done_callback(
            lambda _: self._waking.discard(agent_id)
        )

    async def close(self) -> None:
        """Cancel the starts that run: the app stops. The next start of the
        app makes each machine match its agent again."""
        starts = list(self._starts)
        for task in starts:
            task.cancel()
        await asyncio.gather(*starts, return_exceptions=True)

    async def changed(self, change: AgentChange) -> None:
        # The runtime reads the agent again under the lock of the agent, so
        # the end state follows the last change, not the order of the tasks.
        agent = change.agent
        if change.action != "deleted" and (
            agent is None or not MACHINE.owns(agent.definition)
        ):
            return
        await self._runtime.converge(
            change.agent_id, updated=change.action == "updated"
        )
