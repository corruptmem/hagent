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

**An API call** (TASK-268.4) is a row of ``machine_api_calls`` and one item of the
thread. It has no low hourly limit. So the bodies that the app keeps of the calls
to one agent have a total limit (``MAX_AGENT_BYTES``), and its call rows too.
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
    plain_url_text,
    read,
)
from hagent_app.redact import forms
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
# What a record costs in ``MAX_WAITING`` apart from its bytes: a call with no body
# must count too.
ITEM_BYTES: Final = 1024
# The bytes that the app keeps of the calls to one agent, and the rows of its API
# calls. The rows are above 30 days of a call each 11 s.
MAX_AGENT_BYTES: Final = 64 * 1024 * 1024
MAX_AGENT_CALLS: Final = 250_000
# A removal goes on to this part of the limit, so that not each call removes.
KEEP_PART: Final = 0.95
DROP_BATCH: Final = 200
MAX_PATH: Final = 512
MAX_QUERY: Final = 4096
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

    @property
    def size(self) -> int:
        return ITEM_BYTES + len(self.raw.data)


@dataclass(frozen=True, slots=True)
class ApiCall:
    """One call to an ``api`` port. ``path`` is decoded, and ``query`` is as the
    caller sent it."""

    id: str
    agent_id: str
    sender_id: str
    port: str
    at: str
    method: str
    path: str
    query: str


@dataclass(frozen=True, slots=True)
class _Api:
    """The start or the end of a call. ``status`` 0 is the start."""

    call: ApiCall
    status: int = 0
    code: str | None = None
    duration_ms: int | None = None
    request: Raw | None = None
    answer: Raw | None = None

    @property
    def size(self) -> int:
        bodies = (self.request, self.answer)
        return ITEM_BYTES + sum(len(b.data) for b in bodies if b is not None)


