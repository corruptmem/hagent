"""Git over HTTPS for the connected programs (TASK-274.4)::

    https://<host>/git/<agent ID>/<repository>.git

This is the smart HTTP protocol of git: ``git clone``, ``git fetch`` and
``git push`` work with it. A fetch gives ``main`` of the mirror. A push makes a
proposal (``proposals.py``).

**The check.** The routes are open for the login, and each request brings its
secret: as the password of ``Basic`` (each user name counts) or as ``Bearer``. A
cookie never counts. The answers:

- 403: another host, a page of another origin, or the login is off. Also a missing
  permission: a new secret would not change it.
- 401: no secret, or one that is not valid. git then asks its credential helper.
- 404: each agent and repository outside the access, and each one that does not
  exist.

A fetch needs ``read`` and protocol version 2, a push needs ``propose``.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import io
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
from functools import partial
from pathlib import Path
from typing import IO, Final

from aiohttp import web

from hagent_app.common.threads import run_to_end
from hagent_app.ingress.origin import from_origins
from hagent_app.machine.bodies import packed
from hagent_app.machine.mirror import MirrorError
from hagent_app.outside.access import PROPOSE, READ, Access, Accesses
from hagent_app.outside.proposals import ProposalError, Proposals
from hagent_app.outside.push import PushError, head_size, packet, read_push, report

_LOG = logging.getLogger(__name__)

GIT_PATH: Final = "/git/{agent}/{repository}"
OPEN_ROUTES: Final = tuple(
    f"{GIT_PATH}/{tail}"
    for tail in ("info/refs", "git-upload-pack", "git-receive-pack")
)
UPLOAD: Final = "git-upload-pack"
RECEIVE: Final = "git-receive-pack"
# The open requests of one access, and the open transfers of all programs. One
# program cannot take each place. ``service.MAX_GIT`` is another limit: a slow clone
# must not stop the tool ``read_file``.
MAX_OF_ACCESS: Final = 3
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


class _RefusedError(Exception):
    def __init__(self, status: int, text: str, **headers: str) -> None:
        super().__init__(text)
        self.status = status
        self.text = text
        self.headers = {k.replace("_", "-"): v for k, v in headers.items()}


class GitEndpoint:
    """The routes. ``accesses`` gives ``None`` while the login is off."""

    def __init__(
        self,
        accesses: Callable[[], Accesses | None],
        origin_for: Callable[[web.Request], str | None],
        proposals: Proposals,
    ) -> None:
        self._accesses = accesses
        self._origin_for = origin_for
        self._proposals = proposals
        self._open: Counter[str] = Counter()
        self._transfers = asyncio.Semaphore(MAX_TRANSFERS)
        # The bytes of all bodies on the disk.
        self._held = 0
        self._held_of: Counter[str] = Counter()

    def routes(self) -> list[web.RouteDef]:
        refs, upload, receive = OPEN_ROUTES
        return [
            web.get(refs, partial(self._answer, self._refs), allow_head=False),
            web.post(upload, partial(self._answer, self._upload)),
            web.post(receive, partial(self._answer, self._receive)),
        ]

    async def _answer(
        self,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
        request: web.Request,
    ) -> web.StreamResponse:
        """Run one handler, with a plain text for each refusal: git shows it."""
        response: web.StreamResponse
        try:
            response = await handler(request)
        except _RefusedError as err:
            refusal = err
        except ProposalError as err:
            status = 404 if err.code == "not_found" else 503
            refusal = _RefusedError(status, err.message)
        except MirrorError as err:
            _LOG.warning("a git request of a connected program failed: %s", err.code)
            refusal = _RefusedError(503, "hagent could not read the repository")
        except TimeoutError:
            refusal = _RefusedError(408, "the request took too long")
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

    # ------------------------------------------------------------ the check

    def _check(self, request: web.Request, permission: str) -> tuple[Access, str, str]:
        """The access, the agent and the repository. Raise ``_RefusedError``."""
        accesses = self._accesses()
        origin = self._origin_for(request)
        if accesses is None or origin is None:
            raise _RefusedError(
                403, "use the https address of hagent; it needs the login"
            )
        if not from_origins(request, {origin}):
            raise _RefusedError(403, "the request comes from another page")
        value = _secret(request)
        access = None if value is None else accesses.find(value, origin)
        if access is None:
            raise _RefusedError(
                401,
                "sign in: the password is a token of hagent",
                WWW_Authenticate='Basic realm="hagent"',
            )
        agent_id = request.match_info["agent"]
        name = request.match_info["repository"]
        if agent_id not in access.agents or not name.endswith(".git"):
            raise _RefusedError(404, "no such repository")
        if permission not in access.permissions:
            raise _RefusedError(
                403,
                f"this program has no permission '{permission}'. A person can give it "
                "in the settings of hagent, under Connected programs",
            )
        return access, agent_id, name.removesuffix(".git")

    @contextmanager
    def _count(self, access: Access) -> Iterator[None]:
        if self._open[access.id] >= MAX_OF_ACCESS:
            raise _RefusedError(
                429, "this program has too many open git requests", Retry_After="5"
            )
        self._open[access.id] += 1
        try:
            yield
        finally:
            self._open[access.id] -= 1
            if not self._open[access.id]:
                del self._open[access.id]

    @asynccontextmanager
    async def _while_allowed(
        self, access: Access, agent_id: str, permission: str
    ) -> AsyncIterator[None]:
        """Stop the work inside when a person ends or narrows the access. The work can
        wait for the client, so it cannot look itself."""

        def allowed() -> bool:
            accesses = self._accesses()
            now = None if accesses is None else accesses.live(access.id)
            return (
                now is not None
                and agent_id in now.agents
                and permission in now.permissions
            )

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
            raise _RefusedError(
                403, "a person ended or changed the access of this program"
            ) from None

    def _room(self) -> None:
        """Refuse a push while the bodies of others leave no room for a full one."""
        limits = self._proposals.limits
        if self._held + limits.body_bytes > limits.bodies_bytes:
            raise _full()

    @asynccontextmanager
    async def _transfer(self) -> AsyncIterator[None]:
        """One of the places for a pack. It is not held while a push uploads."""
        try:
            async with asyncio.timeout(WAIT_SECONDS):
                await self._transfers.acquire()
        except TimeoutError:
            raise _RefusedError(
                503, "hagent has many git requests now; try again", Retry_After="30"
            ) from None
        try:
            yield
        finally:
            self._transfers.release()

    # ------------------------------------------------------------ the routes

    async def _refs(self, request: web.Request) -> web.StreamResponse:
        service = request.query.get("service")
        if service == RECEIVE:
            access, agent_id, name = self._check(request, PROPOSE)
            # git shows the text of this answer, and not the one of the push itself.
            self._room()
            with self._count(access):
                found = await self._proposals.advertise(access, agent_id, name)
            data = packet(b"# service=git-receive-pack\n") + b"0000" + found
            return _response(data, f"{RECEIVE}-advertisement")
        access, agent_id, name = self._check(request, READ)
        if service != UPLOAD:
            raise _RefusedError(403, "hagent takes only the smart protocol of git")
        _version(request)
        with self._count(access):
            stores, main = await self._proposals.clean_copy(agent_id, name)
            async with asyncio.timeout(WAIT_SECONDS):
                async with contextlib.aclosing(
                    stores.upload(main, "--http-backend-info-refs")
                ) as out:
                    data = b"".join([chunk async for chunk in out])
        return _response(data, f"{UPLOAD}-advertisement")

    async def _upload(self, request: web.Request) -> web.StreamResponse:
        access, agent_id, name = self._check(request, READ)
        _version(request)
        _content_type(request, UPLOAD)
        with self._count(access):
            async with self._body(
                request,
                self._proposals.limits.fetch_body_bytes,
                access.id,
                self._while_allowed(access, agent_id, READ),
            ) as (body, _):
                # A client can start here, so this step follows the mirror too.
                stores, main = await self._proposals.clean_copy(agent_id, name)
                async with self._transfer():
                    # The upload of the body can take minutes.
                    self._check(request, READ)
                    return await self._send(
                        request,
                        stores.upload(main, stdin=body),
                        self._while_allowed(access, agent_id, READ),
                    )

    async def _send(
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
                asyncio.timeout(self._proposals.limits.fetch_seconds),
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
        except (MirrorError, TimeoutError, ConnectionError, _RefusedError) as err:
            if not response.prepared:
                raise
            # The client has a part. Only the end of the connection shows it that
            # the rest does not come.
            _LOG.warning("a fetch of a connected program stopped: %s", type(err))
            request.protocol.force_close()
            if request.transport is not None:
                # A close would first wait for the client to take the buffer.
                request.transport.abort()
        return response

    async def _receive(self, request: web.Request) -> web.StreamResponse:
        access, agent_id, name = self._check(request, PROPOSE)
        _content_type(request, RECEIVE)
        self._room()
        kind = f"{RECEIVE}-result"
        limits = self._proposals.limits
        allowed = self._while_allowed(access, agent_id, PROPOSE)
        try:
            with self._count(access):
                # Before the rest of the body: a refused push uses no disk space.
                head = await _head(request)
                push = read_push(io.BytesIO(head), limits.objects)
                if push is None:
                    # git tries the sign-in before it sends a large push.
                    return _response(b"", kind)
                self._proposals.admit(access, push)
                async with self._body(
                    request, limits.body_bytes, access.id, allowed, head
                ) as (body, size):
                    done = await self._proposals.push(
                        access,
                        agent_id,
                        name,
                        push,
                        body,
                        size,
                        place=self._transfer,
                        gone=lambda: _gone(request),
                    )
        except PushError as err:
            if err.push is None:
                raise _RefusedError(400, err.message) from None
            return _response(report(err.push, err.message), kind)
        return _response(report(push, done.refusal, done.note), kind)

    @asynccontextmanager
    async def _body(
        self,
        request: web.Request,
        limit: int,
        access_id: str,
        allowed: AbstractAsyncContextManager[None],
        head: bytes = b"",
    ) -> AsyncIterator[tuple[IO[bytes], int]]:
        """The body in a file with no name, and its size. aiohttp unpacked it: the
        limit counts the unpacked bytes. ``head`` is what the caller read already.
        ``allowed`` ends the upload with the access. The bodies of one access and all
        bodies together have a limit too, so nobody fills the disk and no access
        stops the pushes of the others."""
        length = request.content_length
        too_large = _RefusedError(413, f"the request is larger than {limit} bytes")
        if length is not None and length > limit:
            raise too_large
        body = await run_to_end(_open, self._proposals.work)
        size = held = 0
        try:
            async with allowed, asyncio.timeout(self._proposals.limits.fetch_seconds):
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
                    self._hold(access_id, len(chunk))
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
                self._held_of[access_id] -= held
                if not self._held_of[access_id]:
                    del self._held_of[access_id]

    def _hold(self, access_id: str, more: int) -> None:
        limits = self._proposals.limits
        if self._held_of[access_id] + more > limits.access_bodies_bytes:
            raise _RefusedError(
                429, "this program uploads too much at a time", Retry_After="60"
            )
        if self._held + more > limits.bodies_bytes:
            raise _full()
        self._held += more
        self._held_of[access_id] += more


async def _head(request: web.Request) -> bytes:
    """The start of a push: the command list and the header of the pack."""
    data = b""
    async with asyncio.timeout(STALL_SECONDS):
        while len(data) < head_size(data):
            chunk = await request.content.read(_READ_BYTES)
            if not chunk:
                break
            data += chunk
    return data


def _gone(request: web.BaseRequest) -> bool:
    transport = request.transport
    return transport is None or transport.is_closing()


def _full() -> _RefusedError:
    return _RefusedError(
        503, "hagent gets many pushes now; try again in a minute", Retry_After="60"
    )


def _open(folder: Path) -> IO[bytes]:
    """A new file that goes with its last handle, also when the app is killed. No
    buffer: git reads the same handle."""
    path = folder / uuid.uuid4().hex
    body = path.open("x+b", buffering=0)
    path.unlink()
    return body


def _response(data: bytes, kind: str) -> web.Response:
    return web.Response(
        body=data, content_type=f"application/x-{kind}", headers=_HEADERS
    )


def _version(request: web.Request) -> None:
    if "version=2" not in request.headers.get("Git-Protocol", "").split(":"):
        raise _RefusedError(
            400, "hagent needs version 2 of the git protocol (git 2.26 or newer)"
        )


def _content_type(request: web.Request, service: str) -> None:
    if request.content_type != f"application/x-{service}-request":
        raise _RefusedError(415, "this is no request of git")


def _secret(request: web.Request) -> str | None:
    """The secret of the request. Two headers: none counts."""
    found = request.headers.getall("Authorization", [])
    if len(found) != 1:
        return None
    scheme, _, value = found[0].partition(" ")
    value = value.strip()
    if scheme.lower() == "bearer":
        return value or None
    if scheme.lower() != "basic":
        return None
    try:
        text = base64.b64decode(value, validate=True).decode("utf-8")
    except binascii.Error, UnicodeDecodeError:
        return None
    return text.partition(":")[2] or None
