"""The list of chats: the newest message and the unread counts (TASK-267.3)."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from aiohttp.typedefs import Handler
from hagent_app.agents import Agent
from hagent_app.http.server import _error_middleware
from hagent_app.login import Person
from hagent_app.login.sessions import PERSON
from hagent_app.machine import chat_reads
from hagent_app.machine.chats_api import MAX_PREVIEW, ChatsApi, preview
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture

SECRET = "sk-test-0123456789abcdef"
VERSION = 20261225043200


@dataclass
class Box:
    env: Env
    api: TestClient[Any, Any]
    # The people of the sessions. The header of a test request names one.
    people: dict[str, Person]
    events: list[str] = field(default_factory=list)

    async def chats(self, person: str = "") -> dict[str, dict[str, Any]]:
        response = await self.api.get("/api/chats", headers={"X-Test-Person": person})
        body = await response.json()
        assert response.status == 200, body
        assert response.headers["Cache-Control"] == "no-store"
        return {c["agent_id"]: c for c in body["chats"]}

    async def unread(self, agent: Agent, person: str = "") -> int:
        return int((await self.chats(person))[agent.id]["unread"])

    async def read_to(self, agent: Agent) -> int:
        """The number that the chat page gives."""
        response = await self.env.api.get(f"/api/agents/{agent.id}/machine/chat")
        return int((await response.json())["read_to"])

    async def read(
        self, agent: Agent, body: Any, person: str = "", status: int = 200
    ) -> Any:
        response = await self.api.post(
            f"/api/agents/{agent.id}/machine/chat/read",
            json=body,
            headers={"X-Test-Person": person},
        )
        found = await response.json()
        assert response.status == status, found
        return found


@pytest.fixture
async def box(env: Env) -> AsyncIterator[Box]:
    people = {"a": Person("a" * 32, "Person A"), "b": Person("b" * 32, "Person B")}
    events: list[str] = []

    @web.middleware
    async def session(request: web.Request, handler: Handler) -> web.StreamResponse:
        person = people.get(request.headers.get("X-Test-Person", ""))
        if person is not None:
            request[PERSON] = person
        return await handler(request)

    app = web.Application(middlewares=[_error_middleware, session])
    app.add_routes(
        ChatsApi(env.machine.db_parts, events.append, lambda: [SECRET]).routes()
    )
    async with TestClient(TestServer(app)) as api:
        yield Box(env, api, people, events)


async def test_a_message_is_unread_until_the_reader_reads_it(box: Box) -> None:
    agent = await box.env.machine_agent()
    other = await box.env.machine_agent()
    assert (await box.chats())[agent.id] == {
        "agent_id": agent.id,
        "unread": 0,
        "newest": None,
    }
    await box.env.post(agent.id, {"text": "First"})
    second = await box.env.post(agent.id, {"text": "Second\n\nline"})
    chat = (await box.chats())[agent.id]
    assert chat["unread"] == 2
    assert chat["newest"] == {
        "role": "agent",
        "text": "Second line",
        "at": second["updated_at"],
    }
    to = await box.read_to(agent)
    # A message that comes after the page stays unread.
    await box.env.post(agent.id, {"text": "Third"})
    assert await box.read(agent, {"to": to}) == {"read": True}
    assert await box.unread(agent) == 1
    assert await box.unread(other) == 0
    assert box.events == [agent.id]
    # The same number again changes nothing and sends no event.
    assert await box.read(agent, {"to": to}) == {"read": False}
    assert box.events == [agent.id]


async def test_a_draft_and_a_step_do_not_count(box: Box) -> None:
    agent = await box.env.machine_agent()
    draft = await box.env.post(agent.id, {"draft": True, "text": "Checking"})
    await box.env.post(agent.id, {"kind": "step", "text": "Read a sensor"})
    assert (await box.chats())[agent.id] == {
        "agent_id": agent.id,
        "unread": 0,
        "newest": None,
    }
    # The person reads the message after the draft. Then the draft ends.
    await box.env.post(agent.id, {"text": "Another"})
    await box.read(agent, {"to": await box.read_to(agent)})
    assert await box.unread(agent) == 0
    status, _ = await box.env.call(
        agent.id,
        "PATCH",
        f"/messages/{draft['id']}",
        {"append": ": done", "final": True},
    )
    assert status == 200
    chat = (await box.chats())[agent.id]
    assert (chat["unread"], chat["newest"]["text"]) == (1, "Checking: done")


async def test_a_cut_draft_counts_when_it_has_text(box: Box) -> None:
    agent = await box.env.machine_agent()
    await box.env.post(agent.id, {"draft": True, "text": "Half"})
    await box.env.post(agent.id, {"draft": True, "text": ""})
    assert box.env.machine.messages is not None
    assert await box.env.machine.messages.cut_drafts(agent.id) == 2
    assert await box.unread(agent) == 1


async def test_an_answer_does_not_make_a_question_unread_again(box: Box) -> None:
    agent = await box.env.machine_agent()
    choices = [{"id": "yes", "label": "Yes"}, {"id": "no", "label": "No"}]
    question = await box.env.post(
        agent.id, {"text": "Go on?", "title": "Go on?", "choices": choices}
    )
    await box.read(agent, {"to": await box.read_to(agent)})
    assert await box.unread(agent) == 0
    response = await box.env.api.post(
        f"/api/agents/{agent.id}/machine/messages/{question['id']}/answer",
        json={"choice": "yes"},
    )
    assert response.status == 200
    chat = (await box.chats())[agent.id]
    assert chat["unread"] == 0
    # The answer of the operator is the newest message now.
    assert (chat["newest"]["role"], chat["newest"]["text"]) == ("operator", "Yes")


async def test_the_newest_message_of_the_operator_is_not_a_removed_one(
    box: Box,
) -> None:
    agent = await box.env.machine_agent()
    await box.env.post(agent.id, {"text": "From the agent"})
    box.env.clock.shift = timedelta(seconds=5)
    response = await box.env.api.post(
        f"/api/agents/{agent.id}/chat/messages", json={"text": "From the operator"}
    )
    item = (await response.json())["item_id"]
    chat = (await box.chats())[agent.id]
    assert (chat["newest"]["role"], chat["newest"]["text"]) == (
        "operator",
        "From the operator",
    )
    assert chat["unread"] == 1
    response = await box.env.api.post(
        f"/api/agents/{agent.id}/machine/inbox/{item}/remove"
    )
    assert response.status == 200
    assert (await box.chats())[agent.id]["newest"]["text"] == "From the agent"


async def test_each_person_has_an_own_count(box: Box) -> None:
    """The reader is the person of the session, on each device."""
    agent = await box.env.machine_agent()
    assert [await box.unread(agent, p) for p in ("a", "b", "")] == [0, 0, 0]
    await box.env.post(agent.id, {"text": "Hello"})
    assert [await box.unread(agent, p) for p in ("a", "b", "")] == [1, 1, 1]
    await box.read(agent, {"to": await box.read_to(agent)}, "a")
    assert [await box.unread(agent, p) for p in ("a", "b", "")] == [0, 1, 1]


async def test_a_request_cannot_name_another_reader(box: Box) -> None:
    agent = await box.env.machine_agent()
    await box.chats("b")
    await box.env.post(agent.id, {"text": "Hello"})
    to = await box.read_to(agent)
    for name in ("reader", "user_id", "person"):
        await box.read(agent, {"to": to, name: "b" * 32}, "a", status=400)
    assert await box.unread(agent, "b") == 1


async def test_a_new_person_does_not_start_with_the_history(box: Box) -> None:
    agent = await box.env.machine_agent()
    await box.env.post(agent.id, {"text": "Old"})
    assert await box.unread(agent, "a") == 0
    later = await box.env.machine_agent()
    await box.env.post(later.id, {"text": "New"})
    # Also in a chat that is newer than the first visit.
    assert await box.unread(later, "a") == 1


async def test_a_too_large_number_hides_no_later_message(box: Box) -> None:
    agent = await box.env.machine_agent()
    await box.env.post(agent.id, {"text": "One"})
    await box.read(agent, {"to": 10**9})
    assert await box.unread(agent) == 0
    await box.env.post(agent.id, {"text": "Two"})
    assert await box.unread(agent) == 1
    # A slow device cannot move the reader back.
    await box.read(agent, {"to": await box.read_to(agent)})
    assert await box.read(agent, {"to": 1}) == {"read": False}
    assert await box.unread(agent) == 0


async def test_bad_reads(box: Box) -> None:
    agent = await box.env.machine_agent()
    bodies: list[Any] = [{}, [], {"to": "1"}, {"to": True}, {"to": -1}, {"to": 1.5}]
    for body in bodies:
        await box.read(agent, body, status=400)
    response = await box.api.post(
        f"/api/agents/{'0' * 32}/machine/chat/read", json={"to": 1}
    )
    assert response.status == 404


async def test_the_count_stops(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_reads, "MAX_UNREAD", 2)
    agent = await box.env.machine_agent()
    for n in range(3):
        await box.env.post(agent.id, {"text": str(n)})
    assert await box.unread(agent) == 2


async def test_the_list_holds_no_secret(box: Box) -> None:
    """Also not the start of one at the cut."""
    agent = await box.env.machine_agent()
    text = "x" * (MAX_PREVIEW - 10) + SECRET
    await box.env.post(agent.id, {"text": text})
    found = (await box.chats())[agent.id]["newest"]["text"]
    assert "sk-" not in found
    assert len(found) <= MAX_PREVIEW
    assert preview("a \n\t b", []) == "a b"


async def test_no_machine_harness_gives_an_empty_list() -> None:
    app = web.Application(middlewares=[_error_middleware])
    app.add_routes(ChatsApi(lambda: None, lambda _agent: None).routes())
    async with TestClient(TestServer(app)) as api:
        assert await (await api.get("/api/chats")).json() == {"chats": []}
        path = f"/api/agents/{'0' * 32}/machine/chat/read"
        assert (await api.post(path, json={"to": 1})).status == 503


def _message(conn: sqlite3.Connection, ident: str, **change: str) -> None:
    row = {"kind": "text", "state": "final", "text": "x", "at": "2026-12-01", **change}
    conn.execute(
        "INSERT INTO code_chat_posts (id, agent_id, origin, text, created_at)"
        " VALUES (?, 'agent', 'code', ?, ?)",
        (ident, row["text"], row["at"]),
    )
    conn.execute(
        "INSERT INTO machine_messages (id, agent_id, kind, state, started_by,"
        " created_at, updated_at) VALUES (?, 'agent', ?, ?, 'agent', ?, ?)",
        (ident, row["kind"], row["state"], row["at"], row["at"]),
    )


def test_the_migration_marks_the_history_as_read(tmp_path: Path) -> None:
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name.split("_")[0]) < VERSION:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    _message(conn, "new", at="2026-12-02")
    _message(conn, "old")
    _message(conn, "step", kind="step")
    _message(conn, "draft", state="draft")
    _message(conn, "empty", state="cut", text="")
    migrate(conn, default_source())
    rows = conn.execute("SELECT message_id FROM machine_chat_order ORDER BY seq")
    assert [r[0] for r in rows] == ["old", "new"]
    assert chat_reads.unread_counts(conn, ["agent"], chat_reads.ALL) == {"agent": 0}
    conn.close()
