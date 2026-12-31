"""Exercise the wire limits through the machine socket with local peers."""

from __future__ import annotations

import asyncio
import json
import re
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import aiohttp
import httpx2
import pytest
from hagent_app.machine import a2a, bodies, files, otlp
from hagent_app.machine.channel_index import TEXTS
from hagent_app.outputs.images import MAX_IMAGE_BYTES
from hagent_app.router import InvocationRequest
from helpers.cpu import Cpu, best, measure
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
)
from test_machine_a2a import CARD, Port, _pair, _send
from test_machine_a2a import a2a_port as a2a_port  # noqa: PLC0414
from test_machine_apis import Machine, _open
from test_machine_apis import machine as machine  # noqa: PLC0414
from test_machine_chat import Env, chat_env
from test_machine_decisions import BODY
from test_machine_ha import _auth
from test_machine_models import KEYS, URL
from test_machine_models import Env as ModelEnv
from test_machine_models import make_env as make_env  # noqa: PLC0414
from test_machine_traces import export, span

# The bodyless paths include commands whose arguments are all in the URL.
EMPTY = {
    "GET /self",
    "GET /self/scope",
    "GET /self/repos",
    "GET /self/repos/<name>",
    "DELETE /self/repos/<name>",
    "POST /self/repos/<name>/sync",
    "GET /shutdown",
    "GET /proposals",
    "GET /proposals/<id>",
    "GET /proposals/<id>/bundle",
    "GET /ha/api/",
    "GET /ha/api/websocket",
    "GET /ha/api/config",
    "GET /ha/api/states",
    "GET /ha/api/states/<entity_id>",
    "GET /ha/api/services",
    "GET /ha/api/history/period",
    "GET /ha/api/history/period/<time>",
    "GET /ha/api/logbook",
    "GET /ha/api/logbook/<time>",
    "GET /directory/entities",
    "GET /directory/entities/<entity_id>",
    "GET /directory/devices",
    "GET /directory/devices/<device_id>",
    "GET /directory/integrations",
    "DELETE /notes/<target>",
    "GET /outputs",
    "DELETE /outputs/<key>",
    "DELETE /outputs/devices/<key>",
    "GET /inputs",
    "DELETE /inputs/<key>",
    "DELETE /inputs/<key>/items/<uid>",
    "GET /ports",
    "DELETE /ports/<name>",
    "GET /header/links",
    "DELETE /header/links/<key>",
    "GET /agents",
    "GET /agents/<id>",
    "GET /a2a/<agent>/<tail>",
    "GET /apis",
    "GET /rooms",
    "GET /rooms/<id>",
    "POST /rooms/<id>/leave",
    "GET /rooms/<id>/messages",
    "DELETE /rooms/<id>/messages/<n>/reactions",
    "GET /people",
    "GET /messages",
    "GET /messages/<id>",
    "DELETE /messages/<id>/question",
    "GET /messages/options",
    "GET /radio/scanners",
    "GET /radio/devices",
    "GET /radio/devices/<address>",
    "GET /radio/history",
    "GET /radio/present",
    "GET /pins",
    "DELETE /pins/<id>",
    "GET /files/<id>",
    "GET /inbox",
    "GET /inbox/<id>",
    "GET /inbox/<item>/files/<id>",
    "GET /requests",
    "GET /requests/<id>",
    "DELETE /requests/<id>",
    "GET /automations",
    "GET /automations/<entity_id>",
    "GET /versions",
    "GET /backup",
    "GET /radio/stream",
    "GET /radio/events",
}

# Put the bytes inside a field. Some routes limit the field itself, so
# a refusal after the channel has read the body is an expected result.
FILL = "FILL_HERE"


def _many() -> list[str]:
    return ["x" * 38] * 98_999 + [FILL]


def _full(command: Any, size: int = bodies.MAX_COMMAND_BYTES) -> bytes:
    raw = json.dumps(command, separators=(",", ":")).encode()
    assert raw.count(FILL.encode()) == 1
    assert len(raw) - len(FILL) < size
    return raw.replace(FILL.encode(), b"x" * (size - len(raw) + len(FILL)))


def _telemetry(path: str) -> bytes:
    def encode(text: str) -> bytes:
        if path.endswith("/traces"):
            return export(span(1, name=text))
        if path.endswith("/logs"):
            logs = ExportLogsServiceRequest()
            entry = logs.resource_logs.add().scope_logs.add().log_records.add()
            entry.body.string_value = text
            return logs.SerializeToString()
        metrics = ExportMetricsServiceRequest()
        group = metrics.resource_metrics.add().scope_metrics.add()
        group.metrics.add(name=text).sum.data_points.add(as_int=1)
        return metrics.SerializeToString()

    # The length fields of both messages have the same four-byte width.
    probe = "x" * (1 << 21)
    overhead = len(encode(probe)) - len(probe)
    data = encode("x" * (bodies.MAX_BODY_BYTES - overhead))
    assert len(data) == bodies.MAX_BODY_BYTES
    return data


