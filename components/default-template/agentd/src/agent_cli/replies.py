"""Where the answer to an item or a prompt goes.

An item of the chat, of a room and of an invocation has a place of its own. Each other
item and each prompt gets the place of ``--default-reply``. With ``inbox:NAME``, the
answer is an item of this inbox with the mark ``reply`` in its data. An item with this
mark never gets an automatic reply, so two agents cannot answer each other for ever.

The place is fixed before the turn starts. The record of the result (``delivery``) has
it, so a retry never goes to the place of another reader.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from agent_cli.answer import CUT, MAX_TEXT, Answer, RoomAnswer, must_arrive
from agent_cli.args import Reply
from agent_cli.channel import PROMPT, ROOM_KINDS, Channel, ChannelError, Item
from agent_cli.delivery import CALLER, NOWHERE, Delivery
from agent_cli.terminal import Front

# The kinds that the operator waits for. After a decision on a request, they
# can wait for the work that needed it.
REPLY_KINDS = frozenset({"message", "answer", "panel_action", "request_decision"})
# The limit of the channel for the text of an added item.
MAX_ITEM_TEXT = 8_000


def person_waits(item: Item) -> bool:
    """True when a person waits for the answer to ``item``."""
    return item.kind in REPLY_KINDS or item.from_person


def is_reply(item: Item) -> bool:
    """True for the answer of another session, or of this one."""
    data = item.data.get("data")
    mark = data.get("reply") if isinstance(data, Mapping) else None
    return item.kind == "event" and isinstance(mark, Mapping)


def default_applies(item: Item, default: Reply | None) -> bool:
    """True when the answer to ``item`` goes to the place of ``--default-reply``."""
    if default is None or item.kind == "invocation" or is_reply(item):
        return False
    return not person_waits(item) and item.kind not in ROOM_KINDS


class NoAnswer(Answer):
    """The answer goes nowhere: nobody waits, and the chat is not the place for it. The
    folder of the turn has it."""

    place: str | None = None
    limit = 1 << 40

    def __init__(self, channel: Channel, item_id: str) -> None:
        super().__init__(channel, item_id)
        self._key = ""

    async def _grow(self, *, ended: bool = False) -> None:
        """Nobody reads a draft."""

    async def posted(self) -> bool:
        return False

    async def arrived(self, result: Delivery) -> bool:
        return False

    async def finish(self, result: Delivery) -> None:
        """Nothing to do."""


class CallerAnswer(NoAnswer):
    """The result of an invocation. It ends the item."""

    place = CALLER

    def __init__(self, channel: Channel, item: Item) -> None:
        super().__init__(channel, item.id)
        self._end = item.result
        # The record has the value as JSON, but a plain text as it is.
        self._plain = item.data.get("result_schema") is None

    def whole(self, *extra: str) -> str:
        """The value as the model gave it. A program reads it, so it gets no more."""
        del extra
        return "".join(p.text for p in self._parts)

    async def finish(self, result: Delivery) -> None:
        value = result.text if self._plain else json.loads(result.text)
        await must_arrive(lambda: self._end(value))


class StdoutAnswer(NoAnswer):
    """The answer for the program that started this one."""

    place = "stdout"

    def __init__(self, front: Front, channel: Channel, item: str) -> None:
        super().__init__(channel, item)
        self._front = front

    async def finish(self, result: Delivery) -> None:
        self._front.answer(result.text)


class OperatorAnswer(NoAnswer):
    """The answer to a prompt, as a message of the chat. No item belongs to it. The key
    makes a second try harmless."""

    place = "operator"
    limit = MAX_TEXT

    async def finish(self, result: Delivery) -> None:
        await must_arrive(lambda: self._channel.post(result.text, key=result.key))


class InboxAnswer(NoAnswer):
    """The answer as an item of an inbox. The key makes a second try harmless."""

    def __init__(self, channel: Channel, item: str, inbox: str) -> None:
        super().__init__(channel, item)
        self.place = f"inbox:{inbox}"
        self._inbox = inbox

    async def finish(self, result: Delivery) -> None:
        mark: dict[str, Any] = {
            "delivery": result.id,
            "session": result.session,
            "item": result.item or None,
            "turn": result.turn,
            "state": "failed" if result.reason is not None else "done",
        }
        text = result.text
        if len(text) > MAX_ITEM_TEXT:
            text = text[: MAX_ITEM_TEXT - len(CUT)] + CUT
            if result.file:
                mark["file"] = result.file
        body = {
            "inbox": self._inbox,
            "name": f"Answer of the session {result.session}"[:120],
            "text": text,
            "data": {"reply": mark},
            "key": result.key,
        }
        await must_arrive(lambda: self._add(body))

    def _add(self, body: Mapping[str, Any]) -> None:
        try:
            self._channel.add(body)
        except ChannelError as err:
            if err.code == "inbox_full":
                # The reader can make room: try again as after a rate limit.
                raise ChannelError("rate_limited", err.message, err.status) from err
            raise


def place_of(item: Item, default: Reply | None) -> str | None:
    """The place of the answer to ``item``. ``None``: it goes nowhere."""
    if item.kind == "invocation":
        return CALLER
    if item.kind in ROOM_KINDS:
        return f"room:{item.room}"
    if default is not None and default_applies(item, default):
        return f"inbox:{default.inbox}" if default.kind == "inbox" else default.kind
    # A prompt with no default, and the answer of another session.
    if item.kind == PROMPT or is_reply(item):
        return None
    return "operator"


def answer_at(  # noqa: PLR0911 - one return for each place
    place: str | None, item: Item, channel: Channel, front: Front, *, again: bool
) -> Answer:
    """The way to ``place``. ``again``: the answer can be there already."""
    if place is None or place == NOWHERE:
        return NoAnswer(channel, item.id)
    if place == CALLER:
        return CallerAnswer(channel, item)
    if place == "stdout":
        return StdoutAnswer(front, channel, item.id)
    kind, _, name = place.partition(":")
    if kind == "inbox":
        return InboxAnswer(channel, item.id, name)
    if kind == "room":
        return RoomAnswer(channel, item, again=again)
    # The ID of a prompt is only for this process.
    if item.kind == PROMPT:
        return OperatorAnswer(channel, item.id)
    # A connected program waits for one complete text.
    splits = item.cause != "outside"
    return Answer(channel, item.id, again=again or item.attempt > 1, splits=splits)


__all__ = [
    "PROMPT",
    "Answer",
    "answer_at",
    "default_applies",
    "is_reply",
    "person_waits",
    "place_of",
]
