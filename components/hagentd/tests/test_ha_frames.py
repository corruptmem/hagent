"""The parse of large HA frames in pieces (TASK-188, ``ha/frames.py``)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import random
from typing import Any

import pytest
from hagent_app.ha import HAClient, frames
from helpers.fake_ha import FakeHA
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


async def test_a_large_answer_gives_a_warning_with_its_command(
    fake_ha: FakeHA, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(frames, "WARN_FRAME", frames.LARGE_FRAME)
    rows = ["x" * 1000] * (frames.LARGE_FRAME // 1000)
    fake_ha.handlers["history/history_during_period"] = lambda *_: _answer(rows)
    client = HAClient(fake_ha.url, fake_ha.token, timeout=WAIT_SECONDS)
    await client.start()
    try:
        await asyncio.wait_for(client.wait_connected(), WAIT_SECONDS)
        caplog.set_level(logging.INFO, logger="hagent_app.ha.client")
        value, size = await client.command_sized(
            {"type": "history/history_during_period"}
        )
    finally:
        await client.stop()
    assert value == rows
    assert size > frames.LARGE_FRAME
    [record] = [r for r in caplog.records if "large frame" in r.message]
    assert f"{size} characters" in record.getMessage()
    assert "result of history/history_during_period" in record.getMessage()
    assert record.levelno == logging.WARNING


async def _answer(rows: list[str]) -> list[str]:
    return rows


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
