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
from hagent_app import json_body, json_text
from hagent_app.machine import bodies as bodies_module
from hagent_app.machine import channel as channel_module
from hagent_app.machine import endpoint, ha_routes, sse
from hagent_app.machine.bodies import (
    BODIES,
    MODEL_BODIES,
    Bodies,
    BodyError,
    Total,
)
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.config import MAX_HELD_MIB, MIN_HELD_MIB
from hagent_app.machine.json_worker import JsonWorker, JsonWorkerError
from helpers.fake_incus import short_dir
from helpers.jump_clock import jump_clock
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
    await wait_until(lambda: env.bodies.held == env.models.held == 0)


@pytest.mark.parametrize("extra", [-1, 0, 1, 2 * MIB])
async def test_a_body_arrives_in_full_at_each_size(env: Env, extra: int) -> None:
    """Above ``GROW_BYTES``, the body goes from a ``bytearray`` into a map. No
    command is that large."""
    size = bodies_module.GROW_BYTES + extra
    text = ("ab" * (size // 2 + 1))[: size - len(prompt(""))]
    raw = prompt(text)
    assert len(raw) == size
    for body, headers in (
        (raw, {}),
        (gzip.compress(raw, 1), {"Content-Encoding": "gzip"}),
    ):
        assert (await env.call("POST", CHAT, body, **headers))[0] == 200
        sent = json.loads(env.sent.pop().content)
        assert sent["messages"][0]["content"] == text
    await wait_until(lambda: env.total.held == 0)


async def test_the_largest_command_arrives_in_full(env: Env) -> None:
    empty = b'{"entity_id": "light.a", "text": ""}'
    text = "a" * (bodies_module.MAX_COMMAND_BYTES - len(empty))
    raw = empty.replace(b'""', f'"{text}"'.encode())
    assert (await env.call("POST", HA_CALL, raw))[0] == 200
    (call,) = env.service.calls
    assert any(isinstance(x, dict) and x.get("text") == text for x in call)


async def test_a_body_that_does_not_unpack_is_a_bad_request(env: Env) -> None:
    for path in ("/messages", CHAT, HA_CALL):
        status, body, headers = await env.call(
            "POST", path, b"no gzip", **{"Content-Encoding": "gzip"}
        )
        assert (status, _refusal(path, body, headers)[0]) == (400, "bad_request")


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


async def test_large_open_model_calls_leave_the_other_paths_free(env: Env) -> None:
    raw = prompt("x" * MIB)
    # The app estimates the size for the provider: a little more than ``raw``.
    env.models.limit = env.bodies.limit = 2 * len(raw) + 1000
    env.go.clear()
    calls = [asyncio.create_task(env.call("POST", CHAT, raw)) for _ in range(2)]
    await wait_until(lambda: len(env.sent) == 2)
    assert (await env.call("POST", CHAT, raw))[0] == 429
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


async def test_the_limits_of_an_open_channel(env: Env) -> None:
    """The real limits. A hold only counts, so this needs no memory."""
    other = await env.open_other()
    for bodies, limit in ((env.models, 256 * MIB), (env.bodies, 128 * MIB)):
        with bodies.hold() as first, bodies.hold() as second:
            first.resize(limit - 1)
            second.resize(1)
            with pytest.raises(BodyError, match="of the agent"):
                second.resize(2)
            first.resize(0)
            # A request that is alone always fits.
            second.resize(limit + 1)
    with env.models.hold() as a, env.bodies.hold() as b, other.hold() as c:
        a.resize(256 * MIB)
        # Half of the total for one agent, but a small request passes.
        with pytest.raises(BodyError, match="of the agent") as info:
            b.resize(bodies_module.SMALL_BYTES + 1)
        assert info.value.code == "rate_limited"
        b.resize(bodies_module.SMALL_BYTES)
        b.resize(0)
        # Alone in its count, so only the total can refuse it.
        c.resize(128 * MIB)
        with Bodies(env.total.share("c" * 32)).hold() as d:
            d.resize(128 * MIB)
            with pytest.raises(BodyError, match="of all agents") as info:
                d.resize(128 * MIB + 1)
            assert info.value.code == "rate_limited"
            assert env.total.held == 512 * MIB
    assert env.total.held == 0
    assert ha_routes.MAX_WEBSOCKETS == 16


async def test_all_counts_of_one_agent_have_one_limit(env: Env) -> None:
    """S1: the traces, the ``mcp`` answers and the WebSockets count in the
    share too. Other agents keep their half."""
    share = env.total.share(AGENT)
    assert env.bodies.share is env.models.share is share
    assert share.limit == 256 * MIB
    with (
        env.models.hold() as model,
        env.bodies.hold() as command,
        Bodies(share).hold() as trace,
        Bodies(share).hold(reserve=True) as socket,
    ):
        model.resize(120 * MIB)
        command.resize(100 * MIB)
        trace.resize(31 * MIB)
        socket.resize(4 * MIB)
        assert share.held == 255 * MIB
        for hold in (model, command, trace):
            with pytest.raises(BodyError, match="of the agent"):
                hold.resize(hold.size + 2 * MIB)
        with (
            Bodies(share).hold(reserve=True) as second,
            pytest.raises(BodyError, match="of the agent"),
        ):
            second.resize(4 * MIB)
        with Bodies(env.total.share(OTHER)).hold() as other:
            other.resize(256 * MIB)
    assert (share.held, share.reserved, env.total.held) == (0, 0, 0)


@pytest.mark.parametrize("held_mib", [MIN_HELD_MIB, MAX_HELD_MIB])
def test_one_agent_can_send_the_largest_model_call(held_mib: int) -> None:
    """32 MiB of text and 1,000,000 values, with each WebSocket open."""
    total = Total(held_mib * MIB)
    share = total.share(AGENT)
    largest = json_text.dump_size(32 * MIB, json_text.MAX_VALUES)
    with contextlib.ExitStack() as stack:
        for _ in range(ha_routes.MAX_WEBSOCKETS):
            stack.enter_context(Bodies(share).hold(reserve=True)).resize(4 * MIB)
        call = stack.enter_context(Bodies(share, total.limit // 2).hold())
        call.resize(32 * MIB)
        call.resize(largest)
        with Bodies(share).hold() as other:
            if largest < share.limit - share.reserved:
                other.resize(MIB)
            else:  # it is not alone next to another large request
                with pytest.raises(BodyError):
                    other.resize(MIB)
    assert total.held == share.reserved == 0
    # With another agent, a call with no text that grows still passes.
    with (
        Bodies(total.share(OTHER)).hold(reserve=True) as socket,
        Bodies(share).hold() as call,
    ):
        socket.resize(4 * MIB)
        call.resize(32 * MIB + 16 * json_text.MAX_VALUES)


async def test_an_upload_that_stops_ends(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1: its bytes stayed until the agent closed the connection. A slow
    upload with new parts goes on."""
    assert bodies_module.IDLE_SECONDS == 30
    # The jump clock skips the waits. The client waits 300 s for an answer.
    monkeypatch.setattr(bodies_module, "IDLE_SECONDS", 60)

    async def stops() -> AsyncIterator[bytes]:
        yield b" " * MIB
        await asyncio.Event().wait()

    async def slow() -> AsyncIterator[bytes]:
        for part in (b'{"a"', b": ", b'"b', b'"', b"}"):
            yield part
            await asyncio.sleep(25)

    for path in ("/messages", HA_CALL, CHAT):
        with jump_clock(monkeypatch):
            async with (
                asyncio.timeout(200),
                env.session() as session,
                session.post(URL + path, data=stops()) as answer,
            ):
                assert answer.status == 400
                body = await answer.json()
                code, text = _refusal(path, body, answer.headers)
        assert code == "bad_request"
        assert "no new part of the body" in text
        await wait_until(lambda: env.total.held == 0)
    with jump_clock(monkeypatch) as waited:
        assert (await env.call("POST", "/requests", slow()))[0] == 201
        assert waited() > 60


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


async def test_the_websockets_count_with_all_agents(env: Env) -> None:
    """aiohttp holds an unfinished message of 4 MiB, and no count shows it."""
    await env.open_other()
    env.total.limit = 16 * MIB
    url = f"{URL}/ha/api/websocket"
    async with env.session() as first, env.session(OTHER) as second:
        sockets = [await first.ws_connect(url) for _ in range(2)]
        assert (env.total.held, env.bodies.held) == (8 * MIB, 0)
        # Half of the total is the limit of one agent.
        async with first.get(url) as answer:
            assert answer.status == 429
        env.total.limit = 8 * MIB
        async with second.get(url) as answer:
            assert answer.status == 429
            assert (await answer.json())["code"] == "rate_limited"
        assert (await env.call("POST", HA_CALL, b"{}", OTHER))[0] == 200
        await sockets[0].close()
        await wait_until(lambda: env.total.held == 4 * MIB)
        async with second.ws_connect(url) as ws:
            assert (await ws.receive_json())["type"] == "auth_required"
        await sockets[1].close()
    await wait_until(lambda: env.total.held == 0)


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


async def test_text_does_not_grow(env: Env) -> None:
    """DEL and an emoji were 6 and 12 bytes for the provider (TASK-210.35)."""
    for text in ("\x7f", "é", "😀"):
        content = text * (MIB // len(text.encode()))
        raw = prompt("").replace(b'""', b'"' + content.encode() + b'"')
        assert (await env.call("POST", CHAT, raw))[0] == 200
        sent = env.sent.pop().content
        assert json.loads(sent)["messages"][0]["content"] == content
        # The app adds an output limit and the standard tier.
        added = ', "service_tier": "default", "max_completion_tokens": 4096'
        assert len(sent) <= len(raw) + len(added)


async def test_a_fault_of_the_worker_fails_only_its_own_call(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = prompt("x" * MIB)
    with monkeypatch.context() as patch:
        # The output does not fit, so the worker raises.
        patch.setattr("hagent_app.json_body.max_size", lambda *_args: 10)
        status, body, _headers = await env.call("POST", CHAT, raw)
    assert (status, body["error"]["code"]) == (502, "upstream_error")
    assert env.sent == []
    await wait_until(lambda: env.total.held == 0)
    await env.open_other()
    for agent in (AGENT, OTHER):
        assert (await env.call("POST", CHAT, raw, agent))[0] == 200


async def test_16_open_model_calls_hold_no_parsed_body(env: Env) -> None:
    # Keep the parse in the worker. Start it before measuring the requests.
    raw = many_values(json.dumps([[]] * 18_000))
    assert len(raw) > bodies_module.SMALL_BYTES
    assert (await env.call("POST", CHAT, raw))[0] == 200
    await wait_until(lambda: env.models.held == 0)
    env.sent.clear()
    count = 16
    tracemalloc.start()
    try:
        parsed = json.loads(raw)
        one = tracemalloc.get_traced_memory()[0]
        del parsed
        env.go.clear()
        before = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        calls = [asyncio.create_task(env.call("POST", CHAT, raw)) for _ in range(count)]
        await wait_until(lambda: len(env.sent) == count, HANG_SECONDS)
        now, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    # The provider bytes of the open calls, and one parsed body at a time.
    held = sum(len(r.content) for r in env.sent)
    assert env.models.held == held
    assert one > 10 * len(raw)
    assert now - before < 2 * held + one
    assert peak - before < 2 * held + 4 * one < 8 * one
    env.go.set()
    assert {(await call)[0] for call in calls} == {200}
    await wait_until(lambda: env.models.held == 0)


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
        body: dict[str, Any] = {"model": "gpt-4o-mini", "messages": messages}
        body["tools"] = [tool]
        body |= {"max_completion_tokens": 100, "service_tier": "default"}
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


async def test_the_lines_of_an_sse_event_need_only_their_bytes() -> None:
    """One object for each ``data:`` line needs about 45 bytes (S3)."""
    count = 200_000
    got: list[bytes] = []

    async def lines() -> AsyncIterator[bytes]:
        for _ in range(count):
            yield b"data:" + b"ab\n"
        yield b"\n"
        for line in (b"data:\n", b"data: x\n", b"data\n", b"\n", b": no\n", b"\n"):
            yield line
        yield b"data: end"

    async def parse(raw: bytearray) -> None:
        got.append(bytes(raw))

    tracemalloc.start()
    try:
        async for _ in sse.read_sse(lines(), limit=8 * MIB, parse=parse):
            pass
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert got == [b"\n".join([b"ab"] * count), b"\nx\n", b"end"]
    assert peak < 4 * len(got[0])


async def test_the_mcp_answers_count_with_all_agents(mcp: Mcp) -> None:
    total = mcp.endpoints._total
    total.limit = MIB
    with Bodies(total.share(OTHER)).hold() as other:
        other.resize(MIB)
        mcp.answer = lambda: web.Response(body=b"[" + b" " * 100_000 + b"]")
        with pytest.raises(endpoint.EndpointError, match="of all agents"):
            await mcp.call()
    assert total.held == 0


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
