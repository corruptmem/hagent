"""TASK-241.7: the machine component wires the repositories.

An operator save of ``machine.repos.<name>.remote`` (``PUT api/agents/{id}``)
reaches the pusher of the mirrors, and the channel of a real machine serves
``/self/repos``. The machines are the fakes of ``test_machine_chat.py``.
"""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents.api import AgentsApi
from hagent_app.http.server import HttpServer
from hagent_app.repos.remote import PublicRemote
from helpers.wait import wait_until
from test_machine_chat import Env, env

__all__ = ["env"]

GITHUB = "https://github.com/example-owner/climate-agent"


async def _save(client: TestClient[Any, Any], agent_id: str, repos: Any) -> int:
    agent = await (await client.get(f"/api/agents/{agent_id}")).json()
    data = agent["definition"]
    data["machine"]["repos"] = repos
    body = {"definition": data, "base_version": agent["version"]}
    return (await client.put(f"/api/agents/{agent_id}", json=body)).status


async def test_an_operator_save_reaches_the_pusher(env: Env) -> None:
    agent = await env.machine_agent()
    repos = env.machine.repos
    assert repos is not None
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(AgentsApi(lambda: env.h.agents).routes())
    http.add_routes(env.machine.routes())
    async with TestClient(TestServer(http.make_app())) as client:
        remote = {"climate-agent": {"remote": {"url": GITHUB}}}
        assert await _save(client, agent.id, remote) == 200

        def remote_of() -> str | None:
            found = repos._remotes.get(agent.id, {}).get("climate-agent")
            return None if found is None else found.url

        await wait_until(lambda: remote_of() == GITHUB)
        # The management route lists only registered repositories.
        got = await client.get(f"/api/agents/{agent.id}/machine/repos")
        assert got.status == 200
        assert await got.json() == {"repos": []}
        # The removal of the remote reaches the pusher too.
        assert await _save(client, agent.id, {}) == 200
        await wait_until(lambda: remote_of() is None)
    # The channel of the machine serves the routes, with no remote.
    status, body = await env.call(agent.id, "GET", "/self/repos")
    assert (status, body) == (200, {"repos": []})
    status, body = await env.call(
        agent.id,
        "PUT",
        "/self/repos/climate-agent",
        {"path": "/srv/x", "remote": GITHUB},
    )
    assert status == 400
    assert body["error"]["code"] == "bad_request"


async def test_a_public_remote_shows_in_the_problems(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await env.machine_agent()
    repos = env.machine.repos
    assert repos is not None

    async def public(agent_id: str) -> list[PublicRemote]:
        assert agent_id == agent.id
        return [PublicRemote("climate-agent", GITHUB, False, None, None)]

    monkeypatch.setattr(repos, "public_remotes", public)
    found = await env.machine.problems(agent, waiting=False)
    [problem] = [p for p in found if p.code == "remote_public"]
    assert GITHUB in problem.message
