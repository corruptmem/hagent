"""The parse of large HA frames in pieces (TASK-188, ``ha/frames.py``)."""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import logging
import random
import time
from collections.abc import AsyncIterator
from typing import Any

import pytest
from aiohttp import client_proto
from hagent_app.ha import HAClient, frames
from helpers.fake_ha import FakeCommandError, FakeHA
from helpers.wait import WAIT_SECONDS

SHAPES: list[Any] = [
    0,
    -1.5e-7,
    "text",
    None,
    True,
    [],
    {},
    [[]],
    {"a": {}},
    {"a": [1, 2, {"b": [None, False]}], "c": "d"},
    ["}", "]", "{", "[", '"', "\\", '\\"}'],
    {"k}": "v]", 'q"': '"', "e\\": "\\"},
    {"é": "ü ☃ 😀", "\u007f": "\u0000\u001f"},
    [{"s": "21.5", "lu": 1734000000.123456}] * 3,
    {"deep": [[[[[[[[{"x": [1]}]]]]]]]]},
    {"long": "x" * (frames.FLAT_CHARS * 3), "list": list(range(3000))},
    [{"a": "b" * (frames.FLAT_CHARS - 10)}, {"a": "b" * (frames.FLAT_CHARS + 10)}],
]


def _random_value(rng: random.Random, depth: int) -> Any:  # noqa: PLR0911
    kind = rng.randrange(8 if depth < 6 else 5)
    if kind == 0:
        return rng.randrange(-(10**12), 10**12)
    if kind == 1:
        return rng.random() * 1e6
    if kind == 2:
        return "".join(rng.choice('ab"\\}]{[ é☃\n') for _ in range(rng.randrange(12)))
    if kind == 3:
        return rng.choice([None, True, False])
    if kind == 4:
        return "plain"
    if kind == 5:
        return [_random_value(rng, depth + 1) for _ in range(rng.randrange(6))]
    return {
        f"k{rng.randrange(50)}{rng.choice('}]"')}": _random_value(rng, depth + 1)
        for _ in range(rng.randrange(6))
    }


def _texts(value: Any) -> list[str]:
    """The compact form of HA, the ASCII form and a form with white space."""
    return [
        json.dumps(value, separators=(",", ":"), ensure_ascii=False),
        json.dumps(value),
        json.dumps(value, indent=2),
        " \n" + json.dumps(value, separators=(" , ", " : ")) + "\t\r\n",
    ]


@pytest.mark.parametrize("value", SHAPES)
async def test_the_parse_in_pieces_equals_json_loads(value: Any) -> None:
    for text in _texts(value):
        assert await frames.loads(text) == json.loads(text)


async def test_random_documents_parse_as_with_json_loads() -> None:
    rng = random.Random(188)  # noqa: S311 - test data
    for _ in range(300):
        value = _random_value(rng, 0)
        for text in _texts(value):
            assert await frames.loads(text) == json.loads(text)


async def test_a_duplicate_key_keeps_the_last_value() -> None:
    text = '{"a":1,"a":{"b":2},"a":[3]}'
    assert await frames.loads(text) == json.loads(text) == {"a": [3]}


@pytest.mark.parametrize(
    "text",
    [
        "",
        " ",
        "{",
        "[",
        "[1,]",
        "[1 2]",
        '{"a" 1}',
        '{"a":1,}',
        "{1:2}",
        '{"a":}',
        "[1]x",
        '{"a":[1,2}',
        '["unterminated]',
        '{"a":"\\q"}',
        "nul",
    ],
)
async def test_bad_text_raises_a_decode_error(text: str) -> None:
    with pytest.raises(json.JSONDecodeError):
        json.loads(text)
    with pytest.raises(json.JSONDecodeError):
        await frames.loads(text)


async def test_the_parse_returns_to_the_loop_between_pieces() -> None:
    rows = [{"s": f"{i % 30}.5", "lu": 1734000000.0 + i} for i in range(200_000)]
    text = json.dumps({"result": {"sensor.a": rows}}, separators=(",", ":"))
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        while True:
            ticks += 1
            await asyncio.sleep(0)

    ticker = asyncio.create_task(tick())
    try:
        value = await frames.loads(text)
    finally:
        ticker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await ticker
    assert value["result"]["sensor.a"] == rows
    assert ticks > 1


# ------------------------------------------------- the client with a large frame


def _history_frame(target: int) -> tuple[dict[str, Any], int]:
    """A history answer of about ``target`` characters: 50 entities, minimal
    rows. Return the result and its row count."""
    each = target // 50 // 34
    result = {}
    for entity in range(50):
        stamp = 1734000000.0
        rows: list[dict[str, Any]] = [{"s": "on", "lu": stamp}]
        for index in range(each):
            stamp += 7.123456
            rows.append({"s": f"{(index * 7) % 300 / 10:.1f}", "lu": round(stamp, 6)})
        result[f"sensor.s{entity}"] = rows
    return result, 50 * (each + 1)


@contextlib.asynccontextmanager
async def _loop_work_meter() -> AsyncIterator[list[tuple[float, float]]]:
    """Record the loop thread's CPU time between ticks and at each tick."""
    ticks: list[tuple[float, float]] = []

    async def run() -> None:
        while True:
            start = time.thread_time()
            await asyncio.sleep(0.005)
            ticks.append((start, time.thread_time()))

    task = asyncio.create_task(run())
    try:
        yield ticks
        # The tick that waited during the last stall records it now.
        await asyncio.sleep(0.05)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def _blocking_parse_time(reply: str) -> float:
    """Measure a plain parse on the same thread without counting teardown."""
    start = time.thread_time()
    _parsed = json.loads(reply)
    return time.thread_time() - start


