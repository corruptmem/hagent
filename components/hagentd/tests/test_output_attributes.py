"""Tests of output attributes (TASK-152, TASK-253).

- The bounds of ``check_attributes``: any JSON value, in the HA bounds.
- ``output.set`` with attributes: the store, the confirmation rule, the
  clear rule, the scope and the dry run.
- The link snapshot, the write history and the management API.
- A spec change that clears the value also clears its attributes.
- The outputs of a code result set no attributes.
"""

from __future__ import annotations

import json
import math
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.http import HttpServer
from hagent_app.outputs.spec import (
    ATTRIBUTE_INT_MAX,
    ATTRIBUTE_INT_MIN,
    MAX_ATTRIBUTE_DEPTH,
    MAX_ATTRIBUTES_BYTES,
    RESERVED_ATTRIBUTES,
    OutputValueError,
    check_attributes,
)
from hagent_app.tools import ToolContext, ToolResult
from helpers.outputs_env import Env
from helpers.outputs_env import outputs_env as _start

ROOM = {"key": "room", "name": "Room", "platform": "sensor"}
TEMP = {
    "key": "temp",
    "name": "Temperature",
    "platform": "sensor",
    "unit": "°C",
    "state_class": "measurement",
}


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with _start(tmp_path) as value:
        yield value


async def _tool(
    env: Env, agent: Agent, args: dict[str, Any], *, dry_run: bool = False
) -> ToolResult:
    ctx = ToolContext(agent, invocation_id="inv-attr", dry_run=dry_run)
    return await env.tools.executor().execute(ctx, "output.set", args)


async def _create(env: Env, agent: Agent, spec: dict[str, Any]) -> dict[str, Any]:
    # TASK-255.3 removed the tool self.create: the declarations of a code
    # agent create its outputs through the outputs component.
    return await env.outputs.create(agent.id, "output", spec)


async def _rows(env: Env, agent: Agent) -> dict[str, dict[str, Any]]:
    rows = await env.outputs.list_items(agent.id, "output")
    return {r["key"]: r for r in rows}


# ---------------------------------------------------------------- the check


def _nested(depth: int) -> Any:
    value: Any = 1
    for i in range(depth):
        value = [value] if i % 2 else {"x": value}
    return value


@pytest.mark.parametrize(
    "attrs",
    [
        [1],
        {"Bad": 1},
        {"1abc": 1},
        {"a-b": 1},
        {"nan": math.nan},
        {"inf": math.inf},
        {"nested_nan": {"a": [1, math.nan]}},
        {"nested_inf": [[-math.inf]]},
        {"huge": ATTRIBUTE_INT_MAX + 1},
        {"tiny": ATTRIBUTE_INT_MIN - 1},
        {"nested_huge": {"a": [2**900]}},
        {"int_key": {1: "a"}},
        {"tuple": (1, 2)},
        {"set": {1, 2}},
        {"bytes": b"x"},
        {"too_deep": _nested(MAX_ATTRIBUTE_DEPTH + 1)},
        {"big": "x" * MAX_ATTRIBUTES_BYTES},
        {f"t{i}": "é" * 1000 for i in range(8)},
        *({name: 1} for name in sorted(RESERVED_ATTRIBUTES)),
    ],
)
def test_bad_attributes_fail(attrs: Any) -> None:
    with pytest.raises(OutputValueError):
        check_attributes("k", attrs)


def _size(attrs: dict[str, Any]) -> int:
    return len(json.dumps(attrs, ensure_ascii=False, separators=(",", ":")).encode())


