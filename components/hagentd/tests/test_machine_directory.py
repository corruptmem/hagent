"""TASK-289: the directory of the machine channel (design-machine section 5.18).

The directory gives the names of everything in HA to each agent, also outside its
scope. So the tests prove what it never gives: a state, another attribute, or a
secret of a device or an integration.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from urllib.parse import quote

import pytest
from hagent_app.machine import directory
from hagent_app.machine.public_title import MAX_RAW, MAX_SHOWN, masked, public_title
from hagent_app.tools import registry as registry_module
from hagent_app.tools.notes import note_version
from helpers.home import DEV_BEDROOM, DEV_KITCHEN
from helpers.wait import wait_until
from test_machine_ha import Env
from test_machine_ha import env as env  # noqa: PLC0414 - the fixture

SECRET = "never-show-this"
LAMP = {"friendly_name": "Reading lamp", "brightness": 40, "note": SECRET}
ROWS = {
    "entities": {
        *("entity_id", "name", "domain", "device", "device_id", "area"),
        *("hidden", "readable", "note", "note_cut"),
    },
    "devices": {
        *("device_id", "name", "manufacturer", "model", "area", "integration"),
        *("entity_count", "entities", "note", "note_cut"),
    },
    "integrations": {"domain", "title", "state", "devices", "entities"},
}
ENTRIES = [
    {
        "entry_id": "e1",
        "domain": "hue",
        "title": "Bridge",
        "state": "loaded",
        "source": "user",
        "disabled_by": None,
        "reason": f"no answer from {SECRET}",
        "data": {"token": SECRET},
        "options": {"password": SECRET},
    },
    {
        "entry_id": "e2",
        "domain": "zha",
        "title": "Stick",
        "state": "not_loaded",
        "source": "user",
        "disabled_by": "user",
    },
    {"entry_id": "e3", "domain": "cast", "title": "Seen", "source": "ignore"},
]
NOTHING = {"level": "none"}


@pytest.fixture(autouse=True)
async def home(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    """The sample home with names, and with secrets where HA can have some."""
    monkeypatch.setattr(registry_module, "LOAD_PAUSE_SECONDS", 0.01)
    ha = env.h.ha
    ha.entry("device", DEV_KITCHEN).update(
        name="Ceiling",
        name_by_user="Kitchen ceiling",
        manufacturer="Acme",
        model="L1",
        config_entries=["e1"],
        primary_config_entry="e1",
        serial_number=SECRET,
        connections=[["mac", SECRET]],
        identifiers=[["hue", SECRET]],
        configuration_url=f"http://{SECRET}",
    )
    ha.entry("entity", "light.kitchen")["config_entry_id"] = "e1"
    ha.entry("entity", "light.hall")["disabled_by"] = "user"
    ha.entry("entity", "lock.front")["hidden_by"] = "user"
    ha.handlers["config_entries/get"] = lambda _ha, _msg: ENTRIES
    ha.remove_state("light.hall")
    await ha.set_state("light.lounge", SECRET, LAMP)
    await _reload(env, "device")
    await wait_until(lambda: "light.hall" not in _states(env))
    env.h.reset()


def _states(env: Env) -> set[str]:
    return {s.entity_id for s in env.h.states}


async def _reload(env: Env, kind: str) -> None:
    before = env.h.registry.version
    await env.h.ha.registry_updated(kind)
    await wait_until(
        lambda: env.h.registry.version != before and not env.h.registry.stale
    )


async def _get(env: Env, path: str) -> Any:
    status, body, _ = await env.call("GET", f"/directory/{path}")
    assert status == 200, body
    return body


async def _ids(env: Env, query: str) -> list[str]:
    return [e["entity_id"] for e in (await _get(env, f"entities?{query}"))["entities"]]


# ----------------------------------------------------------- the entities


@pytest.mark.parametrize(
    ("query", "found"),
    [
        ("q=READING", ["light.lounge"]),  # the name that a person sees
        ("q=light.loun", ["light.lounge"]),
        ("q=lamp%20lounge", ["light.lounge"]),  # the name and the area
        ("q=ceiling&domain=light", ["light.kitchen", "light.kitchen_spot"]),
        ("area=Kitchen", ["light.kitchen", "number.kitchen_level", "switch.kettle"]),
        ("area=kitchen&domain=switch", ["switch.kettle"]),
        (f"device={DEV_BEDROOM}", ["light.bedroom"]),
        ("q=light.hall", []),  # disabled
        ("q=lamp%20kitchen", []),
        ("area=attic", []),
    ],
)
async def test_a_search_finds_each_entity(
    env: Env, query: str, found: list[str]
) -> None:
    assert await _ids(env, query) == found


async def test_an_entity_outside_the_scope_has_names_only(env: Env) -> None:
    body = await _get(env, "entities?limit=200")
    assert SECRET not in json.dumps(body)
    assert {frozenset(e) for e in body["entities"]} == {frozenset(ROWS["entities"])}
    readable = [e["entity_id"] for e in body["entities"] if e["readable"]]
    assert readable == ["light.kitchen", "switch.kettle"]
    assert body["total"] == len(body["entities"])
    assert (body["next_offset"], body["warning"]) == (None, None)
    one = await _get(env, "entities/light.lounge")
    assert one == {
        "entity_id": "light.lounge",
        "name": "Reading lamp",
        "domain": "light",
        "device": None,
        "device_id": None,
        "area": "Lounge",
        "hidden": False,
        "readable": False,
        "note": None,
        "note_cut": False,
        "note_version": note_version("entry-of-light.lounge", ""),
        "warning": None,
    }
    assert (await _get(env, "entities/lock.front"))["hidden"] is True
    # The directory gives no right: the states of HA stay closed.
    assert (await env.call("GET", "/ha/api/states/light.lounge"))[0] == 404


async def test_an_agent_with_no_ha_access_has_the_directory(env: Env) -> None:
    await env.rescope(NOTHING)
    body = await _get(env, "entities?q=lounge")
    assert body["entities"]
    assert {e["readable"] for e in body["entities"]} == {False}
    assert (await _get(env, "devices"))["devices"]
    assert (await _get(env, "integrations"))["integrations"]
    assert (await env.call("GET", "/ha/api/states"))[0] == 403


async def test_unknown_and_disabled_entities_are_not_found(env: Env) -> None:
    for path in ("entities/light.nothing", "entities/light.hall", "devices/nothing"):
        status, body, _ = await env.call("GET", f"/directory/{path}")
        assert (status, body["error"]["code"]) == (404, "not_found")


@pytest.mark.parametrize(
    "query",
    [
        *("limit=0", "limit=201", "limit=x", "offset=-1"),
        *("area=a&area=b", "name=lamp", "q=" + "x" * 201),
    ],
)
async def test_a_wrong_query_is_a_bad_request(env: Env, query: str) -> None:
    status, body, _ = await env.call("GET", f"/directory/entities?{query}")
    assert (status, body["error"]["code"]) == (400, "bad_request")


async def test_the_pages_hold_each_entity_once(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    every = await _ids(env, "limit=200")

    async def walk(limit: int) -> list[int]:
        found: list[str] = []
        sizes = []
        offset: int | None = 0
        while offset is not None:
            page = await _get(env, f"entities?limit={limit}&offset={offset}")
            found += [e["entity_id"] for e in page["entities"]]
            sizes.append(len(json.dumps(page["entities"], ensure_ascii=False)))
            offset = page["next_offset"]
        assert found == every
        return sizes

    assert len(await walk(5)) == 4
    # A page also ends at a size, for each limit.
    monkeypatch.setattr(directory, "PAGE_BYTES", 600)
    assert max(await walk(200)) <= 600


async def test_a_new_name_shows_at_once_and_a_new_id_with_no_restart(env: Env) -> None:
    ha = env.h.ha
    await ha.set_state("light.lounge", "on", LAMP | {"friendly_name": "Night lamp"})
    await wait_until(lambda: "Night" in str(env.h.states.get("light.lounge")))
    assert await _ids(env, "q=night") == ["light.lounge"]
    # HA moves the state, changes the registry and sends the event.
    ha.remove_state("light.lounge")
    ha.set_state("light.night", "on", LAMP | {"friendly_name": "Night lamp"})
    ha.entry("entity", "light.lounge")["entity_id"] = "light.night"
    await ha.registry_changed("entity", "light.night", old_entity_id="light.lounge")
    await wait_until(lambda: "light.night" in _states(env))
    # The old ID is gone also before the registry loads again.
    assert await _ids(env, "q=night") == ["light.night"]
    await wait_until(lambda: "light.night" in env.h.registry.current().entities)
    found = await _get(env, "entities?q=night")
    assert [(e["entity_id"], e["area"]) for e in found["entities"]] == [
        ("light.night", "Lounge")
    ]


async def test_an_outage_gives_the_old_names_with_a_warning(env: Env) -> None:
    await _get(env, "integrations")
    await env.h.ha.restart()
    await wait_until(lambda: env.h.states.stale)
    for path in ("entities?q=reading", "devices?q=ceiling", "integrations?q=hue"):
        body = await _get(env, path)
        assert body["total"] >= 1
        assert body["warning"] == directory.OUTAGE
    assert (await _get(env, "entities/light.lounge"))["warning"] == directory.OUTAGE
    env.h.ha.up()


# ------------------------------------------- the devices, the integrations


async def test_a_device_has_no_secret(env: Env) -> None:
    body = await _get(env, "devices")
    assert SECRET not in json.dumps(body)
    assert {frozenset(d) for d in body["devices"]} == {frozenset(ROWS["devices"])}
    [found] = (await _get(env, "devices?q=acme%20kitchen"))["devices"]
    assert found == {
        "device_id": DEV_KITCHEN,
        "name": "Kitchen ceiling",
        "manufacturer": "Acme",
        "model": "L1",
        "area": "Kitchen",
        "integration": "hue",
        "entity_count": 3,
        "entities": ["light.kitchen", "light.kitchen_spot", "number.kitchen_level"],
        "note": None,
        "note_cut": False,
    }
    whole = found | {"note_version": note_version(DEV_KITCHEN, ""), "warning": None}
    assert await _get(env, f"devices/{DEV_KITCHEN}") == whole
    assert (await _get(env, "devices?integration=hue&area=kitchen"))["total"] == 1
    assert (await _get(env, "devices?integration=zha"))["total"] == 0


async def test_a_disabled_device_stays_out(env: Env) -> None:
    env.h.ha.entry("device", DEV_KITCHEN)["disabled_by"] = "user"
    await _reload(env, "device")
    assert (await _get(env, "devices?q=acme"))["total"] == 0
    assert (await env.call("GET", f"/directory/devices/{DEV_KITCHEN}"))[0] == 404


@pytest.mark.parametrize(
    ("title", "shown"),
    [
        ("192.0.2.17", "…"),  # what Ping makes
        ("Ping 192.0.2.17", "Ping …"),
        ("Printer (192.0.2.17:631)", "Printer (…)"),
        ("host.192.0.2.17", "host.…"),
        ("2001:db8::17", "…"),
        ("Router fe80::1%eth0", "Router …"),
        ("IP:fe80::17", "IP:…"),
        ("fe80::17/64", "…"),
        ("(::1)", "(…)"),
        ("2001:db8:0:0:0:0:0:17", "…"),
        ("::ffff:192.0.2.17", "…"),
        ("Camera [2001:db8::17]:8123", "Camera …"),
        ("Tag AA:BB:CC:DD:EE:0F", "Tag …"),
        ("Tag aa-bb-cc-dd-ee-0f", "Tag …"),
        ("Tag aabb.ccdd.ee0f", "Tag …"),
        ("plug-AABBCCDDEE0F", "plug-…"),
        ("https://cam.example.com/x?token=1 door", "… door"),
        ("rtsp://user:pass@cam.example.com", "…"),
        ("Mail of ann@example.com", "Mail of …"),
        ("<ann@example.com>", "<…>"),
        # These are no addresses.
        ("Bridge 2", "Bridge 2"),
        ("Backup 10:30:00", "Backup 10:30:00"),
        ("Version 2026.12.3", "Version 2026.12.3"),
        ("Home: lights @ night", "Home: lights @ night"),
        ("Dead beef cafe", "Dead beef cafe"),
        ("Cafe::Door", "Cafe::Door"),
        ("Lights :: hall", "Lights :: hall"),
    ],
)
async def test_a_title_has_no_address(env: Env, title: str, shown: str) -> None:
    """Review MUST 1: also a search does not find the address."""
    entry = {"entry_id": "p1", "domain": "ping", "title": title, "state": "loaded"}
    env.h.ha.handlers["config_entries/get"] = lambda *_: [entry]
    [row] = (await _get(env, "integrations?q=ping"))["integrations"]
    assert row["title"] == shown
    if shown != title:
        for word in ("192.0.2", "db8", "fe80", "0f", "example", "token"):
            if word in title.casefold():
                found = await _get(env, f"integrations?q={word}")
                assert found["total"] == 0, word


@pytest.mark.parametrize(
    "address", ["private01@example.test", "192.0.2.17", "fe80::17"]
)
def test_a_cut_title_has_no_part_of_an_address(address: str) -> None:
    """Second review, MUST 1: for each place of the address in a long title. The
    last title gets short, so its end shows."""
    for size in range(MAX_RAW + 5):
        xs = "x" * size + " "
        for filler in (xs, "ab " * (size // 3), "x://" + xs):
            shown = public_title(filler + address + " end")
            assert len(shown) <= MAX_SHOWN + 1
            left = shown.replace("x", "").replace("ab", "")
            assert set(left) <= set(" …end"), (size, shown)


def test_a_long_title_with_no_space_is_hidden() -> None:
    assert public_title("x" * (MAX_RAW + 1)) == "…"
    assert public_title("x" * MAX_RAW) == "x" * MAX_SHOWN + "…"


@pytest.mark.parametrize(
    "part",
    ["a", "1", "f", ":", "1.", "a.", "ab:", "ab-", "a:", "::", "@", "a@", "[", "+"],
)
def test_the_time_of_a_title_grows_with_its_length(part: str) -> None:
    """Second review, MUST 2. 30,000 characters take some ms. When the time grows
    with the square, they take half a minute. The app gives 500 characters at most."""
    start = time.process_time()
    masked(part * (30_000 // len(part)))
    assert time.process_time() - start < 3


async def test_the_event_loop_runs_while_the_app_reads_the_titles(env: Env) -> None:
    entries = [
        {"entry_id": f"e{n}", "domain": "x", "title": "ab" * 250, "state": "loaded"}
        for n in range(1000)
    ]
    turns = 0

    async def count() -> None:
        nonlocal turns
        while True:
            turns += 1
            await asyncio.sleep(0)

    counter = asyncio.create_task(count())
    found = await directory._integrations(entries)
    counter.cancel()
    assert (len(found), turns >= 1000 // directory.TITLES) == (1000, True)


async def test_an_integration_has_no_secret(env: Env) -> None:
    body = await _get(env, "integrations")
    assert body["integrations"] == [
        {
            "domain": "hue",
            "title": "Bridge",
            "state": "loaded",
            "devices": 1,
            "entities": 1,
        },
        {
            "domain": "zha",
            "title": "Stick",
            "state": "disabled",
            "devices": 0,
            "entities": 0,
        },
    ]
    assert (await _get(env, "integrations?q=stick"))["total"] == 1
    # One command for many calls.
    assert len(env.h.ha.commands_of("config_entries/get")) == 1


async def test_the_directory_works_when_ha_refuses_the_integrations(env: Env) -> None:
    del env.h.ha.handlers["config_entries/get"]
    body = await _get(env, "devices?q=acme")
    assert body["devices"][0]["integration"] is None
    assert body["warning"] == directory.NO_ENTRIES
    assert (await _get(env, "entities?q=reading"))["warning"] is None


# ------------------------------------------------------------- the calls


async def test_each_call_counts_and_has_an_audit_row(env: Env) -> None:
    await _get(env, "entities?q=reading")
    await _get(env, "devices")
    rows = await env.audit()
    assert [r["tool"] for r in rows] == [
        "ha.directory_entities",
        "ha.directory_devices",
    ]
    assert json.loads(rows[0]["request"]) == {"q": "reading"}
    assert {(r["code_read"], r["decision"], r["status"]) for r in rows} == {
        (1, "allowed", "ok")
    }
    # The search reads what the app holds.
    assert [c["type"] for c in env.h.ha.ha_commands()] == ["config_entries/get"]
    calls = [env.call("GET", "/directory/entities?limit=1") for _ in range(620)]
    done = [await c for c in calls]
    status, body, headers = done[-1]
    assert (status, body["error"]["code"]) == (429, "rate_limited")
    assert headers["retry-after"]


async def test_a_search_lets_the_event_loop_run(env: Env) -> None:
    """The size of a home must not decide how long the loop waits."""
    for n in range(2000):
        env.h.ha.states[f"sensor.many_{n}"] = {
            **env.h.ha.states["light.lounge"],
            "entity_id": f"sensor.many_{n}",
        }
    await env.h.ha.drop()
    await wait_until(lambda: "sensor.many_1999" in _states(env))
    await wait_until(lambda: env.h.states.current)
    turns = 0

    async def count() -> None:
        nonlocal turns
        while True:
            turns += 1
            await asyncio.sleep(0)

    keep = directory._kept(range(2000), lambda _n: True)
    task = asyncio.create_task(count())
    assert len(await keep) == 2000
    task.cancel()
    assert turns >= 2000 // directory.PART
    assert (await _get(env, "entities?q=many&limit=1"))["total"] == 2000


# ---------------------------------------------------- the own outputs


async def test_an_own_output_has_the_name_and_the_id_of_ha(env: Env) -> None:
    spec = {"name": "Heat power", "platform": "sensor"}
    assert (await env.call("PUT", "/outputs/power", spec))[0] == 201

    async def output() -> tuple[Any, Any, Any]:
        _, body, _ = await env.call("GET", "/outputs")
        [row] = body["outputs"]
        return row["entity_id"], row["friendly_name"], body["names_can_be_old"]

    assert await output() == (None, None, False)
    ha = env.h.ha
    entry: dict[str, Any] = {
        "entity_id": "sensor.heat_power",
        "platform": "hagent",
        "unique_id": f"{env.agent.id}_output_power",
        "labels": [],
        "disabled_by": None,
        "hidden_by": None,
    }
    ha.registry["entity"].append(entry)
    await ha.set_state("sensor.heat_power", "1", {"friendly_name": "Agent Heat power"})
    await ha.registry_changed("entity", "sensor.heat_power", "create")
    await wait_until(lambda: "sensor.heat_power" in env.h.registry.current().entities)
    assert (await output())[:2] == ("sensor.heat_power", "Agent Heat power")
    # A person changes both in HA.
    ha.remove_state("sensor.heat_power")
    entry["entity_id"] = "sensor.boiler"
    await ha.set_state("sensor.boiler", "1", {"friendly_name": "Boiler"})
    await ha.registry_changed(
        "entity", "sensor.boiler", old_entity_id="sensor.heat_power"
    )
    await wait_until(lambda: "sensor.boiler" in env.h.registry.current().entities)
    assert (await output())[:2] == ("sensor.boiler", "Boiler")


async def test_the_area_filter_takes_a_name_with_spaces(env: Env) -> None:
    env.h.ha.entry("area", "lounge")["name"] = "Living room"
    await _reload(env, "area")
    assert "light.lounge" in await _ids(env, f"area={quote('living Room')}")
