"""A change of the unit of a sensor or a number (TASK-279).

The app clears the value when the unit changes. These tests check the side of
the integration: the entity shows no value with the new unit until the app
sends one, live and after a restart. Another option keeps the value.

These tests also run on HA Core 2026.11 (``tests/world.py``)."""

from __future__ import annotations

from typing import Any

import pytest
from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, callback

from .world import World, item

KINDS = [("output", "sensor"), ("input", "number")]
LATER = "2026-01-01T09:00:00+00:00"


def temperature(platform: str, **changes: Any) -> dict[str, Any]:
    return (
        item(
            "t",
            platform,
            unit="°C",
            device_class="temperature",
            min=-100,
            max=500,
            value=20,
        )
        | changes
    )


async def send(world: World, kind: str, value: dict[str, Any]) -> None:
    if kind == "input":
        await world.push(inputs=[value])
    else:
        await world.push(outputs=[value])


@pytest.mark.parametrize(("kind", "platform"), KINDS)
@pytest.mark.parametrize("restart", [False, True], ids=["live", "restart"])
async def test_a_cleared_value_with_a_new_unit_is_unknown(
    world: World, kind: str, platform: str, restart: bool
) -> None:
    await send(world, kind, temperature(platform))
    assert float(world.state(kind, platform, "t").state) == 20
    changed = temperature(platform, unit="°F", value=None, value_at=None)
    entity_id = world.entry(kind, platform, "t").entity_id
    seen: list[str] = []

    @callback
    def record(event: Event[EventStateChangedData]) -> None:
        new = event.data["new_state"]
        if event.data["entity_id"] == entity_id and new is not None:
            seen.append(new.state)

    world.hass.bus.async_listen(EVENT_STATE_CHANGED, record)
    if restart:
        # The runtime forgets the agent, as after a restart. The registry of
        # HA keeps the entity and the old unit.
        world.runtime.agents.clear()
        if kind == "input":
            await world.hello(inputs=[changed])
        else:
            await world.hello(outputs=[changed])
    else:
        await send(world, kind, changed)
    assert world.state(kind, platform, "t").state == STATE_UNKNOWN
    # HA records no state with the old value after the change.
    assert seen
    assert set(seen) == {STATE_UNKNOWN}


@pytest.mark.parametrize(("kind", "platform"), KINDS)
async def test_another_option_keeps_the_value(
    world: World, kind: str, platform: str
) -> None:
    await send(world, kind, temperature(platform))
    await send(world, kind, temperature(platform, name="Other", icon="mdi:fire"))
    state = world.state(kind, platform, "t")
    assert float(state.state) == 20
    assert state.attributes["icon"] == "mdi:fire"
    await send(world, kind, temperature(platform, value=21, value_at=LATER))
    assert float(world.state(kind, platform, "t").state) == 21
