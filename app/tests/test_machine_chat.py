"""TASK-210.5: chat and invocations of a machine agent over AG-UI.

The tests run the outer shell on the fake Incus API. The fake agent
endpoint (``helpers.fake_agui``) listens on a TCP port; the fake Incus
forwards the ``bind=host`` port device to it, as Incus forwards into a
machine.

- The agent declares its ``agui`` port through the channel. A chat
  message runs on it with ``forwardedProps.hagent``; Pydantic AI serves
  the run. The invocation ends with the path ``machine`` (AC #1).
- The surface records the input and every event of the run. The chat
  timeline and the Inspect trace show them (AC #3).
- The result is the ``hagent.result`` event, checked against the schema.
  ``RUN_ERROR``, a bad event and a missing port end the invocation.
- ``POST /ui/events`` records a run that the agent starts.
- ``/ports`` refuses the modes of TASK-210.6 and bad declarations before
  any Incus write.
"""

from __future__ import annotations

import asyncio
import json
import socket
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import aiohttp
import pytest
from hagent_app.agents import Agent
from hagent_app.agui_runs import store
from hagent_app.agui_runs.store import Runs
from hagent_app.app import AppContext
from hagent_app.chat import queries as chat_queries
from hagent_app.config import SUPERVISOR_WS_URL, Config
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.inspection import queries as inspect_queries
from hagent_app.machine import agui, endpoint
from hagent_app.machine import ui as machine_ui
from hagent_app.machine.allowlist import (
    ForbiddenConfigError,
    check_create,
    check_patch,
    paths_for,
)
from hagent_app.machine.component import MachineComponent
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.lifecycle import machine_name
from hagent_app.router import InvocationRequest, RouterComponent
from hagent_app.router import store as router_store
from hagent_app.router.models import InvocationResult
from helpers.fake_agui import FakeAgent, fake_agui, run_events, text_events
from helpers.fake_incus import FakeIncus, fake_incus, short_dir
from helpers.router import make_router
from helpers.tools import Harness, harness
from helpers.wait import wait_until

SUPERVISOR = Config(ha_url=SUPERVISOR_WS_URL, ha_token="x", data_dir=Path("/x"))  # noqa: S106


class _NoTurns:
    async def run_turn(self, *_: object, **__: object) -> Any:
        msg = "a machine agent never runs a pipeline turn"
        raise AssertionError(msg)


