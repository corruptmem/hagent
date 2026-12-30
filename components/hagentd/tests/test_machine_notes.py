"""TASK-291: the notes of entities and devices (design-machine section 5.17).

Each agent reads the notes in the directory. The right ``tools.notes`` permits a
change. The tests prove that a change without the right, and a change of a text that
the agent did not read, never reach HA.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents.definition import AgentDefinition
from hagent_app.http.server import _error_middleware
from hagent_app.machine import directory
from hagent_app.machine.ha_api import HAServices
from hagent_app.machine.note_api import NoteApi
from hagent_app.tools import registry as registry_module
from hagent_app.tools.notes import NO_NOTE, note_version
from helpers.fake_notes import FakeNotes
from helpers.home import DEV_KITCHEN
from helpers.wait import polls, wait_until
from test_machine_ha import Env
from test_machine_ha import env as env  # noqa: PLC0414 - the fixture

LONG = "The bulb is old. " * 20
WRITES = {"set_note", "delete_note", "set_device_note", "delete_device_note"}


@dataclass
class Notes:
    env: Env
    ha: FakeNotes

    async def allow(self, on: bool = True) -> None:
        current = await self.env.h.agents.get(self.env.agent.id)
        data = json.loads(current.definition.model_dump_json())
        data["tools"]["notes"] = on
        definition = AgentDefinition.from_json(json.dumps(data))
        await self.env.h.agents.update(self.env.agent.id, definition)

    async def put(self, target: str, text: Any, seen: Any) -> tuple[int, Any]:
        body = {"text": text, "seen": seen}
        status, found, _ = await self.env.call("PUT", f"/notes/{target}", body)
        return status, found

    async def get(self, path: str) -> Any:
        status, body, _ = await self.env.call("GET", f"/directory/{path}")
        assert status == 200, body
        return body

    @property
    def writes(self) -> list[str]:
        return [s for s in self.ha.ran if s in WRITES]


@pytest.fixture
async def notes(env: Env, monkeypatch: pytest.MonkeyPatch) -> Notes:
    return await start_notes(env, monkeypatch)


async def start_notes(env: Env, monkeypatch: pytest.MonkeyPatch) -> Notes:
    monkeypatch.setattr(registry_module, "LOAD_PAUSE_SECONDS", 0.01)
    fake = FakeNotes(env.h.ha)
    fake.entities["light.lounge"] = "Behind the sofa"
    fake.devices[DEV_KITCHEN] = "Bought in May"
    book = env.h.executor.env.notes
    assert book is not None
    await book.start()
    await env.h.ha.registry_updated("area")
    await wait_until(lambda: book.available)
    await wait_until(lambda: not env.h.registry.stale)
    env.h.reset()
    return Notes(env, fake)


def _code(body: Any) -> str:
    return str(body["error"]["code"])


# ---------------------------------------------------------------- the read


async def test_each_agent_reads_and_searches_the_notes(notes: Notes) -> None:
    await notes.env.rescope({"level": "none"})
    [row] = (await notes.get("entities?q=SOFA"))["entities"]
    assert (row["entity_id"], row["note"], row["note_cut"]) == (
        "light.lounge",
        "Behind the sofa",
        False,
    )
    [device] = (await notes.get("devices?q=may"))["devices"]
    assert (device["device_id"], device["note"]) == (DEV_KITCHEN, "Bought in May")
    assert (await notes.get("entities/light.kitchen"))["note"] is None
    # One read of the lists for all calls.
    assert sorted(notes.ha.ran) == ["list_device_notes", "list_notes"]


async def test_a_long_note_is_cut_in_a_list_and_whole_for_one_thing(
    notes: Notes,
) -> None:
    await notes.ha.write("light.lounge", LONG.strip())
    [row] = (await notes.get("entities?q=light.lounge"))["entities"]
    assert row["note_cut"] is True
    assert row["note"].endswith("…")
    assert len(row["note"]) <= directory.SHORT_NOTE + 1
    # Only the answer with the whole text has the version that a change needs.
    assert "note_version" not in row
    one = await notes.get("entities/light.lounge")
    assert (one["note"], one["note_cut"]) == (LONG.strip(), False)
    assert one["note_version"] == note_version(LONG.strip())
    assert (await notes.get("entities/light.hall"))["note_version"] == NO_NOTE


async def test_a_change_in_ha_shows_after_its_event(notes: Notes) -> None:
    await notes.get("entities")
    await notes.ha.write("light.lounge", "Now on the table")

    async def shown() -> str:
        return str((await notes.get("entities/light.lounge"))["note"])

    for _ in polls():
        if await shown() == "Now on the table":
            break
        await asyncio.sleep(0.01)
    assert await shown() == "Now on the table"


async def test_a_failure_of_the_notes_gives_a_warning(notes: Notes) -> None:
    notes.ha.broken = True
    body = await notes.get("entities?q=lounge")
    assert body["entities"]
    assert body["warning"] == directory.OLD_NOTES


async def test_with_no_integration_the_directory_works_and_a_change_does_not(
    env: Env,
) -> None:
    status, body, _ = await env.call("GET", "/directory/entities/light.lounge")
    assert (status, body["note"], body["warning"]) == (200, None, None)
    found = Notes(env, FakeNotes.__new__(FakeNotes))
    await found.allow()
    status, body = await found.put("light.lounge", "Text", NO_NOTE)
    assert (status, _code(body)) == (404, "not_supported")
    assert "no integration that keeps notes" in body["error"]["message"]
    assert env.h.ha.commands_of("call_service") == []


# --------------------------------------------------------------- the write


async def test_a_change_without_the_right_never_reaches_ha(notes: Notes) -> None:
    seen = note_version("Behind the sofa")
    status, body = await notes.put("light.lounge", "Gone", seen)
    assert (status, _code(body)) == (403, "scope_denied")
    assert "create-notes" in body["error"]["message"]
    path = f"/notes/light.lounge?seen={seen}"
    assert (await notes.env.call("DELETE", path))[0] == 403
    assert notes.ha.ran == []
    assert [r["decision"] for r in await notes.env.audit()] == ["denied"] * 2


async def test_the_right_ends_at_once(notes: Notes) -> None:
    await notes.allow()
    seen = note_version("Behind the sofa")
    status, body = await notes.put("light.lounge", "First", seen)
    assert (status, body["note_version"]) == (200, note_version("First"))
    await notes.allow(False)
    status, _ = await notes.put("light.lounge", "Second", body["note_version"])
    assert status == 403
    assert notes.ha.entities["light.lounge"] == "First"


@pytest.mark.parametrize("target", ["light.kitchen", "light.lounge", DEV_KITCHEN])
async def test_a_change_writes_and_a_delete_removes(notes: Notes, target: str) -> None:
    await notes.allow()
    kind = "entities" if "." in target else "devices"
    before = await notes.get(f"{kind}/{target}")
    status, body = await notes.put(target, "  New text ", before["note_version"])
    assert (status, body["context_id"]) == (200, "ctx-note")
    now = await notes.get(f"{kind}/{target}")
    assert (now["note"], now["note_version"]) == ("New text", body["note_version"])
    path = f"/notes/{target}?seen={now['note_version']}"
    status, body, _ = await notes.env.call("DELETE", path)
    assert (status, body["note_version"]) == (200, NO_NOTE)
    assert (await notes.get(f"{kind}/{target}"))["note"] is None
    # The audit log keeps the text before each change.
    rows = [r for r in await notes.env.audit() if r["tool"] == "notes.set"]
    texts = [json.loads(r["previous"])["note"] for r in rows]
    assert texts == [before["note"] or "", "New text"]
    assert {(r["status"], r["level"], r["code_read"]) for r in rows} == {
        ("ok", "notes", 0)
    }


async def test_a_change_of_an_unread_text_is_a_conflict(notes: Notes) -> None:
    await notes.allow()
    for seen in (NO_NOTE, note_version("Another text")):
        status, body = await notes.put("light.lounge", "Mine", seen)
        assert (status, _code(body)) == (409, "conflict")
        assert "Behind the sofa" in body["error"]["message"]
        assert note_version("Behind the sofa") in body["error"]["message"]
    status, body = await notes.put("light.kitchen", "Mine", note_version("Old"))
    assert (status, _code(body)) == (409, "conflict")
    assert notes.writes == []


async def test_a_text_that_changed_after_the_check_is_a_conflict(
    notes: Notes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A person saves the note while the app writes its audit row."""
    await notes.allow()
    begin = notes.env.h.audit.begin

    async def slow(*args: Any, **more: Any) -> int:
        await notes.ha.write("light.lounge", "Text of a person")
        return await begin(*args, **more)

    monkeypatch.setattr(notes.env.h.audit, "begin", slow)
    seen = note_version("Behind the sofa")
    status, body = await notes.put("light.lounge", "Mine", seen)
    assert (status, _code(body)) == (409, "conflict")
    assert notes.ha.entities["light.lounge"] == "Text of a person"
    assert notes.writes == []


