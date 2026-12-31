"""TASK-210.16: the messages, the pins and the inbox of a machine agent.

The tests run the outer shell on the fake Incus API. The test plays the
agent: it calls the channel routes over the UNIX socket of the agent, as
the agent in the machine does.

- An operator message, a trigger and an invocation become inbox items.
  The agent reads them with a lease and acks them. The invocation ends
  when the item ends (section 7.1).
- The agent posts messages, drafts, steps and questions. A question is a
  pin; the operator answer is an ``answer`` item (section 5.7.4).
- Notices: ``critical`` needs ``machine.notify_critical`` (decision D4).
- Scope: an agent never sees the messages, items, pins or files of
  another agent, and a refused call sends no notice.
- The AG-UI path is gone: the ``agui`` port mode and ``/ui/*`` refuse.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import threading
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, cast

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.agents.retention import prune_machine_batch
from hagent_app.app import AppContext
from hagent_app.chat import ChatComponent
from hagent_app.common.people import Person
from hagent_app.config import Config
from hagent_app.harness.descriptor import DESCRIPTORS
from hagent_app.http.errors import ApiError
from hagent_app.http.events import ChangeEvents
from hagent_app.http.server import HttpServer
from hagent_app.inputs.component import InputsComponent
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine import messages
from hagent_app.machine.allowlist import (
    ForbiddenConfigError,
    check_create,
    check_patch,
    paths_for,
)
from hagent_app.machine.chat_api import MachineChatApi, chat_entries
from hagent_app.machine.component import MachineComponent
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.files import FileError, Files
from hagent_app.machine.harness import item_result_problem
from hagent_app.machine.lifecycle import machine_name
from hagent_app.maintenance.service import Maintenance
from hagent_app.outputs import OutputsComponent
from hagent_app.pins import store as pin_store
from hagent_app.pins.component import MAX_NOTICES, PinsComponent
from hagent_app.pins.notify import CRITICAL_DATA, NoticeSender, PinNotice, PinTargets
from hagent_app.pins.phones import Delivery, PhoneMessage
from hagent_app.rooms.component import RoomsComponent
from hagent_app.router import InvocationRequest, RouterComponent
from hagent_app.router.models import InvocationResult
from hagent_app.storage import message_limits
from hagent_app.tools.component import ToolsComponent
from helpers.config_files import FakeConfigFiles
from helpers.fake_incus import FakeIncus, fake_incus, reserve_origin_ports, short_dir
from helpers.images import TEST_IMAGE
from helpers.no_machines import NO_MACHINES
from helpers.other_kind import other_kind
from helpers.router import make_router
from helpers.sqlite_steps import count_steps
from helpers.tools import Harness, harness
from helpers.wait import WAIT_SECONDS, polls, wait_until

SCHEMA = {
    "type": "object",
    "properties": {"on": {"type": "boolean"}},
    "required": ["on"],
}


@dataclass
class FakeNotifier:
    notices: list[PinNotice] = field(default_factory=list)

    async def pin_added(self, notice: PinNotice) -> None:
        self.notices.append(notice)


@dataclass
class Clock:
    """The time of the inbox and the messages: the tests move it."""

    shift: timedelta = timedelta()

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.shift


@dataclass
class Env:
    h: Harness
    router: RouterComponent
    machine: MachineComponent
    chat: ChatComponent
    pins: PinsComponent
    notifier: FakeNotifier
    fake: FakeIncus
    root: Path
    api: TestClient[Any, Any]
    clock: Clock
    ctx: AppContext
    rooms: RoomsComponent
    inputs: InputsComponent
    # The tests run its loop by hand (``step``).
    maintenance: Maintenance

    def sock(self, agent_id: str) -> Path:
        return self.root / "channels" / f"hagent-{agent_id}" / "hagent.sock"

    async def call(
        self, agent_id: str, method: str, path: str, body: Any = None, **kw: Any
    ) -> tuple[int, Any]:
        """One channel call of the agent ``agent_id``."""
        connector = aiohttp.UnixConnector(path=str(self.sock(agent_id)))
        if "data" not in kw:
            kw["json"] = body
        async with (
            aiohttp.ClientSession(connector=connector) as session,
            session.request(method, f"http://127.0.0.1:3180{path}", **kw) as response,
        ):
            text = await response.text()
            try:
                return response.status, json.loads(text) if text else None
            except ValueError:
                return response.status, text

    async def machine_agent(self, **changes: Any) -> Agent:
        agent = await self.h.agent(kind="machine", **changes)
        name = machine_name(self.machine._machines().config, agent.id)
        await wait_until(
            lambda: self.fake.instances.get(name, {}).get("status") == "Running"
        )
        return agent

    async def submit(self, request: InvocationRequest) -> Any:
        return await self.router.submit(request)

    async def read(self, agent_id: str, **query: Any) -> list[dict[str, Any]]:
        args = "&".join(f"{k}={v}" for k, v in query.items())
        status, body = await self.call(agent_id, "GET", f"/inbox?{args}")
        assert status == 200, body
        return cast("list[dict[str, Any]]", body["items"])

    async def ack(self, agent_id: str, *ids: str) -> dict[str, Any]:
        status, body = await self.call(agent_id, "POST", "/inbox/ack", {"ids": ids})
        assert status == 200, body
        return cast("dict[str, Any]", body)

    async def post(self, agent_id: str, body: dict[str, Any]) -> dict[str, Any]:
        status, found = await self.call(agent_id, "POST", "/messages", body)
        assert status == 201, found
        return cast("dict[str, Any]", found)

    async def db(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        return await self.h.db.run(lambda c: c.execute(sql, args).fetchall())


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with chat_env(tmp_path) as found:
        yield found


@contextlib.asynccontextmanager
async def chat_env(  # noqa: PLR0915 - one start for each part
    tmp_path: Path,
    *,
    all_routes: bool = False,
) -> AsyncIterator[Env]:
    async with (
        short_dir() as folder,
        fake_incus(folder) as fake,
        harness(tmp_path) as h,
        reserve_origin_ports() as first,
    ):
        root = folder / "m"
        root.mkdir()
        config = Config(
            ha_url=h.ha.url,
            ha_token=h.ha.token,
            data_dir=tmp_path,
            options={
                "machine": {
                    "incus_socket": fake.socket,
                    "root_dir": str(root),
                    # Hold the range while tests run side by side (TASK-210.6).
                    "origin_host": "127.0.0.1",
                    "origin_port_first": first,
                    "origin_port_last": first + 7,
                },
                # The sandbox origins check the address (TASK-210.6).
                # Two UI origins: their ports are protected egress ports.
                "ingress": {
                    "allowed_addresses": ["127.0.0.1"],
                    "ui_origins": [
                        "https://hagent.example:8443",
                        "http://ui.example",
                    ],
                },
            },
        )
        await asyncio.to_thread(DESCRIPTORS.check, config)
        ctx = AppContext(config, h.db, h.client, h.states, "test-installation")
        router = make_router()
        router.agent_events = h.agents._events
        tools = ToolsComponent() if all_routes else None
        machine = MachineComponent(router.harnesses, tools=tools)
        if tools is not None:
            # The routes of the config files need a link to HA (TASK-300).
            tools.files = machine.files_link = FakeConfigFiles()
            await tools.start(ctx)
        chat = ChatComponent(router)
        pins = PinsComponent(chat)
        notifier = FakeNotifier()
        pins.notifier = notifier
        await chat.start(ctx)
        pins.bind(h.db)
        machine.pins = pins
        chat.machine = machine
        pins.machine_unpin = machine.unpin
        rooms = RoomsComponent(router, ChangeEvents(), machine.peer_lock)
        machine.rooms = rooms.service
        # The managed inputs and the devices (TASK-271).
        machine.outputs = OutputsComponent()
        machine.outputs.bind(h.db, tmp_path)
        machine.inputs = inputs = InputsComponent(h.agents._events)
        inputs.bind(h.db)
        inputs.submit = router.submit
        inputs.room = machine.input_refusal
        # The planned shutdown and the gate of the maintenance mode (TASK-288).
        clock = Clock()
        maintenance = Maintenance(machine.gate, machine, ChangeEvents(), clock)
        machine.shutdown = maintenance
        machine.wanted = maintenance.wanted
        machine.seen_running = maintenance.seen_running
        maintenance.added = machine.item_added
        await maintenance.start(ctx)
        await machine.start(ctx)
        await router.start(ctx)
        await rooms.start(ctx)
        assert machine.inbox is not None
        assert machine.messages is not None
        machine.inbox.now = clock
        machine.messages.now = clock
        http = HttpServer(host="127.0.0.1", port=0)
        http.add_routes(MachineChatApi(machine, chat).routes())
        http.add_routes(machine.outputs.routes())
        http.add_routes(pins.routes())
        http.add_routes(chat.routes())
        api = TestClient(TestServer(http.make_app()))
        await api.start_server()
        try:
            yield Env(
                h,
                router,
                machine,
                chat,
                pins,
                notifier,
                fake,
                root,
                api,
                clock,
                ctx,
                rooms,
                inputs,
                maintenance,
            )
        finally:
            await api.close()
            await rooms.stop()
            await router.stop()
            await machine.stop()
            if tools is not None:
                await tools.stop()
            await pins.stop()
            await asyncio.to_thread(DESCRIPTORS.check, NO_MACHINES)


def _chat(agent_id: str, text: str, **caller: Any) -> InvocationRequest:
    return InvocationRequest(
        agent_id,
        "chat",
        text=text,
        conversation_id="chat",
        caller={"chat": True, **caller},
        operator=True,
    )


async def _result(handle: Any) -> InvocationResult:
    return cast("InvocationResult", await asyncio.wait_for(handle.result(), 30))


# ---------------------------------------------------------------- inbox


async def test_an_operator_message_becomes_an_item_and_the_reply_ends_it(
    env: Env,
) -> None:
    agent = await env.machine_agent()
    handle = await env.submit(_chat(agent.id, "hello"))
    (item,) = await env.read(agent.id, wait=25)
    assert item["kind"] == "message"
    assert item["cause"] == "operator"
    assert item["state"] == "leased"
    assert item["attempt"] == 1
    assert item["invocation_id"] == handle.invocation_id
    assert item["data"]["text"] == "hello"
    assert item["traceparent"].startswith("00-")

    # The agent answers with a message in reply to the item, then acks.
    trace = item["traceparent"]
    reply = await env.post(
        agent.id,
        {"text": "Echo: hello", "in_reply_to": item["id"], "traceparent": trace},
    )
    assert reply["started_by"] == item["id"]
    assert (await env.ack(agent.id, item["id"]))["acked"] == [item["id"]]
    result = await _result(handle)
    assert (result.status, result.path, result.result) == (
        "ok",
        "machine",
        "Echo: hello",
    )
    # An ack is idempotent, and an acked item never comes back.
    assert (await env.ack(agent.id, item["id"]))["acked"] == [item["id"]]
    assert await env.read(agent.id) == []


async def test_a_lease_ends_and_the_item_comes_back_then_fails_after_5(
    env: Env,
) -> None:
    agent = await env.machine_agent()
    handle = await env.submit(_chat(agent.id, "are you there?"))
    for attempt in range(1, inbox_rows.MAX_ATTEMPTS + 1):
        (item,) = await env.read(agent.id, wait=25, lease=30)
        assert item["attempt"] == attempt
        # A second reader in the lease gets nothing.
        assert await env.read(agent.id) == []
        env.clock.shift += timedelta(seconds=31)
    assert env.machine.inbox is not None
    await env.machine.inbox.sweep()
    result = await _result(handle)
    assert (result.status, result.error_code) == ("error", "inbox_failed")
    found = await env.ack(agent.id, item["id"])
    assert found["acked"] == []
    assert found["refused"] == [
        {"id": item["id"], "state": "failed", "code": "conflict"}
    ]


async def test_an_ack_takes_the_valid_items_and_refuses_the_others(
    env: Env,
) -> None:
    """One batch ack: the valid items are acked. A failed or expired item
    and an open invocation item come back in ``refused`` with their state
    (5.7.6). The agent posts the result of an invocation item."""
    agent = await env.machine_agent()
    request = InvocationRequest(
        agent.id, "invoke", text="Heat?", data={}, result_schema=SCHEMA
    )
    invocation = await env.submit(request)
    expiring = await env.submit(request)
    chat = await env.submit(_chat(agent.id, "hi"))
    items = await env.read(agent.id, wait=25, limit=10)
    while len(items) < 3:
        items += await env.read(agent.id, wait=25, limit=10)
    by_invocation = {i["invocation_id"]: i["id"] for i in items}
    open_id = by_invocation[invocation.invocation_id]
    expired_id = by_invocation[expiring.invocation_id]
    chat_id = by_invocation[chat.invocation_id]
    # Expire the second invocation only: move its deadline back.
    await env.h.db.run(
        lambda c: c.execute(
            "UPDATE machine_inbox SET deadline = '2000-01-01T00:00:00.000000+00:00'"
            " WHERE id = ?",
            (int(expired_id.removeprefix("inbox-")),),
        )
    )
    assert env.machine.inbox is not None
    await env.machine.inbox.sweep()
    found = await env.ack(agent.id, open_id, expired_id, chat_id, "inbox-999999")
    assert found["acked"] == [chat_id]
    assert found["not_found"] == ["inbox-999999"]
    assert found["refused"] == [
        {"id": open_id, "state": "leased", "code": "bad_request"},
        {"id": expired_id, "state": "expired", "code": "conflict"},
    ]
    assert (await _result(chat)).status == "ok"
    # The open invocation item stays open: its result still counts.
    path = f"/inbox/{open_id}/result"
    status, body = await env.call(agent.id, "POST", path, {"result": {"on": True}})
    assert status == 200, body
    assert (await _result(invocation)).result == {"on": True}


async def test_a_stop_keeps_a_chat_invocation_and_the_start_resumes_it(
    env: Env,
) -> None:
    """A graceful app stop keeps a waiting chat invocation running (no
    ``app_stopped`` fallback). The next start resumes its wait, and the
    reply of the agent reaches it."""
    agent = await env.machine_agent()
    handle = await env.submit(_chat(agent.id, "still there?"))
    (item,) = await env.read(agent.id, wait=25)
    await env.router.stop()
    (row,) = await env.db(
        "SELECT status FROM invocations WHERE id = ?", handle.invocation_id
    )
    assert row["status"] == "running"
    await env.router.start(env.ctx)
    await env.post(agent.id, {"text": "Yes.", "in_reply_to": item["id"]})
    assert (await env.ack(agent.id, item["id"]))["acked"] == [item["id"]]

    async def ended() -> bool:
        found = await env.router.get(handle.invocation_id)
        return found is not None and found["status"] == "ok"

    for _ in polls():
        if await ended():
            break
        await asyncio.sleep(0.05)
    record = await env.router.get(handle.invocation_id)
    assert record is not None
    assert (record["status"], record["result"]) == ("ok", "Yes."), record


async def test_an_operator_cancel_ends_a_queued_item(env: Env) -> None:
    """A cancel ends the queued item of the invocation: the agent never
    reads it. A leased item stays: the agent has it already."""
    agent = await env.machine_agent()
    leased = await env.submit(_chat(agent.id, "first"))
    (item,) = await env.read(agent.id, wait=25)
    queued = await env.submit(_chat(agent.id, "second"))

    async def has_item(invocation_id: str) -> bool:
        rows = await env.db(
            "SELECT 1 FROM machine_inbox WHERE invocation_id = ?", invocation_id
        )
        return bool(rows)

    for _ in polls():
        if await has_item(queued.invocation_id):
            break
        await asyncio.sleep(0.05)
    assert await env.router.cancel(queued.invocation_id)
    assert (await _result(queued)).status == "cancelled"
    (row,) = await env.db(
        "SELECT state, json_extract(data, '$.ended_by') AS ended_by"
        " FROM machine_inbox WHERE invocation_id = ?",
        queued.invocation_id,
    )
    assert (row["state"], row["ended_by"]) == ("expired", "cancel")
    assert await env.read(agent.id) == []

    assert await env.router.cancel(leased.invocation_id)
    assert (await _result(leased)).status == "cancelled"
    _, body = await env.call(agent.id, "GET", f"/inbox/{item['id']}")
    assert body["state"] == "leased"


async def _remove(env: Env, agent_id: str, item_id: str) -> tuple[int, Any]:
    """The operator removes an item through the management API."""
    response = await env.api.post(
        f"/api/agents/{agent_id}/machine/inbox/{item_id}/remove"
    )
    return response.status, await response.json()


async def _items(env: Env, agent_id: str, query: str = "") -> list[dict[str, Any]]:
    response = await env.api.get(f"/api/agents/{agent_id}/machine/inbox{query}")
    assert response.status == 200
    return cast("list[dict[str, Any]]", (await response.json())["items"])


async def _waiting(env: Env, agent_id: str, count: int = 1) -> list[dict[str, Any]]:
    """The waiting items, once ``count`` of them are in the inbox."""
    found: list[dict[str, Any]] = []
    for _ in polls():
        found = await _items(env, agent_id, "?state=waiting")
        if len(found) >= count:
            break
        await asyncio.sleep(0.02)
    assert len(found) == count
    return found


async def _message_with_file(
    env: Env, agent_id: str, text: str
) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    """An operator message with a file: the invocation, the item and the
    file. The app marks the file as used before the function returns."""
    files = env.machine.files
    assert files is not None

    async def content() -> AsyncIterator[bytes]:
        yield b"notes"

    ref = await files.store(
        agent_id, "operator", "notes.md", "text/markdown", content()
    )
    handle = await env.submit(_chat(agent_id, text, attachments=[ref]))
    (item,) = await _waiting(env, agent_id)
    ident = ref["id"].removeprefix("file-")
    for _ in polls():
        (row,) = await env.db(
            "SELECT message_id FROM machine_files WHERE id = ?", ident
        )
        if row["message_id"] == item["id"]:
            break
        await asyncio.sleep(0.02)
    return handle, item, ref


async def _leaks(env: Env, agent_id: str, ident: str, file_id: str) -> list[str]:
    """The channel calls that show the item ``ident`` or its file."""
    found = []
    for method, path, sent in (
        ("GET", f"/inbox/{ident}", None),
        ("POST", f"/inbox/{ident}/lease", {"seconds": 60}),
        ("POST", f"/inbox/{ident}/result", {"result": 1}),
        ("GET", f"/inbox/{ident}/files/{file_id}", None),
        ("GET", f"/files/{file_id}", None),
        ("GET", f"/messages?after={ident}", None),
        ("POST", "/messages", {"kind": "step", "text": "x", "in_reply_to": ident}),
        ("POST", "/messages", {"kind": "step", "text": "x", "started_by": ident}),
    ):
        status, _ = await env.call(agent_id, method, path, sent)
        if status != 404:
            found.append(f"{method} {path}: {status}")
    _, body = await env.call(agent_id, "GET", "/messages")
    found += [f"GET /messages: {m['id']}" for m in body["messages"] if m["id"] == ident]
    acked = await env.ack(agent_id, ident)
    if acked["not_found"] != [ident]:
        found.append(f"POST /inbox/ack: {acked}")
    return found


async def test_a_queued_item_does_not_exist_for_the_agent(env: Env) -> None:
    """TASK-210.26, B1: the operator can remove a queued item, so no path of
    the channel shows it before its first lease."""
    agent = await env.machine_agent()
    _, item, ref = await _message_with_file(env, agent.id, "a secret plan")
    assert item["removable"] is True
    assert await _leaks(env, agent.id, item["id"], ref["id"]) == []
    assert [i["id"] for i in await env.read(agent.id)] == [item["id"]]


async def test_the_agent_never_gets_a_removed_item(env: Env) -> None:
    """TASK-210.26, AC 1: no path of the channel gives the item, its text or
    its file to the agent after the remove."""
    agent = await env.machine_agent()
    handle, item, ref = await _message_with_file(env, agent.id, "a secret plan")
    assert (item["removable"], item["removed"], item["ended_at"]) == (True, False, None)

    status, body = await _remove(env, agent.id, item["id"])
    assert status == 200
    assert (body["state"], body["removed"], body["removable"]) == (
        "expired",
        True,
        False,
    )
    # The record: who, and when.
    assert body["data"]["ended_by"] == "operator"
    assert body["data"]["ended_by_user"] is None
    assert body["ended_at"] is not None
    assert await _items(env, agent.id, "?state=waiting") == []
    assert [i["id"] for i in await _items(env, agent.id, "?state=ended")] == [
        item["id"]
    ]

    # The chat message waits for nothing any more.
    result = await _result(handle)
    assert (result.status, result.error_code) == ("cancelled", "inbox_removed")
    assert await env.read(agent.id) == []
    assert await _leaks(env, agent.id, item["id"], ref["id"]) == []

    # The operator still sees the message, with its mark.
    response = await env.api.get(f"/api/agents/{agent.id}/machine/chat")
    (entry,) = (
        e for e in (await response.json())["entries"] if e.get("role") == "operator"
    )
    assert (entry["text"], entry["removed"], entry["failed"]) == (
        "a secret plan",
        True,
        False,
    )
    assert (await _remove(env, agent.id, item["id"]))[0] == 409


async def test_an_item_stays_visible_after_its_first_lease(env: Env) -> None:
    """The other side of B1: the agent got the item, so it can read it again
    after the lease, and the operator cannot remove it."""
    agent = await env.machine_agent()
    _, item, ref = await _message_with_file(env, agent.id, "a plan")
    ident = item["id"]
    assert [i["id"] for i in await env.read(agent.id, lease=30)] == [ident]
    env.clock.shift = timedelta(seconds=31)
    for path in (
        f"/inbox/{ident}",
        f"/inbox/{ident}/files/{ref['id']}",
        f"/files/{ref['id']}",
        f"/messages?after={ident}",
    ):
        assert (await env.call(agent.id, "GET", path))[0] == 200, path
    _, body = await env.call(agent.id, "GET", "/messages")
    assert [m["id"] for m in body["messages"]] == [ident]
    status, refused = await _remove(env, agent.id, ident)
    assert (status, refused["error"]["code"]) == (409, "conflict")


async def test_a_message_that_ended_before_a_lease_stays_hidden(env: Env) -> None:
    """A cancelled message and an expired one: the agent never got them."""
    agent = await env.machine_agent()
    handle = await env.submit(_chat(agent.id, "cancelled"))
    (item,) = await _waiting(env, agent.id)
    assert await env.router.cancel(handle.invocation_id)
    for _ in polls():
        if not await _items(env, agent.id, "?state=waiting"):
            break
        await asyncio.sleep(0.02)
    (shown,) = await _items(env, agent.id, "?state=ended")
    assert (shown["id"], shown["state"]) == (item["id"], "expired")
    _, body = await env.call(agent.id, "GET", "/messages")
    assert body["messages"] == []


async def test_a_cursor_read_of_the_chat_can_miss_a_message_of_the_inbox(
    env: Env,
) -> None:
    """The rule of ``docs/api.md``: a message comes into ``GET /messages``
    at its first lease, at the place of its creation. A reader that is past
    that place does not see it there. The inbox gives it in any case."""
    agent = await env.machine_agent()
    await env.submit(_chat(agent.id, "while you work"))
    (item,) = await _waiting(env, agent.id)
    later = await env.post(agent.id, {"text": "Done."})
    after = f"/messages?after={later['id']}"
    assert [i["id"] for i in await env.read(agent.id)] == [item["id"]]
    _, body = await env.call(agent.id, "GET", after)
    assert body["messages"] == []
    _, body = await env.call(agent.id, "GET", "/messages")
    assert [m["id"] for m in body["messages"]] == [item["id"], later["id"]]


async def _question(env: Env, agent_id: str) -> dict[str, Any]:
    return await env.post(
        agent_id,
        {
            "title": "Open the vent?",
            "text": "It is warm.",
            "choices": [{"id": "y", "label": "Yes"}, {"id": "n", "label": "No"}],
        },
    )


async def _reply(
    env: Env, agent_id: str, pin_id: str, text: str, *, unpin: bool
) -> None:
    response = await env.api.post(
        f"/api/agents/{agent_id}/pins/{pin_id}/reply",
        json={"text": text, "unpin": unpin},
    )
    assert response.status == 202, await response.text()


async def test_a_text_answer_of_a_question_cannot_be_removed(env: Env) -> None:
    """S1: the reply closed the question, so the agent waits for it."""
    agent = await env.machine_agent()
    asked = await _question(env, agent.id)
    await _reply(env, agent.id, asked["pin"]["id"], "only half open", unpin=True)
    (item,) = await _waiting(env, agent.id)
    assert (item["kind"], item["removable"]) == ("message", False)
    assert item["data"]["answers_question"] == asked["id"]
    status, body = await _remove(env, agent.id, item["id"])
    assert (status, body["error"]["code"]) == (409, "not_removable")
    (read,) = await env.read(agent.id)
    assert read["data"]["text"] == "only half open"


async def test_a_reply_that_closes_no_question_can_be_removed(env: Env) -> None:
    agent = await env.machine_agent()
    asked = await _question(env, agent.id)
    notice = await env.post(agent.id, {"title": "Note", "text": "x", "pin": True})
    await _reply(env, agent.id, asked["pin"]["id"], "why?", unpin=False)
    await _reply(env, agent.id, notice["pin"]["id"], "fine", unpin=True)
    for item in await _waiting(env, agent.id, 2):
        assert item["data"].get("answers_question") is None
        assert (await _remove(env, agent.id, item["id"]))[0] == 200


async def test_the_pins_of_the_agent_hide_a_reply_that_it_did_not_get(
    env: Env,
) -> None:
    """S2: the pin keeps its replies. The agent sees one after the lease."""
    agent = await env.machine_agent()
    notice = await env.post(agent.id, {"title": "Note", "text": "x", "pin": True})
    pin_id = notice["pin"]["id"]

    async def replies() -> tuple[list[str], int]:
        status, body = await env.call(agent.id, "GET", "/pins")
        assert status == 200
        (pin,) = body["pins"]
        return [r["text"] for r in pin["replies"]], pin["reply_count"]

    await _reply(env, agent.id, pin_id, "REMOVED SECRET", unpin=False)
    (item,) = await _waiting(env, agent.id)
    assert await replies() == ([], 0)
    assert (await _remove(env, agent.id, item["id"]))[0] == 200
    assert await replies() == ([], 0)
    await _reply(env, agent.id, pin_id, "kept", unpin=False)
    assert len(await env.read(agent.id)) == 1
    assert await replies() == (["kept"], 1)
    # The operator sees both.
    response = await env.api.get(f"/api/agents/{agent.id}/pins")
    (pin,) = (await response.json())["pins"]
    assert [r["text"] for r in pin["replies"]] == ["REMOVED SECRET", "kept"]


async def test_a_remove_holds_against_an_open_long_poll(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new item wakes the open poll. The remove is in the queue of the
    database thread before the read of the poll, so the poll finds nothing
    and waits for the next item."""
    agent = await env.machine_agent()
    inbox = env.machine.inbox
    assert inbox is not None
    reads = 0
    lease = inbox._lease

    def counted(*args: Any, **more: Any) -> Any:
        nonlocal reads
        found = lease(*args, **more)
        reads += 1
        return found

    monkeypatch.setattr(inbox, "_lease", counted)
    poll = asyncio.create_task(env.read(agent.id, wait=60))
    # The first read finds an empty inbox, and the poll waits.
    await wait_until(lambda: reads == 1)
    # The poll task runs only when this task waits. ``put`` sets the signal
    # and returns, and ``remove`` queues its statement with no wait between.
    # Each of the two wakes the poll.
    gone = await inbox.put(agent.id, "peer", "peer", "x", {"text": "gone"})
    assert gone.item is not None
    await inbox.remove(agent.id, gone.item.id)
    await wait_until(lambda: reads >= 2)
    await asyncio.sleep(0.1)
    assert not poll.done()
    kept = await inbox.put(agent.id, "peer", "peer", "x", {"text": "kept"})
    assert kept.item is not None
    assert [i["id"] for i in await asyncio.wait_for(poll, WAIT_SECONDS)] == [
        kept.item.id
    ]