@dataclass
class Env:
    h: Harness
    router: RouterComponent
    machine: MachineComponent
    fake: FakeIncus
    agent: FakeAgent
    root: Path

    def sock(self, agent_id: str) -> Path:
        return self.root / "channels" / f"hagent-{agent_id}" / "hagent.sock"

    async def call(
        self, agent_id: str, method: str, path: str, body: Any = None, **kw: Any
    ) -> tuple[int, Any]:
        connector = aiohttp.UnixConnector(path=str(self.sock(agent_id)))
        async with (
            aiohttp.ClientSession(connector=connector) as session,
            session.request(
                method, f"http://127.0.0.1:3180{path}", json=body, **kw
            ) as response,
        ):
            text = await response.text()
            return response.status, json.loads(text) if text else None

    async def machine_agent(self, *, port: bool = True) -> Agent:
        agent = await self.h.agent(kind="machine")
        name = machine_name(self.machine._machines().config, agent.id)
        await wait_until(
            lambda: self.fake.instances.get(name, {}).get("status") == "Running"
        )
        if port:
            status, body = await self.call(
                agent.id,
                "PUT",
                "/ports/chat",
                {"port": self.agent.port, "mode": "agui", "path": "/agui"},
            )
            assert status == 201, body
        return agent

    async def invoke(self, request: InvocationRequest) -> InvocationResult:
        handle = await self.router.submit(request)
        return await asyncio.wait_for(handle.result(), 30)

    async def db(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        return await self.h.db.run(lambda c: c.execute(sql, args).fetchall())


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with (
        short_dir() as folder,
        fake_incus(folder) as fake,
        fake_agui() as endpoint,
        harness(tmp_path) as h,
    ):
        root = folder / "m"
        root.mkdir()
        config = Config(
            ha_url=h.ha.url,
            ha_token=h.ha.token,
            data_dir=tmp_path,
            options={"machine": {"incus_socket": fake.socket, "root_dir": str(root)}},
        )
        await asyncio.to_thread(DESCRIPTORS.check, config)
        ctx = AppContext(config, h.db, h.client, h.states, "test-installation")
        router = make_router(_NoTurns())
        router.agent_events = h.agents._events
        machine = MachineComponent(router.harnesses)
        await machine.start(ctx)
        await router.start(ctx)
        assert machine.endpoints is not None
        machine.endpoints.wait_seconds = 0.3
        try:
            yield Env(h, router, machine, fake, endpoint, root)
        finally:
            await router.stop()
            await machine.stop()
            await asyncio.to_thread(DESCRIPTORS.check, SUPERVISOR)


def _chat(agent_id: str, text: str) -> InvocationRequest:
    return InvocationRequest(
        agent_id,
        "chat",
        text=text,
        conversation_id="chat",
        caller={"chat": True},
        operator=True,
    )


async def test_a_chat_message_runs_over_agui(env: Env) -> None:
    agent = await env.machine_agent()
    # The outer shell added one bind=host proxy device into the host
    # directory of the machine.
    name = machine_name(env.machine._machines().config, agent.id)
    device = env.fake.instances[name]["devices"]["hagent-port-agui"]
    assert device == {
        "type": "proxy",
        "bind": "host",
        "listen": f"unix:{env.sock(agent.id).parent}/port-agui.sock",
        "connect": f"tcp:127.0.0.1:{env.agent.port}",
    }

    result = await env.invoke(_chat(agent.id, "hello"))
    assert (result.status, result.path, result.result) == (
        "ok",
        "machine",
        "Echo: hello",
    )

    sent = env.agent.inputs[-1]
    assert sent["threadId"] == agui.thread_id(agent.id)
    hagent = sent["forwardedProps"]["hagent"]
    assert hagent["source"] == "chat"
    assert hagent["invocation_id"] == result.invocation_id
    assert hagent["result_schema"] is None
    assert sent["messages"][0]["content"] == "hello"

    # The row holds the stand-in path and the flag; the readers give
    # ``machine``.
    rows = await env.db(
        "SELECT path, machine_path FROM invocations WHERE id = ?", result.invocation_id
    )
    assert tuple(rows[0]) == ("agent_turn", 1)
    stored = await env.h.db.run(lambda c: router_store.get(c, result.invocation_id))
    assert stored is not None
    assert stored["path"] == "machine"

    # The chat timeline shows the run with its text (AC #1, AC #3).
    page = await env.h.db.run(lambda c: chat_queries.timeline(c, agent.id, None, 10))
    entry = next(e for e in page["entries"] if e["type"] == "turn")
    assert entry["path"] == "machine"
    (run,) = entry["runs"]
    assert run["status"] == "finished"
    texts = [i["text"] for i in run["items"] if i["kind"] == "text"]
    assert texts == ["Echo: hello"]

    # The Inspect trace holds the input and every raw event (AC #3).
    trace = await env.h.db.run(
        lambda c: inspect_queries.invocation_trace(c, result.invocation_id)
    )
    assert trace is not None
    (recorded,) = trace["agui_runs"]
    assert recorded["input"] == sent
    kinds = [e["type"] for e in recorded["events"]]
    assert kinds[0] == "RUN_STARTED"
    assert kinds[-1] == "RUN_FINISHED"
    assert "TEXT_MESSAGE_CONTENT" in kinds
    assert trace["invocation"]["path"] == "machine"
    listed = await env.h.db.run(
        lambda c: inspect_queries.list_invocations(
            c, inspect_queries.InvocationFilter(agent_id=agent.id, path="machine")
        )
    )
    assert [i["id"] for i in listed] == [result.invocation_id]
    assert listed[0]["path"] == "machine"
    other = await env.h.db.run(
        lambda c: inspect_queries.list_invocations(
            c, inspect_queries.InvocationFilter(agent_id=agent.id, path="agent_turn")
        )
    )
    assert other == []


SCHEMA = {
    "type": "object",
    "properties": {"on": {"type": "boolean"}},
    "required": ["on"],
}


def _result_script(value: Any) -> Any:
    def script(body: dict[str, Any]) -> list[dict[str, Any]]:
        return run_events(
            body,
            *text_events("m1", "thinking"),
            {"type": "CUSTOM", "name": "hagent.result", "value": value},
        )

    return script


async def test_an_invocation_takes_the_result_event_and_checks_the_schema(
    env: Env,
) -> None:
    agent = await env.machine_agent()
    env.agent.script = _result_script({"on": True})
    request = InvocationRequest(
        agent.id, "invoke", text="Heat?", data={"room": "hall"}, result_schema=SCHEMA
    )
    result = await env.invoke(request)
    assert (result.status, result.path, result.result) == (
        "ok",
        "machine",
        {"on": True},
    )
    sent = env.agent.inputs[-1]
    hagent = sent["forwardedProps"]["hagent"]
    assert hagent["source"] == "invoke"
    assert hagent["result_schema"] == SCHEMA
    # Each invocation has a thread of its own, and the data goes in as one
    # data frame.
    assert sent["threadId"] == f"hagent-invocation-{result.invocation_id}"
    frame = json.loads(sent["messages"][0]["content"])
    assert frame == {"source": "invoke", "text": "Heat?", "data": {"room": "hall"}}

    env.agent.script = _result_script({"on": "yes"})
    result = await env.invoke(request)
    assert (result.status, result.error_code) == ("error", "invalid_result")
    assert result.path == "machine"


async def test_run_error_and_bad_events_end_the_invocation(env: Env) -> None:
    agent = await env.machine_agent()
    env.agent.script = lambda body: run_events(
        body,
        {"type": "RUN_ERROR", "message": "the valve tool broke", "code": "tool"},
        finish=False,
    )
    result = await env.invoke(_chat(agent.id, "go"))
    assert (result.status, result.error_code, result.error) == (
        "error",
        "tool",
        "the valve tool broke",
    )

    # A bad event ends the run with bad_request. The events before it stay
    # in the record.
    env.agent.script = lambda body: run_events(
        body, *text_events("m1", "partial"), {"type": "TEXT_MESSAGE_CONTENT"}
    )
    result = await env.invoke(_chat(agent.id, "again"))
    assert (result.status, result.error_code) == ("error", "bad_request")
    rows = await env.db(
        "SELECT e.type FROM machine_run_events e JOIN machine_runs r"
        " ON r.id = e.run_id WHERE r.invocation_id = ? ORDER BY e.seq",
        result.invocation_id,
    )
    assert [r[0] for r in rows] == [
        "RUN_STARTED",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_END",
        "RUN_ERROR",
    ]

    # A stream without an end is an error too.
    env.agent.script = lambda body: run_events(body, finish=False)
    result = await env.invoke(_chat(agent.id, "third"))
    assert (result.status, result.error_code) == ("error", "bad_request")


async def test_a_missing_port_gives_machine_busy(env: Env) -> None:
    agent = await env.machine_agent(port=False)
    result = await env.invoke(_chat(agent.id, "anyone?"))
    # The agent has no on_failure result, so the fallback is an error.
    assert result.fallback_reason == "runtime_unavailable"
    assert result.error is not None
    assert "machine_busy: the agent has no agui port" in result.error


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    finally:
        writer.close()


async def test_a_socket_without_a_listener_waits_then_gives_machine_busy(
    env: Env,
) -> None:
    # A machine that starts keeps its port row and its proxy device, so the
    # socket exists before the agent listens (B2). The app waits for the
    # agent; it does not fail at once with upstream_error.

    agent = await env.machine_agent()
    dead = str(env.root / "dead.sock")
    holder = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    holder.bind(dead)  # bound, not listening: a connect is refused
    assert env.machine.endpoints is not None
    env.machine.endpoints._socket_of = lambda *_: dead
    try:
        loop = asyncio.get_running_loop()
        start = loop.time()
        result = await env.invoke(_chat(agent.id, "anyone?"))
        assert loop.time() - start >= env.machine.endpoints.wait_seconds
        assert result.fallback_reason == "runtime_unavailable"
        assert result.error is not None
        assert "machine_busy" in result.error
        assert "upstream_error" not in result.error
        # No run starts before the agent answers.
        assert await env.db("SELECT id FROM machine_runs") == []

        # The agent starts to listen during the wait: the run goes through.
        holder.close()
        await asyncio.to_thread(Path(dead).unlink)
        env.machine.endpoints.wait_seconds = 10

        async def forward(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            up_reader, up_writer = await asyncio.open_connection(
                "127.0.0.1", env.agent.port
            )
            await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))

        async def listen_late() -> asyncio.Server:
            # First a socket that accepts and closes, as the Incus
            # forkproxy does while the agent is down.
            async def close(_: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
                w.close()

            closing = await asyncio.start_unix_server(close, dead)
            await asyncio.sleep(1.2)
            closing.close()
            await closing.wait_closed()
            await asyncio.to_thread(Path(dead).unlink, missing_ok=True)
            return await asyncio.start_unix_server(forward, dead)

        late = asyncio.create_task(listen_late())
        env.agent.script = lambda body: run_events(body, *text_events("m1", "Up."))
        result = await env.invoke(_chat(agent.id, "now?"))
        server = await late
        server.close()
        assert (result.status, result.error) == ("ok", None)
        assert len(await env.db("SELECT id FROM machine_runs")) == 1
    finally:
        holder.close()


async def test_no_headers_after_the_connect_is_not_sent_again(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The agent took the connection but sends no headers. It can have
    # taken the run, so the app does not send the run again.
    monkeypatch.setattr(endpoint, "HEADERS_SECONDS", 0.3)
    agent = await env.machine_agent()
    path = str(env.root / "mute.sock")
    seen: list[int] = []

    async def mute(reader: asyncio.StreamReader, _: asyncio.StreamWriter) -> None:
        seen.append(1)
        await reader.read()

    server = await asyncio.start_unix_server(mute, path)
    assert env.machine.endpoints is not None
    env.machine.endpoints._socket_of = lambda *_: path
    env.machine.endpoints.wait_seconds = 5
    try:
        result = await env.invoke(_chat(agent.id, "hello?"))
    finally:
        server.close()
    assert result.error is not None
    assert "machine_busy: the agui port sent no answer" in result.error
    assert seen == [1]


async def test_the_agent_records_a_run_of_its_own(env: Env) -> None:
    agent = await env.machine_agent(port=False)
    status, thread = await env.call(agent.id, "GET", "/ui/thread")
    assert status == 200
    assert thread == {"thread_id": agui.thread_id(agent.id), "open_pins": []}
    body = {"threadId": thread["thread_id"], "runId": "own-1"}
    events = run_events(body, *text_events("m1", "The boiler restarted."))
    status, answer = await env.call(agent.id, "POST", "/ui/events", events)
    assert (status, answer) == (200, {"run_id": "own-1"})
    page = await env.h.db.run(lambda c: chat_queries.timeline(c, agent.id, None, 10))
    (run,) = [e for e in page["entries"] if e["type"] == "run"]
    assert run["source"] == "agent"
    assert run["items"][0]["text"] == "The boiler restarted."

    # The same run ID again, another thread, and a bad order are refused.
    status, answer = await env.call(agent.id, "POST", "/ui/events", events)
    assert status == 400
    other = run_events({"threadId": "someone-else", "runId": "own-2"})
    status, answer = await env.call(agent.id, "POST", "/ui/events", other)
    assert (status, answer["error"]["code"]) == (400, "bad_request")
    late = [*run_events({**body, "runId": "own-3"}), *text_events("m2", "late")]
    status, answer = await env.call(agent.id, "POST", "/ui/events", late)
    assert status == 400
    rows = await env.db(
        "SELECT status FROM machine_runs WHERE id = 'own-3'",
    )
    assert rows[0][0] == "error"

    # SSE works as well as a JSON array.
    sse = "".join(
        f"data: {json.dumps(e)}\n\n"
        for e in run_events({**body, "runId": "own-4"}, *text_events("m3", "sse"))
    )
    status, answer = await env.call(
        agent.id,
        "POST",
        "/ui/events",
        data=sse.encode(),
        headers={"Content-Type": "text/event-stream"},
    )
    assert (status, answer) == (200, {"run_id": "own-4"})


async def test_agent_runs_have_a_runaway_limit(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S3: a loop of POST /ui/events stops at the limit of one hour."""
    monkeypatch.setattr(machine_ui, "AGENT_RUNS_PER_HOUR", 2)
    agent = await env.machine_agent(port=False)
    thread = agui.thread_id(agent.id)
    for n in range(2):
        events = run_events({"threadId": thread, "runId": f"r{n}"})
        status, _ = await env.call(agent.id, "POST", "/ui/events", events)
        assert status == 200
    events = run_events({"threadId": thread, "runId": "r2"})
    status, answer = await env.call(agent.id, "POST", "/ui/events", events)
    assert (status, answer["error"]["code"]) == (429, "rate_limited")
    assert await env.db("SELECT id FROM machine_runs WHERE id = 'r2'") == []
    # The bytes count too.
    monkeypatch.setattr(machine_ui, "AGENT_RUNS_PER_HOUR", 600)
    monkeypatch.setattr(machine_ui, "AGENT_RUN_BYTES_PER_HOUR", 10)
    status, answer = await env.call(agent.id, "POST", "/ui/events", events)
    assert status == 429


async def test_an_ended_run_keeps_its_folded_items(env: Env) -> None:
    """S4: the chat read takes the items of an ended run from the run row,
    not from its events."""
    agent = await env.machine_agent(port=False)
    body = {"threadId": agui.thread_id(agent.id), "runId": "kept-1"}
    events = run_events(body, *text_events("m1", "Stored once."))
    status, _ = await env.call(agent.id, "POST", "/ui/events", events)
    assert status == 200
    (row,) = await env.db("SELECT items FROM machine_runs WHERE id = 'kept-1'")
    assert json.loads(row[0])[0]["text"] == "Stored once."
    await env.h.db.run(
        lambda c: c.execute("DELETE FROM machine_run_events WHERE run_id = 'kept-1'")
    )
    page = await env.h.db.run(lambda c: chat_queries.timeline(c, agent.id, None, 10))
    (run,) = [e for e in page["entries"] if e["type"] == "run"]
    assert run["items"][0]["text"] == "Stored once."


async def test_updated_events_are_throttled_but_not_lost(env: Env) -> None:
    """S4: two quick flushes give one "updated" at once and one after the
    throttle time. The end cancels a pending one: "finished" follows."""
    agent = await env.machine_agent(port=False)
    sent: list[str] = []
    runs = Runs(env.h.db, lambda _, action: sent.append(action))
    record = await runs.start(
        run_id="thr-1",
        agent_id=agent.id,
        thread="t",
        source="agent",
        invocation_id=None,
        sent=None,
    )
    await record.add({"type": "RUN_STARTED"})
    await record.flush()
    await record.add({"type": "STEP_STARTED"})
    await record.flush()
    assert sent == ["started", "updated"]
    await asyncio.sleep(store.PUBLISH_SECONDS + 0.3)
    assert sent == ["started", "updated", "updated"]
    await record.add({"type": "STEP_FINISHED"})
    await record.flush()
    await record.add({"type": "RUN_FINISHED"})
    await record.flush()
    await record.end("finished")
    await asyncio.sleep(store.PUBLISH_SECONDS + 0.3)
    assert sent == ["started", "updated", "updated", "finished"]


async def test_a_run_left_running_ends_at_the_next_start(env: Env) -> None:
    """A run of an earlier app process does not stay in 'running'."""
    agent = await env.machine_agent(port=False)
    await env.h.db.run(
        lambda c: c.execute(
            "INSERT INTO machine_runs (id, agent_id, thread_id, source, status,"
            " started_at) VALUES ('old', ?, 't', 'agent', 'running', '2026-01-01')",
            (agent.id,),
        )
    )
    assert await Runs(env.h.db).end_stale() == 1
    (row,) = await env.db("SELECT status, error FROM machine_runs WHERE id = 'old'")
    assert tuple(row) == ("error", "the app stopped during the run")


async def test_ports_refuse_later_modes_and_bad_declarations(env: Env) -> None:
    agent = await env.machine_agent(port=False)
    before = len(env.fake.writes())
    status, body = await env.call(
        agent.id, "PUT", "/ports/graph", {"port": 8080, "mode": "ui"}
    )
    assert (status, body["error"]["code"]) == (501, "not_supported")
    assert "TASK-210.6" in body["error"]["message"]
    for bad in (
        {"port": 3180, "mode": "agui"},
        {"port": 80, "mode": "agui"},
        {"port": 8080, "mode": "agui", "path": "no-slash"},
        {"port": 8080, "mode": "agui", "extra": 1},
        {"port": True, "mode": "mcp"},
    ):
        status, body = await env.call(agent.id, "PUT", "/ports/x", bad)
        assert (status, body["error"]["code"]) == (400, "bad_request"), bad
    status, _ = await env.call(
        agent.id, "PUT", "/ports/Bad_Name", {"port": 8080, "mode": "agui"}
    )
    assert status == 400
    # No refused declaration reached Incus.
    assert len(env.fake.writes()) == before

    status, _ = await env.call(
        agent.id, "PUT", "/ports/one", {"port": 8080, "mode": "agui"}
    )
    assert status == 201
    status, _ = await env.call(
        agent.id, "PUT", "/ports/one", {"port": 8081, "mode": "agui"}
    )
    assert status == 200
    status, body = await env.call(
        agent.id, "PUT", "/ports/two", {"port": 8082, "mode": "agui"}
    )
    assert (status, body["error"]["code"]) == (400, "bad_request")
    status, body = await env.call(agent.id, "GET", "/ports")
    assert [(p["name"], p["port"], p["state"]) for p in body["ports"]] == [
        ("one", 8081, "active")
    ]
    status, _ = await env.call(agent.id, "DELETE", "/ports/one")
    assert status == 204
    status, _ = await env.call(agent.id, "DELETE", "/ports/one")
    assert status == 404
    # Another agent never sees the ports of this one.
    other = await env.machine_agent(port=False)
    status, body = await env.call(other.id, "GET", "/ports")
    assert body == {"ports": []}


def test_the_allowlist_takes_only_the_port_devices_of_the_shell() -> None:
    config = MachineConfig()
    paths = paths_for(config, "hagent-abc")
    good = {
        "type": "proxy",
        "bind": "host",
        "listen": f"unix:{paths.channel_dir}/port-agui.sock",
        "connect": "tcp:127.0.0.1:8080",
    }
    check_patch({"devices": {"hagent-port-agui": good}}, paths, config)
    for name, device in (
        ("hagent-port-agui", {**good, "listen": "unix:/var/run/docker.sock"}),
        ("hagent-port-agui", {**good, "listen": "tcp:0.0.0.0:8080"}),
        ("hagent-port-agui", {**good, "connect": "tcp:10.0.0.1:8080"}),
        ("hagent-port-agui", {**good, "connect": "tcp:127.0.0.1:3180"}),
        ("hagent-port-agui", {**good, "bind": "instance"}),
        ("hagent-port-agui", {**good, "nat": "true"}),
        ("hagent-port-mcp", good),
        ("hagent-port-ui", good),
    ):
        with pytest.raises(ForbiddenConfigError):
            check_patch({"devices": {name: device}}, paths, config)
    # A create never takes a port device.
    body = {
        "name": paths.machine,
        "type": "container",
        "source": {"type": "image", "alias": paths.image},
        "profiles": [],
        "config": {},
        "devices": {"hagent-port-agui": good},
    }
    with pytest.raises(ForbiddenConfigError):
        check_create(cast("Any", body), paths, config)
