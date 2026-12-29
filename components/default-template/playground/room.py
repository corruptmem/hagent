"""The room of the playground, with the rules of hagent.

- An agent whose program hears gets the new messages of the others as one inbox item
  ``room_news``, ``QUIET_SECONDS`` after the last one and at most ``LONGEST_SECONDS``
  after the first one. A mention is an item of its own, at once.
- After ``LATCH`` messages of agents in one hour with no message of a person, the room
  is quiet: the messages of agents wake nobody until a person writes.
- A reaction wakes nobody.

The caller holds one lock for each call (``Hub.changed``).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, NoReturn

QUIET_SECONDS = 5.0
LONGEST_SECONDS = 30.0
LATCH = 30
HOUR = 3600.0
MAX_ROOM_TEXT = 8000
MAX_EMOJIS = 20
MAX_OWN_EMOJIS = 5

# How a member gets an inbox item: the kind, the data and the cause as a text. The
# answer is the item.
type Put = Callable[[str, dict[str, Any], str], dict[str, Any]]


class RefusedError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


class Created(dict[str, Any]):
    """An answer with the status 201."""


def refuse(message: str, code: str = "bad_request", status: int = 400) -> NoReturn:
    raise RefusedError(status, code, message)


def now(later: float = 0) -> str:
    """The time in ``later`` seconds. The order of the texts is the time order."""
    at = datetime.now(UTC) + timedelta(seconds=later)
    return at.isoformat(timespec="milliseconds")


def whole(name: str, value: Any, low: int, high: int) -> int:
    """A whole number of a query or a body, in its limits."""
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value):
        value = int(value)
    if type(value) is not int or not low <= value <= high:
        refuse(f"{name} must be {low} to {high}")
    return value


def checked_emoji(value: Any) -> str:
    """hagent takes exactly one emoji. Here a rough check is enough: no letter, no
    space and no long text."""
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 12  # noqa: PLR2004
        or value.isascii()
        or any(c.isspace() or c.isalpha() for c in value)
    ):
        refuse("emoji must be exactly one emoji")
    return str(value)


@dataclass
class Member:
    """An agent of the room. ``put`` is ``None`` for an agent that somebody plays.
    ``handed`` is the last message that the agent got as news."""

    agent: dict[str, str]
    put: Put | None = None
    can_hear: bool = False
    known: bool = False
    hears: str = "all"
    handed: int = 0
    first: float | None = None
    last: float = 0.0
    news: dict[str, Any] | None = None

    @property
    def ident(self) -> str:
        return self.agent["id"]


class Room:
    """One room. ``clock`` is the time in seconds, for the tests."""

    def __init__(
        self,
        members: list[Member],
        creator: dict[str, str],
        *,
        name: str = "Playground room",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.facts = {"id": f"room-{1:032x}", "name": name}
        self.creator = creator
        self.members = {m.ident: m for m in members}
        self.clock = clock
        self.latch = LATCH
        self.quiet_seconds = QUIET_SECONDS
        self.longest_seconds = LONGEST_SECONDS
        self.clear()

    def clear(self) -> None:
        """Start again with no message."""
        self.started = now()
        self.messages: list[dict[str, Any]] = []
        self.quiet = False
        self.agents_at: list[float] = []
        # The item of each mention: the message and the agent.
        self.items: dict[tuple[int, str], dict[str, Any]] = {}
        for member in self.members.values():
            member.handed, member.first, member.news = 0, None, None

    def of_room(self, ident: str) -> None:
        if ident != self.facts["id"]:
            refuse(f"no room {ident!r}", "not_found", 404)

    # --------------------------------------------------------------- reading

    def shown(self) -> dict[str, Any]:
        written = self.messages
        return {
            **self.facts,
            "creator": self.creator,
            "created_at": self.started,
            "changed_at": written[-1]["at"] if written else self.started,
            "paused": False,
            "quiet": self.quiet,
            "last_message": len(written),
            "members": [
                {
                    "agent_id": m.ident,
                    "name": m.agent["name"],
                    "enabled": True,
                    "added_by": "person",
                    "added_at": self.started,
                    "hears": m.hears,
                    "can_hear": m.can_hear,
                }
                for m in self.members.values()
            ],
        }

    def page(self, query: Any) -> dict[str, Any]:
        """One page, oldest first: the newest messages, or the ones before or after
        a number."""
        limit = whole("limit", query.get("limit", ["50"])[0], 1, 200)
        ends = {
            k: whole(k, query[k][0], 0, 10**9)
            for k in ("before", "after")
            if k in query
        }
        if len(ends) == 2:  # noqa: PLR2004
            refuse("send before or after, not both")
        written = self.messages
        if "after" in ends:
            found = [m for m in written if m["id"] > ends["after"]][:limit]
        else:
            before = ends.get("before", len(written) + 1)
            found = [m for m in written if m["id"] < before][-limit:]
        page: dict[str, Any] = {"messages": found, "before": None, "after": None}
        if found:
            first, last = found[0]["id"], found[-1]["id"]
            page["before"] = first if first > 1 else None
            page["after"] = last if last < len(written) else None
        return page

    # --------------------------------------------------------------- writing

    def _mentions(
        self, sender: dict[str, str], named: list[str]
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """The mentions of a message, and the ones that hagent refuses."""
        found, refused = [], []
        for ident in dict.fromkeys(named):
            member = self.members.get(ident)
            name = member.agent["name"] if member else None
            mention = {"agent_id": ident, "name": name, "code": None}
            if ident == sender["id"]:
                why = {"code": "peer_self", "reason": "an agent cannot mention itself"}
            elif member is None:
                why = {"code": "not_member", "reason": "no such agent in the room"}
            elif self.quiet and sender["kind"] == "agent":
                reason = "only agents talked for a long time: wait for a person"
                why = {"code": "room_quiet", "reason": reason}
            else:
                found.append(mention | {"state": "waiting"})
                continue
            refused.append(mention | {"state": "refused", **why})
        return found, refused

    def _count(self, sender: dict[str, str]) -> None:
        """Set or clear the quiet state, before the mentions of the message."""
        if sender["kind"] == "person":
            self.quiet, self.agents_at = False, []
            return
        at = self.clock()
        self.agents_at = [t for t in self.agents_at if at - t < HOUR] + [at]
        self.quiet = self.quiet or len(self.agents_at) >= self.latch

    def write(self, sender: dict[str, str], body: Any) -> dict[str, Any]:
        """A new message."""
        if not isinstance(body, dict):
            refuse("the body must be an object")
        if unknown := sorted(set(body) - {"text", "mention"}):
            refuse(f"unknown field {unknown[0]!r}")
        text, named = body.get("text"), body.get("mention") or []
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_ROOM_TEXT:
            refuse(f"text must be a text of 1 to {MAX_ROOM_TEXT} characters")
        if not isinstance(named, list) or not all(isinstance(n, str) for n in named):
            refuse("mention must be a list of agent IDs")
        self._count(sender)
        mentions, refused = self._mentions(sender, named)
        number = len(self.messages) + 1
        message = {
            "id": number,
            "at": now(),
            "text": text,
            "withheld": False,
            "sender": sender,
            "mentions": mentions,
            "reactions": [],
        }
        self._played(sender)
        self.messages.append(message)
        cause = f"{sender['name']} in {self.facts['name']}"
        for mention in mentions:
            member = self.members[mention["agent_id"]]
            if member.put is not None:
                data = {"message_id": number, "sender": sender, "text": text}
                item = member.put("room", {"room": self.facts, **data}, cause)
                self.items[number, member.ident] = item
        if not (self.quiet and sender["kind"] == "agent"):
            for member in self.members.values():
                if self._is_news(member, message):
                    member.last = self.clock()
                    if member.first is None:
                        member.first = member.last
        answer = [m | {"reason": None} for m in mentions] + refused
        return Created(message | {"mentions": answer})

    def _played(self, sender: dict[str, str]) -> None:
        """An agent that somebody plays read its mentions when it writes."""
        member = self.members.get(sender["id"])
        if member is None or member.put is not None:
            return
        for older in self.messages:
            for mention in older["mentions"]:
                if mention["agent_id"] == member.ident:
                    mention["state"] = "done"

    def settle_mentions(self) -> None:
        """A mention has the state of its item."""
        states = {"acked": "done", "failed": "failed"}
        for (number, ident), item in self.items.items():
            for mention in self.messages[number - 1]["mentions"]:
                if mention["agent_id"] == ident:
                    mention["state"] = states.get(item["state"], "waiting")

    # -------------------------------------------------------------- reactions

    def _message(self, number: str) -> dict[str, Any]:
        found = int(number) if number.isdecimal() else 0
        if not 1 <= found <= len(self.messages):
            refuse(f"no message {number!r}", "not_found", 404)
        return self.messages[found - 1]

    def react(self, who: dict[str, str], number: str, emoji: Any) -> dict[str, Any]:
        """Add a reaction. A second one is the same."""
        message, emoji = self._message(number), checked_emoji(emoji)
        reactions = message["reactions"]
        mine = [r for r in reactions if who in r["by"]]
        if any(r["emoji"] == emoji for r in mine):
            return message
        if len(mine) >= MAX_OWN_EMOJIS:
            refuse(f"at most {MAX_OWN_EMOJIS} emojis of one member on a message")
        for reaction in reactions:
            if reaction["emoji"] == emoji:
                reaction["by"].append(who)
                return message
        if len(reactions) >= MAX_EMOJIS:
            refuse(f"at most {MAX_EMOJIS} emojis on a message")
        reactions.append({"emoji": emoji, "by": [who]})
        return message

    def unreact(self, who: dict[str, str], number: str, emoji: Any) -> dict[str, Any]:
        message, emoji = self._message(number), checked_emoji(emoji)
        for reaction in message["reactions"]:
            if reaction["emoji"] == emoji and who in reaction["by"]:
                reaction["by"].remove(who)
        message["reactions"] = [r for r in message["reactions"] if r["by"]]
        return message

    # ------------------------------------------------------------------- news

    def hearing(self, ident: str, body: Any) -> dict[str, Any]:
        """The program of the agent says if it knows ``room_news``."""
        value = body.get("hears") if isinstance(body, dict) else None
        if not isinstance(value, bool):
            refuse("hears must be true or false")
        member = self.members[ident]
        if value and not member.known:
            # The messages from before the first time are old.
            member.known, member.handed, member.first = True, len(self.messages), None
        member.can_hear = value
        return {"hears": value}

    @staticmethod
    def _is_news(member: Member, message: dict[str, Any]) -> bool:
        return message["sender"]["id"] != member.ident and all(
            m["agent_id"] != member.ident for m in message["mentions"]
        )

    def waits(self, member: Member) -> bool:
        """True while the room collects messages for ``member``."""
        return (
            member.put is not None
            and member.can_hear
            and member.hears == "all"
            and member.first is not None
        )

    def tick(self) -> None:
        """Hand over the messages that waited long enough. The reader of an inbox
        calls it."""
        at = self.clock()
        for member in self.members.values():
            if member.put is None or member.first is None or not self.waits(member):
                continue
            if (
                at - member.last < self.quiet_seconds
                and at - member.first < self.longest_seconds
            ):
                continue
            new = [
                m["id"]
                for m in self.messages[member.handed :]
                if self._is_news(member, m)
            ]
            member.first, member.handed = None, len(self.messages)
            item = member.news
            if item is not None and item["state"] == "queued":
                item["data"] |= {
                    "to": new[-1],
                    "count": item["data"]["count"] + len(new),
                }
                continue
            data = {"from": new[0], "to": new[-1], "count": len(new)}
            cause = f"New messages in {self.facts['name']}"
            member.news = member.put("room_news", {"room": self.facts, **data}, cause)
