"""TASK-291: the notes of entities and devices (design-machine section 5.19).

Each agent reads the notes in the directory. The right ``tools.notes`` permits a
change. The tests prove that a change without the right, and a change of a text that
the agent did not read, never reach HA.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents.definition import AgentDefinition
from hagent_app.http.server import _error_middleware
from hagent_app.machine import directory
from hagent_app.machine.ha_api import HAServices
from hagent_app.machine.note_api import NoteApi
from hagent_app.tools import registry as registry_module
from hagent_app.tools.notes import NoteBook, note_version
from hagent_app.tools.notes import Notes as Notes2
from helpers.fake_notes import FakeNotes
from helpers.home import DEV_KITCHEN
from helpers.wait import polls, wait_until
from test_machine_ha import Env
from test_machine_ha import env as env  # noqa: PLC0414 - the fixture


def version(text: str, target: str = "light.lounge") -> str:
    """The version of a text of a thing of the sample home (``helpers/home.py``)."""
    return note_version(f"entry-of-{target}" if "." in target else target, text)


SOFA = version("Behind the sofa")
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


async def _other_entity(notes: Notes) -> None:
    """``light.lounge`` is another entity of HA now."""
    notes.env.h.ha.entry("entity", "light.lounge")["id"] = "another-entry"
    await _reload(notes)


async def _reload(notes: Notes) -> None:
    """The app sees that the entity ``light.lounge`` changed, and loads it."""
    before = notes.env.h.registry.last()
    await notes.env.h.ha.registry_changed("entity", "light.lounge")

    def there() -> bool:
        found = notes.env.h.registry.settled()
        return found is not None and not found.same_load(before)

    await wait_until(there)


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
    assert one["note_version"] == version(LONG.strip())
    assert (await notes.get("entities/light.hall"))["note_version"] == version(
        "", "light.hall"
    )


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


async def test_the_notes_load_again_after_the_integration_did(notes: Notes) -> None:
    """Review SHOULD 2: the integration goes and comes back with other notes, with no
    event of its own, and no call of the directory sees it away."""
    await notes.get("entities")
    notes.ha.entities["light.lounge"] = "Now on the table"
    for event in ("service_removed", "service_registered"):
        data = {"domain": "entity_notes", "service": "list_notes"}
        await notes.env.h.ha.fire_event(event, data)
    for _ in polls():
        found = await notes.get("entities/light.lounge")
        if found["note"] == "Now on the table":
            break
        await asyncio.sleep(0.01)
    assert found["note"] == "Now on the table"


async def test_the_notes_load_again_after_the_source_was_away() -> None:
    """Review SHOULD 2: the same with no event of HA at all."""

    class Source:
        event, domain, there, notes = "changed", "x", True, Notes2({"a.b": "Old"})

        def available(self) -> bool:
            return self.there

        async def read(self) -> Notes2:
            return self.notes

    source = Source()
    link = SimpleNamespace(connected=True, link=1)
    book = NoteBook(cast("Any", source), cast("Any", link), lambda: 0.0)
    assert (await book.read())[0].entities == {"a.b": "Old"}
    source.there, source.notes = False, Notes2({"a.b": "New"})
    assert (await book.read())[0].entities == {}
    source.there = True
    assert (await book.read())[0].entities == {"a.b": "New"}


@pytest.mark.parametrize(("changes", "current"), [(1, True), (2, False)])
async def test_a_change_during_the_read_is_not_current(
    changes: int, current: bool
) -> None:
    """Second review, SHOULD 2: the event comes after the source took the old notes."""
    reads = 0

    class Source:
        def available(self) -> bool:
            return True

        async def read(self) -> Notes2:
            nonlocal reads
            reads += 1
            if reads <= changes:
                book._changed()
            return Notes2({"a.b": "Old" if reads == 1 else "New"})

    link = SimpleNamespace(connected=True, link=1)
    book = NoteBook(cast("Any", Source()), cast("Any", link), lambda: 0.0)
    found, good = await book.read()
    assert (found.entities["a.b"], good) == ("New", current)
    assert (await book.read())[1] is True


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
    status, body = await found.put("light.lounge", "Text", version(""))
    assert (status, _code(body)) == (404, "not_supported")
    assert "no integration that keeps notes" in body["error"]["message"]
    assert env.h.ha.commands_of("call_service") == []


# --------------------------------------------------------------- the write


async def test_a_change_without_the_right_never_reaches_ha(notes: Notes) -> None:
    seen = SOFA
    status, body = await notes.put("light.lounge", "Gone", seen)
    assert (status, _code(body)) == (403, "scope_denied")
    assert "create-notes" in body["error"]["message"]
    path = f"/notes/light.lounge?seen={seen}"
    assert (await notes.env.call("DELETE", path))[0] == 403
    assert notes.ha.ran == []
    assert [r["decision"] for r in await notes.env.audit()] == ["denied"] * 2


async def test_the_right_ends_at_once(notes: Notes) -> None:
    await notes.allow()
    seen = SOFA
    status, body = await notes.put("light.lounge", "First", seen)
    assert (status, body["note_version"]) == (200, version("First"))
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
    assert (status, body["note_version"]) == (200, version("", target))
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
    for seen in (version(""), version("Another text")):
        status, body = await notes.put("light.lounge", "Mine", seen)
        assert (status, _code(body)) == (409, "conflict")
        assert "Behind the sofa" in body["error"]["message"]
        # The agent must read again, so the refusal gives no version.
        assert SOFA not in body["error"]["message"]
    status, body = await notes.put(
        "light.kitchen", "Mine", version("Old", "light.kitchen")
    )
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
    seen = SOFA
    status, body = await notes.put("light.lounge", "Mine", seen)
    assert (status, _code(body)) == (409, "conflict")
    assert notes.ha.entities["light.lounge"] == "Text of a person"
    assert notes.writes == []


async def test_two_changes_at_once_do_not_cross(notes: Notes) -> None:
    await notes.allow()
    seen = SOFA
    done = await asyncio.gather(
        *(notes.put("light.lounge", f"Text {n}", seen) for n in range(4))
    )
    assert sorted(status for status, _ in done) == [200, 409, 409, 409]
    assert notes.writes == ["set_note"]


@pytest.mark.parametrize("wait", ["lock", "read"])
async def test_the_right_can_end_while_a_change_waits(
    notes: Notes, monkeypatch: pytest.MonkeyPatch, wait: str
) -> None:
    """Review MUST 3: the operator turns the right off while the change waits for
    another change, or for the last read of the note."""
    await notes.allow()
    book = notes.env.h.executor.env.notes
    assert book is not None
    now, reads = book.now, 0

    async def slow(target: str) -> str:
        nonlocal reads
        reads += 1
        text = await now(target)
        if wait == "read" and reads == 2:  # the read directly before the write
            await notes.allow(False)
        return text

    monkeypatch.setattr(book, "now", slow)
    if wait == "read":
        status, body = await notes.put("light.lounge", "Mine", SOFA)
    else:
        async with book._writing:
            change = asyncio.create_task(notes.put("light.lounge", "Mine", SOFA))
            await wait_until(lambda: bool(book._writing._waiters))
            await notes.allow(False)
        status, body = await change
    assert (status, _code(body)) == (403, "scope_denied")
    assert notes.writes == []


@pytest.mark.parametrize("text", ["", "Behind the sofa"])
async def test_a_version_is_good_for_one_thing_only(notes: Notes, text: str) -> None:
    """Review MUST 4: after the read, the ID goes to another entity with the same
    text."""
    await notes.allow()
    await notes.ha.write("light.lounge", text)
    seen = (await notes.get("entities/light.lounge"))["note_version"]
    await _other_entity(notes)
    status, body = await notes.put("light.lounge", "Mine", seen)
    assert (status, _code(body)) == (409, "conflict")
    assert notes.writes == []


async def test_a_rename_during_a_change_stops_it(
    notes: Notes, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review MUST 4: the ID goes to another entity during the last read."""
    await notes.allow()
    book = notes.env.h.executor.env.notes
    assert book is not None
    now, reads = book.now, 0

    async def slow(target: str) -> str:
        nonlocal reads
        reads += 1
        text = await now(target)
        if reads == 2:
            await _other_entity(notes)
        return text

    monkeypatch.setattr(book, "now", slow)
    status, body = await notes.put("light.lounge", "Mine", SOFA)
    assert (status, _code(body)) == (409, "conflict")
    assert notes.writes == []


