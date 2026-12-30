"""The tables and the rules of the rooms (TASK-268.2, design section 7.8).

Terms:

- **Member**: an agent of a room. All people are in each room.
- **Mention**: the wake of one member by one message.
- **Grant**: a person added the agent. The grant permits the agent to talk with
  each member that joined before it.
- **Withheld message**: a message that a member must not read, because the
  sender and the member had no permission to talk.
- **Quiet**: only agents talked for a while (``QUIET_POSTS``). Then no message of
  an agent wakes an agent, until a person posts.

Two members have the **permission** to talk when the one that joined last has a
grant, or when the links between them hold in both directions.

Each function takes a connection and reads the agents and the links in it. So
the check and the write of one call are one transaction of the one database
thread, and no change comes between them.
"""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal

from hagent_app.agents import store as agent_store
from hagent_app.agents.models import Agent
from hagent_app.common.traces import utc_text
from hagent_app.peers.rules import list_refusal, sender_refusal
from hagent_app.peers.service import RATE_WINDOW, pair_count
from hagent_app.storage import message_limits
from hagent_app.storage.database import transaction

ROOM_PREFIX: Final = "room-"
MAX_NAME: Final = 120
MAX_TEXT: Final = 8000
MAX_MEMBERS: Final = 20
MAX_ID: Final = 64
# Runaway limits of one agent, far above normal use: the rooms that it makes in
# 24 hours, and its posts in one hour.
MAX_ROOMS: Final = 50
# Ten full days of room creation. A quarter GiB holds over 8,000 posts
# even at 8,000 four-byte characters each. Account at least 1 KiB per row.
MAX_OWNED = 500
ROOM_BYTES = 256 * 1024 * 1024
ROOM_WINDOW: Final = timedelta(hours=24)
MAX_POSTS: Final = 600
# The messages that a room keeps. The hourly limit counts mentions, so no
# message goes before its hour ends.
MAX_MESSAGES: Final = 10_000
RETENTION_DAYS: Final = 90
# The messages of agents in ``QUIET_WINDOW``, with no message of a person between
# them, that make a room quiet.
QUIET_POSTS: Final = 30
QUIET_WINDOW: Final = timedelta(hours=1)
DEFAULT_LIMIT: Final = 50
MAX_LIMIT: Final = 200

NOT_FOUND: Final = "no room of yours has this ID"

# The agents that one run read already: an agent has a large definition.
type Known = dict[str, Agent | None]
type Refusal = tuple[str, str]


