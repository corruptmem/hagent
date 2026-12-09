"""The record of the AG-UI runs of machine agents (design-machine section
13, record "AG-UI run").

The surface records every event of each run, in both directions: the
``RunAgentInput`` that the app sends (``machine_runs.input``) and each
event that the agent sends (``machine_run_events``). It does not trust a
record of the agent. The chat and Inspect read the record.

``fold`` turns the events of one run into the items that the chat shows:
text messages, tool calls, activities (MCP Apps views), steps, state and
errors. The trace of Inspect shows the raw events.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from hagent_app import json_text
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# A run writes its events at most this often, or at this count.
FLUSH_SECONDS = 0.3
FLUSH_EVENTS = 64
# A running run sends its "updated" change event at most this often. Each
# event makes each open chat read again.
PUBLISH_SECONDS = 1.0
# The most text of one item in the chat; the trace keeps the full events.
MAX_ITEM_TEXT = 64 * 1024
# The most events of one run in a trace.
MAX_TRACE_EVENTS = 5000
# The source of a run that the agent starts itself.
AGENT_SOURCE = "agent"

type Publish = Callable[[str, str], None]


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class RunRecord:
    """The record of one run while it runs. ``add`` buffers the events;
    ``flush`` writes them."""

    runs: Runs
    run_id: str
    agent_id: str
    seq: int = 0
    bytes: int = 0
    _buffer: list[tuple[int, str, str, str]] = field(default_factory=list)
    _flushed: float = field(default_factory=time.monotonic)
    _published: float = 0.0
    _pending: asyncio.TimerHandle | None = None

    async def add(self, event: Mapping[str, Any]) -> None:
        text = json_text.dumps(event, ensure_ascii=False)
        self.bytes += len(text)
        self._buffer.append((self.seq, _now(), str(event.get("type")), text))
        self.seq += 1
        if (
            len(self._buffer) >= FLUSH_EVENTS
            or time.monotonic() - self._flushed >= FLUSH_SECONDS
        ):
            await self.flush()

    async def flush(self) -> None:
        self._flushed = time.monotonic()
        if not self._buffer:
            return
        rows, self._buffer = self._buffer, []
        run_id, count, size = self.run_id, self.seq, self.bytes

        def work(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                conn.executemany(
                    "INSERT INTO machine_run_events (run_id, seq, at, type, event)"
                    " VALUES (?, ?, ?, ?, ?)",
                    [(run_id, *r) for r in rows],
                )
                conn.execute(
                    "UPDATE machine_runs SET event_count = ?, bytes = ? WHERE id = ?",
                    (count, size, run_id),
                )

        await self.runs.db.run(work)
        self._publish_updated()

    def _publish_updated(self) -> None:
        """Send "updated" at most once each ``PUBLISH_SECONDS``. A flush in
        that time gets one later send, so the chat sees its rows."""
        if self._pending is not None:
            return
        wait = self._published + PUBLISH_SECONDS - time.monotonic()
        if wait <= 0:
            self._send_updated()
        else:
            loop = asyncio.get_running_loop()
            self._pending = loop.call_later(wait, self._send_updated)

    def _send_updated(self) -> None:
        self._pending = None
        self._published = time.monotonic()
        self.runs.publish(self.agent_id, "updated")

    async def end(
        self, status: str, *, error: str | None = None, result: Any = None
    ) -> None:
        await self.flush()
        # "finished" follows: no late "updated".
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None
        run_id = self.run_id
        text = None if result is None else json_text.dumps(result, ensure_ascii=False)

        def work(conn: sqlite3.Connection) -> None:
            # The chat items, folded once: a read of an ended run takes them
            # and does not read the events.
            items = json_text.dumps(
                fold(_events(conn, run_id, MAX_TRACE_EVENTS)), ensure_ascii=False
            )
            conn.execute(
                "UPDATE machine_runs SET status = ?, finished_at = ?, error = ?,"
                " result = ?, items = ? WHERE id = ?",
                (status, _now(), error, text, items, run_id),
            )

        await self.runs.db.run(work)
        self.runs.publish(self.agent_id, "finished")


class Runs:
    """The run record of the machine harness. ``publish`` sends the change
    event of an agent (``invocations``), so the chat reads again."""

    def __init__(self, db: Database, publish: Publish | None = None) -> None:
        self.db = db
        self._publish = publish

    def publish(self, agent_id: str, action: str) -> None:
        if self._publish is None:
            return
        try:
            self._publish(agent_id, action)
        except Exception:
            _LOG.warning("no change event for agent %s", agent_id, exc_info=True)

    async def start(  # noqa: PLR0913
        self,
        *,
        run_id: str,
        agent_id: str,
        thread: str,
        source: str,
        invocation_id: str | None,
        sent: Mapping[str, Any] | None,
    ) -> RunRecord:
        """Record the start of a run. ``sent`` is the ``RunAgentInput`` of a
        run that the app starts."""
        text = None if sent is None else json_text.dumps(sent, ensure_ascii=False)
        await self.db.run(
            lambda c: c.execute(
                "INSERT INTO machine_runs (id, agent_id, thread_id, invocation_id,"
                " source, status, started_at, input) VALUES (?, ?, ?, ?, ?,"
                " 'running', ?, ?)",
                (run_id, agent_id, thread, invocation_id, source, _now(), text),
            )
        )
        self.publish(agent_id, "started")
        return RunRecord(self, run_id, agent_id)

    async def end_stale(self) -> int:
        """End each run that a stopped app left in ``running``. Run once at
        the start, before any run starts."""
        stop = _now()
        return await self.db.run(
            lambda c: (
                c.execute(
                    "UPDATE machine_runs SET status = 'error', finished_at = ?,"
                    " error = 'the app stopped during the run'"
                    " WHERE status = 'running'",
                    (stop,),
                ).rowcount
            )
        )

    async def agent_load(self, agent_id: str, since: str) -> tuple[int, int]:
        """The count and the bytes of the runs that the agent started
        itself since ``since``."""
        row = await self.db.run(
            lambda c: c.execute(
                "SELECT COUNT(*), COALESCE(SUM(bytes), 0) FROM machine_runs"
                " WHERE agent_id = ? AND started_at >= ? AND source = ?",
                (agent_id, since, AGENT_SOURCE),
            ).fetchone()
        )
        return int(row[0]), int(row[1])

    async def exists(self, run_id: str) -> bool:
        row = await self.db.run(
            lambda c: c.execute(
                "SELECT 1 FROM machine_runs WHERE id = ?", (run_id,)
            ).fetchone()
        )
        return row is not None


# ------------------------------------------------------------------ reads


def _events(conn: sqlite3.Connection, run_id: str, limit: int) -> list[dict[str, Any]]:
    return [
        json.loads(r[0])
        for r in conn.execute(
            "SELECT event FROM machine_run_events WHERE run_id = ? ORDER BY seq"
            " LIMIT ?",
            (run_id, limit),
        )
    ]


def _run(conn: sqlite3.Connection, row: sqlite3.Row, *, raw: bool) -> dict[str, Any]:
    stored = row["items"] if row["status"] != "running" else None
    events = _events(conn, row["id"], MAX_TRACE_EVENTS) if raw or stored is None else []
    data: dict[str, Any] = {
        "run_id": row["id"],
        "thread_id": row["thread_id"],
        "invocation_id": row["invocation_id"],
        "source": row["source"],
        "status": row["status"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
        "error": row["error"],
        "event_count": row["event_count"],
        "bytes": row["bytes"],
        "items": fold(events) if stored is None else json.loads(stored),
    }
    if raw:
        data["input"] = None if row["input"] is None else json.loads(row["input"])
        data["result"] = None if row["result"] is None else json.loads(row["result"])
        data["events"] = events
    return data


def runs_of_invocations(
    conn: sqlite3.Connection, invocation_ids: Iterable[str], *, raw: bool = False
) -> dict[str, list[dict[str, Any]]]:
    """The runs of each invocation, oldest first."""
    ids = list(invocation_ids)
    found: dict[str, list[dict[str, Any]]] = {}
    if not ids:
        return found
    rows = conn.execute(
        "SELECT * FROM machine_runs WHERE invocation_id IN"
        " (SELECT value FROM json_each(?)) ORDER BY started_at, rowid",
        (json.dumps(ids),),
    ).fetchall()
    for row in rows:
        found.setdefault(row["invocation_id"], []).append(_run(conn, row, raw=raw))
    return found


def agent_runs(
    conn: sqlite3.Connection,
    agent_id: str,
    oldest: str | None,
    newest: str | None,
) -> list[dict[str, Any]]:
    """The runs that the agent started itself with ``oldest <= start <
    newest``. ``None`` leaves that end open."""
    where = ["agent_id = ?", "invocation_id IS NULL"]
    args: list[Any] = [agent_id]
    if oldest is not None:
        where.append("started_at >= ?")
        args.append(oldest)
    if newest is not None:
        where.append("started_at < ?")
        args.append(newest)
    rows = conn.execute(
        f"SELECT * FROM machine_runs WHERE {' AND '.join(where)}"  # noqa: S608 - fixed clauses
        " ORDER BY started_at DESC LIMIT 200",
        args,
    ).fetchall()
    return [_run(conn, r, raw=False) for r in rows]


def run_trace(conn: sqlite3.Connection, run_id: str) -> dict[str, Any] | None:
    """One run with its input, its result and its raw events."""
    row = conn.execute("SELECT * FROM machine_runs WHERE id = ?", (run_id,)).fetchone()
    return None if row is None else _run(conn, row, raw=True)


# ------------------------------------------------------------------- fold


def _clip(text: str) -> str:
    return text if len(text) <= MAX_ITEM_TEXT else text[:MAX_ITEM_TEXT] + "…"


def fold(events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:  # noqa: PLR0912, PLR0915
    """The items that the chat shows for the events of one run, in their
    order. Each item has ``kind``: ``text``, ``reasoning``, ``tool``,
    ``activity``, ``step``, ``state``, ``custom``, ``error`` or
    ``interrupt``."""
    items: list[dict[str, Any]] = []
    texts: dict[str, dict[str, Any]] = {}
    tools: dict[str, dict[str, Any]] = {}
    activities: dict[str, dict[str, Any]] = {}
    last_text: str | None = None
    for event in events:
        kind = event.get("type")
        if kind in {"TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CHUNK"}:
            ident = event.get("messageId") or last_text
            if ident is None:
                continue
            ident = str(ident)
            item = texts.get(ident)
            if item is None:
                item = {
                    "kind": "text",
                    "message_id": ident,
                    "role": event.get("role") or "assistant",
                    "text": "",
                }
                texts[ident] = item
                items.append(item)
            if kind != "TEXT_MESSAGE_START":
                item["text"] = _clip(item["text"] + str(event.get("delta") or ""))
            last_text = ident
        elif kind in {"REASONING_MESSAGE_CONTENT", "REASONING_MESSAGE_CHUNK"}:
            ident = "r-" + str(event.get("messageId") or "")
            item = texts.get(ident)
            if item is None:
                item = {"kind": "reasoning", "message_id": ident, "text": ""}
                texts[ident] = item
                items.append(item)
            item["text"] = _clip(item["text"] + str(event.get("delta") or ""))
        elif kind in {"TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_CHUNK"}:
            ident = str(event.get("toolCallId") or "")
            item = tools.get(ident)
            if item is None:
                item = {
                    "kind": "tool",
                    "tool_call_id": ident,
                    "name": event.get("toolCallName") or "tool",
                    "args": "",
                    "result": None,
                    "done": False,
                }
                tools[ident] = item
                items.append(item)
            if kind != "TOOL_CALL_START":
                item["args"] = _clip(str(item["args"]) + str(event.get("delta") or ""))
            if event.get("toolCallName"):
                item["name"] = event["toolCallName"]
        elif kind == "TOOL_CALL_END":
            found = tools.get(str(event.get("toolCallId") or ""))
            if found is not None:
                found["done"] = True
        elif kind == "TOOL_CALL_RESULT":
            found = tools.get(str(event.get("toolCallId") or ""))
            content = event.get("content")
            shown = content if isinstance(content, str) else json.dumps(content)
            if found is None:
                found = {
                    "kind": "tool",
                    "tool_call_id": event.get("toolCallId"),
                    "name": "tool",
                    "args": "",
                    "result": None,
                    "done": True,
                }
                items.append(found)
            found["result"] = _clip(shown)
            found["done"] = True
        elif kind == "ACTIVITY_SNAPSHOT":
            ident = str(event.get("messageId") or "")
            item = activities.get(ident)
            content = event.get("content")
            if item is None or event.get("replace") is False:
                item = {
                    "kind": "activity",
                    "message_id": ident,
                    "activity_type": event.get("activityType"),
                    "content": content,
                }
                activities[ident] = item
                items.append(item)
            else:
                item["content"] = content
        elif kind in {"STEP_STARTED", "STEP_FINISHED"}:
            items.append(
                {
                    "kind": "step",
                    "name": event.get("stepName"),
                    "status": "started" if kind == "STEP_STARTED" else "finished",
                }
            )
        elif kind == "STATE_SNAPSHOT":
            items.append({"kind": "state", "snapshot": event.get("snapshot")})
        elif kind == "CUSTOM":
            items.append(
                {
                    "kind": "custom",
                    "name": event.get("name"),
                    "value": event.get("value"),
                }
            )
        elif kind == "RUN_ERROR":
            items.append(
                {
                    "kind": "error",
                    "message": event.get("message"),
                    "code": event.get("code"),
                }
            )
        elif kind == "RUN_FINISHED":
            outcome = event.get("outcome")
            if isinstance(outcome, Mapping) and outcome.get("type") == "interrupt":
                items.extend(
                    {"kind": "interrupt", **i}
                    for i in outcome.get("interrupts") or []
                    if isinstance(i, Mapping)
                )
    return items