@pytest.mark.parametrize("service", ["set_note", "delete_device_note", "restore_notes"])
@pytest.mark.parametrize("way", ["rest", "websocket"])
async def test_the_service_call_of_an_admin_changes_no_note(
    notes: Notes, service: str, way: str
) -> None:
    """Review MUST 2: the right for notes and its checks have no second way."""
    await notes.env.rescope({"level": "admin"})
    data = {"entity_id": "light.lounge", "note": "Mine"}
    if way == "rest":
        path = f"/ha/api/services/entity_notes/{service}"
        status, body, _ = await notes.env.call("POST", path, data)
        assert status == 403
        message = json.dumps(body)
    else:
        connector = aiohttp.UnixConnector(path=str(notes.env.sock))
        async with (
            aiohttp.ClientSession(connector=connector) as session,
            session.ws_connect("http://127.0.0.1:3180/ha/api/websocket") as ws,
        ):
            await ws.receive_json()
            await ws.send_json({"type": "auth", "access_token": "hagent"})
            await ws.receive_json()
            call = {"domain": "entity_notes", "service": service, "service_data": data}
            await ws.send_json({"id": 1, "type": "call_service", **call})
            answer = await ws.receive_json()
        assert answer["success"] is False
        message = answer["error"]["message"]
    assert "ha set-note" in message
    assert notes.ha.ran == []


