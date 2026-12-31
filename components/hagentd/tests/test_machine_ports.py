"""The port modes ui, api, a2a and webhook (TASK-210.6, design-machine
sections 5.6, 7.3 and 8).

The fake Incus serves each ``bind=host`` proxy device: a UNIX listener in the
host directory of the machine that forwards to a TCP port on the loopback of
the host. A test HTTP server on that port stands in for the program of the
agent in the machine.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import socket
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, cast

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.config import ConfigError
from hagent_app.http.server import HttpServer
from hagent_app.ingress import IngressGuard
from hagent_app.ingress.client import Clients, parse_networks
from hagent_app.ingress.origin import (
    API_PREFIX,
    UiHosts,
    origin_ports,
    parse_origins,
)
from hagent_app.link.component import LinkComponent
from hagent_app.machine import hooks as hooks_module
from hagent_app.machine import origins as origins_module
from hagent_app.machine import port_proxy
from hagent_app.machine.allowlist import (
    ForbiddenConfigError,
    check_patch,
    extra_device_check,
    paths_for,
)
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.lifecycle import machine_name
from hagent_app.machine.origins import admission
from helpers.jump_clock import jump_clock
from helpers.other_kind import other_kind
from helpers.wait import WAIT_SECONDS, polls
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from yarl import URL

CONFIG = MachineConfig()
HOSTILE = {
    "Clear-Site-Data": '"*"',
    "Cache-Control": "public, max-age=31536000, immutable",
    "Service-Worker-Allowed": "/",
    "Alt-Svc": 'h3=":443"',
    "Strict-Transport-Security": "max-age=31536000",
    "Access-Control-Allow-Origin": "*",
    "ETag": '"v1"',
}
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
    found = Upstream(0)
    end = asyncio.Event()

    async def handle(request: web.Request) -> web.StreamResponse:
        found.requests.append(
            (
                request.method,
                request.path_qs,
                await request.read(),
                dict(request.headers),
            )
        )
        if "slow" in request.query:
            # The answer comes after 5 s, or when the test ends.
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(end.wait(), 5)
        response = web.Response(
            text="<script>alert(1)</script>", content_type="text/html"
        )
        response.set_cookie("sid", "agent")
        # The headers of a hostile program: each one acts on the origin of
        # the answer.
        response.headers.update(HOSTILE)
        if "csp" in request.query:
            response.headers["Content-Security-Policy"] = request.query["csp"]
        if "report" in request.query:
            response.headers.update(REPORT_HEADERS)
        if "location" in request.query:
            response.headers["Location"] = request.query["location"]
        return response

    app = web.Application(client_max_size=4 * 1024 * 1024)
    app.router.add_route("*", "/{tail:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        found.port = int(runner.addresses[0][1])
        yield found
    finally:
        end.set()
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


# The answer headers of a machine that send a report, start a load or start a
# navigation that the policy of the app does not control (third review, I1).
REPORT_HEADERS = {
    "Content-Security-Policy": "img-src 'none'; report-uri http://evil.example/r",
    "Content-Security-Policy-Report-Only": (
        "default-src 'none'; report-uri http://evil.example/ro"
    ),
    "Reporting-Endpoints": 'leak="http://evil.example/re"',
    "Report-To": (
        '{"group":"leak","max_age":86400,'
        '"endpoints":[{"url":"http://evil.example/rt"}]}'
    ),
    "NEL": '{"report_to":"leak","max_age":86400,"success_fraction":1.0}',
    "Refresh": "0; url=http://evil.example/?data=secret",
    "Link": "<http://data.evil.example/>; rel=dns-prefetch",
}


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
    for _ in polls():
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
    env: Env, main: TestClient[Any, Any], closed_port: int
) -> None:
    agent = await env.machine_agent()
    gone = Upstream(closed_port)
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
        allowed, hosts = parse_networks(["192.0.2.0/24"]), UiHosts(frozenset())
        env.machine.origins.admit = admission(Clients(), allowed, hosts)
        client = {"X-Forwarded-For": "192.0.2.7"}
        for headers in ({}, client):
            async with session.get(f"{origin}/graph/", headers=headers) as response:
                assert response.status == 403
        assert upstream.requests == []
        # A trusted proxy in front of the port gives the address (TASK-293.13).
        proxy = Clients(parse_networks(["127.0.0.1", "::1"]))
        env.machine.origins.admit = admission(proxy, allowed, hosts)
        async with session.get(f"{origin}/graph/") as response:
            assert response.status == 403
        async with session.get(f"{origin}/graph/", headers=client) as response:
            assert response.status == 200
    assert len(upstream.requests) == 1


async def test_a_port_cannot_take_the_name_of_the_proxy_page(env: Env) -> None:
    agent = await env.machine_agent()
    status, found = await env.call(
        agent.id, "PUT", "/ports/view-proxy", {"port": 8080, "mode": "ui"}
    )
    assert (status, found["error"]["code"]) == (400, "bad_request")


# ------------------------------------------------- review fixes (TASK-210.6)


def _ports_config(first: int, last: int) -> MachineConfig:
    return dataclasses.replace(CONFIG, origin_port_first=first, origin_port_last=last)


async def test_a_new_agent_gets_a_port_that_no_agent_had(env: Env) -> None:
    """A browser keeps the data of an origin after the delete of its agent.
    So a port that was never used comes first, then the port that was freed
    longest ago."""
    config = _ports_config(40000, 40002)
    await env.h.db.run(
        lambda c: c.executemany(
            "INSERT INTO machine_origin_freed (port, freed_at) VALUES (?, ?)",
            [(40000, "2026-12-12T02:00:00Z"), (40001, "2026-12-12T01:00:00Z")],
        )
    )
    assert await env.h.db.run(lambda c: origins_module._free_port(c, config)) == 40002
    await env.h.db.run(
        lambda c: c.execute(
            "INSERT INTO machine_origin_freed (port, freed_at)"
            " VALUES (40002, '2026-12-12T03:00:00Z')"
        )
    )
    assert await env.h.db.run(lambda c: origins_module._free_port(c, config)) == 40001


async def test_the_delete_of_an_agent_records_its_freed_port(
    env: Env, upstream: Upstream
) -> None:
    first = await env.machine_agent(name="First")
    await env.call(first.id, "PUT", "/ports/app", {"port": upstream.port, "mode": "ui"})
    origin = await _origin(env, first)
    await env.h.agents.delete(first.id)
    (row,) = await env.db("SELECT port FROM machine_origin_freed")
    assert f":{row['port']}" in origin
    second = await env.machine_agent(name="Second")
    await env.call(
        second.id, "PUT", "/ports/app", {"port": upstream.port, "mode": "ui"}
    )
    assert await _origin(env, second) != origin


async def test_a_ui_answer_is_never_cached_and_keeps_no_worker_scope(
    env: Env, upstream: Upstream
) -> None:
    agent = await env.machine_agent()
    await env.call(agent.id, "PUT", "/ports/app", {"port": upstream.port, "mode": "ui"})
    origin = await _origin(env, agent)
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{origin}/app/main.js") as response:
            assert response.status == 200
            assert response.headers["Cache-Control"] == "no-store"
            assert "Service-Worker-Allowed" not in response.headers
        # A service worker would outlive the agent on this origin.
        async with session.get(
            f"{origin}/app/sw.js", headers={"Service-Worker": "script"}
        ) as response:
            assert response.status == 403
    assert len(upstream.requests) == 1


async def test_a_foreign_page_cannot_change_a_port(
    env: Env, upstream: Upstream
) -> None:
    agent = await env.machine_agent()
    await env.call(
        agent.id, "PUT", "/ports/data", {"port": upstream.port, "mode": "api"}
    )
    origin = await _origin(env, agent)
    async with aiohttp.ClientSession() as session:
        for method in ("POST", "PUT", "DELETE", "PATCH"):
            async with session.request(
                method, f"{origin}/data/x", headers={"Origin": "http://evil.example"}
            ) as response:
                assert response.status == 403, method
        async with session.post(
            f"{origin}/data/x", headers={"Origin": "null"}
        ) as response:
            assert response.status == 403
        assert upstream.requests == []
        # A read of a foreign page, a change of a page of this origin, and a
        # change with no Origin pass.
        async with session.get(
            f"{origin}/data/x", headers={"Origin": "http://evil.example"}
        ) as response:
            assert response.status == 200
        async with session.post(
            f"{origin}/data/x", headers={"Origin": origin}
        ) as response:
            assert response.status == 200
        async with session.post(f"{origin}/data/x") as response:
            assert response.status == 200
    assert len(upstream.requests) == 3


async def test_a_port_has_at_most_16_open_forwards(
    env: Env, upstream: Upstream, main: TestClient[Any, Any]
) -> None:
    gate = port_proxy.Gate(limit=2)
    with gate.hold(("a", "p")), gate.hold(("a", "p")):
        with pytest.raises(port_proxy.PortBusyError), gate.hold(("a", "p")):
            pass
        with gate.hold(("a", "other")):
            pass
    with gate.hold(("a", "p")):
        pass
    assert port_proxy.MAX_OPEN == 16
    # The sandbox origin and the webhook route answer 429 above the limit.
    agent = await env.machine_agent()
    await env.call(agent.id, "PUT", "/ports/app", {"port": upstream.port, "mode": "ui"})
    seen = await _hook(env, agent, upstream)
    await _opt_in(main, agent, seen)
    assert env.machine.origins is not None
    env.machine.origins.gate.limit = 0
    env.machine.hooks.gate.limit = 0
    origin = await _origin(env, agent)
    async with (
        aiohttp.ClientSession() as session,
        session.get(f"{origin}/app/") as response,
    ):
        assert response.status == 429
    response = await main.post(f"/hooks/{agent.id}/hook/in", data=b"{}")
    assert response.status == 429
    assert upstream.requests == []


async def test_a_webhook_call_ends_after_its_total_time(
    env: Env,
    upstream: Upstream,
    main: TestClient[Any, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hooks_module, "CALL_SECONDS", 0.3)
    agent = await env.machine_agent()
    seen = await _hook(env, agent, upstream)
    await _opt_in(main, agent, seen)
    with jump_clock(monkeypatch):
        response = await main.post(f"/hooks/{agent.id}/hook/in?slow=1", data=b"{}")
    assert response.status == 502
    (row,) = await _records(env, 1)
    assert row["code"] == "port_down"


async def test_a_webhook_answer_keeps_only_listed_headers(
    env: Env, upstream: Upstream, main: TestClient[Any, Any]
) -> None:
    agent = await env.machine_agent()
    seen = await _hook(env, agent, upstream)
    await _opt_in(main, agent, seen)
    response = await main.post(f"/hooks/{agent.id}/hook/in", data=b"{}")
    assert response.status == 200
    for name in (
        "Service-Worker-Allowed",
        "Alt-Svc",
        "Strict-Transport-Security",
        "Access-Control-Allow-Origin",
        "Clear-Site-Data",
        "Set-Cookie",
    ):
        assert name not in response.headers, name
    assert response.headers["ETag"] == '"v1"'
    assert response.headers["Content-Security-Policy"] == "sandbox"
    # Location passes only as a path of the same origin.
    for location, kept in (
        ("/done", True),
        ("https://evil.example/", False),
        ("//evil.example/", False),
        ("/\t/evil.example/", False),
        ("/\\evil.example/", False),
    ):
        response = await main.post(
            f"/hooks/{agent.id}/hook/in",
            params={"location": location},
            data=b"{}",
            allow_redirects=False,
        )
        assert ("Location" in response.headers) is kept, location


async def test_an_opt_in_ends_when_the_port_leaves_webhook(
    env: Env, upstream: Upstream, main: TestClient[Any, Any]
) -> None:
    agent = await env.machine_agent()
    seen = await _hook(env, agent, upstream)
    status, _ = await _opt_in(main, agent, seen)
    assert status == 200
    status, _ = await env.call(
        agent.id, "PUT", "/ports/hook", {"port": upstream.port, "mode": "ui"}
    )
    assert status == 200
    found = await _hook(env, agent, upstream)
    assert found["state"] == "waiting_opt_in"
    response = await main.post(f"/hooks/{agent.id}/hook/in", data=b"{}")
    assert response.status == 404
    assert upstream.requests == []


async def test_a_ui_port_is_no_webhook(
    env: Env, upstream: Upstream, main: TestClient[Any, Any]
) -> None:
    agent = await env.machine_agent()
    status, _ = await env.call(
        agent.id, "PUT", "/ports/hook", {"port": upstream.port, "mode": "ui"}
    )
    assert status == 201
    for method in ("GET", "POST"):
        response = await main.request(method, f"/hooks/{agent.id}/hook/")
        assert response.status == 404, method
    assert upstream.requests == []


async def test_a_webhook_of_another_kind_of_agent_is_not_found(
    env: Env, upstream: Upstream, main: TestClient[Any, Any]
) -> None:
    """Only a machine has port rows. A row of another agent (a bad restore,
    for example) still reaches nothing."""
    with other_kind() as kind:
        other = await env.h.agent(kind=kind)
        await env.h.db.run(
            lambda c: c.execute(
                "INSERT INTO machine_ports (agent_id, name, mode, port, path, methods,"
                " created_at, updated_at) VALUES (?, 'hook', 'webhook', ?, '/in',"
                " '[\"POST\"]', '2026-12-12', '2026-12-12')",
                (other.id, upstream.port),
            )
        )
        await env.h.db.run(
            lambda c: c.execute(
                "INSERT INTO machine_port_optins (agent_id, name, port, methods, path,"
                " open, decided_at) VALUES (?, 'hook', ?, '[\"POST\"]', '/in', 1,"
                " '2026-12-12')",
                (other.id, upstream.port),
            )
        )
        response = await main.post(f"/hooks/{other.id}/hook/in", data=b"{}")
        assert response.status == 404
        assert upstream.requests == []


async def test_a_webhook_of_an_agent_that_is_off_is_refused(
    env: Env, upstream: Upstream, main: TestClient[Any, Any]
) -> None:
    agent = await env.machine_agent()
    seen = await _hook(env, agent, upstream)
    await _opt_in(main, agent, seen)
    await env.h.agents.set_enabled(agent.id, False)
    response = await main.post(f"/hooks/{agent.id}/hook/in", data=b"{}")
    assert response.status == 503
    (row,) = await _records(env, 1)
    assert row["code"] == "agent_off"
    assert upstream.requests == []


@pytest.mark.parametrize(
    "tail", ["in%2F..%2Fx", "in%2fx", "in%5C..%5Cx", "in/%2e%2e/x", "in\\x"]
)
async def test_an_encoded_separator_is_not_found(
    env: Env, upstream: Upstream, main: TestClient[Any, Any], tail: str
) -> None:
    agent = await env.machine_agent()
    seen = await _hook(env, agent, upstream)
    await _opt_in(main, agent, seen)
    url = URL(f"{main.make_url('/')}hooks/{agent.id}/hook/{tail}", encoded=True)
    async with aiohttp.ClientSession() as session, session.post(url, data=b"{}") as r:
        assert r.status == 404, tail
    assert upstream.requests == []


async def test_a_sandbox_origin_body_has_a_limit(
    env: Env, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(origins_module, "MAX_PORT_BODY", 10)
    agent = await env.machine_agent()
    await env.call(
        agent.id, "PUT", "/ports/data", {"port": upstream.port, "mode": "api"}
    )
    async with (
        aiohttp.ClientSession() as session,
        session.post(f"{await _origin(env, agent)}/data/", data=b"x" * 11) as r,
    ):
        assert r.status == 413
    assert upstream.requests == []


async def test_a_port_gets_no_client_address_and_no_hagent_header(
    env: Env, upstream: Upstream, main: TestClient[Any, Any]
) -> None:
    agent = await env.machine_agent()
    await env.call(agent.id, "PUT", "/ports/app", {"port": upstream.port, "mode": "ui"})
    seen = await _hook(env, agent, upstream)
    await _opt_in(main, agent, seen)
    forged = {
        "X-Forwarded-For": "203.0.113.9",
        "Forwarded": "for=203.0.113.9",
        "X-Real-IP": "203.0.113.9",
        "Hagent-Sender": "forged",
        "X-Hagent-Agent": "forged",
    }
    async with (
        aiohttp.ClientSession() as session,
        session.get(f"{await _origin(env, agent)}/app/", headers=forged) as r,
    ):
        assert r.status == 200
    response = await main.post(f"/hooks/{agent.id}/hook/in", data=b"{}", headers=forged)
    assert response.status == 200
    assert len(upstream.requests) == 2
    for request in upstream.requests:
        names = {n.lower() for n in request[3]}
        for name in forged:
            assert name.lower() not in names, name


async def test_the_egress_proxy_protects_each_port_of_hagent(env: Env) -> None:
    """A reverse proxy in front of hagent listens on the port of a UI origin.
    The machine must not reach it through the egress proxy."""
    assert origin_ports(["https://a.example", "http://b.example:81"]) == {443, 81}
    config = env.machine._machines().config
    assert env.machine.egress is not None
    protected = env.machine.egress.protected
    for port in (8443, 80, 8099, config.origin_port_first, config.origin_port_last):
        assert port in protected, port
    assert 443 not in protected


# ------------------------------------------- second review fixes (TASK-210.6)


async def _raw(port: int, data: bytes) -> tuple[asyncio.StreamReader, Any]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(data)
    await writer.drain()
    return reader, writer


def _origin_port(origin: str) -> int:
    return int(origin.rsplit(":", 1)[1])


async def test_the_gate_counts_a_request_before_its_body(
    env: Env, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await env.machine_agent()
    await env.call(
        agent.id, "PUT", "/ports/data", {"port": upstream.port, "mode": "api"}
    )
    assert env.machine.origins is not None
    env.machine.origins.gate.limit = 0
    read: list[int] = []

    async def spy(*args: Any, **kw: Any) -> bytes:
        read.append(1)
        return b""

    monkeypatch.setattr(port_proxy, "read_body", spy)
    async with (
        aiohttp.ClientSession() as session,
        session.post(f"{await _origin(env, agent)}/data/", data=b"x" * 100_000) as r,
    ):
        assert r.status == 429
    assert read == []


async def test_a_body_that_stops_ends_with_408(
    env: Env, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(port_proxy, "IDLE_SECONDS", 0.3)
    agent = await env.machine_agent()
    await env.call(
        agent.id, "PUT", "/ports/data", {"port": upstream.port, "mode": "api"}
    )
    reader, writer = await _raw(
        _origin_port(await _origin(env, agent)),
        b"POST /data/ HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        b"Content-Length: 8000000\r\n\r\n" + b"x" * 1000,
    )
    # aiohttp may read the rest of the body for its linger time (10 s)
    # before it closes the connection. The answer comes first.
    answer = await asyncio.wait_for(reader.readline(), WAIT_SECONDS)
    writer.close()
    assert answer.startswith(b"HTTP/1.1 408 ")
    assert upstream.requests == []
    assert env.machine.origins is not None
    assert env.machine.origins.gate._open == {}


async def test_a_body_that_does_not_unpack_is_a_400(
    env: Env, upstream: Upstream
) -> None:
    agent = await env.machine_agent()
    await env.call(
        agent.id, "PUT", "/ports/data", {"port": upstream.port, "mode": "api"}
    )
    url = f"{await _origin(env, agent)}/data/"
    async with (
        aiohttp.ClientSession() as session,
        session.post(url, data=b"no gzip", headers={"Content-Encoding": "gzip"}) as r,
    ):
        assert r.status == 400
    assert upstream.requests == []


async def test_the_webhook_time_covers_the_body(
    env: Env,
    upstream: Upstream,
    main: TestClient[Any, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hooks_module, "CALL_SECONDS", 0.3)
    agent = await env.machine_agent()
    seen = await _hook(env, agent, upstream)
    await _opt_in(main, agent, seen)
    url = main.make_url("/")
    assert url.port is not None
    reader, writer = await _raw(
        url.port,
        f"POST /hooks/{agent.id}/hook/in HTTP/1.1\r\nHost: 127.0.0.1\r\n".encode()
        + b"Content-Length: 1000\r\n\r\n{",
    )
    answer = await asyncio.wait_for(reader.readline(), WAIT_SECONDS)
    writer.close()
    assert answer.startswith(b"HTTP/1.1 408 ")
    (row,) = await _records(env, 1)
    assert (row["status"], row["code"]) == (408, "timeout")
    assert upstream.requests == []


async def test_a_port_answer_has_only_the_policy_of_the_app(
    env: Env, upstream: Upstream
) -> None:
    """One click on a ui link must not give the machine the network of the
    browser. A policy header of the machine could add a report address, so
    the answer has the policy of the app only, and no report header."""
    agent = await env.machine_agent()
    for name, mode in (("app", "ui"), ("data", "api")):
        await env.call(
            agent.id, "PUT", f"/ports/{name}", {"port": upstream.port, "mode": mode}
        )
    origin = await _origin(env, agent)
    async with aiohttp.ClientSession() as session:
        for name in ("app", "data"):
            for query in ({}, {"report": "1"}, {"csp": "default-src *"}):
                async with session.get(f"{origin}/{name}/", params=query) as r:
                    assert r.status == 200
                    policies = r.headers.getall("Content-Security-Policy")
                    assert policies == [origins_module.PORT_POLICY], (name, query)
                    for header in REPORT_HEADERS:
                        if header != "Content-Security-Policy":
                            assert header not in r.headers, (name, header)
    for part in ("connect-src 'self'", "form-action 'self'", "default-src 'self'"):
        assert part in origins_module.PORT_POLICY


async def test_a_page_of_a_sandbox_origin_cannot_call_a_webhook(
    env: Env, upstream: Upstream, main: TestClient[Any, Any]
) -> None:
    page = await env.machine_agent()
    await env.call(page.id, "PUT", "/ports/app", {"port": upstream.port, "mode": "ui"})
    origin = await _origin(env, page)
    agent = await env.machine_agent()
    seen = await _hook(env, agent, upstream)
    await _opt_in(main, agent, seen)
    for value in (origin, origin.replace("127.0.0.1", "hagent.example")):
        response = await main.post(
            f"/hooks/{agent.id}/hook/in", data=b"{}", headers={"Origin": value}
        )
        assert response.status == 403, value
    assert upstream.requests == []
    response = await main.post(
        f"/hooks/{agent.id}/hook/in",
        data=b"{}",
        headers={"Origin": "https://service.example"},
    )
    assert response.status == 200


async def test_a_header_name_with_an_underscore_is_dropped(
    env: Env, upstream: Upstream
) -> None:
    """A WSGI server reads "Hagent_Sender" as "Hagent-Sender"."""
    agent = await env.machine_agent()
    await env.call(agent.id, "PUT", "/ports/app", {"port": upstream.port, "mode": "ui"})
    forged = {"Hagent_Sender": "forged", "X_Forwarded_For": "203.0.113.9"}
    async with (
        aiohttp.ClientSession() as session,
        session.get(f"{await _origin(env, agent)}/app/", headers=forged) as r,
    ):
        assert r.status == 200
    names = {n.lower() for n in upstream.requests[0][3]}
    assert not any("_" in n for n in names)


async def test_a_short_answer_closes_the_connection(env: Env) -> None:
    """The port sends Content-Length: 100 and 10 bytes, then closes. The
    client must not wait for the rest or read the next answer into it."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    server.setblocking(False)
    loop = asyncio.get_running_loop()

    async def serve() -> None:
        while True:
            conn, _ = await loop.sock_accept(server)
            await loop.sock_recv(conn, 65536)
            await loop.sock_sendall(
                conn,
                b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n"
                b"Content-Type: text/plain\r\n\r\n0123456789",
            )
            conn.close()

    task = asyncio.create_task(serve())
    try:
        agent = await env.machine_agent()
        await env.call(
            agent.id,
            "PUT",
            "/ports/app",
            {"port": server.getsockname()[1], "mode": "ui"},
        )
        reader, writer = await _raw(
            _origin_port(await _origin(env, agent)),
            b"GET /app/ HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
        )
        data = await asyncio.wait_for(reader.read(), WAIT_SECONDS)
        assert reader.at_eof()
        assert b"0123456789" in data
        writer.close()
    finally:
        task.cancel()
        server.close()


