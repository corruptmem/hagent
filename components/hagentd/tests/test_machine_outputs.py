"""TASK-241.4: the managed outputs on the machine channel (design-machine
section 5.3).

Each test plays a machine agent over its UNIX socket. The routes use the
real ``OutputsComponent`` of the code harness tools, with the same rules:
own outputs only, ``guardrails.max_outputs``, the value rate bound, the
1 MiB bound of the link and the managed devices. A machine agent never
reaches the output of another agent.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents.models import Agent
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.outputs import OutputsComponent
from hagent_app.outputs import component as output_component
from helpers.fake_incus import short_dir
from helpers.tools import Harness, harness

URL = "http://127.0.0.1:3180"
POWER = {"name": "Heat power", "platform": "sensor", "unit": "kW"}
MODE = {"name": "Mode", "platform": "sensor", "options": ["heat", "off"]}
NOTE = {"name": "Note", "platform": "sensor"}


@dataclass
class Env:
    h: Harness
    server: ChannelServer
    folder: Path
    outputs: OutputsComponent
    published: list[Any]

    async def open(self, agent: Agent) -> None:
        await self.server.open(agent.id, self.folder / f"{agent.id}.sock", None)

    async def call(
        self, agent: Agent, method: str, path: str, body: Any = None
    ) -> tuple[int, Any, Any]:
        sock = self.folder / f"{agent.id}.sock"
        connector = aiohttp.UnixConnector(path=str(sock))
        async with (
            aiohttp.ClientSession(connector=connector) as session,
            session.request(
                method,
                URL + path,
                data=None if body is None else json.dumps(body),
            ) as response,
        ):
            text = await response.text()
            return response.status, json.loads(text) if text else None, response.headers

    async def agent(self, **changes: Any) -> Agent:
        agent = await self.h.agent(kind="machine", **changes)
        await self.open(agent)
        return agent


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with harness(tmp_path) as h, short_dir() as folder:
        assert h.outputs is not None
        outputs = OutputsComponent(h.outputs.events)
        outputs.bind(h.db, tmp_path)

        async def facts(_agent_id: str) -> dict[str, Any] | None:
            return {}

        server = ChannelServer(facts, ChannelServices(outputs=outputs))
        try:
            yield Env(h, server, folder, outputs, h.outputs.published)
        finally:
            await server.close_all()


def _error(body: Any) -> str:
    return str(body["error"]["code"])


# ------------------------------------------------------------- the routes


async def test_put_makes_then_changes_an_output(env: Env) -> None:
    agent = await env.agent()
    status, body, headers = await env.call(agent, "PUT", "/outputs/power", POWER)
    assert status == 201
    assert headers["Hagent-Request"]
    # The fields of docs/link.md, "Managed outputs".
    assert body == {
        "key": "power",
        "name": "Heat power",
        "platform": "sensor",
        "unit": "kW",
        "device_class": None,
        "state_class": None,
        "options": None,
        "icon": None,
        "device": None,
        "value": None,
        "attributes": {},
        "value_at": None,
        "context_id": None,
    }
    env.published.clear()
    # The same spec again: no change and no event, so a restart of the agent
    # sends nothing to HA.
    status, body, _ = await env.call(agent, "PUT", "/outputs/power", POWER)
    assert (status, body["name"]) == (200, "Heat power")
    assert env.published == []
    status, body, _ = await env.call(
        agent, "PUT", "/outputs/power", {**POWER, "name": "Power"}
    )
    assert (status, body["name"]) == (200, "Power")
    assert [e.action for e in env.published] == ["updated"]


async def test_key_and_platform_cannot_change(env: Env) -> None:
    agent = await env.agent()
    await env.call(agent, "PUT", "/outputs/power", POWER)
    status, body, _ = await env.call(
        agent, "PUT", "/outputs/power", {**POWER, "platform": "binary_sensor"}
    )
    assert (status, _error(body)) == (400, "bad_request")
    status, body, _ = await env.call(
        agent, "PUT", "/outputs/power", {**POWER, "key": "other"}
    )
    assert (status, _error(body)) == (400, "bad_request")


@pytest.mark.parametrize(
    "body",
    [
        [],
        {"platform": "sensor"},
        {**POWER, "colour": "red"},
        {**POWER, "device_class": "no_such_class"},
    ],
)
async def test_a_bad_spec_is_a_bad_request(env: Env, body: Any) -> None:
    agent = await env.agent()
    status, found, headers = await env.call(agent, "PUT", "/outputs/power", body)
    assert (status, _error(found)) == (400, "bad_request")
    assert await env.outputs.specs(agent.id) == {}
    del headers


@pytest.mark.parametrize("key", ["Power", "1power", "a-b", "x" * 49])
async def test_a_bad_key_is_a_bad_request(env: Env, key: str) -> None:
    agent = await env.agent()
    status, body, _ = await env.call(agent, "PUT", f"/outputs/{key}", POWER)
    assert (status, _error(body)) == (400, "bad_request")


async def test_get_lists_the_outputs_and_the_devices(env: Env) -> None:
    agent = await env.agent()
    status, body, _ = await env.call(agent, "GET", "/outputs")
    assert (status, body) == (
        200,
        {"outputs": [], "devices": [], "names_can_be_old": True},
    )
    await env.call(agent, "PUT", "/outputs/devices/boiler", {"name": "Boiler"})
    await env.call(agent, "PUT", "/outputs/power", {**POWER, "device": "boiler"})
    status, body, _ = await env.call(agent, "GET", "/outputs")
    assert status == 200
    assert [(o["key"], o["device"]) for o in body["outputs"]] == [("power", "boiler")]
    assert body["devices"] == [
        {"key": "boiler", "name": "Boiler", "suggested_area": None, "model": None}
    ]


async def test_delete_removes_an_output(env: Env) -> None:
    agent = await env.agent()
    await env.call(agent, "PUT", "/outputs/power", POWER)
    status, body, _ = await env.call(agent, "DELETE", "/outputs/power")
    assert (status, body) == (204, None)
    assert await env.outputs.specs(agent.id) == {}
    status, body, _ = await env.call(agent, "DELETE", "/outputs/power")
    assert (status, _error(body)) == (404, "not_found")


# ------------------------------------------------------------------ values


async def test_a_value_reaches_the_link(env: Env) -> None:
    agent = await env.agent()
    await env.call(agent, "PUT", "/outputs/mode", MODE)
    env.published.clear()
    status, body, _ = await env.call(
        agent,
        "POST",
        "/outputs/mode/value",
        {"value": "heat", "attributes": {"why": "cold"}},
    )
    assert status == 200
    assert body["changed"] is True
    assert body["value_at"]
    # The link sends the agent snapshot again on this event, with the value.
    assert [(e.topic, e.action, e.id) for e in env.published] == [
        ("outputs", "value", agent.id)
    ]
    (link,) = await env.outputs.link_outputs(agent.id)
    assert (link["value"], link["attributes"]) == ("heat", {"why": "cold"})
    # Review M1: the answer gives the context ID of the state change, so the
    # runner can mark the change as its own write.
    assert body["context_id"]
    assert link["context_id"] == body["context_id"]
    # The same value and attributes: a confirmation, with no event.
    env.published.clear()
    status, body, _ = await env.call(
        agent,
        "POST",
        "/outputs/mode/value",
        {"value": "heat", "attributes": {"why": "cold"}},
    )
    assert (status, body["changed"]) == (200, False)
    assert env.published == []


@pytest.mark.parametrize(
    "body",
    [
        {"value": "warm"},
        {"value": "heat", "attributes": {"Bad Name": 1}},
        {"value": "heat", "attributes": [1]},
        {"value": "heat", "extra": 1},
        {"attributes": {}},
        "heat",
    ],
)
async def test_a_bad_value_is_a_bad_request(env: Env, body: Any) -> None:
    agent = await env.agent()
    await env.call(agent, "PUT", "/outputs/mode", MODE)
    status, found, _ = await env.call(agent, "POST", "/outputs/mode/value", body)
    assert (status, _error(found)) == (400, "bad_request")
    (link,) = await env.outputs.link_outputs(agent.id)
    assert link["value_at"] is None


@pytest.mark.parametrize(
    ("spec", "value"),
    [
        (NOTE, [1]),
        (NOTE, {"a": 1}),
        (NOTE, "x" * 256),
        (POWER, float("nan")),
        (POWER, float("inf")),
        (POWER, "1"),
    ],
)
async def test_a_value_that_does_not_fit_stores_nothing(
    env: Env, spec: dict[str, Any], value: Any
) -> None:
    """The channel has no argument model as ``output.set`` has: the check of
    the spec in the store refuses each such value."""
    agent = await env.agent()
    await env.call(agent, "PUT", "/outputs/out", spec)
    status, found, _ = await env.call(
        agent, "POST", "/outputs/out/value", {"value": value}
    )
    assert (status, _error(found)) == (400, "bad_request")
    (link,) = await env.outputs.link_outputs(agent.id)
    assert link["value_at"] is None


async def test_a_value_of_an_unknown_output_is_not_found(env: Env) -> None:
    agent = await env.agent()
    status, body, _ = await env.call(agent, "POST", "/outputs/mode/value", {"value": 1})
    assert (status, _error(body)) == (404, "not_found")


# A low bound of value changes in 60 s (guardrails.max_output_changes,
# TASK-241.5), so that a test reaches it with a few writes.
LOW_RATE = 3


async def test_the_value_rate_bound(env: Env) -> None:
    agent = await env.agent(guardrails__max_output_changes=LOW_RATE)
    await env.call(agent, "PUT", "/outputs/power", POWER)
    for value in (1, 2, 3):
        status, _, _ = await env.call(
            agent, "POST", "/outputs/power/value", {"value": value}
        )
        assert status == 200
    # A confirmation does not count.
    status, body, _ = await env.call(
        agent, "POST", "/outputs/power/value", {"value": 3}
    )
    assert (status, body["changed"]) == (200, False)
    status, body, headers = await env.call(
        agent, "POST", "/outputs/power/value", {"value": 4}
    )
    assert (status, _error(body)) == (429, "rate_limited")
    assert 1 <= int(headers["retry-after"]) <= 60
    (link,) = await env.outputs.link_outputs(agent.id)
    assert link["value"] == 3


@pytest.mark.parametrize("bound", [2, 130])
async def test_the_value_rate_bound_is_the_guardrail(env: Env, bound: int) -> None:
    """TASK-241.5: the routes use guardrails.max_output_changes of the agent.
    A lowered bound (2) refuses before the default of 120, and a raised
    bound (130) lets more than 120 changes through."""
    agent = await env.agent(guardrails__max_output_changes=bound)
    await env.call(agent, "PUT", "/outputs/power", POWER)
    for value in range(bound):
        status, _, _ = await env.call(
            agent, "POST", "/outputs/power/value", {"value": value}
        )
        assert status == 200
    status, body, _ = await env.call(
        agent, "POST", "/outputs/power/value", {"value": -1}
    )
    assert (status, _error(body)) == (429, "rate_limited")
    assert f"at most {bound} " in body["error"]["message"]


async def test_retry_after_is_the_real_wait(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review N1: ``retry_after`` is the wait until the oldest change leaves
    the window of 60 s, not always 60."""
    now = [1000.0]
    monkeypatch.setattr(env.outputs, "_clock", lambda: now[0])
    agent = await env.agent(guardrails__max_output_changes=LOW_RATE)
    await env.call(agent, "PUT", "/outputs/power", POWER)
    for value in (1, 2, 3):
        await env.call(agent, "POST", "/outputs/power/value", {"value": value})
        now[0] += 10.0
    # The first change leaves the window at 1060; the time is now 1030.
    status, body, headers = await env.call(
        agent, "POST", "/outputs/power/value", {"value": 4}
    )
    assert (status, _error(body)) == (429, "rate_limited")
    assert body["error"]["retry_after"] == 30
    assert headers["retry-after"] == "30"


