"""The HTTP/1 messages of the egress proxy (design-machine section 10).

The program in the machine is hostile, and it can send any bytes. This module is
strict: a message with more than one meaning is an error (``MessageError``), and
the proxy writes each message again from its parts. So two readers never see two
different messages (**request smuggling**).

- A line ends with CR LF. A bare CR or LF, a NUL, a folded header line and a
  space before the colon are errors.
- The length of a body has one source: one ``Content-Length``, or one
  ``Transfer-Encoding: chunked``. Two lengths, or both, are an error, also when
  they are equal.
- The proxy drops the chunk extensions and the trailers.
- The cost of each message grows linearly with its length, and each step of it is
  short: all agents share the event loop.

No error holds a part of the message.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Literal, NoReturn

from hagent_app.common.egress_hosts import (
    Host,
    HostError,
    host_text,
    parse_authority,
)

MAX_HEADERS = 100
# The bytes of one read of a body.
PART = 32 * 1024
# The chunks of one step. A chunk of one byte costs as much as a large one.
STEP = 500
# The bytes of the line of a chunk, and of a trailer.
MAX_LINE = 4096
_HTTP_PORT = 80
# A pattern must have no two neighbours with an open length that match the same
# byte: ``fullmatch`` then tries each split of a long run, and its cost grows with
# the square of the length (``test_each_pattern_has_a_linear_cost``).
_TOKEN = rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
_REQUEST = re.compile(rb"(" + _TOKEN + rb") ([\x21-\x7e]+) HTTP/1\.([01])")
_STATUS = re.compile(rb"HTTP/1\.[01] ([1-9][0-9]{2})(?: ([\t\x20-\x7e\x80-\xff]*))?")
_HEADER = re.compile(rb"(" + _TOKEN + rb"):([\t\x20-\x7e\x80-\xff]*)")
_LENGTH = re.compile(rb"0|[1-9][0-9]{0,14}")
_CHUNK = re.compile(rb"([0-9A-Fa-f]{1,8})([\t\x20-\x7e\x80-\xff]*)")
# The headers of one connection only. The proxy does not forward them.
_HOP = frozenset(
    {
        b"connection",
        b"keep-alive",
        b"proxy-authenticate",
        b"proxy-authorization",
        b"proxy-connection",
        b"te",
        b"trailer",
        b"transfer-encoding",
        b"upgrade",
    }
)
_NO_CONTENT = frozenset({204, 304})

type Headers = list[tuple[bytes, bytes]]
# The number of bytes, chunks, or all bytes up to the end of the connection.
type Framing = int | Literal["chunked", "end"]


class MessageError(Exception):
    """A message that is not valid, or that has more than one meaning."""


@dataclass(frozen=True, slots=True)
class Request:
    """One request of the machine. ``path`` is ``None`` for ``CONNECT``."""

    method: bytes
    host: Host
    port: int
    path: bytes | None
    headers: Headers
    framing: Framing
    # An HTTP/1.1 client: it knows chunks and ``100 Continue``.
    modern: bool
    keep: bool


@dataclass(frozen=True, slots=True)
class Response:
    status: int
    reason: bytes
    headers: Headers
    framing: Framing
    # The length that the headers name. An answer to HEAD has one and no body.
    length: int | None


async def _turn() -> None:
    """Let the other tasks of the app run."""
    await asyncio.sleep(0)


def _ignore(_count: int) -> None:
    return


class Wire:
    """The bytes of one side. Heads, bodies and tunnels come from it in their
    order, so the bytes after a message stay for the next one.

    ``pace`` runs before each step that costs CPU: a head, or some chunks.
    ``count`` gets the number of the bytes that a reader took, with all framing."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        limit: int,
        pace: Callable[[], Awaitable[None]] = _turn,
    ) -> None:
        self._reader = reader
        self._limit = limit
        self.pace = pace
        self.count: Callable[[int], None] = _ignore
        self._data = bytearray()
        # The bytes before this place are gone.
        self._place = 0

    @property
    def _waiting(self) -> int:
        return len(self._data) - self._place

    async def more(self) -> bool:
        """Wait for more bytes. False at the end of the connection."""
        del self._data[: self._place]
        self._place = 0
        block = await self._reader.read(PART)
        self._data += block
        return bool(block)

    def take(self, size: int) -> bytes:
        """At most ``size`` bytes that are there."""
        data = bytes(self._data[self._place : self._place + size])
        self._place += len(data)
        if data:
            self.count(len(data))
        return data

    def line(self) -> bytes | None:
        """The next line of a chunked body, or ``None`` when its end is not
        there yet."""
        end = self._data.find(b"\r\n", self._place, self._place + MAX_LINE + 2)
        if end >= 0:
            return self.take(end + 2 - self._place)[:-2]
        if self._waiting >= MAX_LINE + 2:
            self._end("a line of the body is too long")
        return None

    async def read(self, size: int) -> bytes:
        """At least one byte, and at most ``size``. Empty at the end."""
        if not self._waiting and not await self.more():
            return b""
        return self.take(size)

    async def head(self) -> bytes | None:
        """The bytes of a head, with no empty line. ``None`` when the connection
        ended before it."""
        seen = 0
        while True:
            end = self._data.find(b"\r\n\r\n", self._place + seen)
            size = self._waiting if end < 0 else end - self._place
            if size > self._limit:
                self._end("the head is too large")
            if end >= 0:
                head = self.take(size + 4)[:-4]
                await self.pace()
                return head
            # Each byte gets one look, also when the bytes come one by one.
            seen = max(0, size - 3)
            if not await self.more():
                if not size:
                    return None
                self._end("the head has no end")

    def _end(self, msg: str) -> NoReturn:
        """The bytes are no message. Count them too."""
        self.take(self._waiting)
        raise MessageError(msg)


