"""The runner client of the live radio streams (TASK-254.4).

A fake channel on a UNIX socket answers each connect with a scripted
response, then closes it. The addresses are made up.
"""

from __future__ import annotations

import json
import socket
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from test_runner import FakeHttp

from hagent_runner.channel import ChannelError
from hagent_runner.radio import EVENTS, RECORDS, RadioStream, parse_events, query_of
from hagent_runner.transport import ToolError, Transport


def sse(*events: tuple[str, Any, int | None]) -> bytes:
    out = b""
    for name, data, ident in events:
        if ident is not None:
            out += f"id: {ident}\n".encode()
        out += f"event: {name}\ndata: {json.dumps(data)}\n\n".encode()
    return out


def ok(body: bytes) -> bytes:
    return (
        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
        b"Connection: close\r\n\r\n" + body
    )


def refused(status: int, code: str) -> bytes:
    body = json.dumps({"error": {"code": code, "message": code}}).encode()
    return (
        f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    ).encode() + body


@contextmanager
def fake_channel(answers: list[bytes]) -> Iterator[tuple[str, list[str]]]:
    """Serve one answer for each connect. ``heads`` gets each request
    head."""
    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder) / "c.sock")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(path)
        server.listen(4)
        heads: list[str] = []

        def run() -> None:
            for answer in answers:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                head = b""
                while b"\r\n\r\n" not in head:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    head += chunk
                heads.append(head.decode())
                conn.sendall(answer)
                conn.close()

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            yield path, heads
        finally:
            server.close()
            thread.join(2)


def recorder(waits: list[float]) -> Callable[[float], bool]:
    """A ``sleep`` of the stream that records each wait and never stops."""

    def sleep(seconds: float) -> bool:
        waits.append(seconds)
        return False

    return sleep


def test_parse_events() -> None:
    lines = iter(
        [
            b"id: 7\n",
            b"event: record\n",
            b'data: {"rssi": -60}\n',
            b"\n",
            b": ping\n",
            b"\n",
            b"event: dropped\n",
            b'data: {"count": 2}\n',
            b"\n",
        ]
    )
    assert list(parse_events(lines)) == [
        {"event": "record", "id": "7", "data": {"rssi": -60}},
        {"event": "heartbeat", "id": None, "data": None},
        {"event": "dropped", "id": None, "data": {"count": 2}},
    ]


def test_query_of() -> None:
    assert query_of(
        {"address": ["AA:01", "AA:02"], "first": True, "kind": "device_new", "x": None}
    ) == [
        ("address", "AA:01"),
        ("address", "AA:02"),
        ("first", "true"),
        ("kind", "device_new"),
    ]


def test_a_record_stream_resumes_with_the_last_seq() -> None:
    answers = [
        ok(sse(("record", {"seq": 4}, 4), ("record", {"seq": 5}, 5))),
        ok(sse(("live", {"seq": 5}, None), ("record", {"seq": 6}, 6))),
    ]
    waits: list[float] = []
    with fake_channel(answers) as (path, heads):
        reader = RadioStream(
            RECORDS,
            {"address": ["AA:BB:CC:00:00:01"]},
            after=3,
            socket=path,
            sleep=recorder(waits),
        )
        got = []
        for event in reader.events():
            got.append((event["event"], event.get("seq")))
            if len(got) == 4:
                reader.stop.set()
                break
    assert got == [("record", 4), ("record", 5), ("live", None), ("record", 6)]
    assert "GET /radio/stream?address=AA%3ABB%3ACC%3A00%3A00%3A01 " in heads[0]
    assert "Last-Event-ID: 3" in heads[0]
    assert "Last-Event-ID: 5" in heads[1]
    # A connection that ended after data: the first wait again.
    assert waits == [1.0]


def test_the_wait_grows_while_the_channel_fails() -> None:
    answers = [refused(503, "radio_unavailable")] * 3 + [
        ok(sse(("present", {"devices": []}, None)))
    ]
    waits: list[float] = []
    with fake_channel(answers) as (path, heads):
        reader = RadioStream(EVENTS, {}, socket=path, sleep=recorder(waits))
        first = next(reader.events())
    assert first["event"] == "present"
    assert waits == [1.0, 2.0, 4.0]
    # An event stream sends no Last-Event-ID.
    assert all("Last-Event-ID" not in head for head in heads)


