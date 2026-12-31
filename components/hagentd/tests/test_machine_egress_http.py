"""TASK-210.39: the HTTP messages of the egress proxy. The machine is hostile,
so a message with more than one meaning is an error."""

from __future__ import annotations

import asyncio

import pytest
from hagent_app.machine.egress_http import (
    MAX_HEADERS,
    MAX_LINE,
    PART,
    Framing,
    MessageError,
    Wire,
    parse_request,
    parse_response,
    read_body,
    request_head,
    response_head,
)


def _get(*headers: str, line: str = "GET http://a.example/x HTTP/1.1") -> bytes:
    return "\r\n".join([line, "Host: a.example", *headers]).encode("latin-1")


def test_a_plain_request_is_written_again_from_its_parts() -> None:
    head = (
        b"POST http://A.example:8080?q=1 HTTP/1.1\r\n"
        b"host: a.example.:8080\r\n"
        b"Proxy-Authorization: Basic eA==\r\n"
        b"Proxy-Connection: keep-alive\r\n"
        b"Connection: keep-alive, X-Hop\r\n"
        b"X-Hop: 1\r\n"
        b"Upgrade: websocket\r\n"
        b"X-Stay:  yes \r\n"
        b"Content-Length: 3"
    )
    found = parse_request(head)
    assert (found.host, found.port, found.path) == ("a.example", 8080, b"/?q=1")
    assert found.framing == 3
    assert found.keep
    assert request_head(found) == (
        b"POST /?q=1 HTTP/1.1\r\n"
        b"host: a.example:8080\r\n"
        b"x-stay: yes\r\n"
        b"content-length: 3\r\n"
        b"connection: close\r\n\r\n"
    )


def test_a_connection_header_cannot_take_the_length_away() -> None:
    found = parse_request(_get("Connection: content-length, host", "Content-Length: 5"))
    head = request_head(found)
    assert b"content-length: 5\r\n" in head
    assert b"host: a.example\r\n" in head


@pytest.mark.parametrize(
    "line",
    [
        "GET /x HTTP/1.1",
        "GET a.example/x HTTP/1.1",
        "GET * HTTP/1.1",
        "GET https://a.example/ HTTP/1.1",
        "GET ftp://a.example/ HTTP/1.1",
        "GET http:///x HTTP/1.1",
        "GET http://user@a.example/ HTTP/1.1",
        "GET http://a.example\\@evil.test/ HTTP/1.1",
        "GET http://a.example%2f/ HTTP/1.1",
        "GET http://a.example/#x HTTP/1.1",
        "GET http://127.1/ HTTP/1.1",
        "GET  http://a.example/ HTTP/1.1",
        "GET http://a.example/ x HTTP/1.1",
        "GET\thttp://a.example/ HTTP/1.1",
        "GET http://a.example/ HTTP/2.0",
        "GET http://a.example/ HTTP/1.1 ",
        "GET http://a.example/",
        " GET http://a.example/ HTTP/1.1",
        "G(T http://a.example/ HTTP/1.1",
        "GET http://a.example/\xe9 HTTP/1.1",
        "CONNECT a.example HTTP/1.1",
        "CONNECT http://a.example:443 HTTP/1.1",
        "CONNECT user@a.example:443 HTTP/1.1",
        "CONNECT a.example:443/x HTTP/1.1",
        "CONNECT a.example:99999 HTTP/1.1",
        "CONNECT ::1:443 HTTP/1.1",
        "",
    ],
)
def test_a_wrong_request_line_is_an_error(line: str) -> None:
    with pytest.raises(MessageError) as caught:
        parse_request(_get(line=line))
    assert "/x" not in str(caught.value)


