"""The inbox of machine agents (design-machine sections 5.7.6 and 7.1).

The **inbox** holds the work of one machine agent: operator messages,
answers, invocations, triggers, peer messages, wakes and the expiry of
questions. The app writes each item into ``machine_inbox`` before it
confirms the cause. The agent reads the items from the channel
(``GET /inbox``) and acknowledges (acks) each one.

An agent has **named inboxes** (TASK-266). An inbox is only a name on an
item: nothing declares it. A read takes the items of one inbox. ``default`` is
the inbox of each item and each read with no name. The order, the limits, the
long polls and the times of the reader belong to one (agent, inbox).

Terms:

- **Lease**: the time for which a read gives an item to the agent. The
  lease is a row value (``lease_until``), so it holds across an app
  restart. An item whose lease ended comes back at the next read, with
  ``attempt`` plus 1.
- **Waiting item**: an item in the state ``queued`` or ``leased``.
- **Seen item**: an item that a read gave to the agent at least one time
  (``Item.seen``). Only a seen item exists for the agent, and only an item
  that is not seen can go away (TASK-210.26). Each path of the channel uses
  this one fact. The operator can stop a seen item while the agent has it
  (``Inbox.stop``): it then stays visible, and its data say who stopped it.
- **Event**: an item that a program of the machine added
  (``Inbox.add_event``).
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
import time
import uuid
import weakref
from collections import deque
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from hagent_app import json_text
from hagent_app.common.inboxes import ANSWERS, DEFAULT_INBOX, checked_inbox
from hagent_app.common.people import Person, person_fields
from hagent_app.common.traces import touch
from hagent_app.machine import chat_sends
from hagent_app.rooms.hearing import news_refusal
from hagent_app.rooms.store import wake_refusal
from hagent_app.router.models import INPUT_SOURCE, MAX_WAITING_INPUTS
from hagent_app.storage import numbers
from hagent_app.storage.database import Database, transaction

_LOG = logging.getLogger(__name__)

ITEM_PREFIX = "inbox-"
_ITEM_ID = re.compile(r"inbox-([0-9]{1,18})")
# Runaway limits of section 6. They are far above normal use.
MAX_WAITING_ITEMS = 1000
# The waiting events of one agent in all its inboxes, and its adds in
# ``ADD_WINDOW_SECONDS``.
MAX_WAITING_EVENTS = 10_000
MAX_ADDS = 600
ADD_WINDOW_SECONDS = 60.0
MAX_ATTEMPTS = 5
# The names of one answer of ``GET /inboxes``.
MAX_LISTED_INBOXES = 64
# The long polls of one inbox. The other inboxes also share one total, and it
# never counts ``default``: a service of the agent cannot stop its chat. The
# total is far below the open requests of a channel
# (``channel.MAX_OPEN_REQUESTS``).
MAX_LONG_POLLS = 4
MAX_NAMED_POLLS = 64
# The inboxes of one agent whose times stay in memory. A name costs nothing, so
# a loop can read many names.
MAX_KNOWN_INBOXES = 1000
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
# The data of a message that is for the app only, not for the agent: the labels
# of its options in the chat, and the ID that its sender gave it.
_APP_DATA = frozenset({"chips", "client_id"})
# The fields of an event. The name is also the ``cause_text``. The text has the
# limit of an operator message.
MAX_EVENT_TEXT = 8000
MAX_EVENT_DATA_BYTES = 64 * 1024
MAX_KEY = 200
# The pipeline retention deletes ended items after this time.
RETENTION_DAYS = 30
DROP_WINDOW = timedelta(hours=24)
# The stored ended events of one agent: a service can end 600 events in a minute,
# and each one stays ``RETENTION_DAYS``. A row counts ``ROW_BYTES`` more than its
# data, for its other columns and its indexes. The app looks at the sum again
# after ``TRIM_STEP`` bytes of new events.
MAX_ENDED_EVENT_BYTES = 1024**3
ROW_BYTES = 1024
TRIM_STEP = MAX_ENDED_EVENT_BYTES // 16
# The rows that one transaction deletes.
TRIM_BATCH = 200
# The time between two records of the same limit.
HIT_INTERVAL = timedelta(minutes=1)
WAITING = ("queued", "leased")
ENDED = ("acked", "expired", "failed")
# The kind and the cause of an item that the machine added.
EVENT = "event"
MACHINE_CAUSE = "machine"
# A mention in a room (TASK-268.2). The app checks the room and the link again
# before the item goes in and at its first read.
ROOM = "room"
# New messages in a room that the agent hears (TASK-276). No invocation waits for
# the item.
ROOM_NEWS = "room_news"
# A planned shutdown: its notice, its cancel and its end (TASK-288). A read gives
# this kind before each older item, because the notice has a time limit.
SHUTDOWN = "shutdown"
_ROOM_CHECKS = {ROOM: wake_refusal, ROOM_NEWS: news_refusal}
KEPT_KINDS = " AND kind != 'event'"
NO_INPUTS = f" AND NOT (kind = 'trigger' AND cause = '{INPUT_SOURCE}')"
# The kinds that the limit of waiting items may drop.
DROPPABLE = frozenset({"trigger", "peer", ROOM})
# The kinds that the operator can remove from the inbox (TASK-210.26). Each
# other kind tells the agent something that it waits for and that the app
# cannot tell it again: an answer, a decision, the expiry of a question or a
# change by the app.
REMOVABLE = frozenset(
    {"message", "trigger", "peer", ROOM, ROOM_NEWS, "invocation", EVENT}
)
# The kinds that the operator cannot send again (TASK-293.7). The caller of an
# invocation has its fallback result, and the times of a planned stop are over.
NOT_RESENDABLE = {
    "invocation": "the caller has its fallback result already",
    ROOM_NEWS: "the next news of the room brings the same messages",
    SHUTDOWN: "the plan of the stop is old",
}
# The value of ``data.ended_by`` of an item that the operator removed or stopped.
REMOVED = "operator"
# The SQL test of ``Item.seen`` for a row of ``machine_inbox``.
SEEN = "attempt > 0"

type Publish = Callable[[str, str], None]
# ``Item.stop_json`` of an entry with no item.
NO_STOP = {"stopped": False, "stop_confirmed": False, "answered": False}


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


def inbox_name(value: Any) -> str:
    """The checked name of an inbox; ``None`` gives ``default``. Raise
    ``InboxError`` ``bad_request``."""
    try:
        return checked_inbox(value)
    except ValueError as err:
        raise InboxError("bad_request", str(err)) from None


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
    inbox: str = DEFAULT_INBOX
    # The row IDs of the failed item that this one repeats, and of the item that
    # repeats this one.
    resent_from: int | None = None
    resent_as: int | None = None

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
        return self._by_operator and not self.seen

    @property
    def stopped(self) -> bool:
        """True when the operator stopped the turn of the item (TASK-293.1)."""
        return self._by_operator and self.seen

    @property
    def answered(self) -> bool:
        """True when the chat had an answer to the item before the stop."""
        return self.stopped and self.data.get("answered") is True

    @property
    def stop_confirmed(self) -> bool:
        """True when the agent said that the stopped turn is over (``Inbox.ack``)."""
        return self.stopped and self.data.get("stop_confirmed_at") is not None

    @property
    def _by_operator(self) -> bool:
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

    @property
    def has_own_limit(self) -> bool:
        """True for an event and a change of an input: they do not count for the
        limit of the other waiting items (``waiting_count``)."""
        return self.kind == EVENT or (
            self.kind == "trigger" and self.cause == INPUT_SOURCE
        )

    @property
    def no_resend(self) -> tuple[str, str] | None:
        """Why the operator cannot send the item again: an error code and a
        text, or ``None``."""
        why = NOT_RESENDABLE.get(self.kind)
        if why is not None:
            return "not_resendable", why
        if self.state != "failed":
            return "conflict", f"the item is {self.state}, not failed"
        if self.resent_as is not None:
            return "conflict", f"{item_id(self.resent_as)} repeats this item already"
        return None

    def to_json(self) -> dict[str, Any]:
        """The item object of section 5.7.6."""
        return {
            "id": self.id,
            "inbox": self.inbox,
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
            "data": {k: v for k, v in self.data.items() if k not in _APP_DATA},
        }

    def for_operator(self, *, agent_on: bool = True) -> dict[str, Any]:
        """The item object of the management API. An agent that is off gets no item
        again. The names of the services of a memory kill come from the machine, so
        only the agent gets them (TASK-301)."""
        found = self.to_json()
        if found["data"].get("event") == "memory_kills":
            facts = dict(found["data"].get("data") or {})
            facts.pop("services", None)
            found["data"] = {**found["data"], "data": facts}
        return {
            **found,
            "ended_at": self.ended_at,
            "removable": self.removable,
            "removed": self.removed,
            "stoppable": self.state == "leased",
            "resendable": agent_on and self.no_resend is None,
            "resent_from": self.resent_from and item_id(self.resent_from),
            "resent_as": self.resent_as and item_id(self.resent_as),
            **self.stop_json(),
        }

    def stop_json(self) -> dict[str, bool]:
        """The stop of the turn, for the operator."""
        return {
            "stopped": self.stopped,
            "stop_confirmed": self.stop_confirmed,
            "answered": self.answered,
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
            inbox=row["inbox"],
            resent_from=row["resent_from"],
            resent_as=row["resent_as"],
        )


@dataclass(frozen=True, slots=True)
class Ended:
    """The end of an item, for the invocation that waits on it."""

    state: str
    result: Any = None
    at: str | None = None
    removed: bool = False
    stopped: bool = False
    # The code and the text when the app ended a mention that the agent did not
    # see (``_end_refused``).
    refused: tuple[str, str] | None = None

    @classmethod
    def of(cls, item: Item) -> Ended:
        found = item.data.get("refused") if item.kind == ROOM else None
        return cls(
            item.state,
            item.result,
            item.ended_at or item.updated_at,
            item.removed,
            item.stopped,
            None if found is None else (found["code"], found["message"]),
        )


@dataclass(frozen=True, slots=True)
class Put:
    """The result of ``put``: the item, and ``merged`` when a new trigger
    merged into a queued item. ``item`` is ``None`` when the limit dropped
    the item."""

    item: Item | None
    merged: bool = False


@dataclass(frozen=True, slots=True)
class Event:
    """A checked item of a program in the machine (``event_of``). ``body`` is
    ``data`` of the item without the count and the times."""

    inbox: str
    name: str
    body: dict[str, Any]
    key: str | None = None
    merge: bool = False


@dataclass(frozen=True, slots=True)
class Receipt:
    """The answer of ``add_event``. ``created`` is false for a repeated key and
    for a merge."""

    id: str
    inbox: str
    created: bool = True
    merged: bool = False

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "inbox": self.inbox,
            "created": self.created,
            "merged": self.merged,
        }


@dataclass(frozen=True, slots=True)
class LimitHit:
    """The last add that a limit refused. ``reason`` is ``inbox_full``,
    ``events_full`` or ``rate_limited``."""

    inbox: str
    reason: str
    at: str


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


def waiting_count(
    conn: sqlite3.Connection,
    agent_id: str,
    inbox: str = DEFAULT_INBOX,
    *,
    events: bool = True,
) -> int:
    """The waiting items of one inbox. ``events`` false leaves out the items
    that the machine added, and the changes of inputs: both have a limit of their
    own."""
    # With events, the count reads only the index.
    row = conn.execute(
        "SELECT COUNT(*) FROM machine_inbox WHERE agent_id = ? AND inbox = ?"  # noqa: S608 - fixed text
        f" AND state IN ('queued', 'leased'){'' if events else KEPT_KINDS + NO_INPUTS}",
        (agent_id, inbox),
    ).fetchone()
    return int(row[0])


def _full(inbox: str) -> str:
    return f"the inbox {inbox} holds {MAX_WAITING_ITEMS} waiting items, the limit"


def _events_full(
    conn: sqlite3.Connection, agent_id: str, inbox: str
) -> tuple[str, str] | None:
    """The limit that refuses one more event, and its text."""
    if waiting_count(conn, agent_id, inbox) >= MAX_WAITING_ITEMS:
        return "inbox_full", _full(inbox)
    if waiting_events(conn, agent_id) >= MAX_WAITING_EVENTS:
        msg = (
            f"the inboxes of the agent hold {MAX_WAITING_EVENTS} waiting events"
            " together, the limit"
        )
        return "events_full", msg
    return None


def waiting_inputs(conn: sqlite3.Connection, agent_id: str) -> int:
    """The waiting changes of managed inputs of the agent in all its inboxes."""
    row = conn.execute(
        "SELECT COUNT(*) FROM machine_inbox WHERE agent_id = ?"
        " AND state IN ('queued', 'leased') AND kind = 'trigger' AND cause = ?",
        (agent_id, INPUT_SOURCE),
    ).fetchone()
    return int(row[0])


def waiting_events(conn: sqlite3.Connection, agent_id: str) -> int:
    """The waiting events of the agent in all its inboxes."""
    row = conn.execute(
        "SELECT COUNT(*) FROM machine_inbox INDEXED BY machine_inbox_events"
        " WHERE agent_id = ? AND kind = 'event' AND state IN ('queued', 'leased')",
        (agent_id,),
    ).fetchone()
    return int(row[0])


def leased(
    conn: sqlite3.Connection,
    agent_id: str,
    now: datetime,
    inbox: str = DEFAULT_INBOX,
) -> bool:
    """The agent works on an item of this inbox now."""
    row = conn.execute(
        "SELECT 1 FROM machine_inbox WHERE agent_id = ? AND inbox = ?"
        " AND state = 'leased' AND lease_until > ? LIMIT 1",
        (agent_id, inbox, iso(now)),
    ).fetchone()
    return row is not None


@dataclass(frozen=True, slots=True)
class Load:
    """The waiting items of one inbox, for the checks of its reader
    (``problems.inbox_problems``). An item after its deadline does not count: a
    read does not give it.

    ``waits`` is the time since which an item waits and no lease runs: since the
    oldest item came, or since the last lease ended. It is ``None`` while a
    lease runs: a program can finish its work before it reads again.

    ``queued`` counts the items that no read took. ``behind`` is the time at which
    the item number ``nth`` of them came (``None`` with fewer items): so many
    items wait at least since then."""

    inbox: str
    waits: datetime | None
    queued: int
    behind: datetime | None


def loads(
    conn: sqlite3.Connection, agent_id: str, now: datetime, nth: int
) -> list[Load]:
    """The load of each inbox with waiting items: ``default`` first, then the
    inbox with the oldest item."""
    stamp = iso(now)
    rows = conn.execute(
        "SELECT inbox, MIN(created_at) AS oldest, SUM(state = 'queued') AS queued,"
        " MAX(CASE state WHEN 'leased' THEN lease_until END) AS lease"
        " FROM machine_inbox INDEXED BY machine_inbox_waiting"
        " WHERE agent_id = ? AND state IN ('queued', 'leased')"
        " AND (deadline IS NULL OR deadline > ?)"
        " GROUP BY inbox ORDER BY inbox != 'default', oldest, inbox",
        (agent_id, stamp),
    ).fetchall()
    found = []
    for row in rows:
        oldest, lease = row["oldest"], row["lease"]
        waits = (
            None if lease is not None and lease > stamp else max(oldest, lease or "")
        )
        behind = None
        if row["queued"] >= nth:
            # The first test of the state is the condition of the index.
            behind = conn.execute(
                "SELECT created_at FROM machine_inbox INDEXED BY machine_inbox_waiting"
                " WHERE agent_id = ? AND inbox = ? AND state IN ('queued', 'leased')"
                " AND state = 'queued' AND (deadline IS NULL OR deadline > ?)"
                " ORDER BY created_at LIMIT 1 OFFSET ?",
                (agent_id, row["inbox"], stamp, nth - 1),
            ).fetchone()[0]
        found.append(
            Load(
                row["inbox"],
                None if waits is None else datetime.fromisoformat(waits),
                int(row["queued"]),
                None if behind is None else datetime.fromisoformat(behind),
            )
        )
    return found


def waiting_counts(
    conn: sqlite3.Connection, agent_id: str, limit: int
) -> tuple[list[tuple[str, int]], int]:
    """The waiting items of each inbox that has some: ``default`` first, then
    the inbox with the most items, at most ``limit`` inboxes. Also the number of
    the inboxes past ``limit``."""
    rows = conn.execute(
        "SELECT inbox, COUNT(*) FROM machine_inbox INDEXED BY machine_inbox_waiting"
        " WHERE agent_id = ? AND state IN ('queued', 'leased')"
        " GROUP BY inbox ORDER BY inbox != 'default', COUNT(*) DESC, inbox",
        (agent_id,),
    ).fetchall()
    return [(r[0], int(r[1])) for r in rows[:limit]], max(0, len(rows) - limit)


def inbox_list(
    conn: sqlite3.Connection, agent_id: str, now: datetime, limit: int
) -> tuple[list[dict[str, Any]], int]:
    """The inboxes of the agent with an item that waits or is held, or that ended
    in the last ``RETENTION_DAYS``. ``default`` is always first, then the inbox
    with the most waiting items, at most ``limit`` inboxes. Also the number of the
    inboxes past ``limit``. It changes nothing.

    An item is held while its lease runs. Else it waits. An item after its
    deadline does not count: a read does not give it."""
    stamp = iso(now)
    rows = conn.execute(
        "SELECT inbox, state = 'leased' AND lease_until > ? AS held,"
        " COUNT(*) AS number, MIN(created_at) AS oldest"
        " FROM machine_inbox INDEXED BY machine_inbox_waiting"
        " WHERE agent_id = ? AND state IN ('queued', 'leased')"
        " AND (deadline IS NULL OR deadline > ?)"
        " GROUP BY inbox, 2",
        (stamp, agent_id, stamp),
    ).fetchall()

    def empty(name: str) -> dict[str, Any]:
        return {"name": name, "waiting": 0, "held": 0, "oldest_waiting": None}

    found = {DEFAULT_INBOX: empty(DEFAULT_INBOX)}
    for row in rows:
        entry = found.setdefault(row["inbox"], empty(row["inbox"]))
        if row["held"]:
            entry["held"] = row["number"]
        else:
            entry["waiting"] = row["number"]
            entry["oldest_waiting"] = row["oldest"]
    # The names come from the index alone. ``ended_at`` needs the rows, so the
    # query stops at the first recent one of each other inbox.
    names = conn.execute(
        "SELECT DISTINCT inbox FROM machine_inbox INDEXED BY machine_inbox_named"
        " WHERE agent_id = ?",
        (agent_id,),
    ).fetchall()
    since = iso(now - timedelta(days=RETENTION_DAYS))
    for (name,) in names:
        if (
            name not in found
            and conn.execute(
                "SELECT 1 FROM machine_inbox INDEXED BY machine_inbox_named"
                " WHERE agent_id = ? AND inbox = ? AND ended_at >= ? LIMIT 1",
                (agent_id, name, since),
            ).fetchone()
        ):
            found[name] = empty(name)
    ordered = sorted(
        found.values(),
        key=lambda e: (
            e["name"] != DEFAULT_INBOX,
            -e["waiting"],
            -e["held"],
            e["name"],
        ),
    )
    return ordered[:limit], max(0, len(ordered) - limit)


def excess_events(conn: sqlite3.Connection, agent_id: str) -> list[int]:
    """The row IDs of the oldest ended events of the agent that must go, so that
    all its ended events have at most ``MAX_ENDED_EVENT_BYTES``. An item that
    waits is never one of them. Both queries read only the index."""
    ended = (
        " FROM machine_inbox INDEXED BY machine_inbox_ended_events"
        " WHERE agent_id = ? AND kind = 'event' AND ended_at IS NOT NULL"
    )
    # The expression of the index.
    size = "length(CAST(data AS BLOB))"
    count, total = conn.execute(
        f"SELECT COUNT(*), COALESCE(SUM({size}), 0){ended}",
        (agent_id,),
    ).fetchone()
    excess = total + count * ROW_BYTES - MAX_ENDED_EVENT_BYTES
    doomed: list[int] = []
    if excess > 0:
        for row_id, length in conn.execute(
            f"SELECT id, {size}{ended} ORDER BY ended_at",
            (agent_id,),
        ):
            doomed.append(int(row_id))
            excess -= length + ROW_BYTES
            if excess <= 0:
                break
    return doomed


def delete_items(conn: sqlite3.Connection, row_ids: Sequence[int]) -> None:
    with transaction(conn):
        conn.executemany(
            "DELETE FROM machine_inbox WHERE id = ?", [(i,) for i in row_ids]
        )


def _drop_count(conn: sqlite3.Connection, agent_id: str, inbox: str, since: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM machine_inbox_drops WHERE agent_id = ?"
        " AND dropped_at >= ? AND inbox = ? AND reason IS NULL",
        (agent_id, since, inbox),
    ).fetchone()
    return int(row[0])


def _note_hit(
    conn: sqlite3.Connection, agent_id: str, inbox: str, reason: str, now: datetime
) -> None:
    """Record a refused add for the operator. A loop can add without end, so
    one row for each minute is enough. The limits of the whole agent get one
    row for all names of an inbox."""
    conn.execute(
        "INSERT INTO machine_inbox_drops (agent_id, kind, dropped_at, inbox, reason)"
        " SELECT :agent, 'event', :now, :inbox, :reason WHERE NOT EXISTS"
        " (SELECT 1 FROM machine_inbox_drops WHERE agent_id = :agent"
        " AND dropped_at > :since AND reason = :reason"
        " AND (inbox = :inbox OR reason != 'inbox_full'))",
        {
            "agent": agent_id,
            "now": iso(now),
            "since": iso(now - HIT_INTERVAL),
            "inbox": inbox,
            "reason": reason,
        },
    )


def limit_hits(
    conn: sqlite3.Connection, agent_id: str, now: datetime
) -> list[LimitHit]:
    """The limits that refused an add of the machine in the last
    ``DROP_WINDOW``, the newest first. The limits of the whole agent have one
    entry each, with the inbox of the last refused add."""
    rows = conn.execute(
        "SELECT inbox, reason, MAX(dropped_at) AS at FROM machine_inbox_drops"
        " WHERE agent_id = ? AND dropped_at >= ? AND reason IS NOT NULL"
        " GROUP BY reason, CASE reason WHEN 'inbox_full' THEN inbox END"
        " ORDER BY at DESC",
        (agent_id, iso(now - DROP_WINDOW)),
    ).fetchall()
    return [LimitHit(r["inbox"], r["reason"], r["at"]) for r in rows]


def item_of_invocation(conn: sqlite3.Connection, invocation_id: str) -> Item | None:
    """The item of an invocation, or ``None``. A merged trigger keeps the
    invocation of its first item."""
    row = conn.execute(
        "SELECT * FROM machine_inbox WHERE invocation_id = ? ORDER BY id LIMIT 1",
        (invocation_id,),
    ).fetchone()
    return None if row is None else Item.from_row(row)


def _item_with_trace(
    conn: sqlite3.Connection, agent_id: str, trace_id: str
) -> Item | None:
    row = conn.execute(
        "SELECT * FROM machine_inbox WHERE agent_id = ? AND trace_id = ?",
        (agent_id, trace_id),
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


def stop_item(  # noqa: PLR0913, PLR0917 - the facts of the stop
    conn: sqlite3.Connection,
    agent_id: str,
    ident: str,
    person: Person | None,
    now: str,
    answered: Callable[[str], bool],
) -> Item:
    """End an item that the agent has (TASK-293.1), as ``expired`` with
    ``data.ended_by`` ``operator`` and the person in ``data.ended_by_user``. No read
    gives it again. The agent sees the end on the item route (section 5.7.6) and ends
    its turn. ``answered`` tells if the chat has an answer to the item already. Raise
    ``InboxError``: ``not_found``, or ``conflict`` for an item that the agent does not
    hold.

    Each kind can stop: the agent got the item, so nothing is lost that the app cannot
    send again."""
    item = get_item(conn, agent_id, ident)
    if item is None:
        raise InboxError("not_found", f"no inbox item {ident!r}")
    if item.state != "leased":
        msg = f"the item is {item.state}: the agent does not work on it"
        raise InboxError("conflict", msg)
    user = None if person is None else {"id": person.id, "name": person.name}
    facts = {
        **item.data,
        "ended_by": REMOVED,
        "ended_by_user": user,
        "answered": answered(item.id),
    }
    conn.execute(
        "UPDATE machine_inbox SET state = 'expired', updated_at = ?, ended_at = ?,"
        " data = ? WHERE id = ?",
        (now, now, json_text.dumps(facts), item.row_id),
    )
    after = _get(conn, agent_id, item.row_id)
    assert after is not None  # noqa: S101 - updated above
    return after


def list_items(
    conn: sqlite3.Connection,
    agent_id: str,
    *,
    states: Sequence[str],
    limit: int,
    before: int | None = None,
) -> list[Item]:
    """The items of the agent in ``states`` for the operator, newest first. ``before``
    is the row ID of the last item of the page before. An item with
    ``agent_only`` is not there."""
    marks = ",".join("?" * len(states))
    rows = conn.execute(
        "SELECT * FROM machine_inbox WHERE id IN ("  # noqa: S608 - marks
        f"SELECT id FROM machine_inbox WHERE agent_id = ? AND state IN ({marks})"
        " AND (? IS NULL OR id < ?) AND NOT agent_only"
        " ORDER BY id DESC LIMIT ?) ORDER BY id DESC",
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
        # Seek by the integer primary key. Otherwise SQLite can choose
        # to scan all the trace entries of the agent for a long IN list.
        f"SELECT * FROM machine_inbox NOT INDEXED WHERE agent_id = ?"  # noqa: S608
        f" AND id IN ({marks})",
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
    inbox: str = DEFAULT_INBOX,
    merge: bool = True,
    agent_only: bool = False,
) -> Put:
    """Insert one item in the transaction of the caller (``Inbox.put``).
    ``agent_only``: the operator does not see it, because the app has it only from the
    machine.
    ``over_limit`` puts the item also at the limit of waiting items: an
    item that must never go (a ``question_expired`` item, or a change of an
    input that the app took, TASK-271). The
    caller then calls ``Inbox.added``. The events of the machine do not count
    for the limit: the agent cannot block an item of the operator or the
    app."""
    stamp = iso(now)
    body = dict(data)
    if kind == ROOM and (refusal := wake_refusal(conn, agent_id, body)) is not None:
        raise InboxError(*refusal)
    if merge_key is not None and merge:
        merged = _merge(conn, agent_id, inbox, kind, merge_key, body, stamp)
        if merged is not None:
            return Put(merged, merged=True)
    if (
        not over_limit
        and waiting_count(conn, agent_id, inbox, events=False) >= MAX_WAITING_ITEMS
    ):
        if kind in DROPPABLE:
            conn.execute(
                "INSERT INTO machine_inbox_drops (agent_id, kind,"
                " dropped_at, inbox) VALUES (?, ?, ?, ?)",
                (agent_id, kind, stamp, inbox),
            )
            return Put(None)
        raise InboxError("inbox_full", _full(inbox))
    if kind == "trigger":
        body = _counted(body, stamp)
    item = _insert(
        conn,
        {
            "agent_id": agent_id,
            "inbox": inbox,
            "kind": kind,
            "cause": cause,
            "cause_text": " ".join(cause_text.split())[:MAX_CAUSE_TEXT],
            "deadline": None if deadline is None else iso(deadline),
            "invocation_id": invocation_id,
            "merge_key": merge_key,
            "agent_only": agent_only,
        },
        body,
        now,
    )
    if kind in ("message", "answer") and (client_id := body.get("client_id")):
        chat_sends.delivered(conn, agent_id, client_id, item.row_id)
    return Put(item)


def expire_items(
    conn: sqlite3.Connection, row_ids: Sequence[int], now: datetime
) -> list[str]:
    """End waiting items whose text is no longer true, in the transaction of the
    caller. A leased item ends too: else it comes back after its lease. Return the
    agents of these items. Such an item has no invocation."""
    stamp = iso(now)
    agents = []
    for row_id in row_ids:
        found = conn.execute(
            "UPDATE machine_inbox SET state = 'expired', updated_at = ?, ended_at = ?"
            " WHERE id = ? AND state IN ('queued', 'leased') RETURNING agent_id",
            (stamp, stamp, row_id),
        ).fetchone()
        if found is not None:
            agents.append(str(found[0]))
    return agents


def _room_refusal(
    conn: sqlite3.Connection, agent_id: str, row: sqlite3.Row
) -> tuple[str, str] | None:
    """Why a mention or the news of a room must not reach the agent now. The app
    asks only before the first read."""
    check = _ROOM_CHECKS.get(row["kind"])
    if check is None or int(row["attempt"]) > 0:
        return None
    return check(conn, agent_id, json.loads(row["data"]))


def _end_refused(
    conn: sqlite3.Connection,
    agent_id: str,
    row: sqlite3.Row,
    refusal: tuple[str, str],
    now: str,
) -> Item | None:
    """End an item before its first read. The agent never sees it."""
    conn.execute(
        "UPDATE machine_inbox SET state = 'expired', updated_at = ?, ended_at = ?,"
        " data = json_set(data, '$.ended_by', 'cancel', '$.refused',"
        " json_object('code', ?, 'message', ?)) WHERE id = ?",
        (now, now, *refusal, row["id"]),
    )
    return _get(conn, agent_id, int(row["id"]))


def _news_key(room_id: str) -> str:
    return f"{ROOM_NEWS}:{room_id}"


def waiting_news(conn: sqlite3.Connection, agent_id: str, room_id: str) -> bool:
    """News of the room is queued: the next message goes into this item."""
    key = _news_key(room_id)
    return _merge_target(conn, agent_id, DEFAULT_INBOX, ROOM_NEWS, key) is not None


def put_news(
    conn: sqlite3.Connection,
    agent_id: str,
    room: Mapping[str, str],
    span: tuple[int, int, int],
    *,
    now: datetime,
) -> Put:
    """Add the news of a room in the transaction of the caller, or let the queued
    item of the room grow. ``span`` is the first message, the last message and the
    count. The caller then calls ``Inbox.added``. A full inbox raises
    ``InboxError`` ``inbox_full``."""
    first, last, count = span
    key = _news_key(room["id"])
    old = _merge_target(conn, agent_id, DEFAULT_INBOX, ROOM_NEWS, key)
    if old is None:
        data = {"room": dict(room), "from": first, "to": last, "count": count}
        text = f"New messages in {room['name']}"
        return insert_item(
            conn, agent_id, ROOM_NEWS, ROOM, text, data, now=now, merge_key=key
        )
    data = {
        **old.data,
        "room": dict(room),
        "to": last,
        "count": int(old.data["count"]) + count,
    }
    conn.execute(
        "UPDATE machine_inbox SET data = ?, updated_at = ? WHERE id = ?",
        (json_text.dumps(data, ensure_ascii=False), iso(now), old.row_id),
    )
    return Put(_get(conn, agent_id, _renumber(conn, old)), merged=True)


def _counted(body: Mapping[str, Any], stamp: str) -> dict[str, Any]:
    """The data of a new item that can merge."""
    data = dict(body)
    for field, value in (("count", 1), ("first_at", stamp), ("last_at", stamp)):
        data.setdefault(field, value)
    return data


def _next_number(conn: sqlite3.Connection) -> int:
    # SQLite keeps the last number, also when the retention deleted its row.
    last = conn.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = 'machine_inbox'"
    ).fetchone()
    return numbers.RUN.next("inbox", 0 if last is None else int(last["seq"]))


def _renumber(conn: sqlite3.Connection, item: Item) -> int:
    """The row ID of a queued item that got new work. An item of an earlier run gets a
    new number: when the database is a restored copy, the agent can have finished the
    old one, and it would never read the new work (TASK-295). The trace stays."""
    if numbers.RUN.gave("inbox", item.row_id):
        return item.row_id
    number = _next_number(conn)
    conn.execute("UPDATE machine_inbox SET id = ? WHERE id = ?", (number, item.row_id))
    # SQLite raises the counter only for an INSERT.
    conn.execute(
        "UPDATE sqlite_sequence SET seq = ? WHERE name = 'machine_inbox'", (number,)
    )
    conn.execute(
        "UPDATE machine_traces SET item_id = ? WHERE agent_id = ? AND trace_id = ?"
        " AND item_id = ?",
        (number, item.agent_id, item.trace_id, item.row_id),
    )
    return number


def _insert(
    conn: sqlite3.Connection,
    columns: Mapping[str, str | bool | None],
    body: Mapping[str, Any],
    now: datetime,
) -> Item:
    """Write one queued item with a new trace."""
    stamp = iso(now)
    trace_id, span_id = new_trace()
    row = {
        "item_key": None,
        "merge_key": None,
        "deadline": None,
        "invocation_id": None,
        "agent_only": False,
        **columns,
        "trace_id": trace_id,
        "span_id": span_id,
        "data": json_text.dumps(body, ensure_ascii=False, default=str),
        "stamp": stamp,
        "id": _next_number(conn),
    }
    cursor = conn.execute(
        "INSERT INTO machine_inbox (id, agent_id, inbox, kind, cause, cause_text,"
        " state, attempt, deadline, invocation_id, trace_id, span_id,"
        " merge_key, item_key, agent_only, data, created_at, updated_at) VALUES"
        " (:id, :agent_id, :inbox, :kind, :cause, :cause_text, 'queued', 0, :deadline,"
        " :invocation_id, :trace_id, :span_id, :merge_key, :item_key, :agent_only,"
        " :data,"
        " :stamp, :stamp)",
        row,
    )
    row_id = cursor.lastrowid
    assert row_id is not None  # noqa: S101 - an INSERT gives a rowid
    agent_id = str(columns["agent_id"])
    if columns["inbox"] == DEFAULT_INBOX:
        touch(conn, agent_id, trace_id, now, item_id=row_id)
    # An item of another inbox is no turn before a record or a span has its
    # trace: a service can handle many items, and most do nothing to show.
    item = _get(conn, agent_id, row_id)
    assert item is not None  # noqa: S101 - written above
    return item


def event_of(body: Any) -> Event:
    """The checked body of ``POST /inbox/items``. Raise ``InboxError``."""

    def bad(message: str) -> InboxError:
        return InboxError("bad_request", message)

    if not isinstance(body, dict):
        msg = "the body must be an object"
        raise bad(msg)
    if unknown := sorted(set(body) - {"inbox", "name", "text", "data", "key", "merge"}):
        msg = f"unknown field {unknown[0]!r}"
        raise bad(msg)
    inbox = inbox_name(body.get("inbox"))
    name = body.get("name")
    flat = " ".join(name.split()) if isinstance(name, str) else ""
    if not 1 <= len(flat) <= MAX_CAUSE_TEXT:
        msg = f"name must be a text of 1 to {MAX_CAUSE_TEXT} characters"
        raise bad(msg)
    text = body.get("text")
    if text is not None and not (isinstance(text, str) and len(text) <= MAX_EVENT_TEXT):
        msg = f"text must be a text of at most {MAX_EVENT_TEXT} characters"
        raise bad(msg)
    key = body.get("key")
    if key is not None and not (isinstance(key, str) and 1 <= len(key) <= MAX_KEY):
        msg = f"key must be a text of 1 to {MAX_KEY} characters"
        raise bad(msg)
    merge = body.get("merge", False)
    if not isinstance(merge, bool):
        msg = "merge must be true or false"
        raise bad(msg)
    if merge and key is not None:
        msg = "send key or merge, not both: a merge changes the item of the key"
        raise bad(msg)
    data = body.get("data")
    fields = {"name": flat, "text": text, "data": data}
    try:
        size = len(json_text.dumps(data, ensure_ascii=False).encode())
        f"{flat}{text}{key}".encode()
    except UnicodeEncodeError:
        msg = "a text has half of a surrogate pair"
        raise bad(msg) from None
    if size > MAX_EVENT_DATA_BYTES:
        msg = f"data has at most {MAX_EVENT_DATA_BYTES // 1024} KiB of JSON"
        raise InboxError("too_large", msg)
    return Event(inbox, flat, fields, key, merge)


class Inbox:
    """The inbox service. ``publish`` gets (agent ID, action) for each
    change, so the chat and Inspect read again."""

    def __init__(self, db: Database, publish: Publish | None = None) -> None:
        self._db = db
        self._publish = publish
        self._checks = asyncio.Semaphore(2)
        self._agent_checks = weakref.WeakValueDictionary[str, asyncio.Lock]()
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)
        # Gets (room ID, agent ID) when an item of a room comes or ends
        # (``RoomService.activity``).
        self.room_changed: Callable[[str, str], None] | None = None
        # A change signal and the open long polls for each (agent, inbox): a
        # new or changed item wakes the long polls of its inbox. A signal is
        # there only while a long poll is open.
        self._signals: dict[tuple[str, str], asyncio.Event] = {}
        self._polls: dict[tuple[str, str], int] = {}
        # The last read of each inbox by agent, and the time at which the
        # channel of the agent opened. Only in memory: a write for each read
        # costs too much, and a new start of the app gives each agent time to
        # come back.
        self._read_at: dict[str, dict[str, datetime]] = {}
        self._opened_at: dict[str, datetime] = {}
        # The last end or renewal of an item of each inbox. An agent can work
        # for a long time, and it reads again only after the end.
        self._worked_at: dict[str, dict[str, datetime]] = {}
        # The times of the adds of each agent in the last minute. Only the
        # database thread uses it.
        self._adds: dict[str, deque[float]] = {}
        # The bytes of the events that each agent added since the last
        # ``excess_events``. An agent with no entry gets one at its next add.
        self._grown: dict[str, int] = {}
        # The invocations that wait for the end of an item, by its trace ID: the number
        # of a queued item can change (``_renumber``).
        self._waiters: dict[str, list[asyncio.Future[Ended]]] = {}

    # ------------------------------------------------------------ signals

    def opened(self, agent_id: str) -> None:
        """The channel of the agent opened: it can read from now on."""
        self._opened_at[agent_id] = self.now()

    def opened_at(self, agent_id: str) -> datetime | None:
        """The time at which the channel of the agent opened, or ``None``."""
        return self._opened_at.get(agent_id)

    def last_read(self, agent_id: str, inbox: str = DEFAULT_INBOX) -> datetime | None:
        """The time of the last read of the inbox since the start of the app. An
        open long poll is a read that goes on, so it gives the time of now."""
        if (agent_id, inbox) in self._polls:
            return self.now()
        return self._read_at.get(agent_id, {}).get(inbox)

    def quiet_since(self, agent_id: str, inbox: str = DEFAULT_INBOX) -> datetime | None:
        """The time since which the agent could read this inbox and did not, or
        ``None`` when its channel is not open yet. The reader has no time to
        read before it ends its item. The work on another inbox does not count:
        another program can do it."""
        opened = self._opened_at.get(agent_id)
        if opened is None:
            return None
        return max(
            opened,
            self.last_read(agent_id, inbox) or opened,
            self._worked_at.get(agent_id, {}).get(inbox, opened),
        )

    def _note(
        self, times: dict[str, dict[str, datetime]], agent_id: str, inbox: str
    ) -> None:
        """Set the time of an inbox to now, and forget the oldest name past
        ``MAX_KNOWN_INBOXES``, but never ``default``."""
        known = times.setdefault(agent_id, {})
        known.pop(inbox, None)
        known[inbox] = self.now()
        if len(known) > MAX_KNOWN_INBOXES:
            del known[next(name for name in known if name != DEFAULT_INBOX)]

    def _signal(self, agent_id: str, inbox: str) -> None:
        event = self._signals.pop((agent_id, inbox), None)
        if event is not None:
            event.set()

    def _changed(
        self, agent_id: str, action: str, inboxes: Iterable[str] = (DEFAULT_INBOX,)
    ) -> None:
        for inbox in inboxes:
            self._signal(agent_id, inbox)
        if self._publish is not None:
            self._publish(agent_id, action)

    def added(self, agent_id: str, inbox: str = DEFAULT_INBOX) -> None:
        """Wake the readers of the inbox after an ``insert_item`` that a
        caller ran in its own transaction."""
        self._changed(agent_id, "added", (inbox,))

    def _room_item(self, item: Item) -> None:
        if item.kind in _ROOM_CHECKS and self.room_changed is not None:
            self.room_changed(item.data["room"]["id"], item.agent_id)

    def _ended(self, items: Sequence[Item]) -> None:
        for item in items:
            self._room_item(item)
            for future in self._waiters.pop(item.trace_id, []):
                if not future.done():
                    future.set_result(Ended.of(item))

    def wait_end(self, item: Item) -> asyncio.Future[Ended]:
        """A future that gets the end of ``item``. An item that ended
        already gives its end at once."""
        future: asyncio.Future[Ended] = asyncio.get_running_loop().create_future()
        if item.state in ENDED:
            future.set_result(Ended.of(item))
        else:
            self._waiters.setdefault(item.trace_id, []).append(future)
        return future

    async def watch(self, item: Item) -> asyncio.Future[Ended]:
        """``wait_end`` for an item that the caller read some time ago:
        after the waiter is in, read the state again. An item that ended in
        between then gives its end at once, so the waiter never waits for
        an end that came before it."""
        future = self.wait_end(item)
        if not future.done():
            latest = await self._db.run(
                lambda c: _item_with_trace(c, item.agent_id, item.trace_id)
            )
            if latest is not None and latest.state in ENDED:
                self._ended([latest])
        return future

    def forget(self, item: Item, future: asyncio.Future[Ended]) -> None:
        """Remove a waiter that stopped waiting (a cancelled invocation)."""
        found = self._waiters.get(item.trace_id)
        if found is not None and future in found:
            found.remove(future)
            if not found:
                self._waiters.pop(item.trace_id, None)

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
        over_limit: bool = False,
        inbox: str = DEFAULT_INBOX,
        merge: bool = True,
    ) -> Put:
        """Add one item. ``over_limit``: as ``insert_item``. A ``trigger``
        item with ``merge_key`` merges into a queued item with the same key, but
        not without ``merge``: later items can still merge into it.
        At the limit of waiting items, a trigger or peer item is dropped and
        counted (``Put.item`` is ``None``); each other kind raises
        ``InboxError`` ``inbox_full``."""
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
                    over_limit=over_limit,
                    inbox=inbox,
                    merge=merge,
                )

        put = await self._db.run(run)
        if put.item is None:
            _LOG.warning(
                "inbox %s of agent %s is full: dropped a %s item", inbox, agent_id, kind
            )
        else:
            self._changed(agent_id, "merged" if put.merged else "added", (inbox,))
            self._room_item(put.item)
        return put

    async def merge(  # noqa: PLR0913, PLR0917 - what names the waiting item
        self,
        agent_id: str,
        kind: str,
        data: Mapping[str, Any],
        merge_key: str,
        inbox: str = DEFAULT_INBOX,
        gone: Collection[str] = (),
    ) -> Item | None:
        """Merge ``data`` into the queued item with the same key, but not into one
        of the invocations ``gone``. ``None`` when no such item waits: nothing
        changed then."""
        stamp = iso(self.now())

        def run(conn: sqlite3.Connection) -> Item | None:
            with transaction(conn):
                return _merge(
                    conn, agent_id, inbox, kind, merge_key, dict(data), stamp, gone
                )

        item = await self._db.run(run)
        if item is not None:
            self._changed(agent_id, "merged", (inbox,))
        return item

    async def has_input_room(
        self, agent_id: str, inbox: str, merge_key: str | None
    ) -> bool:
        """True when the agent takes one more change of an input: it is below the
        limit of the waiting ones, or the change merges into one that waits."""

        def run(conn: sqlite3.Connection) -> bool:
            if waiting_inputs(conn, agent_id) < MAX_WAITING_INPUTS:
                return True
            return (
                merge_key is not None
                and _merge_target(conn, agent_id, inbox, "trigger", merge_key)
                is not None
            )

        return await self._db.run(run)

    async def add_event(self, agent_id: str, event: Event) -> Receipt:
        """Add an item for a program of the machine (``POST /inbox/items``).

        A key that an item of this inbox has already gives that item, in each
        state and before each limit: code can repeat an add after a crash. A
        limit raises ``InboxError`` (``rate_limited`` or ``inbox_full``), and
        the operator sees the hit (``limit_hits``)."""
        now = self.now()

        def run(conn: sqlite3.Connection) -> Receipt | InboxError:
            with transaction(conn):
                found = self._add_event(conn, agent_id, event, now)
                if isinstance(found, Receipt):
                    return found
                reason, message = found
                # Return the error: a raise here would undo the record.
                _note_hit(conn, agent_id, event.inbox, reason, now)
                code = "rate_limited" if reason == "rate_limited" else "inbox_full"
                return InboxError(code, message)

        found = await self._db.run(run)
        if isinstance(found, InboxError):
            raise found
        if found.merged or found.created:
            action = "merged" if found.merged else "added"
            self._changed(agent_id, action, (event.inbox,))
        await self._trim(agent_id)
        return found

    async def _trim(self, agent_id: str) -> None:
        """Keep the bound of the stored ended events, after ``TRIM_STEP`` bytes.
        Each event comes from an add or a resend, so a check there is enough. The
        caller waits for it, and other work of the database runs between two
        batches."""
        if self._grown.get(agent_id, TRIM_STEP) < TRIM_STEP:
            return
        self._grown[agent_id] = 0
        doomed = await self._db.run(lambda c: excess_events(c, agent_id))
        for start in range(0, len(doomed), TRIM_BATCH):
            batch = doomed[start : start + TRIM_BATCH]
            await self._db.run(partial(delete_items, row_ids=batch))
        if doomed:
            _LOG.warning(
                "the ended events of agent %s passed %d MiB: deleted the oldest %d",
                agent_id,
                MAX_ENDED_EVENT_BYTES // 1024**2,
                len(doomed),
            )

    def _add_event(
        self, conn: sqlite3.Connection, agent_id: str, event: Event, now: datetime
    ) -> Receipt | tuple[str, str]:
        """The receipt, or the limit that refuses the add and its text."""
        inbox = event.inbox
        if event.key is not None:
            row = conn.execute(
                "SELECT id FROM machine_inbox WHERE agent_id = ? AND inbox = ?"
                " AND item_key = ?",
                (agent_id, inbox, event.key),
            ).fetchone()
            if row is not None:
                return Receipt(item_id(int(row[0])), inbox, created=False)
        fast = self._too_fast(agent_id)
        if fast is not None:
            return fast
        if event.merge:
            merged = _merge(
                conn, agent_id, inbox, EVENT, event.name, event.body, iso(now)
            )
            if merged is not None:
                self._count_add(agent_id, event.body)
                return Receipt(merged.id, inbox, created=False, merged=True)
        full = _events_full(conn, agent_id, inbox)
        if full is not None:
            return full
        item = _insert(
            conn,
            {
                "agent_id": agent_id,
                "inbox": inbox,
                "kind": EVENT,
                "cause": MACHINE_CAUSE,
                "cause_text": event.name,
                "merge_key": event.name,
                "item_key": event.key,
            },
            _counted(event.body, iso(now)),
            now,
        )
        self._count_add(agent_id, event.body)
        return Receipt(item.id, inbox)

    def _too_fast(self, agent_id: str) -> tuple[str, str] | None:
        """The limit of the events in ``ADD_WINDOW_SECONDS``, and its text."""
        adds = self._adds.setdefault(agent_id, deque())
        while adds and adds[0] <= time.monotonic() - ADD_WINDOW_SECONDS:
            adds.popleft()
        if len(adds) < MAX_ADDS:
            return None
        return "rate_limited", (
            f"more than {MAX_ADDS} adds in {ADD_WINDOW_SECONDS:.0f} s"
        )

    def _count_add(self, agent_id: str, body: Mapping[str, Any]) -> None:
        """Count an event for ``_too_fast``, and its bytes for the next ``_trim``.
        A merge can put large data into a small item, so it counts as a new one."""
        self._adds.setdefault(agent_id, deque()).append(time.monotonic())
        if agent_id in self._grown:
            size = len(json_text.dumps(body, ensure_ascii=False).encode())
            self._grown[agent_id] += size + ROW_BYTES

    def _check_polls(self, agent_id: str, inbox: str) -> None:
        """Raise ``rate_limited`` when one more long poll passes a limit."""
        if self._polls.get((agent_id, inbox), 0) >= MAX_LONG_POLLS:
            msg = f"more than {MAX_LONG_POLLS} waiting reads of the inbox {inbox}"
            raise InboxError("rate_limited", msg)
        if inbox == DEFAULT_INBOX:
            return
        named = sum(
            count
            for (agent, name), count in self._polls.items()
            if agent == agent_id and name != DEFAULT_INBOX
        )
        if named >= MAX_NAMED_POLLS:
            msg = (
                f"more than {MAX_NAMED_POLLS} waiting reads of the inboxes other"
                f" than {DEFAULT_INBOX}"
            )
            raise InboxError("rate_limited", msg)

    async def read(  # noqa: PLR0913 - the query of a read
        self,
        agent_id: str,
        *,
        wait: float,
        limit: int,
        lease: int,
        alive: Callable[[], bool] = lambda: True,
        inbox: str = DEFAULT_INBOX,
        kind: str | None = None,
    ) -> Read:
        """Lease the oldest items of one inbox that are queued or whose lease
        ended. If set, ``kind`` selects the items to lease. The items of a planned
        shutdown come first. With none, wait at most
        ``wait`` seconds for one. Raise
        ``InboxError`` ``rate_limited`` past a limit of long polls.

        ``alive`` is false when nobody waits for the answer any more. The
        read then leases nothing: such an item would wait for the end of a
        lease that no reader holds."""
        loop = asyncio.get_running_loop()
        end = loop.time() + wait
        polling = wait > 0
        key = (agent_id, inbox)
        self._note(self._read_at, agent_id, inbox)
        if polling:
            self._check_polls(agent_id, inbox)
            self._polls[key] = self._polls.get(key, 0) + 1
        try:
            while True:
                if not alive():
                    return Read([], 0, 0)
                event = asyncio.Event()
                if polling:
                    event = self._signals.setdefault(key, event)
                found, failed, next_lease = await self._db.run(
                    lambda c: self._lease(c, agent_id, inbox, limit, lease, kind=kind)
                )
                if failed:
                    self._ended(failed)
                    self._changed(agent_id, "failed", (inbox,))
                if found.items:
                    self._changed(agent_id, "leased", (inbox,))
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
            self._note(self._read_at, agent_id, inbox)
            if polling:
                self._polls[key] -= 1
                if not self._polls[key]:
                    del self._polls[key]
                    self._signals.pop(key, None)

    def _lease(  # noqa: PLR0913 - the query of a read
        self,
        conn: sqlite3.Connection,
        agent_id: str,
        inbox: str,
        limit: int,
        lease: int,
        *,
        kind: str | None = None,
    ) -> tuple[Read, list[Item], float | None]:
        now_dt = self.now()
        now = iso(now_dt)
        until = iso(now_dt + timedelta(seconds=lease))
        with transaction(conn):
            rows = conn.execute(
                "SELECT id, attempt, kind,"
                " CASE WHEN kind IN ('room', 'room_news') THEN data END AS data"
                " FROM machine_inbox WHERE agent_id = ? AND inbox = ?"
                " AND (state = 'queued' OR (state = 'leased' AND lease_until <= ?))"
                " AND (deadline IS NULL OR deadline > ?)"
                " AND (? IS NULL OR kind = ?)"
                " ORDER BY kind != 'shutdown', id",
                (agent_id, inbox, now, now, kind, kind),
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
                refusal = _room_refusal(conn, agent_id, row)
                if refusal is not None:
                    # The news waits for an agent that is off. A mention has an
                    # invocation, and its caller must learn the end.
                    if row["kind"] != ROOM_NEWS or refusal[0] != "peer_off":
                        item = _end_refused(conn, agent_id, row, refusal, now)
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
                "SELECT COUNT(*) FROM machine_inbox WHERE agent_id = ? AND inbox = ?"
                " AND (state = 'queued' OR (state = 'leased' AND lease_until <= ?))",
                (agent_id, inbox, now),
            ).fetchone()[0]
            soonest = conn.execute(
                "SELECT MIN(lease_until) FROM machine_inbox WHERE agent_id = ?"
                " AND inbox = ? AND state = 'leased' AND lease_until > ?"
                " AND (? IS NULL OR kind = ?)",
                (agent_id, inbox, now, kind, kind),
            ).fetchone()[0]
            dropped = _drop_count(conn, agent_id, inbox, iso(now_dt - DROP_WINDOW))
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
        - An expired ``shutdown`` item is in ``acked``, and the ack changes nothing:
          the app ends such a notice while the agent works on it.
        - An item that the operator stopped is in ``acked`` too. The ack says that its
          turn is over: ``data.stop_confirmed_at`` gets the time.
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
                    if item.stopped:
                        acked.append(item.id)
                        if not item.stop_confirmed:
                            conn.execute(
                                "UPDATE machine_inbox SET data = json_set(data,"
                                " '$.stop_confirmed_at', ?) WHERE id = ?",
                                (now, item.row_id),
                            )
                            changed.append(item)
                        continue
                    if item.kind == SHUTDOWN and item.state == "expired":
                        acked.append(item.id)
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
            inboxes = {item.inbox for item in changed}
            for inbox in inboxes:
                self._note(self._worked_at, agent_id, inbox)
            self._ended(changed)
            self._changed(agent_id, "acked", inboxes)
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
        self._note(self._worked_at, agent_id, item.inbox)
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

        def current(conn: sqlite3.Connection) -> Item:
            now = iso(self.now())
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
            return item

        def validate(item: Item) -> str:
            found = problem(item, value)
            if found is not None:
                raise InboxError("bad_request", found)
            return json_text.dumps(value, ensure_ascii=False)

        # The schema belongs to the immutable invocation. Only the state
        # and deadline can change while the worker checks the value.
        # Leave a slot for another agent even when this agent has a queue.
        agent_check = self._agent_checks.setdefault(agent_id, asyncio.Lock())
        async with agent_check, self._checks:
            original = await self._db.run(current)
            text = await asyncio.to_thread(validate, original)

        def run(conn: sqlite3.Connection) -> Item:
            with transaction(conn):
                item = current(conn)
                now = iso(self.now())
                conn.execute(
                    "UPDATE machine_inbox SET state = 'acked', result = ?,"
                    " updated_at = ?, ended_at = ? WHERE id = ?",
                    (text, now, now, item.row_id),
                )
                after = _get(conn, agent_id, item.row_id)
                assert after is not None  # noqa: S101 - updated above
                return after

        item = await self._db.run(run)
        self._note(self._worked_at, agent_id, item.inbox)
        self._ended([item])
        self._changed(agent_id, "acked", (item.inbox,))
        return item

    async def end_lost_calls(self) -> None:
        """End the items of the calls whose caller waited when the last app run
        ended, and the items past their deadline. The app calls it before it opens a
        channel: the router ends the invocations a moment later."""
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE machine_inbox SET state = 'expired', updated_at = ?,"
                " ended_at = ?, data = json_set(data, '$.ended_by', 'cancel')"
                " WHERE state IN ('queued', 'leased') AND invocation_id IN ("
                "SELECT id FROM invocations WHERE caller_waits = 1"
                " AND status IN ('queued', 'running'))",
                (now, now),
            )

        await self._db.run(run)
        await self.sweep()

    async def cancel(
        self, agent_id: str, invocation_id: str, *, leased: bool = False
    ) -> Item | None:
        """End the ``queued`` item of a cancelled invocation as
        ``expired``, with ``data.ended_by`` ``cancel``: the agent never
        reads it. A leased item stays: the agent has it already. With
        ``leased`` it ends too, so it never comes back after its lease. Return
        the ended item, or ``None``."""
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> Item | None:
            with transaction(conn):
                row = conn.execute(
                    "UPDATE machine_inbox SET state = 'expired', updated_at = ?,"
                    " ended_at = ?, data = json_set(data, '$.ended_by', 'cancel')"
                    " WHERE agent_id = ? AND invocation_id = ?"
                    " AND (state = 'queued' OR (state = 'leased' AND ?)) RETURNING id",
                    (now, now, agent_id, invocation_id, leased),
                ).fetchone()
                return None if row is None else _get(conn, agent_id, int(row[0]))

        item = await self._db.run(run)
        if item is not None:
            self._ended([item])
            self._changed(agent_id, "ended", (item.inbox,))
        return item

    async def remove(
        self, agent_id: str, ident: str, *, person: Person | None = None
    ) -> Item:
        """Remove an item that waits for the agent (TASK-210.26): end it as
        ``expired`` with ``data.ended_by`` ``operator``. The row stays as the
        record: ``ended_at`` holds the time, and ``data.ended_by_user`` is
        the person of the session or null when the login is off.
        Raise ``InboxError``: ``not_found``,
        ``not_removable`` for an item that the agent needs, or ``conflict``
        for an item that the agent has already or that ended.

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
                    " '$.ended_by_user', json(?)) WHERE id = ?",
                    (
                        now,
                        now,
                        REMOVED,
                        None if person is None else json.dumps(person_fields(person)),
                        item.row_id,
                    ),
                )
                after = _get(conn, agent_id, item.row_id)
                assert after is not None  # noqa: S101 - updated above
                return after

        item = await self._db.run(run)
        _LOG.info("the operator removed inbox item %s of agent %s", item.id, agent_id)
        self._ended([item])
        self._changed(agent_id, "removed", (item.inbox,))
        return item

    def item_stopped(self, item: Item) -> None:
        """Tell the waiters about the stop of a turn (``Messages.stop_turn``)."""
        _LOG.info(
            "the operator stopped inbox item %s of agent %s", item.id, item.agent_id
        )
        self._ended([item])
        self._changed(item.agent_id, "stopped", (item.inbox,))

    async def resend(self, agent_id: str, ident: str) -> Item:
        """Send a failed item again (TASK-293.7): add a copy with the same data to
        the same inbox. The failed item stays as the record, and each of the two
        names the other. The files stay with the message that the agent got
        (``Files.prune``).

        The copy has no invocation, because the one of the failed item ended. It
        has no merge key, so its data stays the same. Raise ``InboxError``:
        ``not_found``, ``not_resendable`` for a kind that cannot go again,
        ``conflict`` for an item that did not fail or that went again already, the
        limit of a new item of its kind (``_resend_limit``), or the refusal of a
        room. The operator can then try again later."""
        now = self.now()

        def run(conn: sqlite3.Connection) -> Item:
            with transaction(conn):
                old = get_item(conn, agent_id, ident)
                if old is None:
                    raise InboxError("not_found", f"no inbox item {ident!r}")
                if old.no_resend is not None:
                    raise InboxError(*old.no_resend)
                refusal = self._resend_limit(conn, old)
                if refusal is not None:
                    raise InboxError(*refusal)
                new = insert_item(
                    conn,
                    agent_id,
                    old.kind,
                    old.cause,
                    old.cause_text,
                    old.data,
                    now=now,
                    inbox=old.inbox,
                    # ``_resend_limit`` has the limits of an event and an input.
                    over_limit=old.has_own_limit,
                ).item
                if new is None:
                    # The error also undoes the count of the dropped item.
                    raise InboxError("inbox_full", _full(old.inbox))
                conn.executemany(
                    "UPDATE machine_inbox SET resent_from = COALESCE(?, resent_from),"
                    " resent_as = COALESCE(?, resent_as) WHERE id = ?",
                    [(old.row_id, None, new.row_id), (None, new.row_id, old.row_id)],
                )
                after = _get(conn, agent_id, new.row_id)
                assert after is not None  # noqa: S101 - written above
                if old.kind == EVENT:
                    self._count_add(agent_id, old.data)
                return after

        item = await self._db.run(run)
        _LOG.info("the operator sent item %s of agent %s again", ident, agent_id)
        self._room_item(item)
        self._changed(agent_id, "added", (item.inbox,))
        if item.kind == EVENT:
            await self._trim(agent_id)
        return item

    def _resend_limit(
        self, conn: sqlite3.Connection, old: Item
    ) -> tuple[str, str] | None:
        """The limit that refuses one more event or change of an input: a code and
        a text. ``insert_item`` has the limit of each other kind."""
        if old.kind == EVENT:
            found = self._too_fast(old.agent_id) or _events_full(
                conn, old.agent_id, old.inbox
            )
            if found is None:
                return None
            code, text = found
            return "rate_limited" if code == "rate_limited" else "inbox_full", text
        if old.has_own_limit and waiting_inputs(conn, old.agent_id) >= (
            MAX_WAITING_INPUTS
        ):
            return "inbox_full", (
                f"{MAX_WAITING_INPUTS} changes of inputs wait for the agent, the limit"
            )
        return None

    async def list_inboxes(self, agent_id: str) -> dict[str, Any]:
        """The body of ``GET /inboxes``."""
        now = self.now()
        found, more = await self._db.run(
            lambda c: inbox_list(c, agent_id, now, MAX_LISTED_INBOXES)
        )
        return {"inboxes": found, **({"more": more} if more else {})}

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
            inboxes = {i.inbox for i in ended if i.agent_id == agent_id}
            self._changed(agent_id, "ended", inboxes)
        for item in ended:
            _LOG.warning(
                "inbox item %s of agent %s %s", item.id, item.agent_id, item.state
            )


