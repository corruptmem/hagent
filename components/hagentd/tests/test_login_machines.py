"""The session check around the machines (TASK-267.1).

- A sandbox origin needs a session, on each path.
- No forward gives a cookie of the browser to a machine.
- A stream and a terminal end with the session.
- The links to a sandbox origin use HTTPS behind a TLS proxy.
"""

from __future__ import annotations

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, cast

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.config import Config
from hagent_app.http.server import HttpServer
from hagent_app.ingress.origin import OriginGuard
from hagent_app.login import (
    LoginComponent,
    LoginRequiredError,
    Person,
    check_without_login,
)
from hagent_app.login.component import SESSION_COOKIE
from hagent_app.login.sessions import Session
from hagent_app.machine import port_proxy
from hagent_app.machine.hooks import ROUTES as HOOK_ROUTES
from helpers.wait import WAIT_SECONDS, wait_until
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_machine_ports import _hook, _opt_in
from test_machine_terminal import _bytes
from test_machine_terminal import (
    env as terminal_env,  # noqa: F401 - the fixture
)
from yarl import URL

HOST = "hagent.example.lan"
OPTIONS = {
    "ingress": {"allowed_addresses": ["127.0.0.1"], "ui_origins": [f"https://{HOST}"]},
    "login": {"ha_url": "https://ha.example"},
}

# A program that tries to replace the session cookie with an HTTP answer.
EVIL_COOKIE = {"Set-Cookie": f"{SESSION_COOKIE}=evil; Path=/; Secure; HttpOnly"}


@dataclass
class Program:
    """A program in a machine. It answers with the request that it got."""

    port: int
    requests: list[dict[str, str]] = field(default_factory=list)
    end: asyncio.Event = field(default_factory=asyncio.Event)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.requests.append({k.lower(): v for k, v in request.headers.items()})
        if "stream" not in request.query:
            return web.json_response(self.requests[-1], headers=EVIL_COOKIE)
        response = web.StreamResponse(
            headers={"Content-Type": "text/event-stream", **EVIL_COOKIE}
        )
        await response.prepare(request)
        await response.write(b"data: 1\n\n")
        # A quiet stream: no later write shows the app a closed connection.
        await self.end.wait()
        return response


@pytest.fixture
async def program() -> AsyncIterator[Program]:
    found = Program(0)
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", found.handle)
    runner = web.AppRunner(app, shutdown_timeout=0.1)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        found.port = int(runner.addresses[0][1])
        yield found
    finally:
        found.end.set()
        await runner.cleanup()


def _login_ctx(env: Env) -> Any:
    config = dataclasses.replace(env.ctx.config, options=OPTIONS)
    return dataclasses.replace(env.ctx, config=config)


@pytest.fixture
async def login(env: Env) -> AsyncIterator[LoginComponent]:
    found = LoginComponent(open_routes=HOOK_ROUTES)
    await found.start(_login_ctx(env))
    assert env.machine.origins is not None
    env.machine.origins.session = found.enter
    yield found
    await found.stop()


async def _cookie(login: LoginComponent) -> dict[str, str]:
    assert login.sessions is not None
    value = await login.sessions.create(Person("a" * 32, "Person A"))
    return {"Cookie": f"theme=dark; {SESSION_COOKIE}={value}"}


def _session(login: LoginComponent) -> Session:
    assert login.sessions is not None
    (found,) = login.sessions._by_key.values()
    return found


async def _ports(env: Env, program: Program) -> tuple[Agent, str]:
    agent = await env.machine_agent()
    for name, mode in (("page", "ui"), ("data", "api")):
        status, _ = await env.call(
            agent.id, "PUT", f"/ports/{name}", {"port": program.port, "mode": mode}
        )
        assert status == 201
    assert env.machine.origins is not None
    return agent, f"http://127.0.0.1:{env.machine.origins.ports()[agent.id]}"


async def test_each_path_of_a_sandbox_origin_needs_a_session(
    env: Env, login: LoginComponent, program: Program
) -> None:
    _agent, origin = await _ports(env, program)
    cookie = await _cookie(login)
    paths = {
        "/page/": 200,
        "/data/x": 200,
        # The token check of the proxy page still runs, after the session check.
        "/view-proxy": 403,
        "/view-proxy?t=x": 403,
        "/missing/": 404,
        "/": 404,
    }
    async with aiohttp.ClientSession() as http:
        for path, status in paths.items():
            for method in ("GET", "POST"):
                for headers in ({}, {"Cookie": f"{SESSION_COOKIE}=wrong"}):
                    async with http.request(
                        method, origin + path, headers=headers
                    ) as response:
                        assert response.status == 401, (method, path)
            async with http.get(origin + path, headers=cookie) as response:
                assert response.status == status, path
    assert len(program.requests) == 2