async def test_a_remove_and_a_read_in_either_order_have_one_winner(env: Env) -> None:
    """Both calls wait at the same time. The database has one thread, so
    the first call in its queue wins: the test sends both orders."""
    agent = await env.machine_agent()
    inbox = env.machine.inbox
    assert inbox is not None
    won = {"read": 0, "remove": 0}
    for n in range(60):
        put = await inbox.put(agent.id, "peer", "peer", "x", {"text": str(n)})
        assert put.item is not None
        calls = [
            inbox.read(agent.id, wait=0, limit=10, lease=60),
            inbox.remove(agent.id, put.item.id),
        ]
        first, second = await asyncio.gather(
            *(calls if n % 2 else reversed(calls)), return_exceptions=True
        )
        read, removed = (first, second) if n % 2 else (second, first)
        assert isinstance(read, inbox_rows.Read)
        if read.items:
            assert isinstance(removed, inbox_rows.InboxError)
            assert removed.code == "conflict"
            won["read"] += 1
            await inbox.ack(agent.id, [i.id for i in read.items])
        else:
            assert isinstance(removed, inbox_rows.Item)
            assert removed.removed
            won["remove"] += 1
    assert won["read"] > 0, won
    assert won["remove"] > 0, won


async def test_an_item_that_the_agent_has_cannot_be_removed(env: Env) -> None:
    """Also after the end of the lease: the agent got the item once."""
    agent = await env.machine_agent()
    await env.submit(_chat(agent.id, "hello"))
    (item,) = await env.read(agent.id, wait=25, lease=30)
    for shift in (0, 31):
        env.clock.shift = timedelta(seconds=shift)
        (shown,) = await _items(env, agent.id, "?state=waiting")
        assert (shown["state"], shown["removable"]) == ("leased", False)
        status, body = await _remove(env, agent.id, item["id"])
        assert (status, body["error"]["code"]) == (409, "conflict")
    assert [i["attempt"] for i in await env.read(agent.id)] == [2]


