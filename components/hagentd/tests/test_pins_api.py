"""The pin routes of the management API (TASK-158).

A fake chat stands in for the chat component: it records each message
with its ``reply_to`` reference and returns an invocation ID. The test
client connects from 127.0.0.1, so ``trust_any_peer`` is on for the user
header.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent, AgentService
from hagent_app.agents.definition import AgentDefinition
from hagent_app.chat.component import ChatComponent
from hagent_app.common.people import Person
from hagent_app.http import ChangeEvents, HttpServer
from hagent_app.http.errors import ApiError
from hagent_app.pins.component import PinsComponent
from hagent_app.storage import Database
from hagent_app.tools import ToolContext
from helpers.agents import definition

USER = "e" * 32
SECRET = "sk-secret-value-123"


@dataclass
class FakeChat:
    """Records each chat message. ``off`` refuses it as an agent that is
    turned off."""

    sent: list[tuple[str, str, dict[str, Any] | None]] = field(default_factory=list)
    off: bool = False

    async def send(
        self,
        agent_id: str,
        text: str,
        *,
        person: Person | None,
        reply_to: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        assert person is None
        if self.off:
            raise ApiError(409, "agent_off", "the agent is turned off")
        self.sent.append((agent_id, text, reply_to))
        return {"invocation_id": uuid.uuid4().hex}

    def secrets(self) -> list[str]:
        return [SECRET]


@dataclass
class Env:
    db: Database
    agents: AgentService
    pins: PinsComponent
    chat: FakeChat
    events: list[tuple[str, str, str]]
    client: TestClient[Any, Any]

    async def agent(self, **changes: Any) -> Agent:
        changes.setdefault("kind", "machine")
        changes.setdefault("name", f"Agent {len(await self.agents.list_agents())}")
        data = definition(**changes)
        return await self.agents.create(AgentDefinition.from_json(json.dumps(data)))

    async def pin(self, agent: Agent, text: str, title: str) -> str:
        found = await self.pins.pin(
            ToolContext(agent, invocation_id="inv"),
            message_id=None,
            text=text,
            title=title,
        )
        return str(found["pin_id"])


@asynccontextmanager
async def _env(tmp_path: Path) -> AsyncIterator[Env]:
    db = await Database.open(tmp_path / "hagent.db")
    events = ChangeEvents()
    seen: list[tuple[str, str, str]] = []
    events.subscribe(lambda e: seen.append((e.topic, e.action, e.id)))
    agents = AgentService(db, events)
    chat = FakeChat()
    pins = PinsComponent(cast("ChatComponent", chat), events)
    pins.bind(db)
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(pins.routes())
    try:
        async with TestClient(TestServer(http.make_app())) as client:
            yield Env(db, agents, pins, chat, seen, client)
    finally:
        await db.close()


async def test_reply_and_unpin(tmp_path: Path) -> None:
    async with _env(tmp_path) as env:
        agent = await env.agent(name="Heating")
        pin_id = await env.pin(agent, f"Which room? {SECRET}", "Room order")
        base = f"/api/agents/{agent.id}/pins"

        resp = await env.client.get("/api/pins")
        body = await resp.json()
        assert resp.status == 200
        [item] = body["pins"]
        assert item["agent_name"] == "Heating"
        assert item["title"] == "Room order"
        assert item["reply_count"] == 0
        assert SECRET not in json.dumps(body)
        message_at = item["message"]["at"]

        resp = await env.client.post(
            f"{base}/{pin_id}/reply",
            json={"text": "The hall first.", "unpin": True},
            # A client can set the header: the app records no user from it.
            headers={"X-Remote-User-Id": USER},
        )
        body = await resp.json()
        assert resp.status == 202, body
        assert body["pin"]["open"] is False
        assert body["pin"]["unpinned_by"] == "operator"
        assert body["pin"]["replies"][0]["user_id"] is None
        assert body["pin"]["replies"][0]["invocation_id"] == body["invocation_id"]
        [(agent_id, text, reply_to)] = env.chat.sent
        assert agent_id == agent.id
        assert text == "The hall first."
        assert reply_to is not None
        assert reply_to["pin_id"] == pin_id
        assert reply_to["title"] == "Room order"
        assert reply_to["quote"].startswith("Which room?")
        assert reply_to["unpinned"] is True
        # The time of the pinned message, for the reply line (TASK-161).
        assert reply_to["at"] == message_at
        assert ("pins", "unpinned", agent.id) in env.events

        resp = await env.client.get("/api/pins")
        assert (await resp.json())["pins"] == []
        resp = await env.client.get(f"{base}?state=all")
        [item] = (await resp.json())["pins"]
        assert item["reply_count"] == 1


async def test_reply_keeps_the_pin_and_unpin_route(tmp_path: Path) -> None:
    async with _env(tmp_path) as env:
        agent = await env.agent()
        pin_id = await env.pin(agent, "Q?", "Q")
        base = f"/api/agents/{agent.id}/pins"
        resp = await env.client.post(f"{base}/{pin_id}/reply", json={"text": "A"})
        body = await resp.json()
        assert resp.status == 202
        assert body["pin"]["open"] is True
        # The UI has no login: the app records no user.
        assert body["pin"]["replies"][0]["user_id"] is None
        resp = await env.client.post(f"{base}/{pin_id}/unpin")
        body = await resp.json()
        assert resp.status == 200
        assert body["open"] is False
        assert body["unpinned_by"] == "operator"
        # A second unpin changes nothing.
        resp = await env.client.post(f"{base}/{pin_id}/unpin")
        assert resp.status == 200


async def test_a_pin_of_another_agent_is_not_found(tmp_path: Path) -> None:
    async with _env(tmp_path) as env:
        owner = await env.agent()
        other = await env.agent()
        pin_id = await env.pin(owner, "Q?", "Q")
        base = f"/api/agents/{other.id}/pins/{pin_id}"
        resp = await env.client.post(f"{base}/reply", json={"text": "A"})
        assert resp.status == 404
        assert (await resp.json())["error"]["code"] == "pin_not_found"
        resp = await env.client.post(f"{base}/unpin")
        assert resp.status == 404
        assert env.chat.sent == []
        resp = await env.client.get(f"/api/agents/{other.id}/pins")
        assert (await resp.json())["pins"] == []


async def test_a_refused_reply_stores_nothing(tmp_path: Path) -> None:
    async with _env(tmp_path) as env:
        agent = await env.agent()
        pin_id = await env.pin(agent, "Q?", "Q")
        env.chat.off = True
        resp = await env.client.post(
            f"/api/agents/{agent.id}/pins/{pin_id}/reply",
            json={"text": "A", "unpin": True},
        )
        assert resp.status == 409
        found = await env.db.run(
            lambda c: c.execute("SELECT COUNT(*) FROM code_pin_replies").fetchone()[0]
        )
        assert found == 0
        resp = await env.client.get(f"/api/agents/{agent.id}/pins")
        assert (await resp.json())["pins"][0]["open"] is True


async def test_bad_requests(tmp_path: Path) -> None:
    async with _env(tmp_path) as env:
        agent = await env.agent()
        pin_id = await env.pin(agent, "Q?", "Q")
        base = f"/api/agents/{agent.id}/pins"
        bodies: list[Any] = [{"text": ""}, {"text": "A", "unpin": "yes"}, []]
        for body in bodies:
            resp = await env.client.post(f"{base}/{pin_id}/reply", json=body)
            assert resp.status == 400
        resp = await env.client.get(f"{base}?state=closed")
        assert resp.status == 400
        resp = await env.client.get(f"/api/agents/{'9' * 32}/pins")
        assert resp.status == 404
