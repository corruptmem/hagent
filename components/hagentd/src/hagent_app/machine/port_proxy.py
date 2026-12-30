"""The HTTP forward from the app to a port of a machine (design-machine
sections 7.3 and 8, TASK-210.6).

The outer shell forwards each declared port from a UNIX socket in the host
directory of the machine (an Incus proxy device with ``bind=host``). This
module sends one HTTP request to such a socket and streams the answer back.
The caller chooses the socket from the agent and the port row, never from the
request. So a request can reach only the port that the caller checked.

The rules for each forward:

- The request body is read in full, to a limit that the caller gives.
- ``forward`` builds the headers of both directions. A caller gives a ``Rule``
  and the headers that the app sets, and never a header of its own choice.
- The request loses the hop-by-hop headers (also each header that
  ``Connection`` names), ``Host``, ``Cookie``, each header that only a proxy may
  set (``_FROM_PROXY``), each ``Hagent-*`` or ``X-Hagent-*`` header and each
  header whose name has a ``_``. The app read the body, so ``Expect`` does not
  pass. Each other header passes: a
  service names its own headers, for example the one of its signature. The
  port gets ``Host: 127.0.0.1:<port>`` and ``Accept-Encoding: identity``, so
  that a limit counts the bytes that the caller reads.
- aiohttp unpacks a body with an encoding that it knows. Then this encoding does
  not pass. A body with another encoding goes on as it came, with its
  ``Content-Encoding``. The app names no encoding for a body that it made itself.
- The answer keeps only the headers of the allow list of the ``Rule``. A browser
  keeps cookies and ``Strict-Transport-Security`` for a host name, for all ports.
  So such a header of one agent would act on the UI and on the pages of each other
  agent. An allow list also stops a header that a later browser knows.
- ``Location`` passes only as the caller of ``forward`` returns it (``location``).
- The path goes to the port as it is, encoded: no URL library removes a
  ``.`` or ``..`` segment.
- A ``Gate`` limits the forwards that are open at the same time for each
  port.
- The answer is not decoded: when a port packs its answer nevertheless, the bytes
  and ``Content-Encoding`` pass as they are.
- WebSocket upgrades do not pass.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Final, Protocol

import aiohttp
from aiohttp import web
from aiohttp.http_exceptions import HttpProcessingError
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
        "origin-agent-cluster",
        # The app read the whole body already.
        "expect",
        "accept-encoding",
    }
)
# The headers that only a proxy may set: who the client is, how it came, what it
# asked for, and who signed in. A partner on the internet sends none of them. This
# is a rule for the names, so it also finds the ones of the next proxy.
_FROM_PROXY = re.compile(
    r""".*forwarded.*
    | (.+-)?ip
    | via
    | (x-)?(real|original|rewrite|remote)-
      (addr|port|url|uri|host|path|method|proto|scheme|user|name|email|groups?)
    | (x-)?ssl-.+
    | x-(client-(cert|verify|dn)|(url-)?scheme|envoy|auth-request|authentik|webauth).*
    | x-(amzn-oidc|ms-client-principal|goog-(iap|authenticated)).*
    | (tailscale|cf-(connecting|access|visitor|ipcountry)|front-end-https).*""",
    re.VERBOSE,
)


@dataclass(frozen=True, slots=True)
class Rule:
    """The answer headers that pass a kind of forward, in lower case: the exact
    ``names``, and each name that starts with one of ``families``."""

    names: frozenset[str]
    families: tuple[str, ...] = ()

    def keeps(self, name: str) -> bool:
        return name in self.names or (
            name.startswith(self.families) and not name.startswith(_NEVER)
        )


# A name of a family that never passes: the names of the app, the ones that a web
# server in front of the app obeys, and the ones that make a browser load
# something that the policy of a page does not control.
_NEVER = (
    "x-hagent-",
    "x-accel-redirect",
    "x-accel-limit-rate",
    "x-accel-expires",
    "x-accel-charset",
    "x-sendfile",
    "x-lighttpd-",
    "x-litespeed-",
    "x-dns-prefetch-control",
    "x-sourcemap",
)
# The route is on the origin of the UI. So this list is short.
WEBHOOK: Final = Rule(
    frozenset(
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
)
# What describes an answer, for a program and for a page.
_CONTENT: Final = frozenset(
    {
        *WEBHOOK.names,
        "accept-patch",
        "accept-post",
        "accept-ranges",
        "age",
        "content-digest",
        "content-disposition",
        "content-language",
        "content-location",
        "content-range",
        "date",
        "deprecation",
        "digest",
        "expires",
        "idempotency-key",
        "pragma",
        "preference-applied",
        "proxy-status",
        "repr-digest",
        "request-id",
        "server",
        "server-timing",
        "sunset",
        "traceparent",
        "tracestate",
        "vary",
        "warning",
        "www-authenticate",
    }
)
# The names that programs choose themselves: ``X-`` is the custom, ``HX-`` is
# htmx, and the others belong to protocols of agents.
_FAMILIES = ("x-", "hx-", "a2a-", "mcp-", "ratelimit", "access-control-")
# No operation of A2A has a redirect.
A2A: Final = Rule(_CONTENT - {"location"}, _FAMILIES)
API: Final = Rule(_CONTENT | {"link"}, _FAMILIES)
# A page of the agent, in its own origin. A page can isolate itself more.
PAGE: Final = Rule(
    _CONTENT
    | {
        "cross-origin-embedder-policy",
        "cross-origin-opener-policy",
        "origin-agent-cluster",
        "permissions-policy",
        "timing-allow-origin",
    },
    _FAMILIES,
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


class BodyUnpackError(ValueError):
    """The request body does not unpack, or its framing is wrong. Answer 400."""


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


def _encodings(request: web.Request, *, new_body: bool) -> list[str]:
    """The values of ``Content-Encoding`` that are still true for the body."""
    if new_body:
        return []
    found = request.headers.getall("Content-Encoding", [])
    # What aiohttp unpacked: the last value, because the last encoding is outside.
    if (gone := request.message.compression) is not None:
        for index in reversed(range(len(found))):
            if found[index].lower() == gone:
                return [*found[:index], *found[index + 1 :]]
    return list(found)


def _passes(lower: str) -> bool:
    # A name with "_": a WSGI server reads "Hagent_Sender" as "Hagent-Sender". nginx
    # drops such names too.
    return not (
        "_" in lower
        or lower in _HOP
        or lower in _REQUEST_DROP
        or lower.startswith(_OWN)
        or _FROM_PROXY.fullmatch(lower)
    )


def reaches_port(name: str) -> bool:
    """A header with this name can come from the caller itself: it is not one of a
    connection, of a proxy or of the app."""
    return _passes(name.lower())


def request_headers(
    request: web.Request,
    port: int,
    own: Mapping[str, str] | None = None,
    *,
    new_body: bool = False,
    drop: str | None = None,
) -> CIMultiDict[str]:
    """The headers that go to the port. The app sets the ones of ``own``.
    ``new_body``: the app made the body itself. ``drop`` is one more header that does
    not pass."""
    out: CIMultiDict[str] = CIMultiDict()
    named = _named_hop(request.headers)
    for name, value in request.headers.items():
        lower = name.lower()
        if (
            not _passes(lower)
            or lower in named
            or lower == "content-encoding"
            or (drop is not None and lower == drop.lower())
        ):
            continue
        out.add(name, value)
    for value in _encodings(request, new_body=new_body):
        out.add("Content-Encoding", value)
    out["Host"] = f"127.0.0.1:{port}"
    out["Accept-Encoding"] = "identity"
    for name, value in (own or {}).items():
        out[name] = value
    return out


def answer_headers(
    rule: Rule,
    headers: CIMultiDictProxy[str] | CIMultiDict[str],
    location: Relocate | None = None,
    own: Mapping[str, str] | None = None,
) -> CIMultiDict[str]:
    """The headers of the answer that go back to the caller: the ones that
    ``rule`` keeps, and ``own``, which the app sets. ``location`` gives the new
    ``Location``, or ``None`` to drop it. With no ``location``, none passes."""
    out: CIMultiDict[str] = CIMultiDict()
    named = _named_hop(headers)
    for name, found in headers.items():
        lower = name.lower()
        if lower in _HOP or lower in named or not rule.keeps(lower):
            continue
        value: str | None = found
        if lower == "location":
            value = None if location is None else location(found)
        if value is not None:
            out.add(name, value)
    for name, value in (own or {}).items():
        out[name] = value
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
    time of the event loop), ends. Raise ``BodyTooLargeError``,
    ``BodyUnpackError`` or ``BodyTimeoutError``."""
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
        except (
            aiohttp.ClientPayloadError,
            web.RequestPayloadError,
            HttpProcessingError,
        ) as err:
            msg = f"the request body does not unpack: {type(err).__name__}"
            raise BodyUnpackError(msg) from None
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
    rule: Rule,
    sent: Mapping[str, str] | None = None,
    new_body: bool = False,
    drop: str | None = None,
    extra: Mapping[str, str] | None = None,
    total: float | None = None,
    tap: Tap | None = None,
    location: Relocate | None = None,
) -> web.StreamResponse:
    """Send the request to the port behind ``socket`` and stream the answer.
    ``path_qs`` is the encoded path and query for the port. ``rule`` names the
    answer headers that pass, and ``location`` changes the ``Location`` header
    (``answer_headers``). ``sent`` and ``extra`` are the headers that the app sets
    on the request and on the answer. ``new_body``: the app made ``body``
    itself. ``drop`` is a request header that does not pass. ``total`` limits the
    whole call, in seconds. ``tap`` sees each part of the answer after the
    caller got it, and the end only of a whole answer.
    Raise ``PortDownError`` when the port does not answer before the answer
    starts: ``PortUnreachableError`` when there was no connection, and
    ``PortTimeoutError`` when no answer came in time."""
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
                headers=request_headers(
                    request, port, sent, new_body=new_body, drop=drop
                ),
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
                headers=answer_headers(rule, upstream.headers, location, extra),
            )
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
    sent["Accept-Encoding"] = "identity"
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
