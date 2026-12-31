"""The shared part of the tests of the managed inputs and outputs (TASK-272).

The files ``test_items_*.py`` run on HA Core 2026.10 and on 2026.11. They use
the fixture ``world``. In ``tests/`` it is a real link to the fake app. In
``tests_ha2611/`` a fake client takes the place of the link, because no HA
test plugin supports 2026.11 yet. This module must not import ``conftest``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from typing import Any

import pytest
from custom_components.hagent.const import DOMAIN
from custom_components.hagent.runtime import HagentRuntime
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.helpers import entity_registry as er

type Json = dict[str, Any]

AT = "2026-01-01T08:00:00+00:00"
# Values that no option and no value of the link has, or that are out of
# range. The app must never send them.
GARBAGE: list[Any] = [
    None,
    True,
    False,
    0,
    -1,
    2.5,
    10**400,
    float("inf"),
    float("nan"),
    "",
    "nonsense",
    "x" * 300,
    "\ud800",
    [],
    [1, None],
    ["a", "a", "zone.home", "\ud800"],
    {},
    {"a": [1]},
    "2026-02-30",
    "0001-01-01T00:00:00+23:59",
    "9999-12-31T23:59:59-23:59",
    "2026-01-01T00:00:00",
]


def item(key: str, platform: str, **changes: Any) -> Json:
    """An input or an output with a value time."""
    return {
        "key": key,
        "name": key.replace("_", " ").title(),
        "platform": platform,
        "value": None,
        "value_at": AT,
        "context_id": None,
    } | changes


class World:
    """HA with the integration, and the app on the other side of the link."""

    agent_id = "agent-1"

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        # The commands of the integration that wait for a response.
        self.commands: list[Json] = []
        # The one-way messages of the integration.
        self.messages: list[Json] = []
        # The response of the app to the next commands: data, or an error.
        self.reply: Any = {"status": "queued"}
        self.error: tuple[str, str] | None = None
        self._count = 0

    async def deliver(self, message: Json) -> None:
        """Send a message of the app."""
        raise NotImplementedError

    async def settle(self, key: str, value: str) -> None:
        """Wait until the output sensor ``key`` shows ``value``."""
        raise NotImplementedError

    @property
    def runtime(self) -> HagentRuntime:
        """The runtime of the config entry."""
        raise NotImplementedError

    async def hello(
        self,
        *,
        inputs: list[Json] | None = None,
        outputs: list[Json] | None = None,
    ) -> None:
        """Send the full agent list, as after a connect."""
        found = {"id": self.agent_id, "name": "Heating", "version": 1}
        items = {"inputs": inputs or [], "outputs": outputs or [], "devices": []}
        self.runtime.on_hello({"revision": 23, "agents": [found | items]})
        await self.hass.async_block_till_done()

    async def until(self, ready: Callable[[], bool]) -> None:
        """Wait until ``ready()`` is true."""
        async with asyncio.timeout(30):
            while not ready():  # noqa: ASYNC110 - ready() reads a plain list
                await asyncio.sleep(0.01)

    async def answers(self, count: int) -> list[Json]:
        """Wait until the app has ``count`` one-way messages."""
        await self.until(lambda: len(self.messages) >= count)
        await self.hass.async_block_till_done()
        assert len(self.messages) == count
        return self.messages

    async def push(
        self,
        *,
        inputs: list[Json] | None = None,
        outputs: list[Json] | None = None,
        devices: list[Json] | None = None,
    ) -> None:
        """Send an agent snapshot. A sensor beside the items must get its new
        value each time: a bad item must not stop another entity."""
        self._count += 1
        beside = item("beside", "sensor", value=f"push {self._count}")
        await self.deliver(
            {
                "type": "agent",
                "agent": {
                    "id": self.agent_id,
                    "name": "Heating",
                    "version": 1,
                    "inputs": inputs or [],
                    "outputs": [*(outputs or []), beside],
                    "devices": devices or [],
                },
            }
        )
        await self.settle("beside", f"push {self._count}")

    def entity_id(self, kind: str, platform: str, key: str) -> str | None:
        """The entity ID of an ``input`` or an ``output``."""
        return er.async_get(self.hass).async_get_entity_id(
            platform, DOMAIN, f"{self.agent_id}_{kind}_{key}"
        )

    def entry(self, kind: str, platform: str, key: str) -> er.RegistryEntry:
        entity_id = self.entity_id(kind, platform, key)
        assert entity_id is not None, (kind, platform, key)
        entry = er.async_get(self.hass).async_get(entity_id)
        assert entry is not None
        return entry

    def state(self, kind: str, platform: str, key: str) -> State:
        state = self.hass.states.get(self.entry(kind, platform, key).entity_id)
        assert state is not None, (kind, platform, key)
        return state

    async def call(
        self,
        domain: str,
        service: str,
        key: str,
        data: Mapping[str, Any] | None = None,
        *,
        context: Context | None = None,
    ) -> list[Json]:
        """Call an action of an input. Return the commands that it sent."""
        before = len(self.commands)
        await self.hass.services.async_call(
            domain,
            service,
            {"entity_id": self.entity_id("input", domain, key), **(data or {})},
            blocking=True,
            context=context,
        )
        return self.commands[before:]

    async def sent(
        self,
        domain: str,
        service: str,
        key: str,
        data: Mapping[str, Any] | None = None,
    ) -> Any:
        """The value of the one command that an action of a person sends."""
        user = await self.hass.auth.async_create_user(
            "Person", group_ids=["system-users"]
        )
        context = Context(user_id=user.id)
        found = await self.call(domain, service, key, data, context=context)
        assert len(found) == 1, found
        [command] = found
        assert command["type"] == "input"
        assert (command["agent_id"], command["key"]) == (self.agent_id, key)
        assert (command["user_id"], command["user_name"]) == (user.id, "Person")
        assert command["context_id"] == context.id
        return command["value"]


# The warnings about wall time: the state write of HA, and one step of the event
# loop of ``asyncio`` in debug mode, which the HA test plugin turns on.
TIMING_WARNINGS = {
    (
        "homeassistant.helpers.entity",
        "Updating state for %s (%s) took %.3f seconds. Please %s",
    ),
    ("asyncio", "Executing %s took %.3f seconds"),
}


def timing_warning(record: logging.LogRecord) -> bool:
    """Match a warning about wall time only, which can come from host load."""
    return (
        record.levelno == logging.WARNING
        and (record.name, record.msg) in TIMING_WARNINGS
    )


def problems(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The log records that show an error, or a warning about this
    integration, for example about a deprecated member of HA."""
    return [
        record.getMessage()[:500]
        for record in caplog.records
        if record.levelno >= logging.ERROR
        or (
            record.levelno >= logging.WARNING
            and "hagent" in f"{record.name} {record.getMessage()}"
            and not timing_warning(record)
            # The warning of HA about each custom integration.
            and "has not been tested by Home Assistant" not in record.getMessage()
            and "hagent link" not in record.getMessage()
            # HA warns about a unit or a state class that does not fit the
            # device class of a sensor, and shows the sensor. The app refuses
            # both, and an old output keeps its device class.
            and not record.getMessage().startswith("Entity sensor.")
        )
    ]


async def survives_garbage(
    world: World, caplog: pytest.LogCaptureFixture, kind: str, good: Json
) -> None:
    """Send each value of ``GARBAGE`` in each field of ``good``, first in a new
    entity and then in an entity with a state. No entity stops, and the good
    item shows its state after it."""
    fields = [f for f in good if f not in {"key", "platform"}]
    field: Any = f"{kind}s"
    for turn in (0, 1):
        bad = [
            good
            | {
                "key": f"bad_{name}_{number}",
                name: GARBAGE[(number + turn) % len(GARBAGE)],
            }
            for name in fields
            for number in range(len(GARBAGE))
        ]
        await world.push(**{field: [*bad, good]})
        assert world.state(kind, good["platform"], good["key"]).state
        for each in bad:
            assert world.entity_id(kind, each["platform"], each["key"]) is not None
    await world.push(**{field: [good]})
    found = problems(caplog)
    assert found == [], found[:3]
    assert world.entity_id(kind, good["platform"], f"bad_{fields[0]}_0") is None
