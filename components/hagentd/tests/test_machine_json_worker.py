"""TASK-210.35: the worker for the large JSON bodies of the model calls.

A sub-interpreter reads and writes the bodies. The app owns each buffer. A
fault fails one request, and no request leaves a buffer.
"""

from __future__ import annotations

import asyncio
import json
import mmap
import subprocess
import sys
import threading
import weakref
from collections.abc import AsyncIterator, Callable
from concurrent import interpreters
from typing import Any

import pytest
from hagent_app import json_body
from hagent_app.json_body import BodyRefusedError, Changes, InlineBody
from hagent_app.machine.bodies import Bodies, Share, Total, open_model_body
from hagent_app.machine.json_worker import JsonWorker, JsonWorkerError
from helpers.wait import HANG_SECONDS, wait_until

MIB = 1024 * 1024
SAME = Changes("m", {}, {})
PINS = Changes("new/é", {"session_id": "s", "max_tokens": 5}, {"provider": {"a": [1]}})


@pytest.fixture
async def worker() -> AsyncIterator[JsonWorker]:
    found = JsonWorker()
    yield found
    await found.close()


BODIES = {
    "effort": b'{"model":"x","thinking":{"type":"enabled","budget_tokens":1024}}',
    "plain": b'{"model": "openai/x", "messages": ["a", 1, 2.50, null], "stream": true}',
    "limits": b'{"model": "x", "max_tokens": 7, "max_output_tokens": 9, "stream": 0}',
    "no limits": b'{"model": "x", "max_tokens": true, "max_output_tokens": -3}',
    "fallbacks": b'{"model": "x", "route": null, "models": []}',
    "no model": b'{"model": 5}',
    "odd model": b'{"model": "\\ud800\\u0000\\ud83d\\ude00"}',
    "space": b'{"model": " "}',
    "pins": b'{"session_id": "mine", "model": "x", "provider": "mine"}',
    "text": '{"model": "x", "é": "\x7f€😀\\ud800\\u0001\\/\\"\\n"}'.encode(),
    "bom": b'\xef\xbb\xbf{"model": "x"}',
    "infinity": b'{"model": "x", "a": [1e400, -1e400, 1e15]}',
    "long number": b'{"model": "x", "max_tokens": ' + b"9" * 400 + b"}",
    "many parts": b'{"model": "x", "a": "' + "a\x7fé😀".encode() * 100_000 + b'"}',
}


@pytest.mark.parametrize("name", BODIES)
@pytest.mark.parametrize("changes", [SAME, PINS], ids=["same", "pins"])
async def test_the_worker_gives_the_same_as_the_app(
    worker: JsonWorker, name: str, changes: Changes
) -> None:
    raw = BODIES[name]
    small, large = (
        InlineBody(raw, "openai_chat"),
        await worker.read(bytearray(raw), "openai_chat"),
    )
    assert small.fields == large.fields
    content, found = await small.write(changes), await large.write(changes)
    assert bytes(found.data) == content.data
    value = json.loads(bytes(content.data))
    # The reservation of the budget uses the size of the ASCII JSON.
    assert found.ascii_size == content.ascii_size == len(json.dumps(value))
    assert value["model"] == changes.model
    if changes is PINS:
        assert value["session_id"] == "s"
        assert value["provider"] == ("mine" if name == "pins" else {"a": [1]})


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (b"{", "the body is not JSON"),
        (b"[]", "the body is not an object"),
        (b"[" * 101, "more than 100 levels"),
        (b"[" + b"[]," * 1_000_000 + b"1]", "more than 1000000 values"),
    ],
    ids=["open", "array", "deep", "values"],
)
async def test_the_worker_refuses_the_same_as_the_app(
    worker: JsonWorker, raw: bytes, text: str
) -> None:
    with pytest.raises(BodyRefusedError, match=text):
        InlineBody(raw, "openai_chat")
    with pytest.raises(BodyRefusedError, match=text):
        await worker.read(raw, "openai_chat")
    assert (await worker.read(b'{"model": "x"}', "openai_chat")).fields.model == "x"


# ---------------------------------------------------------------- the buffers


