"""A small HTTP server that answers each request with server-sent events.

The streaming tests (TASK-76) need a real socket: ``httpx2.MockTransport``
does not apply the read timeout of the client. ``SSEServer`` listens on
127.0.0.1. For each request, it records the JSON body, sends the response
head and then runs its ``script`` with the connection. The response has no
length: it ends when the server closes the connection.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import struct
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Self

Script = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]

HEAD = (
    b"HTTP/1.1 200 OK\r\n"
    b"content-type: text/event-stream\r\n"
    b"cache-control: no-cache\r\n"
    b"connection: close\r\n\r\n"
)


@dataclass
class SSEServer:
    """Runs ``scripts`` in order, one for each request. The last repeats."""

    scripts: list[Script]
    requests: list[Any] = field(default_factory=list)
    # Set when the server has read a request.
    request_seen: asyncio.Event = field(default_factory=asyncio.Event)
    # Set when a script ends because the client closed the connection.
    client_closed: asyncio.Event = field(default_factory=asyncio.Event)
    _server: asyncio.Server | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        port = self._server.sockets[0].getsockname()[1]
        return f"http://127.0.0.1:{port}/v1"

    async def __aenter__(self) -> Self:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        return self

    async def __aexit__(self, *_exc: object) -> None:
        assert self._server is not None
        self._server.close()
        self._server.abort_clients()
        await self._server.wait_closed()

    async def _handle(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            length = 0
            for line in head.decode("latin-1").split("\r\n"):
                name, _, value = line.partition(":")
                if name.strip().lower() == "content-length":
                    length = int(value.strip())
            body = await reader.readexactly(length)
            self.requests.append(json.loads(body) if body else None)
            self.request_seen.set()
            script = self.scripts[min(len(self.requests) - 1, len(self.scripts) - 1)]
            writer.write(HEAD)
            await writer.drain()
            await script(reader, writer)
        except ConnectionError, asyncio.IncompleteReadError:
            self.client_closed.set()
        finally:
            writer.close()
            with contextlib.suppress(ConnectionError):
                await writer.wait_closed()


def keep_alive(
    comment: str,
    *,
    every: float,
    for_seconds: float | None,
    then: str = "",
    first: str = "",
) -> Script:
    """Send ``first``, then the SSE comment ``comment`` each ``every``
    seconds, then ``then``.

    With ``for_seconds=None``, the comments go on until the client closes
    the connection.
    """

    async def script(
        _reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        writer.write(first.encode())
        await writer.drain()
        loop = asyncio.get_running_loop()
        end = None if for_seconds is None else loop.time() + for_seconds
        while end is None or loop.time() < end:
            writer.write(f": {comment}\n\n".encode())
            await writer.drain()
            await asyncio.sleep(every)
        writer.write(then.encode())
        await writer.drain()

    return script


def stall(first: str = "") -> Script:
    """Send ``first``, then nothing until the client closes the connection."""

    async def script(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        writer.write(first.encode())
        await writer.drain()
        await reader.read()
        raise ConnectionResetError

    return script


def reset(first: str = "") -> Script:
    """Send ``first``, then reset the connection (a stream that breaks)."""

    async def script(
        _reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        writer.write(first.encode())
        await writer.drain()
        await asyncio.sleep(0.2)
        sock = writer.get_extra_info("socket")
        # SO_LINGER 0: close() sends a TCP reset, not a normal end.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        writer.transport.abort()

    return script