async def test_no_forward_gives_a_cookie_to_a_machine(
    env: Env, login: LoginComponent, program: Program
) -> None:
    """Each way from a browser to a machine: the methods, a stream, an upgrade
    to a WebSocket, a cookie in more than one header, and a webhook."""
    agent, origin = await _ports(env, program)
    cookie = await _cookie(login)
    value = cookie["Cookie"].rsplit("=", 1)[1]
    upgrade = {
        **cookie,
        "Connection": "Upgrade",
        "Upgrade": "websocket",
        "Sec-WebSocket-Version": "13",
        "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
    }
    async with aiohttp.ClientSession() as http:
        for method in ("GET", "HEAD", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
            for path in ("/page/", "/data/x?a=1"):
                async with http.request(
                    method, origin + path, headers=cookie
                ) as response:
                    assert response.status == 200, method
        async with http.get(f"{origin}/page/", headers=upgrade) as response:
            assert response.status == 200
        two = [("Cookie", "a=1"), ("cookie", cookie["Cookie"])]
        async with http.get(f"{origin}/page/", headers=two) as response:
            assert response.status == 200
        async with http.get(f"{origin}/page/?stream", headers=cookie) as response:
            assert await response.content.readany() == b"data: 1\n\n"
        for path in ("/page/", "/data/"):
            with pytest.raises(aiohttp.WSServerHandshakeError):
                await http.ws_connect(origin + path, headers=cookie)
        server = HttpServer(host="127.0.0.1", port=0)
        server.add_middleware(login.middleware)
        server.add_routes(env.machine.routes())
        main = TestClient(TestServer(server.make_app()))
        async with main:
            port = await _hook(env, agent, cast("Any", program))
            main.session.headers.update(cookie)
            assert (await _opt_in(main, agent, port))[0] == 200
            response = await main.post(f"/hooks/{agent.id}/hook/in", data=b"x")
            assert response.status == 200
    assert len(program.requests) == 20
    for headers in program.requests:
        assert "cookie" not in headers
        assert value not in str(headers)
        assert "upgrade" not in headers


async def test_no_answer_of_a_machine_sets_a_cookie(
    env: Env, login: LoginComponent, program: Program
) -> None:
    """The answer of a webhook comes from the origin of the UI itself."""
    agent, origin = await _ports(env, program)
    cookie = await _cookie(login)
    server = HttpServer(host="127.0.0.1", port=0)
    server.add_middleware(login.middleware)
    server.add_routes(env.machine.routes())
    async with (
        aiohttp.ClientSession(headers=cookie) as http,
        TestClient(TestServer(server.make_app())) as main,
    ):
        for path in ("/page/", "/data/x", "/page/?stream"):
            async with http.get(origin + path) as response:
                assert response.status == 200, path
                assert "Set-Cookie" not in response.headers, path
        port = await _hook(env, agent, cast("Any", program))
        main.session.headers.update(cookie)
        assert (await _opt_in(main, agent, port))[0] == 200
        response = await main.post(f"/hooks/{agent.id}/hook/in", data=b"x")
        assert response.status == 200
        assert "Set-Cookie" not in response.headers
    assert len(program.requests) == 4


async def test_a_webhook_needs_no_session_and_its_opt_in_does(
    env: Env, login: LoginComponent, program: Program
) -> None:
    agent = await env.machine_agent()
    port = await _hook(env, agent, cast("Any", program))
    server = HttpServer(host="127.0.0.1", port=0)
    server.add_middleware(login.middleware)
    server.add_routes(env.machine.routes())
    async with TestClient(TestServer(server.make_app())) as main:
        assert (await _opt_in(main, agent, port))[0] == 401
        response = await main.post(f"/hooks/{agent.id}/hook/in", data=b"x")
        assert response.status == 404
        cookie = await _cookie(login)
        response = await main.put(
            f"/api/agents/{agent.id}/machine/ports/hook/opt-in",
            json={"open": True, **{k: port[k] for k in ("port", "methods", "path")}},
            headers=cookie,
        )
        assert response.status == 200
        response = await main.post(f"/hooks/{agent.id}/hook/in", data=b"x")
        assert response.status == 200
    assert len(program.requests) == 1


async def test_the_channel_of_a_machine_needs_no_session(
    env: Env, login: LoginComponent
) -> None:
    assert login.sessions is not None
    agent = await env.machine_agent()
    status, _ = await env.call(agent.id, "GET", "/self")
    assert status == 200


async def test_a_stream_of_a_machine_ends_with_the_session(
    env: Env, login: LoginComponent, program: Program
) -> None:
    _agent, origin = await _ports(env, program)
    cookie = await _cookie(login)
    assert env.machine.origins is not None
    gate = env.machine.origins.gate
    async with aiohttp.ClientSession() as http:
        async with http.get(f"{origin}/page/?stream", headers=cookie) as response:
            assert await response.content.readany() == b"data: 1\n\n"
            assert gate._open
            assert login.sessions is not None
            await login.sessions.end([_session(login)])
            with pytest.raises(aiohttp.ClientError):
                async with asyncio.timeout(WAIT_SECONDS):
                    await response.content.readany()
        # The app let go of the machine too, without a new part of the stream.
        await wait_until(lambda: not gate._open)
        async with http.get(f"{origin}/page/", headers=cookie) as response:
            assert response.status == 401


async def test_a_closed_tab_frees_its_place_at_a_port(
    env: Env, program: Program
) -> None:
    """TASK-292.31: a quiet stream shows no closed connection by itself. A page
    that the operator reloads must not use up the places of its port."""
    _agent, origin = await _ports(env, program)
    assert env.machine.origins is not None
    gate = env.machine.origins.gate
    url = f"{origin}/page/?stream"
    async with aiohttp.ClientSession() as http:
        tabs = [await http.get(url) for _ in range(port_proxy.MAX_OPEN)]
        for tab in tabs:
            assert await tab.content.readany() == b"data: 1\n\n"
        async with http.get(f"{origin}/page/") as response:
            assert response.status == 429
        for tab in tabs:
            tab.close()

        async with asyncio.timeout(2):
            await wait_until(lambda: not gate._open)
        async with http.get(f"{origin}/page/") as response:
            assert response.status == 200


async def test_a_terminal_ends_with_the_session(
    env: Env,
    login: LoginComponent,
    terminal_env: Any,  # noqa: F811 - the fixture
) -> None:
    server = HttpServer(host="127.0.0.1", port=0)
    server.add_middleware(login.middleware)
    server.add_routes(terminal_env.terminals.routes())
    path = "/api/agents/a1/machine/terminal"
    async with TestClient(TestServer(server.make_app())) as main:
        origin = {"Origin": f"http://127.0.0.1:{main.port}"}
        with pytest.raises(aiohttp.WSServerHandshakeError) as info:
            await main.ws_connect(path, headers=origin)
        assert info.value.status == 401
        assert terminal_env.audit.calls == []
        headers = {**origin, **await _cookie(login)}
        async with main.ws_connect(path, headers=headers) as ws:
            assert await _bytes(ws) == b"root@machine:~# "
            assert terminal_env.terminals.places() == 1
            assert login.sessions is not None
            await login.sessions.end([_session(login)])
            message = await ws.receive(timeout=WAIT_SECONDS)
            assert message.type in {
                aiohttp.WSMsgType.CLOSE,
                aiohttp.WSMsgType.CLOSED,
                aiohttp.WSMsgType.ERROR,
            }
        await wait_until(lambda: terminal_env.terminals.places() == 0)
        # The audit row of the terminal has its end.
        await wait_until(lambda: len(terminal_env.audit.ends) == 1)


async def test_the_sandbox_origins_refuse_when_the_login_is_not_there(
    env: Env, program: Program
) -> None:
    """The option is on, but no login component gave its check."""
    _agent, origin = await _ports(env, program)
    assert env.machine.origins is not None
    async with aiohttp.ClientSession() as http:
        async with http.get(f"{origin}/page/") as response:
            assert response.status == 200
        env.machine.origins.session = check_without_login(_login_ctx(env).config)
        async with http.get(f"{origin}/page/") as response:
            assert response.status == 401


def test_the_check_without_a_login_component() -> None:
    def config(options: dict[str, Any]) -> Config:
        return dataclasses.replace(
            Config(ha_url="ws://x", ha_token="t", data_dir=cast("Any", None)),  # noqa: S106
            options=options,
        )

    with check_without_login(config({}))(cast("Any", None)):
        pass
    with pytest.raises(LoginRequiredError):
        check_without_login(config(OPTIONS))(cast("Any", None))


@pytest.mark.parametrize(
    ("host", "origin"),
    [(HOST, f"https://{HOST}"), ("127.0.0.1", "http://127.0.0.1")],
)
async def test_the_links_to_a_sandbox_origin_use_the_scheme_of_the_browser(
    env: Env, program: Program, host: str, origin: str
) -> None:
    """Behind a TLS proxy the app gets plain HTTP. A header does not decide."""
    agent, address = await _ports(env, program)
    port = address.rsplit(":", 1)[1]
    guard = OriginGuard()
    await guard.start(_login_ctx(env))
    server = HttpServer(host="127.0.0.1", port=0)
    server.add_middleware(guard.middleware)
    server.add_routes(env.machine.routes())
    headers = {"Host": host, "X-Forwarded-Proto": "https"}
    get: Callable[..., Any]
    async with TestClient(TestServer(server.make_app())) as main:
        get = main.get
        base = f"/api/agents/{agent.id}/machine"
        state = await (await get(f"{base}/state", headers=headers)).json()
        assert {p["url"] for p in state["ports"]} == {
            f"{origin}:{port}/page/",
            f"{origin}:{port}/data/",
        }
        view = await (await get(f"{base}/view", headers=headers)).json()
        assert view["origin"] == f"{origin}:{port}"
        assert view["proxy_url"].startswith(f"{origin}:{port}/view-proxy?t=")
        assert env.machine.origins is not None
        token = env.machine.origins.tokens.check(URL(view["proxy_url"]).query["t"])
        assert token is not None
        assert token.ui_origin == origin
