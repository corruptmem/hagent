"""A reader of server-sent events (SSE) for the MCP views of a machine
(design-machine section 8). SSE is a stream of text events in one HTTP
response."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

# The most bytes of one SSE event.
MAX_EVENT_BYTES = 4 * 1024 * 1024
# The most events of one stream. A stream answers one request.
MAX_EVENTS = 10_000


class SseError(ValueError):
    """A stream or an event that the reader refuses."""


async def read_sse(
    lines: AsyncIterator[bytes],
    *,
    limit: int,
    parse: Callable[[bytearray], Awaitable[Any]],
) -> AsyncIterator[Any]:
    """The JSON data of each SSE event in ``lines``, from ``parse``. A
    comment line and an event without data give nothing. Raise ``SseError``
    for an event over ``MAX_EVENT_BYTES``, for more than ``MAX_EVENTS``
    events and for a stream over ``limit`` bytes.

    The lines of one event go into one buffer: an object for each short line
    would need far more memory than its bytes."""
    total = events = 0
    data: bytearray | None = None
    async for raw in lines:
        total += len(raw)
        if total > limit:
            msg = f"the stream sent more than {limit} bytes"
            raise SseError(msg)
        line = raw.rstrip(b"\r\n")
        if not line:
            if data is not None:
                events += 1
                if events > MAX_EVENTS:
                    msg = f"the stream sent more than {MAX_EVENTS} events"
                    raise SseError(msg)
                yield await parse(data)
            data = None
            continue
        if line.startswith(b":"):
            continue
        name, _, value = line.partition(b":")
        if name != b"data":
            continue
        value = value.removeprefix(b" ")
        if data is None:
            data = bytearray()
        else:
            data += b"\n"
        data += value
        if len(data) > MAX_EVENT_BYTES:
            msg = f"one event has more than {MAX_EVENT_BYTES} bytes"
            raise SseError(msg)
    if data is not None:
        yield await parse(data)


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
