"""What a turn did, as events.

An **event** is one JSON object with a ``type``. The same events go into
``turn.jsonl`` of the turn and, with ``--json``, to stdout:

- ``turn_started``: the item or the prompt, with the path of its input;
- ``message``: a text of the model;
- ``tool_call`` and ``tool_result``: with the same ``id``. A large result has its
  first and its last part and the ``path`` of the file with all of it;
- ``rescue``: the provider did not take the context. ``step`` is ``attempt`` or
  ``reset``, with the ``reason`` and the ``path`` of the old context after a reset;
- ``turn_finished``: the answer, its ``destination``, the tokens and the cost. The
  answer is the whole text of the turn, also when the chat has it in more messages;
- ``turn_failed``: the reason, and the same numbers. ``answer`` is the text that the
  destination got.

The last two have the ID of the ``delivery`` too. A result that comes again after a
crash has the same ID, and the turn that made it. ``delivered`` is false when the
destination does not have the result yet.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic_ai import BinaryContent, RunContext, SkipToolExecution
from pydantic_ai.capabilities import AbstractCapability, WrapToolExecuteHandler
from pydantic_ai.messages import (
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.tools import ToolDefinition

from agent_cli import store
from agent_cli.channel import Channel, ChannelError, Item
from agent_cli.delivery import NOWHERE, Delivery
from agent_cli.meter import Used
from agent_cli.store import TurnFolder

log = logging.getLogger(__name__)

type Event = Mapping[str, Any]


class Listener:
    """Who gets the events. This one shows nothing."""

    def event(self, event: Event) -> None:
        """Take one event."""

    async def drain(self, seconds: float) -> None:
        """Wait until the reader has the events, for ``seconds`` at most."""


# The least time that the reader of stdout has for what waits. After it, the reader
# counts as gone. A turn that used all its time can still tell so.
READER_SECONDS = 10.0
# A larger result of a tool also becomes a file.
MAX_RESULT = 8000
# A longer text of a prompt becomes a file. The parts of it that the model gets.
MAX_PASTE = 16_000
PART = 3000
# The time for all files of one item.
DOWNLOAD_SECONDS = 120.0
_LOG = re.compile(r"^Output: (/.+)$", re.MULTILINE)


@dataclass(slots=True)
class Record:
    """The events of one turn. ``context`` is the file of the history after the
    turn, when the turn saved one. ``used`` has the tokens and the cost. ``reason``
    tells why the turn failed."""

    folder: TurnFolder
    started: datetime = field(default_factory=lambda: datetime.now(UTC), kw_only=True)
    listener: Listener = field(default_factory=Listener)
    context: Path | None = None
    used: Used = field(default_factory=Used)
    ended: bool = False
    reason: str | None = None
    # Where the result goes, and the result when there is one.
    destination: str | None = None
    sent: Delivery | None = None
    # The end of the time of the turn (``time.monotonic``).
    deadline: float | None = None
    # The turn did nothing, so its folder goes.
    empty: bool = False
    # The calls with no result yet: the ID and the name of the tool.
    open: dict[str, str] = field(default_factory=dict)
    # The calls that can end a turn (``end_silently``). A good one has no result.
    last_calls: set[str] = field(default_factory=set)
    # The file with the whole result of a call, by the ID of the call.
    kept: dict[str, Path] = field(default_factory=dict)

    @property
    def patience(self) -> float:
        """How long the turn waits for the reader of stdout. When its answer goes
        there, the reader has all the time of the turn."""
        if self.destination != "stdout" or self.deadline is None:
            return READER_SECONDS
        return max(self.deadline - time.monotonic(), READER_SECONDS)

    async def drain(self) -> None:
        """Wait until the reader has the events."""
        await self.listener.drain(self.patience)

    def add(self, kind: str, /, **data: Any) -> None:
        event = {"type": kind, "turn": self.folder.name, "at": _now(), **data}
        self.folder.write(event)
        self.listener.event(event)

    def ends(self, result: Delivery, heard: Event | None = None) -> None:
        """The turn ended with a result. ``heard`` is the event of the end when the
        listener has it already."""
        self._end(result.reason)
        event = heard or end_event(result)
        self.folder.write(event)
        if heard is None:
            self.listener.event(event)

    def finished(self, answer: str, destination: str | None) -> None:
        """The turn ended well, and no result is on its way."""
        self._end()
        self.add(
            "turn_finished", answer=answer, destination=destination, **self.used.data()
        )

    def failed(self, reason: str, *, delivered: bool) -> None:
        """The turn ended with no result, or its destination does not have it."""
        self._end(reason)
        self.add(
            "turn_failed",
            reason=reason,
            destination=self.destination,
            delivered=delivered,
            **self.used.data(),
        )

    def result(self, call: ToolCallPart, *, ok: bool, text: str, **data: Any) -> None:
        self.open.pop(call.tool_call_id, None)
        about = {"id": call.tool_call_id, "name": call.tool_name, "ok": ok}
        self.add("tool_result", **about, **data, **({"text": text} if text else {}))

    def refused(self, ident: str, text: str) -> None:
        """The tool of a call did not run, or the turn ended before its result."""
        name = self.open.pop(ident)
        self.add("tool_result", id=ident, name=name, ok=False, text=text)

    def _end(self, reason: str | None = None) -> None:
        self.ended, self.reason = True, reason
        self.close_calls(reason)

    def close_calls(self, reason: str | None) -> None:
        """No tool runs any more. Each open call gets its result before the end."""
        for ident in list(self.open):
            if reason is not None or ident not in self.last_calls:
                self.refused(ident, "the turn ended before a result")


async def bring_files(item: Item, channel: Channel, folder: TurnFolder) -> Item:
    """``item`` with the paths of its files in this machine. The files come before the
    turn, so the model can open them also in a later turn. A file that does not arrive
    keeps its path on the channel. A long text becomes a file too."""
    data = dict(item.data)
    if files := data.get("attachments"):
        end = time.monotonic() + DOWNLOAD_SECONDS
        data["attachments"] = [
            await asyncio.to_thread(_bring, item, dict(f), channel, folder, end)
            for f in files
        ]
    text = data.get("text")
    if isinstance(text, str) and len(text) > MAX_PASTE:
        path = await asyncio.to_thread(folder.keep_text, "text.txt", text)
        if path is not None:
            data["text"] = (
                f"{text[:PART]}\n\n[... The whole text has {len(text)} characters. It"
                f" is in the file {path}. Above and below are its start and its end."
                f" Read the file before you answer. ...]\n\n{text[-PART:]}"
            )
    return replace(item, data=data)


def _bring(
    item: Item, ref: dict[str, Any], channel: Channel, folder: TurnFolder, end: float
) -> dict[str, Any]:
    path = None
    try:
        size = ref.get("size")
        path = folder.place(
            "inputs", str(ref.get("name") or ""), size if isinstance(size, int) else 0
        )
        place = f"/inbox/{item.id}/files/{ref.get('id')}"
        channel.download(place, path, limit=store.MAX_INPUT, end=end)
    except (ChannelError, OSError) as err:
        # No name of the file: it is private.
        log.warning("a file of %s did not arrive: %s", item.id, type(err).__name__)
        return ref
    return {**ref, "file": str(path)}


def _now() -> str:
    return f"{datetime.now(UTC):%Y-%m-%dT%H:%M:%S.%f}"[:-3] + "Z"


def end_event(result: Delivery) -> dict[str, Any]:
    """The last event of the turn that made ``result``."""
    failed = result.reason is not None
    nowhere = result.place in {None, NOWHERE}
    return {
        "type": "turn_failed" if failed else "turn_finished",
        "turn": result.turn,
        "at": _now(),
        **({"reason": result.reason} if failed else {}),
        "answer": result.whole,
        "destination": None if nowhere else result.place,
        "delivery": result.id,
        "delivered": not nowhere,
        **result.usage,
    }


def kept_line(path: Path) -> str:
    return f"Kept in: {path}"


@dataclass
class Recorder[T](AbstractCapability[T]):
    """Records the texts and the tool calls of one run, and keeps the large results."""

    record: Record
    session: Path

    async def after_model_request(
        self,
        ctx: RunContext[T],
        *,
        request_context: ModelRequestContext,
        response: ModelResponse,
    ) -> ModelResponse:
        del ctx
        outputs = {
            t.name for t in request_context.model_request_parameters.output_tools
        }
        for part in response.parts:
            if isinstance(part, TextPart) and part.content.strip():
                self.record.add("message", text=part.content)
            elif isinstance(part, ToolCallPart):
                self.record.open[part.tool_call_id] = part.tool_name
                if part.tool_name in outputs:
                    self.record.last_calls.add(part.tool_call_id)
                self.record.add(
                    "tool_call",
                    id=part.tool_call_id,
                    name=part.tool_name,
                    arguments=_arguments(part),
                )
        await self.record.drain()
        return response

    async def before_model_request(
        self, ctx: RunContext[T], request_context: ModelRequestContext
    ) -> ModelRequestContext:
        """A call with wrong arguments, or of an unknown tool, does not run. The model
        gets the cause now, and the record gets it too."""
        del ctx
        last = request_context.messages[-1:]
        for part in (p for m in last for p in m.parts):
            if not isinstance(part, ToolReturnPart):
                continue
            if part.tool_call_id in self.record.open:
                self.record.refused(part.tool_call_id, part.model_response_str())
        return request_context

    async def wrap_tool_execute(
        self,
        ctx: RunContext[T],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        handler: WrapToolExecuteHandler,
    ) -> Any:
        del ctx, tool_def
        try:
            result = await handler(args)
        except SkipToolExecution as skip:
            self.record.result(call, ok=True, text=str(skip.result))
            raise
        except asyncio.CancelledError:
            self.record.result(call, ok=False, text="stopped")
            raise
        except Exception as err:
            self.record.result(call, ok=False, text=str(err) or type(err).__name__)
            raise
        kept = await asyncio.to_thread(self._keep, call, result)
        await self.record.drain()
        return kept

    def _keep(self, call: ToolCallPart, result: Any) -> Any:
        """Record ``result``. A large one, and a file that the model looks at, gets a
        line with the path of its copy."""
        if isinstance(result, list):
            return self._keep_files(call, result)
        text = result if isinstance(result, str) else str(result)
        size = len(text.encode(errors="replace"))
        if size <= MAX_RESULT or not isinstance(result, str):
            self.record.result(call, ok=True, text=text)
            return result
        # The shell gives only the last part. Its log has everything.
        logs = _LOG.findall(text) if call.tool_name == "shell" else []
        log_file = Path(logs[-1]) if logs else None
        path = None
        if log_file is not None and log_file.is_file():
            path = self.record.folder.keep_output(f"{call.tool_name}.txt", log_file)
        if path is None:
            data = text.encode(errors="replace")
            path = self.record.folder.keep_output(f"{call.tool_name}.txt", data)
        if path is None:
            self.record.result(call, ok=True, text=text)
            return result
        self.record.result(
            call,
            ok=True,
            text="",
            path=str(path),
            size=path.stat().st_size,
            start=text[:PART],
            end=text[-PART:],
        )
        self.record.kept[call.tool_call_id] = path
        return f"{text}\n{kept_line(path)}"

    def _keep_files(self, call: ToolCallPart, result: list[Any]) -> list[Any]:
        shown, paths = [c for c in result if isinstance(c, str)], []
        for part in result:
            if not isinstance(part, BinaryContent):
                continue
            source = Path(shown[0]) if shown else Path("file")
            if source.resolve().is_relative_to(self.session):
                # A file of this session is there already.
                paths.append(source)
                continue
            if path := self.record.folder.keep_output(source.name, part.data):
                paths.append(path)
        if paths:
            self.record.kept[call.tool_call_id] = paths[0]
        extra = {"path": str(paths[0])} if paths else {}
        self.record.result(call, ok=True, text="\n".join(shown), **extra)
        return [*result, *(kept_line(p) for p in paths)]


def _arguments(part: ToolCallPart) -> Any:
    """The arguments as the model wrote them. They can be no JSON."""
    try:
        return part.args_as_dict(raise_if_invalid=True)
    except (ValueError, AssertionError, TypeError):
        return part.args
