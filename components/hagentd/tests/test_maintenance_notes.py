"""TASK-291 with TASK-288: the notes in the maintenance mode (design-machine sections
5.19 and 22)."""

from __future__ import annotations

import asyncio
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.machine.note_api import NoteApi
from hagent_app.tools import registry as registry_module
from helpers.fake_notes import FakeNotes
from helpers.wait import wait_until
from test_machine_request_undo import _undo
from test_machine_requests import REASON, Env, env

__all__ = ["env"]

LIGHT = "light.lounge"


async def test_no_agent_changes_a_note_and_a_person_still_decides(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also a change that waits when the mode begins never reaches HA."""
    monkeypatch.setattr(registry_module, "LOAD_PAUSE_SECONDS", 0.01)
    fake = FakeNotes(env.h.ha)
    fake.entities[LIGHT] = "Old"
    book = env.h.executor.env.notes
    assert book is not None
    await env.h.ha.registry_updated("area")
    await wait_until(lambda: book.available and not env.h.registry.stale)
    agent = await env.agent(tools__notes=True)
    asker = await env.agent()
    body = {"kind": "notes", "reason": REASON}
    status, asked = await env.call(asker, "POST", "/requests", body)
    assert status == 201, asked

    async def write(text: str) -> tuple[int, Any]:
        return await env.call(agent, "PUT", f"/notes/{LIGHT}", {"text": text, **seen})

    _, found = await env.call(agent, "GET", f"/directory/entities/{LIGHT}")
    seen = {"seen": found["note_version"]}
    assert (await write("New"))[0] == 200
    _, found = await env.call(agent, "GET", f"/directory/entities/{LIGHT}")
    seen = {"seen": found["note_version"]}

    gate = env.machine.gate
    async with book._writing:
        waiting = asyncio.create_task(write("Too late"))
        await wait_until(lambda: bool(book._writing._waiters))
        assert gate.inside("channel") == 1
        gate.seal()
        assert await gate.drain(0.05) == 0
    # The client sends a PUT again after the cancel, and gets the refusal.
    status, refused = await waiting
    assert (status, refused["error"]["code"]) == (503, "maintenance")
    for path in (f"/notes/{LIGHT}", f"/notes/{LIGHT}?seen={seen['seen']}"):
        method = "DELETE" if "?" in path else "PUT"
        status, refused = await env.call(agent, method, path, {"text": "x", **seen})
        assert (status, refused["error"]["code"]) == (503, "maintenance")
    assert fake.ran.count("set_note") == 1
    assert "delete_note" not in fake.ran

    # A person puts the old text back.
    app = aiohttp.web.Application()
    app.add_routes(NoteApi(env.machine._note_parts, list).routes())
    async with TestClient(TestServer(app)) as api:
        base = f"/api/agents/{agent.id}/notes/changes"
        rows = (await (await api.get(base)).json())["items"]
        change = next(r for r in rows if r["status"] == "ok")
        answer = await api.post(
            f"{base}/{change['id']}/restore", json={"seen": change["now"]["version"]}
        )
        assert answer.status == 200, await answer.text()
    assert fake.entities[LIGHT] == "Old"

    # A person approves the right, and takes it back.
    status, done = await env.decide(asker, asked, "approve")
    assert status == 200, done
    assert (await env.current(asker)).definition.tools.notes
    status, _ = await _undo(env, asker, done)
    assert status == 200
    assert not (await env.current(asker)).definition.tools.notes
