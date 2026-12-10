"""TASK-210.31: the memory of the JSON bodies of one machine agent.

The agent is untrusted. Each channel path and the answers of the MCP port
have a limit for their values and their depth before the parse. The open
requests of one agent have a limit for the bytes that they hold.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import json
import sqlite3
import tracemalloc
import types
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import aiohttp
import httpx2
import pytest
from aiohttp import web
from hagent_app.machine import bodies as bodies_module
from hagent_app.machine import channel as channel_module
from hagent_app.machine import endpoint, ha_routes, sse
from hagent_app.machine.bodies import BODIES, MODEL_BODIES, Bodies, BodyError
from hagent_app.machine.channel import ChannelServer, ChannelServices
from helpers.fake_incus import short_dir
from helpers.providers_env import ProvidersEnv
from helpers.wait import wait_until

MIB = 1024 * 1024
AGENT = "m" * 32
URL = "http://127.0.0.1:3180"
CHAT = "/llm/openai/v1/chat/completions"
HA_CALL = "/ha/api/services/light/turn_on"
POST = "post-" + "0" * 32


class Service:
    """Each method records its arguments and gives an empty object."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.go = asyncio.Event()
        self.go.set()

    def __getattr__(self, name: str) -> Any:
        async def call(*args: Any, **_kwargs: Any) -> Any:
            self.calls.append((name, *args))
            await self.go.wait()
            # ``create`` gives (row, new), and ``put_port`` gives (new, row).
            return {"create": ({}, True), "put_port": (True, {})}.get(name, {})

        return call

    def count(self, _agent_id: str) -> None:
        pass

    async def ha_version(self) -> str:
        return "2026.11.1"

    async def call_service(self, *args: Any, **_kwargs: Any) -> dict[str, Any]:
        self.calls.append(args)
        await self.go.wait()
        return {"response": None, "context_id": "c"}


@dataclass
class Env:
    server: ChannelServer
    service: Service
    sock: Path
    sent: list[httpx2.Request] = field(default_factory=list)
    go: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def bodies(self) -> Bodies:
        return self.server._sites[AGENT].runner.app[BODIES]

    @property
    def models(self) -> Bodies:
        return self.server._sites[AGENT].runner.app[MODEL_BODIES]

    def session(self) -> aiohttp.ClientSession:
        connector = aiohttp.UnixConnector(path=str(self.sock), limit=0)
        return aiohttp.ClientSession(connector=connector)

    async def call(
        self, method: str, path: str, body: Any, **headers: str
    ) -> tuple[int, Any, Any]:
        async with (
            self.session() as session,
            session.request(method, URL + path, data=body, headers=headers) as answer,
        ):
            return answer.status, await answer.json(content_type=None), answer.headers


@pytest.fixture
async def env(
    providers_env: Callable[..., Awaitable[ProvidersEnv]],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Env]:
    monkeypatch.setattr(channel_module, "LINGER_SECONDS", 0.1)

    async def facts(_agent_id: str) -> dict[str, Any] | None:
        return {}

    async def upstream(request: httpx2.Request) -> httpx2.Response:
        found.sent.append(request)
        await found.go.wait()
        return httpx2.Response(200, json={"usage": {"prompt_tokens": 1}})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(upstream))
    providers = await providers_env(http_client=client)

    def row(conn: sqlite3.Connection) -> None:
        with conn:
            conn.execute(
                "INSERT INTO agents (id, name, enabled, current_version, created_at,"
                " updated_at, kind) VALUES (?, 'm', 1, 1, '', '', 'machine')",
                (AGENT,),
            )

    await providers.db.run(row)
    service = Service()
    part = cast("Any", service)
    server = ChannelServer(
        facts,
        ChannelServices(
            relay=providers.component.relay,
            ha=part,
            ha_client=part,
            messages=part,
            inbox=part,
            options=part,
            requests=part,
            versions=part,
            ui=part,
        ),
    )
    async with short_dir() as folder:
        found = Env(server, service, folder / "s.sock")
        found.go.set()
        await server.open(AGENT, found.sock, None)
        try:
            yield found
        finally:
            found.go.set()
            service.go.set()
            await server.close_all()


