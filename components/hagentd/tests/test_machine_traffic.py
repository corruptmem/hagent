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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.http.server import _error_middleware
from hagent_app.machine import traffic, traffic_text
from hagent_app.machine.a2a import record_call
from hagent_app.machine.traffic import Traffic
from hagent_app.machine.traffic_api import TrafficApi
from hagent_app.machine.traffic_text import CAPTURE, MAX_STORED, Raw, read
from hagent_app.storage import Database
from helpers.wait import polls
from test_machine_a2a import _calls, _pair, _send
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_machine_peer_port import _code_pair, _ended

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


async def test_an_inbox_message_shows_once(box: Box) -> None:
    sender, receiver = await _pair(box.env, port=None)
    body = _send("Hello")
    body["message"]["parts"].append({"url": "http://x/y", "filename": "y.png"})
    await box.env.call(sender.id, "POST", f"/a2a/{receiver.id}/message:send", body)
    await box.env.read(receiver.id, wait=25)
    (item,) = (await box.thread(sender, receiver))["items"]
    assert (item["delivery"], item["state"]) == ("inbox", "ok")
    assert item["request"]["parts"][0] == {"text": "Hello"}
    # The receiver got no other part, but the operator sees that there was one.
    assert item["request"]["parts"][1]["name"] == "y.png"
    assert item["answer"] is None


async def test_a_peer_message_on_the_port_shows_once(box: Box, port: Port) -> None:
    sender, receiver, service = await _code_pair(box.env, port=port.port)
    sent = await service.send(sender, receiver.id, "Is it cold?", None)
    await _ended(box.env, sent["invocation_id"])
    (item,) = (await box.thread(receiver, sender))["items"]
    assert (item["direction"], item["delivery"]) == ("in", "port")
    assert _texts(item["request"]) == ["Is it cold?"]
    assert _texts(item["answer"]) == ["It is 18 degrees"]


async def test_a_port_that_opens_while_a_message_waits_gives_one_message(
    box: Box, port: Port
) -> None:
    """The channel makes a peer message, and the harness then finds a port."""
    env = box.env
    sender, receiver = await _pair(env, port=None)
    a2a = env.machine.a2a
    assert a2a is not None
    real, calls = a2a.a2a_port, 0

    async def a2a_port(agent: Agent) -> Any:
        nonlocal calls
        calls += 1
        if calls == 1:
            return None
        # The last look of the channel, after the body of the request.
        if calls == 2:
            await env.call(
                receiver.id, "PUT", "/ports/calls", {"port": port.port, "mode": "a2a"}
            )
            return None
        return await real(agent)

    a2a.a2a_port = a2a_port  # type: ignore[method-assign]
    _, found = await env.call(
        sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send("Once")
    )
    await _ended(env, found["task"]["id"])
    (item,) = (await box.thread(sender, receiver))["items"]
    assert item["delivery"] == "port"
    assert _texts(item["request"]) == ["Once"]
    assert _texts(item["answer"]) == ["It is 18 degrees"]


# --------------------------------------------------------- streams and faults