async def test_an_admin_can_still_read_with_the_services(notes: Notes) -> None:
    await notes.env.rescope({"level": "admin"})
    path = "/ha/api/services/entity_notes/list_notes?return_response"
    status, body, _ = await notes.env.call("POST", path, {})
    assert (status, notes.ha.ran) == (200, ["list_notes"]), body


async def test_the_refusals_of_a_change(notes: Notes) -> None:
    await notes.allow()
    seen = SOFA
    for target, text, seen_now, expected in (
        ("light.nothing", "Text", version(""), (404, "not_found")),
        ("0" * 32, "Text", version(""), (404, "not_found")),
        ("light.lounge", "x" * 201, seen, (400, "bad_request")),  # a limit of HA
        ("light.lounge", "x" * 10_001, seen, (400, "bad_request")),
        ("light.lounge", " ", seen, (400, "bad_request")),
        ("light.lounge", 5, seen, (400, "bad_request")),
        ("light.lounge", "Text", "the old one", (400, "bad_request")),
        ("light.lounge", "Text", None, (400, "bad_request")),
    ):
        status, body = await notes.put(target, text, seen_now)
        assert (status, _code(body)) == expected, (target, text)
    status, body, _ = await notes.env.call("DELETE", "/notes/light.lounge")
    assert (status, _code(body)) == (400, "bad_request")
    notes.ha.broken = True
    status, body = await notes.put("light.lounge", "Text", seen)
    assert (status, _code(body)) == (502, "upstream_error")
    assert notes.ha.entities["light.lounge"] == "Behind the sofa"


# ------------------------------------------------------- the restore

SECRET = "token-0123456789"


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
    current = await h.agents.get(notes.env.agent.id)
    data = json.loads(current.definition.model_dump_json()) | {"kind": "machine"}
    await h.agents.update(current.id, AgentDefinition.from_json(json.dumps(data)))
    await notes.allow()
    app = aiohttp.web.Application(middlewares=[_error_middleware])
    app.add_routes(NoteApi(lambda: (services, h.db), lambda: [SECRET]).routes())
    async with TestClient(TestServer(app)) as client:
        yield client


async def test_a_person_puts_the_old_text_back(
    notes: Notes, api: TestClient[Any, Any]
) -> None:
    base = f"/api/agents/{notes.env.agent.id}/notes/changes"
    assert (await (await api.get(base)).json())["items"] == []
    seen = SOFA
    await notes.put("light.lounge", "Wrong", seen)
    [change] = (await (await api.get(base)).json())["items"]
    assert (change["before"], change["after"], change["by"], change["status"]) == (
        "Behind the sofa",
        "Wrong",
        "agent",
        "ok",
    )
    assert change["now"] == {"text": "Wrong", "version": version("Wrong")}
    # Somebody writes a new text: the person did not see it.
    await notes.ha.write("light.lounge", "Newer")
    path = f"{base}/{change['id']}/restore"
    answer = await api.post(path, json={"seen": change["now"]["version"]})
    assert answer.status == 409
    assert "Newer" in (await answer.json())["error"]["message"]
    answer = await api.post(path, json={"seen": version("Newer")})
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
    assert (await api.post(f"{base}/99999/restore", json={"seen": SOFA})).status == 404
    assert (await api.get(f"/api/agents/{'0' * 32}/notes/changes")).status == 404


async def test_the_history_shows_no_secret_and_restores_the_whole_text(
    notes: Notes, api: TestClient[Any, Any]
) -> None:
    base = f"/api/agents/{notes.env.agent.id}/notes/changes"
    old, new = f"old {SECRET}", f"new {SECRET}"
    await notes.ha.write("light.lounge", old)
    await notes.put("light.lounge", new, version(old))
    [change] = (await (await api.get(base)).json())["items"]
    assert (change["before"], change["after"]) == ("old [redacted]", "new [redacted]")
    # The version is the one of the real text, so the restore still works.
    assert change["now"] == {"text": "new [redacted]", "version": version(new)}
    path = f"{base}/{change['id']}/restore"
    answer = await api.post(path, json={"seen": SOFA})
    assert answer.status == 409
    assert "new [redacted]" in (await answer.json())["error"]["message"]
    answer = await api.post(path, json={"seen": version(new)})
    assert answer.status == 200, await answer.text()
    assert await answer.json() == {"text": "old [redacted]", "version": version(old)}
    assert notes.ha.entities["light.lounge"] == old
    assert SECRET not in await (await api.get(base)).text()