def _observe_frame_yields(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    load = frames.loads
    results: list[bool] = []

    async def observed_load(text: str) -> Any:
        # A scheduled callback can run before the parse returns only
        # when the parser gives the loop a turn.
        yielded = asyncio.Event()
        callback = asyncio.get_running_loop().call_soon(yielded.set)
        try:
            value = await load(text)
            results.append(yielded.is_set())
            return value
        finally:
            callback.cancel()

    monkeypatch.setattr(frames, "loads", observed_load)
    return results


async def test_a_frame_of_50_mb_keeps_the_loop_lag_below_the_bound(
    fake_ha: FakeHA,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The fake HA sends from the same process. Its send is no work of the
    # app, so the measurement starts at the first byte that the client gets.
    first_byte: list[float] = []
    receive = client_proto.ResponseHandler.data_received

    def data_received(self: client_proto.ResponseHandler, data: bytes) -> None:
        if armed and not first_byte:
            first_byte.append(time.thread_time())
        receive(self, data)

    armed = False
    monkeypatch.setattr(client_proto.ResponseHandler, "data_received", data_received)
    result, count = _history_frame(50_000_000)
    # Only a guard against a hang: a busy host needs more than a minute.
    client = HAClient(fake_ha.url, fake_ha.token, timeout=240.0)
    await client.start()
    try:
        await asyncio.wait_for(client.wait_connected(), WAIT_SECONDS)
        # The text is ready before the measurement: in the app, HA sends it
        # from another process.
        reply = json.dumps(
            {
                "id": client._next_id,
                "type": "result",
                "success": True,
                "result": result,
            },
            separators=(",", ":"),
        )
        del result

        async def big(_ha: FakeHA, _msg: dict[str, Any]) -> None:
            await _ha._conns[0].ws.send_str(reply)
            # The client has its result: it ignores this second answer.
            raise FakeCommandError("sent", "the answer is sent")

        fake_ha.handlers["history/history_during_period"] = big
        gc.collect()
        caplog.set_level(logging.INFO, logger="hagent_app.ha.client")
        yields_during_parse = _observe_frame_yields(monkeypatch)
        armed = True
        # A collection of garbage inside one piece makes that piece long. Its
        # time depends on the objects of the whole process, and the parser does
        # not control it. So no collection runs in the two measurements.
        gc.disable()
        try:
            async with _loop_work_meter() as ticks:
                value, frame = await client.command_sized(
                    {
                        "type": "history/history_during_period",
                        "start_time": "2024-12-12T00:00:00+00:00",
                        "entity_ids": ["sensor.s0"],
                    }
                )
            assert sum(len(rows) for rows in value.values()) == count
            assert frame == len(reply) >= 50_000_000
            del value
            [start] = first_byte
            peak = max(end - max(begin, start) for begin, end in ticks if end > start)
            blocking = _blocking_parse_time(reply)
        finally:
            gc.enable()
        assert peak < blocking / 2, (
            f"longest loop slice {peak:.3f} s, blocking parse {blocking:.3f} s"
        )
        assert yields_during_parse == [True], "the frame parser did not yield"
    finally:
        await client.stop()
    [record] = [r for r in caplog.records if "large frame" in r.message]
    line = record.getMessage()
    assert f"{frame} characters" in line
    assert "result of history/history_during_period" in line
    assert record.levelno == logging.WARNING


async def test_a_large_event_frame_names_its_event_type(
    fake_ha: FakeHA, caplog: pytest.LogCaptureFixture
) -> None:
    client = HAClient(fake_ha.url, fake_ha.token, timeout=10.0)
    await client.start()
    try:
        await asyncio.wait_for(client.wait_connected(), WAIT_SECONDS)
        seen: list[dict[str, Any]] = []
        arrived = asyncio.Event()

        def handler(event: dict[str, Any]) -> None:
            seen.append(event)
            arrived.set()

        await client.subscribe_events(handler, "big_event")
        caplog.set_level(logging.INFO, logger="hagent_app.ha.client")
        await fake_ha.fire_event("big_event", {"blob": "x" * frames.LARGE_FRAME})
        await asyncio.wait_for(arrived.wait(), WAIT_SECONDS)
        assert seen[0]["data"]["blob"] == "x" * frames.LARGE_FRAME
    finally:
        await client.stop()
    [record] = [r for r in caplog.records if "large frame" in r.message]
    assert "event big_event" in record.getMessage()
    # A frame below WARN_FRAME is normal traffic of a real home: an info line.
    assert record.levelno == logging.INFO


async def test_a_large_frame_that_is_not_json_keeps_the_connection(
    fake_ha: FakeHA, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(_ha: FakeHA, msg: dict[str, Any]) -> dict[str, Any]:
        conn = _ha._conns[0]
        await conn.ws.send_str('{"id":1,"result":[' + "1," * frames.LARGE_FRAME)
        return {"ok": msg["id"]}

    fake_ha.handlers["broken"] = broken
    client = HAClient(fake_ha.url, fake_ha.token, timeout=10.0)
    await client.start()
    try:
        await asyncio.wait_for(client.wait_connected(), WAIT_SECONDS)
        caplog.set_level(logging.INFO, logger="hagent_app.ha.client")
        result = await client.command({"type": "broken"})
        assert "ok" in result
        assert client.connected
    finally:
        await client.stop()
    assert any("not JSON" in r.message for r in caplog.records)
    assert any("no message" in r.getMessage() for r in caplog.records)
