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
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import aiohttp
import httpx2
import pytest
from hagent_app import json_body, json_text
from hagent_app.machine import bodies as bodies_module
from hagent_app.machine import channel as channel_module
from hagent_app.machine import ha_routes
from hagent_app.machine.bodies import (
    BODIES,
    MODEL_BODIES,
    Bodies,
    Total,
)
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.json_worker import JsonWorker, JsonWorkerError
from helpers.fake_incus import short_dir
from helpers.providers_env import ProvidersEnv
from helpers.wait import HANG_SECONDS, WAIT_SECONDS, wait_until

MIB = 1024 * 1024
AGENT = "m" * 32
OTHER = "n" * 32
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
    total: Total
    sent: list[httpx2.Request] = field(default_factory=list)
    go: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def bodies(self) -> Bodies:
        return self.server._sites[AGENT].runner.app[BODIES]

    @property
    def models(self) -> Bodies:
        return self.server._sites[AGENT].runner.app[MODEL_BODIES]

    def session(self, agent: str = AGENT) -> aiohttp.ClientSession:
        sock = self.sock.with_name(f"{agent}.s") if agent != AGENT else self.sock
        connector = aiohttp.UnixConnector(path=str(sock), limit=0)
        return aiohttp.ClientSession(connector=connector)

    async def open_other(self) -> Bodies:
        """Open the channel of a second agent."""
        await self.server.open(OTHER, self.sock.with_name(f"{OTHER}.s"), None)
        return self.server._sites[OTHER].runner.app[BODIES]

    async def call(
        self, method: str, path: str, body: Any, agent: str = AGENT, **headers: str
    ) -> tuple[int, Any, Any]:
        async with (
            self.session(agent) as session,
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
        # Only model calls take part in the gate and the memory count.
        if request.method != "POST":
            return httpx2.Response(
                200, json={"data": {"total_credits": 100, "total_usage": 0}}
            )
        found.sent.append(request)
        await found.go.wait()
        return httpx2.Response(200, json={"usage": {"prompt_tokens": 1}})

    client = httpx2.AsyncClient(transport=httpx2.MockTransport(upstream))
    providers = await providers_env(http_client=client)

    def row(conn: sqlite3.Connection) -> None:
        with conn:
            conn.executemany(
                "INSERT INTO agents (id, name, enabled, current_version, created_at,"
                " updated_at, kind) VALUES (?, ?, 1, 1, '', '', 'machine')",
                [(AGENT, "m"), (OTHER, "n")],
            )

    await providers.db.run(row)
    service = Service()
    part = cast("Any", service)
    total = Total()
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
            header=part,
        ),
        total,
    )
    async with short_dir() as folder:
        found = Env(server, service, folder / "s.sock", total)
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


def many_values(values: str) -> bytes:
    """A model call with ``values`` in a field that can hold any JSON."""
    return prompt("Hi").removesuffix(b"}") + f', "metadata": {values}}}'.encode()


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
    ("PUT", "/header/links/web"),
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
    ("method", "path"), [HAGENT_PATHS[0], MODEL_PATHS[0], ("POST", HA_CALL)]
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
    await wait_until(lambda: env.bodies.held == env.models.held == 0)


@pytest.mark.parametrize("encodings", [["gzip"], ["identity", "gzip"]])
async def test_the_app_does_not_unpack_the_rest_of_a_refused_body(
    env: Env, monkeypatch: pytest.MonkeyPatch, encodings: list[str]
) -> None:
    """aiohttp reads the rest of a body after the answer, for the linger time.
    1 GiB of spaces needs 1 MiB on the wire. aiohttp uses the last of two
    headers."""
    monkeypatch.setattr(channel_module, "LINGER_SECONDS", 30)
    await env.server.close(AGENT)
    await env.server.open(AGENT, env.sock, None)
    part = gzip.compress(b" " * MIB, 9)
    lines = "".join(f"Content-Encoding: {name}\r\n" for name in encodings)
    for path in ("/messages", "/otel/v1/traces", "/self"):
        reader, writer = await asyncio.open_unix_connection(str(env.sock))
        raw = part * 1024
        writer.write(
            f"POST {path} HTTP/1.1\r\nHost: x\r\n{lines}"
            f"Content-Length: {len(raw) + 1}\r\n\r\n".encode()
        )
        writer.write(raw)
        async with asyncio.timeout(WAIT_SECONDS):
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


async def test_all_agents_have_one_limit_together(env: Env) -> None:
    await env.open_other()
    env.total.limit = MIB
    env.service.go.clear()
    raw = flood(5_000)  # about 0.7 MiB of values
    first = asyncio.create_task(env.call("POST", HA_CALL, raw))
    await wait_until(lambda: len(env.service.calls) == 1)
    for path in (HA_CALL, "/requests", CHAT):
        status, body, headers = await env.call("POST", path, raw * 30, OTHER)
        assert status == 429
        code, text = _refusal(path, body, headers)
        assert code == "rate_limited"
        assert text.endswith("of all agents hold too much memory")
    # The small requests of the other agent still pass.
    env.total.limit = 1
    assert (await env.call("POST", CHAT, prompt("x"), OTHER))[0] == 200
    env.total.limit = MIB
    env.service.go.set()
    assert (await first)[0] == 200
    await wait_until(lambda: env.total.held == 0)
    assert (await env.call("POST", HA_CALL, raw, OTHER))[0] == 200