async def _changed(notes: Notes, api: TestClient[Any, Any]) -> tuple[str, Any]:
    """The agent changed the note of ``light.lounge``: the list and the change."""
    base = f"/api/agents/{notes.env.agent.id}/notes/changes"
    status, body = await notes.put("light.lounge", "Wrong", SOFA)
    assert status == 200, body
    [change] = (await (await api.get(base)).json())["items"]
    assert change["problem"] is None
    return base, change


@pytest.mark.parametrize("case", ["other", "moved", "gone", "no entry"])
async def test_a_restore_needs_the_same_entity(
    notes: Notes, api: TestClient[Any, Any], case: str
) -> None:
    """Review MUST 4: the old text never goes to another entity, or to an ID that no
    entity has."""
    ha, registry = notes.env.h.ha, notes.env.h.registry
    entry = ha.entry("entity", "light.lounge")
    if case == "no entry":
        entry["id"] = None
        await _reload(notes)
        found = await notes.get("entities/light.lounge")
        status, _ = await notes.put("light.lounge", "Wrong", found["note_version"])
        assert status == 200
        base = f"/api/agents/{notes.env.agent.id}/notes/changes"
        [change] = (await (await api.get(base)).json())["items"]
        expected = "no entry in the registry"
    else:
        base, change = await _changed(notes, api)
        if case == "other":
            entry["id"], expected = "another-entry", "does not have this entity"
        elif case == "moved":
            entry["entity_id"], expected = "light.sofa", "has the ID light.sofa now"
        else:
            ha.registry["entity"].remove(entry)
            expected = "does not have this entity"
        await _reload(notes)
    assert registry.settled() is not None
    notes.env.h.reset()
    before = list(notes.writes)
    [row] = (await (await api.get(base)).json())["items"]
    assert (row["now"], expected in row["problem"]) == (None, True), row
    # A person with an old page sends the version that it had.
    for seen in (version("Wrong"), version("")):
        path = f"{base}/{change['id']}/restore"
        answer = await api.post(path, json={"seen": seen})
        error = (await answer.json())["error"]
        assert (answer.status, error["code"]) == (409, "not_restorable")
        assert expected in error["message"]
    assert notes.writes == before


async def test_a_rename_during_a_restore_stops_it(
    notes: Notes, api: TestClient[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    base, change = await _changed(notes, api)
    book = notes.env.h.executor.env.notes
    assert book is not None
    now, reads = book.now, 0

    async def slow(target: str) -> str:
        nonlocal reads
        reads += 1
        text = await now(target)
        if reads == 2:
            await _other_entity(notes)
        return text

    monkeypatch.setattr(book, "now", slow)
    path = f"{base}/{change['id']}/restore"
    answer = await api.post(path, json={"seen": change["now"]["version"]})
    assert answer.status == 409
    assert notes.ha.entities["light.lounge"] == "Wrong"


async def test_a_failed_change_has_nothing_to_put_back(
    notes: Notes, api: TestClient[Any, Any]
) -> None:
    """Review SHOULD 1."""
    base = f"/api/agents/{notes.env.agent.id}/notes/changes"
    status, _ = await notes.put("light.lounge", "x" * 201, SOFA)  # a limit of HA
    assert status == 400
    [failed] = (await (await api.get(base)).json())["items"]
    assert (failed["status"], failed["now"]) == ("error", None)
    assert "did not succeed" in failed["problem"]
    status, body = await notes.put("light.lounge", "Good", SOFA)
    assert status == 200
    path = f"{base}/{failed['id']}/restore"
    answer = await api.post(path, json={"seen": body["note_version"]})
    assert (answer.status, _code(await answer.json())) == (409, "not_restorable")
    assert notes.ha.entities["light.lounge"] == "Good"


async def test_long_note_has_full_audit_and_history(
    notes: Notes, api: TestClient[Any, Any]
) -> None:
    text = "🎵" * 10_000
    await notes.put("light.lounge", text, SOFA)
    base = f"/api/agents/{notes.env.agent.id}/notes/changes"
    [change] = (await (await api.get(base)).json())["items"]
    assert change["after"] == text
    [row] = [r for r in await notes.env.audit() if r["tool"] == "notes.set"]
    assert json.loads(row["request"])["text"] == text
