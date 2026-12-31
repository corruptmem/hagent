"""The git server over HTTP that the app has for each kind of client: the connected
programs (``outside/git_http.py``) and the machines (``machine/origin_routes.py``).
The caller checks who the client is and what it may do. This module moves the bytes,
with the limits for a hostile or slow client.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import time
import uuid
from collections import Counter
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Iterator,
)
from contextlib import (
    AbstractAsyncContextManager,
    asynccontextmanager,
    contextmanager,
)
from pathlib import Path
from typing import IO, Final

from aiohttp import web

from hagent_app.common.threads import run_to_end
from hagent_app.machine.bodies import packed
from hagent_app.machine.mirror import MirrorError
from hagent_app.repos.store import ServeLimits
from hagent_app.repos.wire import head_size

_LOG = logging.getLogger(__name__)

UPLOAD: Final = "git-upload-pack"
RECEIVE: Final = "git-receive-pack"
# The open requests of one client, and the open transfers of all clients of one
# server. One client cannot take each place.
MAX_OF_CLIENT: Final = 3
MAX_TRANSFERS: Final = 4
WAIT_SECONDS: Final = 30.0
# A client that sends no byte for this time is gone.
STALL_SECONDS: Final = 60.0
# A fetch has this time in which its client can be slower than the smallest average
# speed. It is shorter than the wait for a place, so a slow client stops nobody.
SLOW_SECONDS: Final = 20.0
MIN_SPEED: Final = 32 * 1024
# The send buffer of the connection of a fetch. The default one takes some MB at once
# and then nothing for a long time, so an honest slow client looks like one that stops.
SEND_BUFFER: Final = 128 * 1024
# How often a transfer looks if its access still allows it.
LOOK_SECONDS: Final = 0.5
_READ_BYTES: Final = 256 * 1024
_HEADERS: Final = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


class RefusedError(Exception):
    def __init__(self, status: int, text: str, **headers: str) -> None:
        super().__init__(text)
        self.status = status
        self.text = text
        self.headers = {k.replace("_", "-"): v for k, v in headers.items()}


class GitHttp:
    """The transfers of one kind of client. ``name`` is for the log, and ``who`` for
    the texts that git shows. A client has an ID (``client``)."""

    def __init__(
        self,
        limits: Callable[[], ServeLimits],
        work: Callable[[], Path],
        *,
        name: str,
        who: str,
        transfers: int = MAX_TRANSFERS,
    ) -> None:
        self._limits = limits
        # The folder for the bodies of the open requests.
        self._work = work
        self._name = name
        self._who = who
        self._open: Counter[str] = Counter()
        self._transfers = asyncio.Semaphore(transfers)
        # The bytes of all bodies on the disk.
        self._held = 0
        self._held_of: Counter[str] = Counter()

    async def answer(
        self,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
        request: web.Request,
    ) -> web.StreamResponse:
        """Run one handler, with a plain text for each refusal: git shows it."""
        response: web.StreamResponse
        try:
            response = await handler(request)
        except RefusedError as err:
            refusal = err
        except MirrorError as err:
            _LOG.warning("a git request of %s failed: %s", self._name, err.code)
            refusal = RefusedError(503, "hagent could not read the repository")
        except TimeoutError:
            refusal = RefusedError(408, "the request took too long")
        else:
            return await self._drop_rest(request, response)
        response = web.Response(
            status=refusal.status,
            text=refusal.text + "\n",
            headers=_HEADERS | refusal.headers,
        )
        return await self._drop_rest(request, response)

    @staticmethod
    async def _drop_rest(
        request: web.Request, response: web.StreamResponse
    ) -> web.StreamResponse:
        """aiohttp reads the rest of a refused body to drop it. It would also unpack
        it, so a packed one ends the connection."""
        if packed(request) and not request.content.is_eof():
            await response.prepare(request)
            await response.write_eof()
            request.protocol.force_close()
        return response

    @contextmanager
    def count(self, client: str) -> Iterator[None]:
        if self._open[client] >= MAX_OF_CLIENT:
            raise RefusedError(
                429, f"{self._who} has too many open git requests", Retry_After="5"
            )
        self._open[client] += 1
        try:
            yield
        finally:
            self._open[client] -= 1
            if not self._open[client]:
                del self._open[client]

    @asynccontextmanager
    async def while_allowed(
        self, allowed: Callable[[], bool], ended: str
    ) -> AsyncIterator[None]:
        """Stop the work inside when ``allowed`` says no, with the text ``ended``. The
        work can wait for the client, so it cannot look itself."""

        async def look(scope: asyncio.Timeout) -> None:
            while allowed():  # noqa: ASYNC110 - no event for the end of the time
                await asyncio.sleep(LOOK_SECONDS)
            scope.reschedule(asyncio.get_running_loop().time())

        try:
            async with asyncio.timeout(None) as scope:
                task = asyncio.create_task(look(scope))
                try:
                    yield
                finally:
                    task.cancel()
        except TimeoutError:
            if not scope.expired():
                raise
            raise RefusedError(403, ended) from None

    def room(self) -> None:
        """Refuse a push while the bodies of others leave no room for a full one."""
        limits = self._limits()
        if self._held + limits.body_bytes > limits.bodies_bytes:
            raise _full()

    @asynccontextmanager
    async def transfer(self) -> AsyncIterator[None]:
        """One of the places for a pack. It is not held while a push uploads."""
        try:
            async with asyncio.timeout(WAIT_SECONDS):
                await self._transfers.acquire()
        except TimeoutError:
            raise RefusedError(
                503, "hagent has many git requests now; try again", Retry_After="30"
            ) from None
        try:
            yield
        finally:
            self._transfers.release()

    async def send(
        self,
        request: web.Request,
        chunks: AsyncGenerator[bytes],
        allowed: AbstractAsyncContextManager[None],
    ) -> web.StreamResponse:
        """The output of git as it comes. Only the time that the client takes counts
        for its speed."""
        response = web.StreamResponse(headers=_HEADERS)
        response.content_type = f"application/x-{UPLOAD}-result"
        left = SLOW_SECONDS
        connection = request.get_extra_info("socket")
        if connection is not None:
            connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SEND_BUFFER)
        try:
            async with (
                allowed,
                asyncio.timeout(self._limits().fetch_seconds),
                contextlib.aclosing(chunks) as out,
            ):
                async for chunk in out:
                    if not response.prepared:
                        await response.prepare(request)
                    start = time.monotonic()
                    async with asyncio.timeout(left):
                        await response.write(chunk)
                    # A fast start earns no more time: the buffers of the connection
                    # take some MB at once, also for a client that reads nothing.
                    left -= time.monotonic() - start
                    left = min(SLOW_SECONDS, left + len(chunk) / MIN_SPEED)
                if not response.prepared:
                    await response.prepare(request)
                # It waits until the client took the last bytes.
                async with asyncio.timeout(left):
                    await response.write_eof()
        except (MirrorError, TimeoutError, ConnectionError, RefusedError) as err:
            if not response.prepared:
                raise
            # The client has a part. Only the end of the connection shows it that
            # the rest does not come.
            _LOG.warning("a fetch of %s stopped: %s", self._name, type(err))
            request.protocol.force_close()
            if request.transport is not None:
                # A close would first wait for the client to take the buffer.
                request.transport.abort()
        return response

    @asynccontextmanager
    async def body(
        self,
        request: web.Request,
        limit: int,
        client: str,
        allowed: AbstractAsyncContextManager[None],
        head: bytes = b"",
    ) -> AsyncIterator[tuple[IO[bytes], int]]:
        """The body in a file with no name, and its size. aiohttp unpacked it: the
        limit counts the unpacked bytes. ``head`` is what the caller read already.
        ``allowed`` can end the upload. The bodies of one client and all bodies
        together have a limit too, so nobody fills the disk and no client stops the
        pushes of the others."""
        length = request.content_length
        too_large = RefusedError(413, f"the request is larger than {limit} bytes")
        if length is not None and length > limit:
            raise too_large
        body = await run_to_end(_open, self._work())
        size = held = 0
        try:
            async with allowed, asyncio.timeout(self._limits().fetch_seconds):
                chunk = head
                while True:
                    if not chunk:
                        async with asyncio.timeout(STALL_SECONDS):
                            chunk = await request.content.read(_READ_BYTES)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > limit:
                        raise too_large
                    self._hold(client, len(chunk))
                    held += len(chunk)
                    await run_to_end(body.write, chunk)
                    chunk = b""
            await run_to_end(body.seek, 0)
            yield body, size
        finally:
            try:
                await run_to_end(body.close)
            finally:
                self._held -= held
                self._held_of[client] -= held
                if not self._held_of[client]:
                    del self._held_of[client]

    def _hold(self, client: str, more: int) -> None:
        limits = self._limits()
        if self._held_of[client] + more > limits.access_bodies_bytes:
            raise RefusedError(
                429, f"{self._who} uploads too much at a time", Retry_After="60"
            )
        if self._held + more > limits.bodies_bytes:
            raise _full()
        self._held += more
        self._held_of[client] += more


async def head(request: web.Request) -> bytes:
    """The start of a push: the command list and the header of the pack."""
    data = b""
    async with asyncio.timeout(STALL_SECONDS):
        while len(data) < head_size(data):
            chunk = await request.content.read(_READ_BYTES)
            if not chunk:
                break
            data += chunk
    return data


def gone(request: web.BaseRequest) -> bool:
    transport = request.transport
    return transport is None or transport.is_closing()


def _full() -> RefusedError:
    return RefusedError(
        503, "hagent gets many pushes now; try again in a minute", Retry_After="60"
    )


def _open(folder: Path) -> IO[bytes]:
    """A new file that goes with its last handle, also when the app is killed. No
    buffer: git reads the same handle."""
    path = folder / uuid.uuid4().hex
    body = path.open("x+b", buffering=0)
    path.unlink()
    return body


def response(data: bytes, kind: str) -> web.Response:
    return web.Response(
        body=data, content_type=f"application/x-{kind}", headers=_HEADERS
    )


def version(request: web.Request) -> None:
    if "version=2" not in request.headers.get("Git-Protocol", "").split(":"):
        raise RefusedError(
            400, "hagent needs version 2 of the git protocol (git 2.26 or newer)"
        )


def content_type(request: web.Request, service: str) -> None:
    if request.content_type != f"application/x-{service}-request":
        raise RefusedError(415, "this is no request of git")
