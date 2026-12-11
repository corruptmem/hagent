"""TASK-210.39: the HTTP messages of the egress proxy. The machine is hostile,
so a message with more than one meaning is an error."""

from __future__ import annotations

import asyncio

import pytest
from hagent_app.machine.egress_http import (
    MAX_HEADERS,
    Framing,
    MessageError,
    parse_request,
    parse_response,
    read_body,
    read_head,
    request_head,
    response_head,
)


def _get(*headers: str, line: str = "GET http://a.example/x HTTP/1.1") -> bytes:
    return "\r\n".join([line, "Host: a.example", *headers]).encode("latin-1")


def test_connect_names_the_target() -> None:
    found = parse_request(b"CONNECT A.example.:443 HTTP/1.1\r\nHost: evil.test")
    assert (found.host, found.port, found.path) == ("a.example", 443, None)
    assert not found.keep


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
    "head",
    [
        b"GET http://a.example/ HTTP/1.1",
        b"GET http://a.example/ HTTP/1.1\r\nHost: b.example",
        b"GET http://a.example/ HTTP/1.1\r\nHost: a.example:81",
        b"GET http://a.example/ HTTP/1.1\r\nHost:",
        b"GET http://a.example/ HTTP/1.0\r\nHost: b.example",
        b"POST http://a.example/ HTTP/1.0\r\nTransfer-Encoding: chunked",
        b"CONNECT a.example:443 HTTP/1.1\r\nContent-Length: 5",
        b"CONNECT a.example:443 HTTP/1.1\r\nTransfer-Encoding: chunked",
    ],
)
def test_more_wrong_heads(head: bytes) -> None:
    with pytest.raises(MessageError):
        parse_request(head)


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


def test_a_response_cannot_take_its_length_away() -> None:
    found = parse_response(
        b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: content-length", b"GET"
    )
    assert b"content-length: 4\r\n" in response_head(found, chunked=False, keep=True)


@pytest.mark.parametrize(
    "head",
    [
        b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nContent-Length: 4",
        b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\nTransfer-Encoding: chunked",
        b"HTTP/1.1 099 X",
        b"HTTP/2 200 OK",
        b"ICY 200 OK",
        b"HTTP/1.1 200 OK\r\nX: a\rb",
    ],
)
def test_a_wrong_response_is_an_error(head: bytes) -> None:
    with pytest.raises(MessageError):
        parse_response(head, b"GET")


def _reader(data: bytes, limit: int = 1024) -> asyncio.StreamReader:
    reader = asyncio.StreamReader(limit=limit)
    reader.feed_data(data)
    reader.feed_eof()
    return reader


async def test_a_head_has_a_limit_and_an_end() -> None:
    assert await read_head(_reader(b"")) is None
    assert await read_head(_reader(b"a\r\nb\r\n\r\nrest")) == b"a\r\nb"
    for data in (b"a\r\nb\r\n", b"a" * 2000, b"a" * 2000 + b"\r\n\r\n"):
        with pytest.raises(MessageError):
            await read_head(_reader(data))


async def _body(data: bytes, framing: Framing) -> tuple[bytes, bytes]:
    """The body and the bytes after it."""
    reader = _reader(data)
    parts = [part async for part in read_body(reader, framing)]
    return b"".join(parts), await reader.read()


async def test_a_body_takes_only_its_own_bytes() -> None:
    assert await _body(b"abcdeGET /", 5) == (b"abcde", b"GET /")
    chunks = b"3\r\nabc\r\n2;ext=1\r\nde\r\n0\r\nTrailer: x\r\n\r\nGET /"
    assert await _body(chunks, "chunked") == (b"abcde", b"GET /")
    assert await _body(b"abcde", "end") == (b"abcde", b"")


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
        b"a" * 2000,
    ],
)
async def test_a_wrong_chunk_is_an_error(data: bytes) -> None:
    with pytest.raises(MessageError):
        await _body(data, "chunked")


async def test_a_short_body_is_an_error() -> None:
    with pytest.raises(MessageError):
        await _body(b"abc", 5)