async def test_a_stream_shows_each_text_once(box: Box, port: Port) -> None:
    async def stream(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        first = {"artifactId": "a1", "parts": [{"text": "It is "}]}
        second = {"artifactId": "a1", "parts": [{"text": "18 degrees"}]}
        for event in (
            {"statusUpdate": {"taskId": "t1", "status": {"state": "WORKING"}}},
            {"artifactUpdate": {"taskId": "t1", "artifact": first}},
            {"artifactUpdate": {"taskId": "t1", "artifact": second, "append": True}},
            {"task": _task("It is 18 degrees")},
        ):
            await response.write(f"data: {json.dumps(event)}\r\n\r\n".encode())
        await response.write_eof()
        return response

    port.answers["/message:stream"] = stream
    sender, receiver = await _pair(box.env, port=port.port)
    status, text = await box.env.call(
        sender.id, "POST", f"/a2a/{receiver.id}/message:stream", _send()
    )
    assert (status, text.count("data: ")) == (200, 4)
    (item,) = (await box.thread(sender, receiver))["items"]
    assert _texts(item["answer"]) == ["It is 18 degrees"]
    assert item["answer"]["ended_early"] is False
    assert (await box.raw(sender, receiver, item["answer"]))["body"] == text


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


async def test_a_call_that_fails_shows_its_request_and_code(
    box: Box, closed_port: int
) -> None:
    sender, receiver = await _pair(box.env, port=closed_port)
    assert box.env.machine.a2a is not None
    box.env.machine.a2a.port_seconds = 0.3
    status, _ = await box.env.call(
        sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send("Anyone?")
    )
    assert status == 503
    (item,) = (await box.thread(sender, receiver))["items"]
    assert (item["state"], item["code"]) == ("failed", "machine_busy")
    assert _texts(item["request"]) == ["Anyone?"]
    assert item["answer"] is None


async def test_a_message_of_2_mib_shows_its_text(box: Box, port: Port) -> None:
    sender, receiver = await _pair(box.env, port=port.port)
    body = _send("Before")
    size = 2 * 1024 * 1024
    body["message"]["parts"] += [
        {"raw": "A" * size, "filename": "big.bin"},
        {"text": "After"},
    ]
    status, _ = await box.env.call(
        sender.id, "POST", f"/a2a/{receiver.id}/message:send", body
    )
    assert status == 200
    (item,) = (await box.thread(sender, receiver))["items"]
    assert _texts(item["request"]) == ["Before", "After"]
    assert item["request"]["cut"]
    assert item["request"]["size"] > size


async def test_an_answer_that_is_no_message_says_so(box: Box, port: Port) -> None:
    async def huge(_: web.Request) -> web.StreamResponse:
        return web.json_response({"task": _task("x" * (CAPTURE + 1))})

    async def plain(_: web.Request) -> web.StreamResponse:
        return web.Response(text="the server is full", status=503)

    sender, receiver = await _pair(box.env, port=port.port)
    for answer in (huge, plain):
        port.answers["/message:send"] = answer
        await box.env.call(
            sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send()
        )
    items = (await box.thread(sender, receiver))["items"]
    assert [i["answer"]["parsed"] for i in items] == [False, False]
    assert all(i["answer"]["raw"] and i["request"]["parsed"] for i in items)
    raw = await box.raw(sender, receiver, items[0]["answer"])
    assert raw["body"] == "the server is full"


async def test_an_error_of_the_port_shows_its_text(box: Box, port: Port) -> None:
    async def fail(_: web.Request) -> web.StreamResponse:
        return web.json_response({"error": {"message": "no such skill"}}, status=400)

    port.answers["/message:send"] = fail
    sender, receiver = await _pair(box.env, port=port.port)
    await box.env.call(sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send())
    (item,) = (await box.thread(sender, receiver))["items"]
    assert (item["state"], item["status"]) == ("failed", 400)
    assert item["answer"]["error"] == "no such skill"


async def test_a_call_that_the_app_left_open_ends_at_the_next_start(
    env: Env,
) -> None:
    await env.h.db.run(
        lambda c: record_call(
            c,
            agent_id="r",
            sender_id="s",
            kind="a2a",
            method="POST",
            path="/message:send",
            status=0,
            counted=True,
        )
    )
    await Traffic(env.h.db).start()
    (row,) = await env.db("SELECT status, code, counted FROM machine_port_calls")
    assert tuple(row) == (502, "app_restart", 1)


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


@pytest.mark.parametrize("with_port", [True, False])
async def test_a_fault_of_the_call_row_does_not_fail_the_message(
    box: Box, port: Port, monkeypatch: pytest.MonkeyPatch, with_port: bool
) -> None:
    """The end of a call and the row of a peer message are records only. The
    counted row is not: it holds the hourly limit."""

    def fail(*_: Any, **__: Any) -> None:
        raise sqlite3.OperationalError

    sender, receiver = await _pair(box.env, port=port.port if with_port else None)
    name = "set_status" if with_port else "record_call"
    monkeypatch.setattr(f"hagent_app.machine.a2a.{name}", fail)
    status, found = await box.env.call(
        sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send()
    )
    assert status == 200, found


async def test_a_slow_record_does_not_delay_a_chunk(
    box: Box, port: Port, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The record of the request blocks for the whole stream."""
    release = asyncio.Event()

    async def blocked(*_: Any) -> None:
        await release.wait()

    monkeypatch.setattr(Traffic, "_write", blocked)
    got = asyncio.Event()

    async def stream(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse()
        await response.prepare(request)
        await response.write(b"one")
        # The second chunk goes only when the sender has the first one.
        await asyncio.wait_for(got.wait(), 10)
        await response.write(b"two")
        return response

    port.answers["/message:stream"] = stream
    sender, receiver = await _pair(box.env, port=port.port)
    connector = aiohttp.UnixConnector(path=str(box.env.sock(sender.id)))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.post(
            f"http://127.0.0.1:3180/a2a/{receiver.id}/message:stream", json=_send()
        ) as response,
    ):
        assert await response.content.readany() == b"one"
        got.set()
        assert await response.content.read() == b"two"
        # The whole answer passed, and the first record still waits.
        assert not release.is_set()
    release.set()


async def test_what_waits_has_a_bound(env: Env, monkeypatch: Any) -> None:
    monkeypatch.setattr(traffic, "MAX_WAITING", traffic.ITEM_BYTES + 10)
    found = Traffic(env.h.db)
    for n in range(3):
        found.put(f"call:{n}", "request", "r", "s", Raw(b"123456", 6))
    await found.close()
    rows = await env.db("SELECT ref FROM machine_call_bodies")
    assert [r[0] for r in rows] == ["call:0"]
    assert found._waiting == 0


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


def test_a_tap_keeps_a_bounded_part() -> None:
    tap = traffic.Tap()
    assert tap.raw() is None
    tap.start(200, {})
    for _ in range(3):
        tap.add(b"x" * CAPTURE)
    tap.end()
    raw = tap.raw()
    assert raw is not None
    assert (len(raw.data), raw.size, raw.cut) == (CAPTURE, 3 * CAPTURE, True)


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


@pytest.mark.parametrize(
    "raw",
    [
        Raw(b"\xff\xfe\x00", 3, "image/png"),
        Raw(b"xxxx", 4, encoding="br"),
        Raw(b"xxxx", 4, encoding="gzip"),
    ],
)
def test_a_body_that_is_no_text_has_no_text(raw: Raw) -> None:
    found = read(raw, [])
    assert (found.body, found.summary) == (None, None)


def test_a_packed_body_has_a_bound() -> None:
    data = gzip.compress(b"x" * (3 * CAPTURE))
    found = read(Raw(data, len(data), encoding="gzip"), [])
    assert found.cut
    assert found.body is not None
    assert len(found.body) == MAX_STORED


def test_a_deep_body_gives_no_fault() -> None:
    data = b'{"message":' + b"[" * 200_000
    assert read(Raw(data, len(data)), [SECRET]).summary is None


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


async def test_reads_are_counted_and_do_not_fill_the_thread(
    box: Box, port: Port
) -> None:
    sender, receiver = await _pair(box.env, port=port.port)
    url = f"/a2a/{receiver.id}"
    await box.env.call(sender.id, "POST", f"{url}/message:send", _send())
    for _ in range(5):
        await box.env.call(sender.id, "GET", f"{url}/tasks/t1")
    await box.env.call(sender.id, "GET", f"{url}/.well-known/agent-card.json")
    found = await box.thread(sender, receiver)
    (item,) = found["items"]
    # The last read of its task shows with the message.
    assert (item["read"]["count"], item["read"]["path"]) == (5, "/tasks/t1")
    assert _texts(item["read"]["answer"]) == ["The last answer"]
    assert {r["path"]: r["count"] for r in found["reads"]} == {
        "/tasks/t1": 5,
        "/.well-known/agent-card.json": 1,
    }


async def test_a_pair_keeps_a_bounded_number_of_read_paths(
    env: Env, monkeypatch: Any
) -> None:
    monkeypatch.setattr(traffic, "MAX_READS", 3)
    found = Traffic(env.h.db)
    found.read_pause = 0
    for n in range(6):
        raw = _json({"id": str(n)})
        found.read("r", "s", "GET", f"/tasks/{n}", raw=raw, status=200, code=None)
    await found.close()
    rows = await env.db("SELECT path FROM machine_call_reads ORDER BY path")
    assert [r[0] for r in rows] == ["/tasks/3", "/tasks/4", "/tasks/5"]
    assert (await env.db("SELECT COUNT(*) FROM machine_call_bodies"))[0][0] == 3


# ---------------------------------------------------------------- the routes


def _old_call(conn: sqlite3.Connection, receiver: str, sender: str, **kw: Any) -> None:
    record_call(
        conn,
        agent_id=receiver,
        sender_id=sender,
        kind="a2a",
        method="POST",
        path="/message:send",
        status=200,
        **kw,
    )


async def test_an_old_call_shows_its_metadata_only(box: Box) -> None:
    sender, receiver = await _pair(box.env, port=None)

    def seed(conn: sqlite3.Connection) -> None:
        _old_call(conn, receiver.id, sender.id, counted=True)
        # The row of a peer message: its invocation is the message.
        _old_call(conn, receiver.id, sender.id)

    await box.env.h.db.run(seed)
    (item,) = (await box.thread(sender, receiver))["items"]
    assert (item["state"], item["status"]) == ("ok", 200)
    assert (item["request"], item["answer"], item["read"]) == (None, None, None)


async def test_the_pages_give_each_message_once(box: Box, port: Port) -> None:
    sender, receiver = await _pair(box.env, port=None)
    now = datetime.now(UTC)

    def seed(conn: sqlite3.Connection) -> None:
        for _ in range(7):
            _old_call(conn, receiver.id, sender.id, counted=True)
            _old_call(conn, sender.id, receiver.id, counted=True)
        # Two messages of one time each.
        conn.execute(
            "UPDATE machine_port_calls SET at = strftime('%Y-%m-%dT%H:%M:', ?)"
            " || printf('%02d', (id + 1) / 2)",
            (now.isoformat(),),
        )

    await box.env.h.db.run(seed)
    await box.env.call(sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send())
    seen: list[str] = []
    query = "?limit=4"
    while True:
        page = await box.thread(sender, receiver, query)
        seen += [i["ref"] for i in page["items"]]
        if page["next_cursor"] is None:
            break
        cursor = page["next_cursor"].replace("+", "%2B")
        query = f"?limit=4&before={cursor}"
    assert len(seen) == len(set(seen)) == 15


async def test_the_list_and_the_window(box: Box) -> None:
    sender, receiver = await _pair(box.env, port=None)
    gone = await box.env.machine_agent(name="Gone")
    old = (datetime.now(UTC) - timedelta(days=31)).isoformat()

    def seed(conn: sqlite3.Connection) -> None:
        _old_call(conn, receiver.id, sender.id, counted=True)
        conn.execute("UPDATE machine_port_calls SET at = ?", (old,))
        _old_call(conn, receiver.id, gone.id, counted=True)
        _old_call(conn, gone.id, receiver.id, counted=True)

    await box.env.h.db.run(seed)
    await box.env.h.agents.delete(gone.id)
    found = await box.get(f"/api/agents/{receiver.id}/machine/traffic")
    (entry,) = found["items"]
    assert (entry["name"], entry["deleted"], entry["count"]) == ("Gone", True, 2)
    assert (await box.thread(receiver, sender))["items"] == []


async def test_a_raw_body_belongs_to_its_pair(box: Box, port: Port) -> None:
    sender, receiver = await _pair(box.env, port=port.port)
    other = await box.env.machine_agent(name="Other")
    await box.env.call(sender.id, "POST", f"/a2a/{receiver.id}/message:send", _send())
    (item,) = (await box.thread(sender, receiver))["items"]
    body = item["request"]["id"]
    for agent, peer in ((other, receiver), (sender, other)):
        path = f"/api/agents/{agent.id}/machine/traffic/{peer.id}/bodies/{body}"
        await box.get(path, 404)


async def test_the_channel_has_no_traffic_route(env: Env) -> None:
    sender, receiver = await _pair(env, port=None)
    for path in (
        f"/api/agents/{sender.id}/machine/traffic",
        f"/traffic/{receiver.id}",
        "/machine/traffic",
    ):
        status, _ = await env.call(sender.id, "GET", path)
        assert status == 404


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "limit=x", "before=1"])
async def test_a_bad_query_is_refused(box: Box, query: str) -> None:
    sender, receiver = await _pair(box.env, port=None)
    path = f"/api/agents/{sender.id}/machine/traffic/{receiver.id}?{query}"
    assert (await box.get(path, 400))["error"]["code"] == "invalid_query"


async def test_the_peer_queries_use_their_indexes(tmp_path: Path) -> None:
    db = await Database.open(tmp_path / "db.sqlite")
    try:
        sender = traffic._SENDER
        for where, index in (
            ("agent_id = ?", "invocations_peer_in"),
            (f"{sender} = ?", "invocations_peer_out"),
        ):
            sql = (
                f"EXPLAIN QUERY PLAN SELECT id FROM invocations WHERE {where}"  # noqa: S608
                f" AND created_at >= ? AND {traffic._PEER}"
            )
            plan = await db.run(lambda c, q=sql: c.execute(q, ("a", "b")).fetchall())  # type: ignore[misc]
            assert any(index in row["detail"] for row in plan), [
                r["detail"] for r in plan
            ]
    finally:
        await db.close()
