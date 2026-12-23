"""TASK-210.39: the HTTP messages of the egress proxy. The machine is hostile,
so a message with more than one meaning is an error."""

from __future__ import annotations

import asyncio
import importlib
import itertools
import re
from typing import Any

import pytest
from hagent_app.common import egress_hosts
from hagent_app.machine import egress_http
from hagent_app.machine.egress_http import (
    MAX_HEADERS,
    MAX_LINE,
    PART,
    STEP,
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


def _wire(data: bytes, limit: int = 1024) -> Wire:
    reader = asyncio.StreamReader(limit=limit)
    reader.feed_data(data)
    reader.feed_eof()
    return Wire(reader, limit)


async def test_a_head_has_a_limit_and_an_end() -> None:
    assert await _wire(b"").head() is None
    assert await _wire(b"a\r\nb\r\n\r\nrest").head() == b"a\r\nb"
    for data in (b"a\r\nb\r\n", b"a" * 2000, b"a" * 2000 + b"\r\n\r\n"):
        with pytest.raises(MessageError):
            await _wire(data).head()


async def _body(data: bytes, framing: Framing) -> tuple[bytes, bytes]:
    """The body and the bytes after it."""
    wire = _wire(data)
    parts = [part async for part in read_body(wire, framing)]
    return b"".join(parts), await wire.read(PART)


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
        b"3 x\r\nabc\r\n0\r\n\r\n",
        b"1;" + b"a" * MAX_LINE + b"\r\nx\r\n0\r\n\r\n",
        b"0\r\nX: " + b"a" * MAX_LINE + b"\r\n\r\n",
        b"a" * 2000,
    ],
)
async def test_a_wrong_chunk_is_an_error(data: bytes) -> None:
    with pytest.raises(MessageError):
        await _body(data, "chunked")


async def test_a_short_body_is_an_error() -> None:
    with pytest.raises(MessageError):
        await _body(b"abc", 5)


# ------------------------------------------------- the cost of a message (B1, I1)


def _first(node: Any) -> tuple[set[int], bool]:
    """The bytes that one part of a pattern can start with, and if it can be
    empty."""
    kind, value = str(node[0]), node[1]
    if kind == "LITERAL":
        return {value}, False
    if kind == "IN":
        found: set[int] = set()
        for name, item in value:
            if str(name) == "LITERAL":
                found.add(item)
            elif str(name) == "RANGE":
                found |= set(range(item[0], item[1] + 1))
            else:
                raise NotImplementedError(str(name))
        return found, False
    if kind in {"MAX_REPEAT", "POSSESSIVE_REPEAT"}:
        found, empty = _follow(list(value[2]))
        return found, empty or value[0] == 0
    if kind == "SUBPATTERN":
        return _follow(list(value[3]))
    if kind == "BRANCH":
        firsts = [_follow(list(x)) for x in value[1]]
        return set().union(*(f for f, _ in firsts)), any(e for _, e in firsts)
    raise NotImplementedError(kind)


def _follow(nodes: list[Any]) -> tuple[set[int], bool]:
    found: set[int] = set()
    for node in nodes:
        more, empty = _first(node)
        found |= more
        if not empty:
            return found, False
    return found, True


def _flat(nodes: Any) -> list[Any]:
    """The parts of a pattern with no capture groups around them."""
    found: list[Any] = []
    for node in nodes:
        if str(node[0]) == "SUBPATTERN":
            found += _flat(node[1][3])
        else:
            found.append(node)
    return found


def _splits(pattern: re.Pattern[Any]) -> bool:
    """An open repeat, and what comes after it can start with the same byte."""
    parser = importlib.import_module("re._parser")

    def check(nodes: list[Any]) -> bool:
        for i, node in enumerate(nodes):
            kind, value = str(node[0]), node[1]
            if kind == "BRANCH":
                if any(check(_flat(x)) for x in value[1]):
                    return True
            elif kind in {"MAX_REPEAT", "POSSESSIVE_REPEAT"}:
                if check(_flat(value[2])):
                    return True
                if (
                    kind == "MAX_REPEAT"
                    and value[1] == parser.MAXREPEAT
                    and _first(node)[0] & _follow(nodes[i + 1 :])[0]
                ):
                    return True
        return False

    return check(_flat(parser.parse(pattern.pattern, pattern.flags)))


