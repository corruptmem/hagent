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
    HA_MAX_ATTRIBUTES_BYTES,
    MAX_ATTRIBUTE_DEPTH,
    MAX_ATTRIBUTES_BYTES,
    RESERVED_ATTRIBUTES,
    OutputValueError,
    check_attributes,
    same_write,
)
from hagent_app.tools import ToolContext, ToolResult
from test_backtest import Env, _start

ROOM = {"key": "room", "name": "Room", "platform": "sensor"}
HOME = {"key": "home", "name": "Someone home", "platform": "binary_sensor"}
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
    ctx = ToolContext(agent, invocation_id="inv-attr")
    result = await env.tools.executor().execute(
        ctx, "self.create", {"kind": "output", "spec": spec}
    )
    assert result.ok, (result.error_code, result.error)
    data: dict[str, Any] = result.data
    return data


async def _rows(env: Env, agent: Agent) -> dict[str, dict[str, Any]]:
    rows = await env.outputs.list_items(agent.id, "output")
    return {r["key"]: r for r in rows}


# ---------------------------------------------------------------- the check


def test_good_attributes_pass_sorted() -> None:
    attrs = {"source": "survey", "n": 3, "ratio": 0.5, "ok": False, "gone": None}
    assert list(check_attributes("k", attrs)) == sorted(attrs)
    assert check_attributes("k", None) == {}
    assert check_attributes("k", {}) == {}
    many = {f"a{i}": i for i in range(500)}
    assert check_attributes("k", many) == dict(sorted(many.items()))


def _nested(depth: int) -> Any:
    value: Any = 1
    for i in range(depth):
        value = [value] if i % 2 else {"x": value}
    return value


def test_each_json_value_passes() -> None:
    """TASK-253: lists and objects at any depth up to the bound, long texts,
    long names and the orjson integer range."""
    attrs = {
        "rooms": ["hall", {"name": "kitchen", "people": [1, None, True, 0.5]}],
        "model": {"weights": {"a": 0.5}, "tags": [], "empty": {}},
        "long_text": "x" * 5000,
        "n" * 200: 1,
        "low": ATTRIBUTE_INT_MIN,
        "high": ATTRIBUTE_INT_MAX,
        "deep": _nested(MAX_ATTRIBUTE_DEPTH),
    }
    assert check_attributes("k", attrs) == dict(sorted(attrs.items()))


def test_the_bounds_are_the_bounds_of_ha() -> None:
    """The HA recorder stores at most 16384 bytes of attributes; HA keeps
    room for its own attributes. orjson takes 64-bit integers only."""
    assert HA_MAX_ATTRIBUTES_BYTES == 16384
    assert 14 * 1024 <= MAX_ATTRIBUTES_BYTES < HA_MAX_ATTRIBUTES_BYTES


def test_the_attributes_of_ha_fit_beside_the_largest_attributes() -> None:
    """The worst case of the attributes that HA sets and records, with 4
    UTF-8 bytes for each character of a free text, plus attributes at the
    bound, stay within the 16384 bytes of the recorder."""
    wide = "\U0001f525"
    ha = {
        "friendly_name": wide * 100 + " " + wide * 64,
        "unit_of_measurement": wide * 32,
        "device_class": "volatile_organic_compounds_parts",
        "state_class": "total_increasing",
        "icon": "mdi:" + "a" * 60,
    }
    fill = MAX_ATTRIBUTES_BYTES - _size({"t": ""})
    ours = {"t": "x" * fill}
    check_attributes("k", ours)
    assert _size(ha | ours) <= HA_MAX_ATTRIBUTES_BYTES
    assert (ATTRIBUTE_INT_MIN, ATTRIBUTE_INT_MAX) == (-(2**63), 2**64 - 1)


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


def test_same_write_compares_the_value_by_equality_and_the_attributes_as_json() -> None:
    assert same_write(1, {}, 1, None)
    assert same_write(21, {}, 21.0, {})
    assert same_write(21.0, {"a": 1}, 21, {"a": 1})
    assert not same_write("a", {"x": 1}, "a", {"x": True})
    assert not same_write("a", {"x": 1}, "a", {"x": 1.0})
    assert not same_write("a", {"x": 1}, "a", {})
    assert same_write("a", {"x": 1, "y": 2}, "a", {"y": 2, "x": 1})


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


