"""The settings store.

``SettingsService`` keeps the rows of ``app_settings`` in memory. Reads are
plain method calls, so that a provider call can read a key without a
database round trip. A change writes the database first, then the memory
copy, then tells the listeners.

API keys are rows with the key ``api_key.<provider>``. ``key`` returns them
as a ``Secret``. ``key_saved_at`` returns the ``updated_at`` of the row: the
time of the last save of the key (TASK-231.8). No method returns a key
as plain text, and no log line holds one.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from hagent_app.providers.config import PROVIDERS, Provider, Secret
from hagent_app.settings.model import (
    APP_ACTOR,
    Actor,
    HistoryAction,
    HistoryEntry,
    operator_only,
    readable,
    setting_names,
)
from hagent_app.storage import transaction

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)
_KEY_PREFIX = "api_key."

type Listener = Callable[[frozenset[str]], None]

_HISTORY_SELECT = """
SELECT id, changed_at, actor_kind, actor_id, action, names, before, after,
       keys_before, keys_after, restored_from
FROM app_settings_history
"""


@dataclass(frozen=True, slots=True)
class _Record:
    """The history data of one change. ``after`` holds the stored values."""

    actor: Actor
    action: HistoryAction
    names: tuple[str, ...]
    after: Mapping[str, Any]
    keys_after: Mapping[str, bool]
    restored_from: int | None = None


def _entry(row: Any) -> HistoryEntry:
    """A history entry. It can name a setting that the app removed. A restore
    ignores such a name."""
    return HistoryEntry(
        id=row[0],
        changed_at=row[1],
        actor=Actor(row[2], row[3]),
        action=row[4],
        names=tuple(json.loads(row[5])),
        before=json.loads(row[6]),
        after=json.loads(row[7]),
        keys_before=json.loads(row[8]),
        keys_after=json.loads(row[9]),
        restored_from=row[10],
    )


class SettingsConflictError(Exception):
    """A setting changed since the caller read it (task-31.2)."""


class SettingsHistoryMovedError(SettingsConflictError):
    """The newest history entry is not the one that the caller read
    (TASK-293.6)."""

    def __init__(self, current_id: int) -> None:
        super().__init__("the settings changed")
        self.current_id = current_id


class SettingsPersonOnlyError(Exception):
    """An actor that is not a person tried to change a setting that only a
    person changes."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _check_actor(actor: Actor, names: Iterable[str]) -> None:
    """Raise ``SettingsPersonOnlyError`` when an agent changes a backstop of
    the operator (``OPERATOR_ONLY_SETTINGS``, TASK-109). The check reads
    the setting name without its kind, so it holds for each harness."""
    if actor.kind != "agent":
        return
    denied = sorted(n for n in set(names) if operator_only(n))
    if denied:
        msg = f"an agent cannot change these settings: {', '.join(denied)}"
        raise SettingsPersonOnlyError(msg)


