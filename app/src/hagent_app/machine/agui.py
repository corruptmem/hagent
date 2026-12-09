"""The AG-UI side of the machine harness (design-machine sections 5.7, 7.1
and 12).

AG-UI 1.0 treats the agent as the server. The app is the client: it sends
a ``RunAgentInput`` to the ``agui`` port of the agent and reads the events
of the run as SSE (server-sent events). The agent also sends the events of
runs that it starts itself to the channel path ``/ui/events``.

This module holds the parts that both directions share: the input of a
run, the SSE reader, the check of each event against the AG-UI 1.0 models
(``ag_ui.core``), and ``RunState``, which follows a run and gives its
result. It does no I/O of its own except ``read_sse``.

Terms:

- **Run**: one AG-UI exchange, from ``RUN_STARTED`` to ``RUN_FINISHED`` or
  ``RUN_ERROR``.
- **Result** of a run: the value of the ``CUSTOM`` event ``hagent.result``.
  Without it, the text of the last assistant message of the run.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from ag_ui.core import Event, EventType, RunAgentInput, UserMessage
from pydantic import TypeAdapter, ValidationError

RESULT_EVENT = "hagent.result"
# The runaway limits of a run (design-machine section 6).
MAX_RUN_BYTES = 16 * 1024 * 1024
MAX_RUN_SECONDS = 3600.0
# The most bytes of one SSE event.
MAX_EVENT_BYTES = 4 * 1024 * 1024
MAX_ERROR = 2000

_EVENT: TypeAdapter[Any] = TypeAdapter(Event)


class EventError(ValueError):
    """A stream or an event that AG-UI 1.0 does not allow."""


def thread_id(agent_id: str) -> str:
    """The operator thread of the chat of an agent (section 7.1)."""
    return f"hagent-chat-{agent_id}"


def new_run_id() -> str:
    return uuid.uuid4().hex


def run_input(
    *,
    thread: str,
    run_id: str,
    text: str,
    hagent: Mapping[str, Any],
    resume: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The JSON of one ``RunAgentInput``: one user message with ``text``,
    and ``forwardedProps.hagent``."""
    data = RunAgentInput(
        thread_id=thread,
        run_id=run_id,
        state=None,
        messages=[UserMessage(id=uuid.uuid4().hex, role="user", content=text)],
        tools=[],
        context=[],
        forwarded_props={"hagent": dict(hagent)},
        resume=resume,
    )
    return data.model_dump(mode="json", by_alias=True, exclude_none=True)


def check_event(data: Any) -> dict[str, Any]:
    """Check one event against AG-UI 1.0. Return it as sent (JSON).
    Raise ``EventError``."""
    if not isinstance(data, dict):
        msg = "an AG-UI event is a JSON object"
        raise EventError(msg)
    try:
        _EVENT.validate_python(data)
    except ValidationError as err:
        kind = data.get("type")
        errors = err.errors()
        detail = ""
        if errors:
            where = ".".join(str(p) for p in errors[0]["loc"])
            detail = f": {where} {errors[0]['msg']}"
        msg = f"not an AG-UI 1.0 event ({kind!r}){detail}"
        raise EventError(msg.strip()) from None
    return data


async def read_sse(
    lines: AsyncIterator[bytes], *, limit: int = MAX_RUN_BYTES
) -> AsyncIterator[Any]:
    """The JSON data of each SSE event in ``lines``. A comment line and an
    event without data give nothing. Raise ``EventError`` for data that is
    not JSON, for an event over ``MAX_EVENT_BYTES`` and for a stream over
    ``limit`` bytes."""
    total = 0
    data: list[bytes] = []
    size = 0
    async for raw in lines:
        total += len(raw)
        if total > limit:
            msg = f"the run sent more than {limit} bytes"
            raise EventError(msg)
        line = raw.rstrip(b"\r\n")
        if not line:
            if data:
                yield _json(b"\n".join(data))
            data, size = [], 0
            continue
        if line.startswith(b":"):
            continue
        name, _, value = line.partition(b":")
        if name != b"data":
            continue
        value = value.removeprefix(b" ")
        size += len(value)
        if size > MAX_EVENT_BYTES:
            msg = f"one event has more than {MAX_EVENT_BYTES} bytes"
            raise EventError(msg)
        data.append(value)
    if data:
        yield _json(b"\n".join(data))