def _headers(lines: list[bytes]) -> Headers:
    if len(lines) > MAX_HEADERS:
        msg = "the message has too many headers"
        raise MessageError(msg)
    found: Headers = []
    for line in lines:
        match = _HEADER.fullmatch(line)
        if match is None:
            msg = "a header line is not valid"
            raise MessageError(msg)
        found.append((match[1].lower(), match[2].strip(b" \t")))
    return found


def _values(headers: Headers, name: bytes) -> list[bytes]:
    return [v for k, v in headers if k == name]


def _options(headers: Headers) -> set[bytes]:
    """The words of the ``Connection`` headers."""
    return {
        word.strip().lower()
        for value in _values(headers, b"connection")
        for word in value.split(b",")
    }


def _framing(headers: Headers, *, modern: bool) -> Framing | None:
    """The framing that the headers name, or ``None``."""
    lengths = _values(headers, b"content-length")
    codings = _values(headers, b"transfer-encoding")
    if len(lengths) + len(codings) > 1:
        msg = "the message has more than one length"
        raise MessageError(msg)
    if codings:
        if codings[0].lower() != b"chunked" or not modern:
            msg = "the transfer encoding is not supported"
            raise MessageError(msg)
        return "chunked"
    if lengths:
        if not _LENGTH.fullmatch(lengths[0]):
            msg = "the length is not valid"
            raise MessageError(msg)
        return int(lengths[0])
    return None


def parse_request(head: bytes) -> Request:
    """Parse the head of a request. Raise ``MessageError``."""
    first, *lines = head.split(b"\r\n")
    match = _REQUEST.fullmatch(first)
    if match is None:
        msg = "the request line is not valid"
        raise MessageError(msg)
    method, target, minor = match[1], match[2].decode("ascii"), match[3]
    modern = minor == b"1"
    headers = _headers(lines)
    framing = _framing(headers, modern=modern) or 0
    options = _options(headers) | {
        word.strip().lower()
        for value in _values(headers, b"proxy-connection")
        for word in value.split(b",")
    }
    if method == b"CONNECT":
        if framing:
            msg = "CONNECT has no body"
            raise MessageError(msg)
        host, port = _authority(target, None)
        return Request(method, host, port, None, headers, 0, modern, keep=False)
    if target[:7].lower() != "http://":
        msg = "the target must be a full http:// address (use CONNECT for TLS)"
        raise MessageError(msg)
    end = re.search(r"[/?#]", target[7:])
    cut = len(target) if end is None else 7 + end.start()
    host, port = _authority(target[7:cut], _HTTP_PORT)
    path = target[cut:]
    if "#" in path:
        msg = "the target is not valid"
        raise MessageError(msg)
    _check_host(headers, host, port, modern=modern)
    return Request(
        method,
        host,
        port,
        (path if path.startswith("/") else f"/{path}").encode("ascii"),
        headers,
        framing,
        modern,
        keep=modern and b"close" not in options,
    )


def _authority(text: str, default: int | None) -> tuple[Host, int]:
    try:
        return parse_authority(text, default)
    except HostError as err:
        raise MessageError(str(err)) from None


def _check_host(headers: Headers, host: Host, port: int, *, modern: bool) -> None:
    """The ``Host`` header must name the target of the request line."""
    values = _values(headers, b"host")
    if not values and not modern:
        return
    if len(values) != 1:
        msg = "the request needs one Host header"
        raise MessageError(msg)
    if _authority(values[0].decode("latin-1"), _HTTP_PORT) != (host, port):
        msg = "the Host header is not the host of the request line"
        raise MessageError(msg)


def parse_response(head: bytes, method: bytes) -> Response:
    """Parse the head of the response to ``method``. Raise ``MessageError``."""
    first, *lines = head.split(b"\r\n")
    match = _STATUS.fullmatch(first)
    if match is None:
        msg = "the status line is not valid"
        raise MessageError(msg)
    status = int(match[1])
    headers = _headers(lines)
    framing = _framing(headers, modern=True)
    length = framing if isinstance(framing, int) and status != 204 else None  # noqa: PLR2004
    if method == b"HEAD" or status in _NO_CONTENT or status < 200:  # noqa: PLR2004
        framing = 0
    return Response(
        status,
        match[2] or b"",
        headers,
        "end" if framing is None else framing,
        length,
    )