# ------------------------------------------------------- many values (L1)


async def test_many_values_in_one_write(env: Env) -> None:
    agent = await env.agent()
    await env.call(agent, "PUT", "/outputs/mode", MODE)
    await env.call(agent, "PUT", "/outputs/power", POWER)
    await env.call(agent, "POST", "/outputs/power/value", {"value": 2})
    env.published.clear()
    status, body, _ = await env.call(
        agent,
        "POST",
        "/outputs/values",
        {"values": {"mode": "heat", "power": 2}, "attributes": {"mode": {"why": "x"}}},
    )
    assert status == 200
    assert (body["changed"], body["confirmed"]) == (["mode"], ["power"])
    assert body["value_at"]
    assert body["context_id"]
    links = {o["key"]: o for o in await env.outputs.link_outputs(agent.id)}
    assert (links["mode"]["value"], links["mode"]["attributes"]) == (
        "heat",
        {"why": "x"},
    )
    assert links["mode"]["context_id"] == body["context_id"]
    assert [(e.topic, e.action) for e in env.published] == [("outputs", "value")]


@pytest.mark.parametrize(
    "values",
    [
        {"mode": "heat", "power": "high"},
        {"mode": "heat", "missing": 1},
        {"mode": "heat", "power": float("inf")},
    ],
)
async def test_many_values_with_a_bad_value_store_nothing(
    env: Env, values: dict[str, Any]
) -> None:
    """Review L1: as ``output.set``, one bad value or an unknown key stores
    no value at all."""
    agent = await env.agent()
    await env.call(agent, "PUT", "/outputs/mode", MODE)
    await env.call(agent, "PUT", "/outputs/power", POWER)
    env.published.clear()
    status, found, _ = await env.call(
        agent, "POST", "/outputs/values", {"values": values}
    )
    assert status in {400, 404}
    assert _error(found) in {"bad_request", "not_found"}
    assert all(o["value_at"] is None for o in await env.outputs.link_outputs(agent.id))
    assert env.published == []