@dataclass(slots=True)
class _Kept:
    """What the app keeps of the calls to one agent. Each delete outside this
    module makes the numbers too high, so a count comes before a removal."""

    size: int
    calls: int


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
        self._bodies: deque[_Body | _Api] = deque()
        self._kept: dict[str, _Kept] = {}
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
                conn.execute(
                    "UPDATE machine_api_calls SET status = 502, code = ?"
                    " WHERE status = 0",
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
        if raw is not None:
            self._add(
                _Body(ref, side, agent_id, sender_id, raw, _now(), replace=replace)
            )

    def api_open(self, call: ApiCall) -> None:
        """Record the start of an API call."""
        self._add(_Api(call))

    def api_end(  # noqa: PLR0913 - one record
        self,
        call: ApiCall,
        *,
        status: int,
        code: str | None,
        duration_ms: int,
        request: Raw | None,
        answer: Raw | None,
    ) -> None:
        """Record the end of an API call with its two bodies. When too much
        waits, the call keeps its status and no body."""
        end = _Api(call, status, code, duration_ms, request, answer)
        if not self._add(end):
            self._add(_Api(call, status, code, duration_ms))

    def _add(self, item: _Body | _Api) -> bool:
        if not self._fits(item.size):
            return False
        self._waiting += item.size
        self._bodies.append(item)
        self._wake()
        return True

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
                item = self._bodies.popleft()
                try:
                    if isinstance(item, _Api):
                        await self._write_api(item)
                    else:
                        await self._write(item)
                except Exception:
                    _LOG.exception("a call between two agents has no record")
                finally:
                    self._waiting -= item.size
                continue
            if not self._closing.is_set():
                # An agent can ask for a task many times in a second.
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self._closing.wait(), self.read_pause)
            reads, self._reads = list(self._reads.values()), {}
            for one in reads:
                try:
                    await self._write_read(one)
                except Exception:
                    _LOG.exception("a read between two agents has no record")
                finally:
                    self._waiting -= one.size

    async def _stored(self, raw: Raw, *, a2a: bool = True) -> Stored:
        """The record of a body. A fault gives a record with no text: the text
        could hold a secret."""
        try:
            return await asyncio.to_thread(read, raw, list(self._secrets()), a2a=a2a)
        except Exception:
            _LOG.exception("cannot read a body between two agents")
            return Stored(cut=raw.cut)

    async def _write(self, body: _Body) -> None:
        stored = await self._stored(body.raw)

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                _insert(conn, body, stored)

        await self._db.run(run)
        await self._limit(body.agent_id, _size(stored), 0)

    async def _write_api(self, item: _Api) -> None:
        call = item.call
        path, query = await self._address(call)
        address = len((query or "").encode("utf-8", "replace"))
        sides: list[tuple[_Body, Stored]] = []
        for side, raw in (("request", item.request), ("answer", item.answer)):
            if raw is not None:
                body = _Body(
                    f"api:{call.id}",
                    "request" if side == "request" else "answer",
                    call.agent_id,
                    call.sender_id,
                    raw,
                    call.at,
                )
                sides.append((body, await self._stored(raw, a2a=False)))

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                conn.execute(
                    "INSERT INTO machine_api_calls (id, agent_id, sender_id, port,"
                    " at, method, path, query, status, code, duration_ms, stored)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                    " ON CONFLICT (id) DO UPDATE SET status = excluded.status,"
                    " code = excluded.code, duration_ms = excluded.duration_ms",
                    (
                        call.id,
                        call.agent_id,
                        call.sender_id,
                        call.port,
                        call.at,
                        call.method,
                        path,
                        query,
                        item.status,
                        item.code,
                        item.duration_ms,
                        address,
                    ),
                )
                for body, stored in sides:
                    _insert(conn, body, stored)

        await self._db.run(run)
        if item.status:
            size = address + sum(_size(stored) for _, stored in sides)
            await self._limit(call.agent_id, size, 1)

    async def _address(self, call: ApiCall) -> tuple[str, str | None]:
        """The path and the query with no known secret. The caller chose both."""

        def clean() -> tuple[str, str | None]:
            found = forms(self._secrets())
            query = plain_url_text(call.query, found)[:MAX_QUERY] or None
            return plain_url_text(call.path, found)[:MAX_PATH], query

        try:
            return await asyncio.to_thread(clean)
        except Exception:
            _LOG.exception("cannot read the address of an api call")
            return "", None

    async def _limit(self, agent_id: str, size: int, calls: int) -> None:
        """Count a new record, and remove the oldest ones above the limits of the
        agent."""
        kept = self._kept.get(agent_id)
        if kept is None:
            kept = self._kept[agent_id] = await self._db.run(
                lambda c: _count(c, agent_id)
            )
        else:
            kept.size += size
            kept.calls += calls
        if kept.size <= MAX_AGENT_BYTES and kept.calls <= MAX_AGENT_CALLS:
            return
        kept = self._kept[agent_id] = await self._db.run(lambda c: _count(c, agent_id))
        if kept.size > MAX_AGENT_BYTES:
            goal = int(MAX_AGENT_BYTES * KEEP_PART)
            while kept.size > goal:
                freed = await self._db.run(
                    lambda c, n=kept.size - goal: _drop_bodies(c, agent_id, n)  # type: ignore[misc]
                )
                if not freed:
                    break
                kept.size -= freed
        if kept.calls > MAX_AGENT_CALLS:
            goal = int(MAX_AGENT_CALLS * KEEP_PART)
            while kept.calls > goal:
                gone = await self._db.run(
                    lambda c, n=kept.calls - goal: _drop_calls(c, agent_id, n)  # type: ignore[misc]
                )
                if not gone:
                    break
                kept.calls -= gone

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
        if stored is not None:
            await self._limit(item.agent_id, _size(stored), 0)


def _size(stored: Stored) -> int:
    """The bytes that the record of a body keeps."""
    texts = (stored.body, stored.summary)
    return sum(len(t.encode("utf-8", "replace")) for t in texts if t is not None)


def _count(conn: sqlite3.Connection, agent_id: str) -> _Kept:
    size = conn.execute(
        "SELECT (SELECT COALESCE(SUM(stored), 0) FROM machine_call_bodies"
        " WHERE agent_id = ?1) + (SELECT COALESCE(SUM(stored), 0)"
        " FROM machine_api_calls WHERE agent_id = ?1)",
        (agent_id,),
    ).fetchone()[0]
    calls = conn.execute(
        "SELECT COUNT(*) FROM machine_api_calls WHERE agent_id = ?", (agent_id,)
    ).fetchone()[0]
    return _Kept(int(size), int(calls))


