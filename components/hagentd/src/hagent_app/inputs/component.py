"""The managed inputs component (TASK-271).

A machine agent defines its inputs with the ``/inputs`` routes of its channel
(``machine/input_routes.py``). This component keeps them and their values:

- ``put``, ``delete``, ``rows``: the agent makes, changes, removes and lists
  its inputs. ``put`` with the same spec changes nothing, so an agent can send
  its specs at each start.
- ``set_value``: the agent sets a value itself. This makes no inbox item.
- ``change``: a change from HA, through the integration link. It becomes an
  inbox item of the agent (router source ``input``).
- ``link_inputs``: the inputs of the agent snapshot of the link.
- ``DELETE api/agents/{id}/inputs/{key}``: the user deletes one input. The
  list is a part of ``GET api/agents/{id}/outputs``.

A change from HA (``change``):

1. The app checks the agent, the value, the rate and the room of the inbox. It
   never trusts the integration.
2. It stores the value, then gives the change to the router. So an agent that
   reads its item also reads the new value.
3. It waits until the item is in the inbox. When the router or the harness
   refuses the change before that (for example ``queue_full``), the app puts the
   old value back. The caller gets the error, and HA shows it.

One lock for each agent keeps these steps together.

Merge rule: the changes of one ``select``, ``number``, ``text`` or ``switch``
that wait in an inbox are one item with the newest value, because these inputs
hold a state. Each press of a ``button`` is an item of its own, because a press
is an event (``machine/harness.py``). A change to the value that the input
already has makes no item.

Limits: ``guardrails.max_outputs`` counts the outputs and the inputs together.
``guardrails.max_output_changes`` bounds the changes from HA in 60 s and the
writes of the agent in 60 s. Each has a count of its own, apart from the count
of the outputs. So a person who moves a slider cannot stop the output writes of
the agent.

Scope: each method takes the agent ID from the caller (the link command, the
socket of the machine or the route), and reads the inputs of that agent only.
An input gives the agent no right in HA.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from aiohttp import web

from hagent_app.agents.store import find_agent
from hagent_app.entities import units
from hagent_app.http.errors import ApiError, json_response
from hagent_app.inputs import store
from hagent_app.inputs.changes import Change, Writer, apply, fit, value_room
from hagent_app.inputs.spec import (
    ButtonSpec,
    InputSpec,
    InputValueError,
    initial_value,
)
from hagent_app.inputs.store import InputRow
from hagent_app.outputs import store as output_store
from hagent_app.outputs.component import RATE_WINDOW_SECONDS, check_agent, check_device
from hagent_app.outputs.spec import KEY_PATTERN
from hagent_app.router.models import (
    AGENT_OFF,
    INPUT_MADE_KEY,
    INPUT_SOURCE,
    InvocationRequest,
)
from hagent_app.storage import transaction
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvents
    from hagent_app.router.component import InvocationHandle
    from hagent_app.router.models import InvocationResult
    from hagent_app.storage import Database

TOPIC = "inputs"
# The room for the time, the user ID and the context ID of the value of one input
# in the link form. ``changes.value_room`` gives the room of the value itself.
META_ROOM_BYTES = 270
# The longest wait for the item of a change. It is far below the timeout of the
# integration. After it, the change waits in the queue of the router, which
# also survives a restart of the app.
TAKEN_SECONDS = 5.0
# ``set_value`` with no ``expected`` time.
ANY_TIME: Any = object()
_ROUTE = (
    "/api/agents/{agent_id:[a-f0-9]{32}}/inputs/{key:" + KEY_PATTERN.strip("^$") + "}"
)

# The refusal of the harness for a new item (code, message), or ``None``.
type RoomCheck = Callable[[InvocationRequest], Awaitable[tuple[str, str] | None]]
type Submit = Callable[[InvocationRequest], Awaitable[InvocationHandle]]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _check_link_size(conn: sqlite3.Connection, agent_id: str) -> None:
    """Refuse a spec that makes the inputs too large for the link. Each value
    counts at its largest size."""
    from hagent_app.link.protocol import MAX_OUTPUTS_BYTES  # noqa: PLC0415 - cycle

    rows = store.list_for(conn, agent_id)
    specs = [{**r.link(), "value": None} for r in rows]
    size = len(json.dumps(specs, ensure_ascii=False).encode())
    size += sum(META_ROOM_BYTES + value_room(r.parsed()) for r in rows)
    if size > MAX_OUTPUTS_BYTES:
        raise StoreError(
            "outputs_too_large",
            f"your inputs can have up to {size} bytes in the HA link, more "
            f"than {MAX_OUTPUTS_BYTES}; delete inputs or shorten their options",
        )


def _check_unit(row: InputRow, sent: tuple[str | None] | None) -> None:
    """Refuse a number or a temperature that HA sent in a unit that the input has
    no longer (TASK-279). The agent can change the unit while the command is on
    its way."""
    if sent is None or row.spec["platform"] not in {"number", "climate"}:
        return
    unit = row.spec.get("unit")
    if not units.same_unit(sent[0], unit):
        raise StoreError(
            "unit_changed",
            f"the unit of {row.key} changed from {sent[0] or 'no unit'} to "
            f"{unit or 'no unit'}; enter the value again",
        )


def _applied(row: InputRow, change: Any, writer: Writer) -> Change:
    try:
        return apply(row.parsed(), row.value, row.memory, change, writer)
    except InputValueError as err:
        raise StoreError("invalid_value", str(err)) from None


def _item_value(row: InputRow, change: Change) -> dict[str, Any]:
    """The value field of the inbox item of a change."""
    if row.spec["platform"] == "todo":
        return {}  # ``change.item`` holds the operation
    if row.secret:
        # A password stays out of the inbox and of each record. The channel adds
        # it when the agent reads the item (``reveal``).
        return {"value": None, "value_set": bool(change.value)}
    return {"value": change.value}


def _need(conn: sqlite3.Connection, agent_id: str, key: str) -> InputRow:
    row = store.get(conn, agent_id, key)
    if row is None:
        raise StoreError("unknown_input", f"the agent has no input {key!r}")
    return row


async def _ended_early(handle: InvocationHandle) -> InvocationResult | None:
    """The result of an invocation that ended before its item was in the inbox,
    or ``None``."""
    try:
        async with asyncio.timeout(TAKEN_SECONDS):
            return await handle.taken()
    except TimeoutError:
        return None


class InputsComponent:
    """The store of managed inputs. List it before ``link``."""

    name = "inputs"

    def __init__(
        self,
        events: ChangeEvents | None = None,
        *,
        window: float = RATE_WINDOW_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._events = events
        self._database: Database | None = None
        self._window = window
        self._clock = clock
        # The times of the recent changes of each agent and writer. Only the
        # database worker thread reads and writes it.
        self._changes: dict[tuple[str, Writer], deque[float]] = {}
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        # The app sets these: the router, the harness check of a new item, and
        # the HA entity ID of a unique ID.
        self.submit: Submit | None = None
        self.room: RoomCheck | None = None
        self.entity_id: Callable[[str], str | None] | None = None
        # The link revision of the connected integration, or ``None`` with no
        # integration (the app sets it from the link).
        self.integration_revision: Callable[[], int | None] = lambda: None

    def bind(self, database: Database | None) -> None:
        """Use ``database``, or none."""
        self._database = database

    async def start(self, ctx: AppContext) -> None:
        """Bind the database."""
        self.bind(ctx.db)

    async def stop(self) -> None:
        """Release the database."""
        self._database = None

    def _db(self) -> Database:
        if self._database is None:
            raise StoreError("unavailable", "managed inputs are not available yet")
        return self._database

    def _publish(self, action: str, agent_id: str, key: str) -> None:
        if self._events is not None:
            self._events.publish(TOPIC, action, agent_id, {"key": key})

    def _lock(self, agent_id: str) -> asyncio.Lock:
        lock = self._locks.get(agent_id)
        if lock is None:
            lock = self._locks[agent_id] = asyncio.Lock()
        return lock

    # ------------------------------------------------------------- specs

    async def put(self, agent_id: str, spec: InputSpec) -> tuple[InputRow, bool]:
        """Make or change an input. Return it, and true when it is new.

        The same spec changes nothing. A new spec keeps the value when it
        permits the value, else the input gets ``initial`` again."""
        now = _now()

        def write(conn: sqlite3.Connection) -> tuple[InputRow, str | None]:
            with transaction(conn):
                agent = check_agent(conn, agent_id)
                data = spec.to_data()
                current = store.get(conn, agent_id, spec.key)
                if current is not None and current.spec == data:
                    return current, None
                check_device(conn, agent_id, data)
                if current is None:
                    guardrails = agent.definition.guardrails
                    refused = guardrails.allows_output(spec.key, spec.platform)
                    if refused is not None:
                        raise StoreError("not_allowed", refused)
                    limit = guardrails.max_outputs
                    used = output_store.count(conn, agent_id)
                    if used + store.count(conn, agent_id) >= limit:
                        raise StoreError(
                            "limit_reached",
                            f"the agent can have at most {limit} managed outputs"
                            " and inputs together",
                        )
                    store.insert(conn, agent_id, spec, now)
                else:
                    if current.spec.get("platform") != spec.platform:
                        raise StoreError(
                            "fixed_field",
                            "the platform of an input cannot change; delete the "
                            "input and create a new one",
                        )
                    store.replace_spec(conn, agent_id, spec.key, data, now)
                    self._fit_value(conn, current, spec)
                _check_link_size(conn, agent_id)
                action = "created" if current is None else "updated"
                return _need(conn, agent_id, spec.key), action

        async with self._lock(agent_id):
            row, action = await self._db().run(write)
        if action is not None:
            self._publish(action, agent_id, row.key)
        return row, action == "created"

    @staticmethod
    def _fit_value(conn: sqlite3.Connection, old: InputRow, spec: InputSpec) -> None:
        """Give the input ``initial`` when nobody set its value yet, or when
        the new spec refuses the value."""
        if isinstance(spec, ButtonSpec):
            return
        new = fit(spec, old.parsed(), old.value, old.memory)
        value, kept = new.value, new.kept
        if old.secret and not store.is_secret(spec.to_data()):
            # The management API would show the old password.
            value, kept = initial_value(spec), False
        if old.value_at is None:
            value, kept = initial_value(spec), False
        store.set_value(
            conn,
            old.agent_id,
            old.key,
            value,
            value_at=old.value_at if kept else None,
            user_id=old.user_id if kept else None,
            user_name=old.user_name if kept else None,
            context_id=old.context_id if kept else None,
            memory=new.memory if kept else None,
        )

    async def delete(self, agent_id: str, key: str) -> None:
        """Delete an input. The integration then removes its entity. An item
        that waits in an inbox stays."""

        def write(conn: sqlite3.Connection) -> bool:
            with transaction(conn):
                return store.delete(conn, agent_id, key)

        async with self._lock(agent_id):
            if not await self._db().run(write):
                raise StoreError("unknown_input", f"the agent has no input {key!r}")
        self._publish("deleted", agent_id, key)

    async def rows(self, agent_id: str) -> list[InputRow]:
        """The inputs of the agent, by key."""
        return await self._db().run(lambda c: store.list_for(c, agent_id))

    async def link_inputs(self, agent_id: str) -> list[dict[str, Any]]:
        """The inputs of the agent for the agent snapshot of the link."""
        return [r.link() for r in await self.rows(agent_id)]

    async def overview(self, agent_id: str) -> list[dict[str, Any]]:
        """The inputs of the agent for the management API."""
        find = self.entity_id
        items = [r.for_operator() for r in await self.rows(agent_id)]
        for item in items:
            item["entity_id"] = None if find is None else find(item["unique_id"])
        return items

    async def reveal(self, agent_id: str, item: dict[str, Any]) -> dict[str, Any]:
        """The inbox item ``item`` for the agent. An item of a password input gets
        the password that the input holds now, or ``null`` when the input is gone
        or is no password now."""
        data = item["data"].get("data")
        if item["cause"] != INPUT_SOURCE or not isinstance(data, dict):
            return item
        if "value_set" not in data:
            return item
        row = await self._db().run(lambda c: store.get(c, agent_id, data["key"]))
        value = row.value if row is not None and row.secret else None
        shown = {k: v for k, v in data.items() if k != "value_set"} | {"value": value}
        return {**item, "data": {**item["data"], "data": shown}}

    # ------------------------------------------------------------- values

    async def set_value(
        self, agent_id: str, key: str, value: Any, *, expected: Any = ANY_TIME
    ) -> tuple[InputRow, bool]:
        """Store a value that the agent sets itself. It makes no inbox item.
        Return the input, and true when the value changed.

        ``expected`` is the ``value_at`` that the agent read. The app refuses the
        write with ``conflict`` when the input has another one now. A to-do list
        needs it, because the write replaces the full list."""

        def change(row: InputRow) -> Any:
            if expected is not ANY_TIME and expected != row.value_at:
                raise StoreError(
                    "conflict",
                    f"{key} changed after your read: value_at is {row.value_at}, "
                    "not expected_value_at; read the input again",
                )
            if row.spec["platform"] != "todo":
                return value
            if expected is ANY_TIME:
                raise StoreError(
                    "invalid_value",
                    f"{key}: a write of the full list needs expected_value_at, the "
                    "value_at of your last read (null for none)",
                )
            return {"op": "replace", "items": value}

        row, done = await self._write(agent_id, key, change)
        return row, done.changed

    async def edit_items(
        self, agent_id: str, key: str, operation: Mapping[str, Any]
    ) -> tuple[InputRow, Mapping[str, Any]]:
        """Change the items of a to-do list for the agent. It makes no inbox item.
        Return the input and the result of the operation."""

        def change(row: InputRow) -> Any:
            if row.spec["platform"] != "todo":
                raise StoreError("invalid_value", f"{key} is not a to-do list")
            uid = operation.get("uid", *operation.get("uids", [None]))
            if uid is not None and all(i["uid"] != uid for i in row.value or []):
                raise StoreError("unknown_item", f"{key} has no item {uid!r}")
            return operation

        row, done = await self._write(agent_id, key, change)
        return row, done.item

    async def _write(
        self, agent_id: str, key: str, make: Callable[[InputRow], Any]
    ) -> tuple[InputRow, Change]:
        """Store the change of the agent that ``make`` gives for the input."""
        now = _now()

        def write(conn: sqlite3.Connection) -> tuple[InputRow, Change]:
            with transaction(conn):
                agent = check_agent(conn, agent_id)
                row = _need(conn, agent_id, key)
                spec = row.parsed()
                if isinstance(spec, ButtonSpec):
                    raise StoreError("invalid_value", f"{key}: a button has no value")
                change = _applied(row, make(row), "agent")
                if not change.changed:
                    return row, change
                limit = agent.definition.guardrails.max_output_changes
                at = self._check_rate(agent_id, "agent", limit)
                context_id = output_store.new_context_id()
                store.set_value(
                    conn,
                    agent_id,
                    key,
                    change.value,
                    value_at=now,
                    context_id=context_id,
                    memory=change.memory,
                )
                got = _need(conn, agent_id, key)
            self._count(agent_id, "agent", at)
            return got, change

        async with self._lock(agent_id):
            row, change = await self._db().run(write)
        if change.changed:
            self._publish("value", agent_id, key)
        return row, change

    async def change(  # noqa: PLR0913 - one value for each field of the command
        self,
        agent_id: str,
        key: str,
        value: Any,
        *,
        user_id: str | None,
        user_name: str | None,
        context_id: str | None,
        unit: tuple[str | None] | None = None,
    ) -> dict[str, Any]:
        """Take a change from HA. Return the data of the link response.

        ``unit`` holds the unit in which HA sent a number or a temperature, or is
        ``None`` when the command does not say it.

        Raise ``StoreError`` when the app does not take the change: the stored
        value is then the old one, and the agent gets no item."""
        # A link that closes cancels the command. The steps still end, so the
        # value and the item agree.
        task = asyncio.create_task(
            self._change(agent_id, key, value, user_id, user_name, context_id, unit)
        )
        return await asyncio.shield(task)

    async def _change(  # noqa: PLR0913, PLR0917 - as ``change``
        self,
        agent_id: str,
        key: str,
        value: Any,
        user_id: str | None,
        user_name: str | None,
        context_id: str | None,
        unit: tuple[str | None] | None,
    ) -> dict[str, Any]:
        now = _now()

        def check(conn: sqlite3.Connection) -> tuple[InputRow, Change]:
            agent = check_agent(conn, agent_id)
            row = _need(conn, agent_id, key)
            if not agent.enabled:
                raise StoreError(AGENT_OFF, "the agent is off")
            _check_unit(row, unit)
            change = _applied(row, value, "ha")
            if change.changed:
                limit = agent.definition.guardrails.max_output_changes
                self._check_rate(agent_id, "ha", limit)
            return row, change

        def write(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                store.set_value(
                    conn,
                    agent_id,
                    key,
                    change.value,
                    value_at=now,
                    user_id=user_id,
                    user_name=user_name,
                    context_id=context_id,
                    memory=change.memory,
                )

        def put_back(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                store.set_value(
                    conn,
                    agent_id,
                    key,
                    row.value,
                    value_at=row.value_at,
                    user_id=row.user_id,
                    user_name=row.user_name,
                    context_id=row.context_id,
                    memory=row.memory,
                )

        async def undo() -> None:
            if not change.stored:
                return
            await db.run(put_back)
            # Another event of the agent can have sent the new value to HA.
            self._publish("value", agent_id, key)

        async with self._lock(agent_id):
            db = self._db()
            row, change = await db.run(check)
            if not change.changed:
                return {"status": "unchanged"}
            request = InvocationRequest(
                agent_id=agent_id,
                source=INPUT_SOURCE,
                data={
                    "key": key,
                    "name": row.spec["name"],
                    "platform": row.spec["platform"],
                    **_item_value(row, change),
                    **change.item,
                    "changed_at": now,
                    "user_id": user_id,
                    "user_name": user_name,
                },
                caller={"input": key, INPUT_MADE_KEY: row.created_at},
                inbox=row.spec["inbox"],
            )
            if self.submit is None or self.room is None:
                raise StoreError("unavailable", "managed inputs are not available yet")
            refused = await self.room(request)
            if refused is not None:
                raise StoreError(*refused)
            if change.stored:
                await db.run(write)
            try:
                handle = await self.submit(request)
                result = await _ended_early(handle)
            except BaseException:
                await undo()
                raise
            # A change that merged into a waiting item ends at once with ``ok``.
            if result is not None and result.status != "ok":
                await undo()
                raise StoreError(
                    result.error_code or result.fallback_reason or result.status,
                    result.error or "the agent did not get the change",
                )
            await db.run(lambda _c: self._count(agent_id, "ha", self._clock()))
        self._publish("value", agent_id, key)
        return {"invocation_id": handle.invocation_id, "status": "queued"}

    def _check_rate(self, agent_id: str, writer: Writer, limit: int) -> float:
        """Raise ``rate_limited`` when one more change passes ``limit``, the
        ``guardrails.max_output_changes`` of the agent. Return the time now."""
        now = self._clock()
        times = self._changes.get((agent_id, writer), deque())
        while times and times[0] <= now - self._window:
            times.popleft()
        if len(times) >= limit:
            wait = max(0.0, times[0] + self._window - now) if times else 0.0
            raise StoreError(
                "rate_limited",
                f"the inputs of the agent take at most {limit} changes in "
                f"{self._window:g} s (guardrails.max_output_changes); try again "
                f"in {wait:.0f} s",
                retry_after=wait,
            )
        return now

    def _count(self, agent_id: str, writer: Writer, now: float) -> None:
        """Record one change. Forget the idle agents."""
        for key, times in list(self._changes.items()):
            if not times or times[-1] <= now - self._window:
                del self._changes[key]
        self._changes.setdefault((agent_id, writer), deque()).append(now)

    # ------------------------------------------------------------- routes

    def routes(self) -> list[web.RouteDef]:
        """The management routes."""
        return [web.delete(_ROUTE, self._delete)]

    async def _delete(self, request: web.Request) -> web.Response:
        agent_id, key = request.match_info["agent_id"], request.match_info["key"]
        try:
            if await self._db().run(lambda c: find_agent(c, agent_id)) is None:
                raise ApiError(404, "agent_not_found", f"no agent with ID {agent_id!r}")
            await self.delete(agent_id, key)
        except StoreError as err:
            if err.code == "unknown_input":
                raise ApiError(404, "not_found", err.message) from err
            raise ApiError(503, err.code, err.message) from err
        return json_response({"deleted": key})


__all__ = ["TOPIC", "InputsComponent"]
