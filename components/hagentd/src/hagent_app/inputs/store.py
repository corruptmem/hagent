"""The ``managed_inputs`` table (TASK-271)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from hagent_app import json_text
from hagent_app.inputs.spec import InputSpec, initial_value, parse_spec

_COLUMNS = (
    "agent_id, key, spec, value, value_at, user_id, user_name, context_id,"
    " created_at, updated_at, memory"
)
# The fields of the spec that each link form has, ``null`` for none. A later field
# is in the form only when the spec has it.
_LINK_FIELDS = (
    "icon",
    "device_class",
    "options",
    "min",
    "max",
    "step",
    "unit",
    "mode",
    "device",
)
# The fields of the spec that only the agent and the user see.
_OWN_FIELDS = frozenset({"inbox", "initial"})


def unique_id(agent_id: str, key: str) -> str:
    """The HA unique ID of a managed input."""
    return f"{agent_id}_input_{key}"


def is_secret(spec: Mapping[str, Any]) -> bool:
    """True when the value of an input with this spec is a password."""
    return spec.get("platform") == "text" and spec.get("mode") == "password"


@dataclass(frozen=True, slots=True)
class InputRow:
    """One managed input with its current value."""

    agent_id: str
    key: str
    spec: dict[str, Any]
    value: Any
    # The time of the last change or press. ``None`` before the first one.
    value_at: str | None
    # The HA user of the last change. ``None``: no user is known, or the agent
    # set the value.
    user_id: str | None
    user_name: str | None
    context_id: str | None
    created_at: str
    updated_at: str
    # What the app remembers and nobody sees (``changes.Change``).
    memory: dict[str, Any] = field(default_factory=dict)

    def parsed(self) -> InputSpec:
        """The spec as a model."""
        return parse_spec(self.spec)

    def more_fields(self) -> dict[str, Any]:
        """The fields of the spec that are not in each link form."""
        known = {"key", "name", "platform", *_LINK_FIELDS, *_OWN_FIELDS}
        return {k: v for k, v in self.spec.items() if k not in known}

    @property
    def secret(self) -> bool:
        """True for a text input with the mode ``password``: only the agent and HA
        see its value."""
        return is_secret(self.spec)

    def link(self) -> dict[str, Any]:
        """The JSON form of the agent snapshot of the link."""
        return {
            "key": self.key,
            "name": self.spec.get("name"),
            "platform": self.spec.get("platform"),
            **{f: self.spec.get(f) for f in _LINK_FIELDS},
            **self.more_fields(),
            "value": self.value,
            "value_at": self.value_at,
            "user_id": self.user_id,
            "context_id": self.context_id,
        }

    def public(self) -> dict[str, Any]:
        """The JSON form of the channel and of the management API."""
        return {
            **self.link(),
            "inbox": self.spec.get("inbox"),
            "initial": self.spec.get("initial"),
            "user_name": self.user_name,
            "unique_id": unique_id(self.agent_id, self.key),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def for_operator(self) -> dict[str, Any]:
        """The JSON form of the management API. It never holds a password."""
        data = self.public()
        if self.secret:
            data |= {"value": None, "value_set": bool(self.value)}
        return data


def _row(row: sqlite3.Row | tuple[Any, ...]) -> InputRow:
    agent_id, key, spec, value, at, user, name, context, made, changed, memory = row
    parsed = None if value is None else json.loads(value)
    remembered = {} if memory is None else json.loads(memory)
    return InputRow(
        agent_id,
        key,
        json.loads(spec),
        parsed,
        at,
        user,
        name,
        context,
        made,
        changed,
        remembered,
    )


def get(conn: sqlite3.Connection, agent_id: str, key: str) -> InputRow | None:
    """One input of the agent, or ``None``."""
    row = conn.execute(
        f"SELECT {_COLUMNS} FROM managed_inputs WHERE agent_id = ? AND key = ?",  # noqa: S608
        (agent_id, key),
    ).fetchone()
    return None if row is None else _row(row)


def list_for(conn: sqlite3.Connection, agent_id: str) -> list[InputRow]:
    """The inputs of one agent, by key."""
    return [
        _row(r)
        for r in conn.execute(
            f"SELECT {_COLUMNS} FROM managed_inputs"  # noqa: S608
            " WHERE agent_id = ? ORDER BY key",
            (agent_id,),
        )
    ]


def count(conn: sqlite3.Connection, agent_id: str) -> int:
    """The number of inputs of the agent."""
    row = conn.execute(
        "SELECT COUNT(*) FROM managed_inputs WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    return int(row[0])


def on_device(conn: sqlite3.Connection, agent_id: str, device_key: str) -> list[str]:
    """The keys of the inputs of the agent that name the device."""
    return [
        r.key for r in list_for(conn, agent_id) if r.spec.get("device") == device_key
    ]


def insert(conn: sqlite3.Connection, agent_id: str, spec: InputSpec, now: str) -> None:
    """Insert an input with its first value."""
    conn.execute(
        "INSERT INTO managed_inputs (agent_id, key, spec, value, created_at,"
        " updated_at) VALUES (?, ?, ?, ?, ?, ?)",
        (
            agent_id,
            spec.key,
            json_text.dumps(spec.to_data(), ensure_ascii=False),
            _json(initial_value(spec)),
            now,
            now,
        ),
    )


def _json(value: Any) -> str | None:
    return None if value is None else json_text.dumps(value, ensure_ascii=False)


def replace_spec(
    conn: sqlite3.Connection,
    agent_id: str,
    key: str,
    spec: Mapping[str, Any],
    now: str,
) -> None:
    """Replace the spec of an input. The value stays."""
    conn.execute(
        "UPDATE managed_inputs SET spec = ?, updated_at = ?"
        " WHERE agent_id = ? AND key = ?",
        (json_text.dumps(dict(spec), ensure_ascii=False), now, agent_id, key),
    )


def set_value(  # noqa: PLR0913 - one value for each column
    conn: sqlite3.Connection,
    agent_id: str,
    key: str,
    value: Any,
    *,
    value_at: str | None,
    user_id: str | None = None,
    user_name: str | None = None,
    context_id: str | None = None,
    memory: Mapping[str, Any] | None = None,
) -> None:
    """Store a value with its time, its person and its memory."""
    conn.execute(
        "UPDATE managed_inputs SET value = ?, value_at = ?, user_id = ?,"
        " user_name = ?, context_id = ?, memory = ? WHERE agent_id = ? AND key = ?",
        (
            _json(value),
            value_at,
            user_id,
            user_name,
            context_id,
            _json(dict(memory)) if memory else None,
            agent_id,
            key,
        ),
    )


def delete(conn: sqlite3.Connection, agent_id: str, key: str) -> bool:
    """Delete one input. ``False``: the agent has no such input."""
    done = conn.execute(
        "DELETE FROM managed_inputs WHERE agent_id = ? AND key = ?", (agent_id, key)
    )
    return done.rowcount > 0
