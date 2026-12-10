"""The answer to an inbox item: one message for each item.

A short answer goes out at once. A long answer goes out as a draft that
grows, at most once each second. The final message has ``in_reply_to``, so
the app takes it as the reply of the chat invocation (design-machine section
7.1). So the agent posts it before it acks the item.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterable, Callable
from dataclasses import dataclass, replace

from pydantic_ai.messages import (
    AgentStreamEvent,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
)

from hagent_machine import Channel, ChannelError, ChannelUnavailableError, Draft
from hagent_machine.channel import Notify

log = logging.getLogger(__name__)

# The limit of the channel for one message.
MAX_TEXT = 64_000
CUT = "\n\n[The agent cut this answer: it is too long for one message.]"
# The length at which an answer becomes a draft, and the time between two
# changes of a draft.
DRAFT_FROM = 400
DRAFT_SECONDS = 1.0
# The waits of a call that must arrive, for example while the app restarts.
# A test sets shorter ones.
WAITS = (1.0, 2.0, 5.0, 10.0, 30.0, 30.0, 60.0, 60.0, 60.0)


async def must_arrive[T](call: Callable[[], T]) -> T:
    """Run ``call`` in a thread. Try again while the channel is not there, and
    after ``rate_limited``: the requests of other agents can fill the memory
    of the app."""
    for wait in WAITS:
        try:
            return await asyncio.to_thread(call)
        except ChannelError as err:
            gone = isinstance(err, ChannelUnavailableError)
            if not gone and err.code != "rate_limited":
                raise
            log.info("the channel refused a call (%s); retry in %.0f s", err, wait)
            await asyncio.sleep(wait)
    return await asyncio.to_thread(call)


def _cut(text: str, limit: int = MAX_TEXT) -> str:
    return text if len(text) <= limit else text[: limit - len(CUT)] + CUT


@dataclass(frozen=True, slots=True)
class Post:
    """The message that ends a turn. Only ``tell_operator`` sets a title, a
    pin or a notice."""

    text: str
    title: str | None = None
    pin: bool = False
    notify: Notify | None = None


class Answer:
    """The answer to the item ``item_id``: the text that ends its turn.
    ``again`` is true when an earlier attempt can have posted the answer."""

    def __init__(self, channel: Channel, item_id: str, *, again: bool = False) -> None:
        self._channel = channel
        self._item = item_id
        # True when the chat can hold the final answer already.
        self._unsure = again
        # One text for each text part of the run. The answer joins them, so
        # no text that the model wrote for the operator gets lost.
        self._parts: list[str] = []
        self._draft: Draft | None = None
        self._last = 0.0
        # The texts that ``post_message`` posted in this turn.
        self.told: list[str] = []

    @property
    def text(self) -> str:
        return "\n\n".join(p.strip() for p in self._parts if p.strip())

    @property
    def repeats(self) -> bool:
        """True when the chat has the whole text already, as a message of
        this turn. An open draft must end, so it is no repeat."""
        return self._draft is None and self.text in {t.strip() for t in self.told}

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

    def take(self, text: str) -> None:
        """Make ``text`` the whole text of the answer."""
        self._parts = [text]

    async def _grow(self) -> None:
        text = self.text
        now = time.monotonic()
        if not DRAFT_FROM <= len(text) <= MAX_TEXT or now - self._last < DRAFT_SECONDS:
            return
        if any(t.strip().startswith(text) for t in self.told):
            # It can become a repeat of a message (``repeats``).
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
            log.info("the draft did not grow: %s", err)

    def whole(self, *extra: str) -> str:
        """The text of the final answer. ``extra`` goes after the text of the
        model, also when the app cuts a long text."""
        tail = "\n\n".join(t for t in extra if t)
        if not tail:
            return _cut(self.text or "Done.")
        text = _cut(self.text, MAX_TEXT - len(tail) - 2)
        return f"{text}\n\n{tail}" if text else tail

    async def posted(self) -> bool:
        """True when an earlier attempt posted the final answer."""
        if not self._unsure:
            return False
        return await must_arrive(lambda: self._channel.reply_to(self._item)) is not None

    async def finish(self, post: Post) -> None:
        """Post ``post`` as the final answer, one time. Only the answer of a
        reply turn has a draft, and it has no other field than its text."""
        draft = self._draft
        if draft is None or not await self._finish_draft(draft, post.text):
            await must_arrive(lambda: self._post(post))

    def _post(self, post: Post) -> None:
        # A call that failed can have arrived: its response got lost.
        if self._unsure and self._channel.reply_to(self._item) is not None:
            return
        self._unsure = True
        try:
            self._send(post)
        except ChannelError as err:
            if not post.pin or err.code != "rate_limited":
                raise
            # Too many open pins give this code too, and no wait helps then.
            # A pin sends a notice, so the message without it asks for one.
            log.warning("the message posts without its pin: %s", err)
            self._send(replace(post, pin=False, notify=post.notify or "normal"))

    def _send(self, post: Post) -> None:
        self._channel.post(
            post.text,
            in_reply_to=self._item,
            started_by=self._item,
            title=post.title,
            pin=post.pin,
            notify=post.notify,
        )

    async def _finish_draft(self, draft: Draft, text: str) -> bool:
        """Make the draft final. Return false when the app closed it."""
        try:
            await must_arrive(lambda: draft.finish(text))
        except ChannelError as err:
            if err.code not in {"conflict", "not_found"}:
                raise
            if err.code == "not_found":
                return False
            # An earlier try can have worked although its answer got lost.
            found = await must_arrive(lambda: self._channel.message(draft.id))
            return found.state == "final"
        return True
