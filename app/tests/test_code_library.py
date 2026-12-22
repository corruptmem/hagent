"""Tests of the client library and of the call frames (TASK-66.5).

- The generated modules of ``client/src/hagent`` match the tool registry.
- The library validates the arguments, omits the arguments that the caller
  did not give, and raises ``ToolError`` with the code of the app.
- The channel: the call frame has no identity fields, the app checks the
  frame length before it reads the body, and a reply above the frame limit
  becomes ``result_too_large``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import struct
import zipfile
from pathlib import Path
from typing import Any

import pytest
from hagent_app.client_library import generate as library
from hagent_app.code import wheel
from hagent_app.code.bootstrap import MAX_FRAME
from hagent_app.code.channel import CallFrame, FrameError, call_result, read_frame
from hagent_app.envs import files
from helpers.code import Rig, make_rig
from helpers.wait import WAIT_SECONDS


@pytest.fixture
async def rig(tmp_path: Path) -> Any:
    built = await make_rig(tmp_path, client=True)
    yield built
    await built.close()


def code(text: str) -> str:
    return text.strip() + "\n"


# ------------------------------------------------------------ the frames


def _reader(data: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


def _frame(obj: dict[str, Any]) -> bytes:
    body = json.dumps(obj).encode()
    return struct.pack(">I", len(body)) + body


async def test_a_call_frame_with_an_identity_field_is_not_valid() -> None:
    good = await read_frame(
        _reader(_frame({"type": "call", "seq": 1, "tool": "peer.list"}))
    )
    assert isinstance(good, CallFrame)
    assert good.args == {}
    for extra in ({"agent_id": "other"}, {"invocation_id": "inv-x"}, {"id": "x"}):
        frame = {"type": "call", "seq": 1, "tool": "peer.list", "args": {}, **extra}
        with pytest.raises(FrameError) as err:
            await read_frame(_reader(_frame(frame)))
        assert err.value.limit == "frame_invalid"


def _raw_frame(text: str) -> bytes:
    body = text.encode()
    return struct.pack(">I", len(body)) + body


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e999"])
@pytest.mark.parametrize(
    "template",
    [
        '{"type": "call", "seq": 1, "tool": "peer.list", "args": {"x": %s}}',
        '{"type": "call", "seq": 1, "tool": "peer.list", "args": {"x": [{"y": %s}]}}',
        '{"type": "result", "id": "inv-1", "value_type": "float", "value": %s}',
        '{"type": "result", "id": "inv-1", "value_type": "dict", "value": {"a": [%s]}}',
    ],
)
async def test_a_frame_with_a_number_that_is_not_finite_is_not_valid(
    template: str, number: str
) -> None:
    """JSON has no NaN or Infinity. The parser of pydantic accepts them, so
    the channel checks each free value of each frame type."""
    with pytest.raises(FrameError) as err:
        await read_frame(_reader(_raw_frame(template % number)))
    assert err.value.limit == "frame_invalid"


async def test_a_frame_with_finite_numbers_stays_valid() -> None:
    call = await read_frame(
        _reader(
            _raw_frame(
                '{"type": "call", "seq": 1, "tool": "peer.list",'
                ' "args": {"x": 1.5, "y": [-2e300, 0, null]}}'
            )
        )
    )
    assert isinstance(call, CallFrame)
    assert call.args == {"x": 1.5, "y": [-2e300, 0, None]}
    error = await read_frame(
        _reader(
            _frame(
                {
                    "type": "error",
                    "id": "inv-1",
                    "exc_type": "ValueError",
                    "message": "m",
                    "traceback": "t",
                    "frames": [["a.py", "f", 1]],
                }
            )
        )
    )
    assert error is not None
    assert error.type == "error"


async def test_a_hostile_length_stops_before_the_app_reads_the_body() -> None:
    sentinel = b"SENTINEL" * 16
    reader = _reader(struct.pack(">I", MAX_FRAME + 1) + sentinel)
    with pytest.raises(FrameError) as err:
        await read_frame(reader)
    assert err.value.limit == "frame_size"
    # The body stays unread.
    assert await reader.read() == sentinel


def test_a_reply_above_the_frame_limit_is_result_too_large() -> None:
    big = {"ok": True, "data": "x" * MAX_FRAME}
    data = call_result(7, big)
    (size,) = struct.unpack(">I", data[:4])
    reply = json.loads(data[4:])
    assert size == len(data) - 4 <= MAX_FRAME
    assert reply["seq"] == 7
    assert reply["error"]["code"] == "result_too_large"
    small = json.loads(call_result(8, {"ok": True, "data": 1})[4:])
    assert small == {"type": "call_result", "seq": 8, "ok": True, "data": 1}


async def test_a_worker_that_sends_a_hostile_length_stops_with_frame_size(
    rig: Rig,
) -> None:
    agent = await rig.add_agent()
    rig.handler(
        agent,
        code(f"""
