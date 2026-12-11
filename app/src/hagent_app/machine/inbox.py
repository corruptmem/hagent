"""The inbox of machine agents (design-machine sections 5.7.6 and 7.1).

The **inbox** holds the work of one machine agent: operator messages,
answers, invocations, triggers, peer messages, wakes and the expiry of
questions. The app writes each item into ``machine_inbox`` before it
confirms the cause. The agent reads the items from the channel
(``GET /inbox``) and acknowledges (acks) each one.

Terms:

- **Lease**: the time for which a read gives an item to the agent. The
  lease is a row value (``lease_until``), so it holds across an app
  restart. An item whose lease ended comes back at the next read, with
  ``attempt`` plus 1.
- **Waiting item**: an item in the state ``queued`` or ``leased``.
- **Seen item**: an item that a read gave to the agent at least one time
  (``Item.seen``). Only a seen item exists for the agent, and only an item
  that is not seen can go away (TASK-210.26). Each path of the channel uses
  this one fact.
- **End**: the change of an item into ``acked``, ``expired`` or
  ``failed``. ``wait_end`` gives the end to the invocation of the item.

The database has one worker thread, so the select and the update of one
read run as one unit: two reads at the same time never get the same item
while its lease runs.

Each method takes the agent ID of the channel or of the router. Each
statement filters by it, so an item of another agent is ``not_found``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import sqlite3
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from hagent_app import json_text
from hagent_app.common.traces import touch
from hagent_app.storage.database import Database, transaction

_LOG = logging.getLogger(__name__)

ITEM_PREFIX = "inbox-"
_ITEM_ID = re.compile(r"inbox-([0-9]{1,18})")
# Runaway limits of section 6. They are far above normal use.
MAX_WAITING_ITEMS = 1000
MAX_ATTEMPTS = 5
MAX_LONG_POLLS = 4
# The time between two checks that the reader of a long poll is there.
ALIVE_SECONDS = 1.0
MAX_WAIT_SECONDS = 60
DEFAULT_LEASE_SECONDS = 600
MIN_LEASE_SECONDS = 30
MAX_LEASE_SECONDS = 3600
DEFAULT_READ_LIMIT = 20
MAX_READ_LIMIT = 100
MAX_ACK_IDS = 100
MAX_CAUSE_TEXT = 120
# The pipeline retention deletes ended items after this time.
RETENTION_DAYS = 30
DROP_WINDOW = timedelta(hours=24)
WAITING = ("queued", "leased")
ENDED = ("acked", "expired", "failed")
# The kinds that the limit of waiting items may drop.
DROPPABLE = frozenset({"trigger", "peer"})
# The kinds that the operator can remove from the inbox (TASK-210.26). Each
# other kind tells the agent something that it waits for and that the app
# cannot tell it again: an answer, a decision, the expiry of a question or a
# change by the app.
REMOVABLE = frozenset({"message", "trigger", "peer", "invocation"})
# The value of ``data.ended_by`` of a removed item.
REMOVED = "operator"
# The SQL test of ``Item.seen`` for a row of ``machine_inbox``.
SEEN = "attempt > 0"
# The field of ``data`` of a message that closed a question: the question.
ANSWERS = "answers_question"

type Publish = Callable[[str, str], None]


class InboxError(Exception):
    """A refused inbox call, with a code of section 4.2."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def iso(moment: datetime) -> str:
    """A time as fixed-width ISO text, so that the text order is the time
    order (``isoformat`` drops a zero microsecond part)."""
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def item_id(row_id: int) -> str:
    return f"{ITEM_PREFIX}{row_id}"


def parse_item_id(value: Any) -> int | None:
    """The row ID of an item ID, or ``None`` for a malformed ID."""
    if not isinstance(value, str):
        return None
    found = _ITEM_ID.fullmatch(value)
    return None if found is None else int(found[1])


def new_trace() -> tuple[str, str]:
    """A new trace ID (32 hex) and span ID (16 hex) for an item."""
    return uuid.uuid4().hex, uuid.uuid4().hex[:16]