async def test_nested_attributes_round_trip(env: Env) -> None:
    """TASK-253: output.set stores lists and objects. The link form, the
    history and the confirmation rule see the same nested value; a change
    deep inside is a change."""
    agent = await env.agent()
    await _create(env, agent, ROOM)
    nested = {"rooms": ["hall", {"name": "kitchen", "people": [1, None]}]}
    args = {"values": {"room": "Hall"}, "attributes": {"room": nested}}
    result = await _tool(env, agent, args)
    assert result.ok, result.error
    assert (await _rows(env, agent))["room"]["attributes"] == nested
    [linked] = await env.outputs.link_outputs(agent.id)
    assert linked["attributes"] == nested

    result = await _tool(env, agent, args)
    assert result.data["confirmed"] == ["room"]
    deeper = {"rooms": ["hall", {"name": "kitchen", "people": [2, None]}]}
    result = await _tool(
        env, agent, {"values": {"room": "Hall"}, "attributes": {"room": deeper}}
    )
    assert result.data["changed"] == ["room"]
    server = HttpServer(host="127.0.0.1", port=0)
    server.add_routes(env.outputs.routes())
    async with TestClient(TestServer(server.make_app())) as client:
        resp = await client.get(f"/api/agents/{agent.id}/outputs/room/history")
        items = (await resp.json())["items"]
    assert [i["attributes"] for i in items] == [deeper, nested, nested]


async def test_a_switch_between_one_and_true_is_a_change(env: Env) -> None:
    """An attribute compares as JSON: {"x": 1} then {"x": true} is a change."""
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _tool(env, agent, {"values": {"room": "a"}, "attributes": {"room": {"x": 1}}})
    result = await _tool(
        env, agent, {"values": {"room": "a"}, "attributes": {"room": {"x": True}}}
    )
    assert result.data["changed"] == ["room"]
    assert (await _rows(env, agent))["room"]["attributes"] == {"x": True}


async def test_a_whole_float_then_an_int_is_a_confirmation(env: Env) -> None:
    """Review of TASK-152: the value compares by Python equality, as before
    TASK-152, so 21.0 then 21 with the same attributes is a confirmation."""
    agent = await env.agent()
    await _create(env, agent, TEMP)
    first = await _tool(
        env, agent, {"values": {"temp": 21.0}, "attributes": {"temp": {"a": 1}}}
    )
    assert first.data["changed"] == ["temp"]
    result = await _tool(
        env, agent, {"values": {"temp": 21}, "attributes": {"temp": {"a": 1}}}
    )
    assert (result.data["changed"], result.data["confirmed"]) == ([], ["temp"])


