"""Where the answer to an item or a prompt goes.

An item of the chat, of a room and of an invocation has a place of its own. Each other
item and each prompt gets the place of ``--default-reply``. With ``inbox:NAME``, the
answer is an item of this inbox with the mark ``reply`` in its data. An item with this
mark never gets an automatic reply, so two agents cannot answer each other for ever.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from agent_cli.answer import CUT, Answer, RoomAnswer, must_arrive
from agent_cli.args import Reply
from agent_cli.channel import ROOM_KINDS, Channel, ChannelError, Item
from agent_cli.store import TurnFolder
from agent_cli.terminal import Front

PROMPT = "prompt"
# The kinds that the operator waits for. After a decision on a request, they
# can wait for the work that needed it.
REPLY_KINDS = frozenset({"message", "answer", "request_decision"})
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


class StdoutAnswer(Answer):
    """The answer for the program that started this one."""

    place = "stdout"
    limit = 1 << 40

    def __init__(self, front: Front, channel: Channel, item: Item) -> None:
        super().__init__(channel, item.id)
        self._front = front

    async def _grow(self) -> None:
        """stdout has no drafts."""

    async def posted(self) -> bool:
        return False

    async def finish(self, text: str) -> None:
        self._front.answer(text)

    def arrived(self) -> None:
        if self._front.gone:
            msg = "nobody reads stdout"
            raise BrokenPipeError(msg)


class OperatorAnswer(Answer):
    """The answer to a prompt, as a message of the chat. No item belongs to it."""

    async def _grow(self) -> None:
        """No draft: the chat shows no item that it could belong to."""

    async def posted(self) -> bool:
        return False

    async def finish(self, text: str) -> None:
        await must_arrive(lambda: self._channel.post(text))


class InboxAnswer(Answer):
    """The answer as an item of an inbox. The key makes a second try harmless."""

    limit = 1 << 40

    def __init__(
        self, channel: Channel, item: Item, inbox: str, session: str, folder: TurnFolder
    ) -> None:
        super().__init__(channel, item.id)
        self.place = f"inbox:{inbox}"
        self._inbox = inbox
        self._session = session
        self._folder = folder
        # Each start of a session counts its prompts from 1.
        self._key = folder.name if item.kind == PROMPT else item.id

    async def _grow(self) -> None:
        """An inbox has no drafts."""

    async def posted(self) -> bool:
        return False

    async def finish(self, text: str) -> None:
        mark: dict[str, Any] = {
            "session": self._session,
            "item": self._item,
            "turn": self._folder.name,
            "state": "failed" if self.failed else "done",
        }
        short = text
        if len(text) > MAX_ITEM_TEXT:
            short = text[: MAX_ITEM_TEXT - len(CUT)] + CUT
            path = self._folder.keep_output("answer.txt", text.encode(errors="replace"))
            if path is not None:
                mark["file"] = str(path)
        body = {
            "inbox": self._inbox,
            "name": f"Answer of the session {self._session}"[:120],
            "text": short,
            "data": {"reply": mark},
            "key": f"reply:{self._session}:{self._key}",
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


__all__ = [
    "PROMPT",
    "Answer",
    "InboxAnswer",
    "OperatorAnswer",
    "RoomAnswer",
    "StdoutAnswer",
    "default_applies",
    "is_reply",
    "person_waits",
]
