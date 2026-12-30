"""Exercise the wire limits through the machine socket with local peers."""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import aiohttp
import pytest
from hagent_app.machine import bodies, files, otlp
from hagent_app.machine.channel_index import TEXTS
from hagent_app.outputs.images import MAX_IMAGE_BYTES
from hagent_app.router import InvocationRequest
from helpers.cpu import Cpu, measure
from test_machine_a2a import Port, _pair, _send
from test_machine_a2a import a2a_port as a2a_port  # noqa: PLC0414
from test_machine_apis import Machine, _open
from test_machine_apis import machine as machine  # noqa: PLC0414
from test_machine_chat import Env, chat_env
from test_machine_decisions import BODY
from test_machine_ha import _auth
from test_machine_models import KEYS, URL, _json
from test_machine_models import Env as ModelEnv
from test_machine_models import make_env as make_env  # noqa: PLC0414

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

# JSON whitespace fills the last bytes without changing the command.
COMMANDS: dict[str, Any] = {
    "PUT /self/repos/<name>": {"path": "/root/project"},
    "POST /shutdown/ready": {},
    "POST /proposals/<id>/decline": {"note": "Done"},
    "POST /ha/api/services/<domain>/<service>": {"entity_id": "light.kitchen"},
    "PUT /notes/<target>": {"text": "Read", "seen": ""},
    "PUT /outputs/<key>": {"platform": "sensor", "name": "Test"},
    "POST /outputs/<key>/value": {"value": "on"},
    "POST /outputs/values": {"values": {"test": "on"}},
    "PUT /outputs/devices/<key>": {"name": "Test"},
    "PUT /inputs/<key>": {"platform": "switch", "name": "Test"},
    "POST /inputs/<key>/value": {"value": True},
    "POST /inputs/<key>/items": {"summary": "test"},
    "PATCH /inputs/<key>/items/<uid>": {"summary": "change"},
    "PUT /ports/<name>": {"port": 8000, "mode": "api"},
    "POST /a2a/<agent>/<tail>": _send(),
    "POST /rooms": {"name": "Test", "agents": []},
    "POST /rooms/<id>/members": {"agent_id": "a" * 32},
    "POST /rooms/<id>/messages": {"text": "Hello"},
    "PUT /rooms/<id>/messages/<n>/reactions": {"emoji": "👍"},
    "PUT /rooms/hearing": {"hears": True},
    "POST /messages": {"text": "Hello"},
    "PATCH /messages/<id>": {"append": "Hello"},
    "POST /messages/<id>/pin": {"title": "Test"},
    "PUT /messages/options": {"options": []},
    "POST /inbox/items": {"name": "test", "text": "Test"},
    "POST /inbox/ack": {"ids": ["inbox-1"]},
    "POST /inbox/<id>/lease": {"seconds": 60},
    "POST /inbox/<id>/result": None,
    "POST /requests": {"kind": "radio", "reason": "Read devices"},
    "POST /automations": {"config": {"alias": "Test"}, "reason": "test"},
    "PUT /automations/<entity_id>": {
        "config": {"alias": "Test"},
        "reason": "test",
        "base": "a" * 64,
    },
    "POST /automations/<entity_id>/run": {"action": "trigger"},
    "POST /versions": {"label": "Test"},
    "PUT /backup": {"exclude": []},
}
MODELS = {
    "GET /llm/openai/v1/models": None,
    "POST /llm/openai/v1/decisions": BODY,
    "POST /llm/openai/v1/chat/completions": {
        "model": "openai/gpt-4o-mini",
        "messages": [{"role": "user", "content": "test"}],
    },
    "POST /llm/openai/v1/responses": {"model": "openai/gpt-4o-mini", "input": "test"},
    "POST /llm/anthropic/v1/messages": {
        "model": "claude-opus-5-5",
        "messages": [{"role": "user", "content": "test"}],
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
    assert min(s.loop for s in samples) < 0.050, samples
    assert min(s.database for s in samples) < 0.100, samples


async def _room_path(env: Env, agent: str, route: str) -> str:
    path = route.split()[1]
    status, room = await env.call(agent, "POST", "/rooms", COMMANDS["POST /rooms"])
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
        command = {"result": [1] * 97999 + ["end"]}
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
        # Protobuf field 2, wire type 2, length 32 MiB minus its five-byte header.
        return path, b"\x12\xfb\xff\xff\x0f" + bytes(bodies.MAX_BODY_BYTES - 5)
    path = path.replace("<id>", ident).replace("<domain>/<service>", "light/turn_on")
    entity = "automation.test" if path.startswith("/automations/") else "light.kitchen"
    path = path.replace("<entity_id>", entity).replace("<target>", "light.hall")
    path = path.replace("<time>", "2026-01-01T00:00:00Z").replace("<n>", "1")
    path = re.sub("<[^>]+>", "test", path)
    if path.endswith("/image"):
        return path, b"\x89PNG\r\n\x1a\n".ljust(MAX_IMAGE_BYTES, b"\0")
    return path, None if command is None else json.dumps(command).encode().ljust(
        bodies.MAX_COMMAND_BYTES
    )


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
            data = json.dumps(COMMANDS[route]).encode().ljust(bodies.MAX_COMMAND_BYTES)
        else:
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
    async with chat_env(tmp_path, all_routes=True) as env:
        sender_id, path, data = await _request(
            env, route, a2a_port, machine, monkeypatch
        )
        connector = aiohttp.UnixConnector(path=str(env.sock(sender_id)))
        kind = otlp.PROTOBUF_TYPE if "/otel/" in path else "application/json"
        samples = []
        async with aiohttp.ClientSession(connector=connector) as session:
            for _ in range(3):
                if path.endswith("/websocket"):
                    async with session.ws_connect(URL + path) as ws:
                        await _auth(ws)
                        # aiohttp refuses a frame at or above max_msg_size.
                        frame = '{"id":1,"type":"get_states"}'.ljust(
                            bodies.MAX_COMMAND_BYTES - 1
                        )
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
                            assert response.status < 500 and response.status not in {
                                405,
                                413,
                            }, (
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


@pytest.mark.parametrize("route", sorted(MODELS))
async def test_model_cpu(
    route: str, make_env: Callable[..., Awaitable[ModelEnv]]
) -> None:
    env = await make_env(anthropic_api_key=KEYS[2], agent_daily_budget_usd=5.0)
    env.upstream.reply = lambda _: _json(200, {"usage": {"prompt_tokens": 1}})
    method, path = route.split()
    data = (
        None
        if method == "GET"
        else json.dumps(MODELS[route]).encode().ljust(bodies.MAX_BODY_BYTES)
    )
    samples = []
    for _ in range(3):
        with measure() as cpu:
            status, raw, _headers = await env.call(method, path, raw=data)
        assert status == 200, (status, raw[:200])
        samples.append(cpu)
    _check(samples)
