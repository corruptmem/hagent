"""The ``managed_outputs`` table (migration 1380, task-64) and the
``managed_devices`` table (TASK-137)."""

from __future__ import annotations

import json
import secrets
import sqlite3
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from hagent_app import json_text
from hagent_app.outputs.spec import OutputSpec, parse_spec

_COLUMNS = (
    "id, agent_id, key, spec, value, value_at, last_confirmed, context_id,"
    " created_at, updated_at, attributes, state"
)
# The fields of the spec that each link form has, ``null`` for none. A later field
# is in the form only when the spec has it.
_LINK_FIELDS = (
    "unit",
    "device_class",
    "state_class",
    "options",
    "icon",
    "device",
)
_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def new_context_id() -> str:
    """A new HA context ID: a ULID (48-bit time in ms, 80 random bits)."""
    value = (time.time_ns() // 1_000_000 << 80) | secrets.randbits(80)
    return "".join(_CROCKFORD[(value >> (5 * i)) & 31] for i in reversed(range(26)))


def unique_id(agent_id: str, key: str) -> str:
    """The HA unique ID of a managed output."""
    return f"{agent_id}_output_{key}"


def device_identifier(agent_id: str, key: str) -> str:
    """The HA device identifier of a managed device (TASK-137)."""
    return f"{agent_id}_device_{key}"


@dataclass(frozen=True, slots=True)
class OutputRow:
    """One managed output with its current value."""

    id: str
    agent_id: str
    key: str
    spec: dict[str, Any]
    value: Any
    value_at: str | None
    last_confirmed: str | None
    context_id: str | None
    created_at: str
    updated_at: str
    # The attributes of the current value (TASK-152): a flat object, empty
    # for none. They are part of the value.
    attributes: dict[str, Any] = field(default_factory=dict)
    # ``available`` and ``last_reset`` of the current value (TASK-272), empty for
    # none (``spec.check_state``).
    state: dict[str, Any] = field(default_factory=dict)

    def parsed(self) -> OutputSpec:
        """The spec as a model."""
        return parse_spec(self.spec, stored=True)

    def more_fields(self) -> dict[str, Any]:
        """The fields of the spec that are not in each link form."""
        known = {"key", "name", "platform", *_LINK_FIELDS}
        return {k: v for k, v in self.spec.items() if k not in known}

    def public(self) -> dict[str, Any]:
        """The JSON form for the tools and the management API."""
        return {
            "id": self.id,
            "agent_id": self.agent_id,
            "key": self.key,
            "name": self.spec.get("name"),
            "platform": self.spec.get("platform"),
            "spec": dict(self.spec),
            "value": self.value,
            "attributes": dict(self.attributes),
            **self.state,
            "value_at": self.value_at,
            "last_confirmed": self.last_confirmed,
            "unique_id": unique_id(self.agent_id, self.key),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def link(self) -> dict[str, Any]:
        """The JSON form of the agent snapshot of the link."""
        spec = self.spec
        return {
            "key": self.key,
            "name": spec.get("name"),
            "platform": spec.get("platform"),
            **{f: spec.get(f) for f in _LINK_FIELDS},
            **self.more_fields(),
            "value": self.value,
            # Link revision 9 (TASK-152). An integration before revision 9
            # ignores the field.
            "attributes": dict(self.attributes),
            **self.state,
            "value_at": self.value_at,
            "context_id": self.context_id,
        }


def _row(row: sqlite3.Row | tuple[Any, ...]) -> OutputRow:
    (
        item_id,
        agent_id,
        key,
        spec,
        value,
        value_at,
        confirmed,
        context_id,
        created,
        updated,
        attributes,
        state,
    ) = tuple(row)
    parsed_spec = json.loads(spec)
    parsed = None if value is None else json.loads(value)
    if parsed_spec.get("device_class") == "uptime" and not isinstance(parsed, str):
        # Before TASK-272 the app took a number here, and HA could not show it.
        parsed = None
    return OutputRow(
        item_id,
        agent_id,
        key,
        parsed_spec,
        parsed,
        value_at,
        confirmed,
        context_id,
        created,
        updated,
        {} if attributes is None else json.loads(attributes),
        {} if state is None else json.loads(state),
    )


def _attributes_json(attributes: Mapping[str, Any] | None) -> str | None:
    """The stored form of the attributes: NULL for none."""
    return _json(dict(attributes)) if attributes else None


def _json(value: Any) -> str:
    return json_text.dumps(value, ensure_ascii=False, sort_keys=True)


def get(conn: sqlite3.Connection, item_id: str) -> OutputRow | None:
    """One output by item ID, or ``None``."""
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM managed_outputs WHERE id = ?",  # noqa: S608
        (item_id,),
    ).fetchone()
    return None if row is None else _row(row)


def list_for(conn: sqlite3.Connection, agent_id: str | None) -> list[OutputRow]:
    """The outputs of one agent, or of every agent, by key."""
    sql = f"SELECT {_COLUMNS} FROM managed_outputs"  # noqa: S608
    params: tuple[Any, ...] = ()
    if agent_id is not None:
        sql += " WHERE agent_id = ?"
        params = (agent_id,)
    sql += " ORDER BY agent_id, key"
    return [_row(r) for r in conn.execute(sql, params)]


def count(conn: sqlite3.Connection, agent_id: str) -> int:
    """The number of outputs of the agent."""
    (found,) = conn.execute(
        "SELECT COUNT(*) FROM managed_outputs WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    return int(found)


def insert(
    conn: sqlite3.Connection, agent_id: str, spec: Mapping[str, Any], now: str
) -> OutputRow:
    """Insert an output. Raise ``sqlite3.IntegrityError`` for a used key."""
    item_id = uuid.uuid4().hex
    key = str(spec["key"])
    conn.execute(
        f"INSERT INTO managed_outputs ({_COLUMNS}) "  # noqa: S608
        "VALUES (?, ?, ?, ?, NULL, NULL, NULL, NULL, ?, ?, NULL, NULL)",
        (item_id, agent_id, key, _json(spec), now, now),
    )
    return OutputRow(
        item_id, agent_id, key, dict(spec), None, None, None, None, now, now
    )


def replace_spec(  # noqa: PLR0913
    conn: sqlite3.Connection,
    item_id: str,
    spec: Mapping[str, Any],
    *,
    value: Any,
    value_at: str | None,
    context_id: str | None,
    now: str,
    clear_attributes: bool = False,
    state: Mapping[str, Any] | None = None,
) -> None:
    """Replace the spec, and the value when the new spec refuses it. A
    cleared value also clears its attributes (``clear_attributes``)."""
    conn.execute(
        "UPDATE managed_outputs SET spec = ?, value = ?, value_at = ?,"
        " context_id = ?, updated_at = ?,"
        " attributes = CASE WHEN ? THEN attributes END, state = ? WHERE id = ?",
        (
            _json(spec),
            None if value is None else _json(value),
            value_at,
            context_id,
            now,
            int(not clear_attributes),
            _attributes_json(state),
            item_id,
        ),
    )


def set_value(  # noqa: PLR0913 - the columns of one write
    conn: sqlite3.Connection,
    item_id: str,
    value: Any,
    *,
    context_id: str,
    now: str,
    attributes: Mapping[str, Any] | None = None,
    state: Mapping[str, Any] | None = None,
) -> None:
    """Store a changed value with its attributes (TASK-152) and its state
    (TASK-272)."""
    conn.execute(
        "UPDATE managed_outputs SET value = ?, value_at = ?, last_confirmed = ?,"
        " context_id = ?, attributes = ?, state = ? WHERE id = ?",
        (
            None if value is None else _json(value),
            now,
            now,
            context_id,
            _attributes_json(attributes),
            _attributes_json(state),
            item_id,
        ),
    )


def set_unavailable(conn: sqlite3.Connection, item_id: str, now: str) -> None:
    """Say that HA must show the output as unavailable, and keep the value: the last
    event of an event output is still its last event."""
    conn.execute(
        "UPDATE managed_outputs SET state = ?, updated_at = ? WHERE id = ?",
        (_attributes_json({"available": False}), now, item_id),
    )


def set_available(conn: sqlite3.Connection, item_id: str, now: str) -> None:
    """The output is available again, with the value that it has."""
    conn.execute(
        "UPDATE managed_outputs SET state = NULL, updated_at = ? WHERE id = ?",
        (now, item_id),
    )


def confirm(conn: sqlite3.Connection, item_id: str, now: str) -> None:
    """Record an unchanged value: only ``last_confirmed`` changes."""
    conn.execute(
        "UPDATE managed_outputs SET last_confirmed = ? WHERE id = ?", (now, item_id)
    )


def delete(conn: sqlite3.Connection, item_id: str) -> None:
    """Delete one output."""
    conn.execute("DELETE FROM managed_outputs WHERE id = ?", (item_id,))


def delete_agent(conn: sqlite3.Connection, agent_id: str) -> None:
    """Delete every output of an agent."""
    conn.execute("DELETE FROM managed_outputs WHERE agent_id = ?", (agent_id,))


# ------------------------------------------------------------ devices

_DEVICE_COLUMNS = "id, agent_id, key, spec, created_at, updated_at"


@dataclass(frozen=True, slots=True)
class DeviceRow:
    """One managed device (TASK-137)."""

    id: str
    agent_id: str
    key: str
    spec: dict[str, Any]
    created_at: str
    updated_at: str

    def public(self) -> dict[str, Any]:
        """The JSON form for the tools and the management API."""
        return {
            "id": self.id,
            "agent_id": self.agent_id,
            "key": self.key,
            "name": self.spec.get("name"),
            "spec": dict(self.spec),
            "identifier": device_identifier(self.agent_id, self.key),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def link(self) -> dict[str, Any]:
        """The JSON form of the agent snapshot of the link."""
        return {
            "key": self.key,
            "name": self.spec.get("name"),
            "suggested_area": self.spec.get("suggested_area"),
            "model": self.spec.get("model"),
            # The fields of TASK-272, when the agent set them.
            **{
                k: v
                for k, v in self.spec.items()
                if k not in {"key", "name", "suggested_area", "model"}
            },
        }


def _device_row(row: sqlite3.Row | tuple[Any, ...]) -> DeviceRow:
    item_id, agent_id, key, spec, created, updated = tuple(row)
    return DeviceRow(item_id, agent_id, key, json.loads(spec), created, updated)


def get_device(conn: sqlite3.Connection, item_id: str) -> DeviceRow | None:
    """One device by item ID, or ``None``."""
    row = conn.execute(
        f"SELECT {_DEVICE_COLUMNS} FROM managed_devices WHERE id = ?",  # noqa: S608
        (item_id,),
    ).fetchone()
    return None if row is None else _device_row(row)


def list_devices(conn: sqlite3.Connection, agent_id: str) -> list[DeviceRow]:
    """The devices of one agent, by key."""
    return [
        _device_row(r)
        for r in conn.execute(
            f"SELECT {_DEVICE_COLUMNS} FROM managed_devices"  # noqa: S608
            " WHERE agent_id = ? ORDER BY key",
            (agent_id,),
        )
    ]


def device_keys(conn: sqlite3.Connection, agent_id: str) -> set[str]:
    """The device keys of the agent."""
    return {
        str(k)
        for (k,) in conn.execute(
            "SELECT key FROM managed_devices WHERE agent_id = ?", (agent_id,)
        )
    }


def insert_device(
    conn: sqlite3.Connection, agent_id: str, spec: Mapping[str, Any], now: str
) -> DeviceRow:
    """Insert a device. Raise ``sqlite3.IntegrityError`` for a used key."""
    item_id = uuid.uuid4().hex
    key = str(spec["key"])
    conn.execute(
        f"INSERT INTO managed_devices ({_DEVICE_COLUMNS}) "  # noqa: S608
        "VALUES (?, ?, ?, ?, ?, ?)",
        (item_id, agent_id, key, _json(spec), now, now),
    )
    return DeviceRow(item_id, agent_id, key, dict(spec), now, now)


def replace_device_spec(
    conn: sqlite3.Connection, item_id: str, spec: Mapping[str, Any], now: str
) -> None:
    """Replace the spec of a device."""
    conn.execute(
        "UPDATE managed_devices SET spec = ?, updated_at = ? WHERE id = ?",
        (_json(spec), now, item_id),
    )


def delete_device(conn: sqlite3.Connection, item_id: str) -> None:
    """Delete one device."""
    conn.execute("DELETE FROM managed_devices WHERE id = ?", (item_id,))


def outputs_on(conn: sqlite3.Connection, agent_id: str, device_key: str) -> list[str]:
    """The keys of the outputs of the agent that name the device."""
    return [
        r.key for r in list_for(conn, agent_id) if r.spec.get("device") == device_key
    ]
