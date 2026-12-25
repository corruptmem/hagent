"""The harness requests of machine agents (design-machine section 5.10).

A **harness request** asks the outer shell for more HA scope. The agent
makes it on its channel. The operator decides it in the chat.

This module serves the channel. It creates, lists, reads, withdraws and
expires requests. It changes no definition, and it holds nothing that can:
``decisions.py`` approves and denies, and only the management API has it.
No function here calls HA. The check of the held parts uses the registry
snapshot that the app has in memory.

A new request posts an **app card** into the chat: an app message with a
pin. The text, the title and the notice are app text. The reason is text of
the agent and stays in the request object.

Each method takes the agent ID of the channel or of the route, and each
statement filters by it. So a request of another agent is ``not_found``.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from hagent_app import json_text
from hagent_app.common.people import Person, person_fields, stored_fields
from hagent_app.machine import grants
from hagent_app.machine.grants import Access, HAView, RequestError
from hagent_app.machine.inbox import Inbox, InboxError, inbox_name, insert_item, iso
from hagent_app.machine.messages import APP_UNPIN, Messages, post_id
from hagent_app.pins import store as pin_store
from hagent_app.storage.database import Database, transaction

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader

_LOG = logging.getLogger(__name__)

PREFIX = "req-"
_REQUEST_ID = re.compile(r"req-([0-9a-f]{32})")
# Runaway limits of section 6.
MAX_OPEN = 10
MAX_NEW = 30
NEW_WINDOW = timedelta(hours=24)
EXPIRY = timedelta(days=7)
MAX_LIST = 100
OPERATOR = "operator"
CARD_TEXT = (
    "The agent asks for more access to Home Assistant. "
    "Approve or deny the request in the chat of the agent."
)
_CAUSE_TEXT = {
    "approved": "HA access request approved",
    "partially_approved": "HA access request partly approved",
    "denied": "HA access request denied",
    "expired": "HA access request expired",
}


def request_id(ident: str) -> str:
    return PREFIX + ident


def parse_id(value: Any) -> str | None:
    """The row ID of a request ID, or ``None``."""
    found = _REQUEST_ID.fullmatch(value) if isinstance(value, str) else None
    return None if found is None else found[1]


def _decision_json(decision: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """A stored decision with ``granted`` and ``not_granted`` in the current
    shape (``grants.normal_json``)."""
    if decision is None:
        return None
    return {
        **decision,
        **stored_fields(decision),
        "granted": grants.normal_json(decision.get("granted")),
        "not_granted": grants.normal_json(decision.get("not_granted")),
    }


def request_json(row: sqlite3.Row) -> dict[str, Any]:
    """The request object of section 5.10. A request from before TASK-248.2
    has ``level`` and a list of services; it comes back in the current
    shape."""
    undos = [
        {**u, **stored_fields(u), "decided": _decision_json(u.get("decided"))}
        for u in json.loads(row["undos"])
    ]
    return {
        "id": request_id(row["id"]),
        "kind": row["kind"],
        "state": row["state"],
        "reason": row["reason"],
        "ha": grants.normal_json(json.loads(row["ha"])),
        "message_id": post_id(row["message_id"]),
        "inbox": row["inbox"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "decision": None
        if row["decision"] is None
        else _decision_json(json.loads(row["decision"])),
        "undos": undos,
    }


def find(conn: sqlite3.Connection, agent_id: str, ident: str) -> sqlite3.Row:
    """One request of the agent. Raise ``RequestError`` ``not_found``."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM machine_requests WHERE id = ? AND agent_id = ?",
        (parse_id(ident), agent_id),
    ).fetchone()
    if row is None:
        raise RequestError("not_found", f"no request {ident!r}")
    return row


def find_open(
    conn: sqlite3.Connection, agent_id: str, ident: str, now: str
) -> sqlite3.Row:
    """One open request of the agent. Raise ``RequestError``: ``not_found``,
    or ``conflict`` for a request that ended or whose time is over."""
    row = find(conn, agent_id, ident)
    if row["state"] != "open":
        raise RequestError("conflict", f"the request {ident} is {row['state']}")
    if row["expires_at"] <= now:
        raise RequestError("conflict", f"the request {ident} expired")
    return row


def of_card(
    conn: sqlite3.Connection, agent_id: str, ident: str
) -> dict[str, Any] | None:
    """The request of an app card, from the ``request_id`` of its message."""
    try:
        return request_json(find(conn, agent_id, ident))
    except RequestError:
        return None


def list_rows(
    conn: sqlite3.Connection, agent_id: str, *, open_only: bool
) -> list[dict[str, Any]]:
    """The requests of the agent, newest first."""
    rows = conn.execute(
        "SELECT * FROM machine_requests WHERE agent_id = ?"
        " AND (? = 0 OR state = 'open') ORDER BY created_at DESC, id LIMIT ?",
        (agent_id, int(open_only), MAX_LIST),
    ).fetchall()
    return [request_json(r) for r in rows]


