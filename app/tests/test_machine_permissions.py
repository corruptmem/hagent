"""The /permissions panel of a machine agent (TASK-210.28).

The panel saves each change with ``PUT api/agents/{id}`` and the version that
it read. So each change passes the definition checks and makes one version.
The test plays the panel over the agents API and the agent over its socket.
HA is the fake with the sample home. The env of ``test_machine_requests.py``
has the machine, the channel and the HA fake.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents.api import AgentsApi
from hagent_app.http.server import HttpServer
from helpers.wait import wait_until
from test_machine_requests import Env, env

__all__ = ["env"]

# light.kitchen and light.hall are controlled; lock.front is read only.
START: dict[str, Any] = {
    "tools__ha": {
        "level": "control",
        "scope": {"entities": ["light.hall", "light.kitchen"]},
    },
    "inputs__entities": ["lock.front"],
}


@pytest.fixture
async def panel(env: Env) -> AsyncIterator[TestClient[Any, Any]]:
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(AgentsApi(lambda: env.h.agents).routes())
    client: TestClient[Any, Any] = TestClient(TestServer(http.make_app()))
    await client.start_server()
    try:
        yield client
    finally:
        await client.close()


async def _save(
    panel: TestClient[Any, Any], agent_id: str, change: Any, base: int | None = None
) -> tuple[int, Any]:
    """One save of the panel: read, change, write with the read version."""
    got = await panel.get(f"/api/agents/{agent_id}")
    agent = await got.json()
    data = agent["definition"]
    change(data)
    body = {"definition": data, "base_version": base or agent["version"]}
    put = await panel.put(f"/api/agents/{agent_id}", json=body)
    return put.status, await put.json()


def _permissions(env: Env, agent_id: str) -> Any:
    path = env.root / "meta" / f"hagent-{agent_id}" / "permissions.json"
    return json.loads(Path(path).read_text())


async def test_a_scope_change_makes_a_version_and_reaches_the_machine(
    env: Env, panel: TestClient[Any, Any]
) -> None:
    """AC #1. The operator sets light.hall to Read. The save makes version 2,
    /hagent shows it, and a control call on light.hall never reaches HA."""
    agent = await env.agent(**START)
    assert await env.turn_on(agent, "light.hall") == 200
    env.h.ha.commands.clear()

    def to_read(data: Any) -> None:
        data["tools"]["ha"]["control"]["entities"] = ["light.kitchen"]
        data["inputs"]["entities"] = ["lock.front", "light.hall"]

    status, saved = await _save(panel, agent.id, to_read)
    assert (status, saved["version"]) == (200, 2)
    await wait_until(lambda: _permissions(env, agent.id)["definition_version"] == 2)
    ha = _permissions(env, agent.id)["ha"]
    assert ha["control"]["entities"] == ["light.kitchen"]
    assert ha["inputs"]["entities"] == ["lock.front", "light.hall"]

    assert await env.turn_on(agent, "light.hall") == 403
    assert env.ha_calls() == []
    # The read stays.
    status, state = await env.call(agent, "GET", "/ha/api/states/light.hall")
    assert (status, state["entity_id"]) == (200, "light.hall")


async def test_a_removed_entity_is_out_of_scope_at_once(
    env: Env, panel: TestClient[Any, Any]
) -> None:
    """AC #1. The bin of a row takes the entity away: no read, no call."""
    agent = await env.agent(**START)

    def remove(data: Any) -> None:
        data["tools"]["ha"]["control"]["entities"] = ["light.kitchen"]
        data["inputs"]["entities"] = []

    status, _ = await _save(panel, agent.id, remove)
    assert status == 200
    for entity in ("light.hall", "lock.front"):
        status, _ = await env.call(agent, "GET", f"/ha/api/states/{entity}")
        assert status == 404, entity
    assert await env.turn_on(agent, "light.hall") == 403
    assert env.ha_calls() == []


async def test_a_save_passes_the_definition_checks(
    env: Env, panel: TestClient[Any, Any]
) -> None:
    """A change that the app refuses makes no version and opens nothing: an
    empty control scope, a bad host and an older base version."""
    agent = await env.agent(**START)

    def empty(data: Any) -> None:
        data["tools"]["ha"]["control"]["entities"] = []

    def bad_host(data: Any) -> None:
        data["machine"]["egress"] = ["not a host"]

    def wider(data: Any) -> None:
        data["tools"]["ha"]["control"]["domains"] = ["lock"]

    for change in (empty, bad_host):
        status, found = await _save(panel, agent.id, change)
        assert status == 422, found
    status, found = await _save(panel, agent.id, wider, base=1)
    assert status == 200
    # A second save that read version 1 comes too late.
    status, found = await _save(panel, agent.id, wider, base=1)
    assert (status, found["error"]["code"]) == (409, "version_conflict")
    assert (await env.current(agent)).version == 2


async def test_the_save_keeps_the_fields_that_the_panel_does_not_show(
    env: Env, panel: TestClient[Any, Any]
) -> None:
    """The panel sends the full definition that it read. The agents API gives
    each field, also the egress list and the peers that the definition view
    hides, so a save of the HA scope keeps them."""
    agent = await env.agent(
        **START,
        machine={"egress": ["deb.debian.org:443"]},
        peers={"send_to": [], "accept_from": []},
    )

    def to_read(data: Any) -> None:
        data["tools"]["ha"]["control"]["entities"] = ["light.kitchen"]

    status, saved = await _save(panel, agent.id, to_read)
    assert status == 200
    assert saved["definition"]["machine"]["egress"] == ["deb.debian.org:443"]
    now = await env.current(agent)
    assert now.definition.machine.egress == ("deb.debian.org:443",)