async def stream_lines(content: Any) -> AsyncIterator[bytes]:
    """The lines of an aiohttp stream, each with its line end. A line can
    be as long as one event (``MAX_EVENT_BYTES``): ``readline`` of aiohttp
    stops at 128 KiB."""
    buffer = b""
    async for chunk in content.iter_any():
        buffer += chunk
        while True:
            end = buffer.find(b"\n")
            if end < 0:
                break
            yield buffer[: end + 1]
            buffer = buffer[end + 1 :]
        if len(buffer) > MAX_EVENT_BYTES:
            msg = f"one line has more than {MAX_EVENT_BYTES} bytes"
            raise EventError(msg)
    if buffer:
        yield buffer


def _json(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        msg = "an SSE event holds no JSON"
        raise EventError(msg) from None


@dataclass
class RunState:
    """Follows the events of one run in their order and checks the order:
    the run starts with ``RUN_STARTED`` of its thread and ends with
    ``RUN_FINISHED`` or ``RUN_ERROR``; no event comes after the end.

    ``run_id`` is the run ID that the app expects, or ``None`` for a run
    that the agent starts (the first event sets it)."""

    thread: str
    run_id: str | None = None
    started: bool = False
    ended: bool = False
    status: str = "running"
    error: str | None = None
    error_code: str | None = None
    has_result: bool = False
    result: Any = None
    interrupts: list[dict[str, Any]] = field(default_factory=list)
    # The text of each message, by message ID, and the role of each.
    _texts: dict[str, list[str]] = field(default_factory=dict)
    _roles: dict[str, str] = field(default_factory=dict)
    _last_assistant: str | None = None

    def feed(self, event: Mapping[str, Any]) -> None:
        """Take one checked event. Raise ``EventError`` for a bad order."""
        kind = event.get("type")
        if self.ended:
            msg = f"{kind} after the end of the run"
            raise EventError(msg)
        if not self.started:
            if kind != EventType.RUN_STARTED:
                msg = "a run starts with RUN_STARTED"
                raise EventError(msg)
            if event.get("threadId") != self.thread:
                msg = "RUN_STARTED names another thread"
                raise EventError(msg)
            if self.run_id is not None and event.get("runId") != self.run_id:
                msg = "RUN_STARTED names another run"
                raise EventError(msg)
            self.run_id = str(event.get("runId"))
            self.started = True
            return
        match kind:
            case EventType.RUN_STARTED:
                msg = "a second RUN_STARTED in one run"
                raise EventError(msg)
            case EventType.TEXT_MESSAGE_START:
                ident = str(event["messageId"])
                self._roles[ident] = str(event.get("role") or "assistant")
                self._texts.setdefault(ident, [])
            case EventType.TEXT_MESSAGE_CONTENT | EventType.TEXT_MESSAGE_CHUNK:
                self._text(event)
            case EventType.CUSTOM if event.get("name") == RESULT_EVENT:
                self.has_result = True
                self.result = event.get("value")
            case EventType.RUN_FINISHED:
                self._finish(event)
            case EventType.RUN_ERROR:
                self.ended = True
                self.status = "error"
                self.error = str(event.get("message") or "the run failed")[:MAX_ERROR]
                code = event.get("code")
                self.error_code = None if code is None else str(code)[:100]
            case _:
                pass

    def _text(self, event: Mapping[str, Any]) -> None:
        ident = event.get("messageId")
        if ident is None:
            # A chunk without an ID continues the last message.
            ident = self._last_assistant
        if ident is None:
            return
        ident = str(ident)
        if ident not in self._roles:
            self._roles[ident] = str(event.get("role") or "assistant")
        self._texts.setdefault(ident, []).append(str(event.get("delta") or ""))
        if self._roles[ident] == "assistant":
            self._last_assistant = ident

    def _finish(self, event: Mapping[str, Any]) -> None:
        self.ended = True
        outcome = event.get("outcome")
        kind = outcome.get("type") if isinstance(outcome, Mapping) else None
        if kind == "interrupt" and isinstance(outcome, Mapping):
            self.status = "interrupted"
            self.interrupts = [
                dict(i) for i in outcome.get("interrupts") or [] if isinstance(i, dict)
            ]
        elif kind == "cancelled":
            self.status = "error"
            self.error = "the agent cancelled the run"
            self.error_code = "cancelled"
        else:
            self.status = "finished"

    def last_text(self) -> str | None:
        """The text of the last assistant message, or ``None``."""
        if self._last_assistant is None:
            return None
        return "".join(self._texts.get(self._last_assistant, []))

    def outcome(self) -> Any:
        """The result of the run: the ``hagent.result`` value, else the
        last assistant text."""
        return self.result if self.has_result else self.last_text()


def error_event(message: str, code: str) -> dict[str, Any]:
    """A ``RUN_ERROR`` that the surface records when a run breaks."""
    return {"type": "RUN_ERROR", "message": message[:MAX_ERROR], "code": code}