def _forwarded(headers: Headers, drop: Iterable[bytes]) -> Headers:
    gone = _HOP | _options(headers) | set(drop)
    return [(k, v) for k, v in headers if k not in gone]


def _head(first: bytes, headers: Headers) -> bytes:
    lines = [first, *(b"%s: %s" % h for h in headers)]
    return b"\r\n".join(lines) + b"\r\n\r\n"


def request_head(request: Request) -> bytes:
    """The head for the target. The ``Host`` and the framing come from the
    parsed request. One connection carries one request."""
    host = host_text(request.host)
    if request.port != _HTTP_PORT:
        host = f"{host}:{request.port}"
    headers = [
        (b"host", host.encode("ascii")),
        *_forwarded(request.headers, (b"host", b"content-length", b"expect")),
    ]
    if request.framing == "chunked":
        headers.append((b"transfer-encoding", b"chunked"))
    elif request.framing or _values(request.headers, b"content-length"):
        headers.append((b"content-length", str(request.framing).encode()))
    headers.append((b"connection", b"close"))
    return _head(
        b"%s %s HTTP/1.1" % (request.method, request.path or b"/"),
        headers,
    )


def wants_continue(request: Request) -> bool:
    """The client waits for ``100 Continue`` before it sends the body."""
    found = [v.lower() for v in _values(request.headers, b"expect")]
    return request.modern and bool(request.framing) and b"100-continue" in found


def response_head(response: Response, *, chunked: bool, keep: bool) -> bytes:
    """The head for the client. The proxy writes the length itself: a
    ``Connection`` header of the target cannot take it away."""
    headers = _forwarded(response.headers, (b"content-length",))
    if chunked:
        headers.append((b"transfer-encoding", b"chunked"))
    elif response.length is not None:
        headers.append((b"content-length", str(response.length).encode()))
    headers.append((b"connection", b"keep-alive" if keep else b"close"))
    return _head(b"HTTP/1.1 %d %s" % (response.status, response.reason), headers)


async def read_body(wire: Wire, framing: Framing) -> AsyncIterator[bytes]:
    """The parts of a body, with no framing. Raise ``MessageError`` when the
    body is not valid or ends too early."""
    if framing == "end":
        while data := await wire.read(PART):
            yield data
    elif framing == "chunked":
        async for data in _chunks(wire):
            yield data
    else:
        while framing:
            data = await wire.read(min(framing, PART))
            if not data:
                msg = "the body ended too early"
                raise MessageError(msg)
            framing -= len(data)
            yield data


async def _chunks(wire: Wire) -> AsyncIterator[bytes]:
    """The data of a chunked body. It joins the small chunks that are there, and
    waits for no more bytes while it has data to give."""
    chunks = _Chunks(wire)
    while not chunks.ended:
        await wire.pace()
        if data := chunks.step():
            yield data
        elif not chunks.ended and chunks.starved and not await wire.more():
            msg = "the body ended too early"
            raise MessageError(msg)
    # The trailers: check them and drop them.
    for _ in range(MAX_HEADERS + 1):
        while (line := wire.line()) is None:
            if not await wire.more():
                msg = "the trailers have no end"
                raise MessageError(msg)
        if not line:
            return
        _headers([line])
    msg = "the message has too many headers"
    raise MessageError(msg)


class _Chunks:
    """The reader of the chunks of one body, with no wait."""

    def __init__(self, wire: Wire) -> None:
        self._wire = wire
        # The bytes of the open chunk that are still to come, and the state: the
        # end of its data was there, but not its line end.
        self._left = 0
        self._close = False
        # The last chunk was there.
        self.ended = False
        # The last step stopped because it needs more bytes.
        self.starved = False

    def step(self) -> bytes:
        """The data of at most ``STEP`` chunks and ``PART`` bytes."""
        parts: list[bytes] = []
        room = PART
        self.starved = False
        for _ in range(STEP):
            if not self._left and not self._open():
                break
            data = self._wire.take(min(self._left, room))
            parts.append(data)
            self._left -= len(data)
            room -= len(data)
            if self._left:
                self.starved = room > 0
                break
        return b"".join(parts)

    def _open(self) -> bool:
        """Read the end of the last chunk and the size of the next one. False
        at the last chunk, or when bytes are missing."""
        if self._close:
            end = self._wire.line()
            if end is None:
                self.starved = True
                return False
            if end:
                msg = "a chunk has another length"
                raise MessageError(msg)
            self._close = False
        line = self._wire.line()
        if line is None:
            self.starved = True
            return False
        match = _CHUNK.fullmatch(line)
        rest = b"" if match is None else match[2].lstrip(b" \t")
        if match is None or (rest and not rest.startswith(b";")):
            msg = "a chunk is not valid"
            raise MessageError(msg)
        self._left = int(match[1], 16)
        self.ended = not self._left
        self._close = True
        return not self.ended


def packed(data: bytes, *, chunked: bool) -> bytes:
    """One part of a body in the framing of the receiver."""
    return b"%x\r\n%s\r\n" % (len(data), data) if chunked else data


LAST_CHUNK = b"0\r\n\r\n"
