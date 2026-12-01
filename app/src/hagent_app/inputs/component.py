"""The declared inputs component (TASK-83).

A code agent declares its inputs in ``[inputs]`` of ``agent.toml``. The
last valid version of the file (table ``code_declarations``) holds the
specs. This component holds the values (table ``code_input_values``):

- ``set_value``: the integration link stores the value that a person or an
  automation set in HA. The value passes the check of the declared spec
  again here: the app never trusts the integration.
- ``values``: the current value of each input, for the invocation data of
  each invocation of the agent code (``inputs``).
- ``link_inputs``: the inputs of the agent snapshot of the link.
- ``synced``: the declaration sync calls it after it stored a new last
  valid version. It deletes the value of each input that the version does
  not declare, and the value that a changed spec refuses.

Each change publishes the change event ``inputs`` with the agent ID. The
integration link listens to it and sends the agent snapshot again.

Scope: each method takes the agent ID from the caller (the link command or
the runtime), and reads the declarations of that agent only.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from hagent_app import json_text
from hagent_app.inputs.spec import (
    ButtonSpec,
    InputSpec,
    InputValueError,
    check_value,
    initial_value,
    parse_spec,
)
from hagent_app.storage import transaction
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvents
    from hagent_app.storage import Database

TOPIC = "inputs"
# The room for the value of one input in the link form: a text of 255
# characters is at most 1530 bytes as JSON (``\\u`` escapes). The time, the
# user ID and the context ID add about 100 bytes.
VALUE_ROOM_BYTES = 1800


def unique_id(agent_id: str, key: str) -> str:
    """The HA unique ID of a declared input."""
    return f"{agent_id}_input_{key}"


def link_form(spec_data: Mapping[str, Any]) -> dict[str, Any]:
    """The spec part of the link form of one input (no value)."""
    return {
        "key": spec_data.get("key"),
        "name": spec_data.get("name"),
        "platform": spec_data.get("platform"),
        "icon": spec_data.get("icon"),
        "device_class": spec_data.get("device_class"),
        "options": spec_data.get("options"),
        "min": spec_data.get("min"),
        "max": spec_data.get("max"),
        "step": spec_data.get("step"),
        "unit": spec_data.get("unit"),
        "mode": spec_data.get("mode"),
    }


def link_size(inputs: Mapping[str, Mapping[str, Any]]) -> int:
    """The largest size in bytes of the link form of ``inputs``: each value
    counts at its largest size."""
    specs = [
        {
            **link_form(s),
            "value": None,
            "value_at": None,
            "user_id": None,
            "context_id": None,
        }
        for s in inputs.values()
    ]
    size = len(json.dumps(specs, ensure_ascii=False).encode())
    return size + len(specs) * VALUE_ROOM_BYTES


@dataclass(frozen=True, slots=True)
class InputChange:
    """One stored change of an input."""

    key: str
    platform: str
    value: Any
    value_at: str


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _declared(conn: sqlite3.Connection, agent_id: str) -> dict[str, dict[str, Any]]:
    """The input specs of the last valid version of ``agent.toml``."""
    row = conn.execute(
        "SELECT data FROM code_declarations WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    if row is None:
        return {}
    inputs = json.loads(row[0]).get("inputs") or {}
    return {str(k): dict(v) for k, v in inputs.items()}


def _rows(conn: sqlite3.Connection, agent_id: str) -> dict[str, tuple[Any, ...]]:
    """The stored value, its time, the user ID and the context ID of each
    input of the agent."""
    found: dict[str, tuple[Any, ...]] = {}
    for key, value, value_at, user_id, context_id in conn.execute(
        "SELECT key, value, value_at, user_id, context_id FROM code_input_values"
        " WHERE agent_id = ?",
        (agent_id,),
    ):
        found[key] = (
            None if value is None else json.loads(value),
            value_at,
            user_id,
            context_id,
        )
    return found


def _delete(conn: sqlite3.Connection, agent_id: str, key: str) -> None:
    conn.execute(
        "DELETE FROM code_input_values WHERE agent_id = ? AND key = ?",
        (agent_id, key),
    )


def current_values(conn: sqlite3.Connection, agent_id: str) -> dict[str, Any]:
    """The current value of each declared input that has a value (each kind
    except ``button``): the stored value, else ``initial``."""
    declared = _declared(conn, agent_id)
    rows = _rows(conn, agent_id)
    found: dict[str, Any] = {}
    for key, data in sorted(declared.items()):
        spec = parse_spec(data)
        if isinstance(spec, ButtonSpec):
            continue
        row = rows.get(key)
        found[key] = initial_value(spec) if row is None else row[0]
    return found


class InputsComponent:
    """The values of declared inputs. List it before ``code`` and ``link``."""

    name = "inputs"

    def __init__(self, events: ChangeEvents | None = None) -> None:
        self._events = events
        self._database: Database | None = None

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
            raise StoreError("unavailable", "declared inputs are not available yet")
        return self._database

    def _publish(self, action: str, agent_id: str, key: str | None = None) -> None:
        if self._events is not None:
            self._events.publish(TOPIC, action, agent_id, {"key": key})

    async def specs(self, agent_id: str) -> dict[str, InputSpec]:
        """The declared input specs of the agent, by key."""
        found = await self._db().run(lambda c: _declared(c, agent_id))
        return {k: parse_spec(v) for k, v in found.items()}

    async def set_value(
        self,
        agent_id: str,
        key: str,
        value: Any,
        *,
        user_id: str | None,
        context_id: str | None,
    ) -> InputChange:
        """Check and store the value of a declared input. Raise
        ``StoreError`` (``unknown_input`` or ``invalid_value``)."""
        now = _now()

        def write(conn: sqlite3.Connection) -> InputChange:
            with transaction(conn):
                data = _declared(conn, agent_id).get(key)
                if data is None:
                    raise StoreError("unknown_input", f"the agent has no input {key!r}")
                spec = parse_spec(data)
                try:
                    checked = check_value(spec, value)
                except InputValueError as err:
                    raise StoreError("invalid_value", str(err)) from None
                conn.execute(
                    "INSERT INTO code_input_values (agent_id, key, value, value_at,"
                    " user_id, context_id) VALUES (?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (agent_id, key) DO UPDATE SET value = excluded.value,"
                    " value_at = excluded.value_at, user_id = excluded.user_id,"
                    " context_id = excluded.context_id",
                    (
                        agent_id,
                        key,
                        None if checked is None else json_text.dumps(checked),
                        now,
                        user_id,
                        context_id,
                    ),
                )
                return InputChange(key, spec.platform, checked, now)

        change = await self._db().run(write)
        self._publish("value", agent_id, key)
        return change

    async def values(self, agent_id: str) -> dict[str, Any]:
        """The current value of each declared input (``current_values``)."""
        return await self._db().run(lambda c: current_values(c, agent_id))

    async def link_inputs(self, agent_id: str) -> list[dict[str, Any]]:
        """The inputs of the agent for the agent snapshot of the link.

        ``value_at`` is the time of the last change in HA, or ``None``
        before the first change. For a button it is the time of the last
        press. ``user_id`` and ``context_id`` name the HA user and the HA
        context of the last change, so the integration writes the state
        with that context.
        """

        def read(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            declared = _declared(conn, agent_id)
            rows = _rows(conn, agent_id)
            items = []
            for key, data in sorted(declared.items()):
                row = rows.get(key)
                value = initial_value(parse_spec(data)) if row is None else row[0]
                items.append(
                    {
                        **link_form(data),
                        "value": value,
                        "value_at": None if row is None else row[1],
                        "user_id": None if row is None else row[2],
                        "context_id": None if row is None else row[3],
                    }
                )
            return items

        return await self._db().run(read)

    async def synced(self, agent_id: str) -> None:
        """Bring the values in line with the new last valid version, then
        publish the change. A value that the new spec refuses goes: the
        input then shows ``initial`` again."""

        def clean(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                declared = _declared(conn, agent_id)
                for key, (value, *_rest) in _rows(conn, agent_id).items():
                    data = declared.get(key)
                    if data is None:
                        _delete(conn, agent_id, key)
                        continue
                    try:
                        check_value(parse_spec(data), value)
                    except InputValueError, ValidationError:
                        _delete(conn, agent_id, key)

        await self._db().run(clean)
        self._publish("synced", agent_id)


__all__ = [
    "TOPIC",
    "VALUE_ROOM_BYTES",
    "InputChange",
    "InputsComponent",
    "current_values",
    "link_form",
    "link_size",
    "unique_id",
]
