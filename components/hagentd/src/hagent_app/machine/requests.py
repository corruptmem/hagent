"""The harness requests of machine agents (design-machine section 5.10).

A **harness request** asks the outer shell for a permission: more HA scope,
egress hosts or the radio data (``request_kinds.py``). The agent makes it on
its channel. The operator decides it in the chat.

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
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, nullcontext, suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any

from hagent_app import json_text
from hagent_app.common.people import Person, person_fields, stored_fields
from hagent_app.machine.grants import HAView, RequestError
from hagent_app.machine.inbox import Inbox, InboxError, inbox_name, insert_item, iso
from hagent_app.machine.messages import APP_UNPIN, Messages, post_id
from hagent_app.machine.request_kinds import (
    CARD_KINDS,
    CardKind,
    LimitsRequest,
    parse_request,
)
from hagent_app.pins import store as pin_store
from hagent_app.storage.database import Database, transaction

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.machine.limit_grants import MachineView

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
LIMITS = LimitsRequest.name
# The end of the cause text of a decision, after ``RequestKind.label``.
_CAUSE_TEXT = {
    "approved": "approved",
    "partially_approved": "partly approved",
    "denied": "denied",
    "expired": "expired",
}


def request_id(ident: str) -> str:
    return PREFIX + ident


def parse_id(value: Any) -> str | None:
    """The row ID of a request ID, or ``None``."""
    found = _REQUEST_ID.fullmatch(value) if isinstance(value, str) else None
    return None if found is None else found[1]


def kind_of(row: sqlite3.Row) -> CardKind[Any]:
    """The kind of a stored request."""
    return CARD_KINDS[row["kind"]]


def is_change(row: sqlite3.Row) -> bool:
    """True if an approval writes something into HA."""
    return kind_of(row).writes


def access_of(row: sqlite3.Row) -> Any:
    """What a stored request asks for: the access of its kind."""
    return kind_of(row).load(json.loads(row["access"]))


def _decision_json(
    kind: CardKind[Any], decision: Mapping[str, Any] | None
) -> dict[str, Any] | None:
    """A stored decision with ``granted`` and ``not_granted`` in the current
    shape (``RequestKind.normal``)."""
    if decision is None:
        return None
    return {
        **decision,
        **stored_fields(decision),
        "granted": kind.normal(decision.get("granted")),
        "not_granted": kind.normal(decision.get("not_granted")),
    }


def request_json(row: sqlite3.Row) -> dict[str, Any]:
    """The request object of section 5.10. The field of the kind (``ha``,
    ``egress``, ``radio``, ``automations`` or ``change``) holds what the agent
    asks for. An HA request
    from before TASK-248.2 has ``level`` and a list of services; it comes
    back in the current shape."""
    kind = kind_of(row)
    undos = [
        {**u, **stored_fields(u), "decided": _decision_json(kind, u.get("decided"))}
        for u in json.loads(row["undos"])
    ]
    return {
        "id": request_id(row["id"]),
        "kind": row["kind"],
        "state": row["state"],
        "reason": row["reason"],
        kind.field: kind.normal(json.loads(row["access"])),
        "message_id": post_id(row["message_id"]),
        "inbox": row["inbox"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "decision": None
        if row["decision"] is None
        else _decision_json(kind, json.loads(row["decision"])),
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
    not_writing(row)
    return row


def not_writing(row: sqlite3.Row) -> None:
    """Raise ``conflict`` while the app writes the change to HA (TASK-290)."""
    if is_change(row) and access_of(row).started is not None:
        msg = (
            f"hagent waits for the answer of Home Assistant about the change "
            f"{request_id(row['id'])}. A person can end the wait on its card"
        )
        raise RequestError("conflict", msg)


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
    granted: Any = None,
    rest: Any = None,
    seen_version: int | None = None,
    extra: Mapping[str, Any] | None = None,
    item: bool = True,
) -> dict[str, Any]:
    """Write the decision or the expiry of an open request, in the
    transaction of the caller: the state, the unpin of the card and the
    ``request_decision`` item in the inbox of the request. The limit of
    waiting items never drops the item. ``granted`` and ``rest`` are accesses
    of the kind. ``seen_version`` is the definition version that an approval
    changed or left as it was. It orders an approval that saved no version
    (``version``). ``extra`` holds more facts for the decision and the item.
    With ``item`` false, the agent gets no item: it knows the result. The
    caller then calls ``Requests.ended``."""
    kind = kind_of(row)
    stamp = iso(now)
    agent_id = row["agent_id"]
    parts: dict[str, Any] = {
        "version": version,
        "granted": None if granted is None else kind.dump(granted),
        "not_granted": None if rest is None else kind.dump(rest),
    }
    who = person_fields(person)
    parts |= extra or {}
    decision = {"by": by, **who, "at": stamp, "note": note, **parts}
    close(conn, row, state, by, stamp, decision)
    conn.execute(
        "UPDATE machine_requests SET seen_version = ? WHERE id = ? AND agent_id = ?",
        (seen_version, row["id"], agent_id),
    )
    if item:
        insert_item(
            conn,
            agent_id,
            "request_decision",
            "request",
            f"{kind.label} {_CAUSE_TEXT[state]}",
            {
                "request_id": request_id(row["id"]),
                "kind": row["kind"],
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


def close(  # noqa: PLR0913, PLR0917 - one value for each column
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


def open_twin(  # noqa: PLR0913 - one value for each part of the search
    conn: sqlite3.Connection,
    agent_id: str,
    now: str,
    kind: CardKind[Any],
    access: Any,
    *,
    not_id: str | None = None,
) -> sqlite3.Row | None:
    """An open request of the agent of this kind for the same access, or
    ``None``. The check compares the current shape (``RequestKind.load``):
    an open row of the old form (``level`` and a list of services) matches a
    new request for the same parts."""
    rows: list[sqlite3.Row] = conn.execute(
        "SELECT * FROM machine_requests WHERE agent_id = ? AND kind = ?"
        " AND state = 'open' AND expires_at > ? AND id != ?"
        " ORDER BY created_at, id",
        (agent_id, kind.name, now, not_id or ""),
    ).fetchall()
    for found in rows:
        if kind.same(access_of(found), access):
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
    again: bool = True,
) -> dict[str, Any]:
    """Write the undo of the decision of ``row``, in the transaction of the
    caller. Before ``expires_at``, the request is open again: no decision,
    and a pin of the card. After it, an undone grant is ``revoked``, and an
    undone denial raises ``RequestError`` ``conflict``. ``taken`` holds what
    the undo took back and kept (``undo.Plan.to_json``), or ``None`` for a
    denial. With ``again`` false, the request does not open again."""
    stamp = iso(now)
    agent_id, ident = row["agent_id"], request_id(row["id"])
    kind, access = kind_of(row), access_of(row)
    same = open_twin(conn, agent_id, stamp, kind, access, not_id=row["id"])
    reopen = again and row["expires_at"] > stamp and same is None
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
        " updated_at = ?, seen_version = NULL"
        " WHERE id = ? AND agent_id = ? AND state = ?",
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
        title = kind.title(access)
        pin_store.pin(
            conn, agent_id, post_id(row["message_id"]), title, stamp, limit=False
        )
    return request_json(find(conn, agent_id, ident))


def insert_request(  # noqa: PLR0913 - one value for each part of the row
    conn: sqlite3.Connection,
    messages: Messages,
    agent_id: str,
    kind: CardKind[Any],
    access: Any,
    *,
    reason: str,
    inbox: str,
    text: str,
    traceparent: str | None,
    now: datetime,
) -> tuple[sqlite3.Row, str]:
    """Insert an open request with its card, in the transaction of the caller.
    Return the row and the pin ID. The caller checks the limits first, and
    then calls ``Messages.card_posted`` or ``card_changed``."""
    stamp, ident = iso(now), pin_store.new_id()
    post, pin_id = messages.insert_card(
        conn,
        agent_id,
        request_id(ident),
        text=text,
        title=kind.title(access),
        traceparent=traceparent,
        now=stamp,
    )
    conn.execute(
        "INSERT INTO machine_requests (id, agent_id, kind, state,"
        " reason, access, message_id, created_at, expires_at, updated_at,"
        " inbox) VALUES (?, ?, ?, 'open', ?, ?, ?, ?, ?, ?, ?)",
        (
            ident,
            agent_id,
            kind.name,
            reason,
            json_text.dumps(kind.dump(access)),
            post,
            stamp,
            iso(now + EXPIRY),
            stamp,
            inbox,
        ),
    )
    return find(conn, agent_id, request_id(ident)), pin_id


def set_access(conn: sqlite3.Connection, row: sqlite3.Row, access: Any) -> None:
    """Write the access of a request again, for example with ``started``."""
    conn.execute(
        "UPDATE machine_requests SET access = ? WHERE id = ? AND agent_id = ?",
        (json_text.dumps(kind_of(row).dump(access)), row["id"], row["agent_id"]),
    )


def parse_inbox(value: Any) -> str:
    """The inbox of the decision. Raise ``RequestError``."""
    try:
        return inbox_name(value)
    except InboxError as err:
        raise RequestError(err.code, err.message) from None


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
        # The machine of an agent, for a request for limits (TASK-301).
        self.machine: Callable[[str], Awaitable[MachineView | None]] | None = None
        # The lock of a decision on limits: an approval changes the machine before it
        # ends the request, so nothing else may end the request meanwhile. Raise
        # ``RequestError`` when it is not free for long.
        self.turn: Callable[[str], AbstractAsyncContextManager[None]] = lambda _agent: (
            nullcontext()
        )
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)

    async def view_of(self, agent_id: str, kind: CardKind[Any]) -> HAView:
        """The view for a request of ``kind``. A request for limits also needs the
        machine of the agent (TASK-301)."""
        view = self.view()
        if not kind.about_machine or self.machine is None:
            return view
        return replace(view, machine=await self.machine(agent_id))

    async def create(
        self, agent_id: str, body: Any, traceparent: str | None
    ) -> tuple[dict[str, Any], bool]:
        """``POST /requests``. Return the request and True for a new one.
        An open request with the same access comes back with False: it
        counts against no limit. It keeps its inbox: one request has one
        decision, which goes to one inbox.

        One transaction reads the definition, looks for the open request and
        inserts the new one. So a repeat during an approval finds the open
        request or the new access, never neither of them."""
        kind, reason, wanted = parse_request(body)
        inbox = parse_inbox(body.get("inbox"))
        view, now_dt = await self.view_of(agent_id, kind), self.now()
        now = iso(now_dt)

        def run(conn: sqlite3.Connection) -> tuple[dict[str, Any], str | None, str]:
            with transaction(conn):
                agent = self._reader.find(conn, agent_id)
                if agent is None:
                    raise RequestError("not_found", "the agent does not exist")
                access = kind.to_ask(wanted, kind.live(agent.definition, now_dt), view)
                if access is None:
                    raise RequestError("conflict", kind.held_text)
                same = open_twin(conn, agent_id, now, kind, access)
                if same is not None:
                    return {**request_json(same), **more(access)}, None, ""
                check_limits(conn, agent_id, now_dt)
                row, pin_id = insert_request(
                    conn,
                    self._messages,
                    agent_id,
                    kind,
                    access,
                    reason=reason,
                    inbox=inbox,
                    text=kind.card_text,
                    traceparent=traceparent,
                    now=now_dt,
                )
                found = {**request_json(row), **more(access)}
                return found, pin_id, kind.notice_title(access)

        def more(access: Any) -> dict[str, Any]:
            return kind.remarks(access, view)

        found, pin_id, notice = await self.db.run(run)
        if pin_id is None:
            return found, False
        await self._messages.card_posted(agent_id, found["message_id"], pin_id, notice)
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
                close(conn, row, "withdrawn", pin_store.AGENT_UNPIN, now, None)
                return request_json(find(conn, agent_id, ident))

        row = await self.db.run(lambda c: find(c, agent_id, ident))
        async with self.turn(agent_id) if row["kind"] == LIMITS else nullcontext():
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

        def machines(conn: sqlite3.Connection) -> list[str]:
            rows = conn.execute(
                "SELECT DISTINCT agent_id FROM machine_requests WHERE state = 'open'"
                " AND expires_at <= ? AND kind = ?",
                (iso(now_dt), LIMITS),
            )
            return [r[0] for r in rows]

        def run(
            conn: sqlite3.Connection, limits_of: str | None = None
        ) -> list[tuple[str, str]]:
            """The requests for limits of one agent, or all requests of other kinds."""
            with transaction(conn):
                rows = conn.execute(
                    "SELECT * FROM machine_requests WHERE state = 'open'"
                    " AND expires_at <= ?"
                    " AND CASE WHEN kind = ? THEN agent_id = ? ELSE ? IS NULL END"
                    # The app writes this change to HA now (TASK-290).
                    " AND json_extract(access, '$.started') IS NULL",
                    (iso(now_dt), LIMITS, limits_of, limits_of),
                ).fetchall()
                for row in rows:
                    end(
                        conn,
                        row,
                        "expired",
                        by=APP_UNPIN,
                        person=None,
                        now=now_dt,
                        note=kind_of(row).expired_note,
                    )
                return [(r["agent_id"], r["inbox"]) for r in rows]

        expired = await self.db.run(run)
        for agent_id in await self.db.run(machines):
            # A busy machine: the next round tries again.
            with suppress(RequestError):
                async with self.turn(agent_id):
                    expired += await self.db.run(partial(run, limits_of=agent_id))
        for agent_id, inbox in dict.fromkeys(expired):
            self.ended(agent_id, "expired", inbox)
        return len(expired)


def check_limits(conn: sqlite3.Connection, agent_id: str, now: datetime) -> None:
    """The runaway limits of the requests that a person decides. Raise
    ``rate_limited``."""
    count = conn.execute(
        "SELECT COUNT(*) FROM machine_requests WHERE agent_id = ? AND state = 'open'",
        (agent_id,),
    ).fetchone()[0]
    if count >= MAX_OPEN:
        msg = f"the agent has {MAX_OPEN} open requests, the limit"
        raise RequestError("rate_limited", msg)
    count = conn.execute(
        "SELECT COUNT(*) FROM machine_requests WHERE agent_id = ? AND created_at > ?"
        # A direct change of an automation has its own limit (TASK-290).
        " AND coalesce(json_extract(access, '$.direct'), 0) = 0",
        (agent_id, iso(now - NEW_WINDOW)),
    ).fetchone()[0]
    if count >= MAX_NEW:
        msg = f"the agent made {MAX_NEW} requests in 24 hours, the limit"
        raise RequestError("rate_limited", msg)
