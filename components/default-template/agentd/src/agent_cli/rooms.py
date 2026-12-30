"""What the agent knows of a room at the start of a turn.

An agent gets the inbox item ``room`` for a mention, and the item ``room_news`` for
the other new messages. Both turns show the newest messages, and both move one
cursor for each room (``history.RoomReads``). So no message is new two times.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agent_cli.channel import Channel, ChannelError, ChannelUnavailableError, Item
from agent_cli.journal import log_cause

log = logging.getLogger(__name__)

# The messages of a room that a turn reads. The model can read more with
# hagent-cli.
TALK_MESSAGES = 20

# An own reaction: the number of the message and the emoji.
type Reaction = tuple[int, str]


def is_agent(sender: Any, ident: str) -> bool:
    """True when the agent ``ident`` is ``sender``."""
    return (
        isinstance(sender, Mapping)
        and bool(ident)
        and (sender.get("kind"), sender.get("id")) == ("agent", ident)
    )


def reactions_of(messages: Sequence[Mapping[str, Any]], own: str) -> set[Reaction]:
    """The reactions of the agent ``own`` on ``messages``."""
    return {
        (int(m["id"]), str(r.get("emoji")))
        for m in messages
        for r in m.get("reactions") or ()
        if any(is_agent(who, own) for who in r.get("by") or ())
    }


@dataclass(frozen=True, slots=True)
class Mark:
    """The state of a room at the start of a turn. The turn showed the messages
    ``first`` to ``last``. ``mine`` are the own reactions on them at that time."""

    room: str
    own: str
    first: int
    last: int
    mine: frozenset[Reaction] = frozenset()

    def acted(self, channel: Channel, *, reactions: bool = True) -> bool:
        """True when the agent posted a message after ``last``, or when it
        reacted since then."""
        for message in channel.room_after(self.room, self.first - 1):
            if message["id"] > self.last and is_agent(message.get("sender"), self.own):
                return True
            if reactions and reactions_of([message], self.own) - self.mine:
                return True
        return False


@dataclass(frozen=True, slots=True)
class RoomView:
    """The newest messages of a room, oldest first. The agent read all up to
    ``read``. ``older`` is true when the room has messages before them."""

    room: str
    own: str
    messages: tuple[Mapping[str, Any], ...]
    members: tuple[Mapping[str, Any], ...]
    read: int
    older: bool

    @property
    def first(self) -> int:
        return int(self.messages[0]["id"]) if self.messages else self.read + 1

    @property
    def last(self) -> int:
        """The newest message that the agent knows after this turn."""
        return max(self.read, *(int(m["id"]) for m in self.messages), 0)

    @property
    def mark(self) -> Mark:
        mine = frozenset(reactions_of(self.messages, self.own))
        return Mark(self.room, self.own, self.first, self.last, mine)

    def is_new(self, message: Mapping[str, Any]) -> bool:
        return int(message["id"]) > self.read and not is_agent(
            message.get("sender"), self.own
        )

    def names_me(self, message: Mapping[str, Any]) -> bool:
        """True for a mention of this agent. It has an inbox item of its own."""
        return any(m.get("agent_id") == self.own for m in message.get("mentions") or ())

    @property
    def news(self) -> bool:
        """True when the room has a new message for a turn with no mention."""
        return (self.older and self.first > self.read + 1) or any(
            self.is_new(m) and not m.get("withheld") and not self.names_me(m)
            for m in self.messages
        )

    def hears(self, agent_id: Any) -> bool:
        """True when the agent gets each message of the room, also with no
        mention. An older app does not tell it."""
        return any(
            m.get("agent_id") == agent_id
            and m.get("can_hear") is True
            and m.get("hears") == "all"
            for m in self.members
        )


async def look(channel: Channel, item: Item, own: str, read: int) -> RoomView | None:
    """The room of ``item``. ``None`` when the app refuses it, for example because
    the agent left the room."""
    room = item.room
    try:
        page = await asyncio.to_thread(channel.room_messages, room, limit=TALK_MESSAGES)
    except ChannelUnavailableError:
        raise
    except ChannelError as err:
        log.warning("no messages of the room %s: %s", room, log_cause(err))
        return None
    try:
        facts = await asyncio.to_thread(channel.room, room)
    except ChannelUnavailableError:
        raise
    except ChannelError as err:
        log.warning("no members of the room %s: %s", room, log_cause(err))
        facts = {}
    return RoomView(
        room,
        own,
        tuple(page.get("messages") or ()),
        tuple(facts.get("members") or ()),
        read,
        page.get("before") is not None,
    )