COMMANDS: dict[str, Any] = {
    "PUT /self/repos/<name>": {"path": "/root/" + FILL},
    "POST /shutdown/ready": {"shutdown_id": FILL},
    "POST /proposals/<id>/decline": {"note": FILL},
    "POST /ha/api/services/<domain>/<service>": {"entity_id": _many()},
    "PUT /notes/<target>": {"text": FILL, "seen": ""},
    "PUT /outputs/<key>": {"platform": "sensor", "name": FILL},
    "POST /outputs/<key>/value": {"value": FILL},
    "POST /outputs/values": {"values": {"test": FILL}},
    "PUT /outputs/devices/<key>": {"name": FILL},
    "PUT /inputs/<key>": {"platform": "switch", "name": FILL},
    "POST /inputs/<key>/value": {"value": FILL},
    "POST /inputs/<key>/items": {"summary": FILL},
    "PATCH /inputs/<key>/items/<uid>": {"summary": FILL},
    "PUT /ports/<name>": {"port": 8000, "mode": FILL},
    "PUT /header/links/<key>": {"label": FILL, "url": "https://example.com"},
    "POST /a2a/<agent>/<tail>": _send(FILL),
    "POST /rooms": {"name": FILL, "agents": []},
    "POST /rooms/<id>/members": {"agent_id": FILL},
    "POST /rooms/<id>/messages": {"text": FILL},
    "PUT /rooms/<id>/messages/<n>/reactions": {"emoji": FILL},
    "PUT /rooms/hearing": {"hears": FILL},
    "POST /messages": {"text": FILL},
    "PATCH /messages/<id>": {"append": FILL},
    "POST /messages/<id>/pin": {"title": FILL},
    "PUT /messages/options": {"options": _many()},
    "POST /inbox/items": {"name": "test", "text": FILL},
    "POST /inbox/ack": {"ids": _many()},
    "POST /inbox/<id>/lease": {"seconds": FILL},
    "POST /inbox/<id>/result": None,
    "POST /requests": {"kind": "radio", "reason": FILL},
    "POST /automations": {
        "config": {"alias": "Test", "actions": _many()},
        "reason": "test",
    },
    "PUT /automations/<entity_id>": {
        "config": {"alias": "Test", "actions": _many()},
        "reason": "test",
        "base": "a" * 64,
    },
    "POST /automations/<entity_id>/run": {"action": _many()},
    "POST /versions": {"label": FILL},
    "PUT /backup": {"exclude": _many()},
}
MODELS = {
    "GET /llm/openai/v1/models": None,
    "POST /llm/openai/v1/decisions": {
        **BODY,
        "input": [{"role": "user", "content": [{"type": "input_text", "text": FILL}]}],
    },
    "POST /llm/openai/v1/chat/completions": {
        "model": "openai/gpt-4o-mini",
        "messages": [{"role": "user", "content": FILL}],
    },
    "POST /llm/openai/v1/responses": {"model": "openai/gpt-4o-mini", "input": FILL},
    "POST /llm/anthropic/v1/messages": {
        "model": "claude-opus-5-5",
        "messages": [{"role": "user", "content": FILL}],
        "max_tokens": 10,
    },
}
BINARY = {
    "POST /files",
    "PUT /outputs/<key>/image",
    "POST /otel/v1/traces",
    "POST /otel/v1/metrics",
    "POST /otel/v1/logs",
    *(
        f"{m} /apis/<agent>/<port>/<tail>"
        for m in ("GET", "POST", "PUT", "PATCH", "DELETE")
    ),
}
ROUTES = EMPTY | COMMANDS.keys() | MODELS.keys() | BINARY


def test_channel_cpu_coverage() -> None:
    # test_self_lists_each_route_with_a_text also checks TEXTS against the router.
    assert set(TEXTS) == ROUTES


def _check(samples: list[Cpu]) -> None:
    cpu = best(samples)
    assert cpu.loop / cpu.scale < 0.050, samples
    assert cpu.database / cpu.scale < 0.100, samples