async def test_many_values_past_the_rate_bound_store_nothing(env: Env) -> None:
    agent = await env.agent(guardrails__max_output_changes=LOW_RATE)
    for key in ("a", "b", "c", "d"):
        await env.call(agent, "PUT", f"/outputs/{key}", POWER)
    status, found, _ = await env.call(
        agent, "POST", "/outputs/values", {"values": {"a": 1, "b": 1, "c": 1, "d": 1}}
    )
    assert (status, _error(found)) == (429, "rate_limited")
    assert all(o["value_at"] is None for o in await env.outputs.link_outputs(agent.id))


@pytest.mark.parametrize(
    "body",
    [
        {"values": {}},
        {"values": [1]},
        {"value": 1},
        {"values": {"mode": "heat"}, "extra": 1},
        {"values": {"Bad Key": 1}},
        {"values": {"mode": "heat"}, "attributes": [1]},
        {"values": {"mode": "heat"}, "attributes": {"mode": [1]}},
        {"values": {"mode": "heat"}, "attributes": {"power": {"a": 1}}},
        {"values": {"mode": "heat"}, "attributes": {"mode": {"a": [1, 2**64]}}},
        {"values": {"mode": "heat"}, "attributes": {"mode": {"a": "x" * 16000}}},
    ],
)
async def test_a_bad_many_values_body_is_a_bad_request(env: Env, body: Any) -> None:
    agent = await env.agent()
    await env.call(agent, "PUT", "/outputs/mode", MODE)
    await env.call(agent, "PUT", "/outputs/power", POWER)
    status, found, _ = await env.call(agent, "POST", "/outputs/values", body)
    assert (status, _error(found)) == (400, "bad_request")
    assert all(o["value_at"] is None for o in await env.outputs.link_outputs(agent.id))