class SettingsService:
    """The stored settings and the API keys. See the module docstring."""

    def __init__(self, db: Database) -> None:
        self._db = db
        self._values: dict[str, Any] = {}
        self._keys: dict[str, Secret] = {}
        self._key_saved: dict[str, str] = {}
        self._listeners: list[Listener] = []
        # One change at a time: each change reads the memory copy, writes the
        # database and its history row, then replaces the memory copy.
        self._lock = asyncio.Lock()

    async def load(self) -> None:
        """Read every row into memory."""
        rows = await self._db.run(
            lambda c: c.execute(
                "SELECT key, value, updated_at FROM app_settings"
            ).fetchall()
        )
        values: dict[str, Any] = {}
        keys: dict[str, Secret] = {}
        saved: dict[str, str] = {}
        known = set(setting_names())
        for name, raw, updated_at in rows:
            if name.startswith(_KEY_PREFIX):
                provider = name.removeprefix(_KEY_PREFIX)
                if provider in PROVIDERS:
                    keys[provider] = Secret(json.loads(raw))
                    saved[provider] = updated_at
            elif name in known:
                values[name] = readable(name, json.loads(raw))
            else:
                _LOG.warning("ignoring unknown setting %r", name)
        self._values = values
        self._keys = keys
        self._key_saved = saved

    # Reads

    def stored(self, name: str) -> Any:
        """The stored value of a setting, or ``None``."""
        return self._values.get(name)

    def stored_values(self) -> dict[str, Any]:
        """Every setting name with its stored value or ``None``."""
        return {name: self._values.get(name) for name in setting_names()}

    def key(self, provider: Provider) -> Secret | None:
        """The stored API key of ``provider``, or ``None``."""
        return self._keys.get(provider)

    def key_saved_at(self, provider: Provider) -> str | None:
        """The UTC time (ISO 8601) of the last save of the stored key of
        ``provider``, or ``None`` when the settings hold no key."""
        if provider not in self._keys:
            return None
        return self._key_saved.get(provider)

    # Changes

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Call ``listener`` with the changed names after each change.

        The listener is a plain function. It runs on the event loop and must
        be fast. Return a function that removes the listener.
        """
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    async def update(
        self,
        changes: Mapping[str, Any],
        actor: Actor = APP_ACTOR,
        *,
        action: HistoryAction = "change",
        restored_from: int | None = None,
        expected: Mapping[str, Any] | None = None,
    ) -> int:
        """Store validated values. ``None`` deletes the row (back to default).

        The change and its history row use one transaction. Return the ID
        of the history row. With ``expected``, each named setting must
        still hold that stored value (``None``: not stored). The check runs
        under the same lock as the write; a mismatch raises
        ``SettingsConflictError`` and changes nothing.
        """
        async with self._lock:
            for name, value in (expected or {}).items():
                if json.dumps(self._values.get(name), sort_keys=True) != json.dumps(
                    value, sort_keys=True
                ):
                    msg = f"the setting {name} changed"
                    raise SettingsConflictError(msg)
            return await self._update(changes, actor, action, restored_from)

    async def _update(
        self,
        changes: Mapping[str, Any],
        actor: Actor,
        action: HistoryAction,
        restored_from: int | None,
    ) -> int:
        unknown = set(changes) - set(setting_names())
        if unknown:
            msg = f"unknown settings: {sorted(unknown)}"
            raise ValueError(msg)
        _check_actor(actor, changes)
        after = dict(self._values)
        for name, value in changes.items():
            if value is None:
                after.pop(name, None)
            else:
                after[name] = value
        entry_id = await self._write(
            dict(changes),
            _Record(
                actor, action, tuple(changes), after, self._key_flags(), restored_from
            ),
        )
        self._values = after
        self._notify(frozenset(changes))
        return entry_id

    async def set_key(
        self, provider: Provider, value: str | None, actor: Actor = APP_ACTOR
    ) -> None:
        """Store or delete the API key of ``provider``."""
        await self.change_keys({provider: value}, actor)

    async def change_keys(
        self, keys: Mapping[Provider, str | None], actor: Actor = APP_ACTOR
    ) -> None:
        """Store or delete API keys. ``None`` deletes the key."""
        async with self._lock:
            await self._change_keys(keys, actor)

    async def _change_keys(
        self, keys: Mapping[Provider, str | None], actor: Actor
    ) -> None:
        flags = self._key_flags()
        for provider, value in keys.items():
            flags[provider] = value is not None
        action: HistoryAction = (
            "key_delete" if all(v is None for v in keys.values()) else "key_set"
        )
        names = tuple(_KEY_PREFIX + p for p in keys)
        now = _now()
        await self._write(
            {_KEY_PREFIX + p: v for p, v in keys.items()},
            _Record(actor, action, names, dict(self._values), flags),
            now,
        )
        for provider, value in keys.items():
            if value is None:
                self._keys.pop(provider, None)
                self._key_saved.pop(provider, None)
            else:
                self._keys[provider] = Secret(value)
                self._key_saved[provider] = now
        self._notify(frozenset(names))

    async def reset(
        self,
        names: Sequence[str] | None = None,
        *,
        api_keys: bool = False,
        actor: Actor = APP_ACTOR,
    ) -> frozenset[str]:
        """Return settings to their defaults in one change.

        ``names`` ``None`` means every setting. ``api_keys`` also deletes
        the API keys that the settings hold. Return the changed names.
        """
        async with self._lock:
            return await self._reset(names, api_keys=api_keys, actor=actor)

    async def _reset(
        self, names: Sequence[str] | None, *, api_keys: bool, actor: Actor
    ) -> frozenset[str]:
        chosen = list(setting_names()) if names is None else list(names)
        unknown = set(chosen) - set(setting_names())
        if unknown:
            msg = f"unknown settings: {sorted(unknown)}"
            raise ValueError(msg)
        _check_actor(actor, chosen)
        rows: dict[str, Any] = {n: None for n in chosen if n in self._values}
        keys = list(self._keys) if api_keys else []
        rows.update({_KEY_PREFIX + p: None for p in keys})
        if not rows:
            return frozenset()
        after = {n: v for n, v in self._values.items() if n not in rows}
        flags = self._key_flags()
        for provider in keys:
            flags[provider] = False
        await self._write(rows, _Record(actor, "reset", tuple(rows), after, flags))
        self._values = after
        for provider in keys:
            self._keys.pop(provider, None)
            self._key_saved.pop(provider, None)
        changed = frozenset(rows)
        self._notify(changed)
        return changed

    async def restore(
        self,
        entry_id: int,
        *,
        to: Literal["before", "after"],
        actor: Actor,
        base_id: int | None = None,
    ) -> frozenset[str]:
        """Return the settings to the state before or after a history entry.

        API keys never change. Return the changed names. Raise ``KeyError``
        when the entry does not exist. With ``base_id``, the newest history
        entry must still be that one, else ``SettingsHistoryMovedError``: the
        check runs under the same lock as the write.
        """
        entry = await self.history_entry(entry_id)
        if entry is None:
            raise KeyError(entry_id)
        found = entry.before if to == "before" else entry.after
        target = {n: readable(n, v) for n, v in found.items() if v is not None}
        async with self._lock:
            if base_id is not None:
                newest = (await self.history(limit=1))[0].id
                if newest != base_id:
                    raise SettingsHistoryMovedError(newest)
            changes = {
                name: target.get(name)
                for name in setting_names()
                if target.get(name) != self._values.get(name)
            }
            if not changes:
                return frozenset()
            await self._update(changes, actor, "restore", entry_id)
        return frozenset(changes)

    # History

    async def history(
        self, limit: int = 50, before: int | None = None
    ) -> list[HistoryEntry]:
        """The newest history entries first. ``before`` pages by entry ID."""
        sql = _HISTORY_SELECT
        params: list[Any] = []
        if before is not None:
            sql += " WHERE id < ?"
            params.append(before)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = await self._db.run(lambda c: c.execute(sql, params).fetchall())
        return [_entry(r) for r in rows]

    async def history_entry(self, entry_id: int) -> HistoryEntry | None:
        """One history entry, or ``None``."""
        row = await self._db.run(
            lambda c: c.execute(
                _HISTORY_SELECT + " WHERE id = ?",
                (entry_id,),
            ).fetchone()
        )
        return _entry(row) if row is not None else None

    def _key_flags(self) -> dict[str, bool]:
        return {p: p in self._keys for p in PROVIDERS}

    async def _write(
        self, rows: Mapping[str, Any], record: _Record, now: str | None = None
    ) -> int:
        """Write the rows and the history row. Return the history row ID.

        ``now`` is the time of the change. Default: the current time."""
        now = now or _now()
        before = self.stored_values()
        keys_before = self._key_flags()
        after = {name: record.after.get(name) for name in setting_names()}

        def run(conn: sqlite3.Connection) -> int:
            with transaction(conn):
                for name, value in rows.items():
                    if value is None:
                        conn.execute("DELETE FROM app_settings WHERE key = ?", (name,))
                    else:
                        conn.execute(
                            "INSERT INTO app_settings (key, value, updated_at) "
                            "VALUES (?, ?, ?) ON CONFLICT (key) DO UPDATE SET "
                            "value = excluded.value, updated_at = excluded.updated_at",
                            (name, json.dumps(value), now),
                        )
                cur = conn.execute(
                    "INSERT INTO app_settings_history (changed_at, actor_kind, "
                    "actor_id, action, names, before, after, keys_before, "
                    "keys_after, restored_from) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        now,
                        record.actor.kind,
                        record.actor.id,
                        record.action,
                        json.dumps(list(record.names)),
                        json.dumps(before),
                        json.dumps(after),
                        json.dumps(keys_before),
                        json.dumps(record.keys_after),
                        record.restored_from,
                    ),
                )
            return int(cur.lastrowid or 0)

        return await self._db.run(run)

    def _notify(self, names: frozenset[str]) -> None:
        for listener in list(self._listeners):
            try:
                listener(names)
            except Exception:
                _LOG.exception("settings listener failed")