import os, struct, sys, time
def handle(inv):
    fd = int(sys.argv[sys.argv.index("--channel") + 1].split(",")[0])
    os.write(fd, struct.pack(">I", {MAX_FRAME + 1}) + b"x" * 1024)
    time.sleep(3600)
    return None
"""),
    )
    outcome = await rig.invoke(agent, "inv-big")
    assert not outcome.ok
    assert outcome.record.limit_name == "frame_size"
    assert rig.runtime.worker(agent.id) is None


class _SlowExecutor:
    """An executor whose calls take 2 s and reach nothing."""

    def __init__(self) -> None:
        self.calls = 0

    def for_code(self) -> _SlowExecutor:
        return self

    async def execute(self, *_args: Any) -> Any:
        self.calls += 1
        await asyncio.sleep(3600)
        msg = "the test must stop the worker first"
        raise AssertionError(msg)


async def test_a_second_call_before_the_reply_stops_the_worker(
    tmp_path: Path,
) -> None:
    """The library sends one call at a time. A raw call frame while the
    first call still runs breaks the protocol: the worker stops, and the
    first call is cancelled."""
    slow = _SlowExecutor()
    rig = await make_rig(tmp_path, executor=lambda: slow)
    try:
        agent = await rig.add_agent()
        rig.handler(
            agent,
            code("""
import json, os, struct, sys, time
def handle(inv):
    fd = int(sys.argv[sys.argv.index("--channel") + 1].split(",")[0])
    for seq in (1, 2):
        body = json.dumps({"type": "call", "seq": seq, "tool": "peer.list"})
        os.write(fd, struct.pack(">I", len(body)) + body.encode())
    time.sleep(3600)
    return None
"""),
        )
        # The first call never ends: only the second frame stops the worker.
        async with asyncio.timeout(WAIT_SECONDS):
            outcome = await rig.invoke(agent, "inv-two")
        assert not outcome.ok
        assert outcome.record.limit_name == "protocol"
        # The reader can see both frames before the first call starts.
        assert slow.calls <= 1
    finally:
        await rig.close()


async def test_without_an_executor_python_gets_unavailable(rig: Rig) -> None:
    """The rig has no executor: each call fails with unavailable. The worker
    keeps running."""
    agent = await rig.add_agent()
    rig.handler(
        agent,
        code("""
from hagent import ToolError, peer
def handle(inv):
    try:
        peer.list()
    except ToolError as err:
        return {"log": err.code}
