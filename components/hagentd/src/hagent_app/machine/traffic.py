"""The record of what two agents send to each other (TASK-268.1).

**An exchange** is one call with its request and its answer. The record of an
exchange must not delay it, change it or fail it. So a call only puts the bytes
into memory (``Tap``, ``Traffic.put``). One background task makes the record
(``traffic_text.read``) and writes it. When too much waits, or when a step
fails, the exchange has no content, and the log says so.

**The thread** of two agents shows each message once. It uses the split of the
hourly limit of the pair:

- a peer invocation of the router. Its delivery is an inbox item, or
  ``SendMessage`` on the ``a2a`` port;
- a row of ``machine_port_calls`` with ``counted = 1``: a call that the channel
  forwarded.

A call row with ``counted = 0`` belongs to a peer invocation, so it is not a
message of its own.

**A read** (the card, a task, a cancel) has no hourly limit. One row counts all
reads of one path (``machine_call_reads``), and the content is the last one.
The answer to a message often comes with a read of its task, so the thread
shows that read with the message.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final, Literal
from urllib.parse import quote

from hagent_app.machine.traffic_text import (
    CAPTURE,
    MAX_STORED,
    Raw,
    Stored,
    read,
)
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

type Side = Literal["request", "answer"]

# The bytes that can wait for the background task, for all agents.
MAX_WAITING: Final = 32 * 1024 * 1024
# The pause before a write of reads, and the read paths that can wait.
READ_PAUSE: Final = 1.0
MAX_READS_WAITING: Final = 100
# The read paths that the app keeps for a pair.
MAX_READS: Final = 200
# The time that a stop of the app gives to the last records.
FLUSH_SECONDS: Final = 3.0
# The thread goes back this far: the retention of the content
# (``agents/retention.py``). The invocations have no end date.
WINDOW: Final = timedelta(days=30)
READS_SHOWN: Final = 20
APP_RESTART: Final = "app_restart"


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Tap:
    """Copies the bytes of an answer while they pass, at most ``CAPTURE``."""

    def __init__(self) -> None:
        self.status: int | None = None
        self._headers: Mapping[str, str] = {}
        self._data = bytearray()
        self._size = 0
        self._whole = False

    def start(self, status: int, headers: Mapping[str, str]) -> None:
        self.status = status
        self._headers = headers

    def add(self, chunk: bytes) -> None:
        self._size += len(chunk)
        left = CAPTURE - len(self._data)
        if left > 0:
            self._data += chunk[:left]

    def end(self) -> None:
        """The port sent the whole answer, and the sender got it."""
        self._whole = True

    def raw(self) -> Raw | None:
        """The answer, or ``None`` when the port gave none."""
        if self.status is None:
            return None
        return Raw(
            bytes(self._data),
            self._size,
            self._headers.get("Content-Type"),
            self._headers.get("Content-Encoding"),
            cut=self._size > len(self._data),
            early=not self._whole,
        )


@dataclass(frozen=True, slots=True)
class _Body:
    ref: str
    side: Side
    agent_id: str
    sender_id: str
    raw: Raw
    at: str
    replace: bool = True


@dataclass(slots=True)
class _Read:
    """The reads of one path since the last write."""

    agent_id: str
    sender_id: str
    method: str
    path: str
    raw: Raw | None
    status: int
    code: str | None
    at: str
    count: int = 1

    @property
    def size(self) -> int:
        return 0 if self.raw is None else len(self.raw.data)


class Traffic:
    """The one writer of the records. ``put`` and ``read`` never raise and
    never wait. Call them on the event loop."""

    read_pause: float = READ_PAUSE

    def __init__(
        self, db: Database, secrets: Callable[[], Iterable[str]] = list
    ) -> None:
        self._db = db
        self._secrets = secrets
        self._bodies: deque[_Body] = deque()
        self._reads: dict[tuple[str, str, str, str], _Read] = {}
        self._waiting = 0
        self._task: asyncio.Task[None] | None = None
        self._closing = asyncio.Event()

    async def start(self) -> None:
        """Close the calls that an earlier run of the app left open."""

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                conn.execute(
                    "UPDATE machine_port_calls SET status = 502, code = ?"
                    " WHERE kind = 'a2a' AND status = 0",
                    (APP_RESTART,),
                )

        try:
            await self._db.run(run)
        except sqlite3.Error:
            _LOG.exception("cannot close the open calls of the last run")

    async def close(self) -> None:
        """Write what waits, for at most ``FLUSH_SECONDS``."""
        self._closing.set()
        task = self._task
        if task is None:
            return
        done, _ = await asyncio.wait({task}, timeout=FLUSH_SECONDS)
        if not done:
            _LOG.warning("the app stops before the record of the last calls")
            task.cancel()
            await asyncio.wait({task})

    # ------------------------------------------------------------ writes

    def put(  # noqa: PLR0913 - one record
        self,
        ref: str,
        side: Side,
        agent_id: str,
        sender_id: str,
        raw: Raw | None,
        *,
        replace: bool = True,
    ) -> None:
        """Record one side of an exchange. With ``replace`` off, a record that
        exists stays."""
        if raw is None or not self._fits(len(raw.data)):
            return
        self._waiting += len(raw.data)
        self._bodies.append(
            _Body(ref, side, agent_id, sender_id, raw, _now(), replace=replace)
        )
        self._wake()

    def read(  # noqa: PLR0913 - one record
        self,
        agent_id: str,
        sender_id: str,
        method: str,
        path: str,
        *,
        raw: Raw | None,
        status: int,
        code: str | None,
    ) -> None:
        """Record a read. Reads of the same path that wait become one."""
        key = (agent_id, sender_id, method, path)
        found = _Read(*key, raw, status, code, _now())
        before = self._reads.get(key)
        if before is None and len(self._reads) >= MAX_READS_WAITING:
            return
        if not self._fits(found.size - (0 if before is None else before.size)):
            return
        if before is not None:
            self._waiting -= before.size
            found.count += before.count
        self._waiting += found.size
        self._reads[key] = found
        self._wake()

    def _fits(self, size: int) -> bool:
        if self._waiting + size <= MAX_WAITING:
            return True
        _LOG.warning("too many calls wait for their record: one has no content")
        return False

    def _wake(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="machine-traffic")

    async def _run(self) -> None:
        while self._bodies or self._reads:
            if self._bodies:
                body = self._bodies.popleft()
                try:
                    await self._write(body)
                except Exception:
                    _LOG.exception("a call between two agents has no record")
                finally:
                    self._waiting -= len(body.raw.data)
                continue
            if not self._closing.is_set():
                # An agent can ask for a task many times in a second.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._closing.wait(), self.read_pause)
            reads, self._reads = list(self._reads.values()), {}
            for item in reads:
                try:
                    await self._write_read(item)
                except Exception:
                    _LOG.exception("a read between two agents has no record")
                finally:
                    self._waiting -= item.size

    async def _stored(self, raw: Raw) -> Stored:
        """The record of a body. A fault gives a record with no text: the text
        could hold a secret."""
        try:
            return await asyncio.to_thread(read, raw, list(self._secrets()))
        except Exception:
            _LOG.exception("cannot read a body between two agents")
            return Stored(cut=raw.cut)

    async def _write(self, body: _Body) -> None:
        stored = await self._stored(body.raw)

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                _insert(conn, body, stored)

        await self._db.run(run)

    async def _write_read(self, item: _Read) -> None:
        stored = None if item.raw is None else await self._stored(item.raw)

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                row = conn.execute(
                    "INSERT INTO machine_call_reads (agent_id, sender_id, method,"
                    " path, at, count, status, code) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (agent_id, sender_id, method, path) DO UPDATE SET"
                    " at = excluded.at, count = count + excluded.count,"
                    " status = excluded.status, code = excluded.code RETURNING id",
                    (
                        item.agent_id,
                        item.sender_id,
                        item.method,
                        item.path,
                        item.at,
                        item.count,
                        item.status,
                        item.code,
                    ),
                ).fetchone()
                if item.raw is not None and stored is not None:
                    body = _Body(
                        f"read:{row[0]}",
                        "answer",
                        item.agent_id,
                        item.sender_id,
                        item.raw,
                        item.at,
                    )
                    _insert(conn, body, stored)
                _drop_old_reads(conn, item.agent_id, item.sender_id)

        await self._db.run(run)


def _insert(conn: sqlite3.Connection, body: _Body, stored: Stored) -> None:
    raw = body.raw
    verb = "REPLACE" if body.replace else "IGNORE"
    conn.execute(
        f"INSERT OR {verb} INTO machine_call_bodies (ref, side, agent_id,"  # noqa: S608 - fixed words
        " sender_id, at, content_type, size, cut, ended, summary, body)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            body.ref,
            body.side,
            body.agent_id,
            body.sender_id,
            body.at,
            None if raw.content_type is None else raw.content_type[:200],
            raw.size,
            int(stored.cut),
            "early" if raw.early else "whole",
            stored.summary,
            stored.body,
        ),
    )


def _drop_old_reads(conn: sqlite3.Connection, agent_id: str, sender_id: str) -> None:
    """Keep the newest ``MAX_READS`` read paths of the pair: an agent can ask
    for any number of task IDs."""
    old = [
        int(r[0])
        for r in conn.execute(
            "SELECT id FROM machine_call_reads WHERE agent_id = ? AND sender_id = ?"
            " ORDER BY at DESC, id DESC LIMIT -1 OFFSET ?",
            (agent_id, sender_id, MAX_READS),
        )
    ]
    for read_id in old:
        conn.execute(
            "DELETE FROM machine_call_bodies WHERE ref = ?", (f"read:{read_id}",)
        )
        conn.execute("DELETE FROM machine_call_reads WHERE id = ?", (read_id,))


# ---------------------------------------------------------------- the thread

_SENDER = "json_extract(request, '$.caller.peer.agent_id')"
# A message that the sender or the router took back before it started is no
# message (``sent_in_window``).
_PEER = "source = 'peer' AND NOT (status = 'cancelled' AND started_at IS NULL)"


def threads(
    conn: sqlite3.Connection, agent_id: str, since: str
) -> list[dict[str, Any]]:
    """The agents that sent to the agent or got a message of it since
    ``since``, the newest first."""
    found: dict[str, tuple[str, int]] = {}
    for sql in (
        f"SELECT {_SENDER}, MAX(created_at), COUNT(*) FROM invocations"  # noqa: S608 - fixed text
        f" WHERE agent_id = ? AND created_at >= ? AND {_PEER} GROUP BY 1",
        "SELECT agent_id, MAX(created_at), COUNT(*) FROM invocations"  # noqa: S608 - fixed text
        f" WHERE {_SENDER} = ? AND created_at >= ? AND {_PEER} GROUP BY 1",
        "SELECT sender_id, MAX(at), COUNT(*) FROM machine_port_calls"
        " WHERE agent_id = ? AND at >= ? AND kind = 'a2a' AND counted = 1"
        " GROUP BY 1",
        "SELECT agent_id, MAX(at), COUNT(*) FROM machine_port_calls"
        " WHERE sender_id = ? AND at >= ? AND kind = 'a2a' AND counted = 1"
        " GROUP BY 1",
    ):
        for peer, at, count in conn.execute(sql, (agent_id, since)):
            if isinstance(peer, str):
                old_at, old_count = found.get(peer, (at, 0))
                found[peer] = (max(old_at, at), old_count + int(count))
    return [
        {**name_of(conn, peer), "last_at": at, "count": count}
        for peer, (at, count) in sorted(
            found.items(), key=lambda item: item[1][0], reverse=True
        )
    ]


def name_of(conn: sqlite3.Connection, agent_id: str) -> dict[str, Any]:
    """The ID, the name and the state of an agent. A deleted agent keeps its
    name."""
    row = conn.execute(
        "SELECT name, deleted_at FROM agents WHERE id = ?", (agent_id,)
    ).fetchone()
    return {
        "agent_id": agent_id,
        "name": None if row is None else row["name"],
        "deleted": row is None or row["deleted_at"] is not None,
    }


def _bodies(
    conn: sqlite3.Connection, refs: list[str]
) -> dict[tuple[str, str], dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, ref, side, at, content_type, size, cut, ended, summary,"
        " body IS NOT NULL AS raw FROM machine_call_bodies"
        " WHERE ref IN (SELECT value FROM json_each(?))",
        (json.dumps(refs),),
    )
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        summary = {} if r["summary"] is None else json.loads(r["summary"])
        found[r["ref"], r["side"]] = {
            "id": r["id"],
            "content_type": r["content_type"],
            "size": r["size"],
            "cut": bool(r["cut"]) or bool(summary.get("cut")),
            "ended_early": r["ended"] == "early",
            "raw": bool(r["raw"]),
            # False: the body is no A2A message, or the app cannot read it.
            "parsed": r["summary"] is not None,
            "parts": summary.get("parts", []),
            "task_id": summary.get("task_id"),
            "state": summary.get("state"),
            "error": summary.get("error"),
        }
    return found


def _said(text: str) -> dict[str, Any]:
    """The request of a peer invocation with no content record: the app kept
    its text in the invocation."""
    return {
        "id": None,
        "content_type": "text/plain",
        "size": len(text.encode("utf-8", "replace")),
        "cut": len(text) > MAX_STORED,
        "ended_early": False,
        "raw": False,
        "parsed": True,
        "parts": [{"text": text[:MAX_STORED]}] if text else [],
        "task_id": None,
        "state": None,
        "error": None,
    }


@dataclass(frozen=True, slots=True)
class Cursor:
    """The place in a thread: the time and the ref of the last message."""

    at: str
    ref: str


def _calls(
    conn: sqlite3.Connection, receiver: str, sender: str, end: Cursor, args: _Page
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, at, status, code FROM machine_port_calls"
        " WHERE sender_id = ? AND agent_id = ? AND at >= ? AND at <= ?"
        " AND kind = 'a2a' AND counted = 1"
        " AND (at < ? OR 'call:' || id < ?)"
        " ORDER BY at DESC, 'call:' || id DESC LIMIT ?",
        (sender, receiver, args.since, end.at, end.at, end.ref, args.limit + 1),
    )
    return [
        {
            "ref": f"call:{r['id']}",
            "at": r["at"],
            "sender": sender,
            "delivery": "port",
            "state": _state(int(r["status"])),
            "code": r["code"],
            "status": r["status"] or None,
        }
        for r in rows
    ]


def _state(status: int) -> str:
    if status == 0:
        return "pending"
    return "ok" if 200 <= status < 300 else "failed"  # noqa: PLR2004


def _messages(
    conn: sqlite3.Connection, receiver: str, sender: str, end: Cursor, args: _Page
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT id, created_at, status, error_code,"  # noqa: S608 - fixed text
        " json_extract(request, '$.text') AS text,"
        " EXISTS (SELECT 1 FROM machine_inbox i WHERE i.invocation_id ="
        " invocations.id) AS item FROM invocations"
        f" WHERE {_SENDER} = ? AND agent_id = ? AND created_at >= ?"
        f" AND created_at <= ? AND {_PEER}"
        " AND (created_at < ? OR 'inv:' || id < ?)"
        " ORDER BY created_at DESC, id DESC LIMIT ?",
        (sender, receiver, args.since, end.at, end.at, end.ref, args.limit + 1),
    )
    return [
        {
            "ref": f"inv:{r['id']}",
            "at": r["created_at"],
            "sender": sender,
            "delivery": "inbox" if r["item"] else None,
            "state": "failed"
            if r["status"] in {"error", "fallback", "cancelled"}
            else "ok"
            if r["item"] or r["status"] == "ok"
            else "pending",
            "code": r["error_code"],
            "status": None,
            "text": r["text"] if isinstance(r["text"], str) else "",
        }
        for r in rows
    ]


@dataclass(frozen=True, slots=True)
class _Page:
    since: str
    limit: int


def thread(  # noqa: PLR0913 - one page and its bounds
    conn: sqlite3.Connection,
    agent_id: str,
    peer_id: str,
    *,
    since: str,
    limit: int,
    before: Cursor | None,
) -> dict[str, Any]:
    """One page of the thread of two agents, the newest message first. The
    text of an invocation can hold a secret: the caller removes it."""
    page = _Page(since, limit)
    # "~" is after each character of a time and of a ref.
    end = before or Cursor("~", "~")
    items = [
        item
        for receiver, sender in ((agent_id, peer_id), (peer_id, agent_id))
        for source in (_calls, _messages)
        for item in source(conn, receiver, sender, end, page)
    ]
    items.sort(key=lambda item: (item["at"], item["ref"]), reverse=True)
    more = len(items) > limit
    items = items[:limit]
    bodies = _bodies(conn, [item["ref"] for item in items])
    for item in items:
        text = item.pop("text", None)
        item["request"] = bodies.get((item["ref"], "request"))
        if item["request"] is None and text is not None:
            item["request"] = _said(text)
        item["answer"] = bodies.get((item["ref"], "answer"))
        if text is not None and item["answer"] is not None:
            # Only a port answers a peer message.
            item["delivery"] = "port"
        item["direction"] = "out" if item["sender"] == agent_id else "in"
        item["read"] = _task_read(conn, item, agent_id, peer_id)
        del item["sender"]
    last = items[-1] if items else None
    return {
        "peer": name_of(conn, peer_id),
        "items": items,
        "next_cursor": f"{last['at']}~{last['ref']}" if more and last else None,
        "reads": [] if before else _reads(conn, agent_id, peer_id),
    }


def _read_item(row: sqlite3.Row, answer: dict[str, Any] | None) -> dict[str, Any]:
    return {
        "id": row["id"],
        "at": row["at"],
        "count": row["count"],
        "method": row["method"],
        "path": row["path"],
        "status": row["status"],
        "code": row["code"],
        "answer": answer,
    }


def _task_read(
    conn: sqlite3.Connection, item: dict[str, Any], agent_id: str, peer_id: str
) -> dict[str, Any] | None:
    """The last read of the task that the answer of the message named."""
    task_id = (item["answer"] or {}).get("task_id")
    if not task_id:
        return None
    out = item["direction"] == "out"
    row = conn.execute(
        "SELECT * FROM machine_call_reads WHERE agent_id = ? AND sender_id = ?"
        " AND method = 'GET' AND path = ?",
        (
            peer_id if out else agent_id,
            agent_id if out else peer_id,
            f"/tasks/{quote(task_id, safe=':.')}"[:512],
        ),
    ).fetchone()
    if row is None:
        return None
    ref = f"read:{row['id']}"
    return _read_item(row, _bodies(conn, [ref]).get((ref, "answer")))


def _reads(
    conn: sqlite3.Connection, agent_id: str, peer_id: str
) -> list[dict[str, Any]]:
    """The newest reads of the pair, in both directions."""
    rows = [
        r
        for receiver, sender in ((agent_id, peer_id), (peer_id, agent_id))
        for r in conn.execute(
            "SELECT * FROM machine_call_reads WHERE agent_id = ? AND sender_id = ?"
            " ORDER BY at DESC LIMIT ?",
            (receiver, sender, READS_SHOWN),
        )
    ]
    rows.sort(key=lambda r: r["at"], reverse=True)
    rows = rows[:READS_SHOWN]
    bodies = _bodies(conn, [f"read:{r['id']}" for r in rows])
    return [
        {
            **_read_item(r, bodies.get((f"read:{r['id']}", "answer"))),
            "direction": "out" if r["sender_id"] == agent_id else "in",
        }
        for r in rows
    ]


def raw_body(
    conn: sqlite3.Connection, agent_id: str, peer_id: str, body_id: int
) -> dict[str, Any] | None:
    """The raw text of one body of the pair, or ``None``."""
    row = conn.execute(
        "SELECT content_type, size, cut, ended, body FROM machine_call_bodies"
        " WHERE id = ? AND ((agent_id = ? AND sender_id = ?)"
        " OR (agent_id = ? AND sender_id = ?))",
        (body_id, agent_id, peer_id, peer_id, agent_id),
    ).fetchone()
    if row is None:
        return None
    return {
        "content_type": row["content_type"],
        "size": row["size"],
        "cut": bool(row["cut"]),
        "ended_early": row["ended"] == "early",
        "body": row["body"],
    }
