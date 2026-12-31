"""TASK-289: the directory of the machine channel (design-machine section 5.18).

The directory gives the names of everything in HA to each agent, also outside its
scope. So the tests prove what it never gives: a state, another attribute, or a
secret of a device or an integration.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from hagent_app.tools import registry as registry_module
from hagent_app.tools.notes import note_version
from helpers.home import DEV_KITCHEN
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


# ----------------------------------------------------------- the entities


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


@pytest.mark.parametrize(
    ("title", "shown"),
    [
        ("Ping 192.0.2.17", "Ping …"),
        ("Printer (192.0.2.17:631)", "Printer (…)"),
        ("Router fe80::1%eth0", "Router …"),
        ("Camera [2001:db8::17]:8123", "Camera …"),
        ("Tag AA:BB:CC:DD:EE:0F", "Tag …"),
        ("https://cam.example.com/x?token=1 door", "… door"),
        ("rtsp://user:pass@cam.example.com", "…"),
        ("Mail of ann@example.com", "Mail of …"),
        ("Bridge 2", "Bridge 2"),
        ("Backup 10:30:00", "Backup 10:30:00"),
        ("Cafe::Door", "Cafe::Door"),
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


# ---------------------------------------------------- the own outputs