def flood(count: int) -> bytes:
    return b'{"a": [' + b"[]," * count + b"1]}"


def deep(levels: int) -> bytes:
    return b'{"a": ' + b"[" * levels + b"]" * levels + b"}"


def prompt(content: Any) -> bytes:
    message = {"role": "user", "content": content}
    return json.dumps({"model": "openai/gpt-4o-mini", "messages": [message]}).encode()


# ---------------------------------------------------------- each path (AC 1, 3)

HAGENT_PATHS = (
    ("POST", "/messages"),
    ("PATCH", f"/messages/{POST}"),
    ("POST", f"/messages/{POST}/pin"),
    ("PUT", "/messages/options"),
    ("POST", "/inbox/ack"),
    ("POST", "/inbox/inbox-1/lease"),
    ("POST", "/inbox/inbox-1/result"),
    ("POST", "/requests"),
    ("POST", "/versions"),
    ("PUT", "/backup"),
    ("PUT", "/ports/web"),
)
MODEL_PATHS = tuple(("POST", path) for path in channel_module.LLM_PATHS)


def _refusal(path: str, body: Any, headers: Any) -> tuple[str, str]:
    """The code and the text of a refusal, in the error shape of its path."""
    if path.startswith("/ha/"):
        assert headers["Hagent-Error"] == body["code"]
        return body["code"], body["message"]
    error = body["error"]
    if path.startswith("/llm/anthropic/"):
        assert body["type"] == "error"
        names = {
            "invalid_request_error": "bad_request",
            "request_too_large": "too_large",
            "rate_limit_error": "rate_limited",
        }
        return names[error["type"]], error["message"]
    assert ("param" in error) == path.startswith("/llm/")
    assert ("retry_after" in error) != path.startswith("/llm/")
    return error["code"], error["message"]