"""),
    )
    outcome = await rig.invoke(agent, "inv-none")
    assert outcome.ok, outcome.record
    assert outcome.record.log == "unavailable"
    assert rig.runtime.worker(agent.id) is not None


# ------------------------------------------------------------ the wheel


def test_the_wheel_has_the_same_bytes_on_each_build(tmp_path: Path) -> None:
    first = wheel.write(tmp_path / "a")
    second = wheel.write(tmp_path / "b")
    assert first.name == wheel.wheel_name() == "hagent-0.0.0-py3-none-any.whl"
    assert first.read_bytes() == second.read_bytes()
    assert (
        wheel.wheel_hash() == "sha256:" + hashlib.sha256(first.read_bytes()).hexdigest()
    )


def test_the_wheel_holds_the_package_and_a_valid_record(tmp_path: Path) -> None:
    path = wheel.write(tmp_path)
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        sources = sorted(
            p.relative_to(library.PACKAGE.parent).as_posix()
            for p in library.PACKAGE.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        )
        assert [n for n in names if n.startswith("hagent/")] == sources
        info = "hagent-0.0.0.dist-info"
        metadata = archive.read(f"{info}/METADATA").decode()
        assert "Requires-Dist: pydantic>=2.11" in metadata
        assert "Tag: py3-none-any" in archive.read(f"{info}/WHEEL").decode()
        record = archive.read(f"{info}/RECORD").decode().splitlines()
        for line in record[:-1]:
            name, digest, size = line.split(",")
            data = archive.read(name)
            raw = hashlib.sha256(data).digest()
            expected = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
            assert (digest, int(size)) == (f"sha256={expected}", len(data)), name
        assert record[-1] == f"{info}/RECORD,,"
        assert {i.date_time for i in archive.infolist()} == {(1980, 1, 1, 0, 0, 0)}
        assert {i.compress_type for i in archive.infolist()} == {zipfile.ZIP_STORED}


def test_update_lock_writes_the_hash_of_the_wheel(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    text = wheel.TEMPLATE_LOCK.read_text()
    old = wheel.wheel_hash()
    lock.write_text(text.replace(old, "sha256:" + "0" * 64))
    assert wheel.update_lock(lock)
    assert lock.read_text() == text
    assert not wheel.update_lock(lock)


def test_the_lock_entry_of_the_client_wheel() -> None:
    text = wheel.TEMPLATE_LOCK.read_text()
    # The template entry is the wheel of the current sources (TASK-93).
    assert files.lock_entry(text) == (wheel.wheel_name(), wheel.wheel_hash())
    other = "sha256:" + "2" * 64
    changed = files.set_lock_hash(text, wheel.wheel_name(), other)
    assert files.lock_entry(changed) == (wheel.wheel_name(), other)
    # Only the one line changes.
    diff = [
        (a, b)
        for a, b in zip(text.splitlines(), changed.splitlines(), strict=True)
        if a != b
    ]
    assert len(diff) == 1
    # No entry, or a wheel of another name: no single entry.
    assert files.lock_entry("version = 1\n") is None
    with pytest.raises(ValueError, match="no single wheel entry"):
        files.set_lock_hash(text, "hagent-9.9.9-py3-none-any.whl", other)
    # A package whose name starts with "hagent" is not the client.
    other_pkg = '{ filename = "hagent_x-1.0-py3-none-any.whl", hash = "sha256:' + (
        "3" * 64 + '" }'
    )
    assert files.lock_entry(text + other_pkg + "\n") == files.lock_entry(text)


class _BrokenExecutor:
    """An executor whose calls fail inside the app."""

    def for_code(self) -> _BrokenExecutor:
        return self

    async def execute(self, *_args: Any) -> Any:
        msg = "database locked"
        raise RuntimeError(msg)


async def test_a_failure_in_the_app_reaches_python_as_call_failed(
    tmp_path: Path,
) -> None:
    rig = await make_rig(tmp_path, client=True, executor=_BrokenExecutor)
    try:
        agent = await rig.add_agent(tools={"peer": True})
        rig.handler(
            agent,
            code("""
from hagent import ToolError, peer
def handle(inv):
    try:
        peer.list()
    except ToolError as err:
        return {"log": err.code}
"""),
        )
        outcome = await rig.invoke(agent, "inv-broken")
        assert outcome.ok, outcome.record
        assert outcome.record.log == "call_failed"
        assert rig.runtime.worker(agent.id) is not None
    finally:
        await rig.close()
