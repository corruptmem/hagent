"""The true ``last_reported`` over the link (revision 28, TASK-303)."""

from __future__ import annotations

import time
from typing import Any

from homeassistant.core import HomeAssistant

from .conftest import LinkWorld, messages


async def test_the_app_gets_the_reports_with_the_same_value(
    hass: HomeAssistant, world: LinkWorld
) -> None:
    """More than one message, only the steady entities, and then only the entities
    that reported since the last answer."""

    async def ask(count: int, parts: int, since: float | None) -> list[dict[str, Any]]:
        before = len(world.messages)
        ident = f"q{count}"
        await world.deliver({"type": "last_reported", "id": ident, "since": since})
        await world.until(lambda: len(world.messages) == before + parts)
        found = world.messages[before:]
        assert {(m["type"], m["id"]) for m in found} == {
            ("last_reported_result", ident)
        }
        assert [m["done"] for m in found] == [False] * (parts - 1) + [True]
        assert set(found[0]) == set(messages()["last_reported_result"])
        return found

    names = [f"sensor.steady_{n}" for n in range(1001)]
    at = time.time() - 100
    for name in names:
        hass.states.async_set(name, "20", timestamp=at)
        hass.states.async_set(name, "20", timestamp=at + 10)
    hass.states.async_set("sensor.changed", "1", timestamp=at + 10)
    found = await ask(1, 2, None)
    rows = [row for part in found for row in part["rows"]]
    # The entities of hagent itself can report again too.
    ours = {row[0] for row in rows if "heating" not in row[0]}
    assert ours == set(names)
    assert [r for r in rows if r[0] == names[0]] == [[names[0], at, at + 10]]
    hass.states.async_set(names[3], "20")
    [part] = await ask(2, 1, found[0]["started"])
    assert [r[0] for r in part["rows"] if "heating" not in r[0]] == [names[3]]
