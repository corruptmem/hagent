"""TASK-210.5: the MCP Apps views of a machine agent (design-machine
section 9).

- Each machine agent has a sandbox origin: a listener port of its own.
  It serves only the sandbox proxy page, and only with a token of the
  management API for that agent.
- The proxy page has a Content-Security-Policy that allows no network
  request and only the UI origin as a frame parent. It puts the view into
  an inner frame with ``sandbox="allow-scripts"`` and no
  ``allow-same-origin``.
- The management API forwards ``tools/call`` and ``resources/read`` of a
  view to the ``mcp`` port and records each request in the audit log.
  It refuses every other method, and agents of other harnesses.
- While the machine harness runs, the API refuses a foreign ``Origin``
  and a change with neither ``Origin`` nor ``X-Hagent-UI``.
"""

from __future__ import annotations

import asyncio
import json
import re
import socket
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
from hagent_app.config import SUPERVISOR_WS_URL, Config
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.http.server import HttpServer
from hagent_app.ingress.origin import OriginGuard
from hagent_app.machine.component import MachineComponent
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.origins import VIEW_CSP, Tokens, proxy_page
from hagent_app.tools.audit import AuditLog
from helpers.fake_incus import FakeIncus, fake_incus, short_dir
from helpers.fake_mcp import VIEW_HTML, FakeAgent, fake_mcp
from helpers.other_kind import other_kind
from helpers.router import make_router
from helpers.tools import Harness, harness
from helpers.wait import wait_until

SUPERVISOR = Config(ha_url=SUPERVISOR_WS_URL, ha_token="t", data_dir=Path())  # noqa: S106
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

    async def mcp(self, agent_id: str, body: Any) -> aiohttp.ClientResponse:
        return await self.api.post(
            f"/api/agents/{agent_id}/machine/mcp", json=body, headers={UI: "1"}
        )


def _free_range(size: int = 8) -> int:
    """The first port of a range of free ports on 127.0.0.1."""
    for _ in range(50):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            first = int(s.getsockname()[1])
        if first + size > 65535:
            continue
        try:
            for port in range(first, first + size):
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", port))
        except OSError:
            continue
        return first
    msg = "no free port range"
    raise AssertionError(msg)


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with (
        short_dir() as folder,
        fake_incus(folder) as fake,
        fake_mcp() as endpoint,
        harness(tmp_path) as h,
    ):
        root = folder / "m"
        root.mkdir()
        first = _free_range()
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
            await asyncio.to_thread(DESCRIPTORS.check, SUPERVISOR)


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


def test_the_proxy_page_puts_the_view_in_an_opaque_frame() -> None:
    page = proxy_page("http://hagent.lan")
    assert 'const UI = "http://hagent.lan";' in page
    assert 'setAttribute("sandbox", "allow-scripts")' in page
    # No frame of the page gets allow-same-origin.
    assert "allow-same-origin" not in page
    # The proxy forwards to the UI origin only, never to "*".
    assert "postMessage(message, UI)" in page
    assert "event.origin !== UI" in page
    # The policy allows no network request and no plugin.
    assert "default-src 'none'" in VIEW_CSP
    assert "connect-src" not in VIEW_CSP


def test_the_proxy_page_puts_the_policy_after_head_not_header() -> None:
    """TASK-210.10 (9a): the policy goes after the ``<head>`` tag. A
    ``<header>`` in the body is not the head: a policy there has no effect.
    The JavaScript pattern of the page has the same meaning in Python."""
    page = proxy_page("http://hagent.lan")
    found = re.search(r"html\.search\(/(.+?)/i\)", page)
    assert found is not None
    head = re.compile(found.group(1), re.IGNORECASE)
    assert head.search("<header>x</header>") is None
    assert head.search("<HEADER class='a'>") is None
    assert head.search("<head>") is not None
    assert head.search('<HEAD lang="en">') is not None
    page_html = "<html><body><header>t</header></body><head></head></html>"
    match = head.search(page_html)
    assert match is not None
    assert match.group(0) == "<head>"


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


async def test_a_deleted_agent_frees_its_sandbox_origin(env: Env) -> None:
    one = await env.machine_agent(mcp=False)
    view = await env.view(one.id)
    name = machine_name(env.machine._machines().config, one.id)
    await env.h.agents.delete(one.id, "delete")
    await wait_until(lambda: name not in env.fake.instances)
    async with aiohttp.ClientSession() as session:
        with pytest.raises(aiohttp.ClientConnectionError):
            async with session.get(view["proxy_url"]):
                pass
    # The next agent gets a port that no agent had (TASK-210.6): the browser
    # keeps the data of the old origin. Its proxy page answers.
    two = await env.machine_agent(mcp=False)
    again = await env.view(two.id)
    assert again["origin"] != view["origin"]
    async with aiohttp.ClientSession() as session, session.get(again["proxy_url"]) as r:
        assert r.status == 200


async def test_views_only_for_machine_agents(env: Env) -> None:
    with other_kind() as kind:
        other = await env.h.agent(kind=kind)
        response = await env.api.get(f"/api/agents/{other.id}/machine/view")
        assert response.status == 404
        response = await env.mcp(other.id, {"method": "resources/read"})
        assert response.status == 404
    assert env.agent.mcp_requests == []


# ------------------------------------------------------------ view requests


async def test_a_view_request_goes_to_the_mcp_port_with_an_audit_row(
    env: Env,
) -> None:
    agent = await env.machine_agent()
    response = await env.mcp(
        agent.id, {"method": "resources/read", "params": {"uri": "ui://x/view"}}
    )
    assert response.status == 200, await response.text()
    contents = (await response.json())["result"]["contents"]
    assert contents[0]["text"] == VIEW_HTML
    response = await env.mcp(
        agent.id,
        {"method": "tools/call", "params": {"name": "refresh", "arguments": {}}},
    )
    assert response.status == 200
    methods = [r["method"] for r in env.agent.mcp_requests]
    assert methods[-2:] == ["resources/read", "tools/call"]
    rows = await env.h.db.run(
        lambda c: c.execute(
            "SELECT agent_id, tool, level, status, machine FROM tool_audit ORDER BY id"
        ).fetchall()
    )
    assert [tuple(r) for r in rows] == [
        (agent.id, "view.resources/read", "view", "ok", 1),
        (agent.id, "view.tools/call", "view", "ok", 1),
    ]


async def test_other_view_methods_are_refused(env: Env) -> None:
    agent = await env.machine_agent()
    for body in (
        {"method": "tools/list"},
        {"method": "initialize"},
        {"method": "tools/call", "params": [1]},
        [1],
    ):
        response = await env.mcp(agent.id, body)
        assert response.status == 400, body
    assert [r["method"] for r in env.agent.mcp_requests] == []


async def test_a_view_request_without_mcp_port_is_busy(env: Env) -> None:
    agent = await env.machine_agent(mcp=False)
    response = await env.mcp(agent.id, {"method": "resources/read", "params": {}})
    assert response.status == 503
    assert (await response.json())["error"]["code"] == "machine_busy"
    rows = await env.h.db.run(
        lambda c: c.execute("SELECT status FROM tool_audit").fetchall()
    )
    assert [r["status"] for r in rows] == ["error"]


# ------------------------------------------------------------ Origin check


async def test_the_api_refuses_a_sandbox_origin(env: Env) -> None:
    agent = await env.machine_agent()
    view = await env.view(agent.id)
    path = f"/api/agents/{agent.id}/machine/mcp"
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


def test_the_view_csp_matches_the_page_policy() -> None:
    page = proxy_page("http://hagent.lan")
    assert re.search(r"const CSP = \"default-src 'none'", page)
