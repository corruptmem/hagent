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

No error holds a part of the message.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from typing import Literal

from hagent_app.common.egress_hosts import (
    Host,
    HostError,
    host_text,
    parse_authority,
)

MAX_HEADERS = 100
# The bytes of one read of a body.
PART = 32 * 1024
_HTTP_PORT = 80
_TOKEN = rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
_REQUEST = re.compile(rb"(" + _TOKEN + rb") ([\x21-\x7e]+) HTTP/1\.([01])")
_STATUS = re.compile(rb"HTTP/1\.[01] ([1-9][0-9]{2})(?: ([\t\x20-\x7e\x80-\xff]*))?")
_HEADER = re.compile(rb"(" + _TOKEN + rb"):[ \t]*([\t\x20-\x7e\x80-\xff]*)")
_LENGTH = re.compile(rb"0|[1-9][0-9]{0,14}")
_CHUNK = re.compile(rb"([0-9A-Fa-f]{1,8})[ \t]*(?:;[\t\x20-\x7e\x80-\xff]*)?")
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


async def read_head(reader: asyncio.StreamReader) -> bytes | None:
    """The bytes of a head, with no empty line. ``None`` when the connection
    ended before it. The limit of ``reader`` is the limit of the head."""
    try:
        return (await reader.readuntil(b"\r\n\r\n"))[:-4]
    except asyncio.IncompleteReadError as err:
        if not err.partial:
            return None
        msg = "the head has no end"
        raise MessageError(msg) from None
    except asyncio.LimitOverrunError:
        msg = "the head is too large"
        raise MessageError(msg) from None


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
        found.append((match[1].lower(), match[2].rstrip(b" \t")))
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


async def read_body(
    reader: asyncio.StreamReader, framing: Framing
) -> AsyncIterator[bytes]:
    """The parts of a body, with no framing. Raise ``MessageError`` when the
    body is not valid or ends too early."""
    if framing == "end":
        while data := await reader.read(PART):
            yield data
        return
    if framing != "chunked":
        async for data in _exactly(reader, framing):
            yield data
        return
    while True:
        match = _CHUNK.fullmatch(await _line(reader))
        if match is None:
            msg = "a chunk is not valid"
            raise MessageError(msg)
        size = int(match[1], 16)
        if size == 0:
            break
        async for data in _exactly(reader, size):
            yield data
        if await _line(reader):
            msg = "a chunk has another length"
            raise MessageError(msg)
    # The trailers: check them and drop them.
    for _ in range(MAX_HEADERS + 1):
        line = await _line(reader)
        if not line:
            return
        _headers([line])
    msg = "the message has too many headers"
    raise MessageError(msg)


async def _exactly(reader: asyncio.StreamReader, size: int) -> AsyncIterator[bytes]:
    while size:
        data = await reader.read(min(size, PART))
        if not data:
            msg = "the body ended too early"
            raise MessageError(msg)
        size -= len(data)
        yield data


async def _line(reader: asyncio.StreamReader) -> bytes:
    try:
        return (await reader.readuntil(b"\r\n"))[:-2]
    except asyncio.IncompleteReadError, asyncio.LimitOverrunError:
        msg = "a line of the body has no end"
        raise MessageError(msg) from None


def packed(data: bytes, *, chunked: bool) -> bytes:
    """One part of a body in the framing of the receiver."""
    return b"%x\r\n%s\r\n" % (len(data), data) if chunked else data


LAST_CHUNK = b"0\r\n\r\n"
