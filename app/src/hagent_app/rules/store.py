"""The rule store: rules, immutable versions and statistics per version.

``RuleStore`` has three roles:

- It implements ``AgentStateStore`` for the kind ``rule``, so that the
  ``self`` tools can create, change, turn on and off and delete rules.
- It implements ``rule_owner`` and ``rule_stats`` for ``TurnHistory``, so
  that ``memory.rule_stats`` reads the statistics (design section 10.4).
- It gives the rule stage the active rules of an agent, and records the
  outcome of each rule run.

Every SQL statement that reads or changes a rule for an agent filters by
the agent ID, also after the owner check of the tool.

Versions (design section 10.6):

- ``create`` writes version 1. ``update`` writes the next version. A new
  version starts in the state ``draft`` and becomes the current version.
- ``set_enabled`` sets ``active`` or ``off``. ``set_state`` also sets
  ``shadow`` (design 10.9). Neither adds a version.
- ``rollback`` makes an older version the current version. Its statistics
  continue. The state does not change.

Each rule is a rule handler of the agent's pipeline (ADR 2026-11-22). Each
write records a new pipeline version in the same transaction
(``pipeline/store.py``), with a reason and the author from
``pipeline/author.py``.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from hagent_app.agents.pipeline import PipelineSettings
from hagent_app.pipeline import store as pipeline
from hagent_app.pipeline.author import change_author
from hagent_app.providers.prices import from_pusd
from hagent_app.storage import Database, transaction
from hagent_app.tools.base import ToolUnavailableError
from hagent_app.tools.stores import Guard, StateKind, StoreError

_COUNTERS = ("matched", "answered", "declined", "cache_hits", "errors")

type RuleState = Literal["active", "shadow", "off"]
RULE_STATES: tuple[RuleState, ...] = ("active", "shadow", "off")
# The most rules in the state shadow for one agent (design 10.9).
MAX_SHADOW_RULES = 10


def _spec_text(spec: Mapping[str, Any]) -> str:
    """The JSON text of a rule spec. A spec with ``NaN``, ``Infinity`` or
    ``-Infinity`` fails with ``invalid_spec``: JSON has no such numbers
    (task-67)."""
    try:
        return json.dumps(dict(spec), sort_keys=True, allow_nan=False)
    except ValueError:
        msg = "the spec holds a number that is not finite (NaN or Infinity)"
        raise StoreError("invalid_spec", msg) from None


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True, slots=True)
class ActiveRule:
    """One active rule, as the rule stage reads it."""

    id: str
    version: int
    position: int
    spec: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class ActiveSet:
    """The active rules and the pipeline version that holds them."""

    rules: list[ActiveRule]
    pipeline_version: int
    settings: PipelineSettings


@dataclass(frozen=True, slots=True)
class RuleRun:
    """The outcome of one rule run, for the statistics."""

    matched: bool = False
    answered: bool = False
    declined: bool = False
    cache_hit: bool = False
    error: str | None = None
    decline_reason: str | None = None
    cost_pusd: int = 0


class RuleStore:
    """Rules in SQLite. ``bind`` it to the database before use."""

    def __init__(self) -> None:
        self._db: Database | None = None
        # Backtest and trial figures for each version (task-14 sets it).
        self.version_extras: (
            Callable[[sqlite3.Connection, str], Mapping[int, Mapping[str, Any]]] | None
        ) = None

    def bind(self, db: Database | None) -> None:
        """Set or clear the database."""
        self._db = db

    def _database(self) -> Database:
        if self._db is None:
            msg = "rules are not available yet"
            raise ToolUnavailableError(msg)
        return self._db

    # ------------------------------------------------------------ the tools

    async def owner(self, kind: StateKind, item_id: str) -> str | None:
        """The agent that owns a rule that is not deleted, or ``None``."""
        if kind != "rule":
            return None

        def run(conn: sqlite3.Connection) -> str | None:
            row = conn.execute(
                "SELECT agent_id FROM rules WHERE id = ? AND deleted_at IS NULL",
                (item_id,),
            ).fetchone()
            return None if row is None else str(row[0])

        return await self._database().run(run)

    async def list_items(self, agent_id: str, kind: StateKind) -> list[dict[str, Any]]:
        """The rules of the agent, in order, with the current spec."""

        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT r.*, v.spec FROM rules r JOIN rule_versions v"
                " ON v.rule_id = r.id AND v.version = r.current_version"
                " WHERE r.agent_id = ? AND r.deleted_at IS NULL"
                " ORDER BY r.position",
                (agent_id,),
            ).fetchall()
            return [_rule_data(r) for r in rows]

        return await self._database().run(run)

    async def create(
        self,
        agent_id: str,
        kind: StateKind,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Create a rule with version 1 in the state ``draft``, at the end.

        ``guard`` runs in the write transaction, as in each write below.
        """
        rule_id = uuid.uuid4().hex
        text = _spec_text(spec)
        author = change_author.get()

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                result = _create(conn, agent_id, rule_id, text)
                pipeline.record(
                    conn, agent_id, reason=f"rule {rule_id}: created", author=author
                )
            return result

        return await self._database().run(run)

    async def update(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Add a new version. It becomes current, in the state ``draft``."""
        text = _spec_text(spec)
        author = change_author.get()

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                result = _update(conn, agent_id, item_id, text)
                pipeline.record(
                    conn,
                    agent_id,
                    reason=f"rule {item_id}: new version {result['version']}",
                    author=author,
                )
            return result

        return await self._database().run(run)

    async def set_enabled(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        enabled: bool,
        *,
        guard: Guard | None = None,
    ) -> None:
        """Set the state ``active`` or ``off``."""
        author = change_author.get()
        state = "active" if enabled else "off"

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                _own(conn, agent_id, item_id)
                conn.execute(
                    "UPDATE rules SET state = ?, updated_at = ?"
                    " WHERE id = ? AND agent_id = ?",
                    (state, _now(), item_id, agent_id),
                )
                pipeline.record(
                    conn, agent_id, reason=f"rule {item_id}: {state}", author=author
                )

        await self._database().run(run)

    async def set_state(
        self,
        agent_id: str,
        rule_id: str,
        state: RuleState,
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Set the state ``active``, ``shadow`` or ``off`` (design 10.9)."""
        if state not in RULE_STATES:
            raise StoreError("invalid_state", "state is active, shadow or off")
        author = change_author.get()

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                result = _set_state(conn, agent_id, rule_id, state)
                pipeline.record(
                    conn,
                    agent_id,
                    reason=f"rule {rule_id}: {result['previous_state']} -> {state}",
                    author=author,
                )
            return result

        return await self._database().run(run)

    async def delete(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        *,
        guard: Guard | None = None,
    ) -> None:
        """Delete a rule. Its versions and statistics stay for history."""
        author = change_author.get()

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                _delete(conn, agent_id, item_id)
                pipeline.record(
                    conn, agent_id, reason=f"rule {item_id}: deleted", author=author
                )

        await self._database().run(run)

    async def reorder(self, agent_id: str, rule_ids: Sequence[str]) -> list[str]:
        """Set the order. ``rule_ids`` must name each rule of the agent once."""
        author = change_author.get()

        def run(conn: sqlite3.Connection) -> list[str]:
            with transaction(conn):
                _reorder(conn, agent_id, rule_ids)
                pipeline.record(
                    conn, agent_id, reason="handlers reordered", author=author
                )
            return list(rule_ids)

        return await self._database().run(run)

    async def apply_changes(
        self,
        agent_id: str,
        changes: Sequence[Mapping[str, Any]],
        *,
        reason: str,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Apply several handler changes as one pipeline version.

        Each change is a mapping with ``op``:

        - ``add``: ``spec`` (a checked spec) and an optional ``position``
          (0 is first; default: the end). The new handler is a draft.
        - ``edit``: ``handler_id`` and ``spec``: a new version, a draft.
        - ``set_state``: ``handler_id`` and ``state`` (active, shadow, off).
        - ``remove``: ``handler_id``. Its versions and statistics stay.
        - ``reorder``: ``handler_ids``, each handler exactly once.

        All changes run in one transaction: if one fails, none applies.
        The pipeline version holds ``reason`` and the author of
        ``change_author``. Return the version, ``changed`` and one
        result for each change.
        """
        author = change_author.get()
        prepared = [
            {
                **dict(c),
                "_id": uuid.uuid4().hex,
                "_text": _spec_text(c["spec"]),
            }
            if c.get("op") == "add"
            else {**dict(c), "_text": _spec_text(c["spec"])}
            if c.get("op") == "edit"
            else dict(c)
            for c in changes
        ]

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            with transaction(conn):
                if guard is not None:
                    guard(conn)
                results = [_apply(conn, agent_id, change) for change in prepared]
                number = pipeline.record(
                    conn,
                    agent_id,
                    reason=reason,
                    author=author,
                    changes=len(prepared),
                )
                current, _config = pipeline.current(conn, agent_id)
            return {
                "version": current,
                "changed": number is not None,
                "results": results,
            }

        return await self._database().run(run)

    async def rollback(
        self, agent_id: str, rule_id: str, version: int
    ) -> dict[str, Any]:
        """Make an older version the current version."""
        author = change_author.get()

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            with transaction(conn):
                row = _own(conn, agent_id, rule_id)
                found = conn.execute(
                    "SELECT 1 FROM rule_versions WHERE rule_id = ? AND version = ?",
                    (rule_id, version),
                ).fetchone()
                if found is None:
                    raise StoreError("unknown_version", f"no version {version}")
                conn.execute(
                    "UPDATE rules SET current_version = ?, updated_at = ?"
                    " WHERE id = ? AND agent_id = ?",
                    (version, _now(), rule_id, agent_id),
                )
                pipeline.record(
                    conn,
                    agent_id,
                    reason=f"rule {rule_id}: rolled back to version {version}",
                    author=author,
                )
            return {"id": rule_id, "version": version, "state": row["state"]}

        return await self._database().run(run)

    async def get_spec(
        self, agent_id: str, rule_id: str, version: int
    ) -> Mapping[str, Any] | None:
        """The spec of one version of one of the agent's rules."""

        def run(conn: sqlite3.Connection) -> Mapping[str, Any] | None:
            row = conn.execute(
                "SELECT v.spec FROM rule_versions v JOIN rules r ON r.id = v.rule_id"
                " WHERE r.agent_id = ? AND v.rule_id = ? AND v.version = ?",
                (agent_id, rule_id, version),
            ).fetchone()
            return None if row is None else dict(json.loads(row[0]))

        return await self._database().run(run)

    # ------------------------------------------------------------- history

    async def rule_owner(self, rule_id: str) -> str | None:
        """The agent that owns the rule, also after a delete."""

        def run(conn: sqlite3.Connection) -> str | None:
            row = conn.execute(
                "SELECT agent_id FROM rules WHERE id = ?", (rule_id,)
            ).fetchone()
            return None if row is None else str(row[0])

        return await self._database().run(run)

    async def rule_stats(self, agent_id: str, rule_id: str) -> dict[str, Any]:
        """The rule, its versions and the statistics of each version."""
        extra = self.version_extras

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            rule = conn.execute(
                "SELECT * FROM rules WHERE id = ? AND agent_id = ?",
                (rule_id, agent_id),
            ).fetchone()
            if rule is None:
                return {}
            versions = conn.execute(
                "SELECT v.version, v.created_at, s.* FROM rule_versions v"
                " LEFT JOIN rule_stats s"
                " ON s.rule_id = v.rule_id AND s.version = v.version"
                " WHERE v.rule_id = ? ORDER BY v.version",
                (rule_id,),
            ).fetchall()
            extras = {} if extra is None else extra(conn, rule_id)
            return {
                "rule_id": rule_id,
                "state": rule["state"],
                "current_version": rule["current_version"],
                "latest_version": rule["latest_version"],
                "deleted": rule["deleted_at"] is not None,
                "versions": [
                    {**_stats_data(v), **extras.get(v["version"], {})} for v in versions
                ],
            }

        return await self._database().run(run)

    # ---------------------------------------------------------- rule stage

    async def active_set(self, agent_id: str) -> ActiveSet:
        """The active rules, the pipeline version and its settings, read at
        once: the rule stage uses one consistent pipeline (task-51.1)."""

        def run(conn: sqlite3.Connection) -> ActiveSet:
            rows = conn.execute(
                "SELECT r.id, r.current_version, r.position, v.spec FROM rules r"
                " JOIN rule_versions v"
                " ON v.rule_id = r.id AND v.version = r.current_version"
                " WHERE r.agent_id = ? AND r.deleted_at IS NULL"
                " AND r.state = 'active' ORDER BY r.position",
                (agent_id,),
            ).fetchall()
            version, config = pipeline.current(conn, agent_id)
            return ActiveSet(
                [
                    ActiveRule(r[0], int(r[1]), int(r[2]), json.loads(r[3]))
                    for r in rows
                ],
                version,
                config.settings,
            )

        return await self._database().run(run)

    async def active_rules(self, agent_id: str) -> list[ActiveRule]:
        """The active rules of the agent, in order, with the current spec."""
        return await self._rules_in(agent_id, "active")

    async def shadow_rules(self, agent_id: str) -> list[ActiveRule]:
        """The shadow rules of the agent, in order (design 10.9).

        The rule stage never reads them: they never answer.
        """
        return await self._rules_in(agent_id, "shadow")

    async def _rules_in(self, agent_id: str, state: str) -> list[ActiveRule]:
        def run(conn: sqlite3.Connection) -> list[ActiveRule]:
            rows = conn.execute(
                "SELECT r.id, r.current_version, r.position, v.spec FROM rules r"
                " JOIN rule_versions v"
                " ON v.rule_id = r.id AND v.version = r.current_version"
                " WHERE r.agent_id = ? AND r.deleted_at IS NULL"
                " AND r.state = ? ORDER BY r.position",
                (agent_id, state),
            ).fetchall()
            return [
                ActiveRule(r[0], int(r[1]), int(r[2]), json.loads(r[3])) for r in rows
            ]

        return await self._database().run(run)

    async def coverage(self, agent_id: str, days: int) -> dict[str, Any]:
        """The share of the agent's invocations that rules answered.

        The count includes the invocations of the last ``days`` days that
        ran (``path`` is set), that are not dry runs, and whose source a
        rule can answer (not the wake-up, Assist, chat, test or fork). ``by_source``
        splits the count by source, so that the scheduled invocations
        (source ``schedule``) show on their own. ``rules`` lists each rule
        that answered or declined an invocation in the period.
        """
        since = (datetime.now(UTC) - timedelta(days=days)).isoformat()
        # Imported here: the router imports the rules package.
        from hagent_app.router.models import NO_RULE_SOURCES  # noqa: PLC0415

        skip = json.dumps(sorted(NO_RULE_SOURCES))

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            where = (
                " FROM invocations WHERE agent_id = ? AND dry_run = 0"
                " AND created_at >= ? AND path IS NOT NULL"
                " AND source NOT IN (SELECT value FROM json_each(?))"
            )
            args = (agent_id, since, skip)
            by_source = conn.execute(
                "SELECT source, COUNT(*), SUM(path = 'rule')"
                + where
                + " GROUP BY source ORDER BY source",
                args,
            ).fetchall()
            per_rule = conn.execute(
                "SELECT rule_id, SUM(path = 'rule'), SUM(path != 'rule')"
                + where
                + " AND rule_id IS NOT NULL GROUP BY rule_id ORDER BY rule_id",
                args,
            ).fetchall()
            total = sum(int(r[1]) for r in by_source)
            answered = sum(int(r[2] or 0) for r in by_source)
            return {
                "days": days,
                "since": since,
                "invocations": total,
                "answered_by_rules": answered,
                "share": None if total == 0 else answered / total,
                "by_source": [
                    {
                        "source": r[0],
                        "invocations": int(r[1]),
                        "answered_by_rules": int(r[2] or 0),
                        "share": int(r[2] or 0) / int(r[1]),
                    }
                    for r in by_source
                ],
                "rules": [
                    {
                        "rule_id": r[0],
                        "answered": int(r[1] or 0),
                        "not_answered": int(r[2] or 0),
                        "share": None if total == 0 else int(r[1] or 0) / total,
                    }
                    for r in per_rule
                ],
            }

        return await self._database().run(run)

    async def record(self, rule_id: str, version: int, run_: RuleRun) -> None:
        """Add the outcome of one rule run to the statistics of the version."""
        values = (
            int(run_.matched),
            int(run_.answered),
            int(run_.declined),
            int(run_.cache_hit),
            int(run_.error is not None),
        )

        def run(conn: sqlite3.Connection) -> None:
            now = _now()
            with transaction(conn):
                conn.execute(
                    "INSERT OR IGNORE INTO rule_stats (rule_id, version) VALUES (?, ?)",
                    (rule_id, version),
                )
                sets = ", ".join(f"{c} = {c} + ?" for c in _COUNTERS)
                conn.execute(
                    f"UPDATE rule_stats SET {sets}, cost_pusd = cost_pusd + ?,"  # noqa: S608 - fixed names
                    " last_used_at = ? WHERE rule_id = ? AND version = ?",
                    (*values, run_.cost_pusd, now, rule_id, version),
                )
                if run_.error is not None:
                    conn.execute(
                        "UPDATE rule_stats SET last_error = ?, last_error_at = ?"
                        " WHERE rule_id = ? AND version = ?",
                        (run_.error[:2000], now, rule_id, version),
                    )
                if run_.decline_reason is not None:
                    conn.execute(
                        "UPDATE rule_stats SET last_decline = ?, last_decline_at = ?"
                        " WHERE rule_id = ? AND version = ?",
                        (run_.decline_reason[:2000], now, rule_id, version),
                    )

        await self._database().run(run)


class AgentStateStores:
    """The ``AgentStateStore`` of the tools: one store for each kind.

    Task-13 supplies the rule store. Task-15 adds schedules and
    subscriptions. A kind without a store is unavailable.
    """

    def __init__(self, stores: Mapping[StateKind, Any] | None = None) -> None:
        self.stores: dict[StateKind, Any] = dict(stores or {})
        # The backtests of the self.backtest_rule tool (task-14 sets it).
        self.backtests: Any = None

    def _store(self, kind: StateKind) -> Any:
        store = self.stores.get(kind)
        if store is None:
            msg = f"{kind}s are not available yet"
            raise ToolUnavailableError(msg)
        return store

    async def owner(self, kind: StateKind, item_id: str) -> str | None:
        """The owner of the item, or ``None`` (also for a kind with no store)."""
        store = self.stores.get(kind)
        return None if store is None else await store.owner(kind, item_id)

    async def list_items(self, agent_id: str, kind: StateKind) -> list[dict[str, Any]]:
        """The items of one kind that the agent owns."""
        result: list[dict[str, Any]] = await self._store(kind).list_items(
            agent_id, kind
        )
        return result

    async def create(
        self,
        agent_id: str,
        kind: StateKind,
        spec: Mapping[str, Any],
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Create an item."""
        result: dict[str, Any] = await self._store(kind).create(
            agent_id, kind, spec, guard=guard
        )
        return result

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
        result: dict[str, Any] = await self._store(kind).update(
            agent_id, kind, item_id, spec, guard=guard
        )
        return result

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
        await self._store(kind).set_enabled(
            agent_id, kind, item_id, enabled, guard=guard
        )

    async def delete(
        self,
        agent_id: str,
        kind: StateKind,
        item_id: str,
        *,
        guard: Guard | None = None,
    ) -> None:
        """Delete an item."""
        await self._store(kind).delete(agent_id, kind, item_id, guard=guard)

    async def reorder_rules(self, agent_id: str, rule_ids: Sequence[str]) -> list[str]:
        """Set the order of the agent's rules."""
        result: list[str] = await self._store("rule").reorder(agent_id, rule_ids)
        return result

    async def apply_changes(
        self, agent_id: str, changes: Sequence[Mapping[str, Any]], *, reason: str
    ) -> dict[str, Any]:
        """Apply several handler changes as one pipeline version.

        It sends the ``rules`` change event ``updated`` for each handler that
        a change names, as ``set_rule_state`` does.
        """
        result: dict[str, Any] = await self._store("rule").apply_changes(
            agent_id, changes, reason=reason
        )
        publish = getattr(self.backtests, "publish", None)
        if publish is not None:
            for item in result.get("results", []):
                if "id" in item:
                    publish(
                        "updated",
                        item["id"],
                        {"agent_id": agent_id, "version": item.get("version")},
                    )
        return result

    async def rollback_rule(
        self, agent_id: str, rule_id: str, version: int
    ) -> dict[str, Any]:
        """Make an older version of the rule the current version."""
        result: dict[str, Any] = await self._store("rule").rollback(
            agent_id, rule_id, version
        )
        return result

    async def backtest_rule(
        self, agent: Any, rule_id: str, options: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Run a backtest of one of the agent's rules (design 10.7)."""
        if self.backtests is None:
            msg = "backtests are not available yet"
            raise ToolUnavailableError(msg)
        result: dict[str, Any] = await self.backtests.backtest_rule(
            agent, rule_id, options
        )
        return result

    async def set_rule_state(
        self,
        agent_id: str,
        rule_id: str,
        state: RuleState,
        *,
        guard: Guard | None = None,
    ) -> dict[str, Any]:
        """Set the state of one of the agent's rules (design 10.9).

        It sends the ``rules`` change event ``updated``, as the rules API
        does (task-42 review L5).
        """
        result: dict[str, Any] = await self._store("rule").set_state(
            agent_id, rule_id, state, guard=guard
        )
        publish = getattr(self.backtests, "publish", None)
        if publish is not None:
            publish(
                "updated",
                rule_id,
                {"agent_id": agent_id, "version": result.get("version")},
            )
        return result

    async def invocation_owner(self, invocation_id: str) -> str | None:
        """The agent of an invocation, or ``None``."""
        if self.backtests is None:
            msg = "template tests are not available yet"
            raise ToolUnavailableError(msg)
        owner: str | None = await self.backtests.invocation_owner(invocation_id)
        return owner

    async def test_template(
        self, agent: Any, options: Mapping[str, Any]
    ) -> dict[str, Any]:
        """Render one rule template for the agent. It writes nothing."""
        if self.backtests is None:
            msg = "template tests are not available yet"
            raise ToolUnavailableError(msg)
        result: dict[str, Any] = await self.backtests.test_template(agent, options)
        return result


def _own(conn: sqlite3.Connection, agent_id: str, rule_id: str) -> sqlite3.Row:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM rules WHERE id = ? AND agent_id = ? AND deleted_at IS NULL",
        (rule_id, agent_id),
    ).fetchone()
    if row is None:
        raise StoreError("not_owner", "the rule does not belong to the agent")
    return row


def _create(
    conn: sqlite3.Connection, agent_id: str, rule_id: str, text: str
) -> dict[str, Any]:
    """Insert a rule with version 1 in the state ``draft``, at the end."""
    now = _now()
    row = conn.execute(
        "SELECT COALESCE(MAX(position), -1) + 1 FROM rules"
        " WHERE agent_id = ? AND deleted_at IS NULL",
        (agent_id,),
    ).fetchone()
    conn.execute(
        "INSERT INTO rules (id, agent_id, position, state,"
        " current_version, latest_version, created_at, updated_at)"
        " VALUES (?, ?, ?, 'draft', 1, 1, ?, ?)",
        (rule_id, agent_id, row[0], now, now),
    )
    _add_version(conn, rule_id, 1, text, now)
    return {"id": rule_id, "version": 1, "state": "draft", "position": row[0]}


def _update(
    conn: sqlite3.Connection, agent_id: str, rule_id: str, text: str
) -> dict[str, Any]:
    """Add a new version. It becomes current, in the state ``draft``."""
    now = _now()
    row = _own(conn, agent_id, rule_id)
    version = int(row["latest_version"]) + 1
    _add_version(conn, rule_id, version, text, now)
    conn.execute(
        "UPDATE rules SET latest_version = ?, current_version = ?,"
        " state = 'draft', updated_at = ? WHERE id = ? AND agent_id = ?",
        (version, version, now, rule_id, agent_id),
    )
    return {"id": rule_id, "version": version, "state": "draft"}


def _set_state(
    conn: sqlite3.Connection, agent_id: str, rule_id: str, state: str
) -> dict[str, Any]:
    """Set the state. At most ``MAX_SHADOW_RULES`` rules are in shadow."""
    if state not in RULE_STATES:
        raise StoreError("invalid_state", "state is active, shadow or off")
    row = _own(conn, agent_id, rule_id)
    if state == "shadow" and row["state"] != "shadow":
        count = conn.execute(
            "SELECT COUNT(*) FROM rules WHERE agent_id = ?"
            " AND deleted_at IS NULL AND state = 'shadow'",
            (agent_id,),
        ).fetchone()[0]
        if count >= MAX_SHADOW_RULES:
            raise StoreError(
                "too_many_shadow_rules",
                f"an agent can have at most {MAX_SHADOW_RULES}"
                " shadow rules; set one to off or active first",
            )
    conn.execute(
        "UPDATE rules SET state = ?, updated_at = ? WHERE id = ? AND agent_id = ?",
        (state, _now(), rule_id, agent_id),
    )
    return {
        "id": rule_id,
        "version": row["current_version"],
        "state": state,
        "previous_state": row["state"],
    }


def _delete(conn: sqlite3.Connection, agent_id: str, rule_id: str) -> None:
    """Delete a rule. Its versions and statistics stay for history."""
    _own(conn, agent_id, rule_id)
    conn.execute(
        "UPDATE rules SET deleted_at = ?, state = 'off', updated_at = ?"
        " WHERE id = ? AND agent_id = ?",
        (_now(), _now(), rule_id, agent_id),
    )


def _order(conn: sqlite3.Connection, agent_id: str) -> list[str]:
    return [
        str(r[0])
        for r in conn.execute(
            "SELECT id FROM rules WHERE agent_id = ?"
            " AND deleted_at IS NULL ORDER BY position",
            (agent_id,),
        )
    ]


def _reorder(conn: sqlite3.Connection, agent_id: str, rule_ids: Sequence[str]) -> None:
    """Set the order. ``rule_ids`` must name each rule of the agent once."""
    current = _order(conn, agent_id)
    if len(rule_ids) != len(set(rule_ids)) or set(rule_ids) != set(current):
        raise StoreError("invalid_order", "name each of your rules exactly once")
    now = _now()
    for position, rule_id in enumerate(rule_ids):
        conn.execute(
            "UPDATE rules SET position = ?, updated_at = ?"
            " WHERE id = ? AND agent_id = ?",
            (position, now, rule_id, agent_id),
        )


def insert_handler(
    conn: sqlite3.Connection,
    agent_id: str,
    spec: Mapping[str, Any],
    *,
    state: str,
    first: bool,
) -> str:
    """Insert a handler in a state, first or last. Return its ID.

    The caller supplies the transaction and records the pipeline version.
    The one-off review handover at start (``pipeline/handover.py``) uses
    it. Every other writer goes through ``RuleStore``.
    """
    rule_id = uuid.uuid4().hex
    _create(conn, agent_id, rule_id, _spec_text(spec))
    if state != "draft":
        _set_state(conn, agent_id, rule_id, state)
    if first:
        order = [r for r in _order(conn, agent_id) if r != rule_id]
        _reorder(conn, agent_id, [rule_id, *order])
    return rule_id


def _apply(
    conn: sqlite3.Connection, agent_id: str, change: Mapping[str, Any]
) -> dict[str, Any]:
    """Apply one change of ``RuleStore.apply_changes``."""
    op = change.get("op")
    if op == "add":
        result = _create(conn, agent_id, change["_id"], change["_text"])
        position = change.get("position")
        if position is not None:
            order = [r for r in _order(conn, agent_id) if r != result["id"]]
            order.insert(min(int(position), len(order)), result["id"])
            _reorder(conn, agent_id, order)
            result["position"] = order.index(result["id"])
        return {"op": op, **result}
    if op == "edit":
        text = change["_text"]
        return {"op": op, **_update(conn, agent_id, change["handler_id"], text)}
    if op == "set_state":
        return {
            "op": op,
            **_set_state(conn, agent_id, change["handler_id"], change["state"]),
        }
    if op == "remove":
        _delete(conn, agent_id, change["handler_id"])
        return {"op": op, "id": change["handler_id"], "deleted": True}
    if op == "reorder":
        _reorder(conn, agent_id, change["handler_ids"])
        return {"op": op, "handler_ids": list(change["handler_ids"])}
    raise StoreError("invalid_change", f"unknown change {op!r}")


def _add_version(
    conn: sqlite3.Connection, rule_id: str, version: int, spec: str, now: str
) -> None:
    conn.execute(
        "INSERT INTO rule_versions (rule_id, version, spec, created_at)"
        " VALUES (?, ?, ?, ?)",
        (rule_id, version, spec, now),
    )
    conn.execute(
        "INSERT INTO rule_stats (rule_id, version) VALUES (?, ?)", (rule_id, version)
    )


def handler_stats(conn: sqlite3.Connection, agent_id: str) -> list[dict[str, Any]]:
    """The statistics of the current version of each live handler, in order.

    One query for the pipeline view (task-51.6). A version with no run has
    zero counts. The app redacts the last error and the last decline.
    """
    rows = conn.execute(
        "SELECT r.id AS handler_id, v.version AS version,"
        " v.created_at AS created_at, s.matched AS matched,"
        " s.answered AS answered, s.declined AS declined,"
        " s.cache_hits AS cache_hits, s.errors AS errors,"
        " s.cost_pusd AS cost_pusd, s.last_used_at AS last_used_at,"
        " s.last_error AS last_error, s.last_error_at AS last_error_at,"
        " s.last_decline AS last_decline, s.last_decline_at AS last_decline_at"
        " FROM rules r JOIN rule_versions v"
        " ON v.rule_id = r.id AND v.version = r.current_version"
        " LEFT JOIN rule_stats s"
        " ON s.rule_id = r.id AND s.version = r.current_version"
        " WHERE r.agent_id = ? AND r.deleted_at IS NULL ORDER BY r.position",
        (agent_id,),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        data = _stats_data(row)
        data["last_error"] = _redacted(data["last_error"])
        result.append({"handler_id": row["handler_id"], **data})
    return result


def _rule_data(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "position": row["position"],
        "state": row["state"],
        "current_version": row["current_version"],
        "latest_version": row["latest_version"],
        "updated_at": row["updated_at"],
        "spec": json.loads(row["spec"]),
    }


def _redacted(text: str | None) -> str | None:
    """The text with approval action IDs and tags replaced.

    A decline reason can hold the end of a rule script's stderr.
    """
    if text is None:
        return None
    # Imported here: the scheduler imports the approvals and the tools.
    from hagent_app.scheduler.redact import redact_text  # noqa: PLC0415

    return redact_text(text)


def _stats_data(row: sqlite3.Row) -> dict[str, Any]:
    cost = row["cost_pusd"] or 0
    return {
        "version": row["version"],
        "created_at": row["created_at"],
        **{c: row[c] or 0 for c in _COUNTERS},
        "cost_usd": float(from_pusd(cost)),
        "last_used_at": row["last_used_at"],
        "last_error": row["last_error"],
        "last_error_at": row["last_error_at"],
        "last_decline": _redacted(row["last_decline"]),
        "last_decline_at": row["last_decline_at"],
    }
