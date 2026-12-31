"""The chat screen API (task-23, task-33: one chat for each agent).

Each test runs real chat turns: the router, the turn runner, the tool
executor and FakeHA, with a scripted model. No test needs a live HA or a
provider API.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.app import App, AppContext, default_components
from hagent_app.chat import ChatComponent
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.link.protocol import LinkError, parse_invoke
from hagent_app.router import RouterComponent
from helpers.fake_ha import FakeHA
from helpers.router import make_router
from helpers.tools import Harness, harness

SECRET = "sk-live-secret-value"
CONTROL_KITCHEN = {"tools__ha": {"level": "control", "scope": {"areas": ["kitchen"]}}}


@dataclass
class Base:
    """The tool harness of the chat tests."""

    h: Harness
    ctx: AppContext

    @property
    def ha(self) -> FakeHA:
        return self.h.ha


@dataclass
class NoModels:
    """The model factory of the env: the chat routes build no model. A test
    checks that ``agents`` stays empty."""

    agents: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class Env:
    """The chat routes and the router, with the code harness bound
    (``helpers.router``). TASK-255.3 removed the pipeline harness, whose
    turns ran the chat messages of this env: the tests here check the routes,
    the refusals and the timeline queries. ``test_code_chat.py`` runs the
    turns of a code agent."""

    a: Base
    models: NoModels
    router: RouterComponent
    client: TestClient[Any, Any]

    async def agent(self, **changes: Any) -> Agent:
        agent = await self.a.h.agent(**{**CONTROL_KITCHEN, **changes})
        self.a.h.reset()
        return agent

    def url(self, agent_id: str, path: str = "") -> str:
        return f"/api/agents/{agent_id}/chat{path}"

    async def get(self, path: str, **headers: str) -> tuple[int, Any]:
        resp = await self.client.get(path, headers=headers)
        return resp.status, await resp.json()

    async def post(
        self, path: str, body: Any = None, **headers: str
    ) -> tuple[int, Any]:
        resp = await self.client.post(path, json=body, headers=headers)
        return resp.status, await resp.json()

    async def page(self, agent: Agent, query: str = "") -> dict[str, Any]:
        status, body = await self.get(self.url(agent.id, f"/timeline{query}"))
        assert status == 200, body
        return dict(body)


@asynccontextmanager
async def chat_env(tmp_path: Path, **options: Any) -> AsyncIterator[Env]:
    async with harness(tmp_path, **options) as h:
        config = Config(ha_url=h.ha.url, ha_token=h.ha.token, data_dir=tmp_path, port=0)
        a = Base(h, AppContext(config, h.db, h.client, h.states, "test"))
        router = make_router()
        chat = ChatComponent(router, secrets=lambda: [SECRET])
        http = HttpServer(host="127.0.0.1", port=0)
        http.add_routes(chat.routes())
        async with TestClient(TestServer(http.make_app())) as client:
            # Before start, the routes answer 503 not_ready.
            resp = await client.get(f"/api/agents/{'a' * 32}/chat/timeline")
            assert resp.status == 503
            await router.start(a.ctx)
            await chat.start(a.ctx)
            try:
                yield Env(a, NoModels(), router, client)
            finally:
                await chat.stop()
                await router.stop()


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with chat_env(tmp_path) as value:
        yield value


# ------------------------------------------------------------ refusals


async def test_off_agent_refuses_chat(env: Env) -> None:
    agent = await env.agent()
    await env.a.h.agents.set_enabled(agent.id, False)
    status, data = await env.post(env.url(agent.id, "/messages"), {"text": "hello"})
    assert status == 409
    assert data["error"]["code"] == "agent_off"
    assert data["error"]["message"] == "the agent is turned off"
    # Nothing ran: no invocation.
    rows = await env.a.h.db.run(
        lambda c: c.execute("SELECT COUNT(*) FROM invocations").fetchone()[0]
    )
    assert rows == 0
    # The timeline of an off agent stays readable.
    assert (await env.page(agent))["agent_enabled"] is False


async def test_unknown_agent_and_bad_requests(env: Env) -> None:
    missing = "0" * 32
    status, body = await env.get(env.url(missing, "/timeline"))
    assert status == 404
    assert body["error"]["code"] == "agent_not_found"
    status, _ = await env.post(env.url(missing, "/messages"), {"text": "hello"})
    assert status == 404
    agent = await env.agent()
    url = env.url(agent.id, "/messages")
    for body in (
        {},
        {"text": ""},
        {"text": "   "},
        {"text": 3},
        [],
        {"text": "x" * 8001},
    ):
        status, data = await env.post(url, body)
        assert status == 400, body
        assert data["error"]["code"] == "invalid_body"
    for query in (
        "limit=0",
        "limit=101",
        "limit=x",
        "limit=-1",
        "before=x",
        "before=-1",
        "before=" + "9" * 19,
        # A cursor that names no invocation of this agent.
        "before=999999",
    ):
        status, data = await env.get(env.url(agent.id, f"/timeline?{query}"))
        assert status == 400, query
        assert data["error"]["code"] == "invalid_query"
    # The conversation routes of task-23 are gone, and the review, compaction
    # and epoch routes of the pipeline harness (TASK-255.3).
    for method, path in (
        ("POST", "/review"),
        ("POST", "/compact"),
        ("GET", "/epochs/1"),
        ("GET", "/conversations"),
        ("POST", "/conversations"),
        ("GET", f"/conversations/{'1' * 32}"),
        ("POST", f"/conversations/{'1' * 32}/messages"),
    ):
        resp = await env.client.request(
            method, env.url(agent.id, path), json={"text": "x"}
        )
        assert resp.status in {404, 405}, path


def test_link_refuses_the_chat_source() -> None:
    with pytest.raises(LinkError, match="not allowed"):
        parse_invoke({"agent_id": "a" * 32, "source": "chat", "conversation_id": "c1"})


async def test_default_app_guards_every_chat_route(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """The Ingress guard refuses each chat route from a peer it does not allow."""
    components = default_components()
    config = Config(
        ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path, port=0
    )
    app = App(config, components)
    await app.start()
    try:
        http = components[-1]
        assert isinstance(http, HttpServer)
        base = f"http://127.0.0.1:{http.port}/api/agents/{'a' * 32}/chat"
        routes = [
            ("GET", "/timeline"),
            ("POST", "/messages"),
        ]
        async with aiohttp.ClientSession() as session:
            for method, path in routes:
                async with session.request(
                    method, base + path, json={"text": "hello"}
                ) as resp:
                    assert resp.status == 403, path
                    assert (await resp.json())["error"]["code"] == "forbidden"
    finally:
        await app.stop()
