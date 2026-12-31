"""TASK-277: a registry change affects only the calls that depend on it.

Each test runs the tool executor against the fake HA with the sample home. The
safety rule of AGENTS.md: a call outside the scope never reaches HA, also when
the app does not know yet that the call is outside it.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from hagent_app.tools import registry as registry_module
from hagent_app.tools.registry import RegistrySnapshot, parse_snapshot
from helpers.fake_ha import FakeCommandError, FakeHA
from helpers.gate import LISTS, Gate
from helpers.home import DEV_KITCHEN, DEV_THERMO
from helpers.tools import Harness, harness
from helpers.wait import wait_until

KITCHEN = {"tools__ha": {"level": "control", "scope": {"areas": ["kitchen"]}}}


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


@pytest.fixture
def no_pause(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(registry_module, "LOAD_PAUSE_SECONDS", 0.0)


def _control(**scope: Any) -> dict[str, Any]:
    return {"tools__ha": {"level": "control", "scope": scope}}


def _turn_on(entity_id: str | None = None, **target: str) -> dict[str, Any]:
    if entity_id is not None:
        target["entity_id"] = entity_id
    return {"domain": "light", "service": "turn_on", "target": target}


def _full_load(ha: FakeHA) -> RegistrySnapshot:
    return parse_snapshot(
        entities=ha.registry["entity"],
        devices=ha.registry["device"],
        areas=ha.registry["area"],
        floors=ha.registry["floor"],
        labels=ha.registry["label"],
        services=ha.services,
    )


async def _settled(h: Harness) -> None:
    await wait_until(lambda: h.registry.settled() is not None)


# ------------------------------------------------------- criterion 1


@pytest.mark.parametrize(
    ("scope", "target"),
    [
        ({"areas": ["kitchen"]}, {"entity_id": "light.kitchen"}),
        # Entries of other domains change, so no light can enter the area.
        ({"areas": ["kitchen"]}, {"area_id": "kitchen"}),
    ],
)
async def test_a_stream_of_changes_never_stops_an_untouched_call(
    h: Harness,
    monkeypatch: pytest.MonkeyPatch,
    scope: dict[str, Any],
    target: dict[str, str],
) -> None:
    """200 changes, as one each 300 ms for 60 s, at 1/20 of the time. As on
    the live system, each load takes longer than the gap: before TASK-277 no
    load ended until the stream did."""
    gap, load = 0.015, 0.04
    monkeypatch.setattr(registry_module, "LOAD_PAUSE_SECONDS", 0.05)

    async def slow(ha: FakeHA, _msg: dict[str, Any]) -> list[Any]:
        answer = [dict(e) for e in ha.registry["entity"]]
        await asyncio.sleep(load)
        return answer

    agent = await h.agent(**_control(**scope))
    h.ha.handlers[LISTS[0]] = slow
    loads = h.registry.reload_count
    changing = 0
    others = ["sensor.lounge_temp", "climate.lounge", "media_player.lounge"]
    for n in range(200):
        entity_id = others[n % len(others)]
        h.ha.entry("entity", entity_id)["area_id"] = ("lounge", "bedroom")[n % 2]
        if n % 5 == 0:
            await h.ha.registry_changed("device", DEV_THERMO)
        await h.ha.registry_changed("entity", entity_id)
        changing += h.registry.state == "changing"
        result = await h.call(
            agent,
            "ha.call_service",
            {"domain": "light", "service": "turn_on", "target": target},
        )
        assert result.ok, (n, result.error_code, result.error)
        await asyncio.sleep(gap)
    assert changing > 150  # the stream did keep entries in doubt
    # The stream does not hold back the loads either.
    assert h.registry.reload_count - loads >= 5
    assert h.registry.synced
    await _settled(h)
    assert h.registry.current() == _full_load(h.ha)


# ------------------------------------------------------- criterion 2


def _leave(ha: FakeHA) -> tuple[str, str]:
    ha.entry("entity", "switch.kettle")["area_id"] = "lounge"
    return "entity", "switch.kettle"


def _device_area(ha: FakeHA) -> tuple[str, str]:
    ha.entry("device", DEV_KITCHEN)["area_id"] = "lounge"
    return "device", DEV_KITCHEN


def _hide(ha: FakeHA) -> tuple[str, str]:
    ha.entry("entity", "light.kitchen")["hidden_by"] = "user"
    return "entity", "light.kitchen"


def _device_label(ha: FakeHA) -> tuple[str, str]:
    ha.entry("device", DEV_THERMO)["labels"] = []
    return "device", DEV_THERMO


def _area_label(ha: FakeHA) -> tuple[str, str]:
    ha.entry("area", "bedroom")["labels"] = []
    return "area", "bedroom"


def _area_floor(ha: FakeHA) -> tuple[str, str]:
    ha.entry("area", "bedroom")["floor_id"] = "ground"
    return "area", "bedroom"


@pytest.mark.parametrize(
    ("scope", "change", "entity_id"),
    [
        ({"areas": ["kitchen"]}, _leave, "switch.kettle"),
        ({"areas": ["kitchen"]}, _device_area, "light.kitchen"),
        ({"areas": ["kitchen"]}, _hide, "light.kitchen"),
        ({"labels": ["heating"]}, _device_label, "climate.lounge"),
        ({"labels": ["quiet"]}, _area_label, "light.bedroom"),
        ({"floors": ["upstairs"]}, _area_floor, "light.bedroom"),
    ],
)
@pytest.mark.parametrize("level", ["control", "read"])
async def test_an_entity_that_leaves_the_scope_is_refused_at_once(
    h: Harness,
    scope: dict[str, Any],
    change: Callable[[FakeHA], tuple[str, str]],
    entity_id: str,
    level: str,
) -> None:
    agent = await h.agent(tools__ha={"level": level, "scope": scope})
    domain = entity_id.split(".", 1)[0]
    service = "set_temperature" if domain == "climate" else "turn_on"
    call = (
        "ha.call_service" if level == "control" else "ha.get_state",
        {"domain": domain, "service": service, "target": {"entity_id": entity_id}}
        if level == "control"
        else {"entity_id": entity_id},
    )
    assert (await h.call(agent, *call)).ok
    h.reset()
    with Gate(h.ha):
        await h.ha.registry_changed(*change(h.ha))
        await wait_until(lambda: h.registry.state == "changing")
        result = await h.call(agent, *call)
        assert result.error_code == "registry_changing"
        assert "try again in a few seconds" in str(result.error)
        assert h.ha.commands_of("call_service") == []
    await _settled(h)
    assert (await h.call(agent, *call)).error_code == "out_of_scope"
    assert h.ha.commands_of("call_service") == []


@pytest.mark.usefixtures("no_pause")
async def test_an_entity_that_enters_the_scope_works_after_the_load(
    h: Harness,
) -> None:
    agent = await h.agent(**KITCHEN)
    call = ("ha.call_service", _turn_on("light.hall"))
    assert (await h.call(agent, *call)).error_code == "out_of_scope"
    with Gate(h.ha):
        h.ha.entry("entity", "light.hall")["area_id"] = "kitchen"
        await h.ha.registry_changed("entity", "light.hall")
        await wait_until(lambda: h.registry.state == "changing")
        assert (await h.call(agent, *call)).error_code == "registry_changing"
        # The area can hold it now, and the app does not know. It does not
        # switch only a part of the lights in silence.
        area = await h.call(agent, "ha.call_service", _turn_on(area_id="kitchen"))
        assert area.error_code == "registry_changing"
        assert (await h.call(agent, "ha.call_service", _turn_on("light.kitchen"))).ok
        # An entity that no change touched, and that is outside, is outside.
        lounge = await h.call(agent, "ha.call_service", _turn_on("light.lounge"))
        assert lounge.error_code == "out_of_scope"
    await _settled(h)
    h.reset()
    assert (await h.call(agent, *call)).ok
    assert (await h.call(agent, "ha.call_service", _turn_on(area_id="kitchen"))).ok
    sent = h.ha.commands_of("call_service")[-1]
    assert sent["target"] == {"entity_id": ["light.hall", "light.kitchen"]}


async def test_a_removed_entity_is_refused(h: Harness) -> None:
    agent = await h.agent(**KITCHEN)
    with Gate(h.ha):
        h.ha.registry["entity"].remove(h.ha.entry("entity", "light.kitchen"))
        await h.ha.registry_changed("entity", "light.kitchen", "remove")
        await wait_until(lambda: h.registry.state == "changing")
        result = await h.call(agent, "ha.call_service", _turn_on("light.kitchen"))
        assert result.error_code == "registry_changing"
    await _settled(h)
    result = await h.call(agent, "ha.call_service", _turn_on("light.kitchen"))
    assert result.error_code == "out_of_scope"
    assert h.ha.commands_of("call_service") == []


async def test_an_id_that_another_entity_takes_over_is_refused(h: Harness) -> None:
    """A rename puts the old and the new ID in doubt. ``light.kitchen`` was
    in the area of the scope. The ID now belongs to the light of the lounge."""
    agent = await h.agent(**KITCHEN)
    kitchen, lounge = (
        h.ha.entry("entity", e) for e in ("light.kitchen", "light.lounge")
    )
    with Gate(h.ha):
        kitchen["entity_id"] = "light.old_kitchen"
        await h.ha.registry_changed(
            "entity", "light.old_kitchen", old_entity_id="light.kitchen"
        )
        await wait_until(lambda: h.registry.state == "changing")
        assert h.registry.current().doubt.entities == {
            "light.kitchen",
            "light.old_kitchen",
        }
        lounge["entity_id"] = "light.kitchen"
        await h.ha.registry_changed(
            "entity", "light.kitchen", old_entity_id="light.lounge"
        )
        for entity_id in ("light.kitchen", "light.old_kitchen"):
            result = await h.call(agent, "ha.call_service", _turn_on(entity_id))
            assert result.error_code == "registry_changing", entity_id
    await _settled(h)
    result = await h.call(agent, "ha.call_service", _turn_on("light.kitchen"))
    assert result.error_code == "out_of_scope"
    assert h.ha.commands_of("call_service") == []
    assert (await h.call(agent, "ha.call_service", _turn_on("light.old_kitchen"))).ok


@pytest.mark.usefixtures("no_pause")
@pytest.mark.parametrize("command", LISTS)
async def test_a_change_during_each_command_of_a_load(h: Harness, command: str) -> None:
    """The load goes on, but it proves nothing for the entry that changed
    while it ran. The next load does."""
    agent = await h.agent(**KITCHEN)
    loads = h.registry.reload_count
    with Gate(h.ha, command) as gate:
        await h.ha.registry_changed("entity", "input_boolean.guest")
        await gate.waiting.wait()
        # HA read this list before the change, so the load holds old data.
        h.ha.entry("device", DEV_KITCHEN)["area_id"] = "lounge"
        await h.ha.registry_changed("device", DEV_KITCHEN)
        await wait_until(lambda: bool(h.registry.current().doubt.devices))
        second = Gate(h.ha, LISTS[0])
        with second:
            gate.open.set()
            await second.waiting.wait()
            assert h.registry.reload_count == loads + 1
            assert h.registry.current().doubt.devices == {DEV_KITCHEN}
            result = await h.call(agent, "ha.call_service", _turn_on("light.kitchen"))
            assert result.error_code == "registry_changing"
    await _settled(h)
    result = await h.call(agent, "ha.call_service", _turn_on("light.kitchen"))
    assert result.error_code == "out_of_scope"
    assert h.ha.commands_of("call_service") == []


# ------------------------------------------------------- criterion 3


# ------------------------------------------------------- criterion 4 and 5


async def test_a_failed_load_refuses_each_call(
    h: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(registry_module, "RETRY_FIRST_SECONDS", 0.05)
    agent = await h.agent(**KITCHEN)

    def fail(_ha: FakeHA, _msg: dict[str, Any]) -> None:
        raise FakeCommandError("unknown_error", "no")

    for broken in (fail, lambda _ha, _msg: ["not an entry"]):
        h.ha.handlers[LISTS[1]] = broken
        await h.ha.registry_changed("entity", "input_boolean.guest")
        await wait_until(lambda: h.registry.stale)
        assert h.registry.state == "failed"
        result = await h.call(agent, "ha.call_service", _turn_on("light.kitchen"))
        assert result.error_code == "registry_unavailable"
        assert "HA is connected, but the last load" in str(result.error)
        del h.ha.handlers[LISTS[1]]
        await wait_until(lambda: not h.registry.stale)
        assert (await h.call(agent, "ha.call_service", _turn_on("light.kitchen"))).ok


@pytest.mark.usefixtures("no_pause")
async def test_a_reconnect_during_a_load_discards_the_load(h: Harness) -> None:
    """The commands before and after the connect can see different data, and
    no event tells the changes between them."""
    agent = await h.agent(**KITCHEN)
    with Gate(h.ha, LISTS[1]) as gate:
        await h.ha.registry_changed("entity", "input_boolean.guest")
        await gate.waiting.wait()
        loads = h.registry.reload_count
        await h.ha.restart()
        await wait_until(lambda: h.registry.stale)
        assert h.registry.status()["state"] == "disconnected"
        assert "not connected to HA" in h.registry.problem
        result = await h.call(agent, "ha.call_service", _turn_on("light.kitchen"))
        assert result.error_code == "registry_unavailable"
        assert "not connected to HA" in str(result.error)
        h.ha.entry("device", DEV_KITCHEN)["area_id"] = "lounge"  # no event
        gate.waiting.clear()
        h.ha.up()
        await gate.waiting.wait()
        assert h.registry.reload_count == loads
        assert h.registry.status()["state"] == "loading"
        result = await h.call(agent, "ha.call_service", _turn_on("light.kitchen"))
        assert result.error_code == "registry_unavailable"
    await _settled(h)
    await wait_until(lambda: not h.states.stale)
    result = await h.call(agent, "ha.call_service", _turn_on("light.kitchen"))
    assert result.error_code == "out_of_scope"
    assert h.ha.commands_of("call_service") == []


# ------------------------------------------------------- the other users


async def test_a_new_device_in_the_service_data_is_seen(h: Harness) -> None:
    """The scan of the service data must look for IDs that no load shows. A
    snapshot without the entries in doubt would let this call through."""
    agent = await h.agent(**_control(entities=["media_player.lounge"]))
    new = "f" * 32
    call = {
        "domain": "media_player",
        "service": "join",
        "target": {"entity_id": "media_player.lounge"},
        "data": {"group_members": [new]},
    }
    with Gate(h.ha):
        h.ha.registry["device"].append({"id": new, "area_id": "lounge", "labels": []})
        h.ha.registry["entity"].append(
            {"entity_id": "media_player.new", "device_id": new, "labels": []}
        )
        await h.ha.registry_changed("device", new, "create")
        await h.ha.registry_changed("entity", "media_player.new", "create")
        await wait_until(lambda: bool(h.registry.current().doubt.devices))
        result = await h.call(agent, "ha.call_service", call)
        assert result.error_code == "registry_changing"
        named = {**call, "data": {"group_members": ["media_player.new"]}}
        result = await h.call(agent, "ha.call_service", named)
        assert result.error_code == "out_of_scope"
    await _settled(h)
    result = await h.call(agent, "ha.call_service", call)
    assert result.error_code == "out_of_scope"
    assert h.ha.commands_of("call_service") == []
