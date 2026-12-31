"""The record of the messages between two agents (TASK-268.1, design-machine
section 18.16).

The calls go through the real channel to a test server that stands in for the
``a2a`` port, as in ``test_machine_a2a.py``. The routes run on their own app.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.http.server import _error_middleware
from hagent_app.machine import traffic_text
from hagent_app.machine.traffic import Traffic
from hagent_app.machine.traffic_api import TrafficApi
from hagent_app.machine.traffic_text import MAX_STORED, Raw, read
from helpers.wait import polls
from test_machine_a2a import _calls, _pair, _send
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture

SECRET = 'sk-test-"quoted"-0123456789'


def _task(text: str, state: str = "TASK_STATE_COMPLETED") -> dict[str, Any]:
    return {
        "id": "t1",
        "status": {"state": state},
        "artifacts": [{"artifactId": "a1", "parts": [{"text": text}]}],
        "history": [{"messageId": "h", "parts": [{"text": "an echo"}]}],
    }


type Answer = Callable[[web.Request], Awaitable[web.StreamResponse]]


@dataclass
class Port:
    port: int
    answers: dict[str, Answer] = field(default_factory=dict)


@pytest.fixture
async def port() -> AsyncIterator[Port]:
    found = Port(0)

    async def handle(request: web.Request) -> web.StreamResponse:
        await request.read()
        if request.path in found.answers:
            return await found.answers[request.path](request)
        if request.path == "/message:send":
            return web.json_response({"task": _task("It is 18 degrees")})
        if request.path == "/tasks/t1":
            return web.json_response(_task("The last answer"))
        return web.json_response({"name": "Receiver"})

    app = web.Application(client_max_size=16 * 1024 * 1024)
    app.router.add_route("*", "/{tail:.*}", handle)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        found.port = int(runner.addresses[0][1])
        yield found
    finally:
        await runner.cleanup()


@dataclass
class Box:
    env: Env
    api: TestClient[Any, Any]
    secrets: list[str]

    @property
    def traffic(self) -> Traffic:
        assert self.env.machine.traffic is not None
        return self.env.machine.traffic

    async def recorded(self) -> None:
        """Wait until each record is in the database."""
        await _calls(self.env)
        for _ in polls():
            task = self.traffic._task
            if task is None or task.done():
                return
            await asyncio.sleep(0.02)
        pytest.fail("the record did not end")

    async def get(self, path: str, status: int = 200) -> Any:
        response = await self.api.get(path)
        body = await response.json()
        assert response.status == status, body
        return body

    async def thread(self, agent: Agent, peer: Agent, query: str = "") -> Any:
        await self.recorded()
        return await self.get(
            f"/api/agents/{agent.id}/machine/traffic/{peer.id}{query}"
        )

    async def raw(self, agent: Agent, peer: Agent, side: Any) -> Any:
        return await self.get(
            f"/api/agents/{agent.id}/machine/traffic/{peer.id}/bodies/{side['id']}"
        )


@pytest.fixture
async def box(env: Env) -> AsyncIterator[Box]:
    secrets: list[str] = [SECRET]
    app = web.Application(middlewares=[_error_middleware])
    app.add_routes(TrafficApi(env.machine.db_parts, lambda: secrets).routes())
    assert env.machine.traffic is not None
    env.machine.traffic._secrets = lambda: secrets
    env.machine.traffic.read_pause = 0.05
    api = TestClient(TestServer(app))
    await api.start_server()
    try:
        yield Box(env, api, secrets)
    finally:
        await api.close()


def _texts(side: Any) -> list[str]:
    return [p["text"] for p in side["parts"] if "text" in p]


# ------------------------------------------------------- the two deliveries


async def test_a_forwarded_message_shows_with_its_answer(box: Box, port: Port) -> None:
    sender, receiver = await _pair(box.env, port=port.port)
    body = _send("Is it cold?")
    body["message"]["parts"] += [
        {"raw": "QUJD", "filename": "plan.pdf", "mediaType": "application/pdf"},
        {"data": {"a": 1}},
    ]
    status, _ = await box.env.call(
        sender.id, "POST", f"/a2a/{receiver.id}/message:send", body
    )
    assert status == 200
    (item,) = (await box.thread(sender, receiver))["items"]
    assert (item["direction"], item["delivery"]) == ("out", "port")
    assert (item["state"], item["status"], item["code"]) == ("ok", 200, None)
    assert item["request"]["parts"] == [
        {"text": "Is it cold?"},
        {
            "kind": "file",
            "name": "plan.pdf",
            "type": "application/pdf",
            "size": 3,
        },
        {"kind": "data", "name": None, "type": None, "size": 8},
    ]
    # The history of a task repeats the messages, so it does not show.
    assert _texts(item["answer"]) == ["It is 18 degrees"]
    assert item["answer"]["state"] == "TASK_STATE_COMPLETED"
    # The other agent sees the same message from its side.
    (other,) = (await box.thread(receiver, sender))["items"]
    assert (other["direction"], other["ref"]) == ("in", item["ref"])
    raw = await box.raw(sender, receiver, item["request"])
    assert json.loads(raw["body"])["message"]["messageId"] == "m1"


# --------------------------------------------------------- streams and faults


@pytest.mark.parametrize("who", ["port", "sender"])
async def test_a_stream_that_breaks_off_is_marked(
    box: Box, port: Port, who: str
) -> None:
    gone = asyncio.Event()

    async def stream(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        event = {"message": {"messageId": "m", "parts": [{"text": "half"}]}}
        await response.write(f"data: {json.dumps(event)}\n\n".encode())
        if who == "port":
            assert request.transport is not None
            request.transport.abort()
            return response
        await gone.wait()
        for _ in range(50):
            await response.write(b": more\n\n" * 1000)
            await asyncio.sleep(0.01)
        return response

    port.answers["/message:stream"] = stream
    sender, receiver = await _pair(box.env, port=port.port)
    connector = aiohttp.UnixConnector(path=str(box.env.sock(sender.id)))
    url = f"http://127.0.0.1:3180/a2a/{receiver.id}/message:stream"
    async with aiohttp.ClientSession(connector=connector) as session:
        response = await session.post(url, json=_send())
        assert b"half" in await response.content.readany()
        if who == "port":
            with pytest.raises(aiohttp.ClientError):
                await response.read()
        response.close()
    gone.set()
    (item,) = (await box.thread(sender, receiver))["items"]
    assert item["answer"]["ended_early"] is True
    assert _texts(item["answer"]) == ["half"]


# ------------------------------------------- the record never harms the call


class _Broken:
    async def run(self, _: Any) -> Any:
        raise sqlite3.OperationalError


async def test_a_fault_of_the_record_does_not_fail_the_call(
    box: Box, port: Port
) -> None:
    sender, receiver = await _pair(box.env, port=port.port)
    box.traffic._db = _Broken()  # type: ignore[assignment]
    status, found = await box.env.call(
        sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send()
    )
    assert (status, found["task"]["id"]) == (200, "t1")
    (item,) = (await box.thread(sender, receiver))["items"]
    assert (item["state"], item["request"], item["answer"]) == ("ok", None, None)


# ------------------------------------------------------- limits and secrets


def _json(value: Any) -> Raw:
    data = json.dumps(value).encode()
    return Raw(data, len(data), "application/json")


def _summary(raw: Raw) -> Any:
    found = read(raw, [SECRET])
    assert found.summary is not None
    assert SECRET not in found.summary
    return json.loads(found.summary)


def test_a_large_body_is_cut_and_marked_and_keeps_its_text() -> None:
    parts = [{"raw": "A" * 200_000}, {"text": "the point"}]
    found = read(_json({"message": {"parts": parts}}), [])
    assert found.cut
    assert found.body is not None
    assert len(found.body) == MAX_STORED
    assert found.summary is not None
    assert json.loads(found.summary)["parts"][1] == {"text": "the point"}
    long = _summary(_json({"message": {"parts": [{"text": "x" * 70_000}]}}))
    assert long["cut"]
    assert len(long["parts"][0]["text"]) == MAX_STORED


_ESCAPED = "".join(f"\\u{ord(c):04x}" for c in SECRET)


@pytest.mark.parametrize(
    "raw",
    [
        _json({"message": {"parts": [{"text": f"key {SECRET}."}]}}),
        Raw(f"plain {SECRET}".encode(), 40),
        Raw(gzip.compress(f"plain {SECRET}".encode()), 60, encoding="gzip"),
        # Behind JSON escapes, in a field that the summary does not show.
        Raw(f'{{"message": {{"parts": []}}, "x": "{_ESCAPED}"}}'.encode(), 1),
    ],
    ids=["json", "plain", "gzip", "escapes"],
)
def test_a_known_secret_is_not_stored(raw: Raw) -> None:
    found = read(raw, [SECRET])
    for text in (found.body, found.summary):
        assert text is None or (
            "sk-test" not in text and _ESCAPED not in text and "0123456789" not in text
        )


def test_a_secret_in_two_events_is_not_stored() -> None:
    def event(text: str) -> str:
        artifact = {"artifactId": "a", "parts": [{"text": text}]}
        return json.dumps({"artifactUpdate": {"artifact": artifact, "append": True}})

    body = f"data: {event(SECRET[:12])}\n\ndata: {event(SECRET[12:])}\n\n".encode()
    raw = Raw(body, len(body), "text/event-stream")
    assert _summary(raw)["parts"] == [{"text": "[redacted]"}]
    assert read(raw, [SECRET]).body is None


@pytest.mark.parametrize("mark", ["cut", "early"])
def test_the_start_of_a_secret_at_the_end_goes(mark: str) -> None:
    data = f"text {SECRET[:15]}".encode()
    raw = Raw(data, 10**6, cut=mark == "cut", early=mark == "early")
    assert read(raw, [SECRET]).body == "text "


async def test_a_fault_of_the_redaction_stores_no_text(
    box: Box, port: Port, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: Any) -> str:
        raise ValueError("no")

    monkeypatch.setattr(traffic_text, "scrub", fail)
    sender, receiver = await _pair(box.env, port=port.port)
    await box.env.call(sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send())
    await box.recorded()
    rows = await box.env.db("SELECT size, summary, body FROM machine_call_bodies")
    assert len(rows) == 2
    assert all(r["size"] and r["summary"] is r["body"] is None for r in rows)


async def test_the_answer_of_a_route_holds_no_secret(box: Box) -> None:
    """The invocation keeps the text as the sender wrote it, and a secret can
    be newer than the record."""
    box.secrets.clear()
    sender, receiver = await _pair(box.env, port=None)
    text = f"use {SECRET}"
    await box.env.call(
        sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send(text)
    )
    (item,) = (await box.thread(sender, receiver))["items"]
    assert _texts(item["request"]) == [text]
    box.secrets.append(SECRET)
    (item,) = (await box.thread(sender, receiver))["items"]
    assert _texts(item["request"]) == ["use [redacted]"]
    await box.env.db("DELETE FROM machine_call_bodies")
    (item,) = (await box.thread(sender, receiver))["items"]
    assert _texts(item["request"]) == ["use [redacted]"]


# --------------------------------------------------------------------- reads


# ---------------------------------------------------------------- the routes


async def test_the_channel_has_no_traffic_route(env: Env) -> None:
    sender, receiver = await _pair(env, port=None)
    for path in (
        f"/api/agents/{sender.id}/machine/traffic",
        f"/traffic/{receiver.id}",
        "/machine/traffic",
    ):
        status, _ = await env.call(sender.id, "GET", path)
        assert status == 404
