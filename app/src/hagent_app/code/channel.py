"""The channel between the app and a worker (design-code-first 10.1).

The channel is two pipes. The app makes them before the start and passes
the worker ends with ``pass_fds``. The bootstrap gets the descriptor
numbers as ``--channel W,R`` (worker to app, then app to worker).

Each message is one frame: a 4-byte big-endian length, then UTF-8 JSON.
The worker is untrusted. The app reads the length first and checks it
against ``MAX_FRAME`` before it reads the body. Each frame must validate as
one of the frame models. A number in a frame must be finite: JSON has no
``NaN`` or ``Infinity``, and the parser of pydantic accepts them (also an
overflow such as ``1e999``). A frame that breaks a rule raises
``FrameError``, and the worker stops.

The messages are ``invoke`` and ``call_result`` (app to worker), and
``ready``, ``import_error``, ``call``, ``result`` and ``error`` (worker to
app). A ``call`` is one tool call of the client library (TASK-66.5). It holds
a sequence number, the tool name and the arguments, and nothing else: the
agent ID and the invocation ID come from the channel, never from the frame.
"""

from __future__ import annotations

import asyncio
import json
import math
import struct
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from hagent_app.code.bootstrap import MAX_FRAME, MAX_WARNINGS

_HEADER = struct.Struct(">I")
_TEXT = 20_000


class FrameError(Exception):
    """A frame broke a channel rule. ``limit`` is the stop reason."""

    def __init__(self, limit: str, message: str) -> None:
        super().__init__(message)
        self.limit = limit


class _Frame(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    stdout_bytes: int = Field(default=0, ge=0)
    stderr_bytes: int = Field(default=0, ge=0)


class _Failure(_Frame):
    exc_type: str = Field(max_length=200)
    message: str = Field(max_length=_TEXT)
    traceback: str = Field(max_length=_TEXT)
    frames: list[tuple[str, str, int]] = Field(default_factory=list, max_length=50)


class WarningItem(BaseModel):
    """The merged warnings of one source and place during one invocation
    (TASK-82.4). ``kind`` is ``log`` (the ``logging`` module) or
    ``warning`` (the ``warnings`` module). ``source`` is the logger name or
    the warning category. ``text`` is the newest text."""

    model_config = ConfigDict(extra="forbid", strict=True)

    kind: Literal["log", "warning"]
    source: str = Field(max_length=200)
    level: str = Field(max_length=20)
    file: str = Field(max_length=300)
    function: str = Field(max_length=200)
    line: int = Field(ge=0, le=2**31)
    text: str = Field(max_length=2000)
    count: int = Field(ge=1, le=2**53)


class _Done(BaseModel):
    """The warnings of a finished invocation."""

    model_config = ConfigDict(extra="forbid", strict=True)

    warnings: list[WarningItem] = Field(default_factory=list, max_length=MAX_WARNINGS)
    # The warnings of other sources and places that did not fit.
    warnings_dropped: int = Field(default=0, ge=0, le=2**53)


class ReadyFrame(_Frame):
    """The worker imported the entry function."""

    type: Literal["ready"]


class ImportErrorFrame(_Failure):
    """The import of the entry function failed."""

    type: Literal["import_error"]


class ResultFrame(_Frame, _Done):
    """The return value of the entry function."""

    type: Literal["result"]
    id: str = Field(max_length=100)
    value: JsonValue = None
    value_type: str = Field(max_length=200)
    unserialisable: bool = False
    size: int | None = Field(default=None, ge=0)


class ErrorFrame(_Failure, _Done):
    """The entry function raised."""

    type: Literal["error"]
    id: str = Field(max_length=100)


class CallFrame(_Frame):
    """One tool call of the client library.

    The frame has no agent ID and no invocation ID. A frame with such a
    field is not valid (``extra="forbid"``).
    """

    type: Literal["call"]
    seq: int = Field(ge=0, le=2**53)
    tool: str = Field(min_length=1, max_length=100)
    args: dict[str, JsonValue] = Field(default_factory=dict)


type WorkerFrame = Annotated[
    ReadyFrame | ImportErrorFrame | CallFrame | ResultFrame | ErrorFrame,
    Field(discriminator="type"),
]
_FRAMES: TypeAdapter[WorkerFrame] = TypeAdapter(WorkerFrame)


def encode(message: dict[str, Any]) -> bytes:
    """One frame with ``message``. Raise ``FrameError`` above the limit."""
    data = json.dumps(message, ensure_ascii=False, default=str).encode()
    if len(data) > MAX_FRAME:
        msg = f"the frame has {len(data)} bytes; the limit is {MAX_FRAME}"
        raise FrameError("frame_size", msg)
    return _HEADER.pack(len(data)) + data


def call_result(seq: int, reply: dict[str, Any]) -> bytes:
    """The ``call_result`` frame of one call.

    ``reply`` is the JSON form of a tool result (``ToolResult.to_data``). A
    reply above the frame limit becomes the error ``result_too_large``, so
    the worker always gets an answer that it can read.
    """
    try:
        return encode({"type": "call_result", "seq": seq, **reply})
    except FrameError:
        message = f"the result of the call is larger than {MAX_FRAME} bytes"
        error = {"code": "result_too_large", "message": message}
        return encode({"type": "call_result", "seq": seq, "ok": False, "error": error})


async def read_frame(
    reader: asyncio.StreamReader, frames: TypeAdapter[Any] = _FRAMES
) -> WorkerFrame | None:
    """The next frame, or ``None`` at the end of the stream.

    The length is checked before the body is read. ``frames`` validates the
    body: the frames of a worker by default. The channel of a command
    (``code/cli_channel.py``) gives its own adapter.
    """
    try:
        head = await reader.readexactly(_HEADER.size)
    except asyncio.IncompleteReadError as err:
        if err.partial:
            msg = "the worker closed the channel in a frame header"
            raise FrameError("frame_invalid", msg) from None
        return None
    (size,) = _HEADER.unpack(head)
    if size > MAX_FRAME:
        msg = f"the worker sent a frame of {size} bytes; the limit is {MAX_FRAME}"
        raise FrameError("frame_size", msg)
    try:
        body = await reader.readexactly(size)
    except asyncio.IncompleteReadError:
        msg = "the worker closed the channel in a frame"
        raise FrameError("frame_invalid", msg) from None
    try:
        frame: WorkerFrame = frames.validate_json(body)
    except PydanticValidationError as err:
        msg = f"the worker sent an invalid frame: {err.error_count()} errors"
        raise FrameError("frame_invalid", msg) from None
    if not _finite(_values(frame)):
        msg = "the worker sent a frame with a number that is not finite"
        raise FrameError("frame_invalid", msg)
    return frame


def _values(frame: WorkerFrame) -> Any:
    """The free JSON values of a frame. The other fields are text or int."""
    if isinstance(frame, CallFrame):
        return frame.args
    if isinstance(frame, ResultFrame):
        return frame.value
    return None


def _finite(value: Any) -> bool:
    """False when ``value`` holds a float that is ``NaN`` or infinite."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, float):
            if not math.isfinite(item):
                return False
        elif isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return True
