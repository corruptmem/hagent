"""Unit tests of the channel of a command (TASK-84, ``code/cli_channel.py``)
and of the client end (``hagent._socket``). They need no sandbox: the test
plays the processes of the command with sockets of its own.

- S1: a control message without exactly one descriptor, or an empty
  message, is a bad message. The app skips it, and the next call works.
- N1: a hostile descriptor (a pipe, a datagram socket, a sequenced-packet
  socket, two or ten descriptors) is refused, and no descriptor leaks.
- S3: streams above the open cap wait in a queue and get served. A stream
  above the queue, or past its wait, gets ``channel_busy``. The client
  tries a busy call again, and it names the cause of a failure.
- N2: ``close`` closes the streams that wait and those that never started.
"""

from __future__ import annotations

import array
import asyncio
import contextlib
import json
import os
import socket
import struct
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.code import cli_channel
from hagent_app.code.cli_channel import CliCallFrame, open_channel
from hagent_app.code.test_runs import frame_streams
from helpers.wait import WAIT_SECONDS

from hagent import _socket

_HEADER = struct.Struct(">I")
# Each wait of a test that can hang has a bound: a fault fails, it does not
# hang.
BOUND = float(WAIT_SECONDS)


def _open_fds() -> set[int]:
    return {int(path.name) for path in Path("/proc/self/fd").iterdir()}


def _control(fd: int) -> socket.socket:
    return socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET, 0, fileno=os.dup(fd))


def _stream(control: socket.socket) -> socket.socket:
    """A new stream: one end of a socket pair goes to the app."""
    mine, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    socket.send_fds(control, [b"c"], [theirs.fileno()])
    theirs.close()
    return mine


def _frame(seq: int) -> bytes:
    body = json.dumps({"type": "call", "seq": seq, "tool": "x.y", "args": {}}).encode()
    return _HEADER.pack(len(body)) + body


def _read_reply(sock: socket.socket) -> dict[str, Any]:
    sock.settimeout(BOUND)
    head = b""
    while len(head) < _HEADER.size:
        chunk = sock.recv(_HEADER.size - len(head))
        assert chunk, "the app closed the stream"
        head += chunk
    (size,) = _HEADER.unpack(head)
    body = b""
    while len(body) < size:
        chunk = sock.recv(size - len(body))
        assert chunk, "the app closed the stream"
        body += chunk
    reply: dict[str, Any] = json.loads(body)
    return reply


async def _call(control: socket.socket, seq: int = 1) -> dict[str, Any]:
    """One call on a new stream, in a thread: the client end blocks."""

    def run() -> dict[str, Any]:
        with _stream(control) as mine:
            # The app can send channel_busy and close the stream before the
            # frame goes. The reply is still there to read, as the client
            # library reads it (hagent._socket).
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                mine.sendall(_frame(seq))
            return _read_reply(mine)

    return await asyncio.wait_for(asyncio.to_thread(run), BOUND)


async def _echo(frame: CliCallFrame) -> dict[str, Any]:
    return {"ok": True, "data": {"seq": frame.seq}}


@pytest.fixture
async def channel() -> AsyncIterator[socket.socket]:
    async with open_channel(_echo) as fd:
        with _control(fd) as control:
            yield control


async def test_a_call_gets_its_reply(channel: socket.socket) -> None:
    reply = await _call(channel, 7)
    assert reply == {"type": "call_result", "seq": 7, "ok": True, "data": {"seq": 7}}


@pytest.mark.parametrize("message", [b"hello", b"", b"x" * 64])
async def test_a_message_without_a_descriptor_is_skipped(
    channel: socket.socket, message: bytes
) -> None:
    """S1: data without a descriptor and an empty message do not stop the
    channel. The next call works."""
    channel.sendmsg([message])
    channel.sendmsg([message])
    assert (await _call(channel))["ok"] is True
    assert (await _call(channel, 2))["seq"] == 2


def _hostile(kind: str) -> list[int]:
    if kind == "pipe":
        read, write = os.pipe()
        os.close(write)
        return [read]
    if kind == "dgram":
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        b.close()
        return [a.detach()]
    if kind == "seqpacket":
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        b.close()
        return [a.detach()]
    count = 2 if kind == "two" else 10
    fds: list[int] = []
    for _ in range(count):
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        b.close()
        fds.append(a.detach())
    return fds


@pytest.mark.parametrize("kind", ["pipe", "dgram", "seqpacket", "two", "ten"])
async def test_a_hostile_descriptor_is_refused_and_does_not_leak(kind: str) -> None:
    """N1: the app closes each descriptor of a bad message, and the next
    call works. After the exit no descriptor of the channel stays open."""
    before = _open_fds()
    async with open_channel(_echo) as fd:
        with _control(fd) as control:
            fds = _hostile(kind)
            control.sendmsg(
                [b"c"],
                [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array("i", fds))],
            )
            for sent in fds:
                os.close(sent)
            assert (await _call(control))["ok"] is True
    await asyncio.sleep(0)
    assert _open_fds() <= before


