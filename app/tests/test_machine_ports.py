"""The port modes ui, api, a2a and webhook (TASK-210.6, design-machine
sections 5.6, 7.3 and 8).

The fake Incus serves each ``bind=host`` proxy device: a UNIX listener in the
host directory of the machine that forwards to a TCP port on the loopback of
the host. A test HTTP server on that port stands in for the program of the
agent in the machine.
"""

from __future__ import annotations

import asyncio
import socket
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, cast

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.http.server import HttpServer
from hagent_app.ingress import IngressGuard
from hagent_app.ingress.guard import parse_networks
from hagent_app.ingress.origin import API_PREFIX, UiHosts
from hagent_app.link.component import LinkComponent
from hagent_app.machine import hooks as hooks_module
from hagent_app.machine.allowlist import (
    ForbiddenConfigError,
    check_patch,
    extra_device_check,
    paths_for,
)
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.origins import admission
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture

CONFIG = MachineConfig()
PATHS = paths_for(CONFIG, "hagent-abc")


def _device(listen: str, connect: str = "tcp:127.0.0.1:8080") -> dict[str, str]:
    return {"type": "proxy", "bind": "host", "listen": listen, "connect": connect}


def _devices(env: Env, agent_id: str) -> dict[str, Any]:
    name = machine_name(env.machine._machines().config, agent_id)
    return dict(env.fake.instances[name]["devices"])


# ------------------------------------------------------------ the allowlist


@pytest.mark.parametrize(
    ("name", "listen"),
    [
        ("hagent-port-ui-graph", f"unix:{PATHS.channel_dir}/port-ui-graph.sock"),
        ("hagent-port-webhook-in", f"unix:{PATHS.channel_dir}/port-webhook-in.sock"),
        ("hagent-port-api-x", f"unix:{PATHS.channel_dir}/port-api-x.sock"),
        ("hagent-port-a2a", f"unix:{PATHS.channel_dir}/port-a2a.sock"),
        ("hagent-port-mcp", f"unix:{PATHS.channel_dir}/port-mcp.sock"),
    ],
)
def test_the_allowlist_takes_a_port_device_of_each_mode(name: str, listen: str) -> None:
    check_patch({"devices": {name: _device(listen)}}, PATHS, CONFIG)


@pytest.mark.parametrize(
    ("name", "device"),
    [
        # Another socket name than the device name.
        (
            "hagent-port-ui-a",
            _device(f"unix:{PATHS.channel_dir}/port-ui-b.sock"),
        ),
        # A socket outside the host directory of this machine.
        ("hagent-port-ui-a", _device("unix:/run/hagent-port-ui-a.sock")),
        (
            "hagent-port-ui-a",
            _device(
                f"unix:{PATHS.channel_dir}/../hagent-other/port-ui-a.sock",
            ),
        ),
        # A host network address.
        ("hagent-port-ui-a", _device("tcp:0.0.0.0:8080")),
        # A target outside the loopback of the machine.
        (
            "hagent-port-ui-a",
            _device(
                f"unix:{PATHS.channel_dir}/port-ui-a.sock", "tcp:192.168.1.10:8080"
            ),
        ),
        (
            "hagent-port-ui-a",
            _device(f"unix:{PATHS.channel_dir}/port-ui-a.sock", "unix:/etc/shadow"),
        ),
        # The channel and the egress ports.
        (
            "hagent-port-ui-a",
            _device(f"unix:{PATHS.channel_dir}/port-ui-a.sock", "tcp:127.0.0.1:3180"),
        ),
        # bind=instance would listen in the machine and connect on the host.
        (
            "hagent-port-ui-a",
            {
                "type": "proxy",
                "bind": "instance",
                "listen": f"unix:{PATHS.channel_dir}/port-ui-a.sock",
                "connect": "tcp:127.0.0.1:8080",
            },
        ),
        # An owner or a mode of the socket.
        (
            "hagent-port-ui-a",
            {
                **_device(f"unix:{PATHS.channel_dir}/port-ui-a.sock"),
                "mode": "0777",
            },
        ),
        # A name of a mode that the outer shell does not forward.
        (
            "hagent-port-shell-a",
            _device(f"unix:{PATHS.channel_dir}/port-shell-a.sock"),
        ),
        # Two ports of a mode of which a machine has one.
        (
            "hagent-port-a2a-b",
            _device(f"unix:{PATHS.channel_dir}/port-a2a-b.sock"),
        ),
    ],
)
def test_the_allowlist_refuses_each_other_port_device(
    name: str, device: dict[str, str]
) -> None:
    with pytest.raises(ForbiddenConfigError):
        check_patch({"devices": {name: device}}, PATHS, CONFIG)


