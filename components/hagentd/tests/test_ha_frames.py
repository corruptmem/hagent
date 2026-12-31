"""The parse of large HA frames in pieces (TASK-188, ``ha/frames.py``)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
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