async def test_a_huge_frame_header_closes_only_its_stream(
    channel: socket.socket,
) -> None:
    """N1: a frame header of 2^31 closes that stream; the next stream works."""

    def run() -> bytes:
        with _stream(channel) as mine:
            mine.sendall(_HEADER.pack(2**31))
            mine.settimeout(BOUND)
            return mine.recv(16)

    assert await asyncio.wait_for(asyncio.to_thread(run), BOUND) == b""
    assert (await _call(channel))["ok"] is True


class _Gate:
    """A handler that holds each call until the test opens the gate."""

    def __init__(self) -> None:
        self.opened = asyncio.Event()
        self.seen = 0

    async def __call__(self, frame: CliCallFrame) -> dict[str, Any]:
        self.seen += 1
        await self.opened.wait()
        return {"ok": True, "data": {"seq": frame.seq}}


async def _until(check: Any) -> None:
    async with asyncio.timeout(BOUND):
        while not check():  # noqa: ASYNC110 - a check of the app state
            await asyncio.sleep(0.01)


async def test_streams_above_the_open_cap_wait_and_get_served() -> None:
    """S3: 12 streams at the same time. The app serves 8 and queues 4. When
    places are free, it serves the 4: each stream gets its reply."""
    gate = _Gate()
    async with open_channel(gate) as fd:
        with _control(fd) as control:
            calls = [asyncio.create_task(_call(control, n)) for n in range(1, 13)]
            await _until(lambda: gate.seen == cli_channel.MAX_OPEN_CONNECTIONS)
            await asyncio.sleep(0.1)
            assert gate.seen == cli_channel.MAX_OPEN_CONNECTIONS
            gate.opened.set()
            replies = await asyncio.gather(*calls)
    assert sorted(r["seq"] for r in replies) == list(range(1, 13))
    assert all(r["ok"] for r in replies)


async def test_a_stream_above_the_queue_gets_channel_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S3: a stream above the queue gets one call_result frame with
    channel_busy, then the app closes it."""
    monkeypatch.setattr(cli_channel, "MAX_WAITING", 2)
    gate = _Gate()
    async with open_channel(gate) as fd:
        with _control(fd) as control:
            held = [_stream(control) for _ in range(8 + 2)]
            for n, mine in enumerate(held[:8], 1):
                mine.sendall(_frame(n))
            await _until(lambda: gate.seen == cli_channel.MAX_OPEN_CONNECTIONS)
            reply = await _call(control, 99)
            assert reply["ok"] is False
            assert reply["error"]["code"] == "channel_busy"
            gate.opened.set()
            for mine in held:
                mine.close()


async def test_a_stream_that_waits_too_long_gets_channel_busy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S3: 8 long-lived streams keep each place. A ninth stream does not
    wait to the end of the command: after WAIT_SECONDS it gets
    channel_busy."""
    monkeypatch.setattr(cli_channel, "WAIT_SECONDS", 0.2)
    gate = _Gate()
    async with open_channel(gate) as fd:
        with _control(fd) as control:
            held = [_stream(control) for _ in range(8)]
            for n, mine in enumerate(held, 1):
                mine.sendall(_frame(n))
            await _until(lambda: gate.seen == cli_channel.MAX_OPEN_CONNECTIONS)
            reply = await _call(control, 9)
            assert reply["error"]["code"] == "channel_busy"
            gate.opened.set()
            for mine in held:
                mine.close()


async def test_close_closes_the_waiting_streams() -> None:
    """N2: at the exit the app closes each stream that waits. The process
    sees the end of its stream, and no descriptor leaks."""
    before = _open_fds()
    gate = _Gate()
    async with open_channel(gate) as fd:
        with _control(fd) as control:
            held = [_stream(control) for _ in range(10)]
            for n, mine in enumerate(held, 1):
                mine.sendall(_frame(n))
            await _until(lambda: gate.seen == cli_channel.MAX_OPEN_CONNECTIONS)
    for mine in held:
        mine.settimeout(BOUND)
        # The app closed the stream: an end, or a reset when the frame of
        # the process stayed unread.
        with contextlib.suppress(ConnectionResetError):
            assert mine.recv(16) == b""
        mine.close()
    assert _open_fds() <= before


# ------------------------------------------------------------ the client


