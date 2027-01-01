"""The answer to an inbox item: one message for each item.

In the chat, a **remark** is no answer. It becomes an **interim message** of its own
before the step of the next call (``Answer.split``), so the chat shows the work in its
order. Which text is a remark:

- The OpenAI Responses API can label a text (``phase``): ``commentary`` is a remark, and
  ``final_answer`` is the answer, also beside a tool call.
- With the tool ``reply`` (``ways``), each plain text is a remark (see below).
- Else a text before a tool call is a remark, and the text after the last call is the
  answer.

A turn that ends with a remark and no answer gives this text as the answer.

The **replies** of a turn are one list (``Answer.add``). Each one goes out one time,
and the last one is the answer. A plain text that ends the run is a reply too. In the
chat, a reply goes out when more work follows, and the last one goes out at the end.
When the last one is in the chat already, it only gets its name as the answer. Each
other place, and an app that does not know this, gets all replies as one text. The list
is on the disk (``delivery``), so a second attempt does not send a reply again.

Each text goes out as a draft from its first words, and the chat shows each new part
(TASK-310). With an older app, only a long text does, at most once each second. The
final message has ``in_reply_to``, so the app takes it as the reply of the chat
invocation. So the agent posts it before it acks the item.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterable, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, cast

from pydantic_ai.messages import (
    AgentStreamEvent,
    PartDeltaEvent,
    PartStartEvent,
    TextPart,
    TextPartDelta,
    ToolCallPart,
    ToolCallPartDelta,
)
from pydantic_core import from_json

from agent_cli.channel import (
    Channel,
    ChannelError,
    ChannelUnavailableError,
    Draft,
    Item,
    Message,
)
from agent_cli.delivery import Delivery, Remark, Reply
from agent_cli.files import mark_of
from agent_cli.journal import log_cause
from agent_cli.ways import REPLY

log = logging.getLogger(__name__)

# The limit of the channel for one message.
MAX_TEXT = 64_000
MAX_ROOM_TEXT = 8_000
CUT = "\n\n[The agent cut this answer: it is too long for one message.]"
NO_FILES = "[The files of this answer are gone. Ask for them again.]"
# The time between two new parts of a draft, and the wait after a refusal.
LIVE_SECONDS = 0.15
REFUSED_SECONDS = 5.0
# With an older app, each change of a draft writes its database. So a text becomes a
# draft only at this length, and it changes only this often.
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


def _new_key() -> str:
    return f"text:{uuid.uuid4().hex}"


def _keys(key: str) -> tuple[str, str]:
    """The key of a text, and the one for the case that the app closed its draft."""
    return key, f"{key}:again"


# The labels of a text in ``provider_details`` of its part.
COMMENTARY = "commentary"
FINAL = "final_answer"


@dataclass(slots=True)
class Part:
    """A text of the model, with its label or an empty one."""

    text: str
    label: str = ""

    def named(self, details: Mapping[str, Any] | None) -> None:
        """Take the label of a part or of its first delta."""
        self.label = str((details or {}).get("phase") or self.label)


@dataclass(slots=True)
class Call:
    """A call of ``reply`` that the model writes now: the part ``index`` of its
    response."""

    index: int
    args: str | dict[str, Any]

    def add(self, more: str | Mapping[str, Any] | None) -> None:
        if isinstance(self.args, str) and isinstance(more, str):
            self.args += more
        elif isinstance(more, Mapping):
            self.args = {**(self.args if isinstance(self.args, dict) else {}), **more}

    @property
    def text(self) -> str:
        """The start of the text that is there already."""
        args: Any = self.args
        if isinstance(args, str):
            try:
                args = from_json(args, allow_partial="trailing-strings")
            except ValueError:
                return ""
        text = args.get("text") if isinstance(args, dict) else None
        return text.strip() if isinstance(text, str) else ""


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
        # The key of the text that the model writes now. Its draft and its final post
        # have the same one, so the app never makes two messages of one text.
        self._key = _new_key()
        # The interim messages of this turn, and the ones of them that can still be on
        # their way: the channel was gone before it confirmed them.
        self._said: list[str] = []
        self._open: list[Remark] = []
        # The interim messages of an earlier attempt that did not come again yet.
        self._old: list[str] = []
        self._recalled = not again
        # The ones of the stream that runs now, and the ones of a stream that failed:
        # its second try can write them again.
        self._fresh: list[str] = []
        self._again: list[str] = []
        self._failed = False
        # One text for each text part since the last interim message. The answer joins
        # them, so no text that the model wrote for the operator gets lost.
        self._parts: list[Part] = []
        # True: the model answers with the tool ``reply``. ``early``: the app takes a
        # message before the answer. ``keep`` saves the replies. ``turns`` sets them.
        self.by_tool = False
        self.early = False
        self.keep: Callable[[list[Reply]], Awaitable[None]] | None = None
        # The call of ``reply`` that the stream brings, the replies of the turn, and the
        # one that the model chose as the last one.
        self._call: Call | None = None
        self._replies: list[Reply] = []
        self._last: Reply | None = None
        # How many of them are from before the stream that runs now.
        self._before = 0
        self._draft: Draft | None = None
        # The time of the next change of the draft, and the text that the chat shows.
        self._next = 0.0
        self._shown = ""
        self._refused = False
        # The IDs of the uploaded files that the answer shows (``files.show_file``).
        self.files: list[str] = []

    @property
    def text(self) -> str:
        """The text of the answer so far."""
        if self._replies:
            waits = [r["text"] for r in self._replies if not r["out"]]
            return "\n\n".join(waits) or self._answer["text"]
        parts = self._parts
        if self._splits and any(p.label == FINAL for p in parts):
            parts = [p for p in parts if p.label != COMMENTARY]
        return _joined(parts)

    @property
    def replied(self) -> bool:
        """True when the turn has a reply."""
        return bool(self._replies)

    @property
    def _answer(self) -> Reply:
        """The reply that is the answer."""
        return self._last or self._replies[-1]

    @property
    def sent(self) -> Reply | None:
        """The answer, when it is a message of the chat before the end of the turn."""
        return self._answer if self._replies and self._answer["out"] else None

    @property
    def _sends(self) -> bool:
        """True when a reply goes out before the end of the turn."""
        return self.early and self._splits

    @property
    def file_count(self) -> int:
        """The number of files that the next message has already."""
        waits = [] if self._sends else [r for r in self._replies if not r["out"]]
        return len(self.files) + sum(len(r["files"]) for r in waits)

    async def stream(self, events: AsyncIterable[AgentStreamEvent]) -> None:
        """Take the text of a run as the model writes it."""
        await self._recall()
        self._before = len(self._parts)
        # A call that is still here did not work, so its text comes again.
        self._call = None
        self._fresh = []
        if not self._failed:
            self._again = []
        self._failed = False
        async for event in events:
            if isinstance(event, PartStartEvent) and isinstance(event.part, TextPart):
                new = Part("")
                self._name(new, event.part.provider_details)
                if new.label == FINAL and any(
                    p.label == COMMENTARY for p in self._parts
                ):
                    # The answer starts, so the remark before it is over.
                    await self._split()
                new.text = event.part.content
                self._parts.append(new)
            elif isinstance(event, PartDeltaEvent) and isinstance(
                event.delta, TextPartDelta
            ):
                if not self._parts:
                    self._parts.append(Part(""))
                details = event.delta.provider_details
                more = details if isinstance(details, dict) else None
                self._name(self._parts[-1], more)
                self._parts[-1].text += event.delta.content_delta
            elif (
                self.by_tool
                and isinstance(event, PartStartEvent)
                and isinstance(event.part, ToolCallPart)
                and event.part.tool_name == REPLY
            ):
                # The chat shows one draft. A second call goes out as a whole.
                if self._call is None:
                    await self._split()
                    self._call = Call(event.index, "")
                    self._call.add(event.part.args)
            elif (
                isinstance(event, PartDeltaEvent)
                and isinstance(event.delta, ToolCallPartDelta)
                and self._call is not None
                and self._call.index == event.index
            ):
                self._call.add(event.delta.args_delta)
            elif self._shown == self._now:
                continue
            else:
                # The text ended, for example before a long tool call. Its last part
                # must not wait for the end of the call.
                await self._grow(ended=True)
                continue
            await self._grow()

    def _name(self, part: Part, details: Mapping[str, Any] | None) -> None:
        """Label ``part``. With the tool, the label of the API says nothing."""
        if self.by_tool:
            part.label = COMMENTARY
        else:
            part.named(details)

    async def _recall(self) -> None:
        """Read what an earlier attempt of the item left in the chat. The model can
        write the same remarks again. An open draft goes on."""
        if self._recalled:
            return
        # The replies come first: one of them can have the draft.
        await self._flush()
        found = await must_arrive(lambda: list(self._channel.texts_after(self._item)))
        for message in found:
            raw = message.raw
            if raw.get("started_by") != self._item:
                continue
            if raw.get("interim"):
                self._old.append(str(raw["text"]))
            elif message.state == "draft" and raw.get("in_reply_to") == self._item:
                self._draft = self._channel.draft_of(message)
        self._recalled = True

    async def split(self) -> None:
        """More work comes next: end the remark so far as an interim message. When the
        app refuses it, the text goes into the next message. A text with the label of an
        answer stays."""
        await self._split()
        # The stream worked, so nobody writes its texts again.
        self._before = len(self._parts)
        self._fresh, self._again = [], []

    def settle(self) -> None:
        """The turn ends. A last text that is no part of the answer goes out before the
        answer, as a remark. So does the draft of a reply that did not work."""
        parts = self._parts
        if self._splits and self._replies:
            self._remark(_joined(parts))
            self._parts = []
        elif self._splits and any(p.label == FINAL and p.text for p in parts):
            self._remark(_joined([p for p in parts if p.label == COMMENTARY]))
            self._parts = [p for p in parts if p.label != COMMENTARY]
        if not self._replies:
            return
        last = self._answer
        if self._sends and self._draft:
            self._remark(self._draft.sent or self._shown, self._draft.id)
            self._new_draft()
        if not last["out"] and last["key"]:
            self._key = last["key"]
            if last["draft"]:
                self._draft = Draft(last["draft"], self._channel)
        self.files += [f for r in self._replies if not r["out"] for f in r["files"]]

    def _remark(self, text: str, draft: str = "") -> None:
        text = _cut(text, self.limit)
        if text and (draft or not self._known(text)):
            key = self._key if draft else _new_key()
            self._open.append(self._new_remark(text, key, draft))
            self._said.append(text)

    def _new_remark(self, text: str, key: str, draft: str) -> Remark:
        remark = Remark(text=text, key=key, draft=draft)
        if self.by_tool:
            remark["hidden"] = True
        return remark

    def _known(self, text: str) -> bool:
        """True when the chat has this remark from an earlier attempt, or from a stream
        that failed. Each one counts one time."""
        if text in self._again:
            self._again.remove(text)
            return True
        if text in self._old:
            self._old.remove(text)
            self._said.append(text)
            return True
        return False

    async def _split(self) -> None:
        draft, parts = self._draft, self._parts
        if draft and not draft.can_split:
            self._splits = False
        stays = [p for p in parts if p.label == FINAL]
        text = _cut(_joined([p for p in parts if p.label != FINAL]), self.limit)
        if not self._splits or not text:
            return
        busy = bool(stays) or self._call is not None
        if busy:
            # The draft and its key belong to the answer.
            draft = None
        if not self._known(text):
            ident = draft.id if draft else ""
            key = _new_key() if busy else self._key
            self._open.append(self._new_remark(text, key, ident))
            if not busy:
                self._new_draft()
            self._said.append(text)
        self._fresh.append(text)
        kept = [p for p in parts[: self._before] if p.label == FINAL]
        before, self._before = self._before, len(kept)
        self._parts = stays
        late = await self._flush()
        if late and late[-1].text == text:
            # This text stays as the model wrote it, so a second try replaces it.
            late.pop()
            self._fresh.remove(text)
            for part in parts:
                part.label = part.label if part.label == FINAL else self._late
            self._parts, self._before = parts, before
        self._parts = [*late, *self._parts]
        self._before += len(late)

    def _new_draft(self) -> None:
        """The draft is a message of its own. The next text starts another one."""
        self._draft, self._key = None, _new_key()
        self._next, self._shown = 0.0, ""

    def restore(self, replies: list[Reply]) -> None:
        """Take the replies that an earlier attempt sent, or wanted to send."""
        self._replies = [r for r in replies if r["out"]]
        self._said += [r["text"] for r in self._replies]
        self._open += [r for r in self._replies if not r["id"]]

    def knows(self, mark: str) -> bool:
        return any(r["mark"] == mark for r in self._replies)

    async def add(
        self, text: str, mark: str, files: Sequence[str] = (), *, last: bool
    ) -> bool:
        """Take a reply. The same one counts one time. ``last``: it is the answer,
        when no other one follows. Return true when the chat gets it now."""
        self._call = None
        if self._draft and not self._draft.can_split:
            self._splits = False
        reply = next((r for r in self._replies if r["mark"] == mark), None)
        if reply is None:
            text = _cut(text, self.limit)
            reply = Reply(
                text=text, key="", draft="", mark=mark, files=[*files], out=False, id=""
            )
            if self._sends:
                reply["key"] = self._key
                reply["draft"] = self._draft.id if self._draft else ""
                self._new_draft()
            self._replies.append(reply)
        self._last = reply if last else None
        if not self._sends:
            return False
        for other in self._replies:
            if not other["out"] and other is not self._last:
                other["out"] = True
                self._open.append(other)
                self._said.append(other["text"])
        # The record comes first, so a second attempt knows a reply that arrived.
        await self._save()
        self._parts = [*await self._flush(), *self._parts]
        await self._save()
        return reply["out"]

    async def end_with(self, text: str) -> None:
        """A plain text ended the run, so it is the last reply."""
        del self._parts[self._before :]
        await self.add(text.strip(), mark_of(text.strip()), last=True)

    async def _save(self) -> None:
        if self.keep is not None and any(r["out"] for r in self._replies):
            await self.keep(self._replies)

    async def _flush(self) -> list[Part]:
        """Bring the messages of their own to the chat. Return the refused remarks. A
        reply that did not arrive stays, and the end of the turn sends it."""
        late: list[Part] = []
        while self._open:
            head = self._open[0]
            reply = _is_reply(head)
            try:
                if reply or not late:
                    await self._bring(head)
                else:
                    late += self._take_back([head])
            except ChannelUnavailableError as err:
                # It can be there or not. The next text, or the end of the turn, asks
                # again.
                log.info("nobody knows if a text arrived: %s", log_cause(err))
                break
            except ChannelError as err:
                log.info("the text before a call waits: %s", log_cause(err))
                if reply:
                    break
                late += self._take_back([head])
            self._open.pop(0)
        return late

    def drop(self) -> None:
        """The last stream failed, and another call follows: its text goes. The messages
        and the files of this turn stay. The next text replaces the one in the draft."""
        del self._parts[self._before :]
        self._call = None
        self._again += self._fresh
        self._fresh, self._failed = [], True

    def _take_back(self, refused: list[Remark]) -> list[Part]:
        """The texts of ``refused``. The next message has them, in the first draft."""
        for remark in refused:
            if remark["draft"] and self._draft is None:
                self._draft = Draft(
                    remark["draft"],
                    self._channel,
                    can_split=True,
                    live=self._channel.live,
                )
        for remark in refused:
            self._said.remove(remark["text"])
        return [Part(r["text"], self._late) for r in refused]

    @property
    def _late(self) -> str:
        """The label of a remark that the app refused. Without the tool, it becomes a
        part of the next message."""
        return COMMENTARY if self.by_tool else ""

    async def _bring(self, remark: Remark) -> None:
        """Send ``remark``. A reply arrives also when its files are gone."""
        reply = cast("Reply", remark) if _is_reply(remark) else None
        try:
            found = await self._send(remark, reply["files"] if reply else ())
        except ChannelError as err:
            if reply is None or not reply["files"] or err.code != "bad_request":
                raise
            # The app deletes a file that waited too long.
            log.warning("the app refused the files: %s", log_cause(err))
            reply["text"] = _without_files(reply["text"], self.limit)
            reply["files"] = []
            found = await self._send(reply, ())
        if reply is not None:
            reply["id"] = found

    async def _send(self, remark: Remark, files: Sequence[str]) -> str:
        """Bring ``remark`` to the chat and return the ID of its message. A second call
        never makes a second message: the state of the draft and the key of the post
        tell if the first one arrived."""
        text, interim = remark["text"], not _is_reply(remark)
        end = partial(self._finish_draft, answers=False, interim=interim, files=files)
        if remark["draft"]:
            draft = Draft(remark["draft"], self._channel)
            if await end(draft, text):
                return draft.id
        post = partial(
            self._channel.post,
            text,
            started_by=self._item,
            interim=interim,
            files=files,
        )
        for key in _keys(remark["key"]):
            found = await must_arrive(partial(post, key=key), limited=not interim)
            if found.state == "draft":
                # The post of the draft arrived, and its response did not.
                remark["draft"] = found.id
                if await end(Draft(found.id, self._channel), text):
                    break
            elif found.state != "cut":
                break
        return found.id

    @property
    def said(self) -> str:
        """The texts of this turn that are messages of their own."""
        return "\n\n".join(self._said)

    @property
    def before(self) -> list[Remark]:
        """The remarks that must be in the chat before the answer."""
        return list(self._open)

    def take(self, text: str) -> None:
        """Make ``text`` the whole text of the answer."""
        self._parts = [Part(text)]

    @property
    def _now(self) -> str:
        """The text for the draft."""
        waits = [] if self._sends else [r["text"] for r in self._replies]
        if self._call is not None:
            waits.append(self._call.text)
        if waits:
            return "\n\n".join(t for t in waits if t)
        return _joined(self._parts) if self._replies else self.text

    async def _grow(self, *, ended: bool = False) -> None:
        text, draft = self._now, self._draft
        # A text that can still become one that the chat has already waits. So does one
        # after a remark that is not there yet, for the order.
        sent = [r["text"] for r in self._replies if r["out"] or self._sends]
        known = [*self._old, *self._again, *sent]
        if self._open or any(old.startswith(text) for old in known):
            return
        # The first draft of this program tells if the app is an older one.
        live = self._channel.live if draft is None else draft.live
        if not (1 if live else DRAFT_FROM) <= len(text) <= MAX_TEXT:
            return
        now = time.monotonic()
        if now < self._next and not (live and ended and not self._refused):
            return
        self._next = now + (LIVE_SECONDS if live else DRAFT_SECONDS)
        self._refused = False
        try:
            if draft is None:
                self._draft = await asyncio.to_thread(
                    self._channel.draft,
                    text,
                    in_reply_to=self._item,
                    started_by=self._item,
                    key=self._key if live else None,
                )
                self._channel.live = self._draft.live
                self._shown = self._draft.sent
            else:
                await asyncio.to_thread(draft.grow if live else draft.replace, text)
                self._shown = text
        except ChannelError as err:
            if draft is None and live and err.code == "bad_request":
                # An older app takes no key with a draft.
                self._channel.live, self._next = False, 0.0
                return
            # The final message holds the whole text in any case.
            log.info("the draft did not grow: %s", log_cause(err))
            if live:
                self._refused, self._next = True, now + REFUSED_SECONDS

    def whole(self, *extra: str) -> str:
        """The text of the final answer. ``extra`` goes after the text of the
        model, also when the app cuts a long text."""
        tail = "\n\n".join(t for t in extra if t)
        if tail and self.sent is not None:
            return tail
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
    def key(self) -> str:
        """The key of the answer. Empty: its place has no drafts."""
        return self._key

    @property
    def begun(self) -> bool:
        """True when the chat shows the start of the answer."""
        return self._draft is not None or bool(self._said) or self.replied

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
        """Make the answer of ``result`` a final message, one time. The remarks and the
        replies before it come first."""
        # The answer takes the texts that the app refuses.
        late: list[str] = []
        reply = result.reply
        for remark in result.before:
            try:
                await self._bring(remark)
            except ChannelError as err:
                later = _is_reply(remark) and err.code == "rate_limited"
                gone = isinstance(err, ChannelUnavailableError)
                if later or gone or err.code == "stopped":
                    raise
                log.warning("the app refused a text: %s", log_cause(err))
                if not remark.get("hidden"):
                    late.append(remark["text"])
            if reply is not None and remark["key"] == reply["key"]:
                reply = cast("Reply", remark)
        if reply is not None and reply["id"] and not late:
            await self._name_answer(reply["id"])
            return
        text = "\n\n".join(late if reply is not None else [*late, result.text])
        # An earlier attempt can have left a draft.
        await self._recall()
        try:
            await self._put(text, result.key, result.files)
        except ChannelError as err:
            if not result.files or err.code != "bad_request":
                raise
            # The app deletes a file that waited too long. The text must arrive.
            log.warning("the app refused the files: %s", log_cause(err))
            await self._put(_without_files(text, self.limit), result.key, [])

    async def _name_answer(self, message: str) -> None:
        """Tell the app that a message of the chat is the answer to the item."""
        try:
            await must_arrive(lambda: self._channel.answer_with(message, self._item))
        except ChannelError as err:
            if isinstance(err, ChannelUnavailableError) or err.code == "stopped":
                raise
            # The person has the message.
            log.warning("the answer got no name: %s", log_cause(err))

    async def _put(self, text: str, key: str, files: Sequence[str]) -> None:
        text, draft = _cut(text, self.limit), self._draft
        if draft and await self._finish_draft(draft, text, files=files):
            return
        for name in _keys(key):
            found = await must_arrive(partial(self._post_answer, text, name, files))
            if await self._is_final(found, text, files=files):
                return

    def _post_answer(self, text: str, key: str, files: Sequence[str]) -> Message:
        # A call that failed can have arrived: its response got lost.
        if self._unsure and (found := self._channel.reply_to(self._item)) is not None:
            return found
        self._unsure = True
        return self._channel.post(
            text,
            in_reply_to=self._item,
            started_by=self._item,
            key=key,
            files=files,
        )

    async def _is_final(
        self,
        found: Message,
        text: str,
        *,
        files: Sequence[str] = (),
    ) -> bool:
        """True when ``found``, the answer to a post, is final now. An earlier post can
        have made a draft. False for a draft that the app closed."""
        if found.state != "draft":
            return found.state != "cut"
        draft = Draft(found.id, self._channel)
        return await self._finish_draft(draft, text, files=files)

    async def _finish_draft(
        self,
        draft: Draft,
        text: str,
        *,
        answers: bool = True,
        interim: bool = False,
        files: Sequence[str] = (),
    ) -> bool:
        """Make the draft final. Return false when the app closed it. ``answers``: it is
        the answer to the item. Else it is a message while the work goes on."""
        try:
            await must_arrive(
                lambda: draft.finish(
                    text, answers=answers, interim=interim, files=files
                ),
                limited=not interim,
            )
        except ChannelError as err:
            if err.code not in {"conflict", "not_found"}:
                raise
            if err.code == "not_found":
                return False
            # An earlier try can have worked although its answer got lost. A message
            # before the end answers nothing, so the item shows what the draft became.
            found = await must_arrive(lambda: self._channel.message(draft.id))
            named = found.raw.get("in_reply_to") == self._item
            return found.state == "final" and named == answers
        return True


def _is_reply(remark: Remark) -> bool:
    return "mark" in remark


def _without_files(text: str, limit: int) -> str:
    return f"{_cut(text, limit - len(NO_FILES) - 2)}\n\n{NO_FILES}"


def _joined(parts: Sequence[Part]) -> str:
    return "\n\n".join(p.text.strip() for p in parts if p.text.strip())


class RoomAnswer(Answer):
    """The answer to a ``room`` item: one message in the room, with no draft in
    the chat. It mentions nobody. An agent that hears the room gets it as news."""

    limit = MAX_ROOM_TEXT

    def __init__(self, channel: Channel, item: Item, *, again: bool = False) -> None:
        super().__init__(channel, item.id, again=again or item.attempt > 1)
        self._recalled, self._key = True, ""
        self._room = item.room
        self.place = f"room:{item.room}"
        self._after = int(item.data.get("message_id") or 0)

    async def _grow(self, *, ended: bool = False) -> None:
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
