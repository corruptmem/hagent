"""TASK-210.35: the worker for the large JSON bodies of the model calls.

A sub-interpreter reads and writes the bodies. The app owns each buffer. A
fault fails one request, and no request leaves a buffer.
"""

from __future__ import annotations

import asyncio
import gc
import json
import logging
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


MARK = {"type": "ephemeral"}
HOUR = {**MARK, "ttl": "1h"}


@pytest.mark.parametrize(
    ("body", "mark", "lifetime"),
    [
        ({"messages": [{"content": "cache_control"}]}, None, None),
        ({"cache_control": MARK}, "5m", None),
        ({"tools": [{"cache_control": {**MARK, "ttl": "5m"}}]}, "5m", None),
        ({"system": [{"cache_control": HOUR}], "cache_control": MARK}, "1h", None),
        (
            {"messages": [{"content": [{"content": [{"cache_control": HOUR}]}]}]},
            "1h",
            0,
        ),
        # The reservation must not be too low for a form that the app does not
        # know, and a wrong form is no fault.
        ({"cache_control": {**MARK, "ttl": ["2h"]}}, "1h", None),
        ({"cache_control": None, "tools": [{"cache_control": 1}]}, None, None),
        ({"prompt_cache_options": {"ttl": "12h"}}, None, "12h"),
        ({"prompt_cache_retention": "24h"}, None, "24h"),
        (
            {"prompt_cache_options": {"ttl": []}, "prompt_cache_retention": 1},
            None,
            None,
        ),
    ],
)
async def test_the_fields_have_the_longest_cache_lifetime(
    worker: JsonWorker, body: dict[str, Any], mark: str | None, lifetime: str | None
) -> None:
    """TASK-210.37: the reservation uses the write rate of this lifetime."""
    raw = json.dumps({"model": "x", **body}).encode()
    for fields in (
        InlineBody(raw, "openai_chat").fields,
        (await worker.read(raw, "openai_chat")).fields,
    ):
        assert (fields.cache_mark, fields.cache_lifetime) == (mark, lifetime or None)


async def test_the_writer_lowers_only_the_cache_marks(worker: JsonWorker) -> None:
    """TASK-210.37: a small rest of the budget. The data of the agent stays."""

    def body(mark: dict[str, Any], short: dict[str, Any]) -> dict[str, Any]:
        data = {"cache_control": HOUR}
        result = {"type": "tool_result", "content": [{"type": "text", **mark}]}
        return {
            "model": "m",
            "tools": [{"name": "t", "input_schema": {"properties": data}, **mark}],
            "system": [{"type": "text", "text": "cache_control", **short}],
            "messages": [
                {"content": [{"type": "tool_use", "input": data}]},
                {"content": [result]},
            ],
            **mark,
        }

    sent = body({"cache_control": HOUR}, {"cache_control": MARK})
    raw = json.dumps(sent).encode()
    for found in (
        InlineBody(raw, "openai_chat"),
        await worker.read(raw, "openai_chat"),
    ):
        assert found.fields.cache_mark == "1h"
        written = [
            json.loads(bytes((await found.write(changes, keep=keep)).data))
            for changes, keep in (
                (SAME, True),
                (SAME._replace(marks="5m"), True),
                (SAME._replace(marks=None), False),
            )
        ]
        low = {"cache_control": MARK}
        assert written == [sent, body(low, low), body({}, {})]
        await found.drop()


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (b"{", "the body is not JSON"),
        (b"\xff", "the body is not JSON"),
        (b'{"a": NaN}', "the body is not JSON"),
        (b"[]", "the body is not an object"),
        (b"[" * 101, "more than 100 levels"),
        (b"[" + b"[]," * 1_000_000 + b"1]", "more than 1000000 values"),
        (b'{"model": "' + b"x" * 1001 + b'"}', "more than 1000 characters"),
    ],
    ids=["open", "utf-8", "nan", "array", "deep", "values", "model"],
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