def test_a_refusal_raises() -> None:
    with fake_channel([refused(403, "scope_denied")]) as (path, _heads):
        reader = RadioStream(RECORDS, {}, socket=path, sleep=lambda _s: True)
        with pytest.raises(ChannelError) as caught:
            next(reader.events())
    assert caught.value.code == "scope_denied"


def test_an_error_in_the_stream_raises() -> None:
    error = {"error": {"code": "scope_denied", "message": "radio is off"}}
    answers = [ok(sse(("record", {}, 1), ("error", error, None)))]
    with fake_channel(answers) as (path, _heads):
        reader = RadioStream(RECORDS, {}, socket=path, sleep=lambda _s: True)
        events = reader.events()
        assert next(events)["seq"] == 1
        with pytest.raises(ChannelError) as caught:
            next(events)
    assert caught.value.code == "scope_denied"


def test_a_kept_reader_waits_long_after_a_refusal() -> None:
    answers = [refused(403, "scope_denied"), ok(sse(("present", {}, None)))]
    waits: list[float] = []
    with fake_channel(answers) as (path, _heads):
        reader = RadioStream(
            EVENTS,
            {},
            socket=path,
            keep_on_refusal=True,
            sleep=recorder(waits),
        )
        assert next(reader.events())["event"] == "present"
    assert waits == [60.0]


def test_the_transport_streams_only_in_an_invocation() -> None:
    transport = Transport(FakeHttp({}))
    with pytest.raises(ToolError) as caught:
        next(transport.stream(RECORDS, {}))
    assert caught.value.code == "no_invocation"
    transport.invocation_id = "inv-1"
    with pytest.raises(ToolError) as caught:
        next(transport.stream("/radio/history", {}))
    assert caught.value.code == "invalid_arguments"
    with fake_channel([refused(403, "scope_denied")]) as (path, _heads):
        transport.stream_socket = path
        with pytest.raises(ToolError) as caught:
            next(transport.stream(RECORDS, {}))
    assert caught.value.code == "scope_denied"


def test_a_since_stream_reconnects_with_the_last_seq() -> None:
    answers = [
        ok(sse(("record", {"seq": 4}, 4))),
        ok(sse(("record", {"seq": 5}, 5))),
    ]
    with fake_channel(answers) as (path, heads):
        reader = RadioStream(
            RECORDS,
            {"since": "2026-12-18T10:00:00+00:00"},
            socket=path,
            sleep=lambda _s: False,
        )
        events = reader.events()
        assert [next(events)["seq"], next(events)["seq"]] == [4, 5]
    assert "since=2026-12-18T10%3A00%3A00%2B00%3A00" in heads[1]
    assert "Last-Event-ID: 4" in heads[1]


def cut(body: bytes) -> bytes:
    """A chunked answer that the server cuts inside its second chunk (the
    app restarts, or it cancels the handler)."""
    return (
        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
        b"Transfer-Encoding: chunked\r\n\r\n"
        + f"{len(body):x}\r\n".encode()
        + body
        + b"\r\n40\r\npartial"
    )


def test_a_cut_chunked_stream_connects_again() -> None:
    """B-3: ``IncompleteRead`` is a failed connection, not an end."""
    answers = [
        cut(sse(("record", {"seq": 4}, 4))),
        ok(sse(("record", {"seq": 5}, 5))),
    ]
    with fake_channel(answers) as (path, heads):
        reader = RadioStream(RECORDS, {}, socket=path, sleep=lambda _s: False)
        events = reader.events()
        assert [next(events)["seq"], next(events)["seq"]] == [4, 5]
    assert reader.connects == 2
    assert "Last-Event-ID: 4" in heads[1]


def test_a_stream_ends_with_its_invocation() -> None:
    """M-5: a stream that outlives its invocation raises at the next item."""
    answers = [ok(sse(("record", {"seq": 4}, 4), ("record", {"seq": 5}, 5)))]
    transport = Transport(FakeHttp({}))
    transport.invocation_id = "inv-1"
    with fake_channel(answers) as (path, _heads):
        transport.stream_socket = path
        items = transport.stream(RECORDS, {})
        assert next(items)["seq"] == 4
        transport.invocation_id = "inv-2"
        with pytest.raises(ToolError) as caught:
            next(items)
    assert caught.value.code == "no_invocation"


def test_the_transport_checks_the_invocation_at_the_call() -> None:
    """M-5: the check runs when the code calls ``stream``, not at the first
    item."""
    transport = Transport(FakeHttp({}))
    with pytest.raises(ToolError) as caught:
        transport.stream(RECORDS, {})
    assert caught.value.code == "no_invocation"