def end(  # noqa: PLR0913 - one value for each part of the decision
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    state: str,
    *,
    by: str,
    person: Person | None,
    now: datetime,
    note: str | None = None,
    version: int | None = None,
    granted: Access | None = None,
    rest: Access | None = None,
) -> dict[str, Any]:
    """Write the decision or the expiry of an open request, in the
    transaction of the caller: the state, the unpin of the card and the
    ``request_decision`` item in the inbox of the request. The limit of
    waiting items never drops the item. The caller then calls ``Requests.ended``."""
    stamp = iso(now)
    agent_id = row["agent_id"]
    parts = {
        "version": version,
        "granted": None if granted is None else granted.to_json(),
        "not_granted": None if rest is None else rest.to_json(),
    }
    who = person_fields(person)
    decision = {"by": by, **who, "at": stamp, "note": note, **parts}
    _close(conn, row, state, by, stamp, decision)
    insert_item(
        conn,
        agent_id,
        "request_decision",
        "request",
        _CAUSE_TEXT[state],
        {
            "request_id": request_id(row["id"]),
            "decision": state,
            **who,
            "note": note,
            **parts,
        },
        now=now,
        over_limit=True,
        inbox=row["inbox"],
    )
    return request_json(find(conn, agent_id, request_id(row["id"])))


def _close(  # noqa: PLR0913, PLR0917 - one value for each column
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    state: str,
    by: str,
    stamp: str,
    decision: Mapping[str, Any] | None,
) -> None:
    agent_id = row["agent_id"]
    conn.execute(
        "UPDATE machine_requests SET state = ?, decision = ?, updated_at = ?"
        " WHERE id = ? AND agent_id = ? AND state = 'open'",
        (
            state,
            None if decision is None else json_text.dumps(decision, ensure_ascii=False),
            stamp,
            row["id"],
            agent_id,
        ),
    )
    pin_id = pin_store.open_pin_of(conn, agent_id, post_id(row["message_id"]))
    if pin_id is not None:
        pin_store.unpin(conn, agent_id, pin_id, by, stamp)


# The states that the operator can undo (TASK-210.42).
UNDOABLE = ("approved", "partially_approved", "denied")


def open_twin(
    conn: sqlite3.Connection,
    agent_id: str,
    now: str,
    ha: str,
    *,
    not_id: str | None = None,
) -> sqlite3.Row | None:
    """An open request of the agent for the same access as ``ha`` (the
    stored text), or ``None``. The check compares the current shape
    (``grants.normal_json``): an open row of the old form (``level`` and a
    list of services) matches a new request for the same parts."""
    wanted = grants.normal_json(json.loads(ha))
    rows: list[sqlite3.Row] = conn.execute(
        "SELECT * FROM machine_requests WHERE agent_id = ? AND state = 'open'"
        " AND expires_at > ? AND id != ? ORDER BY created_at, id",
        (agent_id, now, not_id or ""),
    ).fetchall()
    for found in rows:
        if grants.normal_json(json.loads(found["ha"])) == wanted:
            return found
    return None