@dataclass(frozen=True, slots=True)
class Item:
    """One inbox item as a row."""

    row_id: int
    agent_id: str
    kind: str
    cause: str
    cause_text: str
    state: str
    attempt: int
    lease_until: str | None
    deadline: str | None
    invocation_id: str | None
    trace_id: str
    span_id: str
    data: dict[str, Any]
    result: Any
    has_result: bool
    created_at: str
    updated_at: str
    ended_at: str | None

    @property
    def id(self) -> str:
        return item_id(self.row_id)

    @property
    def traceparent(self) -> str:
        return f"00-{self.trace_id}-{self.span_id}-01"

    @property
    def removed(self) -> bool:
        """True when the operator removed the item before the agent got
        it."""
        return self.state == "expired" and self.data.get("ended_by") == REMOVED

    @property
    def seen(self) -> bool:
        """True when the agent got the item at least one time. Only the lease
        of a read counts ``attempt``, so this stays true for ever. An item
        that is not seen does not exist for the agent."""
        return self.attempt > 0

    @property
    def keep_reason(self) -> tuple[str, str] | None:
        """Why the operator cannot remove the item: an error code and a
        text, or ``None``."""
        if self.kind not in REMOVABLE or self.data.get(ANSWERS) is not None:
            msg = "the agent needs this item: the app cannot send it again"
            return "not_removable", msg
        if self.seen:
            return "conflict", "the agent has this item already"
        if self.state != "queued":
            return "conflict", f"the item is {self.state}"
        return None

    @property
    def removable(self) -> bool:
        """True when the operator can remove the item now."""
        return self.keep_reason is None

    def to_json(self) -> dict[str, Any]:
        """The item object of section 5.7.6."""
        return {
            "id": self.id,
            "kind": self.kind,
            "cause": self.cause,
            "cause_text": self.cause_text,
            "created_at": self.created_at,
            "state": self.state,
            "attempt": self.attempt,
            "lease_until": self.lease_until,
            "deadline": self.deadline,
            "invocation_id": self.invocation_id,
            "traceparent": self.traceparent,
            "data": self.data,
        }

    def for_operator(self) -> dict[str, Any]:
        """The item object of the management API."""
        return {
            **self.to_json(),
            "ended_at": self.ended_at,
            "removable": self.removable,
            "removed": self.removed,
        }

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Item:
        raw = row["result"]
        return cls(
            row_id=int(row["id"]),
            agent_id=row["agent_id"],
            kind=row["kind"],
            cause=row["cause"],
            cause_text=row["cause_text"],
            state=row["state"],
            attempt=int(row["attempt"]),
            lease_until=row["lease_until"],
            deadline=row["deadline"],
            invocation_id=row["invocation_id"],
            trace_id=row["trace_id"],
            span_id=row["span_id"],
            data=json.loads(row["data"]),
            result=None if raw is None else json.loads(raw),
            has_result=raw is not None,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            ended_at=row["ended_at"],
        )


@dataclass(frozen=True, slots=True)
class Ended:
    """The end of an item, for the invocation that waits on it."""

    state: str
    result: Any = None
    at: str | None = None
    removed: bool = False

    @classmethod
    def of(cls, item: Item) -> Ended:
        return cls(
            item.state, item.result, item.ended_at or item.updated_at, item.removed
        )


@dataclass(frozen=True, slots=True)
class Put:
    """The result of ``put``: the item, and ``merged`` when a new trigger
    merged into a queued item. ``item`` is ``None`` when the limit dropped
    the item."""

    item: Item | None
    merged: bool = False


@dataclass(frozen=True, slots=True)
class Refused:
    """An item that an ack refused, with its state and the error code."""

    id: str
    state: str
    code: str

    def to_json(self) -> dict[str, str]:
        return {"id": self.id, "state": self.state, "code": self.code}


@dataclass(frozen=True, slots=True)
class Acked:
    """The result of ``ack``: the acked IDs, the IDs with no item, and the
    refused items."""

    acked: list[str]
    not_found: list[str]
    refused: list[Refused]


@dataclass(frozen=True, slots=True)
class Read:
    """The result of ``read``."""

    items: list[Item]
    queued: int
    dropped: int


def _get(conn: sqlite3.Connection, agent_id: str, row_id: int) -> Item | None:
    row = conn.execute(
        "SELECT * FROM machine_inbox WHERE id = ? AND agent_id = ?", (row_id, agent_id)
    ).fetchone()
    return None if row is None else Item.from_row(row)


