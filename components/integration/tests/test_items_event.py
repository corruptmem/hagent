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

from .world import AT, Json, World, item, survives_garbage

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