async def _room_path(env: Env, agent: str, route: str) -> str:
    path = route.split()[1]
    status, room = await env.call(
        agent, "POST", "/rooms", {"name": "Test", "agents": []}
    )
    assert status == 201
    ident = room["id"]
    if path.endswith("/reactions"):
        status, _ = await env.call(
            agent, "POST", f"/rooms/{ident}/messages", {"text": "Hi"}
        )
        assert status == 201
        if route.startswith("DELETE"):
            path += "?emoji=👍"
    return path.replace("<id>", ident)


async def _prepare(env: Env, route: str, agent: str) -> tuple[str, bytes | None]:
    path = route.split()[1]
    ident = "1" * 32
    command = COMMANDS.get(route)
    if path.endswith("/result"):
        schema = {"type": "array", "items": {"type": "integer"}}
        await env.submit(
            InvocationRequest(agent, "invoke", text="Test", result_schema=schema)
        )
        (item,) = await env.read(agent, wait=25)
        ident = item["id"]
        command = {"result": [1] * 97999 + [FILL]}
    elif path.startswith("/inbox/<id>"):
        status, _ = await env.call(agent, "POST", "/inbox/items", {"name": "test"})
        assert status == 201
        (item,) = await env.read(agent, wait=25)
        ident = item["id"]
    elif path.startswith("/requests/<id>"):
        ident = "req-" + ident
    elif path.endswith("/files/<id>"):
        ident = "file-" + ident
        path = path.replace("<item>", "inbox-1")
    elif path.startswith("/rooms/<id>"):
        path = await _room_path(env, agent, route)
    elif route == "DELETE /notes/<target>":
        path += "?seen="
    elif path.startswith("/messages/<id>"):
        _, post = await env.call(
            agent,
            "POST",
            "/messages",
            {"text": "A", "draft": route.startswith("PATCH")},
        )
        ident = post["id"]
    elif path.startswith("/outputs/") and (
        path.endswith(("/image", "/value", "/values"))
    ):
        platform = "image" if path.endswith("/image") else "sensor"
        await env.call(
            agent, "PUT", "/outputs/test", {"platform": platform, "name": "Test"}
        )
    elif path.startswith("/inputs/<key>/"):
        platform = "todo" if "/items" in path else "switch"
        await env.call(
            agent, "PUT", "/inputs/test", {"platform": platform, "name": "Test"}
        )
    elif path == "/files":
        return "/files?name=test.bin", bytes(files.Limits().file_bytes)
    elif path.startswith("/otel/"):
        return path, _telemetry(path)
    path = path.replace("<id>", ident).replace("<domain>/<service>", "light/turn_on")
    entity = "automation.test" if path.startswith("/automations/") else "light.kitchen"
    path = path.replace("<entity_id>", entity).replace("<target>", "light.hall")
    path = path.replace("<time>", "2026-01-01T00:00:00Z").replace("<n>", "1")
    path = re.sub("<[^>]+>", "test", path)
    if path.endswith("/image"):
        return path, b"\x89PNG\r\n\x1a\n".ljust(MAX_IMAGE_BYTES, b"\0")
    return path, None if command is None else _full(command)