async def test_no_request_leaves_a_buffer(
    worker: JsonWorker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A success, two refusals, a fault and two cancels, 50 times."""
    buffers = Buffers(monkeypatch)
    gc.disable()  # the release must not wait for a collection
    good = b'{"model": "x", "a": "' + b"a" * 50_000 + b'"}'
    try:
        for _ in range(50):
            content = await (await worker.read(buffers.raw(good), "openai_chat")).write(
                SAME
            )
            assert len(content.data) == len(good)
            del content
            with pytest.raises(BodyRefusedError):
                await worker.read(buffers.raw(good + b"{"), "openai_chat")
            # A refusal of the app between the two steps.
            body = await worker.read(buffers.raw(good), "openai_chat")
            await body.drop()
            with monkeypatch.context() as patch:
                patch.setattr(json_body, "max_size", lambda *_args: 10)
                body = await worker.read(buffers.raw(good), "openai_chat")
                with pytest.raises(JsonWorkerError):
                    await body.write(SAME)
            body = await worker.read(buffers.raw(good), "openai_chat")
            for step in (
                body.write(SAME),
                worker.read(buffers.raw(good), "openai_chat"),
            ):
                task = asyncio.create_task(step)
                await asyncio.sleep(0)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            del step, task
            del body
        assert len(buffers.refs) == 450
        # The main interpreter runs the last releases soon after the call.
        await wait_until(lambda: buffers.live() == 0)
    finally:
        gc.enable()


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


def _nothing() -> Any:
    return None


async def test_no_answer_is_a_fault(worker: JsonWorker) -> None:
    """``Interpreter.call`` returns ``None`` when it has no memory."""
    body = await worker.read(b'{"model": "x"}', "openai_chat")
    with pytest.raises(JsonWorkerError, match="no answer"):
        await worker.run(_nothing)
    # The new interpreter does not have the old body.
    with pytest.raises(JsonWorkerError, match="IndexError"):
        await body.write(SAME)
    assert (await worker.read(b'{"model": "y"}', "openai_chat")).fields.model == "y"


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


async def test_a_fault_of_one_body_does_not_use_the_app(
    worker: JsonWorker, caplog: pytest.LogCaptureFixture
) -> None:
    await (await worker.read(b'{"model": "x"}', "openai_chat")).drop()
    with pytest.raises(JsonWorkerError):
        await worker.run(_nothing)
    await worker.read(b'{"model": "x"}', "openai_chat")
    assert worker._interpreter is not None
    assert not json_body._bodies
    assert not [r for r in caplog.messages if "did not start" in r]


def _fail_drop(monkeypatch: pytest.MonkeyPatch) -> None:
    real = JsonWorker._run

    def run(worker: JsonWorker, step: Any, args: Any) -> Any:
        return real(worker, _nothing if step is json_body.drop else step, args)

    monkeypatch.setattr(JsonWorker, "_run", run)


async def test_an_error_of_the_cleanup_does_not_hide_the_first_error(
    worker: JsonWorker,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Else the agent gets ``upstream_error`` and not its refusal."""
    _fail_drop(monkeypatch)
    body = await worker.read(b'{"model": "x"}', "openai_chat")
    await body.drop()
    assert "a step of the JSON worker failed: no answer" in caplog.messages
    await (await worker.read(b'{"model": "x"}', "openai_chat")).write(
        SAME
    )  # it runs again
    task = asyncio.create_task(worker.read(b'{"model": "x"}', "openai_chat"))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_a_step_that_fails_after_a_cancel_logs_no_traceback(
    worker: JsonWorker, caplog: pytest.LogCaptureFixture
) -> None:
    # The garbage of an earlier test can log an error of its own.
    gc.collect()
    await asyncio.sleep(0)
    caplog.clear()
    task = asyncio.create_task(worker.run(_nothing))
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    del task
    gc.collect()
    await asyncio.sleep(0)
    assert [r for r in caplog.records if r.levelno > logging.WARNING] == []


# ------------------------------------------------------------ the interpreter


def test_the_worker_imports_only_the_standard_library() -> None:
    """Some compiled modules, such as ``pydantic_core``, do not load in a
    sub-interpreter."""
    code = (
        "import sys; from hagent_app import json_body;"
        "print(*{name.split('.')[0] for name in sys.modules})"
    )
    found = interpreters.create()
    try:
        found.exec("from hagent_app import json_body")
    finally:
        found.close()
    names = set(_python(code).split()) - set(sys.stdlib_module_names)
    extra = {name for name in names if not name.startswith(("_", "sitecustom"))}
    assert extra == {"hagent_app"}


async def test_close_ends_the_interpreter() -> None:
    before = len(interpreters.list_all())
    worker = JsonWorker()
    await worker.close()  # it did not start
    for _ in range(2):
        await (await worker.read(b'{"model": "x"}', "openai_chat")).drop()
        assert len(interpreters.list_all()) == before + 1
        await worker.close()
        assert len(interpreters.list_all()) == before


async def test_a_drop_after_the_close_starts_nothing() -> None:
    """A handler can end after the worker."""
    before = len(interpreters.list_all())
    worker = JsonWorker()
    body = await worker.read(b'{"model": "x"}', "openai_chat")
    await worker.close()
    await body.drop()
    assert worker._thread is None
    assert len(interpreters.list_all()) == before


async def test_a_failed_close_is_in_the_log(
    worker: JsonWorker,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await (await worker.read(b'{"model": "x"}', "openai_chat")).drop()
    real = interpreters.Interpreter.close

    def close(found: interpreters.Interpreter) -> None:
        real(found)
        msg = "it still runs"
        raise interpreters.InterpreterError(msg)

    monkeypatch.setattr(interpreters.Interpreter, "close", close)
    await worker.close()
    assert caplog.messages == [
        "the JSON worker keeps its memory: no close: it still runs"
    ]