async def test_one_parse_at_a_time_for_all_agents(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await env.open_other()
    real, read = json_text.loads_counted, JsonWorker._run
    go, lock = threading.Event(), threading.Lock()
    running: list[int] = [0, 0]  # now, and the most

    def wait() -> None:
        with lock:
            running[0] += 1
            running[1] = max(running)
        go.wait(HANG_SECONDS)
        with lock:
            running[0] -= 1

    def slow(raw: bytes, *args: Any) -> Any:
        if len(raw) > bodies_module.INLINE_BYTES:
            wait()
        return real(raw, *args)

    def slow_worker(worker: JsonWorker, step: Any, args: Any) -> Any:
        if step is json_body.read:
            wait()
        return read(worker, step, args)

    monkeypatch.setattr("hagent_app.json_text.loads_counted", slow)
    monkeypatch.setattr(JsonWorker, "_run", slow_worker)
    raw = prompt("x" * 100_000)
    calls = [
        asyncio.create_task(env.call("POST", path, raw, agent))
        for agent in (AGENT, OTHER)
        for path in (CHAT, "/requests")
    ]
    try:
        await wait_until(lambda: running[0] == 1 and env.total.held >= 4 * len(raw))
        # A small text does not wait for the parse of another agent.
        for path in (HA_CALL, CHAT):
            small = prompt("x")
            assert (await env.call("POST", path, small, OTHER))[0] == 200
    finally:
        go.set()
    assert [(await call)[0] for call in calls] == [200, 201, 200, 201]
    assert running == [0, 1]
    await wait_until(lambda: env.total.held == 0)


async def test_a_disconnect_gives_each_held_byte_back(env: Env) -> None:
    """N4 of the review: an upload, an open HA call, an open model call and a
    WebSocket command."""
    held = env.bodies, env.models
    raw = flood(1_000)

    async def upload() -> AsyncIterator[bytes]:
        yield b" " * MIB
        await asyncio.Event().wait()

    async with env.session() as session:
        for path in ("/messages", HA_CALL):
            task = asyncio.create_task(session.post(URL + path, data=upload()))
            await wait_until(lambda: env.bodies.held == env.total.held == MIB)
            task.cancel()
            await wait_until(lambda: env.bodies.held == env.total.held == 0)
    env.service.go.clear()
    env.go.clear()
    async with env.session() as session:
        tasks = [
            asyncio.create_task(session.post(URL + HA_CALL, data=raw)),
            asyncio.create_task(session.post(URL + CHAT, data=prompt("x"))),
        ]
        ws = await session.ws_connect(f"{URL}/ha/api/websocket")
        await ws.receive_json()
        await ws.send_json({"type": "auth", "access_token": "x"})
        await ws.receive_json()
        call = {"id": 1, "type": "call_service", "domain": "light", "service": "a"}
        await ws.send_json({**call, "service_data": {"a": [[]] * 1_000}})
        await wait_until(lambda: len(env.service.calls) == 2 and len(env.sent) == 1)
        assert all(bodies.held for bodies in held)
        # An open WebSocket holds the size of one message.
        assert env.total.held == 4 * MIB + sum(bodies.held for bodies in held)
        for task in tasks:
            task.cancel()
    # The session closed each connection. The work in HA ends later.
    env.service.go.set()
    env.go.set()
    await wait_until(lambda: env.total.held == 0)
    assert [bodies.held for bodies in held] == [0, 0]


# ------------------------------------------------------------- models (AC 4)


async def test_a_body_that_grows_counts_before_the_dump(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``1e15`` has 4 bytes in the body and 18 bytes for the provider."""
    raw = many_values("[" + "1e15," * 100_000 + "1]")
    env.models.limit = 4 * MIB
    env.go.clear()
    first = asyncio.create_task(env.call("POST", CHAT, raw))
    await wait_until(lambda: len(env.sent) == 1)
    assert env.models.held == len(env.sent[0].content) > 3 * len(raw)

    def no_dump(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError

    env.models.limit = 3 * MIB
    with monkeypatch.context() as patch:
        patch.setattr("hagent_app.providers.relay.ModelRelay.prepare", no_dump)
        status, body, headers = await env.call("POST", CHAT, raw)
    assert (status, _refusal(CHAT, body, headers)[0]) == (429, "rate_limited")
    # The worker dropped the parsed body of the refusal.
    with pytest.raises(JsonWorkerError, match="IndexError"):
        await env.total.worker.run(
            json_body.write,
            memoryview(bytearray(9)),
            "",
            {},
            {},
            "as_sent",
            False,
            None,
        )
    env.go.set()
    assert (await first)[0] == 200
    # A call that is alone always fits.
    env.models.limit = env.total.limit = MIB
    assert (await env.call("POST", CHAT, raw))[0] == 200
    await wait_until(lambda: env.total.held == 0)


# ---------------------------------------------------------------- MCP port