async def test_two_changes_at_once_do_not_cross(notes: Notes) -> None:
    await notes.allow()
    seen = note_version("Behind the sofa")
    done = await asyncio.gather(
        *(notes.put("light.lounge", f"Text {n}", seen) for n in range(4))
    )
    assert sorted(status for status, _ in done) == [200, 409, 409, 409]
    assert notes.writes == ["set_note"]


async def test_the_refusals_of_a_change(notes: Notes) -> None:
    await notes.allow()
    seen = note_version("Behind the sofa")
    for target, text, version, expected in (
        ("light.nothing", "Text", NO_NOTE, (404, "not_found")),
        ("0" * 32, "Text", NO_NOTE, (404, "not_found")),
        ("light.lounge", "x" * 201, seen, (400, "bad_request")),  # a limit of HA
        ("light.lounge", "x" * 10_001, seen, (400, "bad_request")),
        ("light.lounge", " ", seen, (400, "bad_request")),
        ("light.lounge", 5, seen, (400, "bad_request")),
        ("light.lounge", "Text", "the old one", (400, "bad_request")),
        ("light.lounge", "Text", None, (400, "bad_request")),
    ):
        status, body = await notes.put(target, text, version)
        assert (status, _code(body)) == expected, (target, text)
    status, body, _ = await notes.env.call("DELETE", "/notes/light.lounge")
    assert (status, _code(body)) == (400, "bad_request")
    notes.ha.broken = True
    status, body = await notes.put("light.lounge", "Text", seen)
    assert (status, _code(body)) == (502, "upstream_error")
    assert notes.ha.entities["light.lounge"] == "Behind the sofa"


