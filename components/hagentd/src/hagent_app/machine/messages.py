"""The messages of machine agents (design-machine sections 5.7.1 to 5.7.5).

A machine agent posts **messages** to its operator chat through the
channel. Terms:

- **Message**: one agent message. It is a post of the pin store
  (``code_chat_posts``, ``pins/store.py``), so the pin functions of code
  agents work on it unchanged. ``machine_messages`` holds its other fields.
- **Draft**: a message in the state ``draft``. The agent adds text to it
  with ``PATCH``. The app closes a draft with no change for
  ``DRAFT_IDLE`` and each draft of a machine that stops: the state is then
  ``cut``.
- **Step**: a message of the kind ``step``: one line about the work of the
  agent, linked to a span of its trace.
- **Interim message**: a text that the agent wrote before more work of the same
  turn. It answers nothing and never counts as unread.
- **Question**: a message with ``choices``. The app pins it. It is open
  until the operator answers it, the agent withdraws it, or it expires.
- **Named people**: the people for whom a message is (``to``). Only they get
  its notice. This is no permission: all people read and answer each message.
- **App card**: a message of the app with the role ``app``: the card of a
  harness request (``requests.py``). The agent can read it, and cannot
  pin, unpin or change it.
- **Operator message**: a ``message`` or ``answer`` item of the inbox. A
  chat read shows it with ``role: operator``.

Each method takes the agent ID of the channel or of the route. Each
statement filters by it, so a message, a pin or an item of another agent
is ``not_found``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, Protocol
from weakref import WeakValueDictionary

from hagent_app import json_text
from hagent_app.common.inboxes import DEFAULT_INBOX
from hagent_app.common.outside import outside_note, program_fields
from hagent_app.common.people import Person, person_fields, stored_fields
from hagent_app.common.traces import touch
from hagent_app.machine import chat_reads, panels, views
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.inbox import Inbox, Item, insert_item, iso
from hagent_app.machine.live_texts import Grew, LiveTexts
from hagent_app.pins import store as pin_store
from hagent_app.pins.notify import Receiver
from hagent_app.storage import message_limits
from hagent_app.storage.database import Database, transaction

_LOG = logging.getLogger(__name__)

MAX_TEXT = 64_000
MAX_STEP = 200
MAX_KEY = 200
MAX_TITLE = pin_store.MAX_TITLE_CHARS
MAX_DRAFTS = 20
MAX_STEPS_PER_HOUR = 600
# As many text posts as steps, including drafts.
MAX_TEXTS_PER_HOUR = 600
# An interim text needs a free post below this number, so the answers have the rest.
MAX_INTERIM_PER_HOUR = 500
DRAFT_IDLE = timedelta(minutes=10)
MIN_EXPIRY = timedelta(minutes=1)
# The time from the clock of the caller to the check in the app.
EXPIRY_SLACK = timedelta(seconds=10)
MAX_EXPIRY = timedelta(days=30)
MIN_CHOICES = 2
MAX_CHOICES = 6
MAX_CHOICE_LABEL = 80
MAX_ATTACHMENTS = 10
MAX_ANSWER_TEXT = 2000
MAX_PEOPLE = 50
MAX_PERSON_ID = 100
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
# The pin owner of an unpin by the app (question expiry).
APP_UNPIN = "app"
AGENT_STARTED = "agent"
_CHOICE_ID = re.compile(r"[a-z0-9_-]{1,32}")
_POST_ID = re.compile(r"post-([0-9a-f]{32})")
_TRACEPARENT = re.compile(r"00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}")
_FILE_ID = re.compile(r"file-[0-9a-f]{32}")
NOTIFY = ("normal", "critical")
_CARD_PIN = (
    "the app owns the card and the pin of a harness request; withdraw the "
    "request with DELETE /requests/<id>"
)
QUESTION_FIELDS = ("title", "pin", "choices", "expires_at", "inbox", "notify", "to")


# ``notice_to`` of a notice whose receivers the app did not record.
UNKNOWN = "unknown"


class MessageError(Exception):
    """A refused message call, with a code of section 4.2."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class PinHooks(Protocol):
    """The pin parts that the messages use (``PinsComponent``)."""

    async def machine_notice(  # noqa: PLR0913 - one value for each part
        self,
        agent_id: str,
        *,
        pin_id: str | None,
        message_id: str,
        title: str,
        level: str,
        to: Sequence[Person] | None,
        done: Callable[[Sequence[Receiver]], Awaitable[None]] | None = None,
    ) -> str:
        """Send one notice, to the people ``to`` only, or with ``None`` to
        everyone. Return the notice state of section 5.7.1. When the
        state is ``sent`` or ``downgraded``, the send runs in the background,
        and ``done`` gets its receivers."""
        ...

    def pins_changed(self, agent_id: str, action: str) -> None:
        """Tell the link and the UI that the pins of the agent changed."""
        ...


type Publish = Callable[[str, str], None]


def post_id(ident: str) -> str:
    return pin_store.POST_PREFIX + ident


def parse_post(value: Any) -> str | None:
    """The row ID of a message ID, or ``None``."""
    if not isinstance(value, str):
        return None
    found = _POST_ID.fullmatch(value)
    return None if found is None else found[1]


def parse_traceparent(value: Any) -> tuple[str, str] | None:
    if not isinstance(value, str):
        return None
    found = _TRACEPARENT.fullmatch(value.strip().lower())
    if found is None or not int(found[1], 16) or not int(found[2], 16):
        # W3C trace context: an ID of zeros is invalid.
        return None
    return found[1], found[2]


# ------------------------------------------------------------ rows


def _row(conn: sqlite3.Connection, agent_id: str, ident: str) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT m.*, p.text, p.panel, p.view"
        " FROM machine_messages m JOIN code_chat_posts p"
        " ON p.id = m.id AND p.agent_id = m.agent_id"
        " WHERE m.id = ? AND m.agent_id = ?",
        (ident, agent_id),
    ).fetchone()
    return row


def _pin_of(
    conn: sqlite3.Connection, agent_id: str, message_id: str
) -> dict[str, Any] | None:
    """The open pin of a message, else its newest pin, or ``None``."""
    row = conn.execute(
        "SELECT id, unpinned_at FROM code_pins WHERE agent_id = ? AND message_id = ?"
        " ORDER BY unpinned_at IS NOT NULL, pinned_at DESC LIMIT 1",
        (agent_id, message_id),
    ).fetchone()
    if row is None:
        return None
    return {"id": row["id"], "open": row["unpinned_at"] is None}


def _answer_json(stored: str | None) -> dict[str, Any] | None:
    """The answer of a question. An old answer has no name."""
    if stored is None:
        return None
    answer = json.loads(stored)
    return {**answer, **stored_fields(answer)}