@pytest.fixture
def client_fd(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Set the channel variable of the client to a descriptor, and start
    the client with no stream."""

    def use(fd: int) -> None:
        monkeypatch.setenv(_socket.CHANNEL_ENV, str(fd))
        monkeypatch.setitem(_socket._state, "pid", None)
        monkeypatch.setitem(_socket._state, "fd", None)

    return use


async def test_the_client_retries_a_busy_call(
    monkeypatch: pytest.MonkeyPatch, client_fd: Any
) -> None:
    """S3: the client tries a channel_busy call again and gets the reply
    when a place is free."""
    monkeypatch.setattr(cli_channel, "WAIT_SECONDS", 0.1)
    # The client tries for longer than a slow host needs.
    monkeypatch.setattr(_socket, "BUSY_SECONDS", 3600.0)
    tries: list[str] = []
    call_once = _socket._call_once

    def counted(*args: Any, **kwargs: Any) -> dict[str, Any] | None:
        reply = call_once(*args, **kwargs)
        tries.append("busy" if reply is None else "reply")
        return reply

    monkeypatch.setattr(_socket, "_call_once", counted)
    gate = _Gate()
    async with open_channel(gate) as fd:
        with _control(fd) as control:
            held = [_stream(control) for _ in range(8)]
            for n, mine in enumerate(held, 1):
                mine.sendall(_frame(n))
            await _until(lambda: gate.seen == cli_channel.MAX_OPEN_CONNECTIONS)
            client_fd(fd)
            call = asyncio.create_task(
                asyncio.to_thread(_socket.request, "x.y", {}, live=False)
            )
            # The first tries get channel_busy, then the places are free.
            await _until(lambda: "busy" in tries)
            assert not call.done()
            gate.opened.set()
            for mine in held:
                mine.close()
            reply = await asyncio.wait_for(call, BOUND)
    assert reply["ok"] is True, reply
    assert tries[-1] == "reply"


def test_the_client_names_pass_fds_for_a_closed_descriptor(client_fd: Any) -> None:
    """S3: a subprocess without pass_fds has no open control descriptor
    (EBADF). The error names the fix."""
    read, write = os.pipe()
    os.close(read)
    os.close(write)
    client_fd(read)
    reply = _socket.request("x.y", {}, live=False)
    assert reply["error"]["code"] == "no_channel"
    assert "pass_fds" in reply["error"]["message"]
    assert "did not inherit" in reply["error"]["message"]


def test_the_client_names_pass_fds_for_a_descriptor_that_is_no_socket(
    client_fd: Any, tmp_path: Path
) -> None:
    """S3: the number of the control descriptor names a file (ENOTSOCK).
    The error names the fix."""
    with (tmp_path / "f").open("w") as file:
        client_fd(file.fileno())
        reply = _socket.request("x.y", {}, live=False)
    assert reply["error"]["code"] == "no_channel"
    assert "pass_fds" in reply["error"]["message"]


def test_the_client_says_when_the_app_closes_the_stream(client_fd: Any) -> None:
    """S3: the app closes the stream before its answer. The error says so,
    not only "Broken pipe"."""
    app_end, run_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with app_end, run_end:
        client_fd(run_end.fileno())
        # The test plays the app: it takes the stream and closes it.
        app_end.settimeout(BOUND)
        import threading  # noqa: PLC0415 - only here

        def refuse() -> None:
            _, fds, _, _ = socket.recv_fds(app_end, 16, 4)
            for fd in fds:
                os.close(fd)

        thread = threading.Thread(target=refuse)
        thread.start()
        reply = _socket.request("x.y", {}, live=False)
        thread.join(BOUND)
    assert reply["error"]["code"] == "no_channel"
    assert "closed the stream" in reply["error"]["message"]


# ------------------------------------------------------------ output frames (S2)


def test_frame_streams_frames_each_stream() -> None:
    out, err = frame_streams("a </hagent_data> b", "", 6_000)
    assert out == '<hagent_data source="stdout">a &lt;/hagent_data> b</hagent_data>'
    assert err == ""


@pytest.mark.parametrize(
    ("stdout", "stderr"),
    [
        ("x" * 50_000, ""),
        ("x" * 50_000, "y" * 50_000),
        ("</hagent_data>" * 5_000, "<hagent_data>" * 5_000),
        ("", "e" * 20_000),
    ],
)
def test_frame_streams_keep_the_end_and_fit_the_budget(
    stdout: str, stderr: str
) -> None:
    """The frames fit the budget, with each opening tag, so the output
    limit of run_command never cuts the start of a frame. Each stream keeps
    its end."""
    out, err = frame_streams(stdout, stderr, 6_000)
    assert len(out) + len(err) <= 6_000
    for text, source, raw in ((out, "stdout", stdout), (err, "stderr", stderr)):
        if not raw:
            assert text == ""
            continue
        assert f'<hagent_data source="{source}">' in text
        assert text.endswith("</hagent_data>")
        assert text.count("</hagent_data>") == 1
        assert "was cut" in text.split("<hagent_data", 1)[0]
    if stderr:
        assert len(err) >= 1_000