def test_a_port_name_never_reaches_another_device() -> None:
    for name in ("hagent-port-ui-", "hagent-port-ui-A", "hagent-port-ui-a/b"):
        assert extra_device_check(name) is None
    assert extra_device_check("hagent-channel") is None


# ------------------------------------------------------------- declarations


async def test_the_agent_declares_ports_of_each_mode(env: Env) -> None:
    agent = await env.machine_agent()
    for name, body in (
        ("graph", {"port": 8080, "mode": "ui", "title": "Graph", "path": "/home/"}),
        ("data", {"port": 8081, "mode": "api"}),
        ("calls", {"port": 8082, "mode": "a2a"}),
        ("in", {"port": 8083, "mode": "webhook", "methods": ["POST", "PUT"]}),
        ("other", {"port": 8084, "mode": "ui"}),
    ):
        status, found = await env.call(agent.id, "PUT", f"/ports/{name}", body)
        assert status == 201, found
    status, found = await env.call(agent.id, "GET", "/ports")
    assert status == 200
    ports = {p["name"]: p for p in found["ports"]}
    assert ports["graph"]["state"] == "active"
    assert ports["graph"]["path"] == "/home/"
    # A webhook port waits for the operator.
    assert ports["in"]["state"] == "waiting_opt_in"
    assert ports["in"]["methods"] == ["POST", "PUT"]
    assert "methods" not in ports["graph"]
    devices = _devices(env, agent.id)
    for key in ("ui-graph", "api-data", "a2a", "webhook-in", "ui-other"):
        assert f"hagent-port-{key}" in devices, key
    # The sandbox origin of the agent opened for its ui port.
    assert env.machine.origins is not None
    assert agent.id in env.machine.origins.ports()


@pytest.mark.parametrize(
    "body",
    [
        {"port": 8080, "mode": "webhook", "methods": ["CONNECT"]},
        {"port": 8080, "mode": "webhook", "methods": []},
        {"port": 8080, "mode": "webhook", "methods": "POST"},
        {"port": 8080, "mode": "ui", "methods": ["GET"]},
        {"port": 8080, "mode": "webhook", "path": "/a/../b"},
        {"port": 8080, "mode": "webhook", "path": "/a//b"},
        {"port": 8080, "mode": "webhook", "path": "/a%2Fb"},
        {"port": 8080, "mode": "ui", "path": "/a?b"},
        {"port": 8080, "mode": ["ui"]},
        {"port": 8080, "mode": "shell"},
    ],
)
async def test_bad_declarations_change_nothing(env: Env, body: Any) -> None:
    agent = await env.machine_agent()
    before = len(env.fake.writes())
    status, found = await env.call(agent.id, "PUT", "/ports/x", body)
    assert (status, found["error"]["code"]) == (400, "bad_request"), found
    assert len(env.fake.writes()) == before


async def test_one_a2a_port_for_each_machine(env: Env) -> None:
    agent = await env.machine_agent()
    status, _ = await env.call(
        agent.id, "PUT", "/ports/one", {"port": 8080, "mode": "a2a"}
    )
    assert status == 201
    status, found = await env.call(
        agent.id, "PUT", "/ports/two", {"port": 8081, "mode": "a2a"}
    )
    assert (status, found["error"]["code"]) == (400, "bad_request")


async def test_a_delete_removes_the_device(env: Env) -> None:
    agent = await env.machine_agent()
    status, _ = await env.call(
        agent.id, "PUT", "/ports/graph", {"port": 8080, "mode": "ui"}
    )
    assert status == 201
    assert "hagent-port-ui-graph" in _devices(env, agent.id)
    status, _ = await env.call(agent.id, "DELETE", "/ports/graph")
    assert status == 204
    assert "hagent-port-ui-graph" not in _devices(env, agent.id)


async def test_a_new_mode_removes_the_old_device(env: Env) -> None:
    agent = await env.machine_agent()
    await env.call(agent.id, "PUT", "/ports/p", {"port": 8080, "mode": "ui"})
    status, _ = await env.call(
        agent.id, "PUT", "/ports/p", {"port": 8080, "mode": "api"}
    )
    assert status == 200
    devices = _devices(env, agent.id)
    assert "hagent-port-api-p" in devices
    assert "hagent-port-ui-p" not in devices


