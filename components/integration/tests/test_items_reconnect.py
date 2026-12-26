"""The cleanup after a connect, for each new kind (TASK-272).

After a connect, the app sends the full agent list. An item that left the list
while the link was down has an entity in HA that no snapshot drops.

These tests also run on HA Core 2026.11 (``tests/world.py``)."""

from __future__ import annotations

import pytest

from .world import AT, Json, World, item

VALUES: dict[str, Json] = {
    "sensor": {"value": "a"},
    "binary_sensor": {"value": True},
    "button": {},
    "select": {"options": ["a"], "value": "a"},
    "number": {"value": 1},
    "text": {"value": "a"},
    "switch": {"value": True},
    "date": {"value": "2026-01-02"},
    "time": {"value": "10:00:00"},
    "datetime": {"value": AT},
    "climate": {"hvac_modes": ["heat"], "value": {"hvac_mode": "heat"}},
    "fan": {"value": {"on": True}},
    "light": {"value": {"on": True}},
    "todo": {"value": []},
    "event": {"event_types": ["ring"], "value": "ring"},
    "device_tracker": {"value": {"in_zones": []}},
    "image": {"value": {"sha256": "a" * 64}},
}
# Written out: a platform that is missing in the runtime must fail here.
INPUTS = "button select number text switch date time datetime climate fan light todo"
OUTPUTS = "sensor binary_sensor event image device_tracker fan todo"
KINDS = [("input", p) for p in INPUTS.split()] + [
    ("output", p) for p in OUTPUTS.split()
]


def named(platform: str, key: str = "one") -> Json:
    return item(key, platform, **VALUES[platform])


@pytest.mark.parametrize(("kind", "platform"), KINDS)
async def test_a_connect_removes_the_items_that_left(
    world: World, kind: str, platform: str
) -> None:
    async def hello(*items: Json) -> None:
        if kind == "input":
            await world.hello(inputs=[*items])
        else:
            await world.hello(outputs=[*items])

    other = "sensor" if kind == "output" else "switch"
    if platform == other:
        other = "binary_sensor" if kind == "output" else "text"
    await hello(named(platform), named(platform, "stays"))
    assert world.state(kind, platform, "one").state != "unavailable"
    # The runtime forgets the old list, as after a restart. The registry of HA
    # still has the entity.
    world.runtime.agents.clear()
    await hello(named(platform, "stays"))
    assert world.entity_id(kind, platform, "one") is None
    assert world.state(kind, platform, "stays").state != "unavailable"
    # The key comes back with another platform, and then with the first one.
    for now, gone in ((platform, other), (other, platform), (platform, other)):
        await hello(named(now), named(platform, "stays"))
        assert world.state(kind, now, "one").state != "unavailable"
        assert world.entity_id(kind, gone, "one") is None


@pytest.mark.parametrize("platform", ["fan", "todo"])
async def test_a_connect_keeps_the_other_item_with_the_same_key(
    world: World, platform: str
) -> None:
    both = [named(platform)]
    await world.hello(inputs=both, outputs=both)
    await world.hello(outputs=both)
    assert world.entity_id("input", platform, "one") is None
    assert world.state("output", platform, "one").state != "unavailable"
    await world.hello(inputs=both, outputs=both)
    await world.hello(inputs=both)
    assert world.entity_id("output", platform, "one") is None
    assert world.state("input", platform, "one").state != "unavailable"