def test_the_size_bound_counts_the_compact_link_encoding() -> None:
    """The bound is in UTF-8 bytes of compact JSON (ensure_ascii off), as
    orjson writes it. The edge passes; one byte more fails."""
    fill = MAX_ATTRIBUTES_BYTES - _size({"t": ""})
    ok = {"t": "x" * fill}
    assert _size(ok) == MAX_ATTRIBUTES_BYTES
    check_attributes("k", ok)
    with pytest.raises(OutputValueError, match="bytes"):
        check_attributes("k", {"t": "x" * (fill + 1)})
    wide = {"t": "é" * (fill // 2 + 1)}
    assert len(json.dumps(wide)) < MAX_ATTRIBUTES_BYTES * 6
    with pytest.raises(OutputValueError, match="bytes"):
        check_attributes("k", wide)


# ------------------------------------------------------------- output.set


async def test_attributes_are_part_of_the_value(env: Env) -> None:
    """AC1, AC2: a write stores its attributes. The same value with the same
    attributes is a confirmation. Other attributes or none are a change,
    and a write without attributes clears them."""
    agent = await env.agent()
    await _create(env, agent, ROOM)
    args = {"values": {"room": "Hall"}, "attributes": {"room": {"source": "pir"}}}
    result = await _tool(env, agent, args)
    assert result.ok, result.error
    assert result.data["changed"] == ["room"]
    first = (await _rows(env, agent))["room"]
    assert first["attributes"] == {"source": "pir"}

    result = await _tool(env, agent, args)
    assert (result.data["changed"], result.data["confirmed"]) == ([], ["room"])
    assert (await _rows(env, agent))["room"]["value_at"] == first["value_at"]

    other = {"values": {"room": "Hall"}, "attributes": {"room": {"source": "cam"}}}
    result = await _tool(env, agent, other)
    assert result.data["changed"] == ["room"]
    second = (await _rows(env, agent))["room"]
    assert second["attributes"] == {"source": "cam"}
    assert second["value_at"] > first["value_at"]

    result = await _tool(env, agent, {"values": {"room": "Hall"}})
    assert result.data["changed"] == ["room"]
    assert (await _rows(env, agent))["room"]["attributes"] == {}
    # No attributes again: a confirmation.
    result = await _tool(env, agent, {"values": {"room": "Hall"}})
    assert result.data["confirmed"] == ["room"]


async def test_attributes_that_do_not_fit_the_link_fail_at_write(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of TASK-152: the value room holds no attributes. A write with
    attributes that make the outputs too large for the link fails and
    stores nothing. A write without attributes still passes."""
    from hagent_app.link import protocol  # noqa: PLC0415 - patched below
    from hagent_app.outputs.spec import VALUE_ROOM_BYTES  # noqa: PLC0415 - as above

    agent = await env.agent()
    await _create(env, agent, ROOM)
    one = len(json.dumps(await env.outputs.link_outputs(agent.id)))
    monkeypatch.setattr(protocol, "MAX_OUTPUTS_BYTES", one + VALUE_ROOM_BYTES + 20)
    small = {"values": {"room": "Hall"}, "attributes": {"room": {"a": 1}}}
    result = await _tool(env, agent, small)
    assert result.ok, result.error
    big = {"values": {"room": "Hall"}, "attributes": {"room": {"a": "x" * 200}}}
    result = await _tool(env, agent, big)
    assert result.error_code == "outputs_too_large"
    assert (await _rows(env, agent))["room"]["attributes"] == {"a": 1}
    monkeypatch.setattr(protocol, "MAX_OUTPUTS_BYTES", one + VALUE_ROOM_BYTES)
    result = await _tool(env, agent, {"values": {"room": "x" * 255}})
    assert result.ok, result.error
    assert result.data["changed"] == ["room"]


async def test_attributes_never_reach_the_output_of_another_agent(env: Env) -> None:
    first = await env.agent(name="First")
    second = await env.agent(name="Second")
    await _create(env, first, ROOM)
    await _create(env, second, ROOM)
    args = {"values": {"room": "Hall"}, "attributes": {"room": {"a": 1}}}
    assert (await _tool(env, first, args)).ok
    assert (await _rows(env, second))["room"]["attributes"] == {}
    third = await env.agent(name="Third")
    result = await _tool(env, third, args)
    assert result.error_code == "unknown_output"


# ------------------------------------------------- the link and the history


async def test_the_link_snapshot_and_the_history_hold_the_attributes(
    env: Env,
) -> None:
    """AC3, AC4: the link form and each history row hold the attributes."""
    agent = await env.agent()
    await _create(env, agent, TEMP)
    await _tool(
        env, agent, {"values": {"temp": 20.5}, "attributes": {"temp": {"n": 3}}}
    )
    await _tool(env, agent, {"values": {"temp": 20.5}})
    [linked] = await env.outputs.link_outputs(agent.id)
    assert linked["attributes"] == {}
    await _tool(env, agent, {"values": {"temp": 21}, "attributes": {"temp": {"n": 4}}})
    [linked] = await env.outputs.link_outputs(agent.id)
    assert (linked["value"], linked["attributes"]) == (21, {"n": 4})

    server = HttpServer(host="127.0.0.1", port=0)
    server.add_routes(env.outputs.routes())
    async with TestClient(TestServer(server.make_app())) as client:
        resp = await client.get(f"/api/agents/{agent.id}/outputs/temp/history")
        assert resp.status == 200
        items = (await resp.json())["items"]
        assert [i["attributes"] for i in items] == [{"n": 4}, {}, {"n": 3}]
        resp = await client.get(f"/api/agents/{agent.id}/outputs")
        [item] = (await resp.json())["items"]
        assert item["attributes"] == {"n": 4}
        assert item["last"]["attributes"] == {"n": 4}