async def test_a_start_removes_a_device_of_a_port_that_is_gone(env: Env) -> None:
    """A revert brings back the devices of the version. The next start
    removes a port device that no declaration has."""
    agent = await env.machine_agent()
    name = machine_name(env.machine._machines().config, agent.id)
    channel = env.sock(agent.id).parent
    env.fake.instances[name]["devices"]["hagent-port-webhook-old"] = _device(
        f"unix:{channel}/port-webhook-old.sock"
    )
    await env.call(agent.id, "PUT", "/ports/keep", {"port": 8080, "mode": "ui"})
    await env.machine.halt(agent.id)
    await env.machine.ensure(agent.id)
    devices = _devices(env, agent.id)
    assert "hagent-port-webhook-old" not in devices
    assert "hagent-port-ui-keep" in devices


# ----------------------------------------------------------------- webhooks


@dataclass
class Upstream:
    """The program of the agent behind a port."""

    port: int
    requests: list[tuple[str, str, bytes, dict[str, str]]] = field(default_factory=list)


@pytest.fixture
async def upstream() -> AsyncIterator[Upstream]:
    found = Upstream(_free_port())

    async def handle(request: web.Request) -> web.StreamResponse:
        found.requests.append(
            (
                request.method,
                request.path_qs,
                await request.read(),
                dict(request.headers),
            )
        )
        response = web.Response(
            text="<script>alert(1)</script>", content_type="text/html"
        )
        response.set_cookie("sid", "agent")
        response.headers["Clear-Site-Data"] = '"*"'
        return response

    app = web.Application(client_max_size=4 * 1024 * 1024)
    app.router.add_route("*", "/{tail:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", found.port).start()
    try:
        yield found
    finally:
        await runner.cleanup()


@pytest.fixture
async def main(env: Env) -> AsyncIterator[TestClient[Any, Any]]:
    """The main HTTP port with the routes of the machine harness."""
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(env.machine.routes())
    client = TestClient(TestServer(http.make_app()))
    await client.start_server()
    try:
        yield client
    finally:
        await client.close()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _hook(
    env: Env, agent: Agent, upstream: Upstream, **body: Any
) -> dict[str, Any]:
    declaration = {
        "port": upstream.port,
        "mode": "webhook",
        "methods": ["POST"],
        "path": "/in",
        **body,
    }
    status, found = await env.call(agent.id, "PUT", "/ports/hook", declaration)
    assert status in {200, 201}, found
    return cast("dict[str, Any]", found)


async def _records(env: Env, count: int) -> list[Any]:
    """The call records, once ``count`` of them are there: the app writes a
    record after the answer."""
    for _ in range(200):
        rows = await env.db("SELECT * FROM machine_port_calls ORDER BY id")
        if len(rows) >= count:
            return rows
        await asyncio.sleep(0.02)
    msg = f"no {count} call records"
    raise AssertionError(msg)


async def _opt_in(
    main: TestClient[Any, Any], agent: Agent, seen: dict[str, Any], *, on: bool = True
) -> tuple[int, Any]:
    response = await main.put(
        f"/api/agents/{agent.id}/machine/ports/hook/opt-in",
        json={
            "open": on,
            "port": seen["port"],
            "methods": seen["methods"],
            "path": seen["path"],
        },
    )
    return response.status, await response.json()


async def test_a_webhook_works_only_after_the_opt_in(
    env: Env, upstream: Upstream, main: TestClient[Any, Any]
) -> None:
    agent = await env.machine_agent()
    port = await _hook(env, agent, upstream)
    assert port["state"] == "waiting_opt_in"
    url = f"/hooks/{agent.id}/hook/in/event?x=1"
    response = await main.post(url, data=b"{}")
    assert response.status == 404
    assert upstream.requests == []

    # The operator turns the port on.
    status, found = await _opt_in(main, agent, port)
    assert status == 200, found
    assert found["state"] == "active"
    response = await main.post(url, data=b'{"a": 1}', headers={"Cookie": "ui=1"})
    assert response.status == 200
    assert response.headers["Content-Security-Policy"] == "sandbox"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert "Set-Cookie" not in response.headers
    assert "Clear-Site-Data" not in response.headers
    ((method, path, body, headers),) = upstream.requests
    assert (method, path, body) == ("POST", "/in/event?x=1", b'{"a": 1}')
    assert "Cookie" not in headers
    assert headers["Host"] == f"127.0.0.1:{upstream.port}"
    (call,) = await _records(env, 1)
    assert (call["kind"], call["port"], call["path"], call["status"]) == (
        "webhook",
        "hook",
        "/in/event",
        200,
    )

    # A change of the declaration puts the port back to waiting_opt_in.
    port = await _hook(env, agent, upstream, path="/other")
    assert port["state"] == "waiting_opt_in"
    response = await main.post(f"/hooks/{agent.id}/hook/other", data=b"{}")
    assert response.status == 404
    assert len(upstream.requests) == 1