# -------------------------------------------------------------- the limits


async def test_max_outputs(env: Env) -> None:
    agent = await env.agent(guardrails__max_outputs=1)
    status, _, _ = await env.call(agent, "PUT", "/outputs/power", POWER)
    assert status == 201
    status, body, _ = await env.call(agent, "PUT", "/outputs/mode", MODE)
    assert (status, _error(body)) == (400, "bad_request")
    assert "at most 1" in body["error"]["message"]
    # A change of an existing output is not a new output.
    status, _, _ = await env.call(
        agent, "PUT", "/outputs/power", {**POWER, "name": "Power"}
    )
    assert status == 200


async def test_the_outputs_allowlist(env: Env) -> None:
    agent = await env.agent(guardrails__output_keys=["heat_*"])
    status, body, _ = await env.call(agent, "PUT", "/outputs/power", POWER)
    assert (status, _error(body)) == (400, "bad_request")
    status, _, _ = await env.call(agent, "PUT", "/outputs/heat_power", POWER)
    assert status == 201


async def test_the_link_bound(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    from hagent_app.link import protocol  # noqa: PLC0415 - patched below

    monkeypatch.setattr(protocol, "MAX_OUTPUTS_BYTES", 3000)
    agent = await env.agent()
    status, _, _ = await env.call(agent, "PUT", "/outputs/power", POWER)
    assert status == 201
    status, body, _ = await env.call(agent, "PUT", "/outputs/mode", MODE)
    assert (status, _error(body)) == (413, "outputs_too_large")
    assert list(await env.outputs.specs(agent.id)) == ["power"]


# ----------------------------------------------------------------- devices


async def test_devices(env: Env) -> None:
    agent = await env.agent()
    spec = {"name": "Boiler", "suggested_area": "kitchen", "model": "Combi"}
    status, body, _ = await env.call(agent, "PUT", "/outputs/devices/boiler", spec)
    assert (status, body) == (201, {"key": "boiler", **spec})
    status, body, _ = await env.call(
        agent, "PUT", "/outputs/devices/boiler", {**spec, "name": "Main boiler"}
    )
    assert (status, body["name"]) == (200, "Main boiler")
    status, body, _ = await env.call(
        agent, "PUT", "/outputs/devices/boiler", {"name": "B", "area": "kitchen"}
    )
    assert (status, _error(body)) == (400, "bad_request")
    # An output on an unknown device fails.
    status, body, _ = await env.call(
        agent, "PUT", "/outputs/power", {**POWER, "device": "pump"}
    )
    assert (status, _error(body)) == (400, "bad_request")
    await env.call(agent, "PUT", "/outputs/power", {**POWER, "device": "boiler"})
    status, body, _ = await env.call(agent, "DELETE", "/outputs/devices/boiler")
    assert (status, _error(body)) == (409, "device_in_use")
    await env.call(agent, "PUT", "/outputs/power", POWER)
    status, body, _ = await env.call(agent, "DELETE", "/outputs/devices/boiler")
    assert (status, body) == (204, None)
    status, body, _ = await env.call(agent, "DELETE", "/outputs/devices/boiler")
    assert (status, _error(body)) == (404, "not_found")


async def test_an_output_named_devices(env: Env) -> None:
    """``devices`` is a good output key: the device routes need a key after
    it."""
    agent = await env.agent()
    status, _, _ = await env.call(agent, "PUT", "/outputs/devices", POWER)
    assert status == 201
    status, _, _ = await env.call(agent, "POST", "/outputs/devices/value", {"value": 1})
    assert status == 200
    assert list(await env.outputs.specs(agent.id)) == ["devices"]


async def test_an_output_named_values(env: Env) -> None:
    """``values`` is a good output key: ``POST /outputs/values`` is the
    many-key write, but the other methods reach the output."""
    agent = await env.agent()
    status, _, _ = await env.call(agent, "PUT", "/outputs/values", POWER)
    assert status == 201
    status, _, _ = await env.call(agent, "POST", "/outputs/values/value", {"value": 1})
    assert status == 200
    status, body, _ = await env.call(
        agent, "POST", "/outputs/values", {"values": {"values": 2}}
    )
    assert (status, body["changed"]) == (200, ["values"])
    (link,) = await env.outputs.link_outputs(agent.id)
    assert link["value"] == 2
    status, _, _ = await env.call(agent, "DELETE", "/outputs/values")
    assert status == 204
    assert await env.outputs.specs(agent.id) == {}


# ------------------------------------------------------------------- scope


async def test_an_agent_never_reaches_the_outputs_of_another(env: Env) -> None:
    owner = await env.agent()
    other = await env.agent()
    await env.call(owner, "PUT", "/outputs/devices/boiler", {"name": "Boiler"})
    await env.call(owner, "PUT", "/outputs/power", {**POWER, "device": "boiler"})
    await env.call(owner, "POST", "/outputs/power/value", {"value": 5})
    before = await env.outputs.link_outputs(owner.id)
    # The same key on the other socket is an unknown key.
    status, body, _ = await env.call(
        other, "POST", "/outputs/power/value", {"value": 9}
    )
    assert (status, _error(body)) == (404, "not_found")
    status, body, _ = await env.call(
        other, "POST", "/outputs/values", {"values": {"power": 9}}
    )
    assert (status, _error(body)) == (404, "not_found")
    status, body, _ = await env.call(other, "DELETE", "/outputs/power")
    assert (status, _error(body)) == (404, "not_found")
    status, body, _ = await env.call(other, "DELETE", "/outputs/devices/boiler")
    assert (status, _error(body)) == (404, "not_found")
    status, body, _ = await env.call(other, "GET", "/outputs")
    assert (body["outputs"], body["devices"]) == ([], [])
    # A device of the owner is an unknown device for the other agent.
    status, body, _ = await env.call(
        other, "PUT", "/outputs/power", {**POWER, "device": "boiler"}
    )
    assert (status, _error(body)) == (400, "bad_request")
    # A PUT of the same key makes an output of the other agent.
    status, _, _ = await env.call(
        other, "PUT", "/outputs/power", {**POWER, "name": "X"}
    )
    assert status == 201
    await env.call(other, "POST", "/outputs/values", {"values": {"power": 9}})
    assert await env.outputs.link_outputs(owner.id) == before
    assert len(await env.outputs.link_devices(owner.id)) == 1
    (mine,) = await env.outputs.link_outputs(other.id)
    assert (mine["name"], mine["value"]) == ("X", 9)


# ------------------------------------------- a change of the unit (TASK-279)

TEMPERATURE = {
    "name": "Water",
    "platform": "sensor",
    "unit": "°C",
    "device_class": "temperature",
}


async def _written(env: Env, spec: dict[str, Any], **write: Any) -> Agent:
    """A new agent with the output ``t`` of ``spec`` and the value 20."""
    agent = await env.agent()
    await env.call(agent, "PUT", "/outputs/t", spec)
    status, body, _ = await env.call(
        agent, "POST", "/outputs/t/value", {"value": 20, **write}
    )
    assert status == 200, body
    env.published.clear()
    return agent


@pytest.mark.parametrize(
    ("old", "new"),
    [("°C", "°F"), (None, "°C"), ("°C", None)],
    ids=["changed", "first", "removed"],
)
async def test_a_new_unit_clears_the_value_in_one_step(
    env: Env, old: str | None, new: str | None
) -> None:
    spec = {"name": "Level", "platform": "sensor", "state_class": "measurement"}
    agent = await _written(env, {**spec, "unit": old}, attributes={"peak": 21})
    before = (await env.outputs.link_outputs(agent.id))[0]
    status, body, _ = await env.call(agent, "PUT", "/outputs/t", {**spec, "unit": new})
    assert status == 200, body
    assert (body["unit"], body["value"], body["attributes"]) == (new, None, {})
    assert body["value_at"] > before["value_at"]
    assert body["context_id"] != before["context_id"]
    # One event, and its snapshot has the new unit without the old value.
    assert [e.action for e in env.published] == ["updated"]
    [sent] = await env.outputs.link_outputs(agent.id)
    assert (sent["unit"], sent["value"]) == (new, None)
    # The same number in the new unit is a new value.
    status, body, _ = await env.call(agent, "POST", "/outputs/t/value", {"value": 20})
    assert (status, body["changed"]) == (200, True)


@pytest.mark.parametrize(
    "change",
    [{}, {"name": "Tank", "icon": "mdi:water"}],
    ids=["same spec", "name and icon"],
)
async def test_the_same_unit_keeps_the_value(env: Env, change: dict[str, Any]) -> None:
    agent = await _written(env, TEMPERATURE, attributes={"peak": 21})
    status, body, _ = await env.call(
        agent, "PUT", "/outputs/t", {**TEMPERATURE, **change}
    )
    assert status == 200, body
    assert (body["value"], body["attributes"]) == (20, {"peak": 21})


async def test_another_spelling_of_the_unit_keeps_the_value(env: Env) -> None:
    spec = {"name": "Dust", "platform": "sensor", "unit": "\u00b5g/m\u00b3"}
    agent = await _written(env, spec)
    _, body, _ = await env.call(
        agent, "PUT", "/outputs/t", {**spec, "unit": "\u03bcg/m\u00b3"}
    )
    assert body["value"] == 20


async def test_a_value_after_a_new_unit_stays(env: Env) -> None:
    agent = await _written(env, TEMPERATURE)
    new = {**TEMPERATURE, "unit": "°F"}
    await env.call(agent, "PUT", "/outputs/t", new)
    await env.call(agent, "POST", "/outputs/t/value", {"value": 68})
    # The agent declares the output again, as at each start.
    _, body, _ = await env.call(agent, "PUT", "/outputs/t", new)
    assert (body["unit"], body["value"]) == ("°F", 68)


async def test_a_statistics_alias_of_the_unit_keeps_the_value(env: Env) -> None:
    spec = {"name": "Gas", "platform": "sensor", "state_class": "total"}
    agent = await _written(env, {**spec, "unit": "m3"})
    _, body, _ = await env.call(agent, "PUT", "/outputs/t", {**spec, "unit": "m³"})
    assert (body["unit"], body["value"]) == ("m³", 20)


async def test_a_value_read_with_the_old_unit_is_a_conflict(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-282: the unit changes after the route read the spec."""
    agent = await env.agent()
    await env.call(agent, "PUT", "/outputs/power", POWER)
    row = (await env.outputs.specs(agent.id))["power"]
    read = env.outputs.specs

    async def then_change(agent_id: str) -> Any:
        rows = await read(agent_id)
        spec = {**row.spec, "unit": "W"}
        await env.outputs.update(agent.id, "output", row.id, spec)
        return rows

    with monkeypatch.context() as patch:
        patch.setattr(env.outputs, "specs", then_change)
        status, body, _ = await env.call(
            agent, "POST", "/outputs/power/value", {"value": 2}
        )
    assert (status, _error(body)) == (409, "conflict")
    assert (await read(agent.id))["power"].value is None
    status, _, _ = await env.call(
        agent, "POST", "/outputs/power/value", {"value": 2000}
    )
    assert status == 200


async def test_spec_window_stops_before_publish(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(output_component, "SPEC_CHANGES", 4, raising=False)
    agent = await env.agent()
    path = "/outputs/power"
    for method, spec in (
        ("PUT", POWER),
        ("PUT", POWER),
        ("PUT", {**POWER, "name": "New"}),
        ("DELETE", None),
        ("PUT", POWER),
    ):
        assert (await env.call(agent, method, path, spec))[0] < 300
    env.published.clear()
    for method, url, body in (
        ("PUT", path, {**POWER, "name": "Next"}),
        ("DELETE", path, None),
        ("PUT", "/outputs/second", POWER),
    ):
        status, found, _ = await env.call(agent, method, url, body)
        assert (status, _error(found)) == (429, "rate_limited")
    assert env.published == []
    assert set(await env.outputs.specs(agent.id)) == {"power"}