# The stored texts of an agent, in the order in which they go: what to read and
# how to remove one. The bodies and the queries of API calls go before the
# messages: a caller that polls must not push out the messages.
_DROPS: Final = (
    (
        "SELECT id, stored FROM machine_call_bodies WHERE agent_id = ?"
        " AND stored > 0 AND ref GLOB 'api:*' ORDER BY id LIMIT ?",
        "DELETE FROM machine_call_bodies WHERE id = ?",
    ),
    (
        "SELECT id, stored FROM machine_api_calls WHERE agent_id = ?"
        " AND stored > 0 ORDER BY at, id LIMIT ?",
        "UPDATE machine_api_calls SET query = NULL, stored = 0 WHERE id = ?",
    ),
    (
        "SELECT id, stored FROM machine_call_bodies WHERE agent_id = ?"
        " AND stored > 0 AND ref NOT GLOB 'api:*' ORDER BY id LIMIT ?",
        "DELETE FROM machine_call_bodies WHERE id = ?",
    ),
)


def _drop_bodies(conn: sqlite3.Connection, agent_id: str, size: int) -> int:
    """Remove the oldest texts of one kind of ``_DROPS``, about ``size`` bytes and
    at most one batch. Return the bytes."""
    freed = 0
    with transaction(conn):
        for read_sql, drop_sql in _DROPS:
            rows = conn.execute(read_sql, (agent_id, DROP_BATCH)).fetchall()
            for row in rows:
                if freed >= size:
                    break
                conn.execute(drop_sql, (row["id"],))
                freed += int(row["stored"])
            if rows:
                break
    return freed


def _drop_calls(conn: sqlite3.Connection, agent_id: str, count: int) -> int:
    """Remove the oldest API calls of the agent with their bodies, at most one
    batch. Return the number."""
    with transaction(conn):
        rows = conn.execute(
            "SELECT id FROM machine_api_calls WHERE agent_id = ? ORDER BY at LIMIT ?",
            (agent_id, min(count, DROP_BATCH)),
        ).fetchall()
        for row in rows:
            conn.execute(
                "DELETE FROM machine_call_bodies WHERE ref = ?", (f"api:{row['id']}",)
            )
            conn.execute("DELETE FROM machine_api_calls WHERE id = ?", (row["id"],))
    return len(rows)


def _insert(conn: sqlite3.Connection, body: _Body, stored: Stored) -> None:
    raw = body.raw
    verb = "REPLACE" if body.replace else "IGNORE"
    conn.execute(
        f"INSERT OR {verb} INTO machine_call_bodies (ref, side, agent_id,"  # noqa: S608 - fixed words
        " sender_id, at, content_type, size, cut, ended, summary, body, stored)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
            _size(stored),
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
    found: dict[str, tuple[str, int, int]] = {}
    api = "FROM machine_api_calls WHERE"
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
        f"SELECT sender_id, MAX(at), COUNT(*) {api} agent_id = ? AND at >= ?"
        " GROUP BY 1",
        f"SELECT agent_id, MAX(at), COUNT(*) {api} sender_id = ? AND at >= ?"
        " GROUP BY 1",
    ):
        for peer, at, count in conn.execute(sql, (agent_id, since)):
            if isinstance(peer, str):
                old_at, messages, calls = found.get(peer, (at, 0, 0))
                if api in sql:
                    calls += int(count)
                else:
                    messages += int(count)
                found[peer] = (max(old_at, at), messages, calls)
    return [
        {**name_of(conn, peer), "last_at": at, "count": count, "api_count": calls}
        for peer, (at, count, calls) in sorted(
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


def _api_calls(
    conn: sqlite3.Connection, receiver: str, sender: str, end: Cursor, args: _Page
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM machine_api_calls"
        " WHERE sender_id = ? AND agent_id = ? AND at >= ? AND at <= ?"
        " AND (at < ? OR 'api:' || id < ?)"
        " ORDER BY at DESC, id DESC LIMIT ?",
        (sender, receiver, args.since, end.at, end.at, end.ref, args.limit + 1),
    )
    return [
        {
            "ref": f"api:{r['id']}",
            "at": r["at"],
            "sender": sender,
            "delivery": "port",
            "state": "pending"
            if r["status"] == 0
            else "ok"
            if r["code"] is None and r["status"] < 400  # noqa: PLR2004
            else "failed",
            "code": r["code"],
            "status": r["status"] or None,
            "api": {
                "port": r["port"],
                "method": r["method"],
                "path": r["path"],
                "query": r["query"],
                "duration_ms": r["duration_ms"],
            },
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
        for source in (_calls, _messages, _api_calls)
        for item in source(conn, receiver, sender, end, page)
    ]
    items.sort(key=lambda item: (item["at"], item["ref"]), reverse=True)
    more = len(items) > limit
    items = items[:limit]
    bodies = _bodies(conn, [item["ref"] for item in items])
    for item in items:
        text = item.pop("text", None)
        item.setdefault("api", None)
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
