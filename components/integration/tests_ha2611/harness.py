"""HA Core 2026.11 with the platforms of the integration and a fake client.

The harness starts a bare HA with the real registries, the real entity
components and their actions. ``HagentRuntime`` gets its messages directly.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from custom_components.hagent import PLATFORMS
from custom_components.hagent.const import DOMAIN
from custom_components.hagent.link import LinkCommandError
from custom_components.hagent.runtime import HagentRuntime
from custom_components.hagent.values import decode_json
from homeassistant import loader
from homeassistant.auth import auth_manager_from_config
from homeassistant.config_entries import ConfigEntries, ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import category_registry as cr
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import (
    entity,
    frame,
    restore_state,
    translation,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import floor_registry as fr
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers import label_registry as lr
from homeassistant.setup import async_setup_component
from tests.world import World

# These need cloud and voice components. Their own tests cover them.
LEFT_OUT = {"ai_task", "conversation"}


class FakeClient:
    """The parts of ``LinkClient`` that the runtime uses."""

    def __init__(self, world: DirectWorld) -> None:
        self.world = world
        self.connected = True
        self.last_error: str | None = None

    async def call(self, kind: str, fields: dict[str, Any], _timeout: float) -> Any:
        self.world.commands.append({"type": kind, **fields})
        if self.world.error is not None:
            raise LinkCommandError(*self.world.error)
        return self.world.reply

    async def send(self, message: dict[str, Any]) -> None:
        self.world.messages.append(message)


class DirectWorld(World):
    """The world without a link."""

    def __init__(self, hass: HomeAssistant, runtime: HagentRuntime) -> None:
        super().__init__(hass)
        self._runtime = runtime

    @property
    def runtime(self) -> HagentRuntime:
        return self._runtime

    async def deliver(self, message: dict[str, Any]) -> None:
        self._runtime.on_message(decode_json(json.dumps(message)))

    async def settle(self, key: str, value: str) -> None:
        await self.hass.async_block_till_done()
        assert self.state("output", "sensor", key).state == value


@contextlib.asynccontextmanager
async def fresh_instance(folder: Path) -> AsyncIterator[DirectWorld]:
    """A new HA instance on the storage of ``folder``. It loads the registries
    that an earlier instance saved, and it saves its own when it stops."""
    hass = HomeAssistant(str(folder))
    hass.config_entries = ConfigEntries(hass, {})
    hass.config_entries._initialized.set()  # a bare test instance
    dr.async_setup(hass)
    for registry in (ar, cr, dr, er, fr, ir, lr):
        await registry.async_load(hass)
    entry: ConfigEntry[HagentRuntime] = ConfigEntry(
        domain=DOMAIN,
        title="hagent",
        data={},
        options={},
        source="user",
        version=1,
        minor_version=1,
        unique_id="installation-1",
        entry_id="hagent-entry",
        discovery_keys={},  # type: ignore[arg-type]
        subentries_data=None,
        state=ConfigEntryState.LOADED,
    )
    hass.config_entries._entries[entry.entry_id] = entry
    try:
        yield await start(hass, HagentRuntime(hass, entry), connect=False)
    finally:
        await hass.async_stop(force=True)


async def start(
    hass: HomeAssistant, runtime: HagentRuntime, *, connect: bool = True
) -> DirectWorld:
    """Start the platforms of the integration. ``connect``: give the runtime a
    ``hello`` with no agent, which also removes each entity of an agent."""
    loader.async_setup(hass)
    entity.async_setup(hass)
    frame.async_setup(hass)
    translation.async_setup(hass)
    await restore_state.async_load(hass)
    hass.auth = await auth_manager_from_config(hass, [], [])
    hass.config.components |= {*LEFT_OUT, DOMAIN}
    world = DirectWorld(hass, runtime)
    client: Any = FakeClient(world)
    runtime.client = client
    runtime.entry.runtime_data = runtime
    platforms = [p for p in PLATFORMS if p not in LEFT_OUT]
    for platform in platforms:
        assert await async_setup_component(hass, platform, {})
    await hass.config_entries.async_forward_entry_setups(runtime.entry, platforms)
    if connect:
        runtime.on_hello({"revision": 23, "agents": []})
    await hass.async_block_till_done()
    return world
