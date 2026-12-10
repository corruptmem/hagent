"""A reader of server-sent events (SSE) for the MCP views of a machine
(design-machine section 8). SSE is a stream of text events in one HTTP
response."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

# The most bytes of one SSE event.
MAX_EVENT_BYTES = 4 * 1024 * 1024


class SseError(ValueError):
    """A stream or an event that the reader refuses."""


async def read_sse(lines: AsyncIterator[bytes], *, limit: int) -> AsyncIterator[Any]:
    """The JSON data of each SSE event in ``lines``. A comment line and an
    event without data give nothing. Raise ``SseError`` for data that is
    not JSON, for an event over ``MAX_EVENT_BYTES`` and for a stream over
    ``limit`` bytes."""
    total = 0
    data: list[bytes] = []
    size = 0
    async for raw in lines:
        total += len(raw)
        if total > limit:
            msg = f"the stream sent more than {limit} bytes"
            raise SseError(msg)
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
            raise SseError(msg)
        data.append(value)
    if data:
        yield _json(b"\n".join(data))


async def stream_lines(content: Any) -> AsyncIterator[bytes]:
    """The lines of an aiohttp stream, each with its line end. A line can
    be as long as one event (``MAX_EVENT_BYTES``): ``readline`` of aiohttp
    stops at 128 KiB. The scan starts where the last scan stopped, so a
    long line in small chunks costs linear time."""
    buffer = bytearray()
    scanned = 0
    async for chunk in content.iter_any():
        buffer += chunk
        while True:
            end = buffer.find(b"\n", scanned)
            if end < 0:
                scanned = len(buffer)
                break
            yield bytes(buffer[: end + 1])
            del buffer[: end + 1]
            scanned = 0
        if len(buffer) > MAX_EVENT_BYTES:
            msg = f"one line has more than {MAX_EVENT_BYTES} bytes"
            raise SseError(msg)
    if buffer:
        yield bytes(buffer)


def _json(raw: bytes) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        msg = "an SSE event holds no JSON"
        raise SseError(msg) from None