def undo_row(  # noqa: PLR0913 - one value for each part of the undo
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    by: str,
    person: Person | None,
    now: datetime,
    version: int | None,
    taken: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Write the undo of the decision of ``row``, in the transaction of the
    caller. Before ``expires_at``, the request is open again: no decision,
    and a pin of the card. After it, an undone grant is ``revoked``, and an
    undone denial raises ``RequestError`` ``conflict``. ``taken`` holds what
    the undo took back and kept (``undo.Plan.to_json``), or ``None`` for a
    denial."""
    stamp = iso(now)
    agent_id, ident = row["agent_id"], request_id(row["id"])
    same = open_twin(conn, agent_id, stamp, row["ha"], not_id=row["id"])
    reopen = row["expires_at"] > stamp and same is None
    if not reopen and row["state"] == "denied":
        why = (
            "it expired"
            if same is None
            else f"{request_id(same['id'])} asks for the same"
        )
        raise RequestError("conflict", f"the request {ident} cannot open again: {why}")
    record = {
        "by": by,
        **person_fields(person),
        "at": stamp,
        "decision": row["state"],
        "decided": json.loads(row["decision"]),
        "version": version,
        **(dict(taken) if taken is not None else {"taken_back": [], "kept": []}),
    }
    undos = [*json.loads(row["undos"]), record]
    changed = conn.execute(
        "UPDATE machine_requests SET state = ?, decision = ?, undos = ?,"
        " updated_at = ? WHERE id = ? AND agent_id = ? AND state = ?",
        (
            "open" if reopen else "revoked",
            None if reopen else row["decision"],
            json_text.dumps(undos, ensure_ascii=False),
            stamp,
            row["id"],
            agent_id,
            row["state"],
        ),
    ).rowcount
    if changed != 1:
        raise RequestError("conflict", f"the decision on {ident} changed")
    if reopen:
        title = grants.title(Access.from_json(json.loads(row["ha"])))
        pin_store.pin(
            conn, agent_id, post_id(row["message_id"]), title, stamp, limit=False
        )
    return request_json(find(conn, agent_id, ident))


class Requests:
    """The request service of the channel. ``view`` gives what the app
    knows about HA now (``HAGateway.view``)."""

    def __init__(
        self,
        db: Database,
        reader: AgentReader,
        messages: Messages,
        inbox: Inbox,
        view: Callable[[], HAView],
    ) -> None:
        self.db = db
        self._reader = reader
        self._messages = messages
        self._inbox = inbox
        self.view = view
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)

    async def create(
        self, agent_id: str, body: Any, traceparent: str | None
    ) -> tuple[dict[str, Any], bool]:
        """``POST /requests``. Return the request and True for a new one.
        An open request with the same access comes back with False: it
        counts against no limit. It keeps its inbox: one request has one
        decision, which goes to one inbox."""
        reason, wanted = grants.parse_request(body)
        try:
            inbox = inbox_name(body.get("inbox"))
        except InboxError as err:
            raise RequestError(err.code, err.message) from None
        agent = await self._reader.get(agent_id)
        if agent is None:
            raise RequestError("not_found", "the agent does not exist")
        access = grants.without_held(wanted, agent.definition, self.view().snapshot)
        if access is None:
            raise RequestError("conflict", "the scope already holds it")
        grants.check_needs_scope(access, agent.definition)
        title = grants.title(access)
        ha = json_text.dumps(access.to_json())
        now_dt = self.now()
        now = iso(now_dt)
        ident = pin_store.new_id()

        def run(conn: sqlite3.Connection) -> tuple[dict[str, Any], str | None]:
            with transaction(conn):
                same = open_twin(conn, agent_id, now, ha)
                if same is not None:
                    return request_json(same), None
                _limits(conn, agent_id, now_dt)
                post, pin_id = self._messages.insert_card(
                    conn,
                    agent_id,
                    request_id(ident),
                    text=CARD_TEXT,
                    title=title,
                    traceparent=traceparent,
                    now=now,
                )
                conn.execute(
                    "INSERT INTO machine_requests (id, agent_id, kind, state,"
                    " reason, ha, message_id, created_at, expires_at, updated_at,"
                    " inbox) VALUES (?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ident,
                        agent_id,
                        grants.KIND,
                        reason,
                        ha,
                        post,
                        now,
                        iso(now_dt + EXPIRY),
                        now,
                        inbox,
                    ),
                )
                return request_json(find(conn, agent_id, request_id(ident))), pin_id

        found, pin_id = await self.db.run(run)
        if pin_id is None:
            return found, False
        await self._messages.card_posted(agent_id, found["message_id"], pin_id, title)
        return found, True

    async def get(self, agent_id: str, ident: str) -> dict[str, Any]:
        return await self.db.run(lambda c: request_json(find(c, agent_id, ident)))

    async def listed(self, agent_id: str, *, open_only: bool) -> list[dict[str, Any]]:
        return await self.db.run(lambda c: list_rows(c, agent_id, open_only=open_only))

    async def withdraw(self, agent_id: str, ident: str) -> dict[str, Any]:
        """``DELETE /requests/<id>``: the agent takes the request back. It
        gets no inbox item, because it ended the request itself."""
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            with transaction(conn):
                row = find_open(conn, agent_id, ident, now)
                _close(conn, row, "withdrawn", pin_store.AGENT_UNPIN, now, None)
                return request_json(find(conn, agent_id, ident))

        found = await self.db.run(run)
        self._messages.card_changed(agent_id, "request_withdrawn")
        return found

    def ended(self, agent_id: str, state: str, inbox: str) -> None:
        """Tell the chat, the pins and the waiting inbox reads about an
        ``end`` that the caller committed."""
        self._messages.card_changed(agent_id, f"request_{state}")
        self._inbox.added(agent_id, inbox)

    async def expire(self) -> int:
        """Expire the open requests past ``expires_at``."""
        now_dt = self.now()

        def run(conn: sqlite3.Connection) -> list[tuple[str, str]]:
            with transaction(conn):
                rows = conn.execute(
                    "SELECT * FROM machine_requests WHERE state = 'open'"
                    " AND expires_at <= ?",
                    (iso(now_dt),),
                ).fetchall()
                for row in rows:
                    end(conn, row, "expired", by=APP_UNPIN, person=None, now=now_dt)
                return [(r["agent_id"], r["inbox"]) for r in rows]

        expired = await self.db.run(run)
        for agent_id, inbox in dict.fromkeys(expired):
            self.ended(agent_id, "expired", inbox)
        return len(expired)


def _limits(conn: sqlite3.Connection, agent_id: str, now: datetime) -> None:
    count = conn.execute(
        "SELECT COUNT(*) FROM machine_requests WHERE agent_id = ? AND state = 'open'",
        (agent_id,),
    ).fetchone()[0]
    if count >= MAX_OPEN:
        msg = f"the agent has {MAX_OPEN} open requests, the limit"
        raise RequestError("rate_limited", msg)
    count = conn.execute(
        "SELECT COUNT(*) FROM machine_requests WHERE agent_id = ? AND created_at > ?",
        (agent_id, iso(now - NEW_WINDOW)),
    ).fetchone()[0]
    if count >= MAX_NEW:
        msg = f"the agent made {MAX_NEW} requests in 24 hours, the limit"
        raise RequestError("rate_limited", msg)