class RoomError(Exception):
    """A refused call. ``code`` is stable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Sender:
    """Who acts in a room. ``id`` and ``name`` of a person are ``None`` when the
    login is off."""

    kind: Literal["agent", "person"]
    id: str | None
    name: str | None

    def to_json(self) -> dict[str, Any]:
        return {"kind": self.kind, "id": self.id, "name": self.name}


@dataclass(frozen=True, slots=True)
class Member:
    agent: Agent
    joined: int
    granted: bool


@dataclass(frozen=True, slots=True)
class Page:
    """One page of a history: the messages after a number, before a number, or
    the newest ones."""

    limit: int = DEFAULT_LIMIT
    before: int | None = None
    after: int | None = None


@dataclass(frozen=True, slots=True)
class Pending:
    """A mention that the router does not have yet."""

    room_id: str
    room_name: str
    message_id: int
    agent_id: str
    invocation_id: str
    sender: Sender
    text: str
    known: bool


@dataclass(frozen=True, slots=True)
class Posted:
    """A stored message. ``refused`` holds the mentions that made no row: the
    sender itself, and agents outside the room."""

    id: int
    refused: list[dict[str, Any]] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ---------------------------------------------------------------- input


def _clean(value: Any, what: str) -> str:
    if not isinstance(value, str):
        raise RoomError("bad_request", f"{what} must be a text")
    try:
        value.encode()
    except UnicodeEncodeError:
        msg = f"{what} has half of a surrogate pair"
        raise RoomError("bad_request", msg) from None
    return value


def checked_name(value: Any) -> str:
    name = " ".join(_clean(value, "name").split())
    if not 1 <= len(name) <= MAX_NAME:
        raise RoomError("bad_request", f"name must have 1 to {MAX_NAME} characters")
    return name


def checked_text(value: Any) -> str:
    text = _clean(value, "text")
    if not text.strip():
        raise RoomError("bad_request", "text is empty")
    if len(text) > MAX_TEXT:
        raise RoomError("bad_request", f"text has more than {MAX_TEXT} characters")
    return text


def checked_agents(value: Any, what: str) -> list[str]:
    """A list of agent IDs, each one once."""
    if value is None:
        return []
    if not isinstance(value, list) or not all(
        isinstance(v, str) and 1 <= len(v) <= MAX_ID and v.isascii() for v in value
    ):
        raise RoomError("bad_request", f"{what} must be a list of agent IDs")
    found = list(dict.fromkeys(value))
    if len(found) > MAX_MEMBERS:
        raise RoomError("bad_request", f"{what} has more than {MAX_MEMBERS} agents")
    return found


def checked_hears(value: Any) -> str:
    if value not in ("all", "mentions"):
        raise RoomError("bad_request", "hears must be all or mentions")
    return str(value)


def checked_number(value: str) -> int:
    """The number of a message in a path."""
    if _NUMBER.fullmatch(value) is None:
        raise RoomError("not_found", "the room has no message with this number")
    return int(value)


def checked_flag(value: Any, what: str) -> bool:
    if value is not None and not isinstance(value, bool):
        raise RoomError("bad_request", f"{what} must be true or false")
    return bool(value)


_NUMBER = re.compile(r"[0-9]{1,15}")


def checked_page(query: Mapping[str, str]) -> Page:
    """The page of a history query: ``limit``, and ``before`` or ``after``."""
    found: dict[str, int] = {}
    for name in ("limit", "before", "after"):
        raw = query.get(name)
        if raw is None:
            continue
        if _NUMBER.fullmatch(raw) is None:
            raise RoomError("bad_request", f"{name} must be a whole number")
        found[name] = int(raw)
    if "before" in found and "after" in found:
        raise RoomError("bad_request", "give before or after, not both")
    if not 1 <= found.get("limit", DEFAULT_LIMIT) <= MAX_LIMIT:
        raise RoomError("bad_request", f"limit must be 1 to {MAX_LIMIT}")
    return Page(**found)


def checked_fields(body: Any, *names: str) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise RoomError("bad_request", "the body must be an object")
    if unknown := sorted(set(body) - set(names)):
        raise RoomError("bad_request", f"unknown field {unknown[0]!r}")
    return body


# ---------------------------------------------------------------- rules


def _members(
    conn: sqlite3.Connection,
    room_id: str,
    only: Iterable[str] | None = None,
    known: Known | None = None,
) -> dict[str, Member]:
    """The members in the order of their joins: all, or the ones of ``only``. An
    agent that is in ``known`` is not read again."""
    known = {} if known is None else known
    found = {}
    for row in conn.execute(
        "SELECT * FROM room_members WHERE room_id = ? AND (? IS NULL"
        " OR agent_id IN (SELECT value FROM json_each(?))) ORDER BY joined",
        (room_id, *[None if only is None else json.dumps(list(only))] * 2),
    ).fetchall():
        agent_id = str(row["agent_id"])
        if agent_id not in known:
            known[agent_id] = agent_store.find_agent(conn, agent_id)
        agent = known[agent_id]
        if agent is not None:
            found[agent.id] = Member(agent, int(row["joined"]), bool(row["granted"]))
    return found


def _links_refusal(a: Agent, b: Agent) -> Refusal | None:
    """Why the links of two agents do not hold in both directions."""
    return list_refusal(a, b) or list_refusal(b, a)


def pair_refusal(a: Member, b: Member) -> Refusal | None:
    """Why two members have no permission to talk, or ``None``."""
    last = a if a.joined > b.joined else b
    return None if last.granted else _links_refusal(a.agent, b.agent)


def _room(conn: sqlite3.Connection, room_id: str) -> sqlite3.Row:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM rooms WHERE id = ?", (room_id,)
    ).fetchone()
    if row is None:
        raise RoomError("not_found", NOT_FOUND)
    return row


def _room_of(
    conn: sqlite3.Connection, room_id: str, agent_id: str | None
) -> sqlite3.Row:
    """The room for the agent, or for a person (``None``). An agent that is no
    member gets the error of an unknown room."""
    row = _room(conn, room_id)
    if agent_id is not None and not _is_member(conn, room_id, agent_id):
        raise RoomError("not_found", NOT_FOUND)
    return row


def _is_member(conn: sqlite3.Connection, room_id: str, agent_id: str) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM room_members WHERE room_id = ? AND agent_id = ?",
            (room_id, agent_id),
        ).fetchone()
        is not None
    )


def _acting(conn: sqlite3.Connection, agent_id: str) -> Agent:
    """The agent that acts, when it may talk to others now."""
    agent = agent_store.find_agent(conn, agent_id)
    refusal = sender_refusal(agent)
    if refusal is not None or agent is None:
        raise RoomError(*(refusal or ("peer_not_found", "no such agent")))
    return agent


def wake_refusal(
    conn: sqlite3.Connection, agent_id: str, data: Mapping[str, Any]
) -> Refusal | None:
    """Why the inbox item ``data`` of a mention must not reach ``agent_id`` now,
    or ``None``. The app asks it again before the item goes into the inbox and
    at its first read: a person can pause the room, remove a member or end a
    link while the item waits."""
    room = data.get("room")
    sender = data.get("sender")
    if not isinstance(room, Mapping) or not isinstance(sender, Mapping):
        return "not_member", "the item names no room"
    room_id = str(room.get("id"))
    row = conn.execute(
        "SELECT paused_at FROM rooms WHERE id = ?", (room_id,)
    ).fetchone()
    members = _members(conn, room_id, [agent_id, str(sender.get("id"))])
    me = members.get(agent_id)
    if row is None or me is None:
        return "not_member", "the agent is not in the room"
    if row["paused_at"] is not None:
        return "room_paused", "a person paused the room"
    if sender.get("kind") == "person":
        return None
    other = members.get(str(sender.get("id")))
    if other is None:
        return "not_member", "the sender is not in the room"
    return sender_refusal(other.agent) or pair_refusal(other, me)


# ---------------------------------------------------------------- rooms


def create(
    conn: sqlite3.Connection, by: Sender, name: str, agents: Sequence[str]
) -> str:
    """Make a room with its first members. A refusal of one agent makes no
    room."""
    room_id = ROOM_PREFIX + uuid.uuid4().hex
    now = _now()
    with transaction(conn):
        creator = None
        if by.kind == "agent":
            creator = _acting(conn, str(by.id))
            owned = conn.execute(
                "SELECT COUNT(*) FROM rooms WHERE creator_kind='agent' AND"
                " creator_id=? AND changed_at >= ?",
                (
                    creator.id,
                    (datetime.now(UTC) - timedelta(days=RETENTION_DAYS)).isoformat(),
                ),
            ).fetchone()[0]
            if owned >= MAX_OWNED:
                raise RoomError(
                    "room_limit",
                    f"Room limit reached ({MAX_OWNED} with changes in the last "
                    f"{RETENTION_DAYS} days). Use an existing room or ask a person "
                    "to delete an unused room.",
                )
            made = conn.execute(
                "SELECT COUNT(*) FROM rooms WHERE creator_kind = 'agent'"
                " AND creator_id = ? AND created_at >= ?",
                (creator.id, (datetime.now(UTC) - ROOM_WINDOW).isoformat()),
            ).fetchone()[0]
            if made >= MAX_ROOMS:
                msg = f"you made {made} rooms in the last 24 hours, the limit"
                raise RoomError("rate_limited", msg)
            by = Sender("agent", creator.id, creator.name)
        conn.execute(
            "INSERT INTO rooms (id, name, creator_kind, creator_id, creator_name,"
            " created_at, changed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (room_id, name, by.kind, by.id, by.name, now, now),
        )
        if creator is not None:
            _join(conn, room_id, creator.id, granted=False)
        for agent_id in agents:
            if creator is None:
                _grant(conn, room_id, agent_id)
            else:
                _invite(conn, room_id, creator, agent_id)
    return room_id


def _join(
    conn: sqlite3.Connection, room_id: str, agent_id: str, *, granted: bool
) -> None:
    now = _now()
    joined = conn.execute(
        "UPDATE rooms SET last_join = last_join + 1, changed_at = ? WHERE id = ?"
        " RETURNING last_join",
        (now, room_id),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO room_members (room_id, agent_id, joined, granted, added_at,"
        " heard) VALUES (?, ?, ?, ?, ?, (SELECT last_message FROM rooms WHERE id = ?))"
        " ON CONFLICT (room_id, agent_id) DO UPDATE SET"
        " joined = excluded.joined, granted = excluded.granted",
        (room_id, agent_id, joined, int(granted), now, room_id),
    )


def end_news(
    conn: sqlite3.Connection, agent_id: str, room_id: str | None = None
) -> list[dict[str, Any]]:
    """End the news of the agent that no read took, of one room or of all. Return
    the data of the items."""
    now = utc_text(datetime.now(UTC))
    return [
        json.loads(r[0])
        for r in conn.execute(
            "UPDATE machine_inbox INDEXED BY machine_inbox_rooms SET state = 'expired',"
            " updated_at = ?, ended_at = ?,"
            " data = json_set(data, '$.ended_by', 'cancel') WHERE agent_id = ?"
            " AND kind IN ('room', 'room_news') AND state IN ('queued', 'leased')"
            " AND kind = 'room_news' AND state = 'queued'"
            " AND (? IS NULL OR json_extract(data, '$.room.id') = ?) RETURNING data",
            (now, now, agent_id, room_id, room_id),
        ).fetchall()
    ]


def start_at_newest(conn: sqlite3.Connection, room_id: str, agent_id: str) -> None:
    """The messages up to now are no news for the member any more."""
    end_news(conn, agent_id, room_id)
    conn.execute(
        "UPDATE room_members SET heard ="
        " (SELECT last_message FROM rooms WHERE id = room_id)"
        " WHERE room_id = ? AND agent_id = ?",
        (room_id, agent_id),
    )


def _check_size(members: Mapping[str, Member]) -> None:
    if len(members) >= MAX_MEMBERS:
        raise RoomError("room_full", f"a room has at most {MAX_MEMBERS} agents")


def _grant(conn: sqlite3.Connection, room_id: str, agent_id: str) -> None:
    """A person adds an agent. For a member, the grant is new: it then covers
    all members of now."""
    agent = agent_store.find_agent(conn, agent_id)
    if agent is None:
        raise RoomError("agent_not_found", f"no agent has the ID {agent_id!r}")
    if agent.parent_agent_id is not None:
        raise RoomError("peer_sub_agent", "a sub-agent talks only to its parent")
    members = _members(conn, room_id)
    if agent_id not in members:
        _check_size(members)
    _join(conn, room_id, agent_id, granted=True)
    conn.execute(
        "DELETE FROM room_withheld WHERE room_id = ? AND agent_id = ?",
        (room_id, agent_id),
    )


def _invite(
    conn: sqlite3.Connection, room_id: str, inviter: Agent, agent_id: str
) -> None:
    """An agent adds a peer: links in both directions between the peer and each
    agent of the room."""
    members = _members(conn, room_id)
    if agent_id in members:
        return
    # Before the look for the agent: the answer must not say that an agent
    # exists that the inviter may not call.
    if agent_id not in inviter.definition.peers.send_to:
        msg = f"the agent {agent_id!r} is not in peers.send_to of {inviter.name!r}"
        raise RoomError("peer_not_allowed", msg)
    peer = agent_store.find_agent(conn, agent_id)
    if peer is None:
        raise RoomError("peer_not_found", f"the agent {agent_id!r} no longer exists")
    if peer.parent_agent_id is not None:
        raise RoomError("peer_sub_agent", f"{peer.name!r} is a sub-agent, not a peer")
    if not peer.enabled:
        raise RoomError("peer_off", f"the agent {peer.name!r} is turned off")
    for member in members.values():
        refusal = _links_refusal(member.agent, peer)
        if refusal is not None:
            raise RoomError(*refusal)
    _check_size(members)
    _join(conn, room_id, agent_id, granted=False)
    # The agents that left the room did not agree to this reader.
    left = [
        str(r[0])
        for r in conn.execute(
            "SELECT DISTINCT sender_id FROM room_messages WHERE room_id = ?"
            " AND sender_kind = 'agent'",
            (room_id,),
        ).fetchall()
        if r[0] not in members and r[0] != agent_id
    ]
    hidden = []
    for sender_id in left:
        sender = agent_store.find_agent(conn, sender_id)
        if sender is None or _links_refusal(sender, peer) is not None:
            hidden.append(sender_id)
    conn.execute(
        "INSERT OR IGNORE INTO room_withheld (room_id, message_id, agent_id)"
        " SELECT room_id, id, ? FROM room_messages WHERE room_id = ?"
        " AND sender_kind = 'agent' AND sender_id IN (SELECT value FROM json_each(?))",
        (agent_id, room_id, json.dumps(hidden)),
    )


def add_member(
    conn: sqlite3.Connection, room_id: str, by: Sender, agent_id: str
) -> None:
    with transaction(conn):
        _room_of(conn, room_id, by.id if by.kind == "agent" else None)
        if by.kind == "agent":
            _invite(conn, room_id, _acting(conn, str(by.id)), agent_id)
        else:
            _grant(conn, room_id, agent_id)


def remove_member(conn: sqlite3.Connection, room_id: str, agent_id: str) -> None:
    """End the membership: a person removes the agent, or the agent leaves."""
    with transaction(conn):
        _room_of(conn, room_id, agent_id)
        conn.execute(
            "DELETE FROM room_members WHERE room_id = ? AND agent_id = ?",
            (room_id, agent_id),
        )
        end_news(conn, agent_id, room_id)
        conn.execute("UPDATE rooms SET changed_at = ? WHERE id = ?", (_now(), room_id))


def change(
    conn: sqlite3.Connection, room_id: str, *, name: str | None, paused: bool | None
) -> None:
    now = _now()
    with transaction(conn):
        room = _room(conn, room_id)
        if name is not None:
            conn.execute("UPDATE rooms SET name = ? WHERE id = ?", (name, room_id))
        if paused is False and room["paused_at"] is not None:
            for agent_id in _members(conn, room_id):
                start_at_newest(conn, room_id, agent_id)
        if paused is not None:
            conn.execute(
                "UPDATE rooms SET paused_at = CASE WHEN ? THEN COALESCE(paused_at, ?)"
                " END WHERE id = ?",
                (int(paused), now, room_id),
            )
        conn.execute("UPDATE rooms SET changed_at = ? WHERE id = ?", (now, room_id))


# ---------------------------------------------------------------- posts


def post(  # noqa: PLR0913 - the message and who sends it
    conn: sqlite3.Connection,
    room_id: str,
    by: Sender,
    text: str,
    mention: Sequence[str],
    *,
    mention_all: bool = False,
    now: datetime | None = None,
) -> Posted:
    """Store a message with its mentions. Each accepted mention is ``pending``
    and has the ID of its invocation. A refused mention does not lose the
    message."""
    now = now or datetime.now(UTC)
    at = now.isoformat()
    with transaction(conn):
        author = by.id if by.kind == "agent" else None
        room = _room_of(conn, room_id, author)
        since = (now - RATE_WINDOW).isoformat()
        if author is not None:
            agent = _acting(conn, author)
            by = Sender("agent", agent.id, agent.name)
            sent = conn.execute(
                "SELECT COUNT(*) FROM room_messages WHERE sender_kind = 'agent'"
                " AND sender_id = ? AND at >= ?",
                (agent.id, since),
            ).fetchone()[0]
            sent += conn.execute(
                "SELECT COUNT(*) FROM room_rate_history WHERE sender=? AND"
                " recipient IS NULL AND at>=?",
                (agent.id, since),
            ).fetchone()[0]
            if sent >= MAX_POSTS:
                msg = f"you posted {sent} messages in the last hour, the limit"
                raise RoomError("rate_limited", msg)
        members = _members(conn, room_id)
        message_id = int(room["last_message"]) + 1
        conn.execute(
            "UPDATE rooms SET last_message = ?, changed_at = ? WHERE id = ?",
            (message_id, at, room_id),
        )
        conn.execute(
            "INSERT INTO room_messages (room_id, id, sender_kind, sender_id,"
            " sender_name, at, text) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (room_id, message_id, by.kind, by.id, by.name, at, text),
        )
        posted = Posted(message_id)
        me = None if author is None else members[author]
        for agent_id in list(members) if mention_all else mention:
            target = members.get(agent_id)
            if target is None or target is me:
                code = "not_member" if target is None else "peer_self"
                posted.refused.append(
                    {
                        "agent_id": agent_id,
                        "name": None if target is None else target.agent.name,
                        "state": "refused",
                        "code": code,
                    }
                )
                continue
            refusal = _mention_refusal(conn, room, me, target, since)
            if refusal is not None:
                posted.reasons[agent_id] = refusal[1]
            conn.execute(
                "INSERT INTO room_mentions (room_id, message_id, agent_id, sender_id,"
                " at, invocation_id, state, code, counted)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    room_id,
                    message_id,
                    agent_id,
                    author,
                    at,
                    uuid.uuid4().hex if refusal is None else None,
                    "pending" if refusal is None else "refused",
                    None if refusal is None else refusal[0],
                    int(refusal is None and author is not None),
                ),
            )
        if me is not None:
            conn.executemany(
                "INSERT INTO room_withheld (room_id, message_id, agent_id)"
                " VALUES (?, ?, ?)",
                [
                    (room_id, message_id, other.agent.id)
                    for other in members.values()
                    if other is not me and pair_refusal(me, other) is not None
                ],
            )
        _set_quiet(conn, room, message_id, by, now)
        conn.execute(
            "DELETE FROM room_messages WHERE room_id = ? AND id <= ? AND at < ?",
            (room_id, message_id - MAX_MESSAGES, since),
        )
        if room["creator_kind"] == "agent":
            owner = room["creator_id"]
            _trim(conn, owner)
            if message_limits.excess(conn, "room", owner, ROOM_BYTES) > 0:
                raise RoomError("rate_limited", "room storage is full")
    return posted


def _trim(conn: sqlite3.Connection, owner: str) -> int:
    over = message_limits.excess(conn, "room", owner, ROOM_BYTES)
    if over <= 0:
        return 0
    doomed = []
    for room, number, size in conn.execute(
        "SELECT item,number,bytes FROM message_sizes WHERE kind='room' AND agent_id=?"
        " ORDER BY at,rowid LIMIT ?",
        (owner, message_limits.BATCH),
    ):
        doomed.append((room, number))
        over -= size
        if over <= 0:
            break
    conn.executemany("DELETE FROM room_messages WHERE room_id=? AND id=?", doomed)
    return len(doomed)


def _set_quiet(
    conn: sqlite3.Connection,
    room: sqlite3.Row,
    message_id: int,
    by: Sender,
    now: datetime,
) -> None:
    """Set or end the quiet state after the message ``message_id``. Only a message
    of a person ends it."""
    after = room["quiet_after"]
    if by.kind == "person":
        after = None
    elif after is None:
        since = (now - QUIET_WINDOW).isoformat()
        posts = conn.execute(
            "SELECT COUNT(*) FROM (SELECT sender_kind, at FROM room_messages"
            " WHERE room_id = ? ORDER BY id DESC LIMIT ?)"
            " WHERE sender_kind = 'agent' AND at >= ?",
            (room["id"], QUIET_POSTS, since),
        ).fetchone()[0]
        after = message_id if posts >= QUIET_POSTS else None
    conn.execute("UPDATE rooms SET quiet_after = ? WHERE id = ?", (after, room["id"]))


def _mention_refusal(  # noqa: PLR0911 - one return for each check
    conn: sqlite3.Connection,
    room: sqlite3.Row,
    me: Member | None,
    target: Member,
    since: str,
) -> Refusal | None:
    """Why the message must not wake ``target``. ``me`` is ``None`` for a
    person: a person needs no link and has no hourly limit."""
    if room["paused_at"] is not None:
        return "room_paused", "a person paused the room"
    if me is not None and room["quiet_after"] is not None:
        msg = "only agents talked for a while: agents wake again after a person posts"
        return "room_quiet", msg
    peer = target.agent
    if not peer.enabled:
        return "peer_off", f"the agent {peer.name!r} is turned off"
    if me is None:
        return None
    refusal = pair_refusal(me, target)
    if refusal is not None:
        return refusal
    per_hour = min(
        me.agent.definition.peers.max_per_hour, peer.definition.peers.max_per_hour
    )
    sent = pair_count(conn, me.agent.id, peer.id, since)
    if sent >= per_hour:
        return (
            "peer_rate_limit",
            f"{sent} messages went to {peer.name!r} in the last hour; the limit is"
            f" {per_hour} (peers.max_per_hour)",
        )
    return None


def pending(conn: sqlite3.Connection) -> list[Pending]:
    """The mentions that the router does not have yet, the oldest first.
    ``known`` is true when the router got the invocation, and the app stopped
    before it wrote this down."""
    rows = conn.execute(
        "SELECT n.*, r.name, m.sender_kind, m.sender_name, m.sender_id AS author,"
        " m.text, EXISTS (SELECT 1 FROM invocations i WHERE i.id = n.invocation_id)"
        " AS known FROM room_mentions n JOIN rooms r ON r.id = n.room_id"
        " JOIN room_messages m ON m.room_id = n.room_id AND m.id = n.message_id"
        " WHERE n.state = 'pending' ORDER BY n.at, n.message_id, n.rowid"
    ).fetchall()
    return [
        Pending(
            r["room_id"],
            r["name"],
            int(r["message_id"]),
            r["agent_id"],
            r["invocation_id"],
            Sender(r["sender_kind"], r["author"], r["sender_name"]),
            r["text"],
            bool(r["known"]),
        )
        for r in rows
    ]


def settle(conn: sqlite3.Connection, mention: Pending, code: str | None) -> None:
    """The router took the mention, or refused it at once with ``code``."""
    conn.execute(
        "UPDATE room_mentions SET state = ?, code = ? WHERE room_id = ?"
        " AND message_id = ? AND agent_id = ?",
        (
            "sent" if code is None else "refused",
            code,
            mention.room_id,
            mention.message_id,
            mention.agent_id,
        ),
    )


# ---------------------------------------------------------------- reads


def _mention_json(row: sqlite3.Row) -> dict[str, Any]:
    """``waiting``: the agent did not finish. ``done``: the agent handled it.
    ``refused``: the agent never got it. ``failed``: the work failed. The item
    decides while it waits: the invocation ends when the machine does not start,
    and the agent reads the item later."""
    state, code = "waiting", row["code"]
    status = row["status"]
    if row["state"] == "refused":
        state = "refused"
    elif row["item"] in {"queued", "leased"}:
        pass
    elif row["item"] == "acked" or status == "ok":
        state = "done"
    elif status is not None and status not in {"queued", "running"}:
        unseen = status == "cancelled" or row["path"] is None
        state = "refused" if unseen else "failed"
        code = row["error_code"] or row["fallback_reason"]
    return {
        "agent_id": row["agent_id"],
        "name": row["name"],
        "state": state,
        "code": code,
    }


def _mentions(
    conn: sqlite3.Connection, room_id: str, ids: Iterable[int]
) -> dict[int, list[dict[str, Any]]]:
    found: dict[int, list[dict[str, Any]]] = {}
    for row in conn.execute(
        "SELECT n.message_id, n.agent_id, n.state, n.code, a.name, i.status, i.path,"
        " i.error_code, i.fallback_reason, x.state AS item FROM room_mentions n"
        " LEFT JOIN agents a ON a.id = n.agent_id"
        " LEFT JOIN invocations i ON i.id = n.invocation_id"
        " LEFT JOIN machine_inbox x ON x.invocation_id = n.invocation_id"
        " WHERE n.room_id = ? AND n.message_id IN (SELECT value FROM json_each(?))"
        " ORDER BY n.rowid",
        (room_id, json.dumps(list(ids))),
    ):
        found.setdefault(int(row["message_id"]), []).append(_mention_json(row))
    return found


def _reactions(
    conn: sqlite3.Connection, room_id: str, reader: str | None, ids: Iterable[int]
) -> dict[int, list[dict[str, Any]]]:
    """The reactions on each message, the oldest emoji first. An agent does not
    get a reaction of an agent that it may not talk with, as it does not get the
    text of its messages."""
    rows = conn.execute(
        "SELECT * FROM room_reactions WHERE room_id = ?"
        " AND message_id IN (SELECT value FROM json_each(?)) ORDER BY id",
        (room_id, json.dumps(list(ids))),
    ).fetchall()
    hidden: set[str] = set()
    if reader is not None:
        senders = {r["sender_id"] for r in rows if r["sender_kind"] == "agent"}
        hidden = _strangers(conn, room_id, reader, senders - {reader})
    found: dict[int, dict[str, list[dict[str, Any]]]] = {}
    for row in rows:
        kind, sender_id = row["sender_kind"], row["sender_id"]
        if kind == "agent" and sender_id in hidden:
            continue
        sender = Sender(kind, sender_id or None, row["sender_name"])
        emojis = found.setdefault(int(row["message_id"]), {})
        emojis.setdefault(row["emoji"], []).append(sender.to_json())
    return {
        message_id: [{"emoji": e, "by": by} for e, by in emojis.items()]
        for message_id, emojis in found.items()
    }


def _strangers(
    conn: sqlite3.Connection, room_id: str, reader: str, others: set[str]
) -> set[str]:
    """The agents of ``others`` that ``reader`` has no permission to talk with
    now. For an agent that left the room, only the links count."""
    if not others:
        return set()
    members = _members(conn, room_id, [reader, *others])
    me = members[reader]
    found = set()
    for other_id in others:
        member = members.get(other_id)
        agent = None if member else agent_store.find_agent(conn, other_id)
        if member is not None:
            refused = pair_refusal(member, me) is not None
        else:
            refused = agent is None or _links_refusal(agent, me.agent) is not None
        if refused:
            found.add(other_id)
    return found


def _message_rows(
    conn: sqlite3.Connection, room_id: str, reader: str | None, where: str, *args: int
) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT m.*, EXISTS (SELECT 1 FROM room_withheld w WHERE w.room_id ="  # noqa: S608 - fixed text
        " m.room_id AND w.message_id = m.id AND w.agent_id = ?) AS withheld"
        f" FROM room_messages m WHERE m.room_id = ? {where}",
        (reader or "", room_id, *args),
    ).fetchall()
    ids = [int(r["id"]) for r in rows]
    mentions = _mentions(conn, room_id, ids)
    reactions = _reactions(conn, room_id, reader, ids)
    return [
        {
            "id": int(r["id"]),
            "at": r["at"],
            "sender": Sender(
                r["sender_kind"], r["sender_id"], r["sender_name"]
            ).to_json(),
            "text": None if r["withheld"] else r["text"],
            "withheld": bool(r["withheld"]),
            "mentions": [] if r["withheld"] else mentions.get(int(r["id"]), []),
            "reactions": [] if r["withheld"] else reactions.get(int(r["id"]), []),
        }
        for r in rows
    ]


def _withheld_from(
    conn: sqlite3.Connection, room_id: str, ids: Iterable[int]
) -> dict[int, list[dict[str, Any]]]:
    """The members that did not get the text of each message. Only a person may
    see this: it tells which agents have no link."""
    found: dict[int, list[dict[str, Any]]] = {}
    for row in conn.execute(
        "SELECT w.message_id, w.agent_id, a.name FROM room_withheld w"
        " LEFT JOIN agents a ON a.id = w.agent_id"
        " WHERE w.room_id = ? AND w.message_id IN (SELECT value FROM json_each(?))"
        " ORDER BY w.rowid",
        (room_id, json.dumps(list(ids))),
    ):
        found.setdefault(int(row["message_id"]), []).append(
            {"agent_id": row["agent_id"], "name": row["name"]}
        )
    return found


def message(
    conn: sqlite3.Connection, room_id: str, message_id: int, reader: str | None = None
) -> dict[str, Any]:
    return _message_rows(conn, room_id, reader, "AND m.id = ?", message_id)[0]


def history(
    conn: sqlite3.Connection, room_id: str, reader: str | None, page: Page
) -> dict[str, Any]:
    """One page, the oldest message first. ``before`` and ``after`` of the
    answer are the numbers for the next page in each direction, or ``None``
    with nothing there. ``reader`` is the agent, or ``None`` for a person. Only a
    person gets ``withheld_from`` in each message."""
    _room_of(conn, room_id, reader)
    if page.after is not None:
        found = _message_rows(
            conn,
            room_id,
            reader,
            "AND m.id > ? ORDER BY m.id LIMIT ?",
            page.after,
            page.limit,
        )
    else:
        found = _message_rows(
            conn,
            room_id,
            reader,
            "AND m.id < ? ORDER BY m.id DESC LIMIT ?",
            page.before if page.before is not None else 2**62,
            page.limit,
        )[::-1]
    if reader is None:
        withheld = _withheld_from(conn, room_id, [m["id"] for m in found])
        for item in found:
            item["withheld_from"] = withheld.get(item["id"], [])
    out: dict[str, Any] = {"messages": found, "before": None, "after": None}
    if found:
        first, last = found[0]["id"], found[-1]["id"]
        low, high = conn.execute(
            "SELECT MIN(id), MAX(id) FROM room_messages WHERE room_id = ?", (room_id,)
        ).fetchone()
        out["before"] = first if low < first else None
        out["after"] = last if high > last else None
    return out


def _room_json(conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    members = conn.execute(
        "SELECT m.agent_id, m.granted, m.added_at, m.hears, a.name, a.enabled,"
        " COALESCE(h.hears, 0) AS can_hear"
        " FROM room_members m JOIN agents a ON a.id = m.agent_id"
        " LEFT JOIN room_hearing h ON h.agent_id = m.agent_id"
        " WHERE m.room_id = ? ORDER BY m.joined",
        (row["id"],),
    )
    return {
        "id": row["id"],
        "name": row["name"],
        "creator": Sender(
            row["creator_kind"], row["creator_id"], row["creator_name"]
        ).to_json(),
        "created_at": row["created_at"],
        "changed_at": row["changed_at"],
        "paused": row["paused_at"] is not None,
        "last_message": int(row["last_message"]),
        "members": [
            {
                "agent_id": m["agent_id"],
                "name": m["name"],
                "enabled": bool(m["enabled"]),
                "added_by": "person" if m["granted"] else "agent",
                "added_at": m["added_at"],
                "hears": m["hears"],
                "can_hear": bool(m["can_hear"]),
            }
            for m in members.fetchall()
        ],
    }


def room_for_agent(
    conn: sqlite3.Connection, room_id: str, agent_id: str
) -> dict[str, Any]:
    return _room_json(conn, _room_of(conn, room_id, agent_id))


def rooms_of_agent(conn: sqlite3.Connection, agent_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT r.* FROM rooms r JOIN room_members m ON m.room_id = r.id"
        " WHERE m.agent_id = ? ORDER BY r.changed_at DESC, r.id",
        (agent_id,),
    ).fetchall()
    return [_room_json(conn, r) for r in rows]


def _activities(conn: sqlite3.Connection, room_id: str) -> dict[str, str]:
    """What the members do with the items of the room: ``reading`` after the
    agent read the messages with an item that it still has, else ``waiting``. A
    program takes items ahead of its work, so a lease alone is ``waiting``."""
    found: dict[str, str] = {}
    for row in conn.execute(
        "SELECT x.agent_id, MAX(x.state = 'leased' AND x.lease_until > ?"
        " AND x.id <= m.read_item) AS reads FROM room_members m"
        " JOIN machine_inbox x INDEXED BY machine_inbox_rooms"
        " ON x.agent_id = m.agent_id AND x.kind IN ('room', 'room_news')"
        " AND x.state IN ('queued', 'leased')"
        " WHERE m.room_id = ? AND json_extract(x.data, '$.room.id') = ?"
        " GROUP BY x.agent_id",
        (utc_text(datetime.now(UTC)), room_id, room_id),
    ):
        found[row["agent_id"]] = "reading" if row["reads"] else "waiting"
    return found


def _for_person(
    conn: sqlite3.Connection, row: sqlite3.Row, user_id: str
) -> dict[str, Any]:
    """The room with its newest message and the unread count of the person. The
    messages of the person do not count."""
    room_id = row["id"]
    newest = _message_rows(conn, room_id, None, "ORDER BY m.id DESC LIMIT 1")
    mark = conn.execute(
        "SELECT message_id FROM room_reads WHERE room_id = ? AND user_id = ?",
        (room_id, user_id),
    ).fetchone()
    read = 0 if mark is None else int(mark[0])
    unread = conn.execute(
        "SELECT COUNT(*) FROM room_messages WHERE room_id = ? AND id > ?"
        " AND NOT (sender_kind = 'person' AND COALESCE(sender_id, '') = ?)",
        (room_id, read, user_id),
    ).fetchone()[0]
    room = _room_json(conn, row)
    activities = _activities(conn, room_id)
    for member in room["members"]:
        member["activity"] = activities.get(member["agent_id"])
    return {
        **room,
        "quiet": row["quiet_after"] is not None,
        "newest": newest[0] if newest else None,
        "read": read,
        "unread": int(unread),
    }


def room_for_person(
    conn: sqlite3.Connection, room_id: str, user_id: str
) -> dict[str, Any]:
    return _for_person(conn, _room(conn, room_id), user_id)


def rooms_for_person(
    conn: sqlite3.Connection, user_id: str, offset: int = 0, limit: int = DEFAULT_LIMIT
) -> dict[str, Any]:
    rows = conn.execute(
        "SELECT * FROM rooms ORDER BY changed_at DESC, id LIMIT ? OFFSET ?",
        (limit + 1, offset),
    ).fetchall()
    return {
        "items": [_for_person(conn, r, user_id) for r in rows[:limit]],
        "next_offset": offset + limit if len(rows) > limit else None,
    }


def delete_room(conn: sqlite3.Connection, room_id: str) -> None:
    with transaction(conn):
        _room(conn, room_id)
        agents = conn.execute(
            "DELETE FROM machine_inbox WHERE kind='room_news' AND"
            " json_extract(data,'$.room.id')=? RETURNING agent_id",
            (room_id,),
        ).fetchall()
        for agent in {r[0] for r in agents}:
            conn.execute(
                "DELETE FROM room_wakes WHERE agent_id=? AND NOT EXISTS ("
                " SELECT 1 FROM machine_inbox WHERE agent_id=? AND"
                " kind='room_news' AND state='queued')",
                (agent, agent),
            )
        conn.execute("DELETE FROM rooms WHERE id=?", (room_id,))


def mark_read(
    conn: sqlite3.Connection, room_id: str, user_id: str, message_id: int
) -> None:
    """Move the read mark of a person forward, at most to the newest message."""
    with transaction(conn):
        newest = int(_room(conn, room_id)["last_message"])
        conn.execute(
            "INSERT INTO room_reads (room_id, user_id, message_id) VALUES (?, ?, ?)"
            " ON CONFLICT (room_id, user_id) DO UPDATE SET"
            " message_id = MAX(message_id, excluded.message_id)",
            (room_id, user_id, min(message_id, newest)),
        )


# ------------------------------------------------------------- retention


def prune_batch(
    conn: sqlite3.Connection, *, now: datetime, limit: int
) -> dict[str, int]:
    """Delete the next ``limit`` messages older than ``RETENTION_DAYS``, and the
    old rooms with no agent and no message. The mentions and the withheld marks
    go with their message."""
    before = (now - timedelta(days=RETENTION_DAYS)).astimezone(UTC).isoformat()
    with transaction(conn):
        deliveries = conn.execute(
            "DELETE FROM room_news_rate WHERE rowid IN"
            " (SELECT rowid FROM room_news_rate WHERE at <= ? LIMIT ?)",
            ((now - RATE_WINDOW).isoformat(timespec="microseconds"), limit),
        ).rowcount
        rates = conn.execute(
            "DELETE FROM room_rate_history WHERE rowid IN"
            " (SELECT rowid FROM room_rate_history WHERE at<? LIMIT ?)",
            ((now - RATE_WINDOW).isoformat(), limit),
        ).rowcount
        owner = conn.execute(
            "SELECT agent_id FROM message_usage WHERE kind='room' AND bytes>? LIMIT 1",
            (ROOM_BYTES,),
        ).fetchone()
        trimmed = 0 if owner is None else _trim(conn, owner[0])
        messages = conn.execute(
            "DELETE FROM room_messages WHERE rowid IN"
            " (SELECT rowid FROM room_messages WHERE at < ? LIMIT ?)",
            (before, limit),
        ).rowcount
        rooms = conn.execute(
            "DELETE FROM rooms WHERE rowid IN (SELECT rowid FROM rooms r"
            " WHERE r.changed_at < ?"
            " AND NOT EXISTS (SELECT 1 FROM room_members m WHERE m.room_id = r.id)"
            " AND NOT EXISTS (SELECT 1 FROM room_messages t WHERE t.room_id = r.id)"
            " LIMIT ?)",
            (before, limit),
        ).rowcount
    return {
        "room_messages": messages + trimmed,
        "rooms": rooms,
        "room_rate_history": rates,
        "room_news_rate": deliveries,
    }
