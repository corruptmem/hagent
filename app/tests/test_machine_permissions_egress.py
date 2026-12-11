"""The network part of the /permissions panel (TASK-210.28, AC #2).

"Allow a host" and the bin of a host save the definition with
``PUT api/agents/{id}``, as each edit of the panel does. The save reaches the
egress proxy at once: a removed host loses its open connections, and a new
host opens. The machines are fakes, as in ``test_machine_egress_shell.py``.
"""

from __future__ import annotations

from typing import Any

from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents.api import AgentsApi
from hagent_app.http.server import HttpServer
from test_machine_egress_shell import _closed, _connect, _echo, _machine, _open
from test_machine_harness import Env, env

__all__ = ["env"]


async def _hosts(client: TestClient[Any, Any], agent_id: str, *hosts: str) -> int:
    """The panel saves another list with the version that it read."""
    agent = await (await client.get(f"/api/agents/{agent_id}")).json()
    data = agent["definition"]
    data["machine"]["egress"] = list(hosts)
    body = {"definition": data, "base_version": agent["version"]}
    return (await client.put(f"/api/agents/{agent_id}", json=body)).status


async def test_allow_and_remove_a_host_from_the_panel(env: Env) -> None:
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(AgentsApi(lambda: env.h.agents).routes())
    async with (
        TestClient(TestServer(http.make_app())) as client,
        _echo() as first,
        _echo() as second,
    ):
        agent = await _machine(env, first)
        assert not await _open(env, agent, second)
        _, stream = await _connect(env, agent, first)

        assert await _hosts(client, agent.id, second) == 200
        assert await _closed(stream)
        assert not await _open(env, agent, first)
        assert await _open(env, agent, second)
        # Each save is one version: 1 the start, 2 the change.
        assert (await env.h.agents.get(agent.id)).version == 2
        # A bad entry makes no version and keeps the list.
        assert await _hosts(client, agent.id, "*.com:443") == 422
        assert await _open(env, agent, second)
        assert (await env.h.agents.get(agent.id)).version == 2