def waiting_count(conn: sqlite3.Connection, agent_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM machine_inbox WHERE agent_id = ?"
        " AND state IN ('queued', 'leased')",
        (agent_id,),
    ).fetchone()
    return int(row[0])


def leased(conn: sqlite3.Connection, agent_id: str, now: datetime) -> bool:
    """The agent works on an inbox item now."""
    row = conn.execute(
        "SELECT 1 FROM machine_inbox WHERE agent_id = ? AND state = 'leased'"
        " AND lease_until > ? LIMIT 1",
        (agent_id, iso(now)),
    ).fetchone()
    return row is not None


def unread_since(
    conn: sqlite3.Connection, agent_id: str, now: datetime
) -> datetime | None:
    """The time since which an item waits and no lease of the agent runs: since
    the oldest item came, or since the last lease ended. ``None`` when no item
    waits, or when the agent works on an item now (a lease runs): an agent can
    finish its work before it reads again. An item after its deadline does not
    count: a read does not give it."""
    oldest, lease = conn.execute(
        "SELECT MIN(created_at), MAX(CASE state WHEN 'leased' THEN lease_until END)"
        " FROM machine_inbox WHERE agent_id = ? AND state IN ('queued', 'leased')"
        " AND (deadline IS NULL OR deadline > ?)",
        (agent_id, iso(now)),
    ).fetchone()
    if oldest is None or (lease is not None and lease > iso(now)):
        return None
    return datetime.fromisoformat(max(oldest, lease or oldest))


def _drop_count(conn: sqlite3.Connection, agent_id: str, since: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM machine_inbox_drops WHERE agent_id = ?"
        " AND dropped_at >= ?",
        (agent_id, since),
    ).fetchone()
    return int(row[0])


def item_of_invocation(conn: sqlite3.Connection, invocation_id: str) -> Item | None:
    """The item of an invocation, or ``None``. A merged trigger keeps the
    invocation of its first item."""
    row = conn.execute(
        "SELECT * FROM machine_inbox WHERE invocation_id = ? ORDER BY id LIMIT 1",
        (invocation_id,),
    ).fetchone()
    return None if row is None else Item.from_row(row)


def item_of_trace(conn: sqlite3.Connection, agent_id: str, trace_id: str) -> str | None:
    """The ID of the item of the agent with this trace ID, or ``None``."""
    row = conn.execute(
        "SELECT id FROM machine_inbox WHERE agent_id = ? AND trace_id = ?",
        (agent_id, trace_id),
    ).fetchone()
    return None if row is None else item_id(int(row[0]))


def get_item(conn: sqlite3.Connection, agent_id: str, ident: str) -> Item | None:
    row_id = parse_item_id(ident)
    return None if row_id is None else _get(conn, agent_id, row_id)


def item_for_agent(conn: sqlite3.Connection, agent_id: str, ident: str) -> Item | None:
    """``get_item`` for a call of the agent: only a seen item exists."""
    item = get_item(conn, agent_id, ident)
    return item if item is not None and item.seen else None


def list_items(
    conn: sqlite3.Connection,
    agent_id: str,
    *,
    states: Sequence[str],
    limit: int,
    before: int | None = None,
) -> list[Item]:
    """The items of the agent in ``states``, newest first. ``before`` is the
    row ID of the last item of the page before. The inner query reads only
    the index, so a long history costs little."""
    marks = ",".join("?" * len(states))
    rows = conn.execute(
        "SELECT * FROM machine_inbox WHERE id IN ("  # noqa: S608 - marks
        f"SELECT id FROM machine_inbox WHERE agent_id = ? AND state IN ({marks})"
        " AND (? IS NULL OR id < ?) ORDER BY id DESC LIMIT ?) ORDER BY id DESC",
        (agent_id, *states, before, before, limit),
    ).fetchall()
    return [Item.from_row(r) for r in rows]


def operator_items(
    conn: sqlite3.Connection, agent_id: str, ids: Sequence[int]
) -> dict[int, Item]:
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT * FROM machine_inbox WHERE agent_id = ? AND id IN ({marks})",  # noqa: S608
        (agent_id, *ids),
    ).fetchall()
    return {int(r["id"]): Item.from_row(r) for r in rows}