class Buffers:
    """The buffers of the app that the worker got."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.refs: list[weakref.ref[Any]] = []
        outer = self

        class Map(mmap.mmap):
            def __init__(self, *_args: Any) -> None:
                outer.refs.append(weakref.ref(self))

        class Raw(bytearray):
            pass

        self._raw = Raw
        monkeypatch.setattr("hagent_app.machine.json_worker.mmap.mmap", Map)

    def raw(self, data: bytes) -> bytearray:
        raw = self._raw(data)
        self.refs.append(weakref.ref(raw))
        return raw

    def live(self) -> int:
        return sum(ref() is not None for ref in self.refs)


async def test_a_cancel_keeps_the_turn_and_the_bytes_until_the_worker_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Else an agent that closes its connections again and again has many
    bodies in the memory, and no count shows them."""
    total = Total()
    bodies = Bodies(Share(total))
    go, started, steps = threading.Event(), threading.Event(), []
    real = JsonWorker._run

    def slow(worker: JsonWorker, step: Any, args: Any) -> Any:
        steps.append(step)
        started.set()
        go.wait(HANG_SECONDS)
        return real(worker, step, args)

    monkeypatch.setattr(JsonWorker, "_run", slow)
    raw = b'{"model": "x", "a": "' + b"a" * MIB + b'"}'

    async def call() -> None:
        with bodies.hold() as hold:
            hold.resize(len(raw))
            async with bodies.turn(len(raw)):
                await open_model_body(total.worker, raw, "openai_chat")

    task = asyncio.create_task(call())
    await wait_until(started.is_set)
    for _ in range(3):
        task.cancel()
        await asyncio.sleep(0.02)
    assert not task.done()
    assert total.held == len(raw)
    assert total.lock.locked()
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (total.held, total.lock.locked()) == (0, False)
    # The parsed body goes too.
    assert steps == [json_body.read, json_body.drop]
    await total.worker.close()


# ----------------------------------------------------------------- the faults


_NO_MEMORY = """
import asyncio, pathlib, resource
from hagent_app.json_body import Changes
from hagent_app.machine.json_worker import JsonWorker, JsonWorkerError

async def main():
    worker = JsonWorker()
    body = await worker.read(b'{"model": "x"}', "openai_chat")
    await body.drop()
    pages = int(pathlib.Path("/proc/self/statm").read_text().split()[0])
    size = pages * resource.getpagesize()
    text = b"a" * (24 << 20) + "😀".encode()
    raw = bytearray(b'{"model": "x", "a": "' + text + b'"}')
    small = b'{"model": "x", "a": "' + b"a" * (1 << 20) + b'"}'
    # The text needs 96 MiB: 4 bytes for each character.
    limit = size + (90 << 20)
    resource.setrlimit(resource.RLIMIT_AS, (limit, resource.RLIM_INFINITY))
    for _ in range(3):
        try:
            await worker.read(raw, "openai_chat")
        except JsonWorkerError as err:
            print("fault", "MemoryError" in str(err))
        body = await worker.read(small, "openai_chat")
        content = await body.write(Changes("x", {}, {}))
        print(len(content.data) == len(small))
    print("in the app", worker._in_app)
    await worker.close()

asyncio.run(main())
"""


def _python(code: str) -> str:
    done = subprocess.run(  # noqa: S603 - the code of this test
        [sys.executable, "-W", "error", "-c", code],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "Warning" not in done.stderr
    return done.stdout


def test_a_lack_of_memory_fails_only_its_own_request() -> None:
    expected = [*["fault True", "True"] * 3, "in the app False"]
    assert _python(_NO_MEMORY).split("\n")[:-1] == expected


def _no_start() -> Any:
    msg = "no interpreter here"
    raise interpreters.InterpreterError(msg)


class _NoImport:
    """An interpreter that cannot import the module of the steps."""

    closed = 0

    def call(self, *_args: Any) -> Any:
        msg = "no module"
        raise ImportError(msg)

    def close(self) -> None:
        _NoImport.closed += 1


@pytest.mark.parametrize("create", [_no_start, _NoImport], ids=["create", "import"])
async def test_a_failed_start_runs_the_steps_in_the_app(
    worker: JsonWorker,
    create: Callable[[], Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The large model calls must work, with one warning and one try."""
    tries = []

    def spy() -> Any:
        tries.append(1)
        return create()

    monkeypatch.setattr("hagent_app.machine.json_worker.interpreters.create", spy)
    monkeypatch.setattr(_NoImport, "closed", 0)
    raw = b'{"model": "x", "a": "' + "é".encode() * 20_000 + b'"}'
    buffers = Buffers(monkeypatch)
    expected = await InlineBody(raw, "openai_chat").write(PINS)
    for _ in range(3):
        content = await (await worker.read(buffers.raw(raw), "openai_chat")).write(PINS)
        assert bytes(content.data) == expected.data
        assert content.ascii_size == expected.ascii_size
        del content
        with pytest.raises(BodyRefusedError, match="not JSON"):
            await worker.read(b"{", "openai_chat")
        # A fault of one step fails only its own request.
        body = await worker.read(raw, "openai_chat")
        with monkeypatch.context() as patch:
            patch.setattr(json_body, "max_size", lambda *_args: 10)
            with pytest.raises(JsonWorkerError, match="ValueError"):
                await body.write(SAME)
    body = await worker.read(raw, "openai_chat")
    assert len(json_body._bodies) == 1
    await body.drop()
    assert not json_body._bodies
    body = await worker.read(raw, "openai_chat")
    await worker.close()
    assert not json_body._bodies
    await wait_until(lambda: buffers.live() == 0)
    assert len(tries) == 1
    assert _NoImport.closed == (create is _NoImport)
    starts = [r for r in caplog.messages if "did not start" in r]
    assert len(starts) == 1


# ------------------------------------------------------------ the interpreter