def test_each_pattern_has_a_linear_cost() -> None:
    """The proxy reads hostile bytes on the event loop of the app. No pattern may
    have two neighbours that can share a run of bytes."""
    assert _splits(re.compile(rb"([a-z]+):[ \t]*([\t\x20-\x7e]*)"))
    assert not _splits(re.compile(rb"([a-z]+):[ \t]*+([\t\x20-\x7e]*)"))
    patterns = {
        name: value
        for module in (egress_http, egress_hosts)
        for name, value in vars(module).items()
        if isinstance(value, re.Pattern)
    }
    assert len(patterns) >= 8
    assert [name for name, value in patterns.items() if _splits(value)] == []


async def test_a_long_run_of_spaces_is_an_error() -> None:
    """The three places of a header line from outside."""
    line = b"X:" + b" " * 3000 + b"\x01"
    with pytest.raises(MessageError):
        parse_request(_get() + b"\r\n" + line)
    with pytest.raises(MessageError):
        parse_response(b"HTTP/1.1 200 OK\r\n" + line, b"GET")
    with pytest.raises(MessageError):
        await _body(b"0\r\n" + line + b"\r\n\r\n", "chunked")


async def test_small_chunks_are_joined_and_give_turns_back() -> None:
    """The test counts the bytes between two turns, not the time."""
    count = 20 * STEP
    data = b"1\r\nx\r\n" * count + b"0\r\n\r\n"
    wire = _wire(data, len(data))
    taken = 0
    turns = [0]

    def add(size: int) -> None:
        nonlocal taken
        taken += size

    async def pace() -> None:
        turns.append(taken)

    wire.count, wire.pace = add, pace
    parts = [part async for part in read_body(wire, "chunked")]
    assert b"".join(parts) == b"x" * count
    assert max(b - a for a, b in itertools.pairwise(turns)) <= 6 * STEP
    # A block of the reader ends a part too.
    assert len(parts) <= count // STEP + len(data) // PART + 2
    assert taken == len(data)


async def test_a_part_does_not_wait_for_the_next_chunk() -> None:
    """A host can send one line each minute: the proxy must not hold it."""
    reader = asyncio.StreamReader()
    body = read_body(Wire(reader, 1024), "chunked")
    reader.feed_data(b"3\r\nabc\r\n2\r\nd")
    assert await anext(body) == b"abcd"
    reader.feed_data(b"e\r\n0\r\n\r\n")
    assert [part async for part in body] == [b"e"]


@pytest.mark.parametrize("size", [1, 2, 3, 7])
async def test_a_body_in_pieces(size: int) -> None:
    """The bytes come in pieces of each size, and the next message stays."""
    reader = asyncio.StreamReader()
    wire = Wire(reader, 1024)
    data = b"GET /\r\n\r\n3;a=b\r\nabc\r\n0b\r\n01234567890\r\n0\r\nT: 1\r\n\r\nGET /2"

    async def feed() -> None:
        for at in range(0, len(data), size):
            reader.feed_data(data[at : at + size])
            await asyncio.sleep(0)
        reader.feed_eof()

    task = asyncio.create_task(feed())
    assert await wire.head() == b"GET /"
    parts = [part async for part in read_body(wire, "chunked")]
    assert b"".join(parts) == b"abc01234567890"
    rest = b""
    while more := await wire.read(PART):
        rest += more
    assert rest == b"GET /2"
    await task


async def test_all_bytes_count() -> None:
    """The extensions and the trailers, and a head with no end."""
    data = b"3;" + b"e" * 1000 + b"\r\nabc\r\n0\r\nX: " + b"t" * 500 + b"\r\n\r\n"
    wire, seen = _wire(data, 4096), list[int]()
    wire.count = seen.append
    assert [part async for part in read_body(wire, "chunked")] == [b"abc"]
    assert sum(seen) == len(data)
    for bad in (b"a" * 2000, b"a: b\r\n"):
        wire, seen = _wire(bad), []
        wire.count = seen.append
        with pytest.raises(MessageError):
            await wire.head()
        assert sum(seen) == len(bad)


def test_a_forwarded_message_has_one_framing() -> None:
    """The header of the client goes, and the proxy writes its own."""
    request = parse_request(_get("Transfer-Encoding: chunked"))
    assert request_head(request).count(b"transfer-encoding") == 1
    head = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked"
    for chunked in (True, False):
        answer = response_head(parse_response(head, b"GET"), chunked=chunked, keep=True)
        assert answer.count(b"transfer-encoding") == chunked
