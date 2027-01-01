"""The answer to an inbox item: one message for each item.

In the chat, a text before a tool call is no answer. It becomes an **interim message**
of its own before the step of the call (``Answer.split``), so the chat shows the work in
its order. The text after the last call is the answer.

A short answer goes out at once. A long answer goes out as a draft that
grows, at most once each second. The final message has ``in_reply_to``, so
the app takes it as the reply of the chat invocation. So the
agent posts it before it acks the item.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterable, Callable

from pydantic_ai.messages import (
    AgentStreamEvent,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
)

from agent_cli.channel import (
    Channel,
    ChannelError,
    ChannelUnavailableError,
    Draft,
    Item,
)
from agent_cli.delivery import Delivery
from agent_cli.journal import log_cause

log = logging.getLogger(__name__)

# The limit of the channel for one message.
MAX_TEXT = 64_000
MAX_ROOM_TEXT = 8_000
CUT = "\n\n[The agent cut this answer: it is too long for one message.]"
# The length at which an answer becomes a draft, and the time between two
# changes of a draft.
DRAFT_FROM = 400
DRAFT_SECONDS = 1.0
# The waits of a call that must arrive, for example while the app restarts.
# A test sets shorter ones.
WAITS = (1.0, 2.0, 5.0, 10.0, 30.0, 30.0, 60.0, 60.0, 60.0)


async def must_arrive[T](call: Callable[[], T], *, limited: bool = True) -> T:
    """Run ``call`` in a thread. Try again while the channel is not there, and with
    ``limited`` also after ``rate_limited``: the requests of other agents can fill the
    memory of the app."""
    for wait in WAITS:
        try:
            return await asyncio.to_thread(call)
        except ChannelError as err:
            gone = isinstance(err, ChannelUnavailableError)
            if not gone and not (limited and err.code == "rate_limited"):
                raise
            log.info(
                "the channel refused a call (%s); retry in %.0f s", log_cause(err), wait
            )
            await asyncio.sleep(wait)
    return await asyncio.to_thread(call)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - len(CUT)] + CUT


class Answer:
    """The answer to the item ``item_id``: the text that ends its turn.
    ``again`` is true when an earlier attempt can have posted the answer."""

    limit = MAX_TEXT
    # The place of the answer, as an event names it. ``None``: the answer goes nowhere.
    place: str | None = "operator"

    def __init__(
        self,
        channel: Channel,
        item_id: str,
        *,
        again: bool = False,
        splits: bool = False,
    ) -> None:
        self._channel = channel
        self._item = item_id
        # True when the chat can hold the final answer already.
        self._unsure = again
        self._splits = splits
        # True when the chat has a text of this turn that is no answer.
        self._remarked = False
        # One text for each text part since the last interim message. The answer joins
        # them, so no text that the model wrote for the operator gets lost.
        self._parts: list[str] = []
        self._draft: Draft | None = None
        self._last = 0.0

    @property
    def text(self) -> str:
        return "\n\n".join(p.strip() for p in self._parts if p.strip())

    async def stream(self, events: AsyncIterable[AgentStreamEvent]) -> None:
        """Take the text of a run as the model writes it."""
        async for event in events:
            if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
                self._parts.append(event.part.content)
            elif isinstance(event, PartDeltaEvent) and isinstance(
                event.delta, TextPartDelta
            ):
                if not self._parts:
                    self._parts.append("")
                self._parts[-1] += event.delta.content_delta
            else:
                continue
            await self._grow()

    async def split(self) -> None:
        """A tool call comes next: end the text so far as an interim message. When the
        app does not take it, the text stays and goes into the next message."""
        text, draft = self.text, self._draft
        if not self._splits or not text or (draft and not draft.can_split):
            return
        text, key = _cut(text, self.limit), f"interim:{uuid.uuid4().hex}"
        try:
            if draft is None or not await self._finish_draft(draft, text, interim=True):
                await must_arrive(
                    lambda: self._channel.post(
                        text, started_by=self._item, key=key, interim=True
                    ),
                    limited=False,
                )
        except ChannelError as err:
            log.info("the text before a call waits: %s", log_cause(err))
            return
        self._parts, self._draft, self._last = [], None, 0.0
        self._remarked = True

    def take(self, text: str) -> None:
        """Make ``text`` the whole text of the answer."""
        self._parts = [text]

    async def _grow(self) -> None:
        text = self.text
        now = time.monotonic()
        if not DRAFT_FROM <= len(text) <= MAX_TEXT or now - self._last < DRAFT_SECONDS:
            return
        self._last = now
        try:
            if self._draft is None:
                self._draft = await asyncio.to_thread(
                    self._channel.draft,
                    text,
                    in_reply_to=self._item,
                    started_by=self._item,
                )
            else:
                await asyncio.to_thread(self._draft.replace, text)
        except ChannelError as err:
            # The final message holds the whole text in any case.
            log.info("the draft did not grow: %s", log_cause(err))

    def whole(self, *extra: str) -> str:
        """The text of the final answer. ``extra`` goes after the text of the
        model, also when the app cuts a long text."""
        tail = "\n\n".join(t for t in extra if t)
        if not tail:
            return _cut(self.text or "Done.", self.limit)
        text = _cut(self.text, self.limit - len(tail) - 2)
        return f"{text}\n\n{tail}" if text else tail

    async def posted(self) -> bool:
        """True when an earlier attempt posted the final answer."""
        if not self._unsure:
            return False
        return await must_arrive(lambda: self._channel.reply_to(self._item)) is not None

    @property
    def begun(self) -> bool:
        """True when the chat shows the start of the answer."""
        return self._draft is not None or self._remarked

    async def arrived(self, result: Delivery) -> bool:
        """True when ``result`` is at its place. One look, for a turn that ends."""
        try:
            return await asyncio.to_thread(self._there, result)
        except ChannelError as err:
            log.info("cannot look for an answer: %s", log_cause(err))
            return False

    def _there(self, _result: Delivery) -> bool:
        return self._channel.reply_to(self._item) is not None

    async def finish(self, result: Delivery) -> None:
        """Post the text of ``result`` as the final answer, one time."""
        draft = self._draft
        if draft is None or not await self._finish_draft(draft, result.text):
            await must_arrive(lambda: self._post(result))

    def _post(self, result: Delivery) -> None:
        # A call that failed can have arrived: its response got lost.
        if self._unsure and self._channel.reply_to(self._item) is not None:
            return
        self._unsure = True
        self._channel.post(
            result.text,
            in_reply_to=self._item,
            started_by=self._item,
            key=result.key,
        )

    async def _finish_draft(
        self, draft: Draft, text: str, *, interim: bool = False
    ) -> bool:
        """Make the draft final. Return false when the app closed it."""
        try:
            await must_arrive(
                lambda: draft.finish(text, interim=interim), limited=not interim
            )
        except ChannelError as err:
            if err.code not in {"conflict", "not_found"}:
                raise
            if err.code == "not_found":
                return False
            # An earlier try can have worked although its answer got lost.
            found = await must_arrive(lambda: self._channel.message(draft.id))
            return found.state == "final"
        return True


class RoomAnswer(Answer):
    """The answer to a ``room`` item: one message in the room, with no draft in
    the chat. It mentions nobody. An agent that hears the room gets it as news."""

    limit = MAX_ROOM_TEXT

    def __init__(self, channel: Channel, item: Item, *, again: bool = False) -> None:
        super().__init__(channel, item.id, again=again or item.attempt > 1)
        self._room = item.room
        self.place = f"room:{item.room}"
        self._after = int(item.data.get("message_id") or 0)

    async def _grow(self) -> None:
        """A room has no drafts."""

    def _there(self, result: Delivery) -> bool:
        return self._channel.in_room(self._room, self._after, result.text)

    async def posted(self) -> bool:
        """A message of a room does not name the item that it answers. So only
        the text of the ready answer can show that it arrived (``_post``)."""
        return False

    async def finish(self, result: Delivery) -> None:
        try:
            await must_arrive(lambda: self._post(result))
        except ChannelError as err:
            if err.code != "not_found":
                raise
            # The agent is not in the room now, so nobody there can get it.
            log.warning("no answer to %s: %s", self._item, log_cause(err))

    def _post(self, result: Delivery) -> None:
        # A call that failed can have arrived: its response got lost.
        text = result.text
        if self._unsure and self._channel.in_room(self._room, self._after, text):
            return
        self._unsure = True
        self._channel.room_post(self._room, text)
