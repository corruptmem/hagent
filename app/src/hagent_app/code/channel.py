"""The channel between the app and a worker (design-code-first 10.1).

The channel is two pipes. The app makes them before the start and passes
the worker ends with ``pass_fds``. The bootstrap gets the descriptor
numbers as ``--channel W,R`` (worker to app, then app to worker).

Each message is one frame: a 4-byte big-endian length, then UTF-8 JSON.
The worker is untrusted. The app reads the length first and checks it
against ``MAX_FRAME`` before it reads the body. Each frame must validate as
one of the frame models. A frame that breaks a rule raises ``FrameError``,
and the worker stops.

TASK-66.5 adds the ``call`` and ``call_result`` messages of the client
library. This version knows ``invoke`` (app to worker) and ``ready``,
``import_error``, ``result`` and ``error`` (worker to app).
"""

from __future__ import annotations

import asyncio
import json
import struct
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter
from pydantic import ValidationError as PydanticValidationError

from hagent_app.code.bootstrap import MAX_FRAME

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


class ReadyFrame(_Frame):
    """The worker imported the entry function."""

    type: Literal["ready"]


class ImportErrorFrame(_Failure):
    """The import of the entry function failed."""

    type: Literal["import_error"]


class ResultFrame(_Frame):
    """The return value of the entry function."""

    type: Literal["result"]
    id: str = Field(max_length=100)
    value: JsonValue = None
    value_type: str = Field(max_length=200)
    unserialisable: bool = False
    size: int | None = Field(default=None, ge=0)


class ErrorFrame(_Failure):
    """The entry function raised."""

    type: Literal["error"]
    id: str = Field(max_length=100)


type WorkerFrame = Annotated[
    ReadyFrame | ImportErrorFrame | ResultFrame | ErrorFrame,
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


async def read_frame(reader: asyncio.StreamReader) -> WorkerFrame | None:
    """The next frame, or ``None`` at the end of the stream.

    The length is checked before the body is read.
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
        return _FRAMES.validate_json(body)
    except PydanticValidationError as err:
        msg = f"the worker sent an invalid frame: {err.error_count()} errors"
        raise FrameError("frame_invalid", msg) from None
