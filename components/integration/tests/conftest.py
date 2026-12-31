"""Fixtures for the hagent integration tests.

``FakeApp`` is a fake hagent app. It serves the link WebSocket on
127.0.0.1, checks the secret, and sends the example messages of
``docs/link-messages.json``. No test needs a live HA instance or the real
app.
"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from aiohttp import WSMsgType, web
from custom_components.hagent.const import CONF_SECRET, DOMAIN, LINK_PATH
from custom_components.hagent.runtime import HagentRuntime
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from .world import World

FIXTURE = Path(__file__).resolve().parents[3] / "docs" / "link-messages.json"
SECRET = "test-secret-0123456789abcdefghijklmnopqrstuvwxyz"
# The limit of a wait for an event that comes at once. It is long, because a
# slow host needs time. A test that passes does not wait for it.
WAIT_SECONDS = 25.0

type Handler = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]

# The fields of each command in docs/link.md. The fake app records each
# command with another field, so that a misnamed field fails the test.
COMMAND_FIELDS = {
    "invoke": {
        "type",
        "id",
        "agent_id",
        "source",
        "text",
        "data",
        "conversation_id",
        "result_schema",
        "attachments",
        "caller",
        "wait",
        "timeout",
        "on_timeout",
        "inbox",
        "result_key",
    },
    "cancel": {"type", "id", "invocation_id"},
    "set_enabled": {"type", "id", "agent_id", "enabled"},
    "ping": {"type", "id"},
    "input": {
        "type",
        "id",
        "agent_id",
        "key",
        "value",
        "user_id",
        "user_name",
        "context_id",
        "unit",
    },
    "radio_records": {"type", "id", "source", "scanners"},
    "output_image": {"type", "id", "agent_id", "key", "sha256"},
}
# The messages of the integration that get no response.
ONE_WAY_FIELDS = {
    "output_event_result": {"type", "id", "ok", "error"},
    "config_files_result": {"type", "id", "ok", "data", "error"},
    "config_files_state": {"type", "allowed", "boot"},
    "last_reported_result": {"type", "id", "started", "rows", "done"},
}


def messages() -> dict[str, Any]:
    """A fresh copy of the shared example messages."""
    data: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return copy.deepcopy(data)


def agent(**changes: Any) -> dict[str, Any]:
    """An agent snapshot from the shared fixture, with changes."""
    value: dict[str, Any] = messages()["hello"]["agents"][0]
    value.update(changes)
    return value


class FakeApp:
    """A fake hagent app with a scripted link."""

    def __init__(self) -> None:
        self.secret = SECRET
        self.agents: list[dict[str, Any]] = [agent()]
        self.installation_id = "installation-1"
        self.commands: list[dict[str, Any]] = []
        self.bad_commands: list[dict[str, Any]] = []
        self.handlers: dict[str, Handler] = {}
        self.sockets: list[web.WebSocketResponse] = []
        # The one-way messages of the integration.
        self.one_way: list[dict[str, Any]] = []
        # The headers of the last upgrade request.
        self.headers: dict[str, str] = {}
        self.refused = 0
        self.connects = 0
        self._runner: web.AppRunner | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self.port = 0
        # The link revision in the hello (2 adds managed outputs, 4 the
        # inputs, 20 an input on a managed device).
        self.revision = 2
        # Fields that the hello gets on top of the fixture (TASK-138). The
        # value None leaves the field out.
        self.hello_extra: dict[str, Any | None] = {}

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get(LINK_PATH, self._ws)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", self.port)
        await site.start()
        self.port = self._runner.addresses[0][1]

    async def stop(self) -> None:
        await self.drop()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def drop(self) -> None:
        """Close every link connection."""
        for ws in list(self.sockets):
            await ws.close()

    async def push(self, message: dict[str, Any]) -> None:
        """Send a message to every connected client."""
        for ws in list(self.sockets):
            await ws.send_json(message)

    async def _ws(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.secret}":
            self.refused += 1
            return web.json_response({"error": {"code": "unauthorized"}}, status=401)
        self.headers = dict(request.headers)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.connects += 1
        self.sockets.append(ws)
        hello = messages()["hello"]
        hello["installation_id"] = self.installation_id
        hello["revision"] = self.revision
        hello["agents"] = copy.deepcopy(self.agents)
        for key, value in self.hello_extra.items():
            if value is None:
                hello.pop(key, None)  # An older app: no such field.
            else:
                hello[key] = copy.deepcopy(value)
        await ws.send_json(hello)
        try:
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                command = json.loads(msg.data)
                if command.get("type") in ONE_WAY_FIELDS:
                    self.one_way.append(command)
                    if not set(command) <= ONE_WAY_FIELDS[command["type"]]:
                        self.bad_commands.append(command)
                    continue
                self.commands.append(command)
                allowed = COMMAND_FIELDS.get(command.get("type"), set())
                if not set(command) <= allowed:
                    self.bad_commands.append(command)
                task = asyncio.get_running_loop().create_task(self._answer(ws, command))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        finally:
            self.sockets.remove(ws)
        return ws

    async def _answer(self, ws: web.WebSocketResponse, command: dict[str, Any]) -> None:
        handler = self.handlers.get(command["type"])
        if handler is None and command["type"] == "radio_records":
            reply = messages()["radio_records_response"]
        elif handler is None:
            reply = messages()["invoke_response"]
        else:
            reply = await handler(command)
        reply["id"] = command["id"]
        if not ws.closed:
            await ws.send_json(reply)


def end_workers(executor: ThreadPoolExecutor, timeout: float = WAIT_SECONDS) -> None:
    """End the threads of an executor, and wait for them.

    One thread wakes the next one at the end. The shutdown of HA interrupts
    each thread that needs more than a part of a second. On a slow host, this
    can hit a thread before it wakes the next one, and an idle thread then
    waits without an end. So this wait comes first, and it interrupts nothing.
    A thread that still runs after ``timeout`` stays, and the check of the test
    framework finds it.
    """
    ThreadPoolExecutor.shutdown(executor, wait=False, cancel_futures=True)
    deadline = time.monotonic() + timeout
    for thread in list(executor._threads):
        thread.join(max(0.0, deadline - time.monotonic()))


@pytest.fixture(autouse=True)
async def ended_workers(verify_cleanup: None) -> AsyncIterator[None]:
    """End the threads of the loop after HA stops, and before the test
    framework looks for threads that are left."""
    yield
    executor = getattr(asyncio.get_running_loop(), "_default_executor", None)
    if executor is not None:
        end_workers(executor)


@pytest.fixture(autouse=True)
async def auto_enable_custom_integrations(
    ended_workers: None, hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    """Let HA load the custom integration.

    The conversation component needs the exposed-entities store of the core
    integration, so the fixture sets up the core integration first.
    """
    assert await async_setup_component(hass, "homeassistant", {})


@pytest.fixture
async def fake_app(socket_enabled: None) -> AsyncIterator[FakeApp]:
    """A started fake app on 127.0.0.1. HA tests block sockets by default."""
    app = FakeApp()
    await app.start()
    try:
        yield app
    finally:
        await app.stop()
    assert app.bad_commands == [], "commands with fields that docs/link.md lacks"


def make_entry(app: FakeApp, **data: Any) -> MockConfigEntry:
    values = {
        "host": "127.0.0.1",
        "port": app.port,
        CONF_SECRET: app.secret,
        **data,
    }
    return MockConfigEntry(
        domain=DOMAIN, data=values, unique_id=app.installation_id, title="hagent"
    )


async def setup_entry(
    hass: HomeAssistant, app: FakeApp, **data: Any
) -> MockConfigEntry:
    entry = make_entry(app, **data)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def wait_for(
    hass: HomeAssistant,
    check: Callable[[], bool],
    timeout: float = WAIT_SECONDS,  # noqa: ASYNC109 - a test deadline
) -> None:
    """Wait until ``check`` is true."""
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.01)
            await hass.async_block_till_done()


class LinkWorld(World):
    """The world with a real link to the fake app."""

    def __init__(self, hass: HomeAssistant, app: FakeApp) -> None:
        super().__init__(hass)
        self.app = app

    @property
    def runtime(self) -> HagentRuntime:
        [entry] = self.hass.config_entries.async_entries(DOMAIN)
        found: HagentRuntime = entry.runtime_data
        return found

    async def deliver(self, message: dict[str, Any]) -> None:
        await self.app.push(message)

    async def settle(self, key: str, value: str) -> None:
        def shown() -> bool:
            entity_id = self.entity_id("output", "sensor", key)
            state = None if entity_id is None else self.hass.states.get(entity_id)
            return state is not None and state.state == value

        await wait_for(self.hass, shown)
        await self.hass.async_block_till_done()


@pytest.fixture
async def world(hass: HomeAssistant, fake_app: FakeApp) -> LinkWorld:
    """HA with the integration and a link of revision 23 to the fake app."""
    found = LinkWorld(hass, fake_app)

    async def answer(command: dict[str, Any]) -> dict[str, Any]:
        found.commands.append(command)
        if found.error is not None:
            code, message = found.error
            error = {"code": code, "message": message}
            return {"type": "response", "success": False, "error": error}
        return {"type": "response", "success": True, "data": found.reply}

    fake_app.revision = 23
    fake_app.agents = [agent(outputs=[], inputs=[], devices=[])]
    for kind in ("input", "output_image"):
        fake_app.handlers[kind] = answer
    fake_app.one_way = found.messages
    await setup_entry(hass, fake_app)
    await wait_for(hass, lambda: fake_app.connects == 1)
    return found
