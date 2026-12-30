"""The managed outputs component (task-64, ADR 2026-11-26).

It holds the kinds ``output`` and ``device`` (TASK-137) of the ``self``
tools, the values that ``output.set`` and rule writes store, and the
management routes:

- ``GET api/agents/{id}/outputs``: the managed outputs of an agent, with
  their state (``overview.py``, TASK-111), its managed devices and its
  managed inputs (``hagent_app.inputs``, TASK-271).
- ``GET api/agents/{id}/outputs/{key}/history``: the write history of one
  output, newest first, in pages (``history.py``).
- ``DELETE api/agents/{id}/outputs/{key}``: the user deletes one output.
- ``GET api/agents/{id}/outputs/changed``: the HA entities that the agent
  changed or would change in a window (``changed.py``, TASK-245).
- ``GET api/agents/{id}/outputs/changed/calls?target=``: the calls of the
  agent to one target, newest first, in pages. A target can hold ``/``
  (an admin command type), so it is a query parameter.

Each change publishes the change event ``outputs`` with the agent ID. The
integration link listens to it and sends the agent snapshot again, with the
complete output list. A write with an unchanged value only records
``last_confirmed``: it publishes no event, so HA sees no state change. An
update with the same spec also publishes no event.

Write-rate bound (review L4): each agent can change at most
``guardrails.max_output_changes`` values (TASK-241.5, default 120) in
``RATE_WINDOW_SECONDS``. Each write path (the ``self`` tools,
``output.set``, and the machine ``/outputs``
routes) passes ``set_values``, so each uses the bound of the agent. A write
past the bound fails with ``rate_limited`` and stores nothing. A
confirmation does not count. Each changed value is one database transaction, one audit
row and one HA recorder row, so the bound keeps a rule on a fast sensor
from filling them.

Managed devices (TASK-137): a device groups outputs in HA. An output names
its device by key. A create or an update of an output that names a device
that the agent does not have fails with ``unknown_device``. A delete of a
device that outputs still name fails with ``device_in_use``: the agent
moves the outputs first. The app does not move them itself, because a
move changes the HA names of the entities. A device change publishes the
change event ``outputs`` too, so the link sends the snapshot again.

Scope: every method takes the agent ID from the caller (the invocation of
the tool, or the route), never from a spec. A value write names keys only,
and the store reads the keys of that agent only. So no agent can write the
output of another agent.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import json
import logging
import sqlite3
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from weakref import WeakValueDictionary

from aiohttp import web

from hagent_app.agents.store import find_agent
from hagent_app.entities import units
from hagent_app.http.errors import ApiError, json_response
from hagent_app.inputs import store as input_store
from hagent_app.outputs import changed, history, images, store
from hagent_app.outputs.images import ImageFiles
from hagent_app.outputs.overview import LinkState
from hagent_app.outputs.overview import overview as output_overview
from hagent_app.outputs.spec import (
    KEY_PATTERN,
    MAX_DEVICES,
    OutputSpec,
    OutputValueError,
    check_attributes,
    check_platform_attributes,
    check_state,
    check_value,
    history_value,
    same_write,
    value_room,
)
from hagent_app.outputs.store import DeviceRow, OutputRow
from hagent_app.storage import transaction
from hagent_app.tools.stores import Guard, StateKind, StoreError

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.harness.interface import HarnessRuntimes
    from hagent_app.http.events import ChangeEvent, ChangeEvents
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

TOPIC = "outputs"
_DISK_FULL = {errno.ENOSPC, errno.EDQUOT}
_ID = "{agent_id:[a-f0-9]{32}}"
_KEY = "{key:" + KEY_PATTERN.strip("^$") + "}"
_BASE = f"/api/agents/{_ID}/outputs"
RATE_WINDOW_SECONDS = 60.0
# The platforms whose value does not go through ``set_values``, with the reason.
_OWN_WAY = {
    "event": "an event fires alone, with POST /outputs/<key>/value "
    "(hagent-cli output set-value)",
    "image": "an image comes with PUT /outputs/<key>/image "
    "(hagent-cli output set-image)",
}


# Sends one event of an agent to HA (``LinkComponent.send_event``). The third argument
# runs before the snapshot, and only when an integration can take the event.
type SendEvent = Callable[
    [str, dict[str, Any], Callable[[], Awaitable[None]]], Awaitable[None]
]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _int_param(text: str | None, name: str, *, minimum: int) -> int | None:
    if text is None:
        return None
    try:
        value = int(text)
    except ValueError:
        raise ApiError(400, "bad_request", f"{name} must be an integer") from None
    if value < minimum:
        raise ApiError(400, "bad_request", f"{name} must be at least {minimum}")
    return value


def _link_size(
    rows: list[OutputRow], attributes: Mapping[str, Mapping[str, Any]] | None = None
) -> int:
    """The largest size of the outputs in the link, in bytes.

    Each value counts at its largest size (``value_room``). The
    attributes count at their actual size. ``attributes`` replaces the
    attributes of the outputs that it names.
    """
    new = attributes or {}
    specs = [
        {
            **r.link(),
            "value": None,
            "attributes": dict(new[r.key]) if r.key in new else r.attributes,
        }
        for r in rows
    ]
    size = len(json.dumps(specs, ensure_ascii=False).encode())
    return size + sum(value_room(r.parsed()) for r in rows)


def _check_link_size(conn: sqlite3.Connection, agent_id: str) -> None:
    """Refuse a spec change that makes the outputs too large for the link.

    The link leaves out the outputs of an agent whose list has more than
    ``MAX_OUTPUTS_BYTES`` (review R2). This check counts each value at its
    largest size, so that no later value write can pass the link bound.
    It counts the current attributes at their actual size. A write with
    attributes has its own check (``set_values``). A write without
    attributes only makes the attributes smaller, so it cannot fail.
    """
    from hagent_app.link.protocol import MAX_OUTPUTS_BYTES  # noqa: PLC0415 - cycle

    size = _link_size(store.list_for(conn, agent_id))
    if size > MAX_OUTPUTS_BYTES:
        raise StoreError(
            "outputs_too_large",
            f"your outputs can have up to {size} bytes in the HA link, more "
            f"than {MAX_OUTPUTS_BYTES}; delete outputs or shorten their options",
        )


def _check_attributes_size(
    rows: list[OutputRow], attributes: Mapping[str, Mapping[str, Any]]
) -> None:
    """Refuse a write whose attributes make the outputs too large for the
    link (TASK-152). A write without attributes never fails here."""
    from hagent_app.link.protocol import MAX_OUTPUTS_BYTES  # noqa: PLC0415 - cycle

    if not any(attributes.values()):
        return
    size = _link_size(rows, attributes)
    if size > MAX_OUTPUTS_BYTES:
        raise StoreError(
            "outputs_too_large",
            f"with these attributes your outputs can have up to {size} bytes "
            f"in the HA link, more than {MAX_OUTPUTS_BYTES}; write fewer or "
            "shorter attributes, or write the values without attributes",
        )


def check_agent(conn: sqlite3.Connection, agent_id: str) -> Any:
    """The agent, if it can have managed outputs, inputs and devices."""
    agent = find_agent(conn, agent_id)
    if agent is None:
        raise StoreError("agent_not_found", "the agent is gone")
    if agent.parent_agent_id is not None:
        raise StoreError(
            "sub_agent",
            "a sub-agent has no HA entities, so it has no managed outputs",
        )
    if agent.definition.concurrency.mode == "parallel":
        raise StoreError(
            "parallel_agent",
            "concurrency 'parallel' is only for agents with no outputs",
        )
    return agent


def check_device(
    conn: sqlite3.Connection, agent_id: str, spec: Mapping[str, Any]
) -> None:
    """Refuse an output or input spec that names a device the agent does not have."""
    device = spec.get("device")
    if device is not None and device not in store.device_keys(conn, agent_id):
        raise StoreError(
            "unknown_device",
            f"you have no device {device!r}; create it with self.create "
            "(kind device) first",
        )


@dataclass(frozen=True, slots=True)
class _Write:
    """One checked value write of ``set_values``."""

    row: OutputRow
    value: Any
    attributes: dict[str, Any]
    state: dict[str, Any]

    def same(self) -> bool:
        """True for a confirmation. The attributes (TASK-152) and the state are
        part of the value: a write with others is a change."""
        row = self.row
        return (
            row.value_at is not None
            and self.state == row.state
            and same_write(self.value, self.attributes, row.value, row.attributes)
        )


def _check_unit(row: OutputRow, checked: Mapping[str, str | None] | None) -> None:
    """Refuse a value that the caller checked against another unit (TASK-282). The
    agent can change the unit between that check and this write, and the number
    can fit both units."""
    if checked is None or row.key not in checked:
        return
    then, now = checked[row.key], row.spec.get("unit")
    if not units.same_unit(then, now):
        raise StoreError(
            "unit_changed",
            f"the unit of {row.key} changed from {then or 'no unit'} to "
            f"{now or 'no unit'} during the write; send the value in the new unit",
        )


def _own_row(
    conn: sqlite3.Connection, agent_id: str, key: str, platform: str
) -> OutputRow:
    """The output of the agent with the key ``key`` and with ``platform``."""
    row = next((r for r in store.list_for(conn, agent_id) if r.key == key), None)
    if row is None:
        raise StoreError("unknown_output", f"you have no output {key!r}")
    if row.spec["platform"] != platform:
        raise StoreError(
            "invalid_value", f"{key} is no output of the platform {platform}"
        )
    return row


# Set up the maximum 500 outputs and 50 devices, with 50 edits to spare.
SPEC_CHANGES = 600


class OutputsComponent:
    """The store of managed outputs. List it before ``tools`` users start."""

    name = "outputs"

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
        # The times of the recent value changes of each agent. Only the
        # database worker thread reads and writes it.
        self._spec_changes: dict[str, deque[float]] = {}
        self._changes: dict[str, deque[float]] = {}
        # Why HA cannot show the outputs of an agent now (the link
        # component sets it), for the freshness of the Outputs tab.
        self.link_state: Callable[[str], LinkState] | None = None
        # The HA entity ID of an output unique ID (the app sets it from the
        # HA entity registry), or ``None`` when HA has no such entity.
        self.entity_id: Callable[[str], str | None] | None = None
        # The link revision of the connected integration, or ``None`` with no
        # integration (the app sets it from the link).
        self.integration_revision: Callable[[], int | None] = lambda: None
        # The managed inputs for the list route (TASK-271): the app sets it.
        self.inputs: Callable[[str], Awaitable[list[dict[str, Any]]]] | None = None
        # The harness runtimes (the app sets them). The harness of an agent
        # gives its required outputs (TASK-220). With none, no output is
        # required.
        self.harnesses: HarnessRuntimes | None = None
        # Fires an event in HA (the app sets it from the link): agent ID and the
        # fields of the event.
        self.send_event: SendEvent | None = None
        self._locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
        self._images: ImageFiles | None = None
        self._sweeps: set[asyncio.Task[None]] = set()
        self._unsubscribe: Callable[[], None] | None = None

    def bind(self, database: Database | None, data_dir: Path | None = None) -> None:
        """Use ``database``, or none, and the images in ``data_dir``."""
        self._database = database
        self._images = None if data_dir is None else ImageFiles(data_dir)

    async def start(self, ctx: AppContext) -> None:
        """Bind the database and delete the images that no output names."""
        self.bind(ctx.db, Path(ctx.config.data_dir))
        for agent_id in await asyncio.to_thread(self._image_files().agents):
            await self._sweep_agent(agent_id)
        if self._events is not None:
            self._unsubscribe = self._events.subscribe(self._on_event)

    async def stop(self) -> None:
        """Release the database."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        await asyncio.gather(*self._sweeps)
        self.bind(None)

    def _db(self) -> Database:
        if self._database is None:
            raise StoreError("unavailable", "managed outputs are not available yet")
        return self._database

    def _publish(self, action: str, agent_id: str, key: str) -> None:
        if self._events is not None:
            self._events.publish(TOPIC, action, agent_id, {"key": key})

    # --------------------------------------------- the self tools (kind output)

    async def owner(self, kind: StateKind, item_id: str) -> str | None:
        """The agent that owns the output or the device, or ``None``."""
        if kind == "device":
            device = await self._db().run(lambda c: store.get_device(c, item_id))
            return None if device is None else device.agent_id
        if kind != "output":
            return None
        row = await self._db().run(lambda c: store.get(c, item_id))
        return None if row is None else row.agent_id

    async def list_items(self, agent_id: str, kind: StateKind) -> list[dict[str, Any]]:
        """The outputs of the agent, with their values, or its devices."""
        if kind == "device":
            devices = await self._db().run(lambda c: store.list_devices(c, agent_id))
            return [d.public() for d in devices]
        rows = await self._db().run(lambda c: store.list_for(c, agent_id))
        return [r.public() for r in rows]

    async def create(
        self,
        agent_id: str,
        kind: StateKind,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Create an output, within the definition limit, or a device."""
        if kind == "device":
            return await self._create_device(agent_id, spec, guard=guard)
        now = _now()

        def insert(conn: sqlite3.Connection) -> OutputRow:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                agent = check_agent(conn, agent_id)
                guardrails = agent.definition.guardrails
                refused = guardrails.allows_output(
                    str(spec.get("key")), str(spec.get("platform"))
                )
                if refused is not None:
                    raise StoreError("not_allowed", refused)
                check_device(conn, agent_id, spec)
                limit = guardrails.max_outputs
                # The bound counts the managed inputs too (TASK-271).
                used = store.count(conn, agent_id) + input_store.count(conn, agent_id)
                if used >= limit:
                    raise StoreError(
                        "limit_reached",
                        f"the agent can have at most {limit} managed outputs"
                        " and inputs together",
                    )
                try:
                    row = store.insert(conn, agent_id, spec, now)
                except sqlite3.IntegrityError:
                    raise StoreError(
                        "key_in_use", f"you already have an output {spec['key']!r}"
                    ) from None
                _check_link_size(conn, agent_id)
                self._spec_change(agent_id)
                return row

        row = await self._db().run(insert)
        self._publish("created", agent_id, row.key)
        return row.public()

    async def update(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Replace the spec. ``key`` and ``platform`` stay the same. The
        ``key`` of a device stays the same."""
        if kind == "device":
            return await self._update_device(agent_id, item_id, spec, guard=guard)
        now = _now()

        def update(conn: sqlite3.Connection) -> tuple[OutputRow, bool]:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                current = store.get(conn, item_id)
                if current is None or current.agent_id != agent_id:
                    raise StoreError(
                        "not_owner", "the output does not belong to the agent"
                    )
                if dict(spec) == current.spec:
                    # The same spec: no change (N3). The row comes from the
                    # transaction, so a parallel delete cannot hide it (R5).
                    return current, False
                for field in ("key", "platform"):
                    if spec.get(field) != current.spec.get(field):
                        raise StoreError(
                            "fixed_field",
                            f"the {field} of an output cannot change; delete the "
                            "output and create a new one",
                        )
                check_device(conn, agent_id, spec)
                new = OutputRow(
                    current.id,
                    agent_id,
                    current.key,
                    dict(spec),
                    current.value,
                    current.value_at,
                    current.last_confirmed,
                    current.context_id,
                    current.created_at,
                    now,
                    current.attributes,
                )
                value, value_at, context_id = (
                    current.value,
                    current.value_at,
                    current.context_id,
                )
                cleared = False
                state = dict(current.state)
                if spec.get("state_class") != "total":
                    state.pop("last_reset", None)
                # A value and its attributes are in the old unit (TASK-279).
                new_unit = not units.same_unit(
                    spec.get("unit"), current.spec.get("unit")
                )
                stale = new_unit and (
                    current.value is not None or bool(current.attributes)
                )
                try:
                    value = check_value(new.parsed(), current.value)
                except OutputValueError:
                    stale = True
                if stale:
                    # The new spec does not fit the old value: HA shows unknown.
                    value, value_at, context_id = None, now, store.new_context_id()
                    cleared = True
                    state.pop("last_reset", None)
                store.replace_spec(
                    conn,
                    item_id,
                    spec,
                    value=value,
                    value_at=value_at,
                    context_id=context_id,
                    now=now,
                    clear_attributes=cleared,
                    state=state,
                )
                if cleared or (new_unit and current.value_at is not None):
                    # The new spec cleared the value: HA shows unknown, and
                    # the write history says so (TASK-111). A value that was
                    # unknown before stays unknown, but the history must still
                    # show the new unit (TASK-282).
                    history.record(
                        conn,
                        agent_id=agent_id,
                        writes=[(current.key, None, cleared)],
                        units={current.key: spec.get("unit")},
                        invocation_id=None,
                        written_at=now,
                        shadow=False,
                    )
                _check_link_size(conn, agent_id)
                self._spec_change(agent_id)
                got = store.get(conn, item_id)
            assert got is not None  # noqa: S101 - written above
            return got, True

        row, changed = await self._db().run(update)
        if not changed:
            # The same spec: no event and no snapshot (N3).
            return row.public()
        self._publish("updated", agent_id, row.key)
        return row.public()

    async def set_enabled(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        enabled: bool,
        *,
        guard: Guard | None = None,
    ) -> None:
        """Outputs have no on and off state."""
        raise StoreError(
            "not_supported", "an output cannot be turned off; delete it instead"
        )

    async def delete(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        *,
        guard: Guard | None = None,
    ) -> None:
        """Delete an output. The integration then removes its entity."""
        if kind == "device":
            await self._delete_device(agent_id, item_id, guard=guard)
            return

        def delete(conn: sqlite3.Connection) -> str:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                current = store.get(conn, item_id)
                if current is None or current.agent_id != agent_id:
                    raise StoreError(
                        "not_owner", "the output does not belong to the agent"
                    )
                store.delete(conn, item_id)
                history.delete(conn, agent_id, current.key)
                self._spec_change(agent_id)
                return current.key

        key = await self._db().run(delete)
        await self._sweep_agent(agent_id)
        self._publish("deleted", agent_id, key)

    # ------------------------------------------------------------ devices

    async def _create_device(
        self, agent_id: str, spec: Mapping[str, Any], *, guard: Guard | None
    ) -> dict[str, Any]:
        """Create a device, within ``MAX_DEVICES``."""
        now = _now()

        def insert(conn: sqlite3.Connection) -> DeviceRow:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                check_agent(conn, agent_id)
                if len(store.device_keys(conn, agent_id)) >= MAX_DEVICES:
                    raise StoreError(
                        "limit_reached",
                        f"the agent can have at most {MAX_DEVICES} managed devices",
                    )
                try:
                    created = store.insert_device(conn, agent_id, spec, now)
                except sqlite3.IntegrityError:
                    raise StoreError(
                        "key_in_use", f"you already have a device {spec['key']!r}"
                    ) from None

                self._spec_change(agent_id)
                return created

        row = await self._db().run(insert)
        self._publish("device_created", agent_id, row.key)
        return row.public()

    async def _update_device(
        self,
        agent_id: str,
        item_id: str,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None,
    ) -> dict[str, Any]:
        """Replace the spec of a device. The key stays the same."""
        now = _now()

        def update(conn: sqlite3.Connection) -> tuple[DeviceRow, bool]:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                current = store.get_device(conn, item_id)
                if current is None or current.agent_id != agent_id:
                    raise StoreError(
                        "not_owner", "the device does not belong to the agent"
                    )
                if dict(spec) == current.spec:
                    return current, False
                if spec.get("key") != current.key:
                    raise StoreError(
                        "fixed_field",
                        "the key of a device cannot change; create a new device, "
                        "move the outputs and delete the old one",
                    )
                store.replace_device_spec(conn, item_id, spec, now)
                self._spec_change(agent_id)
                got = store.get_device(conn, item_id)
            assert got is not None  # noqa: S101 - written above
            return got, True

        row, changed = await self._db().run(update)
        if changed:
            self._publish("device_updated", agent_id, row.key)
        return row.public()

    async def _delete_device(
        self, agent_id: str, item_id: str, *, guard: Guard | None
    ) -> None:
        """Delete a device that no output and no input names. The integration then
        removes it from HA."""

        def delete(conn: sqlite3.Connection) -> str:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                current = store.get_device(conn, item_id)
                if current is None or current.agent_id != agent_id:
                    raise StoreError(
                        "not_owner", "the device does not belong to the agent"
                    )
                outputs = store.outputs_on(conn, agent_id, current.key)
                inputs = input_store.on_device(conn, agent_id, current.key)
                if outputs or inputs:
                    users = [
                        f"the {kind} {', '.join(keys)}"
                        for kind, keys in (("outputs", outputs), ("inputs", inputs))
                        if keys
                    ]
                    raise StoreError(
                        "device_in_use",
                        f"{' and '.join(users)} are on the device "
                        f"{current.key!r}; move or delete them first",
                    )
                store.delete_device(conn, item_id)
                self._spec_change(agent_id)
                return current.key

        key = await self._db().run(delete)
        self._publish("device_deleted", agent_id, key)

    async def device_specs(self, agent_id: str) -> dict[str, DeviceRow]:
        """The devices of the agent by key."""
        rows = await self._db().run(lambda c: store.list_devices(c, agent_id))
        return {r.key: r for r in rows}

    async def link_devices(self, agent_id: str) -> list[dict[str, Any]]:
        """The devices of the agent for the agent snapshot of the link."""
        rows = await self._db().run(lambda c: store.list_devices(c, agent_id))
        return [r.link() for r in rows]

    # ------------------------------------------------------------- values

    async def specs(self, agent_id: str) -> dict[str, OutputRow]:
        """The outputs of the agent by key."""
        rows = await self._db().run(lambda c: store.list_for(c, agent_id))
        return {r.key: r for r in rows}

    async def output_specs(self, agent_id: str) -> dict[str, OutputSpec]:
        """The spec of each output of the agent, by key (``OutputAccess``)."""
        return {key: row.parsed() for key, row in (await self.specs(agent_id)).items()}

    async def set_values(  # noqa: PLR0913 - one value for each part of a write
        self,
        agent_id: str,
        values: Mapping[str, Any],
        *,
        context_id: str,
        invocation_id: str | None = None,
        attributes: Mapping[str, Mapping[str, Any] | None] | None = None,
        states: Mapping[str, Mapping[str, Any]] | None = None,
        checked_units: Mapping[str, str | None] | None = None,
    ) -> dict[str, Any]:
        """Store the values of the agent's outputs in one transaction.

        ``attributes`` maps an output key to the attributes of its value
        (TASK-152). Each key needs a value in ``values``. The attributes
        are part of the value: a key without attributes clears them, and a
        write with the same value but other attributes is a change.
        ``states`` maps an output key to its ``available`` and ``last_reset``
        (TASK-272, ``check_state``), which are part of the value too.

        Each value passes the check of its spec again, inside the
        transaction, so that a parallel spec change cannot slip a bad value
        through. ``checked_units`` maps an output key to the unit of the spec that
        the caller read before. The write fails with ``unit_changed`` and stores
        nothing when the output has another unit now (TASK-282).
        An unchanged value only records ``last_confirmed``. Each
        write, changed or not, gets a row of the write history (TASK-111)
        with ``invocation_id``.
        """
        now = _now()
        extra = attributes or {}
        more = states or {}
        stray = sorted(set(extra) - set(values))
        if stray:
            raise StoreError(
                "invalid_value",
                f"attributes for {', '.join(stray)} need a value in values",
            )

        def write(conn: sqlite3.Connection) -> tuple[list[str], list[str]]:
            changed: list[str] = []
            confirmed: list[str] = []
            at = self._clock()
            with transaction(conn):
                agent = find_agent(conn, agent_id)
                if agent is None:
                    raise StoreError("agent_not_found", "the agent is gone")
                limit = agent.definition.guardrails.max_output_changes
                rows = {r.key: r for r in store.list_for(conn, agent_id)}
                checked: list[_Write] = []
                for key, raw in values.items():
                    row = rows.get(key)
                    if row is None:
                        raise StoreError(
                            "unknown_output", f"you have no output {key!r}"
                        )
                    way = _OWN_WAY.get(row.spec["platform"])
                    if way is not None:
                        raise StoreError("invalid_value", f"{key}: {way}")
                    _check_unit(row, checked_units)
                    try:
                        spec = row.parsed()
                        checked.append(
                            _Write(
                                row,
                                check_value(spec, raw),
                                check_attributes(key, extra.get(key)),
                                check_state(spec, **more.get(key, {})),
                            )
                        )
                        check_platform_attributes(spec, checked[-1].attributes)
                    except OutputValueError as err:
                        raise StoreError("invalid_value", str(err)) from None
                _check_attributes_size(
                    list(rows.values()), {w.row.key: w.attributes for w in checked}
                )

                self._check_rate(
                    agent_id,
                    limit,
                    sum(1 for w in checked if not w.same()),
                    at,
                )
                for w in checked:
                    if w.same():
                        store.confirm(conn, w.row.id, now)
                        confirmed.append(w.row.key)
                    else:
                        store.set_value(
                            conn,
                            w.row.id,
                            w.value,
                            context_id=context_id,
                            now=now,
                            attributes=w.attributes,
                            state=w.state,
                        )
                        changed.append(w.row.key)
                history.record(
                    conn,
                    agent_id=agent_id,
                    writes=[
                        (
                            w.row.key,
                            history_value(w.row.spec["platform"], w.value),
                            w.row.key in changed,
                            w.attributes,
                        )
                        for w in checked
                    ],
                    units={w.row.key: w.row.spec.get("unit") for w in checked},
                    invocation_id=invocation_id,
                    written_at=now,
                    shadow=False,
                )
            # Count the changes only after the commit, so that a failed
            # transaction uses no quota (review R3). This runs on the
            # database worker thread, as the check does.
            self._count(agent_id, len(changed), at)
            return changed, confirmed

        changed, confirmed = await self._db().run(write)
        for key in changed:
            self._publish("value", agent_id, key)
        return {"changed": changed, "confirmed": confirmed, "at": now}

    def _spec_change(self, agent: str) -> None:
        """Last check in the transaction. A refusal rolls back the spec."""
        now = self._clock()
        for key, calls in list(self._spec_changes.items()):
            if calls[-1] <= now - self._window:
                del self._spec_changes[key]
        times = self._spec_changes.setdefault(agent, deque())
        while times and times[0] <= now - self._window:
            times.popleft()
        if len(times) >= SPEC_CHANGES:
            raise StoreError(
                "rate_limited",
                "too many output spec changes",
                retry_after=times[0] + self._window - now,
            )
        times.append(now)

    def _check_rate(self, agent_id: str, limit: int, count: int, now: float) -> None:
        """Raise ``rate_limited`` if ``count`` more changes pass ``limit``,
        the ``guardrails.max_output_changes`` of the agent."""
        if count == 0:
            return
        times = self._changes.get(agent_id, deque())
        while times and times[0] <= now - self._window:
            times.popleft()
        if len(times) + count > limit:
            wait = max(0.0, times[0] + self._window - now) if times else 0.0
            raise StoreError(
                "rate_limited",
                f"you can change at most {limit} output values in "
                f"{self._window:g} s (guardrails.max_output_changes); try "
                f"again in {wait:.0f} s, and write a value only when it "
                "changes",
                retry_after=wait,
            )

    def _count(self, agent_id: str, count: int, now: float) -> None:
        """Record ``count`` committed changes. Forget idle agents (R3)."""
        for other, times in list(self._changes.items()):
            if not times or times[-1] <= now - self._window:
                del self._changes[other]
        if count:
            self._changes.setdefault(agent_id, deque()).extend([now] * count)

    async def set_available(
        self, agent_id: str, key: str, *, available: bool
    ) -> dict[str, Any]:
        """Show an event or image output as available or not. It keeps its value.
        Return as ``set_values``."""
        now = _now()

        def write(conn: sqlite3.Connection) -> bool:
            at = self._clock()
            with transaction(conn):
                agent = check_agent(conn, agent_id)
                row = next(
                    (r for r in store.list_for(conn, agent_id) if r.key == key), None
                )
                if row is None:
                    raise StoreError("unknown_output", f"you have no output {key!r}")
                if row.state.get("available", True) is available:
                    return False
                limit = agent.definition.guardrails.max_output_changes
                self._check_rate(agent_id, limit, 1, at)
                put = store.set_available if available else store.set_unavailable
                put(conn, row.id, now)
            self._count(agent_id, 1, at)
            return True

        # After an event that waits for its answer: the event makes the output
        # available when it ends.
        async with self._lock(agent_id):
            changed = await self._db().run(write)
        if changed:
            self._publish("value", agent_id, key)
        return {"changed": [key] if changed else [], "confirmed": [], "at": now}

    async def fire(
        self,
        agent_id: str,
        key: str,
        value: Any,
        *,
        context_id: str,
        attributes: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Fire the event ``value`` of an event output in HA one time (TASK-272).

        Two equal events are two events. The app sends an event only to an
        integration that is connected now, and never a second time. It stores the
        event as the last one only after HA took it. Raise ``StoreError`` when HA
        did not take it: ``delivery_unknown`` when nobody knows."""
        # The agent can end its request. The steps still end, so the store and HA
        # agree.
        return await asyncio.shield(
            asyncio.create_task(
                self._fire(agent_id, key, value, context_id, attributes)
            )
        )

    async def _fire(
        self,
        agent_id: str,
        key: str,
        value: Any,
        context_id: str,
        attributes: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        def check(conn: sqlite3.Connection) -> tuple[dict[str, Any], bool]:
            at = self._clock()
            agent = check_agent(conn, agent_id)
            row = _own_row(conn, agent_id, key, "event")
            spec = row.parsed()
            try:
                # ``null`` is no event type.
                check_value(spec, "" if value is None else value)
                attrs = check_attributes(key, attributes)
                check_platform_attributes(spec, attrs)
            except OutputValueError as err:
                raise StoreError("invalid_value", str(err)) from None
            _check_attributes_size(store.list_for(conn, agent_id), {key: attrs})
            limit = agent.definition.guardrails.max_output_changes
            self._check_rate(agent_id, limit, 1, at)
            # A refused event counts too: it also makes work in HA.
            self._count(agent_id, 1, at)
            return attrs, bool(row.state)

        def show(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                row = _own_row(conn, agent_id, key, "event")
                store.set_available(conn, row.id, now)

        async def prepare() -> None:
            # HA fires no event of an unavailable entity. So the snapshot before the
            # event must make it available. It stays so when HA refuses the event.
            if hidden:
                await self._db().run(show)
                self._publish("value", agent_id, key)

        def keep(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                row = _own_row(conn, agent_id, key, "event")
                store.set_value(
                    conn,
                    row.id,
                    value,
                    context_id=context_id,
                    now=now,
                    attributes=attrs,
                )
                history.record(
                    conn,
                    agent_id=agent_id,
                    writes=[(key, value, True, attrs)],
                    units={key: row.spec.get("unit")},
                    invocation_id=None,
                    written_at=now,
                    shadow=False,
                )

        # One event at a time for each agent keeps the order.
        async with self._lock(agent_id):
            attrs, hidden = await self._db().run(check)
            if self.send_event is None:
                raise StoreError("ha_unavailable", "the link to HA is not ready")
            now = _now()
            event = {
                "key": key,
                "event_type": value,
                "attributes": attrs,
                "context_id": context_id,
                "at": now,
            }
            await self.send_event(agent_id, event, prepare)
            # The event is in HA. An output that went away since then has no last
            # event.
            with contextlib.suppress(StoreError):
                await self._db().run(keep)
        self._publish("value", agent_id, key)
        return {"changed": [key], "confirmed": [], "at": now}

    # ------------------------------------------------------------- images

    def _image_files(self) -> ImageFiles:
        if self._images is None:
            raise StoreError("unavailable", "the images are not available yet")
        return self._images

    async def set_image(
        self, agent_id: str, key: str, data: bytes, *, context_id: str
    ) -> dict[str, Any]:
        """Store the new image of an image output (TASK-272). The type comes from the
        bytes, never from the agent. Equal bytes are a confirmation."""
        kind = images.content_type(data)
        if len(data) > images.MAX_IMAGE_BYTES:
            limit = images.MAX_IMAGE_BYTES // 1024**2
            raise StoreError("too_large", f"an image has at most {limit} MiB")
        if kind is None:
            raise StoreError(
                "invalid_value", f"{key}: the image must be PNG, JPEG, WebP or GIF"
            )
        # The agent can end its request. The file and the row still agree.
        return await asyncio.shield(
            asyncio.create_task(self._set_image(agent_id, key, data, kind, context_id))
        )

    async def _set_image(
        self, agent_id: str, key: str, data: bytes, kind: str, context_id: str
    ) -> dict[str, Any]:
        files = self._image_files()
        sha256 = await asyncio.to_thread(lambda: hashlib.sha256(data).hexdigest())
        value = {"sha256": sha256, "content_type": kind, "size": len(data)}
        now = _now()

        def check(conn: sqlite3.Connection) -> bool:
            """True when the image is the one that the output has."""
            agent = check_agent(conn, agent_id)
            row = _own_row(conn, agent_id, key, "image")
            if row.value == value and not row.state:
                return True
            limit = agent.definition.guardrails.max_output_changes
            self._check_rate(agent_id, limit, 1, self._clock())
            others = sum(
                r.value["size"]
                for r in store.list_for(conn, agent_id)
                if r.spec["platform"] == "image" and r.value and r.key != key
            )
            if others + len(data) > images.MAX_AGENT_BYTES:
                most = images.MAX_AGENT_BYTES // 1024**2
                raise StoreError(
                    "too_large", f"all your images have at most {most} MiB together"
                )
            return False

        def keep(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                row = _own_row(conn, agent_id, key, "image")
                if same:
                    store.confirm(conn, row.id, now)
                else:
                    store.set_value(conn, row.id, value, context_id=context_id, now=now)
                history.record(
                    conn,
                    agent_id=agent_id,
                    writes=[(key, value, not same)],
                    units={key: row.spec.get("unit")},
                    invocation_id=None,
                    written_at=now,
                    shadow=False,
                )
            if not same:
                self._count(agent_id, 1, self._clock())

        async with self._lock(agent_id):
            same = await self._db().run(check)
            name = images.file_name(key, sha256)
            try:
                if not (same and await asyncio.to_thread(files.exists, agent_id, name)):
                    await asyncio.to_thread(files.write, agent_id, name, data)
                await self._db().run(keep)
            except OSError as err:
                _LOG.exception("cannot store an image of agent %s", agent_id)
                why = "the disk of the app"
                why += " is full" if err.errno in _DISK_FULL else " does not take it"
                msg = (
                    f"{key}: the app cannot store the image: {why}. The old image stays"
                )
                raise StoreError("storage_failed", msg) from err
            finally:
                await self._sweep(agent_id)
        if not same:
            self._publish("value", agent_id, key)
        return {
            "changed": [] if same else [key],
            "confirmed": [key] if same else [],
            "at": now,
            "value": value,
        }

    async def image(
        self, agent_id: str, key: str, sha256: str
    ) -> tuple[str, bytes] | None:
        """The type and the bytes of the image, or ``None`` when the output has no
        image or another one now."""
        row = (await self.specs(agent_id)).get(key)
        if row is None or row.spec["platform"] != "image" or not row.value:
            return None
        if row.value["sha256"] != sha256:
            return None
        name = images.file_name(key, sha256)
        data = await asyncio.to_thread(self._image_files().read, agent_id, name)
        return None if data is None else (row.value["content_type"], data)

    async def _sweep(self, agent_id: str) -> None:
        """Delete the files that no output names. The caller has the lock."""
        if self._images is None:
            return
        rows = await self.specs(agent_id)
        names = {
            images.file_name(key, row.value["sha256"])
            for key, row in rows.items()
            if row.spec["platform"] == "image" and row.value
        }
        try:
            await asyncio.to_thread(self._images.sweep, agent_id, names)
        except OSError:
            # The next change or the next start tries again.
            _LOG.exception("cannot delete old images of agent %s", agent_id)

    async def _sweep_agent(self, agent_id: str) -> None:
        async with self._lock(agent_id):
            await self._sweep(agent_id)

    def _on_event(self, event: ChangeEvent) -> None:
        if event.topic == "agents" and event.action == "deleted":
            task = asyncio.create_task(self._sweep_agent(event.id))
            self._sweeps.add(task)
            task.add_done_callback(self._sweeps.discard)

    def _lock(self, agent_id: str) -> asyncio.Lock:
        lock = self._locks.get(agent_id)
        if lock is None:
            lock = self._locks[agent_id] = asyncio.Lock()
        return lock

    async def link_outputs(self, agent_id: str) -> list[dict[str, Any]]:
        """The outputs of the agent for the agent snapshot of the link."""
        rows = await self._db().run(lambda c: store.list_for(c, agent_id))
        return [r.link() for r in rows]

    # ------------------------------------------------------------- routes

    def routes(self) -> list[web.RouteDef]:
        """The management routes."""
        return [
            web.get(_BASE, self._list),
            web.get(f"{_BASE}/changed", self._changed),
            web.get(f"{_BASE}/changed/calls", self._changed_history),
            web.get(f"{_BASE}/{_KEY}/history", self._history),
            web.get(f"{_BASE}/{_KEY}/image", self._image),
            web.delete(f"{_BASE}/{_KEY}", self._delete),
        ]

    async def overview(self, agent_id: str) -> list[dict[str, Any]]:
        """The outputs of the agent with their state (TASK-111): whether
        each is required and its staleness duration (TASK-126), the latest
        live and shadow write and the freshness."""
        link = self.link_state(agent_id) if self.link_state is not None else None
        find_entity = self.entity_id
        harnesses = self.harnesses

        def read(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            agent = find_agent(conn, agent_id)
            if agent is None:
                raise StoreError("agent_not_found", "the agent is gone")
            rows = store.list_for(conn, agent_id)
            harness = None if harnesses is None else harnesses.find(agent)
            required: Mapping[str, int] = (
                {} if harness is None else harness.required_outputs(conn, agent)
            )
            return output_overview(
                conn,
                agent_id,
                rows,
                required=required,
                link=link,
                now=datetime.now(UTC),
            )

        items = await self._db().run(read)
        for item in items:
            item["entity_id"] = (
                None if find_entity is None else find_entity(item["unique_id"])
            )
        return items

    async def _agent(self, request: web.Request) -> str:
        agent_id = request.match_info["agent_id"]
        found = await self._db().run(lambda c: find_agent(c, agent_id))
        if found is None:
            raise ApiError(404, "agent_not_found", f"no agent with ID {agent_id!r}")
        return agent_id

    async def _list(self, request: web.Request) -> web.Response:
        try:
            agent_id = await self._agent(request)
            items = await self.overview(agent_id)
            devices = await self._db().run(lambda c: store.list_devices(c, agent_id))
            inputs = [] if self.inputs is None else await self.inputs(agent_id)
        except StoreError as err:
            raise ApiError(503, err.code, err.message) from err
        return json_response(
            {
                "items": items,
                "devices": [d.public() for d in devices],
                "inputs": inputs,
            }
        )

    async def _history(self, request: web.Request) -> web.Response:
        key = request.match_info["key"]
        query = request.query
        before = _int_param(query.get("before"), "before", minimum=1)
        limit = _int_param(query.get("limit"), "limit", minimum=1)
        mode = query.get("mode", "all")
        if mode not in {"all", "live", "shadow"}:
            raise ApiError(400, "bad_request", "mode is all, live or shadow")
        shadow = None if mode == "all" else mode == "shadow"
        size = history.DEFAULT_PAGE if limit is None else min(limit, history.MAX_PAGE)
        try:
            agent_id = await self._agent(request)
            rows = await self._db().run(
                lambda c: history.page(
                    c, agent_id, key, shadow=shadow, before=before, limit=size + 1
                )
            )
        except StoreError as err:
            raise ApiError(503, err.code, err.message) from err
        more = len(rows) > size
        rows = rows[:size]
        return json_response(
            {
                "items": [r.public() for r in rows],
                "next_before": rows[-1].id if more and rows else None,
            }
        )

    async def _changed(self, request: web.Request) -> web.Response:
        query = request.query
        days = _int_param(query.get("days"), "days", minimum=1)
        limit = _int_param(query.get("limit"), "limit", minimum=1)
        offset = _int_param(query.get("offset"), "offset", minimum=0)
        if days is not None and days > changed.MAX_DAYS:
            raise ApiError(400, "bad_request", f"days is at most {changed.MAX_DAYS}")
        size = changed.DEFAULT_PAGE if limit is None else min(limit, changed.MAX_PAGE)
        try:
            agent_id = await self._agent(request)
            body = await self._db().run(
                lambda c: changed.changed(
                    c,
                    agent_id,
                    now=datetime.now(UTC),
                    days=days or changed.DEFAULT_DAYS,
                    limit=size,
                    offset=offset or 0,
                )
            )
        except StoreError as err:
            raise ApiError(503, err.code, err.message) from err
        return json_response(body)

    async def _changed_history(self, request: web.Request) -> web.Response:
        query = request.query
        target = query.get("target", "")
        if not 0 < len(target) <= changed.MAX_TARGET:
            raise ApiError(400, "bad_request", "target is 1 to 255 characters")
        before = _int_param(query.get("before"), "before", minimum=1)
        limit = _int_param(query.get("limit"), "limit", minimum=1)
        source = query.get("source", "audit")
        if source not in changed.SOURCES:
            raise ApiError(400, "bad_request", "source is audit or testing")
        size = changed.DEFAULT_PAGE if limit is None else min(limit, changed.MAX_PAGE)
        read = changed.audit_history if source == "audit" else changed.record_history
        try:
            agent_id = await self._agent(request)
            calls, next_before = await self._db().run(
                lambda c: read(c, agent_id, target, before=before, limit=size)
            )
        except StoreError as err:
            raise ApiError(503, err.code, err.message) from err
        return json_response(
            {"items": [c.public() for c in calls], "next_before": next_before}
        )

    async def _image(self, request: web.Request) -> web.Response:
        """The newest image of an image output, by its hash. It never runs as a page
        on the origin of the UI."""
        key = request.match_info["key"]
        try:
            agent_id = await self._agent(request)
            found = await self.image(agent_id, key, request.query.get("sha256", ""))
        except StoreError as err:
            raise ApiError(503, err.code, err.message) from err
        if found is None:
            raise ApiError(404, "not_found", f"{key!r} has no image with this sha256")
        kind, data = found
        return web.Response(
            body=data,
            headers={
                "Content-Type": kind,
                "Content-Disposition": "inline",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "sandbox",
                "Cache-Control": "private, no-cache",
            },
        )

    async def _delete(self, request: web.Request) -> web.Response:
        key = request.match_info["key"]
        try:
            agent_id = await self._agent(request)
            rows = await self.specs(agent_id)
            row = rows.get(key)
            if row is None:
                raise ApiError(404, "not_found", f"the agent has no output {key!r}")
            await self.delete(agent_id, "output", row.id)
        except StoreError as err:
            raise ApiError(503, err.code, err.message) from err
        return json_response({"deleted": key})


__all__ = ["TOPIC", "OutputsComponent"]
