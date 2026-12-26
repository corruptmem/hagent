"""The event output and its delivery (TASK-272).

These tests also run on HA Core 2026.11 (``tests/world.py``)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from custom_components.hagent import events
from custom_components.hagent.event import HagentOutputEvent
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import Event, callback
from homeassistant.helpers import entity_registry as er

from .world import AT, GARBAGE, Json, World, item, problems, survives_garbage

BELL = item(
    "bell",
    "event",
    event_types=["ring", "knock"],
    device_class="doorbell",
    value=None,
    value_at=None,
)
RUNG = BELL | {"value": "ring", "value_at": AT, "attributes": {"door": "front"}}


def event(number: int, kind: Any = "ring", **changes: Any) -> Json:
    return {
        "type": "output_event",
        "agent_id": "agent-1",
        "key": "bell",
        "id": f"event-{number}",
        "event_type": kind,
        "attributes": {"number": number},
        "context_id": f"context-{number}",
        "at": AT,
    } | changes


def ok(number: int) -> Json:
    return {"type": "output_event_result", "id": f"event-{number}", "ok": True}


def codes(messages: list[Json]) -> list[str | None]:
    return [None if m["ok"] else m["error"]["code"] for m in messages]


def watch(world: World) -> list[Event[Any]]:
    """The state changes of the event entity from now on."""
    found: list[Event[Any]] = []

    @callback
    def seen(change: Event[Any]) -> None:
        if change.data["entity_id"].startswith("event."):
            found.append(change)

    world.hass.bus.async_listen("state_changed", seen)
    return found


async def test_a_bad_event_output_stops_no_entity(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    await survives_garbage(world, caplog, "output", RUNG)


async def test_each_event_fires_once_and_in_order(world: World) -> None:
    await world.push(outputs=[BELL])
    state = world.state("output", "event", "bell")
    assert state.state == STATE_UNKNOWN
    assert state.attributes["event_types"] == ["ring", "knock"]
    assert state.attributes["device_class"] == "doorbell"
    changes = watch(world)
    # Two equal events are two events. The third message repeats an ID.
    for each in (event(1), event(2), event(2), event(3, "knock")):
        await world.deliver(each)
    assert await world.answers(3) == [ok(1), ok(2), ok(3)]
    shown = [c.data["new_state"] for c in changes]
    assert [s.attributes["number"] for s in shown] == [1, 2, 3]
    assert [s.attributes["event_type"] for s in shown] == ["ring", "ring", "knock"]
    assert [s.context.id for s in shown] == ["context-1", "context-2", "context-3"]
    assert len({s.state for s in shown}) == 3


async def test_a_snapshot_never_fires(world: World) -> None:
    await world.push(outputs=[BELL])
    await world.deliver(event(1))
    await world.answers(1)
    before = world.state("output", "event", "bell")
    changes = watch(world)
    later = {"value": "knock", "value_at": "2027-01-01T00:00:00+00:00"}
    await world.push(outputs=[RUNG])
    await world.push(outputs=[RUNG | later])
    assert changes == []
    assert world.state("output", "event", "bell") == before


async def test_a_new_entity_shows_the_last_event_of_the_snapshot(
    world: World,
) -> None:
    await world.push(outputs=[RUNG])
    state = world.state("output", "event", "bell")
    assert state.state == "2026-01-01T08:00:00.000+00:00"
    assert state.attributes["event_type"] == "ring"
    assert state.attributes["door"] == "front"
    # The same key again, with no event: the old event does not come back.
    await world.push(outputs=[])
    await world.push(outputs=[BELL])
    assert world.state("output", "event", "bell").state == STATE_UNKNOWN


def hold(monkeypatch: pytest.MonkeyPatch) -> asyncio.Event:
    """Make HA wait before it adds an event entity. Set the result to go on."""
    release = asyncio.Event()
    add = HagentOutputEvent.async_added_to_hass

    async def held(self: HagentOutputEvent) -> None:
        await release.wait()
        await add(self)

    monkeypatch.setattr(HagentOutputEvent, "async_added_to_hass", held)
    return release


async def deliver_before_the_entity(world: World, count: int) -> None:
    """Send the snapshot and then the events, while HA adds the entity."""
    agent = {"id": "agent-1", "name": "Heating", "version": 1, "outputs": [BELL]}
    world.runtime.on_message({"type": "agent", "agent": agent})
    for number in range(1, count + 1):
        world.runtime.on_message(event(number))
    await asyncio.sleep(0)
    entity_id = world.entity_id("output", "event", "bell")
    assert entity_id is None or world.hass.states.get(entity_id) is None


async def test_an_event_waits_until_ha_added_the_entity(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = hold(monkeypatch)
    changes = watch(world)
    await deliver_before_the_entity(world, 2)
    assert world.messages == []
    release.set()
    assert await world.answers(2) == [ok(1), ok(2)]
    # The first state of the entity comes before the events.
    shown = [c.data["new_state"] for c in changes]
    assert shown[0].state == STATE_UNKNOWN
    assert [s.attributes.get("number") for s in shown] == [None, 1, 2]


async def test_an_event_whose_entity_never_comes_gets_an_error(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(events, "EVENT_WAIT", 0.05)
    release = hold(monkeypatch)
    await deliver_before_the_entity(world, 1)
    await world.until(lambda: len(world.messages) == 1)
    assert codes(world.messages) == ["not_ready"]
    release.set()
    await world.hass.async_block_till_done()
    assert world.state("output", "event", "bell").state == STATE_UNKNOWN


async def test_an_event_waits_until_its_entity_is_available(world: World) -> None:
    changes = watch(world)
    await world.push(outputs=[BELL | {"available": False}])
    for number in (1, 2):
        await world.deliver(event(number))
    await world.push(outputs=[BELL | {"available": False, "icon": "mdi:bell"}])
    assert world.messages == []
    await world.push(outputs=[BELL])
    assert await world.answers(2) == [ok(1), ok(2)]
    numbers = [c.data["new_state"].attributes.get("number") for c in changes]
    assert [n for n in numbers if n is not None] == [1, 2]


async def test_an_event_never_fires_late(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(events, "EVENT_WAIT", 0.05)
    await world.push(outputs=[BELL | {"available": False}])
    await world.deliver(event(1))
    assert codes(await world.answers(1)) == ["not_ready"]
    await world.push(outputs=[BELL])
    assert world.state("output", "event", "bell").state == STATE_UNKNOWN
    # A later event is not behind the old one.
    await world.deliver(event(2))
    assert codes(await world.answers(2)) == ["not_ready", None]


async def test_an_event_that_ha_cannot_show_gets_an_error(world: World) -> None:
    await world.push(outputs=[BELL, item("plain", "sensor", value="a")])
    refused = [
        (event(1, key="other"), "unknown_output"),
        (event(2, key="plain"), "unknown_output"),
        (event(3, agent_id="nobody"), "unknown_output"),
        (event(4, "bark"), "invalid_event"),
        (event(5, attributes=[1]), "invalid_event"),
    ]
    for message, _code in refused:
        await world.deliver(message)
    messages = await world.answers(len(refused))
    assert codes(messages) == [code for _message, code in refused]
    assert all(m["error"]["message"] for m in messages)
    assert world.state("output", "event", "bell").state == STATE_UNKNOWN


async def test_an_event_of_a_disabled_entity_gets_an_error(world: World) -> None:
    await world.push(outputs=[BELL | {"enabled_default": False}])
    assert world.entry("output", "event", "bell").disabled_by is not None
    await world.deliver(event(1))
    assert codes(await world.answers(1)) == ["entity_disabled"]


async def test_garbage_in_an_event_raises_nothing(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    await world.push(outputs=[BELL])
    fields = ("agent_id", "key", "id", "event_type", "attributes", "context_id", "at")
    number = 0
    for name in fields:
        for value in GARBAGE:
            number += 1
            await world.deliver(event(number, **{name: value}))
    await world.push(outputs=[BELL])
    await world.deliver(event(9999))
    await world.until(lambda: ok(9999) in world.messages)
    assert problems(caplog) == []


async def test_an_event_attribute_does_not_replace_a_field_of_ha(
    world: World,
) -> None:
    await world.push(outputs=[BELL])
    attributes = {"event_type": "knock", "friendly_name": "x", "a": {"b": [1]}}
    await world.deliver(event(1, attributes=attributes))
    await world.answers(1)
    state = world.state("output", "event", "bell")
    assert state.attributes["event_type"] == "ring"
    assert state.attributes["friendly_name"] != "x"
    assert state.attributes["a"] == {"b": [1]}


async def test_a_doorbell_without_a_ring_has_no_device_class(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    await world.push(outputs=[BELL | {"event_types": ["knock"]}])
    state = world.state("output", "event", "bell")
    assert "device_class" not in state.attributes
    assert problems(caplog) == []


async def test_a_key_changes_its_platform(world: World) -> None:
    """Each new output platform takes over a key, and gives it back."""
    values: dict[str, Json] = {
        "event": BELL,
        "device_tracker": item("bell", "device_tracker", value={"in_zones": []}),
        "image": item("bell", "image"),
        "fan": item("bell", "fan", value={"on": True}),
        "todo": item("bell", "todo", value=[]),
        "sensor": item("bell", "sensor", value="a"),
    }
    order = [*values, *values]
    for platform in order:
        await world.push(outputs=[values[platform]])
        assert world.state("output", platform, "bell").state != "unavailable"
        for other in values:
            found = world.entity_id("output", other, "bell")
            assert (found is not None) == (other == platform)
    # The event entity of the second turn takes events.
    await world.push(outputs=[BELL])
    await world.deliver(event(1))
    assert await world.answers(1) == [ok(1)]


async def test_an_input_key_changes_its_platform(world: World) -> None:
    values: dict[str, Json] = {
        "date": item("one", "date", value="2026-01-02"),
        "time": item("one", "time", value="10:00:00"),
        "datetime": item("one", "datetime", value=AT),
        "climate": item("one", "climate", hvac_modes=["heat"], value={}),
        "fan": item("one", "fan", value={"on": True}),
        "todo": item("one", "todo", value=[]),
        "switch": item("one", "switch", value=True),
    }
    for platform in [*values, *values]:
        await world.push(inputs=[values[platform]])
        assert world.state("input", platform, "one").state != "unavailable"
        entries = er.async_get(world.hass).entities.values()
        found = [e for e in entries if e.unique_id == "agent-1_input_one"]
        assert [e.domain for e in found] == [platform]