async def test_the_operator_can_refuse_a_webhook(
    env: Env, upstream: Upstream, main: TestClient[Any, Any]
) -> None:
    agent = await env.machine_agent()
    port = await _hook(env, agent, upstream)
    status, found = await _opt_in(main, agent, port, on=False)
    assert (status, found["state"]) == (200, "refused")
    response = await main.post(f"/hooks/{agent.id}/hook/in", data=b"{}")
    assert response.status == 404
    status, found = await env.call(agent.id, "GET", "/ports")
    assert found["ports"][0]["state"] == "refused"


async def test_an_opt_in_for_a_changed_declaration_is_refused(
    env: Env, upstream: Upstream, main: TestClient[Any, Any]
) -> None:
    agent = await env.machine_agent()
    seen = await _hook(env, agent, upstream)
    await _hook(env, agent, upstream, methods=["POST", "GET"])
    status, found = await _opt_in(main, agent, seen)
    assert (status, found["error"]["code"]) == (409, "conflict")
    status, found = await env.call(agent.id, "GET", "/ports")
    assert found["ports"][0]["state"] == "waiting_opt_in"


async def test_the_channel_cannot_turn_a_webhook_on(
    env: Env, upstream: Upstream
) -> None:
    agent = await env.machine_agent()
    port = await _hook(env, agent, upstream)
    for method, path in (
        ("PUT", "/ports/hook/opt-in"),
        ("POST", "/ports/hook/opt-in"),
        ("PATCH", "/ports/hook"),
    ):
        status, _ = await env.call(
            agent.id, method, path, {"open": True, **port, "state": "active"}
        )
        assert status in {400, 404, 405}, path
    status, found = await env.call(agent.id, "PUT", "/ports/hook", {**port})
    assert status == 400  # state, url and name are not fields of a declaration
    status, found = await env.call(agent.id, "GET", "/ports")
    assert found["ports"][0]["state"] == "waiting_opt_in"
    assert await env.db("SELECT * FROM machine_port_optins") == []


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/in", 405),
        ("POST", "/out", 404),
        ("POST", "/inner", 404),
        ("POST", "/in/../out", 404),
        ("POST", "/in/%2E%2E/out", 404),
        ("POST", "/in%2F..%2Fout", 404),
        ("POST", "/in//x", 404),
    ],
)
async def test_a_webhook_forwards_only_its_methods_and_prefix(  # noqa: PLR0913, PLR0917 - fixtures
    env: Env,
    upstream: Upstream,
    main: TestClient[Any, Any],
    method: str,
    path: str,
    status: int,
) -> None:
    agent = await env.machine_agent()
    port = await _hook(env, agent, upstream)
    await _opt_in(main, agent, port)
    response = await main.request(method, f"/hooks/{agent.id}/hook{path}", data=b"x")
    assert response.status == status
    assert response.headers["Content-Security-Policy"] == "sandbox"
    assert upstream.requests == []