def test_a_bad_port_of_a_ui_origin_is_a_config_error() -> None:
    for value in ("http://ui.example:99999", "http://ui.example:abc"):
        with pytest.raises(ConfigError):
            parse_origins([value])
        with pytest.raises(ConfigError):
            origin_ports([value])


async def test_the_origin_check_takes_http_and_https_of_the_same_port(
    env: Env, upstream: Upstream
) -> None:
    agent = await env.machine_agent()
    await env.call(
        agent.id, "PUT", "/ports/data", {"port": upstream.port, "mode": "api"}
    )
    origin = await _origin(env, agent)
    host = origin.removeprefix("http://")
    port = _origin_port(origin)
    async with aiohttp.ClientSession() as session:
        for value, status in (
            (f"http://{host}", 200),
            (f"https://{host}", 200),
            # A page of another port on the same host: another agent, or HA.
            (f"http://127.0.0.1:{port + 1}", 403),
            (f"https://127.0.0.1:{port + 1}", 403),
            ("http://127.0.0.1:8123", 403),
            ("http://127.0.0.1", 403),
        ):
            async with session.post(
                f"{origin}/data/x", headers={"Origin": value}, data=b"{}"
            ) as response:
                assert response.status == status, value
    assert len(upstream.requests) == 2


async def test_a_failed_forward_frees_its_place_in_the_gate(
    env: Env, closed_port: int
) -> None:
    agent = await env.machine_agent()
    await env.call(agent.id, "PUT", "/ports/app", {"port": closed_port, "mode": "ui"})
    assert env.machine.origins is not None
    env.machine.origins.gate.limit = 2
    origin = await _origin(env, agent)
    async with aiohttp.ClientSession() as session:
        for _ in range(5):
            async with session.get(f"{origin}/app/") as response:
                assert response.status == 502
    assert env.machine.origins.gate._open == {}


