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


@pytest.mark.parametrize("key", ["Power", "1power", "a-b", "x" * 49])
async def test_a_bad_key_is_a_bad_request(env: Env, key: str) -> None:
    agent = await env.agent()
    status, body, _ = await env.call(agent, "PUT", f"/outputs/{key}", POWER)
    assert (status, _error(body)) == (400, "bad_request")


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


# ------------------------------------------------------- many values (L1)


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


# -------------------------------------------------------------- the limits


# ----------------------------------------------------------------- devices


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