def insert_item(  # noqa: PLR0913, PLR0917 - one value for each column
    conn: sqlite3.Connection,
    agent_id: str,
    kind: str,
    cause: str,
    cause_text: str,
    data: Mapping[str, Any],
    *,
    now: datetime,
    invocation_id: str | None = None,
    deadline: datetime | None = None,
    merge_key: str | None = None,
    over_limit: bool = False,
) -> Put:
    """Insert one item in the transaction of the caller (``Inbox.put``).
    ``over_limit`` puts the item also at the limit of waiting items: an
    item of the app that must never go (a ``question_expired`` item). The
    caller then calls ``Inbox.added``."""
    stamp = iso(now)
    text = " ".join(cause_text.split())[:MAX_CAUSE_TEXT]
    body = dict(data)
    trace_id, span_id = new_trace()
    if merge_key is not None:
        merged = _merge(conn, agent_id, merge_key, body, stamp)
        if merged is not None:
            return Put(merged, merged=True)
    if not over_limit and waiting_count(conn, agent_id) >= MAX_WAITING_ITEMS:
        if kind in DROPPABLE:
            conn.execute(
                "INSERT INTO machine_inbox_drops (agent_id, kind,"
                " dropped_at) VALUES (?, ?, ?)",
                (agent_id, kind, stamp),
            )
            return Put(None)
        msg = f"the inbox holds {MAX_WAITING_ITEMS} waiting items, the limit"
        raise InboxError("inbox_full", msg)
    if kind == "trigger":
        body.setdefault("count", 1)
        body.setdefault("first_at", stamp)
        body.setdefault("last_at", stamp)
    cursor = conn.execute(
        "INSERT INTO machine_inbox (agent_id, kind, cause, cause_text,"
        " state, attempt, deadline, invocation_id, trace_id, span_id,"
        " merge_key, data, created_at, updated_at) VALUES"
        " (?, ?, ?, ?, 'queued', 0, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            agent_id,
            kind,
            cause,
            text,
            None if deadline is None else iso(deadline),
            invocation_id,
            trace_id,
            span_id,
            merge_key,
            json_text.dumps(body, ensure_ascii=False, default=str),
            stamp,
            stamp,
        ),
    )
    row_id = cursor.lastrowid
    assert row_id is not None  # noqa: S101 - an INSERT gives a rowid
    touch(conn, agent_id, trace_id, now, item_id=row_id)
    item = _get(conn, agent_id, row_id)
    assert item is not None  # noqa: S101 - written above
    return Put(item)