async def test_a_second_free_of_a_port_updates_its_time(env: Env) -> None:
    agent = await env.h.agent()

    async def free() -> str:
        await env.h.db.run(
            lambda c: c.execute(
                "INSERT INTO machine_origins (agent_id, port, created_at)"
                " VALUES (?, 40500, '2026-12-12')",
                (agent.id,),
            )
        )
        await env.h.db.run(
            lambda c: c.execute(
                "DELETE FROM machine_origins WHERE agent_id = ?", (agent.id,)
            )
        )
        (row,) = await env.db(
            "SELECT freed_at FROM machine_origin_freed WHERE port = 40500"
        )
        return str(row["freed_at"])

    first = await free()
    await asyncio.sleep(0.01)
    assert await free() > first


# ------------------------------------------- third review fixes (TASK-210.6)


async def test_a_trickle_body_ends_at_the_body_time(
    env: Env, upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each part comes before the idle limit, but the whole body has a time
    too. So a slow caller cannot hold a place in the gate for hours."""
    monkeypatch.setattr(origins_module, "BODY_SECONDS", 0.5)
    agent = await env.machine_agent()
    await env.call(
        agent.id, "PUT", "/ports/data", {"port": upstream.port, "mode": "api"}
    )
    reader, writer = await _raw(
        _origin_port(await _origin(env, agent)),
        b"POST /data/ HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 1000\r\n\r\n",
    )

    async def trickle() -> None:
        with contextlib.suppress(OSError):
            while True:
                writer.write(b"x")
                await writer.drain()
                await asyncio.sleep(0.1)

    task = asyncio.create_task(trickle())
    try:
        answer = await asyncio.wait_for(reader.readline(), WAIT_SECONDS)
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        writer.close()
    assert answer.startswith(b"HTTP/1.1 408 ")
    assert upstream.requests == []
    assert env.machine.origins is not None
    assert env.machine.origins.gate._open == {}


async def test_a_browser_navigation_cannot_call_a_webhook(
    env: Env, upstream: Upstream, main: TestClient[Any, Any]
) -> None:
    """A link or a new window of a page carries no Origin. A webhook is for
    programs, so a navigation gets 403."""
    agent = await env.machine_agent()
    seen = await _hook(env, agent, upstream, methods=["GET"])
    await _opt_in(main, agent, seen)
    url = f"/hooks/{agent.id}/hook/in?data=from-a"
    for value in ("navigate", " Navigate "):
        response = await main.get(url, headers={"Sec-Fetch-Mode": value})
        assert response.status == 403, value
    assert upstream.requests == []
    for headers in ({}, {"Sec-Fetch-Mode": "cors"}):
        response = await main.get(url, headers=headers)
        assert response.status == 200, headers
    assert len(upstream.requests) == 2