# ------------------------------------------------------- the restore


@pytest.fixture
async def api(notes: Notes) -> AsyncIterator[TestClient[Any, Any]]:
    h = notes.env.h
    services = HAServices(
        reader=h.agents.reader,
        ha=h.client,
        states=h.states,
        grounds=h.grounds,
        executor=lambda: h.executor,
        registry=lambda: h.registry,
        audit=lambda: h.audit,
    )
    app = aiohttp.web.Application(middlewares=[_error_middleware])
    app.add_routes(NoteApi(lambda: (services, h.db)).routes())
    async with TestClient(TestServer(app)) as client:
        yield client


async def test_a_person_puts_the_old_text_back(
    notes: Notes, api: TestClient[Any, Any]
) -> None:
    current = await notes.env.h.agents.get(notes.env.agent.id)
    data = json.loads(current.definition.model_dump_json()) | {"kind": "machine"}
    await notes.env.h.agents.update(
        notes.env.agent.id, AgentDefinition.from_json(json.dumps(data))
    )
    await notes.allow()
    base = f"/api/agents/{notes.env.agent.id}/notes/changes"
    assert (await (await api.get(base)).json())["items"] == []
    seen = note_version("Behind the sofa")
    await notes.put("light.lounge", "Wrong", seen)
    [change] = (await (await api.get(base)).json())["items"]
    assert (change["before"], change["after"], change["by"], change["status"]) == (
        "Behind the sofa",
        "Wrong",
        "agent",
        "ok",
    )
    assert change["now"] == {"text": "Wrong", "version": note_version("Wrong")}
    # Somebody writes a new text: the person did not see it.
    await notes.ha.write("light.lounge", "Newer")
    path = f"{base}/{change['id']}/restore"
    answer = await api.post(path, json={"seen": change["now"]["version"]})
    assert answer.status == 409
    assert "Newer" in (await answer.json())["error"]["message"]
    answer = await api.post(path, json={"seen": note_version("Newer")})
    assert answer.status == 200, await answer.text()
    assert notes.ha.entities["light.lounge"] == "Behind the sofa"
    rows = (await (await api.get(base)).json())["items"]
    done = [(r["by"], r["before"], r["after"]) for r in rows if r["status"] == "ok"]
    assert done == [
        ("person", "Newer", "Behind the sofa"),
        ("agent", "Behind the sofa", "Wrong"),
    ]
    page = await (await api.get(f"{base}?limit=1")).json()
    assert len(page["items"]) == 1
    older = await (await api.get(f"{base}?before={page['next_before']}")).json()
    assert older["items"][-1]["id"] == change["id"]
    assert (
        await api.post(f"{base}/99999/restore", json={"seen": "none"})
    ).status == 404
    assert (await api.get(f"/api/agents/{'0' * 32}/notes/changes")).status == 404