async def _request(
    env: Env,
    route: str,
    a2a_port: Port,
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[str, str, bytes | None]:
    method, template = route.split()
    data: bytes | None
    if template.startswith("/apis/"):
        sender, receiver = await _open(env, machine)
        path, data = (
            f"/apis/{receiver.id}/data/test",
            bytes(bodies.MAX_COMMAND_BYTES),
        )
    elif template.startswith("/a2a/"):
        sender, receiver = await _pair(env, port=a2a_port.port)
        path = f"/a2a/{receiver.id}/"
        if method == "POST":
            path += "message:send"
            data = _full(COMMANDS[route])
        else:
            monkeypatch.setitem(CARD, "skills", [{"name": "x"}] * 58000)
            extra = a2a.MAX_CARD - len(json.dumps(CARD).encode())
            monkeypatch.setitem(CARD, "description", "x" * (extra + 1))
            path += ".well-known/agent-card.json"
            data = None
    else:
        if template.startswith(("/ha/", "/automations")):
            env.h.ha.handlers["logbook/get_events"] = lambda _ha, _msg: []
            rights = {
                "view": True,
                "propose": True,
                "run": {"entities": ["automation.test"]},
            }
            sender = await env.machine_agent(
                tools__ha={"control": {"areas": ["kitchen"]}, "automations": rights}
            )
        else:
            sender = await env.machine_agent()
        if route == "PUT /self/repos/<name>":
            # The fake machine has no Git working tree.
            assert env.machine.repos is not None
            monkeypatch.setattr(
                env.machine.repos, "_check", AsyncMock(return_value=None)
            )
        path, data = await _prepare(env, route, sender.id)
    return sender.id, path, data


@pytest.mark.parametrize("route", sorted(ROUTES - MODELS.keys()))
async def test_channel_cpu(
    tmp_path: Path,
    route: str,
    a2a_port: Port,
    machine: Machine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    method = route.split(maxsplit=1)[0]
    rewriters: list[int] = []
    rewrite = a2a.rewrite_card

    def rewrite_card(card: Any, receiver_id: str) -> dict[str, Any]:
        rewriters.append(threading.get_ident())
        return rewrite(card, receiver_id)

    monkeypatch.setattr(a2a, "rewrite_card", rewrite_card)
    async with chat_env(tmp_path, all_routes=True) as env:
        sender_id, path, data = await _request(
            env, route, a2a_port, machine, monkeypatch
        )
        connector = aiohttp.UnixConnector(path=str(env.sock(sender_id)))
        kind = otlp.PROTOBUF_TYPE if "/otel/" in path else "application/json"
        samples = []
        async with aiohttp.ClientSession(connector=connector) as session:
            for _ in range(3):
                if path.endswith(a2a.CARD_PATH):
                    assert env.machine.a2a is not None
                    env.machine.a2a._cards.clear()
                if path.endswith("/websocket"):
                    async with session.ws_connect(URL + path) as ws:
                        await _auth(ws)
                        # aiohttp refuses a frame at or above max_msg_size.
                        frame = _full(
                            {"id": 1, "type": "get_states", "test": FILL},
                            bodies.MAX_COMMAND_BYTES - 1,
                        ).decode()
                        with measure() as cpu:
                            await ws.send_str(frame)
                            assert (await ws.receive_json())["id"] == 1
                else:
                    with measure() as cpu:
                        async with session.request(
                            method,
                            URL + path,
                            data=data,
                            headers={"Content-Type": kind},
                        ) as response:
                            raw = await response.read()
                            if path.endswith(a2a.CARD_PATH) or "/otel/" in path:
                                assert response.status == 200, raw[:200]
                            # Application fields can have tighter limits than the wire.
                            if response.status == 413:
                                assert (
                                    b"64000 characters" in raw
                                    or b"too many service values" in raw
                                ), (route, raw[:150])
                            assert response.status < 500 and response.status != 405, (
                                route,
                                response.status,
                                raw[:200],
                            )
                            if response.status == 404:
                                assert b"not_supported" not in raw, (route, raw[:200])
                            if path.endswith("/result"):
                                assert response.status == 400 and b"bad_request" in raw
                samples.append(cpu)
        _check(samples)
        if path.endswith(a2a.CARD_PATH):
            # A card at its limit takes about 50 ms, too near to the limit of the loop.
            # So check the thread too: each read rewrites it away from the loop.
            assert len(rewriters) == 3
            assert threading.get_ident() not in rewriters


class _Peer(httpx2.AsyncByteStream):
    """Transfer data like a socket. A mock that joins all parts in one
    turn would charge the channel for the work of the test client."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    async def __aiter__(self) -> AsyncIterator[bytes]:
        size = 64 * 1024
        for start in range(0, len(self.data), size):
            yield self.data[start : start + size]
            await asyncio.sleep(0)


@pytest.mark.parametrize("route", sorted(MODELS))
async def test_model_cpu(
    route: str,
    make_env: Callable[..., Awaitable[ModelEnv]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answer = _full(
        {"usage": {"prompt_tokens": 1}, "text": FILL}, bodies.MAX_ANSWER_BYTES
    )

    async def handle(
        _transport: httpx2.MockTransport, request: httpx2.Request
    ) -> httpx2.Response:
        assert isinstance(request.stream, httpx2.AsyncByteStream)
        async for _ in request.stream:
            await asyncio.sleep(0)
        return httpx2.Response(200, stream=_Peer(answer))

    monkeypatch.setattr(httpx2.MockTransport, "handle_async_request", handle)
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=5.0)
    method, path = route.split()
    data = None if method == "GET" else _full(MODELS[route], bodies.MAX_BODY_BYTES)
    samples = []
    connector = aiohttp.UnixConnector(path=str(env.sock))
    async with aiohttp.ClientSession(connector=connector) as session:
        for _ in range(3):
            with measure() as cpu:
                async with session.request(
                    method,
                    URL + path,
                    data=_Peer(data) if data else None,
                    headers={"Authorization": "Bearer hagent"},
                ) as response:
                    assert response.status == 200, await response.content.read(200)
                    size = 0
                    async for part in response.content.iter_chunked(64 * 1024):
                        size += len(part)
                    if data is None:
                        # GET lists local models without a provider call.
                        assert size > 0
                    else:
                        assert size == len(answer)
            samples.append(cpu)
    _check(samples)
