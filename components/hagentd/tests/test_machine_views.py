"""TASK-210.5: the MCP Apps views of a machine agent (design-machine
section 9).

- Each machine agent has a sandbox origin: a listener port of its own.
  It serves only the sandbox proxy page, and only with a token of the
  management API for that agent.
- The proxy page has a Content-Security-Policy that allows no network
  request and only the UI origin as a frame parent. It puts the view into
  an inner frame with ``sandbox="allow-scripts"`` and no
  ``allow-same-origin``.
- A message carries a view (TASK-317). The management API forwards
  ``tools/call`` and ``resources/read`` of this view to the ``mcp`` port of the
  agent of the message, and records each request in the audit log.
- While the machine harness runs, the API refuses a foreign ``Origin``
  and a change with neither ``Origin`` nor ``X-Hagent-UI``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.http.server import HttpServer
from hagent_app.ingress.origin import OriginGuard
from hagent_app.machine.component import MachineComponent
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.origins import Tokens
from hagent_app.machine.views import CALLS_PER_MINUTE
from hagent_app.tools.audit import AuditLog
from helpers.fake_incus import FakeIncus, fake_incus, reserve_origin_ports, short_dir
from helpers.fake_mcp import VIEW_HTML, VIEW_URI, FakeAgent, fake_mcp
from helpers.no_machines import NO_MACHINES
from helpers.router import make_router
from helpers.tools import Harness, harness
from helpers.wait import wait_until

UI = "X-Hagent-UI"


class _Tools:
    """The part of the tools component that the views use: the audit log."""

    def __init__(self, audit: AuditLog) -> None:
        self.audit = audit
        self.registry = None


@dataclass
class Env:
    h: Harness
    machine: MachineComponent
    fake: FakeIncus
    agent: FakeAgent
    root: Path
    api: TestClient[Any, Any]

    async def channel(
        self, agent_id: str, method: str, path: str, body: Any = None
    ) -> tuple[int, Any]:
        sock = self.root / "channels" / f"hagent-{agent_id}" / "hagent.sock"
        connector = aiohttp.UnixConnector(path=str(sock))
        async with (
            aiohttp.ClientSession(connector=connector) as session,
            session.request(method, f"http://127.0.0.1:3180{path}", json=body) as r,
        ):
            text = await r.text()
            return r.status, json.loads(text) if text else None

    async def machine_agent(self, *, mcp: bool = True) -> Agent:
        agent = await self.h.agent(kind="machine")
        name = machine_name(self.machine._machines().config, agent.id)
        await wait_until(
            lambda: self.fake.instances.get(name, {}).get("status") == "Running"
        )
        if mcp:
            status, body = await self.channel(
                agent.id,
                "PUT",
                "/ports/views",
                {"port": self.agent.port, "mode": "mcp", "path": "/mcp"},
            )
            assert status == 201, body
        return agent

    async def view(self, agent_id: str) -> dict[str, Any]:
        response = await self.api.get(f"/api/agents/{agent_id}/machine/view")
        assert response.status == 200, await response.text()
        return cast("dict[str, Any]", await response.json())

    async def post(self, agent_id: str, view: Any) -> tuple[int, Any]:
        body = {"text": "The heating", "view": view}
        return await self.channel(agent_id, "POST", "/messages", body)

    async def open(self, agent_id: str, message_id: str) -> tuple[int, Any]:
        path = f"/api/agents/{agent_id}/machine/messages/{message_id}/view"
        response = await self.api.get(path)
        return response.status, await response.json()

    async def ask(
        self, agent_id: str, message_id: str, method: str, params: Any
    ) -> tuple[int, Any]:
        response = await self.api.post(
            f"/api/agents/{agent_id}/machine/messages/{message_id}/view-call",
            json={"method": method, "params": params},
            headers={UI: "1"},
        )
        return response.status, await response.json()


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with (
        short_dir() as folder,
        fake_incus(folder) as fake,
        fake_mcp() as endpoint,
        harness(tmp_path) as h,
        reserve_origin_ports() as first,
    ):
        root = folder / "m"
        root.mkdir()
        config = Config(
            ha_url=h.ha.url,
            ha_token=h.ha.token,
            data_dir=tmp_path,
            options={
                "machine": {
                    "incus_socket": fake.socket,
                    "root_dir": str(root),
                    "origin_host": "127.0.0.1",
                    "origin_port_first": first,
                    "origin_port_last": first + 7,
                },
                # The sandbox origins check the address (TASK-210.6).
                "ingress": {"allowed_addresses": ["127.0.0.1"]},
            },
        )
        await asyncio.to_thread(DESCRIPTORS.check, config)
        ctx = AppContext(config, h.db, h.client, h.states, "test-installation")
        router = make_router()
        router.agent_events = h.agents._events
        machine = MachineComponent(
            router.harnesses, tools=cast("Any", _Tools(AuditLog(h.db)))
        )
        http = HttpServer()
        http.add_routes(machine.routes())
        origin = OriginGuard()
        await origin.start(ctx)
        http.add_middleware(origin.middleware)
        await machine.start(ctx)
        await router.start(ctx)
        api: TestClient[Any, Any] = TestClient(TestServer(http.make_app()))
        await api.start_server()
        try:
            yield Env(h, machine, fake, endpoint, root, api)
        finally:
            await api.close()
            await router.stop()
            await machine.stop()
            await asyncio.to_thread(DESCRIPTORS.check, NO_MACHINES)


# ------------------------------------------------------------ tokens


def test_a_token_names_one_agent_and_one_ui_origin() -> None:
    tokens = Tokens(b"k" * 32)
    token = tokens.make("a1", "http://hagent.lan", now=1000)
    checked = tokens.check(token, now=1001)
    assert checked is not None
    assert (checked.agent_id, checked.ui_origin) == ("a1", "http://hagent.lan")
    # Expired, changed, from another key, or with a bad origin: refused.
    assert tokens.check(token, now=1000 + 3601) is None
    head, mac = token.rsplit(".", 1)
    assert tokens.check(f"{head}.{mac[:-1]}A", now=1001) is None
    assert Tokens(b"x" * 32).check(token, now=1001) is None
    assert tokens.check(tokens.make("a1", "javascript:x", now=1000), 1001) is None
    assert tokens.check("a.b.c", now=1001) is None


# ------------------------------------------------------------ origins


async def test_each_agent_has_its_own_sandbox_origin(env: Env) -> None:
    one = await env.machine_agent(mcp=False)
    two = await env.machine_agent(mcp=False)
    view_one = await env.view(one.id)
    view_two = await env.view(two.id)
    assert view_one["origin"] != view_two["origin"]
    host = urlsplit(str(env.api.make_url("/"))).hostname
    for view in (view_one, view_two):
        parts = urlsplit(view["origin"])
        assert parts.hostname == host
        assert parts.port != env.api.port
    # The port stays.
    assert (await env.view(one.id))["origin"] == view_one["origin"]
    rows = await env.h.db.run(
        lambda c: c.execute("SELECT agent_id FROM machine_origins").fetchall()
    )
    assert sorted(r["agent_id"] for r in rows) == sorted([one.id, two.id])


async def test_the_proxy_page_needs_a_token_of_its_agent(env: Env) -> None:
    one = await env.machine_agent(mcp=False)
    two = await env.machine_agent(mcp=False)
    view = await env.view(one.id)
    other = await env.view(two.id)
    token = parse_qs(urlsplit(view["proxy_url"]).query)["t"][0]
    async with aiohttp.ClientSession() as session:
        async with session.get(view["proxy_url"]) as r:
            assert r.status == 200
            page = await r.text()
            headers = r.headers
        ui_origin = f"http://{env.api.host}:{env.api.port}"
        assert f"frame-ancestors {ui_origin}" in headers["Content-Security-Policy"]
        assert "default-src 'none'" in headers["Content-Security-Policy"]
        # Without these two, a view can open WebRTC to any address.
        assert "trusted-types default" in headers["Content-Security-Policy"]
        assert "delete window.RTCPeerConnection" in page
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Referrer-Policy"] == "no-referrer"
        assert json.dumps(ui_origin) in page
        # No token, the token of another agent, or another path: refused.
        async with session.get(f"{view['origin']}/view-proxy") as r:
            assert r.status == 403
        async with session.get(f"{other['origin']}/view-proxy?t={token}") as r:
            assert r.status == 403
        for path in ("/", "/api/agents", f"/api/agents/{one.id}/machine/view"):
            async with session.get(f"{view['origin']}{path}") as r:
                assert r.status == 404
                assert "agent" not in (await r.text())
        async with session.post(view["proxy_url"]) as r:
            assert r.status == 404


# ------------------------------------------------------------ view requests


async def test_a_view_reaches_only_the_server_of_its_agent(env: Env) -> None:
    agent = await env.machine_agent()
    other = await env.machine_agent(mcp=False)
    status, message = await env.post(
        agent.id, {"tool": "graph", "input": {"hours": 24}, "height": 300}
    )
    assert status == 201, message
    ident = message["id"]
    assert message["view"] == {
        "port": "views",
        "tool": "graph",
        "uri": VIEW_URI,
        "height": 300,
    }
    status, page = await env.open(agent.id, ident)
    assert (status, page["html"], page["input"]) == (200, VIEW_HTML, {"hours": 24})
    assert page["result"]["structuredContent"] == {"tool": "graph"}

    call = {"name": "refresh", "arguments": {}, "_meta": {"x": 1}}
    status, found = await env.ask(agent.id, ident, "tools/call", call)
    assert (status, found["result"]["structuredContent"]) == (200, {"tool": "refresh"})
    assert env.agent.mcp_requests[-1]["params"] == {"name": "refresh", "arguments": {}}

    # A tool that is not for pages, another method, the message of another
    # agent: nothing reaches a server.
    before = len(env.agent.mcp_requests)
    for who, method, params, refusal in (
        (agent.id, "tools/call", {"name": "secret"}, 403),
        (agent.id, "tools/list", {}, 400),
        (other.id, "tools/call", call, 404),
    ):
        assert (await env.ask(who, ident, method, params))[0] == refusal
    assert (await env.open(other.id, ident))[0] == 404
    assert len(env.agent.mcp_requests) == before
    rows = await env.h.db.run(
        lambda c: c.execute(
            "SELECT agent_id, tool, status, machine FROM tool_audit ORDER BY id"
        ).fetchall()
    )
    assert [tuple(r) for r in rows] == [
        (agent.id, "view.tools/call", "ok", 1),
        (agent.id, "view.tools/call", "error", 1),
        (agent.id, "view.other", "error", 1),
        (other.id, "view.tools/call", "error", 1),
    ]

    # The app stops a page that calls without an end.
    views = env.machine.views
    assert views is not None
    views._calls[agent.id].extend([views.now()] * CALLS_PER_MINUTE)
    assert (await env.ask(agent.id, ident, "tools/call", call))[0] == 429


async def test_a_message_keeps_its_text_when_its_view_is_gone(env: Env) -> None:
    agent = await env.machine_agent()
    # The agent hears of a fault at the post, and the chat gets no message.
    for bad in ({"tool": "absent"}, {"tool": "refresh"}, {"uri": "https://x.test"}):
        status, body = await env.post(agent.id, bad)
        assert (status, body["error"]["code"]) == (400, "bad_request")
    _, listing = await env.channel(agent.id, "GET", "/messages")
    assert listing["messages"] == []

    env.agent.tools = 1
    status, body = await env.post(agent.id, {"tool": "graph"})
    assert (status, body["error"]["code"]) == (400, "bad_request")
    env.agent.tools = None

    # Two posts with one key at the same time: one call of the tool, one message.
    once = {"text": "The heating", "view": {"tool": "graph"}, "key": "k1"}
    env.agent.mcp_requests.clear()
    answers = await asyncio.gather(
        *(env.channel(agent.id, "POST", "/messages", once) for _ in range(2))
    )
    assert sorted(status for status, _ in answers) == [200, 201]
    message = answers[0][1]
    ident = message["id"]
    assert answers[1][1]["id"] == ident
    methods = [r["method"] for r in env.agent.mcp_requests]
    assert methods.count("tools/call") == 1
    size = await env.h.db.run(
        lambda c: c.execute("SELECT bytes FROM message_sizes").fetchone()[0]
    )
    assert size > 1024
    await env.channel(agent.id, "DELETE", "/ports/views")
    # A retry needs no server.
    status, again = await env.channel(agent.id, "POST", "/messages", once)
    assert (status, again["id"]) == (200, ident)
    status, body = await env.open(agent.id, ident)
    assert (status, body["error"]["code"]) == (409, "port_gone")
    _, found = await env.channel(agent.id, "GET", f"/messages/{ident}")
    assert found["text"] == "The heating"


# ------------------------------------------------------------ Origin check


async def test_the_api_refuses_a_sandbox_origin(env: Env) -> None:
    agent = await env.machine_agent()
    view = await env.view(agent.id)
    _, message = await env.post(agent.id, {"tool": "graph"})
    path = f"/api/agents/{agent.id}/machine/messages/{message['id']}/view-call"
    body = {"method": "resources/read", "params": {"uri": "ui://x/view"}}
    # A page on the sandbox origin (or any other origin) gets 403, for a
    # read and for a change, with or without X-Hagent-UI.
    for headers in ({"Origin": view["origin"]}, {"Origin": view["origin"], UI: "1"}):
        response = await env.api.post(path, json=body, headers=headers)
        assert response.status == 403
        assert (await response.json())["error"]["code"] == "foreign_origin"
    response = await env.api.get(
        f"/api/agents/{agent.id}/machine/view", headers={"Origin": "http://evil.test"}
    )
    assert response.status == 403
    # A change needs an Origin header or X-Hagent-UI.
    response = await env.api.post(path, json=body)
    assert response.status == 403
    assert (await response.json())["error"]["code"] == "origin_required"
    own = f"http://{env.api.host}:{env.api.port}"
    response = await env.api.post(path, json=body, headers={"Origin": own})
    assert response.status == 200
    assert env.agent.mcp_requests[-1]["method"] == "resources/read"


@pytest.mark.parametrize("route", ["fs", "fs/download?path=/etc/passwd"])
async def test_only_the_operator_reaches_the_files_of_a_machine(
    env: Env, route: str
) -> None:
    """TASK-210.14, AC #4: not a page on the origin of a machine, not the
    agent on its channel."""
    agent = await env.machine_agent()
    view = await env.view(agent.id)
    path = f"/api/agents/{agent.id}/machine/{route}"
    response = await env.api.get(path, headers={"Origin": view["origin"]})
    assert response.status == 403
    assert (await response.json())["error"]["code"] == "foreign_origin"
    for address in (path, f"/{route}", f"/machine/{route}"):
        status, _ = await env.channel(agent.id, "GET", address)
        assert status == 404
    # The route itself exists: the fake Incus has no SFTP, so this is a 502.
    response = await env.api.get(path)
    assert response.status == 502


@pytest.mark.parametrize("route", ["state", "states", "logs"])
async def test_only_the_operator_reaches_the_state_and_the_log(
    env: Env, route: str
) -> None:
    """TASK-210.9, TASK-210.24, TASK-210.25: not a page on the origin of a
    machine, not the agent on its channel."""
    agent = await env.machine_agent()
    view = await env.view(agent.id)
    path = f"/api/agents/{agent.id}/machine/{route}"
    response = await env.api.get(path, headers={"Origin": view["origin"]})
    assert response.status == 403
    assert (await response.json())["error"]["code"] == "foreign_origin"
    for address in (path, f"/{route}", f"/machine/{route}", f"/self/{route}"):
        for method in ("GET", "POST"):
            status, _ = await env.channel(agent.id, method, address)
            assert status == 404
    # The route itself exists.
    response = await env.api.get(path)
    assert response.status != 404


async def test_a_page_of_a_machine_cannot_stop_a_machine(env: Env) -> None:
    agent = await env.machine_agent()
    view = await env.view(agent.id)
    path = f"/api/agents/{agent.id}/machine/state"
    for headers, code in (
        ({"Origin": view["origin"]}, "foreign_origin"),
        ({"Origin": view["origin"], UI: "1"}, "foreign_origin"),
        ({}, "origin_required"),
    ):
        response = await env.api.post(path, json={"action": "stop"}, headers=headers)
        assert response.status == 403
        assert (await response.json())["error"]["code"] == code
    assert not await env.machine.held(agent.id)