@pytest.mark.parametrize(
    "headers",
    [
        # Two lengths, and length with chunked.
        ["Content-Length: 5", "Content-Length: 5"],
        ["Content-Length: 5", "Content-Length: 6"],
        ["Content-Length: 5, 5"],
        ["Content-Length: 5", "Transfer-Encoding: chunked"],
        ["Transfer-Encoding: chunked", "Transfer-Encoding: chunked"],
        ["Transfer-Encoding: gzip, chunked"],
        ["Transfer-Encoding: chunked, identity"],
        ["Transfer-Encoding: xchunked"],
        ["Transfer-Encoding: identity"],
        ["Transfer-Encoding:"],
        ["Transfer-Encoding: \x0bchunked"],
        ["Content-Length: +5"],
        ["Content-Length: -5"],
        ["Content-Length: 0x5"],
        ["Content-Length: 05"],
        ["Content-Length: 5 5"],
        ["Content-Length:"],
        ["Content-Length: 1000000000000000"],
        # Header lines that two readers can read in two ways.
        ["Content-Length : 5"],
        [" folded: 1"],
        ["X: 1", "\tfolded"],
        ["no colon"],
        [": empty"],
        ["X: a\nContent-Length: 5"],
        ["X: a\rContent-Length: 5"],
        ["X: a\x00b"],
        ["X\x00: a"],
        # The Host header.
        ["Host: a.example"],
        ["Host: evil.test"],
        [f"X-{i}: 1" for i in range(MAX_HEADERS)],
    ],
)
def test_a_header_with_two_meanings_is_an_error(headers: list[str]) -> None:
    with pytest.raises(MessageError):
        parse_request(_get(*headers, line="POST http://a.example/ HTTP/1.1"))


@pytest.mark.parametrize(
    ("head", "method", "framing", "length"),
    [
        (b"HTTP/1.1 200 OK\r\nContent-Length: 4", b"GET", 4, 4),
        (b"HTTP/1.1 200 OK\r\nContent-Length: 4", b"HEAD", 0, 4),
        (b"HTTP/1.1 304 X\r\nContent-Length: 4", b"GET", 0, 4),
        (b"HTTP/1.1 204 No Content", b"GET", 0, None),
        (b"HTTP/1.1 100 Continue", b"GET", 0, None),
        (b"HTTP/1.1 200\r\nTransfer-Encoding: chunked", b"GET", "chunked", None),
        (b"HTTP/1.0 200 OK", b"GET", "end", None),
    ],
)
def test_the_framing_of_a_response(
    head: bytes, method: bytes, framing: Framing, length: int | None
) -> None:
    found = parse_response(head, method)
    assert (found.framing, found.length) == (framing, length)


def _wire(data: bytes, limit: int = 1024) -> Wire:
    reader = asyncio.StreamReader(limit=limit)
    reader.feed_data(data)
    reader.feed_eof()
    return Wire(reader, limit)


async def _body(data: bytes, framing: Framing) -> tuple[bytes, bytes]:
    """The body and the bytes after it."""
    wire = _wire(data)
    parts = [part async for part in read_body(wire, framing)]
    return b"".join(parts), await wire.read(PART)


@pytest.mark.parametrize(
    "data",
    [
        b"3\r\nabcd\r\n0\r\n\r\n",
        b"3\nabc\r\n0\r\n\r\n",
        b"0x3\r\nabc\r\n0\r\n\r\n",
        b"-3\r\nabc\r\n0\r\n\r\n",
        b"+3\r\nabc\r\n0\r\n\r\n",
        b" 3\r\nabc\r\n0\r\n\r\n",
        b"3;a\nb\r\nabc\r\n0\r\n\r\n",
        b"\r\nabc\r\n0\r\n\r\n",
        b"123456789\r\nabc",
        b"3\r\nabc\r\n",
        b"3\r\nab",
        b"0\r\nbad trailer\r\n\r\n",
        b"0\r\nX: 1\r\n",
        b"3 x\r\nabc\r\n0\r\n\r\n",
        b"1;" + b"a" * MAX_LINE + b"\r\nx\r\n0\r\n\r\n",
        b"0\r\nX: " + b"a" * MAX_LINE + b"\r\n\r\n",
        b"a" * 2000,
    ],
)
async def test_a_wrong_chunk_is_an_error(data: bytes) -> None:
    with pytest.raises(MessageError):
        await _body(data, "chunked")


# ------------------------------------------------- the cost of a message (B1, I1)


def test_a_forwarded_message_has_one_framing() -> None:
    """The header of the client goes, and the proxy writes its own."""
    request = parse_request(_get("Transfer-Encoding: chunked"))
    assert request_head(request).count(b"transfer-encoding") == 1
    head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked"
    for chunked in (True, False):
        answer = response_head(parse_response(head, b"GET"), chunked=chunked, keep=True)
        assert answer.count(b"transfer-encoding") == chunked
