"""The HTTP forward from the app to a port of a machine (design-machine
sections 7.3 and 8, TASK-210.6).

The outer shell forwards each declared port from a UNIX socket in the host
directory of the machine (an Incus proxy device with ``bind=host``). This
module sends one HTTP request to such a socket and streams the answer back.
The caller chooses the socket from the agent and the port row, never from the
request. So a request can reach only the port that the caller checked.

The rules for each forward:

- The request body is read in full, to a limit that the caller gives.
- The request loses the hop-by-hop headers (also each header that
  ``Connection`` names), ``Host``, ``Cookie``, the
  ``Forwarded`` headers, each ``Hagent-*`` or ``X-Hagent-*`` header and each
  header whose name has a ``_``. The
  port gets ``Host: 127.0.0.1:<port>``.
- The answer loses the hop-by-hop headers, each ``Hagent-*`` or
  ``X-Hagent-*`` header, ``Set-Cookie``, ``Clear-Site-Data`` and
  ``Service-Worker-Allowed``. A browser keeps one
  cookie jar for each host name, for all ports. So a cookie of one agent would
  reach the UI and the pages of each other agent on the same host. A caller
  can drop more headers (``drop``): a ``ui`` or ``api`` answer loses each
  policy and report header of the machine. A caller can keep only a list of
  headers (``keep``): a webhook answer on the UI origin keeps no header that
  acts on that origin.
- The path goes to the port as it is, encoded: no URL library removes a
  ``.`` or ``..`` segment.
- A ``Gate`` limits the forwards that are open at the same time for each
  port.
- The answer is not decoded: the bytes and ``Content-Encoding`` pass as they
  are.
- WebSocket upgrades do not pass.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from typing import Final, Protocol

import aiohttp
from aiohttp import web
from multidict import CIMultiDict, CIMultiDictProxy
from yarl import URL

_LOG = logging.getLogger(__name__)

CONNECT_SECONDS: Final = 10.0
# The time between two reads of the answer. A ui page can hold a stream (SSE)
# open, so there is no total limit.
READ_SECONDS: Final = 300.0

# RFC 9110 section 7.6.1, and the headers that name the client.
_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "content-length",
    }
)
_REQUEST_DROP = frozenset(
    {
        "host",
        "cookie",
        "forwarded",
        "x-forwarded-for",
        "x-forwarded-host",
        "x-forwarded-proto",
        "x-real-ip",
        "origin-agent-cluster",
    }
)
_RESPONSE_DROP = frozenset({"set-cookie", "clear-site-data", "service-worker-allowed"})
# The answer headers that a webhook answer keeps (``keep``). ``Location``
# passes only as a path of the same origin.
WEBHOOK_KEEP: Final = frozenset(
    {
        "content-type",
        "content-encoding",
        "cache-control",
        "etag",
        "last-modified",
        "retry-after",
        "allow",
        "location",
    }
)
# The forwards that can be open at the same time for one port.
MAX_OPEN: Final = 16
# The time that a request body can stop, as ``bodies.IDLE_SECONDS``.
IDLE_SECONDS: Final = 30.0


class PortDownError(RuntimeError):
    """The port does not answer: no socket, or nothing listens in the
    machine."""


class PortUnreachableError(PortDownError):
    """No connection to the host socket: the machine does not run."""


class PortTimeoutError(PortDownError):
    """The port has the request, but its answer did not start in time."""


class BodyTooLargeError(ValueError):
    """The request body is larger than the limit."""


class BodyTimeoutError(TimeoutError):
    """No new part of the request body came for ``IDLE_SECONDS``, or the
    body did not end before the deadline of the caller. Answer 408."""


class PortBusyError(RuntimeError):
    """The port has ``MAX_OPEN`` open forwards."""


class Gate:
    """The open forwards of each port, by a key of the caller (the agent and
    the port). A machine that answers slowly and a caller that sends many
    requests cannot hold more than ``limit`` sockets of one port."""

    def __init__(self, limit: int = MAX_OPEN) -> None:
        self.limit = limit
        self._open: dict[tuple[str, str], int] = {}

    @contextmanager
    def hold(self, key: tuple[str, str]) -> Iterator[None]:
        """Count one open forward. Raise ``PortBusyError``."""
        count = self._open.get(key, 0)
        if count >= self.limit:
            msg = f"the port has {self.limit} open calls"
            raise PortBusyError(msg)
        self._open[key] = count + 1
        try:
            yield
        finally:
            left = self._open[key] - 1
            if left:
                self._open[key] = left
            else:
                del self._open[key]


# The new value of a ``Location`` header, or ``None`` to drop the header.
type Relocate = Callable[[str], str | None]


def same_origin_path(value: str) -> bool:
    """True for a ``Location`` that is a path of the same origin."""
    return (
        value.startswith("/")
        and not value.startswith("//")
        and "\\" not in value
        and not any(ord(c) < 0x21 for c in value)  # noqa: PLR2004
    )


_OWN = ("hagent-", "x-hagent-")


def _named_hop(headers: CIMultiDictProxy[str] | CIMultiDict[str]) -> set[str]:
    """The headers that ``Connection`` names: they are for one hop too."""
    return {
        name.strip().lower()
        for value in headers.getall("Connection", ())
        for name in value.split(",")
    }


def request_headers(request: web.Request, port: int) -> CIMultiDict[str]:
    """The headers that go to the port."""
    out: CIMultiDict[str] = CIMultiDict()
    named = _named_hop(request.headers)
    for name, value in request.headers.items():
        lower = name.lower()
        # A name with "_": a WSGI server reads "Hagent_Sender" as
        # "Hagent-Sender". nginx drops such names too.
        if (
            "_" in lower
            or lower in _HOP
            or lower in named
            or lower in _REQUEST_DROP
            or lower.startswith(_OWN)
        ):
            continue
        out.add(name, value)
    out["Host"] = f"127.0.0.1:{port}"
    return out


def response_headers(
    headers: CIMultiDictProxy[str] | CIMultiDict[str],
    keep: Collection[str] | None = None,
    drop: Collection[str] = (),
    location: Relocate | None = None,
) -> CIMultiDict[str]:
    """The headers of the answer that go back to the caller. The headers of
    ``drop`` (lower case) do not pass. With ``keep``, only those headers pass
    (lower case), and ``Location`` only as a path of the same origin.
    ``location`` gives the new ``Location``, or ``None`` to drop it."""
    out: CIMultiDict[str] = CIMultiDict()
    named = _named_hop(headers)
    for name, found in headers.items():
        lower = name.lower()
        if (
            lower in _HOP
            or lower in named
            or lower in _RESPONSE_DROP
            or lower in drop
            or lower.startswith(_OWN)
        ):
            continue
        value = found
        if location is not None and lower == "location":
            moved = location(found)
            if moved is None:
                continue
            value = moved
        if keep is not None and (
            lower not in keep or (lower == "location" and not same_origin_path(value))
        ):
            continue
        out.add(name, value)
    return out


class Tap(Protocol):
    """Sees an answer while it passes. The methods must not raise or block."""

    def start(self, status: int, headers: Mapping[str, str]) -> None: ...

    def add(self, chunk: bytes) -> None: ...

    def end(self) -> None: ...


async def read_body(
    request: web.Request, limit: int, *, deadline: float | None = None
) -> bytes:
    """The request body, at most ``limit`` bytes. A body that sends no new
    part for ``IDLE_SECONDS``, or that does not end before ``deadline`` (a
    time of the event loop), ends. Raise ``BodyTooLargeError`` or
    ``BodyTimeoutError``."""
    if request.content_length is not None and request.content_length > limit:
        msg = f"the body is larger than {limit} bytes"
        raise BodyTooLargeError(msg)
    loop = asyncio.get_running_loop()
    data = bytearray()
    while True:
        wait = IDLE_SECONDS
        if deadline is not None:
            wait = min(wait, deadline - loop.time())
        try:
            async with asyncio.timeout(max(wait, 0.0)):
                chunk = await request.content.readany()
        except TimeoutError:
            msg = "the request body stopped"
            raise BodyTimeoutError(msg) from None
        if not chunk:
            return bytes(data)
        data += chunk
        if len(data) > limit:
            msg = f"the body is larger than {limit} bytes"
            raise BodyTooLargeError(msg)


def _down(err: Exception) -> type[PortDownError]:
    """The kind of a fault before the answer. A timeout of the connect is a
    ``ConnectionTimeoutError``, and one of the answer is each other timeout."""
    if isinstance(err, aiohttp.ClientConnectorError | aiohttp.ConnectionTimeoutError):
        return PortUnreachableError
    return PortTimeoutError if isinstance(err, TimeoutError) else PortDownError


async def forward(  # noqa: PLR0913 - one request and its parts
    request: web.Request,
    socket: str,
    port: int,
    path_qs: str,
    body: bytes,
    *,
    extra: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
    keep: Collection[str] | None = None,
    total: float | None = None,
    drop: Collection[str] = (),
    tap: Tap | None = None,
    location: Relocate | None = None,
) -> web.StreamResponse:
    """Send the request to the port behind ``socket`` and stream the answer.
    ``path_qs`` is the encoded path and query for the port. ``extra`` adds or
    replaces headers of the answer. ``headers`` replaces the request headers.
    ``keep`` is the list of answer headers that pass (``response_headers``).
    ``total`` limits the whole call, in seconds. ``drop`` is a list of answer
    headers (lower case) that do not pass. ``tap`` sees each part of the
    answer after the caller got it, and the end only of a whole answer.
    ``location`` changes the ``Location`` header (``response_headers``).
    Raise ``PortDownError`` when the port does not answer before the answer
    starts: ``PortUnreachableError`` when there was no connection, and
    ``PortTimeoutError`` when no answer came in time."""
    sent = request_headers(request, port) if headers is None else headers
    connector = aiohttp.UnixConnector(path=socket)
    timeout = aiohttp.ClientTimeout(
        total=total, sock_connect=CONNECT_SECONDS, sock_read=READ_SECONDS
    )
    session = aiohttp.ClientSession(
        connector=connector, timeout=timeout, auto_decompress=False
    )
    try:
        try:
            upstream = await session.request(
                request.method,
                URL(f"http://127.0.0.1:{port}{path_qs}", encoded=True),
                headers=sent,
                data=body if body or request.method not in {"GET", "HEAD"} else None,
                allow_redirects=False,
            )
        except (aiohttp.ClientError, OSError, TimeoutError) as err:
            msg = f"the port does not answer: {err}"
            raise _down(err)(msg) from err
        async with upstream:
            if tap is not None:
                tap.start(upstream.status, upstream.headers)
            response = web.StreamResponse(
                status=upstream.status,
                headers=response_headers(upstream.headers, keep, drop, location),
            )
            for name, value in (extra or {}).items():
                response.headers[name] = value
            if upstream.headers.get("Content-Length") is not None:
                response.content_length = int(upstream.headers["Content-Length"])
            await response.prepare(request)
            try:
                async for chunk in upstream.content.iter_any():
                    await response.write(chunk)
                    if tap is not None:
                        tap.add(chunk)
            except (aiohttp.ClientError, OSError, TimeoutError) as err:
                # The answer started: the caller cannot get an error any more.
                # Close the connection, so that the client does not wait for
                # the rest or read the next answer as a part of this one.
                _LOG.info("a port answer ended early: %s", err)
                response.force_close()
                if request.protocol is not None:
                    request.protocol.force_close()
                return response
            await response.write_eof()
            if tap is not None:
                tap.end()
            return response
    finally:
        await session.close()


async def fetch(  # noqa: PLR0913 - one request and its parts
    socket: str,
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    limit: int,
    seconds: float = 60.0,
) -> tuple[int, CIMultiDict[str], bytes]:
    """Send one request to a port and read the whole answer, at most
    ``limit`` bytes. Raise ``PortDownError`` or ``BodyTooLargeError``."""
    connector = aiohttp.UnixConnector(path=socket)
    timeout = aiohttp.ClientTimeout(total=seconds, sock_connect=CONNECT_SECONDS)
    sent: CIMultiDict[str] = CIMultiDict(headers or {})
    sent["Host"] = f"127.0.0.1:{port}"
    try:
        async with (
            aiohttp.ClientSession(connector=connector, timeout=timeout) as session,
            session.request(
                method,
                f"http://127.0.0.1:{port}{path}",
                headers=sent,
                data=body,
                allow_redirects=False,
            ) as upstream,
        ):
            data = bytearray()
            async for chunk in upstream.content.iter_any():
                data += chunk
                if len(data) > limit:
                    msg = f"the answer is larger than {limit} bytes"
                    raise BodyTooLargeError(msg)
            return upstream.status, CIMultiDict(upstream.headers), bytes(data)
    except (aiohttp.ClientError, OSError, TimeoutError) as err:
        msg = f"the port does not answer: {err}"
        raise PortDownError(msg) from err