async def test_the_limits_of_a_webhook(
    env: Env,
    upstream: Upstream,
    main: TestClient[Any, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = await env.machine_agent()
    port = await _hook(env, agent, upstream)
    await _opt_in(main, agent, port)
    url = f"/hooks/{agent.id}/hook/in"
    response = await main.post(url, data=b"x" * (1024 * 1024 + 1))
    assert response.status == 413
    assert upstream.requests == []
    monkeypatch.setattr(hooks_module, "MAX_CALLS", 2)
    assert (await main.post(url, data=b"x")).status == 200
    response = await main.post(url, data=b"x")
    assert response.status == 429
    assert len(upstream.requests) == 1
    codes = [r["code"] for r in await _records(env, 2)]
    assert codes == ["too_large", None]


async def test_a_webhook_port_that_does_not_answer_gives_502(
    env: Env, main: TestClient[Any, Any]
) -> None:
    agent = await env.machine_agent()
    gone = Upstream(_free_port())
    port = await _hook(env, agent, gone)
    await _opt_in(main, agent, port)
    response = await main.post(f"/hooks/{agent.id}/hook/in", data=b"x")
    assert response.status == 502
    (call,) = await _records(env, 1)
    assert (call["status"], call["code"]) == (502, "port_down")


async def test_the_webhook_route_is_not_exempt_from_the_address_guard() -> None:
    guard = IngressGuard(exempt_paths=LinkComponent.exempt_paths)
    assert not guard._exempt_path("/hooks/a/b/c")
    assert not API_PREFIX.startswith("/hooks")


async def test_the_status_gives_the_link_of_a_ui_port(
    env: Env, main: TestClient[Any, Any]
) -> None:
    agent = await env.machine_agent()
    await env.call(
        agent.id, "PUT", "/ports/graph", {"port": 8080, "mode": "ui", "path": "/home"}
    )
    response = await main.get(f"/api/agents/{agent.id}/machine/state")
    assert response.status == 200, await response.text()
    (port,) = (await response.json())["ports"]
    assert env.machine.origins is not None
    origin = env.machine.origins.ports()[agent.id]
    assert port["url"] == f"http://127.0.0.1:{origin}/graph/home"
    assert port["state"] == "active"


# ------------------------------------------------------ the sandbox origin


async def _origin(env: Env, agent: Agent) -> str:
    assert env.machine.origins is not None
    return f"http://127.0.0.1:{env.machine.origins.ports()[agent.id]}"


async def test_the_sandbox_origin_serves_the_ui_and_api_ports(
    env: Env, upstream: Upstream
) -> None:
    agent = await env.machine_agent()
    for name, mode in (("graph", "ui"), ("data", "api")):
        status, _ = await env.call(
            agent.id, "PUT", f"/ports/{name}", {"port": upstream.port, "mode": mode}
        )
        assert status == 201
    origin = await _origin(env, agent)
    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{origin}/graph/a/b?c=1", headers={"Cookie": "ui=secret"}
        ) as response:
            assert response.status == 200
            assert response.headers["X-Content-Type-Options"] == "nosniff"
            assert "Set-Cookie" not in response.headers
            assert "Clear-Site-Data" not in response.headers
        async with session.post(f"{origin}/data", data=b"body") as response:
            assert response.status == 200
    (first, second) = upstream.requests
    assert first[:2] == ("GET", "/a/b?c=1")
    assert "Cookie" not in first[3]
    assert second[:3] == ("POST", "/", b"body")


async def test_the_sandbox_origin_serves_no_other_port(
    env: Env, upstream: Upstream
) -> None:
    agent = await env.machine_agent()
    other = await env.machine_agent()
    for name, mode in (("hook", "webhook"), ("calls", "a2a"), ("views", "mcp")):
        status, _ = await env.call(
            agent.id, "PUT", f"/ports/{name}", {"port": upstream.port, "mode": mode}
        )
        assert status == 201
    await env.call(
        agent.id, "PUT", "/ports/graph", {"port": upstream.port, "mode": "ui"}
    )
    await env.call(
        other.id, "PUT", "/ports/mine", {"port": upstream.port, "mode": "ui"}
    )
    origin = await _origin(env, agent)
    async with aiohttp.ClientSession() as session:
        for path in ("/hook/", "/calls/", "/views/", "/mine/", "/nothing/", "/"):
            async with session.post(f"{origin}{path}", data=b"x") as response:
                assert response.status == 404, path
    assert upstream.requests == []


async def test_the_sandbox_origin_checks_the_host_and_the_address(
    env: Env, upstream: Upstream
) -> None:
    agent = await env.machine_agent()
    await env.call(
        agent.id, "PUT", "/ports/graph", {"port": upstream.port, "mode": "ui"}
    )
    origin = await _origin(env, agent)
    async with aiohttp.ClientSession() as session:
        # A rebound host name.
        async with session.get(
            f"{origin}/graph/", headers={"Host": "evil.example"}
        ) as response:
            assert response.status == 403
        assert env.machine.origins is not None
        env.machine.origins.admit = admission(
            parse_networks(["192.0.2.0/24"]), UiHosts(frozenset(), app_install=False)
        )
        async with session.get(f"{origin}/graph/") as response:
            assert response.status == 403
    assert upstream.requests == []


async def test_a_port_cannot_take_the_name_of_the_proxy_page(env: Env) -> None:
    agent = await env.machine_agent()
    status, found = await env.call(
        agent.id, "PUT", "/ports/view-proxy", {"port": 8080, "mode": "ui"}
    )
    assert (status, found["error"]["code"]) == (400, "bad_request")
