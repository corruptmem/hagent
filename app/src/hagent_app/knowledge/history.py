"""The history and conversation index (design section 13.3).

Task-10 writes history. ``HistoryIndex`` implements the ``HistoryIndex``
protocol of ``pipeline/turns/history.py``: the turn history calls ``index_history``
or ``index_conversation`` after each finished turn, and its
``HistoryStore.search`` calls ``search_history``. ``memory.search`` then
finds records with hybrid ranking. The agent ID comes from the tool
executor, and the search sees the records of that agent only.

Terms:

- **History record**: a short text for one turn (source, inputs, data,
  status, result), one tool call (tool, arguments, short result), one epoch
  summary or one update entry (design section 13.1). ``record_type`` is the
  kind: ``turn``, ``tool_call``, ``summary`` or ``update``.
- **Conversation record**: one Assist or chat turn (``record_type``
  ``message``).

Record IDs: the turn ID for a turn, ``<turn ID>#<seq>`` for a tool call,
and ``<kind>:<epoch>:<seq>`` for a summary or an update entry. Each
``memory.search`` hit gives its ``kind`` and its ``turn_id`` or ``epoch``,
so that the agent can open the full record with ``memory.read_turn``.

Embeddings of these texts count towards the budget of the agent.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Mapping
from typing import Any, Literal

from hagent_app.knowledge.index import (
    IndexEntry,
    Scope,
    SearchIndex,
    SearchResult,
    delete_source,
    hit_json,
    replace_source,
)
from hagent_app.knowledge.text import Section, split
from hagent_app.storage import Database, transaction

# The kind of a ``memory.search`` hit for each record type. It matches
# ``turns.history.HIT_KINDS``; the knowledge area must not import turns.
HIT_KINDS = {
    "turn": "turn",
    "message": "turn",
    "tool_call": "tool_call",
    "summary": "summary",
    "update": "update",
}

type RecordCollection = Literal["history", "conversation"]


class HistoryIndex:
    """Indexes and searches the history and conversations of each agent."""

    def __init__(
        self,
        db: Database,
        index: SearchIndex,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self._db = db
        self._index = index
        self._on_change = on_change

    async def add(  # noqa: PLR0913
        self,
        agent_id: str,
        record_id: str,
        text: str,
        *,
        collection: RecordCollection = "history",
        source: str | None = None,
        record_type: str | None = None,
        at: str | None = None,
        source_key: str | None = None,
    ) -> None:
        """Index one record. A second call with the same ID replaces it."""
        entry = IndexEntry(
            collection,
            record_id,
            agent_id=agent_id,
            charge_agent_id=agent_id,
            source=source,
            record_type=record_type,
            at=at,
            source_key=source_key,
        )
        passages = split([Section(None, None, text)])

        def write(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                replace_source(conn, entry, passages)

        await self._db.run(write)
        if self._on_change is not None:
            self._on_change()

    async def remove(
        self, agent_id: str, record_id: str, collection: RecordCollection = "history"
    ) -> None:
        """Delete one record from the index, for example after retention."""
        entry = IndexEntry(collection, record_id, agent_id=agent_id)

        def write(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                delete_source(conn, entry)

        await self._db.run(write)

    # ------------------------------------- the protocol of turns/history.py

    async def index_history(self, agent_id: str, record: Mapping[str, Any]) -> None:
        """Index one finished turn (the ``brief`` form of task-10)."""
        await self._index_turn(agent_id, record, "history", "turn")

    async def index_conversation(
        self, agent_id: str, conversation_id: str, record: Mapping[str, Any]
    ) -> None:
        """Index one turn of an Assist conversation."""
        await self._index_turn(
            agent_id, record, "conversation", "message", conversation_id
        )

    async def index_record(  # noqa: PLR0913
        self,
        agent_id: str,
        record_id: str,
        text: str,
        *,
        kind: str,
        source: str | None = None,
        conversation_id: str | None = None,
        at: str | None = None,
    ) -> None:
        """Index one tool call, epoch summary or update entry."""
        if conversation_id:
            text = f"conversation: {conversation_id}\n{text}"
        await self.add(
            agent_id,
            record_id,
            text,
            source=source,
            record_type=kind,
            at=at,
        )

    async def search_history(
        self,
        agent_id: str,
        query: str,
        filters: Mapping[str, Any],
        limit: int,
        *,
        charge_agent_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Search the history of one agent (``memory.search``), all epochs.

        Each hit gets ``kind`` (turn, tool call, summary or update) and the
        ``turn_id`` (turn, tool call) or the ``epoch`` (summary, update).
        The query embedding counts towards ``charge_agent_id``, or towards
        ``agent_id`` if it is ``None``.
        """
        filters = dict(filters)
        if (kind := filters.pop("kind", None)) is not None:
            filters["record_types"] = [t for t, k in HIT_KINDS.items() if k == kind]
        hits = await self.search(
            agent_id, query, filters, limit, charge_agent_id=charge_agent_id
        )
        for hit in hits:
            hit.update(record_ref(hit.get("record_type"), str(hit["record_id"])))
        return hits

    async def _index_turn(
        self,
        agent_id: str,
        record: Mapping[str, Any],
        collection: RecordCollection,
        record_type: str,
        conversation_id: str | None = None,
    ) -> None:
        await self.add(
            agent_id,
            str(record["turn_id"]),
            turn_text(record, conversation_id),
            collection=collection,
            source=_opt(record.get("source")),
            source_key=_opt(record.get("source_key")),
            record_type=record_type,
            at=_opt(record.get("started_at")),
        )

    async def search_records(
        self,
        agent_id: str,
        query: str,
        filters: Mapping[str, Any],
        limit: int,
        *,
        charge_agent_id: str | None = None,
    ) -> SearchResult:
        """Search the records of one agent, with exact filters."""
        record_types = filters.get("record_types")
        collections: tuple[RecordCollection, ...] = ("history", "conversation")
        if filters.get("collection") in {"history", "conversation"}:
            collections = (filters["collection"],)
        scope = Scope(
            collections,
            agent_id=agent_id,
            source=filters.get("source"),
            record_types=tuple(record_types) if record_types else None,
            since=filters.get("since"),
            until=filters.get("until"),
        )
        charge = agent_id if charge_agent_id is None else charge_agent_id
        # The model of the type of the agent whose history this is: its
        # passages have vectors of that model only (TASK-231.6).
        kind = await self._db.run(lambda c: _kind_of(c, agent_id))
        return await self._index.search(
            scope, query, limit, kind=kind, charge_agent_id=charge
        )

    async def search(
        self,
        agent_id: str,
        query: str,
        filters: Mapping[str, Any],
        limit: int,
        *,
        charge_agent_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """The ``HistoryStore.search`` form: JSON hits."""
        result = await self.search_records(
            agent_id, query, filters, limit, charge_agent_id=charge_agent_id
        )
        hits = []
        for hit in result.hits:
            data = hit_json(hit)
            data["record_id"] = data.pop("source_id")
            data.pop("title", None)
            if result.mode != "hybrid":
                data["search_mode"] = "keyword"
            hits.append(data)
        return hits


def _kind_of(conn: sqlite3.Connection, agent_id: str) -> str:
    row = conn.execute("SELECT kind FROM agents WHERE id = ?", (agent_id,)).fetchone()
    return "" if row is None else str(row[0])


def record_ref(record_type: Any, record_id: str) -> dict[str, Any]:
    """The kind and the turn or epoch of an indexed history record."""
    kind = HIT_KINDS.get(str(record_type), "turn")
    if kind == "tool_call":
        turn_id, _, seq = record_id.partition("#")
        return {"kind": kind, "turn_id": turn_id, "seq": int(seq or 0)}
    if kind in {"summary", "update"}:
        parts = record_id.split(":")
        return {"kind": kind, "epoch": int(parts[1]), "seq": int(parts[2])}
    return {"kind": kind, "turn_id": record_id}


def _opt(value: Any) -> str | None:
    return None if value is None else str(value)


def _short(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def turn_text(record: Mapping[str, Any], conversation_id: str | None = None) -> str:
    """The search text of one turn: source, inputs, data, status and result."""
    lines = [f"source: {record.get('source') or ''}"]
    if conversation_id:
        lines.append(f"conversation: {conversation_id}")
    raw = record.get("input")
    data: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    if data.get("inputs"):
        lines.append("inputs: " + _short(data["inputs"]))
    if data.get("data"):
        lines.append("data: " + _short(data["data"]))
    status = record.get("status")
    if status:
        stop = record.get("stop_reason")
        lines.append(f"status: {status}" + (f" ({stop})" if stop else ""))
    if record.get("result") is not None:
        lines.append("result: " + _short(record["result"]))
    return "\n".join(lines)