def message_json(
    conn: sqlite3.Connection, row: sqlite3.Row, *, include_panel: bool = True
) -> dict[str, Any]:
    """The message object of section 5.7.1."""
    ident = post_id(row["id"])
    choices = None if row["choices"] is None else json.loads(row["choices"])
    question = None
    if choices is not None:
        question = {
            "state": row["question_state"],
            "answer": _answer_json(row["answer"]),
            "inbox": row["inbox"],
        }
    trace = None
    if row["trace_id"] is not None:
        trace = {"trace_id": row["trace_id"], "span_id": row["span_id"]}
    # The card of a harness request is a message of the app (TASK-210.17).
    card = {} if row["request_id"] is None else {"request_id": row["request_id"]}
    return {
        "id": ident,
        "role": "app" if card else "agent",
        **card,
        **(
            {"panel": json.loads(row["panel"])}
            if include_panel and row["panel"]
            else {}
        ),
        **({"view": views.summary(row["view"])} if row["view"] else {}),
        "kind": row["kind"],
        "text": row["text"],
        "state": row["state"],
        "interim": bool(row["interim"]),
        # The revision of the text (TASK-310), 0 when the app has none in memory. An
        # older app has no such field.
        **({"live": 0} if row["state"] == "draft" else {}),
        "title": row["title"],
        "in_reply_to": row["in_reply_to"],
        "started_by": row["started_by"],
        "to": None if row["addressed_to"] is None else json.loads(row["addressed_to"]),
        "choices": choices,
        "question": question,
        "pin": _pin_of(conn, row["agent_id"], ident),
        "notify": row["notify"],
        "notice": row["notice"],
        "expires_at": row["expires_at"],
        "trace": trace,
        "attachments": files_of(conn, row["agent_id"], json.loads(row["attachments"])),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _people_of(row: sqlite3.Row) -> list[Person] | None:
    """The people that the message names. ``None``: it is for everyone."""
    if row["addressed_to"] is None:
        return None
    return [Person(p["id"], p["name"]) for p in json.loads(row["addressed_to"])]


def _notice_to(stored: str | None) -> Any:
    """The receivers of the notice, ``UNKNOWN``, or ``None``: no notice, or
    its send still runs."""
    return None if stored is None else json.loads(stored)


def files_of(
    conn: sqlite3.Connection, agent_id: str, ids: Sequence[str]
) -> list[dict[str, Any]]:
    """The file references of ``ids``, in their order."""
    found = []
    for ident in ids:
        row = conn.execute(
            "SELECT * FROM machine_files WHERE id = ? AND agent_id = ?",
            (str(ident).removeprefix("file-"), agent_id),
        ).fetchone()
        if row is not None:
            found.append(file_json(row))
    return found


def file_json(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": "file-" + row["id"],
        "name": row["name"],
        "size": int(row["size"]),
        "content_type": row["content_type"],
        "sha256": row["sha256"],
        "origin": row["origin"],
        "created_at": row["created_at"],
    }


def operator_json(item: inbox_rows.Item) -> dict[str, Any]:
    """An operator message, an answer, or a message of a connected program
    (role ``program``) as a message object of a chat read."""
    data = item.data
    sender = data.get("outside")
    if item.kind == "answer":
        choice = data.get("choice") or {}
        text = str(choice.get("label") or "")
        if data.get("text"):
            text = f"{text}\n\n{data['text']}" if text else str(data["text"])
        reply = data.get("message_id")
        extra: dict[str, Any] = {
            "answer": {"message_id": reply, "choice": choice, "text": data.get("text")}
        }
    else:
        text = str(data.get("text") or "")
        if sender is not None:
            text = text.removeprefix(outside_note(sender))
        quoted = data.get("in_reply_to")
        reply = quoted.get("id") if isinstance(quoted, Mapping) else None
        extra = {
            "options": data.get("options") or {},
            "attachments": data.get("attachments") or [],
        }
    return {
        "id": item.id,
        "role": "operator" if sender is None else "program",
        "kind": item.kind,
        "inbox": item.inbox,
        "text": text,
        "state": "final",
        "in_reply_to": reply,
        "item_state": item.state,
        **stored_fields(data),
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        **extra,
        **({} if sender is None else {"program": program_fields(sender)}),
    }


# The replies of a pin that ``GET /pins`` shows (``pins/store.py``): an SQL
# test of a row of ``code_pin_replies``.
_SEEN_REPLY = (
    "EXISTS (SELECT 1 FROM machine_inbox WHERE"  # noqa: S608 - fixed text
    f" invocation_id = code_pin_replies.invocation_id AND {inbox_rows.SEEN})"
)


def chat_rows(  # noqa: PLR0913 - the bounds of a page
    conn: sqlite3.Connection,
    agent_id: str,
    *,
    after: tuple[str, str] | None,
    before: tuple[str, str] | None,
    limit: int,
    newest_first: bool,
    for_agent: bool,
) -> list[dict[str, Any]]:
    """The chat of the agent: agent messages and operator messages, by
    (time, ID). ``after`` and ``before`` are (time, ID) bounds. ``for_agent``
    leaves out the operator messages that the agent did not get from its
    inbox: the operator can still remove them."""
    order = "DESC" if newest_first else "ASC"

    def page(*, posts: bool) -> list[sqlite3.Row]:
        if posts:
            sql = (
                "SELECT 'post' AS source, created_at AS at, 'post-' || id AS ident,"
                " id AS ref FROM machine_messages WHERE agent_id = ?"
            )
        else:
            sql = (
                "SELECT 'item' AS source, created_at AS at,"
                " printf('inbox-%020d', id) AS ident, id AS ref FROM machine_inbox"
                " WHERE agent_id = ? AND kind IN ('message', 'answer')"
            )
            if for_agent:
                sql += f" AND {inbox_rows.SEEN}"
        params: list[Any] = [agent_id]
        for bound, op in ((after, ">"), (before, "<")):
            if bound is None:
                continue
            at, ident = bound
            prefix, _, ref = ident.partition("-")
            if posts == (prefix == "post"):
                sql += f" AND (created_at, id) {op} (?, ?)"
                params.extend((at, ref if posts else min(int(ref), 2**63 - 1)))
            else:
                # At equal times every inbox ID sorts before every post ID.
                equal = "=" if posts == (op == ">") else ""
                sql += f" AND created_at {op}{equal} ?"
                params.append(at)
        sql += f" ORDER BY created_at {order}, id {order} LIMIT ?"
        return conn.execute(sql, [*params, limit]).fetchall()

    rows = page(posts=True) + page(posts=False)
    rows.sort(key=lambda r: (r["at"], r["ident"]), reverse=newest_first)
    del rows[limit:]
    item_ids = [int(r["ref"]) for r in rows if r["source"] == "item"]
    items = inbox_rows.operator_items(conn, agent_id, item_ids)
    found: list[dict[str, Any]] = []
    for r in rows:
        if r["source"] == "post":
            row = _row(conn, agent_id, r["ref"])
            if row is not None:
                entry = message_json(conn, row, include_panel=not for_agent)
                if not for_agent:
                    # The people and the services of HA: not for the agent.
                    entry["notice_to"] = _notice_to(row["notice_to"])
                entry["cursor"] = f"{r['at']}~{r['ident']}"
                found.append(entry)
        else:
            item = items.get(int(r["ref"]))
            if item is not None:
                entry = operator_json(item)
                entry["cursor"] = f"{r['at']}~{r['ident']}"
                found.append(entry)
    return found


def position(
    conn: sqlite3.Connection, agent_id: str, ident: str
) -> tuple[str, str] | None:
    """The (time, sort ID) of a message or of an item that the agent got, or
    ``None``."""
    post = parse_post(ident)
    if post is not None:
        row = conn.execute(
            "SELECT created_at FROM machine_messages WHERE id = ? AND agent_id = ?",
            (post, agent_id),
        ).fetchone()
        return None if row is None else (row[0], ident)
    item = inbox_rows.item_for_agent(conn, agent_id, ident)
    return None if item is None else (item.created_at, f"inbox-{item.row_id:020d}")


# ------------------------------------------------------------ checks


@dataclass(slots=True)
class Fields:
    """The checked fields of a post or of the final PATCH of a draft."""

    title: str | None = None
    pin: bool = False
    choices: list[dict[str, str]] | None = None
    expires_at: str | None = None
    # The inbox that gets the answer or the expiry of the question.
    inbox: str = DEFAULT_INBOX
    notify: str | None = None
    # The IDs of the people who get the notice. ``None``: everyone.
    to: list[str] | None = None
    # The people of ``to`` (``Messages._named``).
    people: list[Person] | None = None
    attachments: list[str] | None = None
    panel: str | None = None
    view: str | None = None


def _bad(message: str) -> MessageError:
    return MessageError("bad_request", message)


def _title(value: Any) -> str:
    if not isinstance(value, str):
        msg = "title must be text"
        raise _bad(msg)
    flat = " ".join(value.split())
    if not 1 <= len(flat) <= MAX_TITLE:
        msg = f"title must have 1 to {MAX_TITLE} characters"
        raise _bad(msg)
    return flat


def _choices(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list) or not MIN_CHOICES <= len(value) <= MAX_CHOICES:
        msg = f"choices must be a list of {MIN_CHOICES} to {MAX_CHOICES} choices"
        raise _bad(msg)
    found: list[dict[str, str]] = []
    for choice in value:
        if not isinstance(choice, dict) or set(choice) - {"id", "label"}:
            msg = "each choice is {id, label}"
            raise _bad(msg)
        ident, label = choice.get("id"), choice.get("label")
        if not isinstance(ident, str) or not _CHOICE_ID.fullmatch(ident):
            msg = "a choice id has 1 to 32 characters [a-z0-9_-]"
            raise _bad(msg)
        if not isinstance(label, str) or not 1 <= len(label) <= MAX_CHOICE_LABEL:
            msg = f"a choice label has 1 to {MAX_CHOICE_LABEL} characters"
            raise _bad(msg)
        found.append({"id": ident, "label": label})
    if len({c["id"] for c in found}) != len(found):
        msg = "the choice ids must be unique"
        raise _bad(msg)
    return found


def _expiry(value: Any, now: datetime) -> str:
    if not isinstance(value, str):
        msg = "expires_at must be a time"
        raise _bad(msg)
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        msg = "expires_at must be an ISO 8601 time"
        raise _bad(msg) from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    if not now + MIN_EXPIRY - EXPIRY_SLACK <= moment <= now + MAX_EXPIRY:
        msg = "expires_at must be 1 minute to 30 days after now"
        raise _bad(msg)
    return iso(moment)


def _question_fields(body: Mapping[str, Any], fields: Fields, now: datetime) -> None:
    """The choices of a question, its end and the inbox of its answer."""
    if body.get("choices") is not None:
        fields.choices = _choices(body["choices"])
        fields.pin = True
    for name in ("expires_at", "inbox"):
        if body.get(name) is not None and fields.choices is None:
            msg = f"{name} needs choices"
            raise _bad(msg)
    if body.get("expires_at") is not None:
        fields.expires_at = _expiry(body["expires_at"], now)
    try:
        fields.inbox = inbox_rows.inbox_name(body.get("inbox"))
    except inbox_rows.InboxError as err:
        raise MessageError(err.code, err.message) from None


def _to(value: Any) -> list[str]:
    """The person IDs of ``to``. An empty list is an error of the agent: it must
    not send to everyone."""
    if (
        not isinstance(value, list)
        or not 1 <= len(value) <= MAX_PEOPLE
        or not all(isinstance(p, str) and 1 <= len(p) <= MAX_PERSON_ID for p in value)
    ):
        msg = f"to must be a list of 1 to {MAX_PEOPLE} person IDs (GET /people)"
        raise _bad(msg)
    if len(set(value)) != len(value):
        msg = "the person IDs of to must be unique"
        raise _bad(msg)
    return list(value)


def check_fields(body: Mapping[str, Any], now: datetime) -> Fields:
    """The title, pin, question, notice and attachment fields of a body."""
    fields = Fields()
    if body.get("title") is not None:
        fields.title = _title(body["title"])
    pin = body.get("pin", False)
    if not isinstance(pin, bool):
        msg = "pin must be true or false"
        raise _bad(msg)
    fields.pin = pin
    _question_fields(body, fields, now)
    notify = body.get("notify")
    if notify is not None and notify not in NOTIFY:
        msg = "notify must be null, normal or critical"
        raise _bad(msg)
    fields.notify = notify
    if (fields.pin or fields.notify is not None) and fields.title is None:
        msg = "pin, choices and notify need a title"
        raise _bad(msg)
    if body.get("to") is not None:
        fields.to = _to(body["to"])
        if not fields.pin and fields.notify is None:
            msg = "to names who gets the notice: it needs notify, pin or choices"
            raise _bad(msg)
    attachments = body.get("attachments")
    if attachments is not None:
        if (
            not isinstance(attachments, list)
            or len(attachments) > MAX_ATTACHMENTS
            or not all(
                isinstance(a, str) and _FILE_ID.fullmatch(a) for a in attachments
            )
        ):
            msg = f"attachments must be a list of at most {MAX_ATTACHMENTS} file IDs"
            raise _bad(msg)
        if len(set(attachments)) != len(attachments):
            msg = "the attachments must be unique"
            raise _bad(msg)
        fields.attachments = list(attachments)
    return fields


def _check_attachments(
    conn: sqlite3.Connection, agent_id: str, ids: Sequence[str], origin: str
) -> None:
    for ident in ids:
        row = conn.execute(
            "SELECT origin, message_id FROM machine_files WHERE id = ?"
            " AND agent_id = ?",
            (ident.removeprefix("file-"), agent_id),
        ).fetchone()
        if row is None or row["origin"] != origin or row["message_id"] is not None:
            msg = f"{ident} is not an unused file of the {origin}"
            raise _bad(msg)


def attach(
    conn: sqlite3.Connection,
    agent_id: str,
    ids: Sequence[str],
    message_id: str,
    origin: str,
) -> None:
    """Mark the files as taken by a message (in a transaction)."""
    _check_attachments(conn, agent_id, ids, origin)
    for ident in ids:
        conn.execute(
            "UPDATE machine_files SET message_id = ? WHERE id = ? AND agent_id = ?",
            (message_id, ident.removeprefix("file-"), agent_id),
        )


# ------------------------------------------------------------ the service


@dataclass(frozen=True, slots=True)
class _Notice:
    message_id: str
    pin_id: str | None
    title: str
    level: str
    # The only people who get it. ``None``: everyone. No default, so that no
    # caller forgets the people of a message.
    to: list[Person] | None


async def _panel(body: Mapping[str, Any], *, allowed: bool) -> str | None:
    if "panel" not in body:
        return None
    if not allowed or body.get("choices") is not None:
        msg = "a panel needs a final text without choices"
        raise _bad(msg)
    try:
        return panels.encode(await asyncio.to_thread(panels.snapshot, body["panel"]))
    except panels.PanelError as err:
        raise MessageError(err.code, err.message) from None


def _save_panel(
    conn: sqlite3.Connection, agent: str, ident: str, text: str, encoded: str
) -> None:
    if not text.strip() or len(text) > MAX_TEXT:
        msg = f"a panel needs a summary of 1 to {MAX_TEXT} characters"
        raise _bad(msg)
    conn.execute(
        "UPDATE code_chat_posts SET panel=?, text=? WHERE agent_id=? AND id=?",
        (encoded, text, agent, ident),
    )


def _panel_row(conn: sqlite3.Connection, agent: str, ident: str) -> sqlite3.Row:
    key = parse_post(ident)
    row = _row(conn, agent, key) if key else None
    if row is None or not row["panel"]:
        raise MessageError("not_found", "no panel on this message")
    return row


def _check_revision(panel: dict[str, Any], revision: Any) -> None:
    if type(revision) is not int or panel["revision"] != revision:
        raise MessageError("conflict", "the panel changed")


class Messages:
    """The message service of the channel and of the management routes."""

    def __init__(  # noqa: PLR0913 - the services that it needs
        self,
        db: Database,
        inbox: Inbox,
        *,
        pins: Callable[[], PinHooks | None] = lambda: None,
        publish: Publish | None = None,
        people: Callable[[], Sequence[Person]] = tuple,
        grew: Grew | None = None,
        secrets: Callable[[], Iterable[str]] = tuple,
        view: Callable[[str, Any], Awaitable[str]] | None = None,
    ) -> None:
        self._db = db
        # The check of the view of a post (``Views.prepare``).
        self._check_view = view
        # One post of a view at a time for each agent and key.
        self._view_posts: WeakValueDictionary[tuple[str, str], asyncio.Lock] = (
            WeakValueDictionary()
        )
        self._inbox = inbox
        self._pins = pins
        self._publish = publish
        # The people that an agent can name.
        self.people = people
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)
        self._panel_edits: dict[str, deque[datetime]] = {}
        # The last change event of each draft: at most one each second.
        self._draft_events: dict[str, float] = {}
        self._draft_timers: dict[str, asyncio.TimerHandle] = {}
        self.live = LiveTexts(grew, secrets)

    def _changed(self, agent_id: str, action: str) -> None:
        if self._publish is not None:
            self._publish(agent_id, action)

    def _named(self, ids: Sequence[str] | None) -> list[Person] | None:
        """The people of ``to``. Raise ``person_not_found`` for an ID that is
        not in the list of the people. Call it before the app stores a part of
        the message."""
        if ids is None:
            return None
        known = {p.id: p for p in self.people()}
        for ident in ids:
            if ident not in known:
                msg = f"no person {ident!r}; GET /people lists the people"
                raise MessageError("person_not_found", msg)
        return [known[ident] for ident in ids]

    def _pins_changed(self, agent_id: str, action: str) -> None:
        hooks = self._pins()
        if hooks is not None:
            hooks.pins_changed(agent_id, action)

    async def _notices(self, agent_id: str, notices: Sequence[_Notice]) -> None:
        """Send the notices of final messages and store their state. A
        notice never fails the post."""
        hooks = self._pins()
        for notice in notices:
            state = "none"
            ident = parse_post(notice.message_id)
            stored = asyncio.Event()
            if hooks is not None:
                try:
                    state = await hooks.machine_notice(
                        agent_id,
                        pin_id=notice.pin_id,
                        message_id=notice.message_id,
                        title=notice.title,
                        level=notice.level,
                        to=notice.to,
                        done=partial(self._notice_done, agent_id, ident, stored),
                    )
                except Exception:
                    _LOG.exception("notice of message %s failed", notice.message_id)
            try:
                await self._db.run(
                    partial(_set_notice, agent_id=agent_id, ident=ident, state=state)
                )
            finally:
                stored.set()
            if state != "none":
                self._changed(agent_id, "notice")

    async def _notice_done(
        self,
        agent_id: str,
        ident: str | None,
        stored: asyncio.Event,
        receivers: Sequence[Receiver],
    ) -> None:
        """Store who got the notice of a message (section 5.7.5)."""
        # The chat must not show the receivers before the state.
        await stored.wait()
        value = json_text.dumps([asdict(r) for r in receivers])
        await self._db.run(
            lambda c: c.execute(
                "UPDATE machine_messages SET notice_to = ? WHERE id = ?"
                " AND agent_id = ?",
                (value, ident, agent_id),
            )
        )
        self._changed(agent_id, "notice")

    async def forget_sends(self) -> None:
        """Call it at the start: no send runs yet. A message whose notice has
        no result is older than the results, or the app stopped in its send."""
        await self._db.run(
            lambda c: c.execute(
                "UPDATE machine_messages SET notice_to = ? WHERE notice_to IS NULL"
                " AND notice IN ('sent', 'downgraded')",
                (json_text.dumps(UNKNOWN),),
            )
        )

    # ------------------------------------------------------------ post

    async def post(
        self, agent_id: str, body: Any, traceparent: str | None
    ) -> dict[str, Any]:
        """``POST /messages``."""
        return (await self.post_once(agent_id, body, traceparent))[0]

    async def post_once(
        self, agent_id: str, body: Any, traceparent: str | None
    ) -> tuple[dict[str, Any], bool]:
        """``POST /messages``: the message, and false when an earlier post with the
        same ``key`` made it."""
        if not isinstance(body, dict):
            msg = "the body must be a JSON object"
            raise _bad(msg)
        key = _message_key(body, text=body.get("kind", "text") == "text")
        if key is None or "view" not in body:
            return await self._post(agent_id, body, traceparent, key)
        # A retry must not need the server of the agent, and must not call its
        # tool again. So the key comes before the check of the view.
        lock = self._view_posts.setdefault((agent_id, key), asyncio.Lock())
        async with lock:
            known = await self._db.run(
                lambda c: (
                    None
                    if (row := _with_key(c, agent_id, key)) is None
                    else message_json(c, row)
                )
            )
            if known is not None:
                return self._with_live(agent_id, known), False
            return await self._post(agent_id, body, traceparent, key)

    async def _post(  # noqa: PLR0915 - the checks of section 5.7.2
        self,
        agent_id: str,
        body: Mapping[str, Any],
        traceparent: str | None,
        key: str | None,
    ) -> tuple[dict[str, Any], bool]:
        now_dt = self.now()
        now = iso(now_dt)
        kind = body.get("kind", "text")
        if kind not in ("text", "step"):
            msg = "kind must be text or step"
            raise _bad(msg)
        draft = body.get("draft", False)
        if not isinstance(draft, bool):
            msg = "draft must be true or false"
            raise _bad(msg)
        text = body.get("text", "" if draft else None)
        if not isinstance(text, str):
            msg = "text must be text"
            raise _bad(msg)
        fields = check_fields(body, now_dt)
        if kind == "step":
            _check_step(body, text, draft)
        elif not draft and not text:
            msg = f"text must have 1 to {MAX_TEXT} characters"
            raise _bad(msg)
        if len(text) > MAX_TEXT:
            msg = f"text has more than {MAX_TEXT} characters"
            raise MessageError("too_large", msg)
        if draft and any(body.get(k) not in (None, False) for k in QUESTION_FIELDS):
            msg = "a draft takes title, pin, choices, notify and to in its final PATCH"
            raise _bad(msg)
        interim = _interim(body, final=kind == "text" and not draft)
        fields.panel = await _panel(
            body, allowed=kind == "text" and not draft and not interim
        )
        fields.people = self._named(fields.to)
        fields.view = await self._view(
            agent_id, body, allowed=kind == "text" and not draft and not interim
        )
        trace = parse_traceparent(traceparent or body.get("traceparent"))
        in_reply_to = body.get("in_reply_to")
        started = body.get("started_by")
        ident = pin_store.new_id()

        def run(
            conn: sqlite3.Connection,
        ) -> tuple[dict[str, Any], _Notice | None, bool]:
            with transaction(conn):
                known = _with_key(conn, agent_id, key)
                if known is not None:
                    return message_json(conn, known), None, False
                _refuse_stopped(conn, agent_id, in_reply_to, started)
                reply = _reply_target(conn, agent_id, in_reply_to)
                origin = _started_by(conn, agent_id, started, trace)
                _limits(conn, agent_id, kind=kind, draft=draft, now_dt=now_dt)
                if interim:
                    _interim_limit(conn, agent_id, now_dt)
                if fields.pin and pin_store.open_count(conn, agent_id) >= (
                    pin_store.MAX_OPEN_PINS
                ):
                    raise MessageError("rate_limited", _pin_limit_text())
                invocation = _invocation_of(conn, agent_id, origin)
                conn.execute(
                    "INSERT INTO code_chat_posts (id, agent_id, turn_id,"
                    " invocation_id, origin, text, created_at)"
                    " VALUES (?, ?, NULL, ?, 'code', ?, ?)",
                    (ident, agent_id, invocation, text, now),
                )
                conn.execute(
                    "INSERT INTO machine_messages (id, agent_id, kind, state, title,"
                    " in_reply_to, started_by, trace_id, span_id, created_at,"
                    " updated_at, message_key, interim)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ident,
                        agent_id,
                        kind,
                        "draft" if draft else "final",
                        fields.title,
                        reply,
                        origin,
                        None if trace is None else trace[0],
                        None if trace is None else trace[1],
                        now,
                        now,
                        key,
                        interim,
                    ),
                )
                if trace is not None:
                    touch(conn, agent_id, trace[0], now_dt)
                notice = None
                if not draft:
                    notice = _finish(conn, agent_id, ident, fields, now)
                _space(conn, agent_id, ident)
                row = _row(conn, agent_id, ident)
                assert row is not None  # noqa: S101 - written above
                return message_json(conn, row), notice, True

        async with self.live.gate(agent_id):
            message, notice, created = await self._run(run)
            if created and draft:
                self.live.put(agent_id, message["id"], text)
        self._with_live(agent_id, message)
        if not created:
            return message, False
        self._changed(agent_id, "posted")
        if notice is not None:
            if notice.pin_id is not None:
                self._pins_changed(agent_id, "pinned")
            await self._notices(agent_id, [notice])
            return await self.get(agent_id, message["id"]), True
        return message, True

    async def _view(
        self, agent_id: str, body: Mapping[str, Any], *, allowed: bool
    ) -> str | None:
        if "view" not in body:
            return None
        if not allowed or body.get("choices") is not None or "panel" in body:
            msg = "a view needs a final text without choices and without a panel"
            raise _bad(msg)
        if self._check_view is None:
            msg = "views are not available"
            raise _bad(msg)
        try:
            return await self._check_view(agent_id, body["view"])
        except views.ViewError as err:
            raise MessageError(err.code, err.message) from None

    async def view(self, agent_id: str, ident: str) -> dict[str, Any] | None:
        """The whole stored view of a message of this agent."""
        key = parse_post(ident)
        if key is None:
            return None
        row = await self._db.run(lambda c: _row(c, agent_id, key))
        return None if row is None or not row["view"] else json.loads(row["view"])

    async def _run[R](self, fn: Callable[[sqlite3.Connection], R]) -> R:
        try:
            return await self._db.run(fn)
        except pin_store.PinError as err:
            code = "rate_limited" if err.code == "pin_limit" else err.code
            raise MessageError(code, err.message) from None

    async def patch(
        self, agent_id: str, ident: str, body: Any, traceparent: str | None = None
    ) -> dict[str, Any]:
        """``PATCH /messages/<id>``: extend or replace the text of a draft,
        and optionally make it final. A trace context replaces the one of
        the message. With only ``in_reply_to``, name a final message as the answer."""
        if not isinstance(body, dict):
            msg = "the body must be a JSON object"
            raise _bad(msg)
        if set(body) == {"in_reply_to"} and isinstance(body["in_reply_to"], str):
            return await self._name_answer(agent_id, ident, body["in_reply_to"])
        # Before the gate: the server of the agent can be slow.
        final = body.get("final") is True and body.get("interim") is not True
        if "view" in body:
            # A retry of a stored PATCH must not call the tool of the agent.
            await self._db.run(lambda c: _draft_row(c, agent_id, ident))
        view = await self._view(agent_id, body, allowed=final)
        async with self.live.gate(agent_id):
            if body.get("live") is not None:
                return await self._grow(agent_id, ident, body, traceparent)
            message, notice = await self._patch(
                agent_id, ident, body, traceparent, view
            )
        if notice is not None:
            if notice.pin_id is not None:
                self._pins_changed(agent_id, "pinned")
            await self._notices(agent_id, [notice])
            return await self.get(agent_id, ident)
        return self._with_live(agent_id, message)

    async def _name_answer(
        self, agent_id: str, ident: str, item_id: str
    ) -> dict[str, Any]:
        """Make a final message of the turn of ``item_id`` the answer to it. An item has
        one answer. A repeated call changes nothing."""

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            with transaction(conn):
                row_id = parse_post(ident)
                row = None if row_id is None else _row(conn, agent_id, row_id)
                if row is None:
                    raise MessageError("not_found", f"no message {ident!r}")
                if row["in_reply_to"] != item_id:
                    _refuse_stopped(conn, agent_id, item_id)
                    if (
                        row["kind"] != "text"
                        or row["state"] != "final"
                        or row["interim"]
                        or row["in_reply_to"] is not None
                        or row["started_by"] != item_id
                        or _has_answer(conn, agent_id, item_id)
                    ):
                        msg = f"the message {ident} cannot answer {item_id}"
                        raise MessageError("conflict", msg)
                    conn.execute(
                        "UPDATE machine_messages SET in_reply_to = ?"
                        " WHERE id = ? AND agent_id = ?",
                        (item_id, row["id"], agent_id),
                    )
                    row = _row(conn, agent_id, row["id"])
                    assert row is not None  # noqa: S101 - updated above
                return message_json(conn, row)

        message = await self._run(run)
        self._changed(agent_id, "posted")
        return message

    async def _patch(  # noqa: PLR0915 - the checks of section 5.7.2
        self,
        agent_id: str,
        ident: str,
        body: Mapping[str, Any],
        traceparent: str | None,
        view: str | None = None,
    ) -> tuple[dict[str, Any], _Notice | None]:
        """Write a change of a draft. The caller holds the gate."""
        trace = parse_traceparent(traceparent)
        append, whole = body.get("append"), body.get("text")
        if (append is None) == (whole is None):
            msg = "send append or text"
            raise _bad(msg)
        piece = append if append is not None else whole
        if not isinstance(piece, str):
            msg = "append and text must be text"
            raise _bad(msg)
        final = body.get("final", False)
        if not isinstance(final, bool):
            msg = "final must be true or false"
            raise _bad(msg)
        now_dt = self.now()
        now = iso(now_dt)
        fields = check_fields(body, now_dt) if final else Fields()
        if not final and any(body.get(k) not in (None, False) for k in QUESTION_FIELDS):
            msg = "title, pin, choices, notify and to go with final"
            raise _bad(msg)
        interim = _interim(body, final=final)
        # The agent wrote it before the end of its work, and its answer comes later.
        early = "in_reply_to" in body
        if early and (not final or body["in_reply_to"] is not None):
            msg = "in_reply_to can only become null, with final"
            raise _bad(msg)
        fields.panel = await _panel(body, allowed=final and not interim)
        fields.view = view
        fields.people = self._named(fields.to)
        live = self.live.get(agent_id, ident)

        def run(conn: sqlite3.Connection) -> tuple[dict[str, Any], _Notice | None]:
            with transaction(conn):
                row = _draft_row(conn, agent_id, ident)
                row_id = row["id"]
                before = row["text"] if live is None else live.text
                text = before + piece if append is not None else piece
                if len(text) > MAX_TEXT:
                    msg = f"the text would have more than {MAX_TEXT} characters"
                    raise MessageError("too_large", msg)
                if final and not text:
                    msg = "a final message needs text"
                    raise _bad(msg)
                if (
                    final
                    and fields.pin
                    and pin_store.open_count(conn, agent_id)
                    >= (pin_store.MAX_OPEN_PINS)
                ):
                    raise MessageError("rate_limited", _pin_limit_text())
                if interim:
                    _interim_limit(conn, agent_id, now_dt)
                if interim or early:
                    # The draft began as the answer, and it is none.
                    conn.execute(
                        "UPDATE machine_messages SET interim = ?, in_reply_to = NULL"
                        " WHERE id = ? AND agent_id = ?",
                        (interim, row_id, agent_id),
                    )
                conn.execute(
                    "UPDATE code_chat_posts SET text = ? WHERE id = ? AND agent_id = ?",
                    (text, row_id, agent_id),
                )
                conn.execute(
                    "UPDATE machine_messages SET state = ?, title = COALESCE(?, title),"
                    " updated_at = ? WHERE id = ? AND agent_id = ?",
                    (
                        "final" if final else "draft",
                        fields.title,
                        now,
                        row_id,
                        agent_id,
                    ),
                )
                if trace is not None:
                    conn.execute(
                        "UPDATE machine_messages SET trace_id = ?, span_id = ?"
                        " WHERE id = ? AND agent_id = ?",
                        (*trace, row_id, agent_id),
                    )
                    touch(conn, agent_id, trace[0], now_dt)
                notice = None
                if final:
                    notice = _finish(conn, agent_id, row_id, fields, now)
                _space(conn, agent_id, row_id)
                after = _row(conn, agent_id, row_id)
                assert after is not None  # noqa: S101 - updated above
                return message_json(conn, after), notice

        message, notice = await self._run(run)
        if final:
            self.live.end(ident)
        else:
            self.live.put(agent_id, ident, message["text"])
        self._draft_changed(agent_id, ident, final=final)
        return message, notice

    async def _grow(
        self,
        agent_id: str,
        ident: str,
        body: Mapping[str, Any],
        traceparent: str | None,
    ) -> dict[str, Any]:
        """``{"live": {"rev": r, "from": n, "text": "…"}}``: change the text with the
        revision r. From the character n on, it is this. The database gets it only each
        ``STORE_SECONDS``."""
        rev, start, part = _live_fields(body)
        live = self.live.get(agent_id, ident)
        if live is None:
            # The app started again, or the draft ended.
            found = await self.get(agent_id, ident)
            if found["state"] != "draft":
                msg = f"the message {ident} is {found['state']}, not a draft"
                raise MessageError("conflict", msg)
            if rev == 0:
                live = self.live.put(agent_id, ident, str(found["text"]))
                rev = live.rev
        if live is None or rev != live.rev or start > len(live.text):
            msg = "the text has another revision: read the message, then send it whole"
            raise MessageError("conflict", msg)
        text = live.text[:start] + part
        if len(text) > MAX_TEXT:
            msg = f"the text would have more than {MAX_TEXT} characters"
            raise MessageError("too_large", msg)
        if self.live.grow(ident, text):
            await self._patch(agent_id, ident, {"text": text}, traceparent)
        return {"id": ident, "state": "draft", "live": live.rev, "length": len(text)}

    def _with_live(self, agent_id: str, message: dict[str, Any]) -> dict[str, Any]:
        """A message of the database with the text of now, for its agent."""
        if message.get("state") == "draft":
            live = self.live.get(agent_id, message["id"])
            if live is not None:
                message["text"], message["live"] = live.text, live.rev
        return message

    def _draft_changed(self, agent_id: str, ident: str, *, final: bool) -> None:
        """A change event for a draft at most once each second (section
        5.7.2). The final change always goes out."""
        moment = self.now().timestamp()
        last = self._draft_events.get(ident)
        if not final and last is not None and moment - last < 1.0:
            if ident not in self._draft_timers:
                delay = min(1.0, 1.0 - (moment - last))
                self._draft_timers[ident] = asyncio.get_running_loop().call_later(
                    delay, self._flush_draft, agent_id, ident
                )
            return
        self._forget_draft(ident)
        if not final:
            self._draft_events[ident] = moment
        self._changed(agent_id, "draft")

    def _flush_draft(self, agent_id: str, ident: str) -> None:
        self._draft_timers.pop(ident, None)
        self._draft_events[ident] = self.now().timestamp()
        self._changed(agent_id, "draft")

    def _forget_draft(self, ident: str) -> None:
        self._draft_events.pop(ident, None)
        if timer := self._draft_timers.pop(ident, None):
            timer.cancel()

    # ------------------------------------------------------------ reads

    async def get(self, agent_id: str, ident: str) -> dict[str, Any]:
        row_id = parse_post(ident)

        def run(conn: sqlite3.Connection) -> dict[str, Any] | None:
            row = None if row_id is None else _row(conn, agent_id, row_id)
            return None if row is None else message_json(conn, row)

        found = await self._db.run(run)
        if found is None:
            raise MessageError("not_found", f"no message {ident!r}")
        return self._with_live(agent_id, found)

    async def read(
        self, agent_id: str, after: str | None, limit: int
    ) -> tuple[list[dict[str, Any]], str | None]:
        """``GET /messages``: the chat in time order, oldest first."""

        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            bound = None
            if after is not None:
                bound = position(conn, agent_id, after)
                if bound is None:
                    raise MessageError("not_found", f"no message {after!r}")
            return chat_rows(
                conn,
                agent_id,
                after=bound,
                before=None,
                limit=limit + 1,
                newest_first=False,
                for_agent=True,
            )

        rows = await self._db.run(run)
        more = len(rows) > limit
        rows = rows[:limit]
        for row in rows:
            row.pop("cursor", None)
            self._with_live(agent_id, row)
        return rows, rows[-1]["id"] if more and rows else None

    # ------------------------------------------------------------ pins

    async def edit_panel(
        self, agent_id: str, ident: str, method: str, body: Any
    ) -> dict[str, Any]:
        """Replace a panel, refresh its data or close it. Compare again at commit."""
        if not isinstance(body, dict):
            msg = "expected a panel edit"
            raise _bad(msg)
        # Bound validation work as well as successful chat changes.
        now = self.now()
        times = self._panel_edits.setdefault(agent_id, deque())
        while times and times[0] <= now - timedelta(minutes=1):
            times.popleft()
        if len(times) >= panels.LIMITS["edits_per_minute"]:
            raise MessageError("rate_limited", "too many panel edits")
        times.append(now)
        previous = await self.get(agent_id, ident)
        panel = previous.get("panel")
        if not panel:
            raise MessageError("not_found", "no panel on this message")
        _check_revision(panel, body.get("revision"))
        if panel["state"] == "closed":
            raise MessageError("conflict", "the panel is closed")
        text = body.get("text", previous["text"])
        if not isinstance(text, str):
            msg = "expected summary text"
            raise _bad(msg)
        try:
            updated = await asyncio.to_thread(panels.edit, panel, method, body)
        except panels.PanelError as err:
            raise MessageError(err.code, err.message) from None

        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            with transaction(conn):
                row = _panel_row(conn, agent_id, ident)
                if json.loads(row["panel"]) != panel:
                    raise MessageError("conflict", "the panel changed")
                _save_panel(conn, agent_id, row["id"], text, panels.encode(updated))
                conn.execute(
                    "UPDATE machine_messages SET updated_at=?"
                    " WHERE agent_id=? AND id=?",
                    (iso(self.now()), agent_id, row["id"]),
                )
                _space(conn, agent_id, row["id"])
                return message_json(conn, _panel_row(conn, agent_id, ident))

        message = await self._run(run)
        self._changed(agent_id, "panel")
        return message

    async def panel_action(
        self,
        agent_id: str,
        ident: str,
        body: Any,
        person: Person | None,
        *,
        enabled: bool,
    ) -> str:
        """One transaction for the receipt, the item and the state in chat."""
        if (
            not isinstance(body, dict)
            or set(body) != {"key", "revision", "data_revision", "action"}
            or type(body["revision"]) is not int
            or type(body["data_revision"]) is not int
        ):
            msg = "send key, revision, data_revision and action"
            raise _bad(msg)
        key = body["key"]
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", key):
            msg = "invalid action key"
            raise _bad(msg)
        who = person_fields(person)
        now = self.now()

        def run(conn: sqlite3.Connection) -> tuple[str, str | None]:
            with transaction(conn):
                row = _panel_row(conn, agent_id, ident)
                digest = panels.fingerprint(body)
                old = conn.execute(
                    "SELECT item_id,user_id,digest FROM panel_actions"
                    " WHERE post=? AND key=?",
                    (row["id"], key),
                ).fetchone()
                if old:
                    if old["user_id"] != who["user_id"] or old["digest"] != digest:
                        raise MessageError("conflict", "action key in use")
                    return old["item_id"], None
                if not enabled:
                    raise MessageError("agent_off", "the agent is turned off")
                panel = json.loads(row["panel"])
                _check_revision(panel, body["revision"])
                if panel["state"] != "open":
                    raise MessageError("conflict", "the panel is no longer open")
                count = conn.execute(
                    "SELECT COUNT(*) FROM panel_actions"
                    " WHERE agent_id=? AND created_at>?",
                    (agent_id, iso(now - timedelta(minutes=1))),
                ).fetchone()
                if count[0] >= panels.LIMITS["actions_per_minute"]:
                    raise MessageError("rate_limited", "too many panel actions")
                # Keep every retry key until its post goes, even for repeat panels.
                receipts = conn.execute(
                    "SELECT COUNT(*) FROM panel_actions WHERE agent_id=?", (agent_id,)
                ).fetchone()
                if receipts[0] >= panels.LIMITS["receipts_per_agent"]:
                    raise MessageError("rate_limited", "panel receipt limit reached")
                action, values, unchecked = panels.action_for(
                    panel, body["action"], body["data_revision"]
                )
                data = {
                    **who,
                    "message_id": ident,
                    "revision": panel["revision"],
                    "data_revision": body["data_revision"],
                    "current_data_revision": panel["data_revision"],
                    "unchecked_fields": unchecked,
                    "action": action,
                    "context_untrusted": True,
                }
                item = insert_item(
                    conn,
                    agent_id,
                    "panel_action",
                    "operator",
                    "Panel action",
                    data,
                    now=now,
                    inbox=panel["inbox"],
                ).item
                assert item is not None  # noqa: S101 - operator items never drop
                conn.execute(
                    "INSERT INTO panel_actions VALUES (?,?,?,?,?,?,?)",
                    (
                        row["id"],
                        agent_id,
                        key,
                        who["user_id"],
                        digest,
                        item.id,
                        iso(now),
                    ),
                )
                if panel["mode"] == "once":
                    panel["state"] = "sent"
                    panel["submission"] = {**who, "values": values}
                    _save_panel(
                        conn, agent_id, row["id"], row["text"], panels.encode(panel)
                    )
                return item.id, panel["inbox"]

        try:
            item_id, inbox = await self._run(run)
        except panels.PanelError as err:
            raise MessageError(err.code, err.message) from None
        if inbox:
            self._inbox.added(agent_id, inbox)
            self._changed(agent_id, "panel")
        return item_id

    async def pin(self, agent_id: str, ident: str, body: Any) -> dict[str, Any]:
        """``POST /messages/<id>/pin``."""
        if not isinstance(body, dict):
            msg = "the body must be a JSON object"
            raise _bad(msg)
        title = _title(body.get("title"))
        row_id = parse_post(ident)
        now = iso(self.now())

        def run(
            conn: sqlite3.Connection,
        ) -> tuple[str, bool, list[Person] | None]:
            with transaction(conn):
                row = None if row_id is None else _row(conn, agent_id, row_id)
                if row is None:
                    raise MessageError("not_found", f"no message {ident!r}")
                if row["request_id"] is not None:
                    raise MessageError("conflict", _CARD_PIN)
                if row["kind"] == "step":
                    msg = "a step cannot be pinned"
                    raise _bad(msg)
                if row["state"] != "final":
                    msg = f"the message {ident} is {row['state']}, not final"
                    raise MessageError("conflict", msg)
                pin_id, new = pin_store.pin(conn, agent_id, ident, title, now)
                return pin_id, new, _people_of(row)

        pin_id, new, people = await self._run(run)
        if new:
            self._pins_changed(agent_id, "pinned")
            self._changed(agent_id, "pinned")
            notice = _Notice(ident, pin_id, title, "normal", people)
            await self._notices(agent_id, [notice])
        return await self.get(agent_id, ident)

    async def withdraw(self, agent_id: str, ident: str) -> dict[str, Any]:
        """``DELETE /messages/<id>/question``."""
        row_id = parse_post(ident)
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                row = None if row_id is None else _row(conn, agent_id, row_id)
                if row is None or row_id is None:
                    raise MessageError("not_found", f"no message {ident!r}")
                if row["question_state"] != "open":
                    msg = f"the message {ident} has no open question"
                    raise MessageError("conflict", msg)
                _close_question(conn, agent_id, row_id, "withdrawn", now)
                _unpin_message(conn, agent_id, ident, pin_store.AGENT_UNPIN, now)

        await self._db.run(run)
        self._pins_changed(agent_id, "unpinned")
        self._changed(agent_id, "withdrawn")
        return await self.get(agent_id, ident)

    async def open_pins(self, agent_id: str) -> list[dict[str, Any]]:
        """``GET /pins``. A reply shows only when the agent got its item."""
        return await self._db.run(
            lambda c: pin_store.list_pins(
                c, agent_id, open_only=True, replies=_SEEN_REPLY
            )
        )

    async def unpin(self, agent_id: str, pin_id: str, by: str) -> bool:
        """Unpin a pin of the agent. The open question of the pin becomes
        ``withdrawn``. Return False when the pin was not open. The agent
        cannot unpin an app card. An operator unpin of a card removes only
        the pin: the request stays open (section 5.10)."""
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> bool:
            with transaction(conn):
                row = conn.execute(
                    "SELECT message_id FROM code_pins WHERE id = ? AND agent_id = ?",
                    (pin_id, agent_id),
                ).fetchone()
                if row is None:
                    raise MessageError("not_found", f"no pin {pin_id!r}")
                post = parse_post(row["message_id"])
                found = None if post is None else _row(conn, agent_id, post)
                if (
                    by == pin_store.AGENT_UNPIN
                    and found is not None
                    and found["request_id"] is not None
                ):
                    raise MessageError("conflict", _CARD_PIN)
                changed = pin_store.unpin(conn, agent_id, pin_id, by, now)
                if (
                    changed
                    and post is not None
                    and found is not None
                    and found["question_state"] == "open"
                ):
                    _close_question(conn, agent_id, post, "withdrawn", now)
                return changed

        changed = await self._run(run)
        if changed:
            self._pins_changed(agent_id, "unpinned")
            self._changed(agent_id, "unpinned")
        return changed

    # ------------------------------------------------------------ answers

    async def claim_answer(
        self,
        agent_id: str,
        ident: str,
        choice_id: Any,
        text: Any,
        *,
        person: Person | None,
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """Record the answer of the operator to an open question. Return the
        question message and the chosen choice. Raise ``MessageError``:
        ``not_found``, ``bad_request``, ``conflict`` or ``expired``."""
        row_id = parse_post(ident)
        if text is not None and (
            not isinstance(text, str) or len(text) > MAX_ANSWER_TEXT
        ):
            msg = f"text must be text of at most {MAX_ANSWER_TEXT} characters"
            raise _bad(msg)
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> tuple[dict[str, Any], dict[str, str]]:
            with transaction(conn):
                row = None if row_id is None else _row(conn, agent_id, row_id)
                if row is None or row_id is None or row["choices"] is None:
                    raise MessageError("not_found", f"no question {ident!r}")
                state = row["question_state"]
                if state == "expired" or (
                    state == "open"
                    and row["expires_at"] is not None
                    and row["expires_at"] <= now
                ):
                    raise MessageError("expired", "the question expired")
                if state != "open":
                    raise MessageError("conflict", f"the question is {state}")
                chosen = next(
                    (c for c in json.loads(row["choices"]) if c["id"] == choice_id),
                    None,
                )
                if chosen is None:
                    msg = "choice is not a choice of the question"
                    raise _bad(msg)
                answer = {
                    "choice": chosen["id"],
                    "text": text or None,
                    **person_fields(person),
                    "at": now,
                }
                conn.execute(
                    "UPDATE machine_messages SET question_state = 'answered',"
                    " answer = ?, updated_at = ? WHERE id = ? AND agent_id = ?",
                    (json_text.dumps(answer), now, row_id, agent_id),
                )
                after = _row(conn, agent_id, row_id)
                assert after is not None  # noqa: S101 - updated above
                return message_json(conn, after), chosen

        return await self._db.run(run)

    async def question_inbox(self, agent_id: str, ident: str) -> str:
        """The inbox that gets the answer of a question."""
        row_id = parse_post(ident)
        row = await self._db.run(
            lambda c: None if row_id is None else _row(c, agent_id, row_id)
        )
        return DEFAULT_INBOX if row is None else str(row["inbox"])

    async def unclaim_answer(self, agent_id: str, ident: str) -> None:
        """Open the question again: the chat refused the answer."""
        row_id = parse_post(ident)
        now = iso(self.now())
        await self._db.run(
            lambda c: _reopen(c, agent_id, row_id, now) if row_id else None
        )

    async def answered(
        self,
        agent_id: str,
        ident: str,
        invocation_id: str,
        text: str,
        *,
        person: Person | None,
    ) -> dict[str, Any]:
        """The chat took the answer: unpin the question by the operator and
        store the reply of the pin with the invocation ID."""
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                pin_id = pin_store.open_pin_of(conn, agent_id, ident)
                if pin_id is None:
                    return
                pin_store.add_reply(
                    conn,
                    agent_id,
                    pin_id,
                    invocation_id=invocation_id,
                    person=person,
                    text=text,
                    at=now,
                )
                pin_store.unpin(conn, agent_id, pin_id, "operator", now)

        await self._db.run(run)
        self._pins_changed(agent_id, "unpinned")
        self._changed(agent_id, "answered")
        return await self.get(agent_id, ident)

    async def operator_files(self, agent_id: str, ids: Any) -> list[dict[str, Any]]:
        """The references of the files of an operator message. Only unused
        operator files of the agent are valid (``bad_request``)."""
        if (
            not isinstance(ids, list)
            or len(ids) > MAX_ATTACHMENTS
            or not all(isinstance(a, str) and _FILE_ID.fullmatch(a) for a in ids)
            or len(set(ids)) != len(ids)
        ):
            msg = f"attachments must be a list of at most {MAX_ATTACHMENTS} file IDs"
            raise _bad(msg)

        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            _check_attachments(conn, agent_id, ids, "operator")
            return files_of(conn, agent_id, ids)

        return await self._db.run(run)

    async def attach_operator(
        self, agent_id: str, ids: Sequence[str], item_id: str
    ) -> None:
        """Mark the files of an operator message as taken by its item."""

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                attach(conn, agent_id, ids, item_id, "operator")

        await self._db.run(run)

    async def reply_text(self, agent_id: str, ident: str) -> str | None:
        """The text of the first final agent message with ``in_reply_to``
        the item ``ident``, or ``None`` (the reply of a chat invocation,
        section 7.1)."""
        row = await self._db.run(
            lambda c: c.execute(
                "SELECT p.text FROM machine_messages m JOIN code_chat_posts p"
                " ON p.id = m.id WHERE m.agent_id = ? AND m.in_reply_to = ?"
                " AND m.state = 'final' AND m.kind = 'text'"
                " ORDER BY m.updated_at, m.id LIMIT 1",
                (agent_id, ident),
            ).fetchone()
        )
        return None if row is None else str(row[0])

    # ------------------------------------------------------------ app cards

    @staticmethod
    def insert_card(  # noqa: PLR0913 - one value for each column
        conn: sqlite3.Connection,
        agent_id: str,
        request_id: str,
        *,
        text: str,
        title: str,
        traceparent: str | None,
        now: str,
    ) -> tuple[str, str]:
        """Post and pin the app card of a harness request, in the
        transaction of the caller. Return the row ID of the post and the
        pin ID. The pin can go over the pin limit of the agent, and does
        not count against it. The caller then calls ``card_posted``."""
        ident = pin_store.new_id()
        trace = parse_traceparent(traceparent)
        started = _started_by(conn, agent_id, None, trace)
        conn.execute(
            "INSERT INTO code_chat_posts (id, agent_id, turn_id, invocation_id,"
            " origin, text, created_at) VALUES (?, ?, NULL, ?, 'code', ?, ?)",
            (ident, agent_id, _invocation_of(conn, agent_id, started), text, now),
        )
        conn.execute(
            "INSERT INTO machine_messages (id, agent_id, kind, state, title,"
            " started_by, trace_id, span_id, request_id, created_at, updated_at)"
            " VALUES (?, ?, 'text', 'final', ?, ?, ?, ?, ?, ?, ?)",
            (
                ident,
                agent_id,
                title,
                started,
                None if trace is None else trace[0],
                None if trace is None else trace[1],
                request_id,
                now,
                now,
            ),
        )
        chat_reads.message_ended(conn, agent_id, ident, now)
        if trace is not None:
            touch(conn, agent_id, trace[0], datetime.fromisoformat(now))
        pin_id, _ = pin_store.pin(
            conn, agent_id, post_id(ident), title, now, limit=False
        )
        _space(conn, agent_id, ident)
        return ident, pin_id

    async def card_posted(
        self, agent_id: str, message_id: str, pin_id: str, title: str
    ) -> None:
        """Publish a new app card and send its one notice."""
        self.card_changed(agent_id, "request_posted")
        notice = _Notice(message_id, pin_id, title, "normal", None)
        await self._notices(agent_id, [notice])

    def card_changed(self, agent_id: str, action: str) -> None:
        """The request of a card changed: the chat and the pins read again."""
        self._pins_changed(agent_id, action)
        self._changed(agent_id, action)

    # ------------------------------------------------------------ upkeep

    async def cut_drafts(self, agent_id: str | None = None) -> int:
        """Close idle drafts (``DRAFT_IDLE``), or each draft of
        ``agent_id`` (a machine that stops)."""
        if agent_id is not None:
            return await self._cut(agent_id, None)
        idle = iso(self.now() - DRAFT_IDLE)
        agents = await self._db.run(
            lambda c: c.execute(
                "SELECT DISTINCT agent_id FROM machine_messages"
                " WHERE state = 'draft' AND updated_at <= ?",
                (idle,),
            ).fetchall()
        )
        return sum([await self._cut(row["agent_id"], idle) for row in agents])

    async def _cut(self, agent_id: str, idle: str | None) -> int:
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> list[str]:
            with transaction(conn):
                rows = conn.execute(
                    "UPDATE machine_messages SET state = 'cut', updated_at = ?"
                    " WHERE state = 'draft' AND agent_id = ?"
                    " AND updated_at <= COALESCE(?, updated_at) RETURNING id",
                    (now, agent_id, idle),
                ).fetchall()
                return _closed(conn, agent_id, rows, live, now)

        async with self.live.gate(agent_id):
            live = self.live.texts(agent_id)
            cut = await self._db.run(run)
            self._end_drafts(agent_id, cut)
        return len(cut)

    def _end_drafts(self, agent_id: str, cut: Sequence[str]) -> None:
        """A cut draft takes no more PATCH: its text and its rate entry go."""
        for row_id in cut:
            self._forget_draft(post_id(row_id))
            self.live.end(post_id(row_id))
        if cut:
            self._changed(agent_id, "cut")

    async def stop_turn(self, agent_id: str, ident: str, person: Person | None) -> Item:
        """Stop the turn of an inbox item (``inbox.stop_item``), and close its open
        drafts. The new state of the item, its drafts and ``answered`` belong
        together: a message of the turn arrives before all of them or never."""
        now = iso(self.now())

        def run(conn: sqlite3.Connection) -> tuple[Item, list[str]]:
            with transaction(conn):
                item = inbox_rows.stop_item(
                    conn,
                    agent_id,
                    ident,
                    person,
                    now,
                    partial(_has_answer, conn, agent_id),
                )
                rows = conn.execute(
                    "UPDATE machine_messages SET state = 'cut', updated_at = ?"
                    " WHERE state = 'draft' AND agent_id = ?"
                    " AND (in_reply_to = ? OR started_by = ?) RETURNING id",
                    (now, agent_id, item.id, item.id),
                ).fetchall()
                return item, _closed(conn, agent_id, rows, live, now)

        async with self.live.gate(agent_id):
            live = self.live.texts(agent_id)
            item, cut = await self._db.run(run)
            self._end_drafts(agent_id, cut)
        self._inbox.item_stopped(item)
        return item

    async def expire_questions(self) -> int:
        """Expire the open questions past ``expires_at``: unpin by the app
        and put a ``question_expired`` item into its inbox. The item goes
        in the same transaction as the expiry, so a stop between them never
        loses it. The limit of waiting items never drops it (5.7.6)."""
        now_dt = self.now()
        now = iso(now_dt)

        def run(conn: sqlite3.Connection) -> list[tuple[str, str]]:
            with transaction(conn):
                rows = conn.execute(
                    "SELECT id, agent_id, title, inbox FROM machine_messages"
                    " WHERE question_state = 'open' AND expires_at IS NOT NULL"
                    " AND expires_at <= ?",
                    (now,),
                ).fetchall()
                for row in rows:
                    agent_id, ident = row["agent_id"], post_id(row["id"])
                    _close_question(conn, agent_id, row["id"], "expired", now)
                    _unpin_message(conn, agent_id, ident, APP_UNPIN, now)
                    insert_item(
                        conn,
                        agent_id,
                        "question_expired",
                        "question",
                        f"Question expired: {row['title']}",
                        {"message_id": ident, "title": row["title"]},
                        now=now_dt,
                        over_limit=True,
                        inbox=row["inbox"],
                    )
                return [(r["agent_id"], r["inbox"]) for r in rows]

        expired = await self._db.run(run)
        for agent_id in dict.fromkeys(agent for agent, _ in expired):
            self._pins_changed(agent_id, "unpinned")
            self._changed(agent_id, "expired")
        for agent_id, inbox in dict.fromkeys(expired):
            self._inbox.added(agent_id, inbox)
        return len(expired)


# ------------------------------------------------------------ helpers


def _check_step(body: Mapping[str, Any], text: str, draft: bool) -> None:
    if draft:
        msg = "a step cannot be a draft"
        raise _bad(msg)
    for key in (*QUESTION_FIELDS, "attachments"):
        if body.get(key) not in (None, False, []):
            msg = f"a step cannot have {key}"
            raise _bad(msg)
    if "\n" in text or not 1 <= len(text) <= MAX_STEP:
        msg = f"a step is one line of 1 to {MAX_STEP} characters"
        raise _bad(msg)


def _limits(
    conn: sqlite3.Connection, agent_id: str, *, kind: str, draft: bool, now_dt: datetime
) -> None:
    if draft:
        count = conn.execute(
            "SELECT COUNT(*) FROM machine_messages WHERE agent_id = ?"
            " AND state = 'draft'",
            (agent_id,),
        ).fetchone()[0]
        if count >= MAX_DRAFTS:
            msg = f"the agent has {MAX_DRAFTS} open drafts, the limit"
            raise MessageError("rate_limited", msg)
    since = iso(now_dt - timedelta(hours=1))
    limit = MAX_STEPS_PER_HOUR if kind == "step" else MAX_TEXTS_PER_HOUR
    count = conn.execute(
        "SELECT COUNT(*) FROM machine_messages WHERE agent_id = ?"
        " AND kind = ? AND request_id IS NULL AND created_at > ?",
        (agent_id, kind, since),
    ).fetchone()[0]
    if count >= limit:
        msg = f"the agent posted {limit} {kind} messages in one hour"
        raise MessageError("rate_limited", msg)


def _interim(body: Mapping[str, Any], *, final: bool) -> bool:
    """The field ``interim`` of a post or of the final PATCH of a draft."""
    interim = body.get("interim", False)
    if not isinstance(interim, bool):
        msg = "interim must be true or false"
        raise _bad(msg)
    if not interim:
        return False
    if not final:
        msg = "only a final text message takes interim"
        raise _bad(msg)
    for key in ("in_reply_to", *QUESTION_FIELDS):
        if body.get(key) not in (None, False):
            msg = f"an interim message cannot have {key}"
            raise _bad(msg)
    return True


def _interim_limit(conn: sqlite3.Connection, agent_id: str, now_dt: datetime) -> None:
    """Keep the last posts of the hour for the answers."""
    count = conn.execute(
        "SELECT COUNT(*) FROM machine_messages WHERE agent_id = ?"
        " AND kind = 'text' AND request_id IS NULL AND created_at > ?",
        (agent_id, iso(now_dt - timedelta(hours=1))),
    ).fetchone()[0]
    if count >= MAX_INTERIM_PER_HOUR:
        msg = f"no interim message after {MAX_INTERIM_PER_HOUR} texts in one hour"
        raise MessageError("rate_limited", msg)


def _live_fields(body: Mapping[str, Any]) -> tuple[int, int, str]:
    """``rev``, ``from`` and ``text`` of a PATCH with ``live``."""
    given = body["live"]
    fields = given if isinstance(given, dict) and len(body) == 1 else {}
    rev, start, part = (fields.get(k) for k in ("rev", "from", "text"))
    if type(rev) is int and type(start) is int and isinstance(part, str) and start >= 0:
        return rev, start, part
    msg = 'live must be {"rev": a number, "from": a number, "text": a text}, alone'
    raise _bad(msg)


def _closed(
    conn: sqlite3.Connection,
    agent_id: str,
    rows: Sequence[sqlite3.Row],
    live: Mapping[str, str],
    now: str,
) -> list[str]:
    """Keep the texts of the drafts that end here, in the transaction of the caller."""
    for row in rows:
        text = live.get(post_id(row["id"]))
        if text is not None:
            conn.execute(
                "UPDATE code_chat_posts SET text = ? WHERE id = ?", (text, row["id"])
            )
        chat_reads.message_ended(conn, agent_id, row["id"], now)
    return [str(row["id"]) for row in rows]


def _space(conn: sqlite3.Connection, agent: str, ident: str) -> None:
    message_limits.trim_chat(conn, agent, ident)
    if message_limits.excess(conn, "chat", agent, message_limits.CHAT_BYTES) > 0:
        raise MessageError("rate_limited", "no space for this chat message")


def _message_key(body: Mapping[str, Any], *, text: bool) -> str | None:
    """The ``key`` of a post."""
    key = body.get("key")
    if key is None:
        return None
    if not isinstance(key, str) or not 1 <= len(key) <= MAX_KEY:
        msg = f"key must have 1 to {MAX_KEY} characters"
        raise _bad(msg)
    if not text:
        msg = "only a text message takes a key"
        raise _bad(msg)
    return key


def _draft_row(conn: sqlite3.Connection, agent_id: str, ident: str) -> sqlite3.Row:
    row_id = parse_post(ident)
    row = None if row_id is None else _row(conn, agent_id, row_id)
    if row is None:
        raise MessageError("not_found", f"no message {ident!r}")
    if row["state"] != "draft":
        msg = f"the message {ident} is {row['state']}, not a draft"
        raise MessageError("conflict", msg)
    return row


def _with_key(
    conn: sqlite3.Connection, agent_id: str, key: str | None
) -> sqlite3.Row | None:
    """The message that an earlier post with the same key made."""
    if key is None:
        return None
    found = conn.execute(
        "SELECT id FROM machine_messages WHERE agent_id = ? AND message_key = ?",
        (agent_id, key),
    ).fetchone()
    return None if found is None else _row(conn, agent_id, found["id"])


def _refuse_stopped(conn: sqlite3.Connection, agent_id: str, *named: Any) -> None:
    """Raise ``stopped`` for a message that names an item whose turn the operator
    stopped. A message with only the trace of the item goes on: a script of an earlier
    turn can still run in the background, and its news are not the answer."""
    for value in named:
        item = None if value is None else inbox_rows.get_item(conn, agent_id, value)
        if item is not None and item.stopped:
            raise MessageError("stopped", f"the operator stopped the turn of {value}")


def _has_answer(conn: sqlite3.Connection, agent_id: str, item_id: str) -> bool:
    found = conn.execute(
        "SELECT 1 FROM machine_messages WHERE agent_id = ? AND in_reply_to = ?"
        " AND kind = 'text' AND state = 'final' LIMIT 1",
        (agent_id, item_id),
    ).fetchone()
    return found is not None


def _reply_target(conn: sqlite3.Connection, agent_id: str, value: Any) -> str | None:
    if value is None:
        return None
    post = parse_post(value)
    if post is not None:
        if _row(conn, agent_id, post) is None:
            raise MessageError("not_found", f"no message {value!r}")
        return str(value)
    if inbox_rows.item_for_agent(conn, agent_id, str(value)) is None:
        raise MessageError("not_found", f"no message or inbox item {value!r}")
    return str(value)


def _started_by(
    conn: sqlite3.Connection,
    agent_id: str,
    value: Any,
    trace: tuple[str, str] | None,
) -> str:
    if value is None:
        if trace is not None:
            found = inbox_rows.item_of_trace(conn, agent_id, trace[0])
            if found and inbox_rows.item_for_agent(conn, agent_id, found):
                return found
        return AGENT_STARTED
    if value == AGENT_STARTED:
        return AGENT_STARTED
    if inbox_rows.item_for_agent(conn, agent_id, str(value)) is None:
        raise MessageError("not_found", f"no inbox item {value!r}")
    return str(value)


def _invocation_of(conn: sqlite3.Connection, agent_id: str, started: str) -> str | None:
    if started == AGENT_STARTED:
        return None
    item = inbox_rows.get_item(conn, agent_id, started)
    return None if item is None else item.invocation_id


def _finish(
    conn: sqlite3.Connection,
    agent_id: str,
    ident: str,
    fields: Fields,
    now: str,
) -> _Notice | None:
    """Make a message final: the question, the people, the pin and the
    attachments. Return the notice to send, or ``None``."""
    notice_title = fields.title
    if fields.panel:
        row = _row(conn, agent_id, ident)
        assert row is not None  # noqa: S101 - finalizing an existing post
        _save_panel(conn, agent_id, ident, row["text"], fields.panel)
        notice_title = " ".join(row["text"].split())[:MAX_TITLE]
    if fields.view:
        conn.execute(
            "UPDATE code_chat_posts SET view = ? WHERE id = ? AND agent_id = ?",
            (fields.view, ident, agent_id),
        )
    chat_reads.message_ended(conn, agent_id, ident, now)
    message_id = post_id(ident)
    if fields.choices is not None:
        conn.execute(
            "UPDATE machine_messages SET choices = ?, question_state = 'open',"
            " expires_at = ?, inbox = ? WHERE id = ? AND agent_id = ?",
            (
                json_text.dumps(fields.choices),
                fields.expires_at,
                fields.inbox,
                ident,
                agent_id,
            ),
        )
    if fields.notify is not None:
        conn.execute(
            "UPDATE machine_messages SET notify = ? WHERE id = ? AND agent_id = ?",
            (fields.notify, ident, agent_id),
        )
    if fields.people is not None:
        conn.execute(
            "UPDATE machine_messages SET addressed_to = ? WHERE id = ?"
            " AND agent_id = ?",
            (json_text.dumps([asdict(p) for p in fields.people]), ident, agent_id),
        )
    if fields.attachments:
        attach(conn, agent_id, fields.attachments, message_id, "agent")
        conn.execute(
            "UPDATE machine_messages SET attachments = ? WHERE id = ? AND agent_id = ?",
            (json_text.dumps(fields.attachments), ident, agent_id),
        )
    pin_id = None
    new = False
    if fields.pin:
        assert fields.title is not None  # noqa: S101 - check_fields needs it
        pin_id, new = pin_store.pin(conn, agent_id, message_id, fields.title, now)
    if (new or fields.notify is not None) and notice_title is not None:
        level = fields.notify or "normal"
        return _Notice(message_id, pin_id, notice_title, level, fields.people)
    return None


def _set_notice(
    conn: sqlite3.Connection, agent_id: str, ident: str | None, state: str
) -> None:
    if ident is None:
        return
    with transaction(conn):
        conn.execute(
            "UPDATE machine_messages SET notice = ? WHERE id = ? AND agent_id = ?",
            (state, ident, agent_id),
        )


def _close_question(
    conn: sqlite3.Connection, agent_id: str, ident: str, state: str, now: str
) -> None:
    conn.execute(
        "UPDATE machine_messages SET question_state = ?, updated_at = ?"
        " WHERE id = ? AND agent_id = ? AND question_state = 'open'",
        (state, now, ident, agent_id),
    )


def _reopen(conn: sqlite3.Connection, agent_id: str, ident: str, now: str) -> None:
    with transaction(conn):
        conn.execute(
            "UPDATE machine_messages SET question_state = 'open', answer = NULL,"
            " updated_at = ? WHERE id = ? AND agent_id = ?"
            " AND question_state = 'answered'",
            (now, ident, agent_id),
        )


def _unpin_message(
    conn: sqlite3.Connection, agent_id: str, message_id: str, by: str, now: str
) -> None:
    pin_id = pin_store.open_pin_of(conn, agent_id, message_id)
    if pin_id is not None:
        pin_store.unpin(conn, agent_id, pin_id, by, now)


def _pin_limit_text() -> str:
    return (
        f"the agent has {pin_store.MAX_OPEN_PINS} open pins, the limit;"
        " unpin a resolved pin first"
    )