class Inbox:
    """The inbox service. ``publish`` gets (agent ID, action) for each
    change, so the chat and Inspect read again."""

    def __init__(self, db: Database, publish: Publish | None = None) -> None:
        self._db = db
        self._publish = publish
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)
        # A change signal for each agent: a new or changed item wakes the
        # long polls of that agent.
        self._signals: dict[str, asyncio.Event] = {}
        self._polls: dict[str, int] = {}
        # The last read of each agent, and the time at which its channel
        # opened. Only in memory: a write for each read costs too much, and a
        # new start of the app gives each agent time to come back.
        self._read_at: dict[str, datetime] = {}
        self._opened_at: dict[str, datetime] = {}
        # The last end or renewal of an item by the agent. An agent can work
        # for a long time, and it reads again only after the end.
        self._worked_at: dict[str, datetime] = {}
        # The invocations that wait for the end of an item.
        self._waiters: dict[int, list[asyncio.Future[Ended]]] = {}

    # ------------------------------------------------------------ signals

    def opened(self, agent_id: str) -> None:
        """The channel of the agent opened: it can read from now on."""
        self._opened_at[agent_id] = self.now()

    def last_read(self, agent_id: str) -> datetime | None:
        """The time of the last read since the start of the app. An open long
        poll is a read that goes on, so it gives the time of now."""
        return self.now() if agent_id in self._polls else self._read_at.get(agent_id)

    def quiet_since(self, agent_id: str) -> datetime | None:
        """The time since which the agent could read and did not, or ``None``
        when its channel is not open yet. The agent has no time to read before
        it ends its item."""
        opened = self._opened_at.get(agent_id)
        if opened is None:
            return None
        return max(
            opened,
            self.last_read(agent_id) or opened,
            self._worked_at.get(agent_id, opened),
        )

    def _signal(self, agent_id: str) -> None:
        event = self._signals.pop(agent_id, None)
        if event is not None:
            event.set()

    def _changed(self, agent_id: str, action: str) -> None:
        self._signal(agent_id)
        if self._publish is not None:
            self._publish(agent_id, action)

    def added(self, agent_id: str) -> None:
        """Wake the readers of the agent after an ``insert_item`` that a
        caller ran in its own transaction."""
        self._changed(agent_id, "added")

    def _ended(self, items: Sequence[Item]) -> None:
        for item in items:
            for future in self._waiters.pop(item.row_id, []):
                if not future.done():
                    future.set_result(Ended.of(item))

    def wait_end(self, item: Item) -> asyncio.Future[Ended]:
        """A future that gets the end of ``item``. An item that ended
        already gives its end at once."""
        future: asyncio.Future[Ended] = asyncio.get_running_loop().create_future()
        if item.state in ENDED:
            future.set_result(Ended.of(item))
        else:
            self._waiters.setdefault(item.row_id, []).append(future)
        return future

    async def watch(self, item: Item) -> asyncio.Future[Ended]:
        """``wait_end`` for an item that the caller read some time ago:
        after the waiter is in, read the state again. An item that ended in
        between then gives its end at once, so the waiter never waits for
        an end that came before it."""
        future = self.wait_end(item)
        if not future.done():
            latest = await self.get(item.agent_id, item.id)
            if latest is not None and latest.state in ENDED:
                self._ended([latest])
        return future

    def forget(self, item: Item, future: asyncio.Future[Ended]) -> None:
        """Remove a waiter that stopped waiting (a cancelled invocation)."""
        found = self._waiters.get(item.row_id)
        if found is not None and future in found:
            found.remove(future)
            if not found:
                self._waiters.pop(item.row_id, None)

    # ------------------------------------------------------------ writes

    async def put(  # noqa: PLR0913 - one value for each column
        self,
        agent_id: str,
        kind: str,
        cause: str,
        cause_text: str,
        data: Mapping[str, Any],
        *,
        invocation_id: str | None = None,
        deadline: datetime | None = None,
        merge_key: str | None = None,
    ) -> Put:
        """Add one item. A ``trigger`` item with ``merge_key`` merges into a
        queued item with the same key. At the limit of waiting items, a
        trigger or peer item is dropped and counted (``Put.item`` is
        ``None``); each other kind raises ``InboxError`` ``inbox_full``."""
        now = self.now()

        def run(conn: sqlite3.Connection) -> Put:
            with transaction(conn):
                return insert_item(
                    conn,
                    agent_id,
                    kind,
                    cause,
                    cause_text,
                    data,
                    now=now,
                    invocation_id=invocation_id,
                    deadline=deadline,
                    merge_key=merge_key,
                )

        put = await self._db.run(run)
        if put.item is None:
            _LOG.warning("inbox of agent %s is full: dropped a %s item", agent_id, kind)
        else:
            self._changed(agent_id, "merged" if put.merged else "added")
        return put

    async def read(
        self,
        agent_id: str,
        *,
        wait: float,
        limit: int,
        lease: int,
        alive: Callable[[], bool] = lambda: True,
    ) -> Read:
        """Lease the oldest items that are queued or whose lease ended. With
        none, wait at most ``wait`` seconds for one. Raise ``InboxError``
        ``rate_limited`` past the limit of long polls.

        ``alive`` is false when nobody waits for the answer any more. The
        read then leases nothing: such an item would wait for the end of a
        lease that no reader holds."""
        loop = asyncio.get_running_loop()
        end = loop.time() + wait
        polling = wait > 0
        self._read_at[agent_id] = self.now()
        if polling:
            if self._polls.get(agent_id, 0) >= MAX_LONG_POLLS:
                msg = f"more than {MAX_LONG_POLLS} waiting inbox reads"
                raise InboxError("rate_limited", msg)
            self._polls[agent_id] = self._polls.get(agent_id, 0) + 1
        try:
            while True:
                if not alive():
                    return Read([], 0, 0)
                event = self._signals.setdefault(agent_id, asyncio.Event())
                found, failed, next_lease = await self._db.run(
                    lambda c: self._lease(c, agent_id, limit, lease)
                )
                if failed:
                    self._ended(failed)
                    self._changed(agent_id, "failed")
                if found.items:
                    self._changed(agent_id, "leased")
                    return found
                left = end - loop.time()
                if left <= 0:
                    return found
                # A lease that ends during the wait makes its item free
                # again: wake up then, also without a new item.
                if next_lease is not None:
                    left = min(left, max(0.05, next_lease))
                until = loop.time() + left
                while alive() and (left := until - loop.time()) > 0:
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(event.wait(), min(left, ALIVE_SECONDS))
                        break
        finally:
            self._read_at[agent_id] = self.now()
            if polling:
                self._polls[agent_id] -= 1
                if not self._polls[agent_id]:
                    del self._polls[agent_id]

    def _lease(
        self, conn: sqlite3.Connection, agent_id: str, limit: int, lease: int
    ) -> tuple[Read, list[Item], float | None]:
        now_dt = self.now()
        now = iso(now_dt)
        until = iso(now_dt + timedelta(seconds=lease))
        with transaction(conn):
            rows = conn.execute(
                "SELECT * FROM machine_inbox WHERE agent_id = ?"
                " AND (state = 'queued' OR (state = 'leased' AND lease_until <= ?))"
                " AND (deadline IS NULL OR deadline > ?) ORDER BY id",
                (agent_id, now, now),
            ).fetchall()
            taken: list[Item] = []
            failed: list[Item] = []
            for row in rows:
                if len(taken) >= limit:
                    break
                if int(row["attempt"]) >= MAX_ATTEMPTS:
                    conn.execute(
                        "UPDATE machine_inbox SET state = 'failed', updated_at = ?,"
                        " ended_at = ? WHERE id = ?",
                        (now, now, row["id"]),
                    )
                    item = _get(conn, agent_id, int(row["id"]))
                    assert item is not None  # noqa: S101 - updated above
                    failed.append(item)
                    continue
                conn.execute(
                    "UPDATE machine_inbox SET state = 'leased', lease_until = ?,"
                    " attempt = attempt + 1, updated_at = ? WHERE id = ?",
                    (until, now, row["id"]),
                )
                item = _get(conn, agent_id, int(row["id"]))
                assert item is not None  # noqa: S101 - updated above
                taken.append(item)
            queued = conn.execute(
                "SELECT COUNT(*) FROM machine_inbox WHERE agent_id = ?"
                " AND (state = 'queued' OR (state = 'leased' AND lease_until <= ?))",
                (agent_id, now),
            ).fetchone()[0]
            soonest = conn.execute(
                "SELECT MIN(lease_until) FROM machine_inbox WHERE agent_id = ?"
                " AND state = 'leased' AND lease_until > ?",
                (agent_id, now),
            ).fetchone()[0]
            dropped = _drop_count(conn, agent_id, iso(now_dt - DROP_WINDOW))
        next_lease = (
            None
            if soonest is None
            else (datetime.fromisoformat(soonest) - now_dt).total_seconds()
        )
        return Read(taken, int(queued), dropped), failed, next_lease

    async def ack(self, agent_id: str, ids: Sequence[Any]) -> Acked:
        """Ack the valid items of ``ids`` and refuse the others (5.7.6).

        - An item that is acked already is in ``acked`` again.
        - A ``failed`` or ``expired`` item is refused with ``conflict``. An
          item that the agent never got is in ``not_found``.
        - An open ``invocation`` item is refused with ``bad_request``: the
          agent posts its result (``POST /inbox/<id>/result``).

        A refused item does not stop the ack of the other items."""
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> tuple[Acked, list[Item]]:
            with transaction(conn):
                acked: list[str] = []
                missing: list[str] = []
                refused: list[Refused] = []
                changed: list[Item] = []
                for raw in ids:
                    item = item_for_agent(conn, agent_id, raw)
                    if item is None:
                        missing.append(str(raw))
                        continue
                    if item.state in ("failed", "expired"):
                        refused.append(Refused(item.id, item.state, "conflict"))
                        continue
                    if item.kind == "invocation" and item.state != "acked":
                        refused.append(Refused(item.id, item.state, "bad_request"))
                        continue
                    acked.append(item.id)
                    if item.state == "acked":
                        continue
                    conn.execute(
                        "UPDATE machine_inbox SET state = 'acked', updated_at = ?,"
                        " ended_at = ? WHERE id = ?",
                        (now, now, item.row_id),
                    )
                    after = _get(conn, agent_id, item.row_id)
                    assert after is not None  # noqa: S101 - updated above
                    changed.append(after)
                return Acked(acked, missing, refused), changed

        found, changed = await self._db.run(run)
        if changed:
            self._worked_at[agent_id] = self.now()
            self._ended(changed)
            self._changed(agent_id, "acked")
        return found

    async def renew(self, agent_id: str, ident: str, seconds: int) -> Item:
        """Start the lease of a leased item again."""
        now_dt = self.now()
        now = iso(now_dt)
        until = iso(now_dt + timedelta(seconds=seconds))

        def run(conn: sqlite3.Connection) -> Item:
            with transaction(conn):
                item = item_for_agent(conn, agent_id, ident)
                if item is None:
                    raise InboxError("not_found", f"no inbox item {ident!r}")
                if item.state != "leased":
                    msg = f"the item {item.id} is {item.state}, not leased"
                    raise InboxError("conflict", msg)
                conn.execute(
                    "UPDATE machine_inbox SET lease_until = ?, updated_at = ?"
                    " WHERE id = ?",
                    (until, now, item.row_id),
                )
                after = _get(conn, agent_id, item.row_id)
                assert after is not None  # noqa: S101 - updated above
                return after

        item = await self._db.run(run)
        self._worked_at[agent_id] = self.now()
        return item

    async def result(
        self,
        agent_id: str,
        ident: str,
        value: Any,
        problem: Callable[[Item, Any], str | None],
    ) -> Item:
        """Store the result of an ``invocation`` item and ack it.
        ``problem`` checks the value against the result rules of the
        invocation (section 7.1): a problem answers ``bad_request`` and the
        item stays open."""
        now_dt = self.now()
        now = iso(now_dt)
        text = json_text.dumps(value, ensure_ascii=False)

        def run(conn: sqlite3.Connection) -> Item:
            with transaction(conn):
                item = item_for_agent(conn, agent_id, ident)
                if item is None:
                    raise InboxError("not_found", f"no inbox item {ident!r}")
                if item.kind != "invocation":
                    msg = f"the item {item.id} is a {item.kind} item, not an invocation"
                    raise InboxError("bad_request", msg)
                if item.state == "expired" or (
                    item.deadline is not None and item.deadline <= now
                ):
                    raise InboxError("expired", f"the item {item.id} expired")
                if item.state in ("acked", "failed"):
                    msg = f"the item {item.id} is {item.state}"
                    raise InboxError("conflict", msg)
                found = problem(item, value)
                if found is not None:
                    raise InboxError("bad_request", found)
                conn.execute(
                    "UPDATE machine_inbox SET state = 'acked', result = ?,"
                    " updated_at = ?, ended_at = ? WHERE id = ?",
                    (text, now, now, item.row_id),
                )
                after = _get(conn, agent_id, item.row_id)
                assert after is not None  # noqa: S101 - updated above
                return after

        item = await self._db.run(run)
        self._worked_at[agent_id] = self.now()
        self._ended([item])
        self._changed(agent_id, "acked")
        return item

    async def cancel(self, agent_id: str, invocation_id: str) -> Item | None:
        """End the ``queued`` item of a cancelled invocation as
        ``expired``, with ``data.ended_by`` ``cancel``: the agent never
        reads it. A leased item stays: the agent has it already. Return
        the ended item, or ``None``."""
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> Item | None:
            with transaction(conn):
                row = conn.execute(
                    "UPDATE machine_inbox SET state = 'expired', updated_at = ?,"
                    " ended_at = ?, data = json_set(data, '$.ended_by', 'cancel')"
                    " WHERE agent_id = ? AND invocation_id = ? AND state = 'queued'"
                    " RETURNING id",
                    (now, now, agent_id, invocation_id),
                ).fetchone()
                return None if row is None else _get(conn, agent_id, int(row[0]))

        item = await self._db.run(run)
        if item is not None:
            self._ended([item])
            self._changed(agent_id, "ended")
        return item

    async def remove(self, agent_id: str, ident: str, user: str | None) -> Item:
        """Remove an item that waits for the agent (TASK-210.26): end it as
        ``expired`` with ``data.ended_by`` ``operator``. The row stays as the
        record: ``data.ended_by_user`` holds the HA user and ``ended_at`` the
        time. Raise ``InboxError``: ``not_found``, ``not_removable`` for an
        item that the agent needs, or ``conflict`` for an item that the agent
        has already or that ended.

        The update and the lease of a read run on the one database thread.
        So one of them comes first, and the agent never gets a removed
        item."""
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> Item:
            with transaction(conn):
                item = get_item(conn, agent_id, ident)
                if item is None:
                    raise InboxError("not_found", f"no inbox item {ident!r}")
                if item.keep_reason is not None:
                    raise InboxError(*item.keep_reason)
                conn.execute(
                    "UPDATE machine_inbox SET state = 'expired', updated_at = ?,"
                    " ended_at = ?, data = json_set(data, '$.ended_by', ?,"
                    " '$.ended_by_user', ?) WHERE id = ?",
                    (now, now, REMOVED, user, item.row_id),
                )
                after = _get(conn, agent_id, item.row_id)
                assert after is not None  # noqa: S101 - updated above
                return after

        item = await self._db.run(run)
        _LOG.info("the operator removed inbox item %s of agent %s", item.id, agent_id)
        self._ended([item])
        self._changed(agent_id, "removed")
        return item

    async def get(self, agent_id: str, ident: str) -> Item | None:
        return await self._db.run(lambda c: get_item(c, agent_id, ident))

    async def get_for_agent(self, agent_id: str, ident: str) -> Item | None:
        return await self._db.run(lambda c: item_for_agent(c, agent_id, ident))

    async def of_invocation(self, invocation_id: str) -> Item | None:
        return await self._db.run(lambda c: item_of_invocation(c, invocation_id))

    async def sweep(self) -> None:
        """End the items past their deadline (``expired``) and the items
        whose last lease ended after ``MAX_ATTEMPTS`` (``failed``)."""
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> list[Item]:
            with transaction(conn):
                rows = conn.execute(
                    "SELECT id, agent_id, deadline FROM machine_inbox"
                    " WHERE state IN ('queued', 'leased') AND ("
                    " (deadline IS NOT NULL AND deadline <= ?) OR"
                    " (state = 'leased' AND lease_until <= ? AND attempt >= ?))",
                    (now, now, MAX_ATTEMPTS),
                ).fetchall()
                ended: list[Item] = []
                for row in rows:
                    deadline = row["deadline"]
                    state = (
                        "expired"
                        if deadline is not None and deadline <= now
                        else "failed"
                    )
                    conn.execute(
                        "UPDATE machine_inbox SET state = ?, updated_at = ?,"
                        " ended_at = ? WHERE id = ?",
                        (state, now, now, row["id"]),
                    )
                    item = _get(conn, row["agent_id"], int(row["id"]))
                    assert item is not None  # noqa: S101 - updated above
                    ended.append(item)
                return ended

        ended = await self._db.run(run)
        self._ended(ended)
        for agent_id in {i.agent_id for i in ended}:
            self._changed(agent_id, "ended")
        for item in ended:
            _LOG.warning(
                "inbox item %s of agent %s %s", item.id, item.agent_id, item.state
            )


def _merge(
    conn: sqlite3.Connection,
    agent_id: str,
    key: str,
    body: dict[str, Any],
    now: str,
) -> Item | None:
    """Merge a new trigger into the queued item with ``key``. A leased item
    takes no merge."""
    row = conn.execute(
        "SELECT * FROM machine_inbox WHERE agent_id = ? AND kind = 'trigger'"
        " AND merge_key = ? AND state = 'queued' ORDER BY id DESC LIMIT 1",
        (agent_id, key),
    ).fetchone()
    if row is None:
        return None
    old = Item.from_row(row)
    data = dict(old.data)
    data["trigger"] = body.get("trigger")
    data["data"] = body.get("data")
    data["count"] = int(data.get("count") or 1) + 1
    data["last_at"] = now
    conn.execute(
        "UPDATE machine_inbox SET data = ?, updated_at = ? WHERE id = ?",
        (json_text.dumps(data, ensure_ascii=False, default=str), now, old.row_id),
    )
    return _get(conn, agent_id, old.row_id)