@pytest.mark.parametrize(
    "kind", ["answer", "request_decision", "question_expired", "wake"]
)
async def test_an_item_that_the_agent_needs_cannot_be_removed(
    env: Env, kind: str
) -> None:
    agent = await env.machine_agent()
    inbox = env.machine.inbox
    assert inbox is not None
    put = await inbox.put(agent.id, kind, "app", "x", {})
    assert put.item is not None
    (shown,) = await _items(env, agent.id, "?state=waiting")
    assert shown["removable"] is False
    status, body = await _remove(env, agent.id, put.item.id)
    assert (status, body["error"]["code"]) == (409, "not_removable")
    assert [i["id"] for i in await env.read(agent.id)] == [put.item.id]


async def test_a_removed_invocation_ends_while_its_machine_starts(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S3: the caller gets its fallback at once. The start goes on to its
    end: a cancelled start would leave a half-started machine."""
    agent = await env.machine_agent()
    release, ends = asyncio.Event(), list[str]()

    async def slow(agent_id: str) -> None:
        try:
            await release.wait()
        except asyncio.CancelledError:
            ends.append("cancelled")
            raise
        ends.append(agent_id)

    monkeypatch.setattr(env.machine, "ensure", slow)
    handle = await env.submit(InvocationRequest(agent.id, "invoke", text="Is it on?"))
    (item,) = await _waiting(env, agent.id)
    assert item["kind"] == "invocation"
    assert (await _remove(env, agent.id, item["id"]))[0] == 200
    result = await _result(handle)
    assert result.fallback_reason == "runtime_unavailable"
    assert "inbox_removed: the operator removed the item" in (result.error or "")
    assert ends == []
    release.set()
    await wait_until(lambda: ends == [agent.id])


async def test_a_start_that_the_app_stops_does_not_cancel_the_run(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``MachineHarness.close`` cancels the starts. The run goes on to wait
    for its item, and the router ends it."""
    agent = await env.machine_agent()
    started = asyncio.Event()

    async def slow(_agent_id: str) -> None:
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(env.machine, "ensure", slow)
    handle = await env.submit(_chat(agent.id, "hello"))
    await asyncio.wait_for(started.wait(), WAIT_SECONDS)
    assert env.machine._harness is not None
    await env.machine._harness.close()
    (item,) = await env.read(agent.id, wait=25)
    await env.ack(agent.id, item["id"])
    assert (await _result(handle)).status == "ok"


async def test_a_cancel_does_not_stop_the_start_of_the_machine(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await env.machine_agent()
    started, release, ends = asyncio.Event(), asyncio.Event(), list[str]()

    async def slow(agent_id: str) -> None:
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            ends.append("cancelled")
            raise
        ends.append(agent_id)

    monkeypatch.setattr(env.machine, "ensure", slow)
    handle = await env.submit(_chat(agent.id, "hello"))
    # The item is in the inbox a moment before the start: a cancel between
    # the two needs no start.
    async with asyncio.timeout(WAIT_SECONDS):
        await started.wait()
    assert await env.router.cancel(handle.invocation_id)
    assert (await _result(handle)).status == "cancelled"
    release.set()
    await wait_until(lambda: ends != [])
    assert ends == [agent.id]


async def test_a_trigger_after_a_remove_makes_a_new_item(env: Env) -> None:
    agent = await env.machine_agent()
    inbox = env.machine.inbox
    assert inbox is not None
    put = partial(
        inbox.put, agent.id, "trigger", "event", "Event", {}, merge_key="event:door"
    )
    first, merged = await put(), await put()
    assert first.item is not None
    assert merged.merged
    await inbox.remove(agent.id, first.item.id)
    second = await put()
    assert second.item is not None
    assert not second.merged
    assert second.item.data["count"] == 1
    assert [i["id"] for i in await env.read(agent.id)] == [second.item.id]


async def test_a_remove_while_the_app_is_stopped_ends_the_chat_invocation(
    env: Env,
) -> None:
    """The waiter is gone with the stop. The next start finds the end."""
    agent = await env.machine_agent()
    handle = await env.submit(_chat(agent.id, "later"))
    (item,) = await _waiting(env, agent.id)
    await env.router.stop()
    assert (await _remove(env, agent.id, item["id"]))[0] == 200
    await env.router.start(env.ctx)
    record: dict[str, Any] | None = None
    for _ in polls():
        record = await env.router.get(handle.invocation_id)
        if record is not None and record["status"] == "cancelled":
            break
        await asyncio.sleep(0.05)
    assert record is not None
    assert record["status"] == "cancelled"


async def test_the_channel_has_no_remove_and_an_agent_only_its_own_items(
    env: Env,
) -> None:
    """The channel has no such route, and an item of another agent or of
    another kind of agent is not there. ``test_origin_guard.py`` tests the
    guard of the management routes."""
    agent, other = await env.machine_agent(), await env.machine_agent()
    inbox = env.machine.inbox
    assert inbox is not None
    put = await inbox.put(agent.id, "peer", "peer", "x", {"text": "hi"})
    assert put.item is not None
    ident = put.item.id
    for path in (
        f"/inbox/{ident}/remove",
        f"/api/agents/{agent.id}/machine/inbox/{ident}/remove",
    ):
        assert (await env.call(agent.id, "POST", path))[0] == 404
    assert (await env.call(agent.id, "DELETE", f"/inbox/{ident}"))[0] in {404, 405}
    status, body = await _remove(env, other.id, ident)
    assert (status, body["error"]["code"]) == (404, "not_found")
    code = await env.h.agent()
    assert (await _remove(env, code.id, ident))[0] == 404
    assert [i["id"] for i in await env.read(agent.id)] == [ident]


async def test_the_inbox_list_has_pages(env: Env) -> None:
    agent = await env.machine_agent()
    inbox = env.machine.inbox
    assert inbox is not None
    for n in range(5):
        await inbox.put(agent.id, "peer", "peer", "x", {"text": str(n)})
    await inbox.ack(
        agent.id, [(await inbox.read(agent.id, wait=0, limit=1, lease=60)).items[0].id]
    )
    seen: list[str] = []
    cursor = ""
    for _ in range(4):
        response = await env.api.get(
            f"/api/agents/{agent.id}/machine/inbox?state=waiting&limit=2{cursor}"
        )
        page = await response.json()
        seen += [i["data"]["text"] for i in page["items"]]
        if page["next_cursor"] is None:
            break
        cursor = f"&before={page['next_cursor']}"
    assert seen == ["4", "3", "2", "1"]
    assert [i["data"]["text"] for i in await _items(env, agent.id, "?state=ended")] == [
        "0"
    ]
    for query in ("state=x", "before=x", "limit=0"):
        response = await env.api.get(f"/api/agents/{agent.id}/machine/inbox?{query}")
        assert response.status == 400


async def test_a_watch_of_an_item_that_ended_gives_its_end_at_once(
    env: Env,
) -> None:
    """``Inbox.watch`` reads the item again after the waiter is in: an end
    between the put and the wait is never lost."""
    agent = await env.machine_agent()
    inbox = env.machine.inbox
    assert inbox is not None
    put = await inbox.put(agent.id, "wake", "app", "x", {})
    assert put.item is not None
    await inbox.read(agent.id, wait=0, limit=1, lease=60)
    await inbox.ack(agent.id, [put.item.id])
    ended = await asyncio.wait_for(await inbox.watch(put.item), WAIT_SECONDS)
    assert ended.state == "acked"


async def test_items_stay_across_a_restart_of_the_inbox(env: Env) -> None:
    agent = await env.machine_agent()
    await env.submit(_chat(agent.id, "persist"))
    (item,) = await env.read(agent.id, wait=25, lease=30)
    # A new inbox on the same database: the leased item comes back after
    # its lease.
    fresh = inbox_rows.Inbox(env.h.db)
    fresh.now = lambda: datetime.now(UTC) + timedelta(seconds=31)
    found = await fresh.read(agent.id, wait=0, limit=10, lease=60)
    assert [(i.id, i.attempt) for i in found.items] == [(item["id"], 2)]


async def test_a_reader_that_is_gone_takes_no_item(env: Env) -> None:
    """An agent that stops leaves its long poll behind. The next item goes to
    the next reader, not to this poll."""
    agent = await env.machine_agent()
    assert env.machine.inbox is not None
    polls = env.machine.inbox._polls
    poll = asyncio.create_task(env.read(agent.id, wait=60))
    await wait_until(lambda: polls.get((agent.id, "default")) == 1)
    poll.cancel()
    with pytest.raises(asyncio.CancelledError):
        await poll
    await env.submit(_chat(agent.id, "for the next reader"))
    (item,) = await env.read(agent.id, wait=25)
    assert item["attempt"] == 1
    await wait_until(lambda: (agent.id, "default") not in polls)


async def test_a_stop_of_the_channel_ends_the_long_polls(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hagent_app.machine.inbox.ALIVE_SECONDS", 0.05)
    agent = await env.machine_agent()
    assert env.machine.inbox is not None
    polls = env.machine.inbox._polls
    poll = asyncio.create_task(env.read(agent.id, wait=60))
    await wait_until(lambda: polls.get((agent.id, "default")) == 1)
    async with asyncio.timeout(WAIT_SECONDS):
        assert env.machine.channel is not None
        await env.machine.channel.close(agent.id)
        assert await poll == []


async def test_an_invocation_takes_a_result_checked_against_its_schema(
    env: Env,
) -> None:
    agent = await env.machine_agent()
    request = InvocationRequest(
        agent.id, "invoke", text="Heat?", data={"room": "hall"}, result_schema=SCHEMA
    )
    handle = await env.submit(request)
    (item,) = await env.read(agent.id, wait=25)
    assert item["kind"] == "invocation"
    assert item["deadline"] is not None
    assert item["data"]["result_schema"] == SCHEMA
    assert item["data"]["data"] == {"room": "hall"}
    path = f"/inbox/{item['id']}/result"
    status, body = await env.call(agent.id, "POST", path, {"result": {"on": "yes"}})
    assert (status, body["error"]["code"]) == (400, "bad_request")
    status, body = await env.call(agent.id, "POST", path, {"result": {"on": True}})
    assert status == 200, body
    assert body["state"] == "acked"
    result = await _result(handle)
    assert (result.status, result.path, result.result) == (
        "ok",
        "machine",
        {"on": True},
    )

    # An invocation past its deadline expires: the fallback runs.
    handle = await env.submit(request)
    await env.read(agent.id, wait=25)
    env.clock.shift += timedelta(seconds=3600)
    assert env.machine.inbox is not None
    await env.machine.inbox.sweep()
    result = await _result(handle)
    assert result.fallback_reason == "runtime_unavailable"
    assert result.error is not None
    assert "machine_busy" in result.error


async def test_triggers_merge_by_their_key(env: Env) -> None:
    agent = await env.machine_agent()
    requests = [
        InvocationRequest(
            agent.id, "schedule", caller={"schedule_id": "s1"}, data={"n": n}
        )
        for n in range(3)
    ]
    first = await env.submit(requests[0])
    results = [await _result(await env.submit(r)) for r in requests[1:]]
    assert [r.result for r in results] == [None, None]
    (item,) = await env.read(agent.id, wait=25)
    assert item["kind"] == "trigger"
    assert item["data"]["count"] == 3
    await env.ack(agent.id, item["id"])
    assert (await _result(first)).status == "ok"


# ---------------------------------------------------------------- messages


async def test_a_draft_grows_and_ends_final(env: Env) -> None:
    agent = await env.machine_agent()
    draft = await env.post(agent.id, {"draft": True, "text": "Checking"})
    assert draft["state"] == "draft"
    path = f"/messages/{draft['id']}"
    status, body = await env.call(agent.id, "PATCH", path, {"append": " the hall"})
    assert (status, body["text"]) == (200, "Checking the hall")
    status, body = await env.call(
        agent.id, "PATCH", path, {"append": ".", "final": True}
    )
    assert (status, body["state"], body["text"]) == (200, "final", "Checking the hall.")
    status, body = await env.call(agent.id, "PATCH", path, {"append": "!"})
    assert status == 409, body
    step = await env.post(agent.id, {"kind": "step", "text": "Read 3 sensors"})
    assert step["kind"] == "step"

    response = await env.api.get(f"/api/agents/{agent.id}/machine/chat")
    assert response.status == 200
    entries = (await response.json())["entries"]
    assert [e["type"] for e in entries] == ["step", "message"]
    assert entries[1]["text"] == "Checking the hall."


async def test_the_timeline_has_the_cost_of_a_machine_turn(env: Env) -> None:
    """TASK-210.34: the model calls of a machine carry the trace of the inbox
    item and no invocation ID."""
    agent = await env.machine_agent()
    other = await env.machine_agent(name="Other")

    async def spend(agent_id: str, trace_id: str, pusd: int) -> None:
        now = datetime.now(UTC).isoformat()

        def run(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO provider_calls (agent_id, trace_id, provider, model,"
                " call_type, status, cost_source, cost_pusd, started_at,"
                " finished_at, budget_day) VALUES (?, ?, 'openai', 'm', 'chat',"
                " 'ok', 'provider', ?, ?, ?, ?)",
                (agent_id, trace_id, pusd, now, now, now[:10]),
            )

        await env.h.db.run(run)

    async def turns() -> list[tuple[str, float, int | None]]:
        response = await env.api.get(f"/api/agents/{agent.id}/chat/timeline")
        assert response.status == 200
        found = (await response.json())["entries"]
        return [(e["text"], e["cost_usd"], e["model_calls"]) for e in found]

    first = await env.submit(_chat(agent.id, "One"))
    (item,) = await env.read(agent.id, wait=25)
    trace = item["traceparent"].split("-")[1]
    await spend(agent.id, trace, 2_000_000_000)
    # The cost so far, while the turn runs.
    assert await turns() == [("One", 0.002, 1)]
    await spend(agent.id, trace, 1_000_000_000)
    await spend(other.id, trace, 5_000_000_000)
    await env.ack(agent.id, item["id"])
    await _result(first)
    await env.submit(_chat(agent.id, "Two"))
    await env.read(agent.id, wait=25)
    assert await turns() == [("Two", 0.0, 0), ("One", 0.003, 2)]


async def test_the_chat_has_pages(env: Env) -> None:
    """A chat with more entries than the limit gives a cursor, and the next
    page holds the older entries."""
    agent = await env.machine_agent()
    for n in range(5):
        await env.post(agent.id, {"text": f"Message {n}"})
    url = f"/api/agents/{agent.id}/machine/chat"
    response = await env.api.get(url, params={"limit": "3"})
    assert response.status == 200, await response.text()
    first = await response.json()
    # The newest entry comes first.
    assert [e["text"] for e in first["entries"]] == [
        "Message 4",
        "Message 3",
        "Message 2",
    ]
    assert first["next_cursor"] is not None
    response = await env.api.get(
        url, params={"limit": "3", "before": first["next_cursor"]}
    )
    assert response.status == 200, await response.text()
    second = await response.json()
    assert [e["text"] for e in second["entries"]] == ["Message 1", "Message 0"]
    assert second["next_cursor"] is None


async def test_a_cut_draft_leaves_no_rate_entry(env: Env) -> None:
    """A draft that the app cuts takes no more PATCH: its entry of the
    change rate goes with the cut."""
    agent = await env.machine_agent()
    draft = await env.post(agent.id, {"draft": True, "text": "Checking"})
    path = f"/messages/{draft['id']}"
    status, _ = await env.call(agent.id, "PATCH", path, {"append": " more"})
    assert status == 200
    messages = env.machine.messages
    assert messages is not None
    assert draft["id"] in messages._draft_events
    assert await messages.cut_drafts(agent.id) == 1
    assert draft["id"] not in messages._draft_events


async def test_a_question_is_a_pin_and_the_answer_is_an_item(env: Env) -> None:
    agent = await env.machine_agent()
    question = await env.post(
        agent.id,
        {
            "title": "Open the vent?",
            "text": "The hall is humid.",
            "choices": [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}],
        },
    )
    assert question["question"] == {
        "state": "open",
        "answer": None,
        "inbox": "default",
    }
    assert question["pin"] is not None
    pin_id = question["pin"]["id"]
    await wait_until(lambda: len(env.notifier.notices) == 1)
    assert env.notifier.notices[0].pin_id == pin_id
    assert env.notifier.notices[0].critical is False

    url = f"/api/agents/{agent.id}/machine/messages/{question['id']}/answer"
    response = await env.api.post(url, json={"choice": "maybe"})
    assert response.status == 400
    response = await env.api.post(url, json={"choice": "yes", "text": "for 1 hour"})
    assert response.status == 200, await response.text()
    found = await response.json()
    assert found["question"]["state"] == "answered"
    assert found["pin"]["open"] is False
    # A second answer is refused.
    response = await env.api.post(url, json={"choice": "no"})
    assert response.status == 409

    (item,) = await env.read(agent.id, wait=25)
    assert item["kind"] == "answer"
    assert item["data"]["message_id"] == question["id"]
    assert item["data"]["choice"] == {"id": "yes", "label": "Yes"}
    assert item["data"]["text"] == "for 1 hour"


async def test_an_operator_unpin_withdraws_the_question(env: Env) -> None:
    agent = await env.machine_agent()
    question = await env.post(
        agent.id,
        {
            "title": "Run the fan?",
            "text": "x",
            "choices": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
        },
    )
    pin_id = question["pin"]["id"]
    response = await env.api.post(f"/api/agents/{agent.id}/pins/{pin_id}/unpin")
    assert response.status == 200, await response.text()
    _, body = await env.call(agent.id, "GET", f"/messages/{question['id']}")
    assert body["question"]["state"] == "withdrawn"


async def test_a_question_expires_into_an_item(env: Env) -> None:
    agent = await env.machine_agent()
    expires = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
    question = await env.post(
        agent.id,
        {
            "title": "Close the blinds?",
            "text": "x",
            "choices": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
            "expires_at": expires,
        },
    )
    env.clock.shift += timedelta(minutes=6)
    assert env.machine.messages is not None
    await env.machine.messages.expire_questions()
    (item,) = await env.read(agent.id, wait=25)
    assert item["data"]["message_id"] == question["id"]
    _, body = await env.call(agent.id, "GET", f"/messages/{question['id']}")
    assert body["question"]["state"] == "expired"


async def test_a_full_inbox_never_drops_a_question_expiry(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ``question_expired`` item goes in the transaction of the expiry,
    also when the inbox is at its limit of waiting items (5.7.6)."""
    agent = await env.machine_agent()
    question = await env.post(
        agent.id,
        {
            "title": "Open the door?",
            "text": "x",
            "choices": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
            "expires_at": (datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
        },
    )
    monkeypatch.setattr(inbox_rows, "MAX_WAITING_ITEMS", 1)
    await env.submit(_chat(agent.id, "fills the inbox"))
    # The chat item is in: the inbox is at its limit.
    (item,) = await env.read(agent.id, wait=25)
    assert item["kind"] == "message"
    env.clock.shift += timedelta(minutes=6)
    assert env.machine.messages is not None
    assert await env.machine.messages.expire_questions() == 1
    rows = await env.db(
        "SELECT kind, json_extract(data, '$.message_id') AS message"
        " FROM machine_inbox WHERE agent_id = ? AND kind = 'question_expired'",
        agent.id,
    )
    assert [(r["kind"], r["message"]) for r in rows] == [
        ("question_expired", question["id"])
    ]
    _, body = await env.call(agent.id, "GET", f"/messages/{question['id']}")
    assert body["question"]["state"] == "expired"


# ---------------------------------------------------------------- notices


async def test_critical_needs_the_opt_in_of_the_agent(env: Env) -> None:
    plain = await env.machine_agent()
    body = {"title": "Leak", "text": "Water under the sink.", "notify": "critical"}
    found = await env.post(plain.id, body)
    assert found["notice"] == "downgraded"
    await wait_until(lambda: len(env.notifier.notices) == 1)
    assert env.notifier.notices[0].critical is False
    assert env.notifier.notices[0].tag.startswith("hagent_msg_")

    allowed = await env.machine_agent(machine={"notify_critical": True})
    found = await env.post(allowed.id, body)
    assert found["notice"] == "sent"
    await wait_until(lambda: len(env.notifier.notices) == 2)
    assert env.notifier.notices[1].critical is True


async def test_a_pin_says_if_its_message_is_critical(env: Env) -> None:
    """TASK-210.22: the pins button is red for a critical pin, also when the
    message is older than the loaded chat."""
    agent = await env.machine_agent(machine={"notify_critical": True})
    body = {"title": "Leak", "text": "Water under the sink.", "pin": True}
    await env.post(agent.id, {**body, "notify": "critical"})
    await env.post(agent.id, {**body, "title": "Filter", "notify": "normal"})
    await env.post(agent.id, {**body, "title": "Report"})
    response = await env.api.get(f"/api/agents/{agent.id}/pins")
    assert response.status == 200
    pins = (await response.json())["pins"]
    assert {p["title"]: p["critical"] for p in pins} == {
        "Leak": True,
        "Filter": False,
        "Report": False,
    }
    # Without the opt-in of the operator, the agent cannot make it red.
    plain = await env.machine_agent()
    await env.post(plain.id, {**body, "notify": "critical"})
    response = await env.api.get(f"/api/agents/{plain.id}/pins")
    assert [p["critical"] for p in (await response.json())["pins"]] == [False]


async def test_a_pin_says_what_it_asks(env: Env) -> None:
    """TASK-210.26: the pins panel can show the question of a pin whose
    message is older than the loaded chat, and how a pin ended."""
    agent = await env.machine_agent()
    choices = [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]
    asked = await env.post(
        agent.id, {"title": "Open the vent?", "text": "x", "choices": choices}
    )
    await env.post(agent.id, {"title": "Filter", "text": "x", "pin": True})

    async def pins() -> dict[str, dict[str, Any]]:
        response = await env.api.get(f"/api/agents/{agent.id}/pins?state=all")
        assert response.status == 200
        return {p["title"]: p for p in (await response.json())["pins"]}

    found = await pins()
    vent = found["Open the vent?"]
    assert (vent["kind"], vent["state"], vent["open"]) == ("question", "open", True)
    assert vent["question"]["choices"] == choices
    assert found["Filter"]["kind"] == "notice"
    assert (found["Filter"]["state"], found["Filter"]["question"]) == (None, None)
    url = f"/api/agents/{agent.id}/machine/messages/{asked['id']}/answer"
    assert (await env.api.post(url, json={"choice": "yes"})).status == 200
    vent = (await pins())["Open the vent?"]
    assert (vent["state"], vent["open"]) == ("answered", False)


async def test_a_notice_with_no_target_is_not_sent(env: Env) -> None:
    """TASK-210.34: the agent must not read ``sent`` when nobody got it."""
    targets = PinTargets()
    env.pins.targets = lambda: targets
    agent = await env.machine_agent()
    body = {"title": "Leak", "text": "Water under the sink.", "notify": "normal"}
    # More than the runaway limit: no notice went out, so none counts.
    for _ in range(MAX_NOTICES + 1):
        found = await env.post(agent.id, body)
        assert found["notice"] == "no_target"
    pinned = await env.post(agent.id, {"title": "Leak", "text": "x", "pin": True})
    assert (pinned["notice"], pinned["pin"]["open"]) == ("no_target", True)
    assert env.notifier.notices == []

    targets = PinTargets(users=("u1",))
    assert (await env.post(agent.id, body))["notice"] == "sent"
    targets = PinTargets(services=("phone",))
    assert (await env.post(agent.id, body))["notice"] == "sent"
    await wait_until(lambda: len(env.notifier.notices) == 2)


async def test_a_critical_notice_carries_the_critical_keys_to_phones() -> None:
    sent: list[PhoneMessage] = []

    class Phones:
        async def send(self, message: PhoneMessage, users: Sequence[str]) -> Delivery:
            sent.append(message)
            return Delivery(tuple(users), ())

        async def resolve(self, users: Sequence[str]) -> Delivery:
            return Delivery(tuple(users), ())

    phones = Phones()
    notifier = NoticeSender(
        cast("Any", None), lambda: PinTargets(users=("u1",)), lambda: phones
    )
    notice = PinNotice("a", "Agent", "", "Leak", message_id="m1", critical=True)
    await notifier.pin_added(notice)
    assert sent[0].tag == "hagent_msg_m1"
    assert sent[0].data == CRITICAL_DATA
    await notifier.pin_added(
        PinNotice("a", "Agent", "p1", "Leak", message_id="m1", critical=False)
    )
    assert sent[1].tag == "hagent_pin_p1"
    assert sent[1].data is None


# ---------------------------------------------------------------- options


async def test_message_options_go_with_each_operator_message(env: Env) -> None:
    agent = await env.machine_agent()
    declaration = {
        "options": [
            {
                "key": "depth",
                "type": "choice",
                "label": "Depth",
                "default": "quick",
                "choices": [
                    {"value": "quick", "label": "Quick", "hint": " Low cost "},
                    {"value": "deep", "label": "Deep"},
                ],
            },
            {"key": "dry", "type": "toggle", "label": "Dry run"},
        ]
    }
    status, body = await env.call(agent.id, "PUT", "/messages/options", declaration)
    assert (status, body["version"]) == (200, 1)
    response = await env.api.get(f"/api/agents/{agent.id}/machine/options")
    found = await response.json()
    assert found["version"] == 1
    # The hint is optional and the app strips it (TASK-210.41).
    assert found["options"][0]["choices"] == [
        {"value": "quick", "label": "Quick", "hint": "Low cost"},
        {"value": "deep", "label": "Deep"},
    ]

    with pytest.raises(ApiError) as refused:
        await env.chat.send(
            agent.id, "go", person=None, machine={"options": {"depth": "huge"}}
        )
    assert (refused.value.status, refused.value.code) == (400, "invalid_options")
    sent = await env.chat.send(
        agent.id, "go", person=None, machine={"options": {"dry": True}}
    )
    assert sent["options"] == {"depth": "quick", "dry": True}
    assert sent["item_id"] is not None
    (item,) = await env.read(agent.id, wait=25)
    assert item["id"] == sent["item_id"]
    assert item["data"]["options"] == {"depth": "quick", "dry": True}
    assert item["data"]["options_version"] == 1


async def test_the_chips_of_a_message_keep_the_labels_of_its_send(env: Env) -> None:
    """TASK-292.13: the chips of a message keep the labels that the options had
    when the operator sent it."""
    agent = await env.machine_agent()
    mode = {
        "key": "mode",
        "type": "choice",
        "label": "Mode",
        "default": "a",
        "choices": [{"value": "a", "label": "Ask"}, {"value": "b", "label": "Plan"}],
    }
    dry = {"key": "dry", "type": "toggle", "label": "Dry run"}
    await env.call(agent.id, "PUT", "/messages/options", {"options": [mode, dry]})
    sent = await env.chat.send(
        agent.id, "go", person=None, machine={"options": {"mode": "b", "dry": True}}
    )
    chips = [
        {"key": "mode", "label": "Mode", "value_label": "Plan"},
        {"key": "dry", "label": "Dry run", "value_label": "On"},
    ]

    async def shown() -> list[Any]:
        response = await env.api.get(f"/api/agents/{agent.id}/machine/chat")
        entries = (await response.json())["entries"]
        return [e["chips"] for e in entries if e.get("id") == sent["item_id"]]

    assert await shown() == [chips]
    changed = {
        **mode,
        "label": "Other",
        "default": "b",
        "choices": [{"value": "a", "label": "Else"}, {"value": "b", "label": "Do"}],
    }
    await env.call(agent.id, "PUT", "/messages/options", {"options": [changed]})
    assert await shown() == [chips]
    # The chips are for the operator: the item of the agent has its values only.
    (item,) = await env.read(agent.id, wait=25)
    assert item["data"]["options"] == {"mode": "b", "dry": True}
    assert "chips" not in item["data"]


async def test_a_change_of_the_options_can_name_the_version_that_it_read(
    env: Env,
) -> None:
    """Two programs of a machine change the options: none removes the one of the
    other."""
    agent = await env.machine_agent()
    path = "/messages/options"

    def body(*keys: str) -> dict[str, Any]:
        base = {"type": "toggle", "label": "X", "default": False}
        return {"options": [{"key": key, **base} for key in keys]}

    # Version 0: there is no declaration yet.
    status, found = await env.call(agent.id, "PUT", f"{path}?if_version=0", body("a"))
    assert (status, found["version"]) == (200, 1)
    status, found = await env.call(agent.id, "PUT", f"{path}?if_version=0", body("b"))
    assert (status, found["error"]["code"]) == (409, "conflict")
    _, found = await env.call(agent.id, "GET", path)
    assert ([o["key"] for o in found["options"]], found["version"]) == (["a"], 1)
    status, _ = await env.call(agent.id, "PUT", f"{path}?if_version=1", body("a", "b"))
    assert status == 200
    # With no version, the last write wins, as before.
    status, found = await env.call(agent.id, "PUT", path, body("c"))
    assert (status, found["version"]) == (200, 3)
    for bad in ("x", "-1", "", "1.0", "9" * 40):
        status, _ = await env.call(
            agent.id, "PUT", f"{path}?if_version={bad}", body("d")
        )
        assert status == 400


async def test_a_client_id_makes_one_message(env: Env) -> None:
    """TASK-292.41: the chat sends a message again when it got no answer."""
    agent = await env.machine_agent()
    other = await env.machine_agent(name="Other")
    url = f"/api/agents/{agent.id}/chat/messages"
    body = {"text": "open the vent", "client_id": "a" * 32}

    async def post(to: str, sent: dict[str, Any]) -> dict[str, Any]:
        response = await env.api.post(to, json=sent)
        assert response.status == 202, await response.text()
        found: dict[str, Any] = await response.json()
        return found

    first, second = await asyncio.gather(post(url, body), post(url, body))
    assert first == second
    assert await post(url, body) == first
    (item,) = await env.read(agent.id, wait=25)
    assert item["id"] == first["item_id"]
    # The ID is for the app: the agent does not get it.
    assert "client_id" not in item["data"]

    # Another ID, no ID and another agent make their own message.
    fresh = await post(url, {**body, "client_id": "b" * 32})
    plain = await post(url, {"text": "open the vent"})
    there = await post(f"/api/agents/{other.id}/chat/messages", body)
    items = {r["item_id"] for r in (first, fresh, plain, there)}
    assert len(items) == 4


async def _send(env: Env, agent_id: str, client_id: str) -> dict[str, Any]:
    response = await env.api.post(
        f"/api/agents/{agent_id}/chat/messages",
        json={"text": "open the vent", "client_id": client_id},
    )
    assert response.status == 202, await response.text()
    return cast("dict[str, Any]", await response.json())


async def _messages(env: Env, agent_id: str) -> int:
    (row,) = await env.db(
        "SELECT COUNT(*) FROM machine_inbox WHERE agent_id = ? AND kind = 'message'",
        agent_id,
    )
    return int(row[0])


def _hold_put(env: Env, monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    """Hold each write to the inbox until the event is set, and let a send
    give up its wait for the item at once."""
    monkeypatch.setattr("hagent_app.machine.component.CHAT_ITEM_SECONDS", 0.05)
    assert env.machine.inbox is not None
    gate = asyncio.Event()
    real = env.machine.inbox.put

    async def held(*args: Any, **kwargs: Any) -> Any:
        await gate.wait()
        return await real(*args, **kwargs)

    monkeypatch.setattr(env.machine.inbox, "put", held)
    return gate


async def test_a_client_id_holds_before_the_item_is_written(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await env.machine_agent()
    gate = _hold_put(env, monkeypatch)
    first = await _send(env, agent.id, "a" * 32)
    assert first["item_id"] is None
    again = await _send(env, agent.id, "a" * 32)
    assert again["invocation_id"] == first["invocation_id"]
    gate.set()
    (item,) = await env.read(agent.id, wait=25)
    assert await _send(env, agent.id, "a" * 32) == {**first, "item_id": item["id"]}
    assert await _messages(env, agent.id) == 1


async def test_a_client_id_holds_across_a_restart_before_the_item(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app stopped before it wrote the item. The router resumes the
    invocation, and a send again before the write makes no second one."""
    agent = await env.machine_agent()
    gate = _hold_put(env, monkeypatch)
    first = await _send(env, agent.id, "a" * 32)
    await env.router.stop()
    await env.router.start(env.ctx)
    again = await _send(env, agent.id, "a" * 32)
    assert again["invocation_id"] == first["invocation_id"]
    gate.set()
    (item,) = await env.read(agent.id, wait=25)
    assert await _send(env, agent.id, "a" * 32) == {**first, "item_id": item["id"]}
    assert await _messages(env, agent.id) == 1


async def test_a_client_id_is_free_after_a_delivery_with_no_item(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await env.machine_agent()
    assert env.machine.inbox is not None

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        msg = "the disk is full"
        raise sqlite3.OperationalError(msg)

    with monkeypatch.context() as patch:
        patch.setattr(env.machine.inbox, "put", broken)
        # The POST returns when the invocation ended with no item.
        await env.api.post(
            f"/api/agents/{agent.id}/chat/messages",
            json={"text": "open the vent", "client_id": "a" * 32},
        )
        assert await _messages(env, agent.id) == 0
    again = await _send(env, agent.id, "a" * 32)
    assert again["item_id"] is not None
    assert await _send(env, agent.id, "a" * 32) == again
    assert await _messages(env, agent.id) == 1


async def test_a_client_id_holds_with_no_limit_of_time(env: Env) -> None:
    agent = await env.machine_agent()
    first = await _send(env, agent.id, "a" * 32)
    # The retention removed the item much later.
    await env.db("DELETE FROM machine_inbox WHERE agent_id = ?", agent.id)
    env.clock.shift = timedelta(days=500)
    assert await _send(env, agent.id, "a" * 32) == first
    assert await _messages(env, agent.id) == 0


@pytest.mark.parametrize("client_id", ["", "a b", "x" * 65, 5, ["a"]])
async def test_a_client_id_is_a_short_name(env: Env, client_id: Any) -> None:
    agent = await env.machine_agent()
    response = await env.api.post(
        f"/api/agents/{agent.id}/chat/messages",
        json={"text": "go", "client_id": client_id},
    )
    assert response.status == 400
    assert (await response.json())["error"]["code"] == "invalid_body"


async def test_a_machine_agent_takes_no_model_choice(env: Env) -> None:
    agent = await env.machine_agent()
    response = await env.api.post(
        f"/api/agents/{agent.id}/machine/messages/post-{'0' * 32}/answer",
        json={"choice": "x"},
    )
    assert response.status == 404
    url = f"/api/agents/{agent.id}/chat/messages"
    for body in (
        {"text": "x", "model": {"provider": "openai", "model": "gpt-5-mini"}},
        {"text": "x", "reasoning_effort": "low"},
    ):
        response = await env.api.post(url, json=body)
        assert response.status == 400
        assert (await response.json())["error"]["code"] == "bad_request"


async def test_a_pin_reply_of_a_machine_agent_becomes_an_item(env: Env) -> None:
    """``POST api/agents/{id}/pins/{pin}/reply`` for a machine agent: the
    reply goes to the inbox; a model choice is refused."""
    agent = await env.machine_agent()
    posted = await env.post(
        agent.id, {"title": "Hall humid", "text": "60 %.", "pin": True}
    )
    assert posted["pin"] is not None
    url = f"/api/agents/{agent.id}/pins/{posted['pin']['id']}/reply"
    model = {"provider": "openai", "model": "gpt-5-mini"}
    response = await env.api.post(url, json={"text": "x", "model": model})
    assert response.status == 400
    assert (await response.json())["error"]["code"] == "bad_request"
    response = await env.api.post(url, json={"text": "Open the vent."})
    assert response.status == 202, await response.text()
    (item,) = await env.read(agent.id, wait=25)
    assert item["kind"] == "message"
    assert item["data"]["text"] == "Open the vent."


# ---------------------------------------------------------------- files


def _contents(files: Files) -> set[str]:
    return {p.name for p in files._root.glob("*/*")}


@pytest.mark.parametrize("limit", ["agent", "install"])
async def test_concurrent_uploads_never_pass_a_limit(env: Env, limit: str) -> None:
    """Uploads at the same time share the room: the bytes on the disk never
    pass the limit of the agent or of the install, also while they run."""
    files = env.machine.files
    assert files is not None
    room = 3 * 1024 * 1024
    files.limits = replace(files.limits, **{f"{limit}_bytes": room})
    block = b"x" * (256 * 1024)
    peak = 0

    async def chunks() -> AsyncIterator[bytes]:
        nonlocal peak
        for _ in range(8):  # 2 MiB for each upload
            yield block
            size = 0
            for p in files._root.glob("*/*"):
                # A refused upload can delete its file between the glob
                # and the stat.
                with contextlib.suppress(FileNotFoundError):
                    size += p.stat().st_size
            peak = max(peak, size)
            await asyncio.sleep(0)

    agents = ["a1"] * 6 if limit == "agent" else [f"a{n}" for n in range(6)]
    results = await asyncio.gather(
        *(files.store(a, "operator", "f.bin", None, chunks()) for a in agents),
        return_exceptions=True,
    )
    refused = [r for r in results if isinstance(r, BaseException)]
    assert refused
    assert all(isinstance(r, FileError) and r.code == "too_large" for r in refused)
    assert 0 < peak <= room
    (row,) = await env.db("SELECT COALESCE(SUM(size), 0) AS n FROM machine_files")
    assert row["n"] <= room
    assert len(_contents(files)) == len(results) - len(refused)
    # The refused uploads gave their room back.
    assert files._writing == {}

    async def small() -> AsyncIterator[bytes]:
        yield b"abc"

    stored = await files.store("a1", "operator", "s.txt", None, small())
    assert stored["size"] == 3


async def test_a_deleted_agent_keeps_its_files_until_its_rows_go(env: Env) -> None:
    """The file prune leaves the files of a deleted agent: a restore finds
    them. The content goes after the retention deleted the rows."""
    agent = await env.machine_agent()
    files = env.machine.files
    assert files is not None
    status, upload = await env.call(agent.id, "POST", "/files?name=a.txt", data=b"abc")
    assert status == 201, upload
    await env.post(agent.id, {"text": "See this.", "attachments": [upload["id"]]})
    await env.h.db.run(
        lambda c: c.execute(
            "UPDATE agents SET deleted_at = '2026-01-01' WHERE id = ?", (agent.id,)
        )
    )
    assert await files.prune() == 0
    assert (await files.get(agent.id, upload["id"])).path.read_bytes() == b"abc"

    await env.h.db.run(lambda c: prune_machine_batch(c, agent.id, limit=100))
    assert await files.prune() == 1
    row = await env.h.db.run(
        lambda c: c.execute(
            "SELECT deleted FROM retention_runs WHERE job='files'"
        ).fetchone()
    )
    assert json.loads(row[0]) == {"machine_files": 0, "orphan_files": 1}
    assert _contents(files) == set()


async def test_an_operator_file_goes_with_its_item(env: Env) -> None:
    """The file of an operator message stays with the inbox item and goes
    after the retention deleted the item."""
    agent = await env.machine_agent()
    files = env.machine.files
    assert files is not None

    async def content() -> AsyncIterator[bytes]:
        yield b"plan"

    stored = await files.store(agent.id, "operator", "plan.txt", None, content())
    sent = await env.chat.send(
        agent.id, "See this.", person=None, machine={"attachments": [stored["id"]]}
    )
    (item,) = await env.read(agent.id, wait=25)
    assert item["id"] == sent["item_id"]
    await env.ack(agent.id, item["id"])
    files.now = lambda: datetime.now(UTC) + timedelta(days=100)
    assert await files.prune() == 0
    await env.db("DELETE FROM machine_inbox WHERE agent_id = ?", agent.id)
    assert await files.prune() == 1
    assert _contents(files) == set()


async def test_the_prune_never_takes_the_content_of_a_running_upload(
    env: Env,
) -> None:
    files = env.machine.files
    assert files is not None
    orphan = files._path("gone", "0" * 32)
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"old")
    removed: list[int] = []

    async def chunks() -> AsyncIterator[bytes]:
        yield b"one"
        removed.append(await files.prune())
        yield b"two"

    stored = await files.store("a1", "operator", "f.txt", None, chunks())
    # The upkeep of the component also prunes once at its start, so it can
    # take the orphan before this prune runs.
    assert len(removed) == 1
    assert removed[0] in (0, 1)
    assert not orphan.exists()
    assert (await files.get("a1", stored["id"])).path.read_bytes() == b"onetwo"


# ---------------------------------------------------------------- scope


async def test_an_agent_never_reaches_the_records_of_another(env: Env) -> None:
    owner = await env.machine_agent()
    other = await env.machine_agent()
    message = await env.post(owner.id, {"text": "mine"})
    question = await env.post(
        owner.id,
        {
            "title": "Q",
            "text": "x",
            "choices": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}],
        },
    )
    await wait_until(lambda: len(env.notifier.notices) == 1)
    await env.submit(_chat(owner.id, "for the owner"))
    (item,) = await env.read(owner.id, wait=25, lease=30)
    status, upload = await env.call(owner.id, "POST", "/files?name=a.txt", data=b"abc")
    assert status == 201, upload

    for method, path, body in (
        ("GET", f"/messages/{message['id']}", None),
        ("PATCH", f"/messages/{message['id']}", {"append": "x"}),
        ("POST", f"/messages/{message['id']}/pin", {"title": "T"}),
        ("DELETE", f"/messages/{question['id']}/question", None),
        ("DELETE", f"/pins/{question['pin']['id']}", None),
        ("GET", f"/inbox/{item['id']}", None),
        ("POST", f"/inbox/{item['id']}/lease", {"seconds": 60}),
        ("POST", f"/inbox/{item['id']}/result", {"result": 1}),
        ("GET", f"/files/{upload['id']}", None),
        ("GET", f"/inbox/{item['id']}/files/{upload['id']}", None),
    ):
        status, found = await env.call(other.id, method, path, body)
        assert status == 404, (method, path, found)
    status, found = await env.call(
        other.id, "POST", "/inbox/ack", {"ids": [item["id"]]}
    )
    assert found["acked"] == []
    assert await env.read(other.id) == []
    status, found = await env.call(other.id, "GET", "/pins")
    assert found["pins"] == []
    # A reply to the message of another agent is refused and sends no
    # notice.
    status, found = await env.call(
        other.id,
        "POST",
        "/messages",
        {"text": "x", "title": "T", "notify": "normal", "in_reply_to": message["id"]},
    )
    assert (status, found["error"]["code"]) == (404, "not_found"), found
    await asyncio.sleep(0.1)
    assert len(env.notifier.notices) == 1
    # The records of the owner did not change.
    status, found = await env.call(owner.id, "GET", f"/inbox/{item['id']}")
    assert (found["state"], found["attempt"]) == ("leased", 1)


async def test_the_management_routes_refuse_other_kinds(env: Env) -> None:
    with other_kind() as kind:
        agent = await env.h.agent(kind=kind)
        for path in ("chat", "inbox", "options"):
            response = await env.api.get(f"/api/agents/{agent.id}/machine/{path}")
            assert response.status == 404
            assert (await response.json())["error"]["code"] == "not_found"


# ---------------------------------------------------------------- AG-UI gone


async def test_the_agui_path_is_gone(env: Env) -> None:
    agent = await env.machine_agent()
    before = len(env.fake.writes())
    status, body = await env.call(
        agent.id, "PUT", "/ports/chat", {"port": 8080, "mode": "agui"}
    )
    assert (status, body["error"]["code"]) == (400, "bad_request")
    assert "/inbox" in body["error"]["message"]
    for path in ("/ui/events", "/ui/thread"):
        status, body = await env.call(agent.id, "POST", path, {})
        # The channel answers not_supported with 404 (section 4.2).
        assert (status, body["error"]["code"]) == (404, "not_supported")
    assert len(env.fake.writes()) == before


async def test_ports_refuse_bad_declarations(env: Env) -> None:
    agent = await env.machine_agent()
    before = len(env.fake.writes())
    for bad in (
        {"port": 3180, "mode": "mcp"},
        {"port": 80, "mode": "mcp"},
        {"port": 8080, "mode": "mcp", "path": "no-slash"},
        {"port": 8080, "mode": "mcp", "extra": 1},
        {"port": True, "mode": "mcp"},
    ):
        status, body = await env.call(agent.id, "PUT", "/ports/x", bad)
        assert (status, body["error"]["code"]) == (400, "bad_request"), bad
    assert len(env.fake.writes()) == before


def test_the_allowlist_removes_but_never_adds_an_agui_device() -> None:
    config = MachineConfig()
    paths = paths_for(config, "hagent-abc")
    device = {
        "type": "proxy",
        "bind": "host",
        "listen": f"unix:{paths.channel_dir}/port-agui.sock",
        "connect": "tcp:127.0.0.1:8080",
    }
    with pytest.raises(ForbiddenConfigError):
        check_patch({"devices": {"hagent-port-agui": device}}, paths, config)
    body = {
        "name": paths.machine,
        "type": "container",
        "source": {"type": "image", "fingerprint": TEST_IMAGE},
        "profiles": [],
        "config": {},
        "devices": {"hagent-port-agui": device},
    }
    with pytest.raises(ForbiddenConfigError):
        check_create(cast("Any", body), paths, config, TEST_IMAGE)


async def test_the_chat_route_takes_the_machine_fields(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``POST api/agents/{id}/chat/messages`` for a machine agent: the
    options, the quoted message and the refusals (docs/api.md)."""
    agent = await env.machine_agent()
    declaration = {
        "options": [{"key": "dry", "type": "toggle", "label": "Dry run"}],
    }
    status, _ = await env.call(agent.id, "PUT", "/messages/options", declaration)
    assert status == 200
    quoted = await env.post(agent.id, {"text": "The hall is at 19 C."})
    url = f"/api/agents/{agent.id}/chat/messages"
    response = await env.api.post(
        url,
        json={"text": "Why?", "options": {"dry": True}, "in_reply_to": quoted["id"]},
    )
    assert response.status == 202, await response.text()
    sent = await response.json()
    assert sent["options"] == {"dry": True}
    (item,) = await env.read(agent.id, wait=25)
    assert item["id"] == sent["item_id"]
    assert item["data"]["in_reply_to"]["id"] == quoted["id"]
    assert item["data"]["in_reply_to"]["quote"] == "The hall is at 19 C."

    model = {"provider": "openai", "model": "gpt-5-mini"}
    response = await env.api.post(url, json={"text": "x", "model": model})
    assert response.status == 400
    assert (await response.json())["error"]["code"] == "bad_request"
    response = await env.api.post(url, json={"text": "x", "options": {"dry": 1}})
    assert response.status == 400
    assert (await response.json())["error"]["code"] == "invalid_options"

    # A full inbox refuses the message with 409.
    monkeypatch.setattr(inbox_rows, "MAX_WAITING_ITEMS", 1)
    await env.submit(_chat(agent.id, "fills the inbox"))
    response = await env.api.post(url, json={"text": "one too many"})
    assert response.status == 409, await response.text()
    assert (await response.json())["error"]["code"] == "inbox_full"


@pytest.mark.parametrize("edit", ["none", "stopped", "running"])
async def test_the_next_start_removes_an_old_agui_device(
    env: Env, edit: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A machine of an earlier release has a ``hagent-port-agui`` device.
    The next start of the machine removes it; the other devices stay."""
    agent = await env.machine_agent()
    paths = env.machine._machines().paths(agent.id)
    instance = env.fake.instances[paths.machine]
    devices = instance["devices"]
    before = set(devices)
    channel = env.sock(agent.id).parent
    devices["hagent-port-agui"] = {
        "type": "proxy",
        "bind": "host",
        "listen": f"unix:{channel}/port-agui.sock",
        "connect": "tcp:127.0.0.1:8700",
    }
    reset = f"machine {paths.machine} got the present /hagent mounts"
    if edit == "running":
        instance["config"]["raw.lxc"] = paths.former_raw_lxc().rstrip()
        starts = env.fake.starts
        await env.machine.ensure(agent.id)
        assert env.fake.starts == starts
        assert instance["config"]["raw.lxc"] == paths.former_raw_lxc().rstrip()
        assert reset not in caplog.text
        assert (await env.call(agent.id, "GET", "/self"))[0] == 200
    await env.machine.halt(agent.id)
    if edit == "stopped":
        instance["config"]["raw.lxc"] = "lxc.uts.name = custom\n"
    await env.machine.ensure(agent.id)
    await env.machine.ensure(agent.id)
    assert instance["status"] == "Running"
    assert "raw.lxc" not in instance["config"]
    assert set(instance["devices"]) == before
    assert caplog.text.count(reset) == (0 if edit == "none" else 1)


async def test_hour_of_text_posts(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    agent = await env.machine_agent()
    monkeypatch.setattr(messages, "MAX_TEXTS_PER_HOUR", 2, raising=False)
    await env.post(agent.id, {"text": "first"})
    await env.post(agent.id, {"draft": True})
    status, body = await env.call(agent.id, "POST", "/messages", {"text": "third"})
    assert (status, body.get("error", {}).get("code")) == (429, "rate_limited")
    env.clock.shift += timedelta(hours=1)
    await env.post(agent.id, {"text": "later"})


async def test_chat_bytes_preserve_pins_and_drafts(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await env.machine_agent()
    monkeypatch.setattr(message_limits, "CHAT_BYTES", 4096, raising=False)
    pinned = await env.post(agent.id, {"pin": True, "title": "Note", "text": "keep"})
    first = await env.post(agent.id, {"text": "old"})
    draft = await env.post(agent.id, {"draft": True})
    newest = await env.post(agent.id, {"text": "recent"})
    status, _ = await env.call(
        agent.id, "PATCH", "/messages/" + draft["id"], {"append": "🎵" * 512}
    )
    assert status == 200
    for post in (pinned, draft, newest):
        assert (await env.call(agent.id, "GET", "/messages/" + post["id"]))[0] == 200
    assert (await env.call(agent.id, "GET", "/messages/" + first["id"]))[0] == 404
    status, _ = await env.call(agent.id, "POST", "/messages", {"text": "large" * 1000})
    assert status == 429


async def test_pin_window_after_unpin(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pin_store, "PINS_PER_HOUR", 1, raising=False)
    agent = await env.machine_agent()
    body = {"pin": True, "title": "Note", "text": "keep"}
    pin = (await env.post(agent.id, body))["pin"]["id"]
    await env.call(agent.id, "DELETE", f"/pins/{pin}")
    status, found = await env.call(agent.id, "POST", "/messages", body)
    assert (status, found.get("error", {}).get("code")) == (429, "rate_limited")
    env.clock.shift += timedelta(hours=1)
    await env.post(agent.id, body)


async def test_chat_page_with_pin_history(env: Env) -> None:
    agent = await env.machine_agent()
    for _ in range(20):
        post = await env.post(agent.id, {"text": "note"})

    def run(c: sqlite3.Connection) -> None:
        c.execute(
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n"
            " WHERE i<100000)"
            " INSERT INTO code_pins(id,agent_id,message_id,title,pinned_at,unpinned_at)"
            " SELECT CAST(i AS TEXT),?,?,'note','2025','2026' FROM n",
            (agent.id, post["id"]),
        )
        page, steps = count_steps(
            c,
            lambda: messages.chat_rows(
                c,
                agent.id,
                after=None,
                before=None,
                limit=20,
                newest_first=True,
                for_agent=False,
            ),
        )
        assert len(page) == 20
        # This page takes about 1,500. A walk over the pins takes over 100,000.
        assert steps < 10_000, steps
        assert not page[0]["pin"]["open"]

    await env.h.db.run(run)


async def _stop(env: Env, agent_id: str, item_id: str) -> tuple[int, Any]:
    """The operator stops the turn of an item through the management API."""
    response = await env.api.post(
        f"/api/agents/{agent_id}/machine/inbox/{item_id}/stop"
    )
    return response.status, await response.json()


async def _entries(env: Env, agent_id: str) -> list[dict[str, Any]]:
    response = await env.api.get(f"/api/agents/{agent_id}/machine/chat")
    assert response.status == 200
    entries: list[dict[str, Any]] = (await response.json())["entries"]
    return entries


async def test_the_operator_stops_the_turn_of_an_item(env: Env) -> None:
    """TASK-293.1: the agent has the item. It ends with the name of the operator, the
    agent sees that on the item route, and no read gives it again."""
    agent = await env.machine_agent()
    handle = await env.submit(_chat(agent.id, "long work"))
    (item,) = await env.read(agent.id, wait=5, lease=30)
    draft = await env.post(
        agent.id, {"text": "I start", "draft": True, "in_reply_to": item["id"]}
    )
    other = await env.post(agent.id, {"text": "Another", "draft": True})
    status, body = await _stop(env, agent.id, item["id"])
    assert status == 200
    assert (body["state"], body["stopped"], body["removed"]) == ("expired", True, False)
    assert body["data"]["ended_by"] == "operator"
    assert body["data"]["ended_by_user"] is None
    assert body["ended_at"]
    result = await _result(handle)
    assert (result.status, result.error_code) == ("cancelled", "inbox_stopped")

    # What an agent with its own program sees.
    _, seen = await env.call(agent.id, "GET", f"/inbox/{item['id']}")
    assert (seen["state"], seen["data"]["ended_by"]) == ("expired", "operator")
    path = f"/inbox/{item['id']}/lease"
    status, refused = await env.call(agent.id, "POST", path, {"seconds": 60})
    assert (status, refused["error"]["code"]) == (409, "conflict")
    env.clock.shift = timedelta(seconds=31)
    assert await env.read(agent.id) == []

    # The draft of the turn ends. Another draft goes on.
    _, listed = await env.call(agent.id, "GET", "/messages")
    states = {m["id"]: m["state"] for m in listed["messages"] if "state" in m}
    assert states[draft["id"]] == "cut"
    assert states[other["id"]] == "draft"
    (entry,) = [e for e in await _entries(env, agent.id) if e.get("id") == item["id"]]
    assert (entry["stopped"], entry["removed"], entry["failed"]) == (True, False, False)


async def test_only_an_item_that_the_agent_has_can_stop(env: Env) -> None:
    agent = await env.machine_agent()
    other = await env.machine_agent(name="Other")
    await env.submit(_chat(agent.id, "hello"))
    (item,) = await _waiting(env, agent.id)
    assert (item["state"], item["stoppable"]) == ("queued", False)
    for owner, ident, wanted in (
        (agent.id, item["id"], (409, "conflict")),
        (agent.id, "inbox-999", (404, "not_found")),
        (other.id, item["id"], (404, "not_found")),
    ):
        status, body = await _stop(env, owner, ident)
        assert (status, body["error"]["code"]) == wanted
    await env.read(agent.id)
    assert (await _items(env, agent.id))[0]["stoppable"]
    await env.ack(agent.id, item["id"])
    assert (await _stop(env, agent.id, item["id"]))[0] == 409
    (shown,) = await _items(env, agent.id, "?state=ended")
    assert (shown["state"], shown["stopped"]) == ("acked", False)


async def test_the_caller_of_a_stopped_invocation_gets_its_fallback(env: Env) -> None:
    agent = await env.machine_agent()
    handle = await env.submit(InvocationRequest(agent.id, "invoke", text="Is it on?"))
    (item,) = await env.read(agent.id, wait=5)
    assert (await _stop(env, agent.id, item["id"]))[0] == 200
    result = await _result(handle)
    assert result.fallback_reason == "runtime_unavailable"
    assert "inbox_stopped: the operator stopped the turn" in (result.error or "")
    path = f"/inbox/{item['id']}/result"
    status, body = await env.call(agent.id, "POST", path, {"result": {"on": True}})
    assert (status, body["error"]["code"]) == (409, "expired")


@pytest.mark.parametrize("kind", ["wake", "answer", "request_decision", "shutdown"])
async def test_each_kind_of_item_can_stop(env: Env, kind: str) -> None:
    """The agent got it, so nothing is lost that the app cannot send again."""
    agent = await env.machine_agent()
    inbox = env.machine.inbox
    assert inbox is not None
    put = await inbox.put(agent.id, kind, "app", "A change", {})
    assert put.item is not None
    await env.read(agent.id)
    assert (await _stop(env, agent.id, put.item.id))[0] == 200


async def test_a_stopped_item_names_the_person(env: Env) -> None:
    agent = await env.machine_agent()
    inbox = env.machine.inbox
    assert inbox is not None
    assert env.machine.messages is not None
    put = await inbox.put(agent.id, "peer", "peer", "x", {"text": "Hi"})
    assert put.item is not None
    await env.read(agent.id)
    await env.machine.messages.stop_turn(agent.id, put.item.id, Person("user-1", "Ada"))
    _, seen = await env.call(agent.id, "GET", f"/inbox/{put.item.id}")
    assert seen["data"]["ended_by_user"] == {"id": "user-1", "name": "Ada"}


# --------------------------------------------- a stop and an answer together


async def test_after_a_stop_no_linked_message_arrives(env: Env) -> None:
    """The agent did not see the stop yet: its draft and its answer are too late."""
    agent = await env.machine_agent()
    handle = await env.submit(_chat(agent.id, "long work"))
    (item,) = await env.read(agent.id, wait=5, lease=30)
    draft = await env.post(
        agent.id, {"text": "I start", "draft": True, "in_reply_to": item["id"]}
    )
    _, body = await _stop(env, agent.id, item["id"])
    assert body["answered"] is False
    await _result(handle)
    for late in (
        {"text": "Late", "in_reply_to": item["id"]},
        {"text": "Late", "started_by": item["id"]},
        {"text": "Late", "draft": True, "in_reply_to": item["id"]},
    ):
        status, refused = await env.call(agent.id, "POST", "/messages", late)
        assert (status, refused["error"]["code"]) == (409, "stopped")
    path = f"/messages/{draft['id']}"
    end = {"text": "Late", "final": True}
    status, refused = await env.call(agent.id, "PATCH", path, end)
    assert (status, refused["error"]["code"]) == (409, "conflict")
    _, listed = await env.call(agent.id, "GET", "/messages")
    assert "Late" not in str(listed)
    # A message that names no item is not of the turn.
    status, _ = await env.call(agent.id, "POST", "/messages", {"text": "Other"})
    assert status == 201


async def test_a_stop_after_the_answer_says_so(env: Env) -> None:
    """The model can answer in the middle of its turn, so the rest can still stop."""
    agent = await env.machine_agent()
    await env.submit(_chat(agent.id, "long work"))
    (item,) = await env.read(agent.id, wait=5, lease=30)
    await env.post(agent.id, {"text": "It is on.", "in_reply_to": item["id"]})
    status, body = await _stop(env, agent.id, item["id"])
    assert (status, body["stopped"], body["answered"]) == (200, True, True)
    (entry,) = [e for e in await _entries(env, agent.id) if e.get("id") == item["id"]]
    assert (entry["stopped"], entry["answered"]) == (True, True)


async def test_a_stop_and_an_answer_at_the_same_time(env: Env) -> None:
    """Each order is right, but never a stop without a word about an answer."""
    agent = await env.machine_agent()
    for _ in range(8):
        await env.submit(_chat(agent.id, "work"))
        (item,) = await env.read(agent.id, wait=5, lease=30)
        answer = {"text": "Yes.", "in_reply_to": item["id"]}
        (_, stopped), (status, _) = await asyncio.gather(
            _stop(env, agent.id, item["id"]),
            env.call(agent.id, "POST", "/messages", answer),
        )
        assert status in {201, 409}
        assert stopped["answered"] is (status == 201)


async def test_the_ack_of_a_stopped_item_confirms_the_end(env: Env) -> None:
    """An older program does not look for a stop. So the app knows about the end of
    the turn only from the agent."""
    agent = await env.machine_agent()
    await env.submit(_chat(agent.id, "long work"))
    (item,) = await env.read(agent.id, wait=5, lease=30)
    _, body = await _stop(env, agent.id, item["id"])
    assert (body["stopped"], body["stop_confirmed"]) == (True, False)
    _, acked = await env.call(agent.id, "POST", "/inbox/ack", {"ids": [item["id"]]})
    assert (acked["acked"], acked["refused"]) == ([item["id"]], [])
    (shown,) = await _items(env, agent.id, "?state=ended")
    assert (shown["state"], shown["stop_confirmed"]) == ("expired", True)
    (entry,) = [e for e in await _entries(env, agent.id) if e.get("id") == item["id"]]
    assert entry["stop_confirmed"] is True


async def test_a_message_with_the_same_key_arrives_once(env: Env) -> None:
    """The response of the first post got lost, so the agent posts again."""
    agent = await env.machine_agent()
    other = await env.machine_agent(name="Other")
    body = {"text": "Done.", "key": "work:0001-aa"}
    first = await env.post(agent.id, body)
    status, again = await env.call(agent.id, "POST", "/messages", body)
    assert (status, again["id"]) == (200, first["id"])
    assert (await env.post(other.id, body))["id"] != first["id"]
    _, listed = await env.call(agent.id, "GET", "/messages")
    assert len(listed["messages"]) == 1
    for wrong in ({"key": ""}, {"key": 5}, {"key": "x" * 201}):
        status, _ = await env.call(
            agent.id, "POST", "/messages", {"text": "a", **wrong}
        )
        assert status == 400
    draft = {"text": "a", "draft": True, "key": "k"}
    assert (await env.call(agent.id, "POST", "/messages", draft))[0] == 400


async def test_result_checks_share_the_database_with_other_agents(env: Env) -> None:
    first = await env.machine_agent()
    other = await env.machine_agent(name="Other")
    schema = {"type": "array", "items": {"type": "integer"}}
    inbox = env.machine.inbox
    assert inbox is not None
    await inbox.put(first.id, "invocation", "invoke", "Test", {"result_schema": schema})
    (item,) = await env.read(first.id, wait=25, lease=300)
    values = [1] * 97999 + ["end"]
    started = asyncio.Event()
    loop = asyncio.get_running_loop()
    checkers: set[int] = set()

    def check(row: inbox_rows.Item, value: Any) -> str | None:
        checkers.add(threading.get_ident())
        loop.call_soon_threadsafe(started.set)
        return item_result_problem(row, value)

    async def refused() -> None:
        with pytest.raises(inbox_rows.InboxError) as err:
            await inbox.result(first.id, item["id"], values, check)
        assert err.value.code == "bad_request"

    tasks = [asyncio.create_task(refused()) for _ in range(2)]
    await started.wait()
    await env.submit(_chat(other.id, "Hello"))
    await asyncio.gather(*tasks)
    # No check runs on the thread of the database.
    assert await env.h.db.run(lambda _: threading.get_ident()) not in checkers
    status, body = await env.call(first.id, "GET", f"/inbox/{item['id']}")
    assert status == 200 and body["state"] == "leased"


async def test_full_chat_page_cost_and_cursor(env: Env) -> None:
    agent = await env.machine_agent()
    stamp = datetime.now(UTC).isoformat()

    def fill(conn: sqlite3.Connection) -> None:
        conn.executescript("""
        CREATE TEMP TABLE numbers AS WITH RECURSIVE series(n) AS
        (VALUES(1) UNION ALL SELECT n+1 FROM series WHERE n<20000)
        SELECT n FROM series;
        """)
        conn.execute(
            "INSERT INTO code_chat_posts(id,agent_id,origin,text,created_at)"
            " SELECT printf('%032x',n),?,'code','test',? FROM numbers",
            (agent.id, stamp),
        )
        conn.execute(
            "INSERT INTO machine_messages(id,agent_id,kind,state,started_by,"
            " created_at,updated_at) SELECT id,agent_id,'text','final','agent',"
            "created_at,created_at FROM code_chat_posts"
        )
        conn.execute(
            "INSERT INTO machine_inbox(agent_id,kind,cause,cause_text,state,"
            "trace_id,span_id,data,created_at,updated_at) SELECT ?,"
            "'message','operator','Test','acked',"
            "printf('%032x',n),'abc','{}',?,? FROM numbers",
            (agent.id, stamp, stamp),
        )

    await env.h.db.run(fill)
    before = (stamp, "post-" + f"{26:032x}")
    page, steps = await env.h.db.run(
        lambda c: count_steps(c, lambda: chat_entries(c, agent.id, before, 50))
    )
    assert [r["role"] for r in page["entries"]] == ["agent"] * 25 + ["operator"] * 25
    # This page takes about 4,000. Without one of its two indexes, it takes over
    # 200,000.
    assert steps < 20_000, steps


async def test_trailing_draft_event(env: Env) -> None:
    agent = await env.machine_agent()
    draft = await env.post(agent.id, {"draft": True, "text": "test"})
    messages = env.machine.messages
    assert messages is not None
    events = asyncio.Event()

    def changed(_agent_id: str, action: str) -> None:
        if action == "draft":
            events.set()

    messages._publish = changed
    # The clock stands still, so the second part is inside the window of one
    # second on a host of any speed.
    moment = env.clock()
    messages.now = lambda: moment
    for part in ("a", "b"):
        status, _ = await env.call(
            agent.id, "PATCH", f"/messages/{draft['id']}", {"append": part}
        )
        assert status == 200
        if part == "a":
            assert events.is_set()
            events.clear()
    assert not events.is_set()
    # The trailing event comes after one second. The limit guards against a hang.
    await asyncio.wait_for(events.wait(), WAIT_SECONDS)


async def test_result_checks_admit_another_agent(env: Env) -> None:
    inbox = env.machine.inbox
    assert inbox is not None
    first = await env.machine_agent()
    other = await env.machine_agent(name="Other")
    for agent in (first, other):
        await inbox.put(agent.id, "invocation", "invoke", "Test", {})
    (one,) = await env.read(first.id, wait=25)
    (two,) = await env.read(other.id, wait=25)
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release = threading.Event()

    def pause(_row: inbox_rows.Item, _value: Any) -> str:
        loop.call_soon_threadsafe(started.set)
        release.wait(timeout=WAIT_SECONDS)
        return "no"

    async def refused() -> None:
        with pytest.raises(inbox_rows.InboxError):
            await inbox.result(first.id, one["id"], [1] * 98000, pause)

    calls = [asyncio.create_task(refused()) for _ in range(3)]
    await started.wait()
    try:
        async with asyncio.timeout(WAIT_SECONDS):
            result = await inbox.result(
                other.id, two["id"], [1, 2], lambda _r, _v: None
            )
            assert result.state == "acked"
    finally:
        release.set()
        await asyncio.gather(*calls)


async def test_the_news_of_the_origin_reach_the_inbox(env: Env) -> None:
    """The parts that the app gives to ``origin_news.py`` (TASK-299.2)."""
    agent = await env.machine_agent()
    env.machine.secrets = lambda: ["sk-of-the-app"]
    env.machine.owner = lambda _agent, branch: {"program": branch}
    repos = env.machine.repos
    assert repos is not None
    assert repos.news is not None
    desk = repos.news._desk
    event = {
        "event": "origin_moved",
        "repository": "work",
        "title": desk.clean("Use sk-of-the-app"),
        **(desk.owner(agent.id, "x") or {}),
    }
    assert await desk.tell(agent.id, event)
    _status, box = await env.call(agent.id, "GET", "/inbox")
    (item,) = [i for i in box["items"] if i["kind"] == "wake"]
    assert (item["cause"], item["data"]) == ("app", event)
    assert (event["title"], event["program"]) == ("Use [redacted]", "x")