async def test_attributes_that_do_not_fit_the_link_fail_at_write(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of TASK-152: the value room holds no attributes. A write with
    attributes that make the outputs too large for the link fails and
    stores nothing. A write without attributes still passes."""
    from hagent_app.link import protocol  # noqa: PLC0415 - patched below
    from hagent_app.outputs import component  # noqa: PLC0415 - read below

    agent = await env.agent()
    await _create(env, agent, ROOM)
    one = len(json.dumps(await env.outputs.link_outputs(agent.id)))
    monkeypatch.setattr(
        protocol, "MAX_OUTPUTS_BYTES", one + component.VALUE_ROOM_BYTES + 20
    )
    small = {"values": {"room": "Hall"}, "attributes": {"room": {"a": 1}}}
    result = await _tool(env, agent, small)
    assert result.ok, result.error
    big = {"values": {"room": "Hall"}, "attributes": {"room": {"a": "x" * 200}}}
    result = await _tool(env, agent, big)
    assert result.error_code == "outputs_too_large"
    assert (await _rows(env, agent))["room"]["attributes"] == {"a": 1}
    monkeypatch.setattr(protocol, "MAX_OUTPUTS_BYTES", one + component.VALUE_ROOM_BYTES)
    result = await _tool(env, agent, {"values": {"room": "x" * 255}})
    assert result.ok, result.error
    assert result.data["changed"] == ["room"]


async def test_500_plain_outputs_fit_the_link(env: Env) -> None:
    """Review of TASK-152: guardrails.max_outputs allows 500. At that bound,
    plain outputs can still be created and updated."""
    agent = await env.agent(guardrails__max_outputs=500)
    have = len(await _rows(env, agent))
    created = {}
    for i in range(500 - have):
        spec = {**ROOM, "key": f"room{i}", "name": f"Room {i}"}
        created[i] = await env.outputs.create(agent.id, "output", spec)
    assert len(await _rows(env, agent)) == 500
    updated = await env.outputs.update(
        agent.id, "output", created[0]["id"], {**ROOM, "key": "room0", "name": "R"}
    )
    assert updated["spec"]["name"] == "R"
    result = await _tool(
        env, agent, {"values": {"room0": "Hall"}, "attributes": {"room0": {"a": 1}}}
    )
    assert result.ok, result.error


@pytest.mark.parametrize(
    ("attributes", "code"),
    [
        ({"home": {"a": 1}}, "invalid_value"),
        ({"room": {"friendly_name": "x"}}, "invalid_value"),
        ({"room": {"unit_of_measurement": "K"}}, "invalid_value"),
        ({"room": {"Bad": 1}}, "invalid_arguments"),
        ({"room": {"a": {"b": [1, 2**64]}}}, "invalid_value"),
        ({"room": {"big": "x" * MAX_ATTRIBUTES_BYTES}}, "invalid_value"),
    ],
)
async def test_bad_attributes_store_nothing(
    env: Env, attributes: dict[str, Any], code: str
) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _create(env, agent, HOME)
    args = {"values": {"room": "Hall", "home": True}, "attributes": attributes}
    if "home" in attributes:
        args["values"] = {"room": "Hall"}
    result = await _tool(env, agent, args)
    assert result.error_code == code, result.error
    rows = await _rows(env, agent)
    assert rows["room"]["value"] is None
    assert rows["room"]["attributes"] == {}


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


async def test_a_dry_run_with_attributes_stores_nothing(env: Env) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)
    args = {"values": {"room": "Hall"}, "attributes": {"room": {"a": 1}}}
    result = await _tool(env, agent, args, dry_run=True)
    assert result.ok, result.error
    assert (await _rows(env, agent))["room"]["attributes"] == {}


async def test_the_store_refuses_attributes_without_a_value(env: Env) -> None:
    """The store checks the keys again: an attribute key needs a value."""
    from hagent_app.tools.stores import StoreError  # noqa: PLC0415

    agent = await env.agent()
    await _create(env, agent, ROOM)
    with pytest.raises(StoreError, match="need a value"):
        await env.outputs.set_values(
            agent.id, {}, context_id="c", attributes={"room": {"a": 1}}
        )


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


async def test_a_spec_change_that_clears_the_value_clears_the_attributes(
    env: Env,
) -> None:
    agent = await env.agent()
    zone = {
        "key": "zone",
        "name": "Zone",
        "platform": "sensor",
        "options": ["home", "away"],
    }
    created = await _create(env, agent, zone)
    await _tool(
        env, agent, {"values": {"zone": "away"}, "attributes": {"zone": {"a": 1}}}
    )
    # A spec change that keeps the value keeps the attributes.
    await env.outputs.update(
        agent.id, "output", created["id"], {**zone, "name": "Where"}
    )
    assert (await _rows(env, agent))["zone"]["attributes"] == {"a": 1}
    await env.outputs.update(
        agent.id, "output", created["id"], {**zone, "options": ["home", "work"]}
    )
    row = (await _rows(env, agent))["zone"]
    assert (row["value"], row["attributes"]) == (None, {})


async def test_values_without_attributes_clear_them(env: Env) -> None:
    """The outputs of a code result pass no attributes (``set_values``
    without ``attributes``), so they clear the attributes of a key."""
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _tool(
        env, agent, {"values": {"room": "Hall"}, "attributes": {"room": {"a": 1}}}
    )
    result = await env.outputs.set_values(agent.id, {"room": "Hall"}, context_id="c")
    assert result["changed"] == ["room"]
    assert (await _rows(env, agent))["room"]["attributes"] == {}