def _merge_target(  # noqa: PLR0913, PLR0917 - what names the waiting item
    conn: sqlite3.Connection,
    agent_id: str,
    inbox: str,
    kind: str,
    key: str,
    gone: Collection[str] = (),
) -> Item | None:
    """The queued item that a new item with the merge key ``key`` merges into."""
    rows = conn.execute(
        "SELECT * FROM machine_inbox WHERE agent_id = ? AND inbox = ? AND kind = ?"
        " AND merge_key = ? AND state = 'queued' AND item_key IS NULL"
        " ORDER BY id DESC",
        (agent_id, inbox, kind, key),
    )
    row = next((r for r in rows if r["invocation_id"] not in gone), None)
    return None if row is None else Item.from_row(row)


def _with_changes(old: Any, new: Any) -> Any:
    """The data of a merged input change (TASK-272). ``changes`` names the fields
    of both, so no changed field gets lost. Each value comes from the new ``value``:
    the agent can have changed a field since then, or have a spec without it. Each
    other field, the person too, comes from the newest change.

    The ``action`` of a light (TASK-275): the newest flash stays, because a person asked
    for it and nothing else shows it. The transition belongs to the newest change of the
    value, so a slow change that waits does not slow down a later one. The transition of
    a flash with no change of the value does not replace it."""
    if not isinstance(new, Mapping) or "changes" not in new:
        return new
    before = old if isinstance(old, Mapping) else {}
    names = {**(before.get("changes") or {}), **new["changes"]}
    value = new.get("value") or {}
    merged = {**new, "changes": {k: value[k] for k in names if k in value}}
    last = dict(new.get("action") or {})
    if before.get("changes") and not new["changes"]:
        last.pop("transition", None)
    action = {**(before.get("action") or {}), **last}
    if new["changes"] and "transition" not in last:
        action.pop("transition", None)
    return {**merged, "action": action} if action else merged


def _merge(  # noqa: PLR0913, PLR0917 - what names the waiting item
    conn: sqlite3.Connection,
    agent_id: str,
    inbox: str,
    kind: str,
    key: str,
    body: Mapping[str, Any],
    now: str,
    gone: Collection[str] = (),
) -> Item | None:
    """Merge a new trigger or event into the queued item of the same inbox and
    kind with the merge key ``key``. A leased item takes no merge. An item with
    a repeat key takes none too: its sender counts on its data."""
    old = _merge_target(conn, agent_id, inbox, kind, key, gone)
    if old is None:
        return None
    data = dict(old.data)
    for field in ("trigger", "data") if kind == "trigger" else ("text", "data"):
        data[field] = body.get(field)
    if kind == "trigger" and "input" in (body.get("trigger") or {}):
        data["data"] = _with_changes(old.data.get("data"), data["data"])
    data["count"] = int(data.get("count") or 1) + 1
    data["last_at"] = now
    conn.execute(
        "UPDATE machine_inbox SET data = ?, updated_at = ? WHERE id = ?",
        (json_text.dumps(data, ensure_ascii=False, default=str), now, old.row_id),
    )
    return _get(conn, agent_id, _renumber(conn, old))