@pytest.mark.parametrize(
    ("method", "path"), [*HAGENT_PATHS, *MODEL_PATHS, ("POST", HA_CALL)]
)
async def test_each_path_refuses_a_hostile_body_before_the_parse(
    env: Env, monkeypatch: pytest.MonkeyPatch, method: str, path: str
) -> None:
    model = path.startswith("/llm/")
    values = 1_000_000 if model else 100_000
    size = bodies_module.MAX_BODY_BYTES if model else bodies_module.MAX_COMMAND_BYTES

    def no_parse(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError

    with monkeypatch.context() as patch:
        patch.setattr("hagent_app.json_text.json.loads", no_parse)
        answers = [
            await env.call(method, path, flood(values)),
            await env.call(method, path, deep(101)),
            await env.call(method, path, b" " * (size + 1)),
            # With no Content-Length, and small on the wire.
            await env.call(
                method,
                path,
                gzip.compress(b" " * (size + 1), 1),
                **{"Content-Encoding": "gzip"},
            ),
        ]
    bad = await env.call(method, path, b"{")
    assert [a[0] for a in (*answers, bad)] == [400, 400, 413, 413, 400]
    found = [_refusal(path, a[1], a[2]) for a in (*answers, bad)]
    assert [code for code, _ in found] == [
        "bad_request",
        "bad_request",
        "too_large",
        "too_large",
        "bad_request",
    ]
    assert f"more than {values} values" in found[0][1]
    assert "levels deep" in found[1][1]
    assert found[4][1].endswith("the body is not JSON")
    assert (env.service.calls, env.sent) == ([], [])
    assert env.bodies.held == env.models.held == 0


async def test_a_body_that_does_not_unpack_is_a_bad_request(env: Env) -> None:
    for path in ("/messages", CHAT, HA_CALL):
        status, body, headers = await env.call(
            "POST", path, b"no gzip", **{"Content-Encoding": "gzip"}
        )
        assert (status, _refusal(path, body, headers)[0]) == (400, "bad_request")


async def test_the_app_does_not_unpack_the_rest_of_a_refused_body(env: Env) -> None:
    """aiohttp reads the rest of a body after the answer, for 10 s at most.
    1 GiB of spaces needs 1 MiB on the wire."""
    part = gzip.compress(b" " * MIB, 9)
    for path in ("/messages", "/otel/v1/traces", "/self"):
        reader, writer = await asyncio.open_unix_connection(str(env.sock))
        raw = part * 1024
        writer.write(
            f"POST {path} HTTP/1.1\r\nHost: x\r\nContent-Encoding: gzip\r\n"
            f"Content-Length: {len(raw) + 1}\r\n\r\n".encode()
        )
        writer.write(raw)
        async with asyncio.timeout(5):
            with contextlib.suppress(ConnectionResetError):
                assert (await reader.read()).startswith(b"HTTP/1.1 4")
        writer.close()


async def test_each_websocket_command_has_the_limits(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with env.session() as session:
        async with session.ws_connect(f"{URL}/ha/api/websocket") as ws:
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": "x"})
            assert (await ws.receive_json())["type"] == "auth_ok"
            for raw in (flood(100_000), deep(101), b"{"):
                await ws.send_str(raw.decode())
                answer = await ws.receive_json()
                assert (answer["id"], answer["type"]) == (None, "result")
                assert answer["success"] is False
                assert answer["error"]["code"] == "invalid_format"
            # The connection stays, also for a batch of commands.
            await ws.send_json([{"id": n, "type": "ping"} for n in range(250)])
            for n in range(250):
                assert await ws.receive_json() == {"id": n, "type": "pong"}
            assert env.bodies.held == 0
            monkeypatch.setattr(ha_routes, "MAX_WEBSOCKETS", 1)
            status, body, headers = await env.call("GET", "/ha/api/websocket", None)
            assert (status, body["code"]) == (429, "rate_limited")
            assert headers["retry-after"] == "1"
            # aiohttp closes the connection while the client still sends.
            with contextlib.suppress(ConnectionError):
                await ws.send_str(" " * (bodies_module.MAX_COMMAND_BYTES + 1))
                assert (await ws.receive()).type is not aiohttp.WSMsgType.TEXT
        # The closed connection gives its place back.
        async with session.ws_connect(f"{URL}/ha/api/websocket") as ws:
            await ws.receive_json()
            await ws.send_str(flood(100_000).decode())
            assert (await ws.receive_json())["type"] == "auth_invalid"


# ------------------------------------------------------- the held bytes (AC 2)


async def test_the_unparsed_bodies_of_one_agent_have_a_limit(
    env: Env,
) -> None:
    env.bodies.limit = env.models.limit = MIB
    go = asyncio.Event()

    async def slow() -> AsyncIterator[bytes]:
        yield b" " * MIB
        await go.wait()
        yield b'{"result": 1}'

    async with env.session() as session:
        first = [
            asyncio.create_task(session.post(URL + CHAT, data=slow())),
            asyncio.create_task(session.post(URL + "/requests", data=slow())),
        ]
        await wait_until(lambda: env.bodies.held == env.models.held == MIB)
        for path in ("/messages", CHAT, "/llm/anthropic/v1/messages", HA_CALL):
            status, body, headers = await env.call("POST", path, b"{}")
            assert status == 429
            assert _refusal(path, body, headers)[0] == "rate_limited"
            assert headers["retry-after"] == "1"
        # A path with no body still answers.
        assert (await env.call("GET", "/self", None))[0] == 200
        # A cancelled upload gives its bytes back.
        first[0].cancel()
        await wait_until(lambda: env.models.held == 0)
        assert (await env.call("POST", CHAT, prompt("x")))[0] == 200
        go.set()
        answer = await first[1]
        assert answer.status == 201
        answer.release()
    await wait_until(lambda: env.bodies.held == 0)


async def test_large_open_model_calls_leave_the_other_paths_free(env: Env) -> None:
    raw = prompt("x" * MIB)
    env.models.limit = env.bodies.limit = 2 * len(raw)
    env.go.clear()
    calls = [asyncio.create_task(env.call("POST", CHAT, raw)) for _ in range(2)]
    await wait_until(lambda: len(env.sent) == 2)
    assert (await env.call("POST", CHAT, prompt("x")))[0] == 429
    assert (await env.call("POST", HA_CALL, b'{"entity_id": "light.a"}'))[0] == 200
    assert (await env.call("POST", "/requests", b"{}"))[0] == 201
    env.go.set()
    assert [(await call)[0] for call in calls] == [200, 200]
    assert env.models.held == 0


async def test_a_parsed_command_counts_until_its_request_ends(env: Env) -> None:
    env.bodies.limit = MIB
    env.service.go.clear()
    # About 1.4 MiB of values. One request alone always fits.
    raw = flood(10_000)
    first = asyncio.create_task(env.call("POST", HA_CALL, raw))
    await wait_until(lambda: len(env.service.calls) == 1)
    assert env.bodies.held > MIB
    assert (await env.call("POST", HA_CALL, raw))[0] == 429
    env.service.go.set()
    assert (await first)[0] == 200
    assert env.bodies.held == 0
    assert (await env.call("POST", HA_CALL, raw))[0] == 200


async def test_a_call_with_no_model_slot_does_not_read_its_body(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(channel_module, "MAX_MODEL_CALLS", 1)
    await env.server.close(AGENT)
    await env.server.open(AGENT, env.sock, None)
    env.go.clear()
    first = asyncio.create_task(env.call("POST", CHAT, prompt("x")))
    await wait_until(lambda: len(env.sent) == 1)

    async def never(*_args: Any) -> Any:
        raise AssertionError

    with monkeypatch.context() as patch:
        patch.setattr(channel_module, "read_body", never)
        status, body, _ = await env.call("POST", CHAT, prompt("x" * 8 * MIB))
    assert (status, body["error"]["code"]) == (429, "rate_limited")
    env.go.set()
    assert (await first)[0] == 200


# ------------------------------------------------------------- models (AC 4)


async def test_16_open_model_calls_hold_no_parsed_body(env: Env) -> None:
    raw = prompt([[]] * 200_000)
    tracemalloc.start()
    try:
        parsed = json.loads(raw)
        one = tracemalloc.get_traced_memory()[0]
        del parsed
        env.go.clear()
        before = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        calls = [asyncio.create_task(env.call("POST", CHAT, raw)) for _ in range(16)]
        await wait_until(lambda: len(env.sent) == 16, 60)
        now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # The provider bytes of 16 calls, and one parsed body at a time.
    held = sum(len(r.content) for r in env.sent)
    assert env.models.held == held
    assert one > 10 * len(raw)
    assert now - before < 2 * held + one
    assert peak - before < 2 * held + 4 * one < 8 * one
    env.go.set()
    assert {(await call)[0] for call in calls} == {200}
    assert env.models.held == 0


async def test_large_normal_model_calls_pass_unchanged(env: Env) -> None:
    image = {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64," + "iVBORw0K" * (3 * MIB)},
    }
    schema: dict[str, Any] = {"type": "string"}
    for _ in range(30):
        schema = {"type": "object", "properties": {"é": schema}}
    tool = {"type": "function", "function": {"name": "t", "parameters": schema}}
    history = [
        {"role": "user" if n % 2 else "assistant", "content": f'{n} "é" 😀\n\u0001'}
        for n in range(4000)
    ]
    result = {"role": "tool", "tool_call_id": "c", "content": "{\\n 12.5}" * MIB}
    for messages in (
        [{"role": "user", "content": [image]}],
        history,
        [*history, result],
        [{"role": "user", "content": "\ud800 a lone surrogate"}],
    ):
        body = {"model": "gpt-4o-mini", "messages": messages, "tools": [tool]}
        raw = json.dumps(body).encode()
        assert (await env.call("POST", CHAT, raw))[0] == 200
        sent = env.sent.pop()
        assert json.loads(sent.content) == body
        assert sent.headers["content-length"] == str(len(sent.content))


# ---------------------------------------------------------------- MCP port


@dataclass
class Mcp:
    endpoints: endpoint.Endpoints
    answer: Callable[[], web.Response]
    go: asyncio.Event = field(default_factory=asyncio.Event)
    open: int = 0

    async def call(self) -> Any:
        return await self.endpoints.mcp(AGENT, "tools/call", {})


@pytest.fixture
async def mcp(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Mcp]:
    async def handle(request: web.Request) -> web.Response:
        body = await request.json()
        if body["method"] != "tools/call":
            return web.json_response({"id": body.get("id"), "result": {}})
        found.open += 1
        await found.go.wait()
        return found.answer()

    app = web.Application()
    app.router.add_post("/", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    async with short_dir() as folder:
        sock = str(folder / "mcp.sock")
        await web.UnixSite(runner, sock).start()
        endpoints = endpoint.Endpoints(cast("Any", None), lambda _a, _m: sock)

        async def declared(_agent_id: str, _mode: str) -> Any:
            return types.SimpleNamespace(path="/")

        monkeypatch.setattr(endpoints, "declared", declared)
        found = Mcp(endpoints, lambda: web.json_response({"id": 2, "result": 1}))
        found.go.set()
        try:
            yield found
        finally:
            found.go.set()
            await runner.cleanup()


def _sse(*events: bytes) -> web.Response:
    data = b"".join(b"data: " + event + b"\n\n" for event in events)
    return web.Response(body=data, content_type="text/event-stream")


async def test_the_answers_of_the_mcp_port_have_the_limits(mcp: Mcp) -> None:
    for raw in (flood(100_000), deep(101), b"{"):
        for answer in (
            lambda raw=raw: web.Response(body=raw, content_type="application/json"),
            lambda raw=raw: _sse(raw),
        ):
            mcp.answer = answer
            with pytest.raises(endpoint.EndpointError, match="the mcp port failed"):
                await mcp.call()
    mcp.answer = lambda: _sse(*[b"1"] * (sse.MAX_EVENTS + 1))
    with pytest.raises(endpoint.EndpointError, match="events"):
        await mcp.call()
    mcp.answer = lambda: web.Response(body=b" " * (endpoint.MAX_MCP_BYTES + 1))
    with pytest.raises(endpoint.EndpointError, match="too large"):
        await mcp.call()
    assert mcp.endpoints._answers == {}


async def test_a_large_mcp_answer_arrives_in_full(mcp: Mcp) -> None:
    """``StreamReader.read(n)`` gives only the part that is there."""
    text = "x" * (3 * MIB)
    message = json.dumps({"id": 2, "result": text}).encode()
    mcp.answer = lambda: web.Response(body=message, content_type="application/json")
    assert await mcp.call() == text
    mcp.answer = lambda: _sse(b'{"method": "progress"}', message)
    assert await mcp.call() == text


async def test_the_open_mcp_requests_of_one_agent_have_a_limit(
    mcp: Mcp, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(endpoint, "MAX_MCP_CALLS", 2)
    mcp.go.clear()
    waiting = [asyncio.create_task(mcp.call()) for _ in range(2)]
    await wait_until(lambda: mcp.open == 2)
    with pytest.raises(endpoint.EndpointBusyError, match="more than 2"):
        await mcp.call()
    mcp.go.set()
    assert await asyncio.gather(*waiting) == [1, 1]
    assert mcp.endpoints._answers == {}


async def test_the_parse_of_a_hold_raises_one_error_type() -> None:
    for raw in (b"", b"\xff", b"[NaN]", b"[" * 200):
        with Bodies().hold() as hold, pytest.raises(BodyError) as info:
            await hold.parse(raw)
        assert info.value.code == "bad_request"
    with Bodies().hold() as hold:
        assert str(await hold.parse(b"[NaN]", constants=True)) == "[nan]"
