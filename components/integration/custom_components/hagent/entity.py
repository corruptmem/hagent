"""Base classes of the hagent entities."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, cast

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.json import json_bytes

from .const import (
    DEVICE_MODEL,
    DOMAIN,
    MANUFACTURER,
    OUTPUTS_WITHHELD,
    RESERVED_ATTRIBUTES,
    signal_agent,
    signal_agents,
    signal_connection,
)
from .invoke import result_data
from .link import LinkCommandError, LinkError
from .runtime import (
    Agent,
    HagentRuntime,
    device_identifier,
    device_version,
    input_unique_id,
    output_device,
    output_unique_id,
)

type HagentConfigEntry = ConfigEntry[HagentRuntime]

# The source of an entity before its first state write.
_UNSEEN: Any = object()


class HagentAgentEntity(Entity):
    """An entity of one agent device."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, runtime: HagentRuntime, agent_id: str, key: str) -> None:
        self.runtime = runtime
        self.agent_id = agent_id
        self._attr_unique_id = f"{agent_id}_{key}"
        agent = runtime.agents.get(agent_id, {})
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, agent_id)},
            name=str(agent.get("name") or agent_id),
            manufacturer=MANUFACTURER,
            model="Agent",
            sw_version=device_version(agent),
        )
        # The agent device. ``device_info`` of an output or an input can give a
        # managed device instead (TASK-137, TASK-271).
        self._agent_device_info: DeviceInfo | None = cast(
            DeviceInfo | None, self._attr_device_info
        )
        self._seen: Any = _UNSEEN

    def _device_info_of(self, item: Mapping[str, Any]) -> DeviceInfo | None:
        """The device of an output or an input: the managed device that it
        names, or the agent device."""
        agent = self.agent
        devices = self.runtime.index(agent).devices
        device = output_device(devices, item)
        if device is None:
            return self._agent_device_info
        found = (devices or {}).get(device, {})
        return DeviceInfo(
            identifiers={(DOMAIN, device_identifier(self.agent_id, device))},
            name=self.runtime.managed_device_name(agent, device),
            manufacturer=MANUFACTURER,
            model=str(found.get("model") or DEVICE_MODEL),
        )

    @property
    def agent(self) -> Agent:
        """The agent snapshot from the app. Empty if the agent is gone."""
        return self.runtime.agents.get(self.agent_id, {})

    @property
    def available(self) -> bool:
        """Available while the link is open and the app knows the agent."""
        return self.runtime.connected and self.agent_id in self.runtime.agents

    def _source(self) -> Any:
        """The data that the state of the entity shows, with the
        availability (TASK-179). The entity writes its state on an agent
        change only when this changed.

        The default is the state and the extra attributes. The output and
        input entities give the item that they read instead.
        """
        return (self.available, self.state, self.extra_state_attributes)

    async def async_added_to_hass(self) -> None:
        """Write the state again on each change of the agent and on each
        link change. Only a change of this agent reaches the entity."""
        entry_id = self.runtime.entry.entry_id
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, signal_agent(entry_id, self.agent_id), self._async_changed
            )
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, signal_connection(entry_id), self._async_connection
            )
        )
        # HA writes the first state after this method.
        self._seen = self._source()
        self._sync_value_at()

    @callback
    def _async_changed(self, _agent_id: str | None = None) -> None:
        source = self._source()
        if source == self._seen:
            return
        self._seen = source
        self._before_write()
        self.async_write_ha_state()

    def _before_write(self) -> None:
        """Prepare a state write after an agent change."""

    def _sync_value_at(self) -> None:
        """Store the ``value_at`` of the current snapshot as seen.

        HA adds the entity after the platform made it, and a newer snapshot
        can arrive between the two. The first state shows the current value,
        so a later write that does not change the value must not get the
        context of that value (TASK-179, review S1).
        """

    @callback
    def _async_connection(self, _connected: bool) -> None:
        self._seen = self._source()
        self.async_write_ha_state()


def setup_agent_platform(  # noqa: PLR0913, PLR0917
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    platform: str,
    factory: Callable[[HagentRuntime, str], list[Entity]],
    wanted: Callable[[Agent], bool] = lambda _agent: True,
) -> None:
    """Add the entities of ``platform`` for each new agent, now and later."""
    runtime = entry.runtime_data

    @callback
    def add_new() -> None:
        tracked = runtime.tracked(platform)
        new: list[Entity] = []
        for agent_id, agent in runtime.agents.items():
            if agent_id not in tracked and wanted(agent):
                tracked.add(agent_id)
                new.extend(factory(runtime, agent_id))
        if new:
            async_add_entities(new)

    entry.async_on_unload(
        async_dispatcher_connect(hass, signal_agents(entry.entry_id), add_new)
    )
    add_new()


class HagentOutputEntity(HagentAgentEntity):
    """A managed output of an agent (link revision 2, task-64).

    The agent defines it and sets its value. Only the app writes it: the
    entity offers no service. The app value wins. Before the app sends a
    value, the entity shows the state that HA restored after a restart.
    While the link is down, the entity is unavailable.

    Each value change carries the HA context ID that the app made for the
    write. The entity writes the new state with this context, so that the
    app knows the change as a write of the agent (design section 12).
    """

    def __init__(self, runtime: HagentRuntime, agent_id: str, key: str) -> None:
        super().__init__(runtime, agent_id, f"output_{key}")
        self.key = key
        self._value_at: Any = None

    @property
    def device_info(self) -> DeviceInfo | None:
        """The device of the output, from the current agent snapshot.

        A managed device (TASK-137): the runtime made it, below the agent
        device, before the platform adds the entity, and it moves the
        entity when its device changes. HA reads this again when it adds
        the same entity object again (for example after an entity ID
        change), so it must follow the snapshot, not the state at
        construction (review S1).
        """
        return self._device_info_of(self.output or {})

    @property
    def output(self) -> Mapping[str, Any] | None:
        """The output in the agent snapshot, or ``None`` if it is gone. The
        mapping belongs to the snapshot: do not change it."""
        return self.runtime.index(self.agent).outputs.get(self.key)

    def _source(self) -> Any:
        """The output, the name and the availability. The name also reads
        the registries, so a new area or device name writes too."""
        return (self.available, self.output, self.name)

    @property
    def has_value(self) -> bool:
        """True if the app has a value for the output."""
        output = self.output
        return output is not None and output.get("value_at") is not None

    @property
    def available(self) -> bool:
        """Available while the link is open and the agent has the output.

        When the app leaves out the outputs for their size, the entity keeps
        its last spec but shows unavailable, so that no automation acts on
        a frozen value (review R2).
        """
        return (
            super().available
            and self.output is not None
            and not self.agent.get(OUTPUTS_WITHHELD)
        )

    @property
    def name(self) -> str | None:
        """The name that the agent gave the output, without a leading area
        name or device name (TASK-154)."""
        output = self.output
        if output is None:
            return self.key
        return self.runtime.output_name(
            self.agent, output, output_unique_id(self.agent_id, self.key)
        )

    @property
    def icon(self) -> str | None:
        """The icon of the output, if the agent set one."""
        output = self.output or {}
        icon = output.get("icon")
        return str(icon) if icon else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The attributes of the value (link revision 9, TASK-152).

        An app before revision 9 sends none. The entity drops each name
        that HA sets itself. Since revision 17 (TASK-253) a value can be any
        JSON value. The entity drops a value that HA cannot encode.
        """
        return output_attributes(self.output)

    def _sync_value_at(self) -> None:
        self._value_at = (self.output or {}).get("value_at")

    def _before_write(self) -> None:
        output = self.output
        if output is not None and output.get("value_at") != self._value_at:
            self._value_at = output.get("value_at")
            context_id = output.get("context_id")
            if context_id:
                self.async_set_context(Context(id=str(context_id)))


def output_attributes(output: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The extra state attributes of an output entity, or ``None``."""
    found = (output or {}).get("attributes")
    if not isinstance(found, dict):
        return None
    attributes: dict[str, Any] = {}
    for name in sorted(found):
        value = found[name]
        if not isinstance(name, str) or name in RESERVED_ATTRIBUTES:
            continue
        try:
            # An HA message holds an attribute value 6 levels deep, and
            # orjson stops at 255 levels.
            json_bytes([[[[[[value]]]]]])
        except TypeError:
            continue
        attributes[name] = value
    return attributes or None


def setup_output_platform(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    platform: str,
    factory: Callable[[HagentRuntime, str, str], Entity],
) -> None:
    """Add an entity for each new managed output of ``platform``."""
    runtime = entry.runtime_data

    @callback
    def add_new() -> None:
        tracked = runtime.tracked(f"output_{platform}")
        new: list[Entity] = []
        for agent_id, agent in runtime.agents.items():
            for output in agent.get("outputs") or ():
                if not isinstance(output, dict) or output.get("platform") != platform:
                    continue
                key = str(output.get("key"))
                unique_id = output_unique_id(agent_id, key)
                if unique_id not in tracked:
                    tracked.add(unique_id)
                    new.append(factory(runtime, agent_id, key))
        if new:
            async_add_entities(new)

    entry.async_on_unload(
        async_dispatcher_connect(hass, signal_agents(entry.entry_id), add_new)
    )
    add_new()


class HagentInputEntity(HagentAgentEntity):
    """A managed input of an agent (link revision 4, TASK-83, TASK-271).

    The agent defines it. A person, an automation or a dashboard changes it.
    The entity sends the change to the app with the command ``input``, and the
    app puts an item into an inbox of the agent.
    The app holds the value: the entity shows the value of the snapshot, so
    a refused change never shows in HA.

    Each value change of the snapshot carries the HA context of the change,
    so the logbook names the user who acted.
    """

    def __init__(self, runtime: HagentRuntime, agent_id: str, key: str) -> None:
        super().__init__(runtime, agent_id, f"input_{key}")
        self.key = key
        # The snapshot that adds the entity gives its first state. That state
        # is no new action, so it gets no context: after an HA restart, the
        # logbook must not name the user of the last change again.
        self._value_at: Any = (self.spec or {}).get("value_at")

    @property
    def spec(self) -> Mapping[str, Any] | None:
        """The input in the agent snapshot, or ``None`` if it is gone. The
        mapping belongs to the snapshot: do not change it."""
        return self.runtime.index(self.agent).inputs.get(self.key)

    @property
    def device_info(self) -> DeviceInfo | None:
        """The device of the input, from the current agent snapshot, as for an
        output. An app before revision 20 names no device."""
        return self._device_info_of(self.spec or {})

    def _source(self) -> Any:
        """The input, the name and the availability, as for an output."""
        return (self.available, self.spec, self.name)

    @property
    def input_value(self) -> Any:
        """The value of the input from the app."""
        return (self.spec or {}).get("value")

    @property
    def available(self) -> bool:
        """Available while the link is open and the agent has the input."""
        return super().available and self.spec is not None

    @property
    def name(self) -> str | None:
        """The name that the agent gave the input, without a leading area
        name or device name, as for an output."""
        spec = self.spec
        if spec is None:
            return self.key
        return self.runtime.output_name(
            self.agent, spec, input_unique_id(self.agent_id, self.key)
        )

    @property
    def icon(self) -> str | None:
        """The icon of the input, if the agent set one."""
        icon = (self.spec or {}).get("icon")
        return str(icon) if icon else None

    async def _send(self, value: Any) -> None:
        """Send the change with the context of the action that made it.

        Raise ``HomeAssistantError`` when the app refuses the change (for
        example ``agent_off``, ``queue_full`` or ``inbox_full``), so HA shows
        the error to the person. An older app can answer with the result of a
        refused invocation instead.
        """
        try:
            data = await self.runtime.set_input(
                self.agent_id, self.key, value, self._context
            )
        except LinkCommandError as err:
            msg = f"hagent: {err.message}"
            raise HomeAssistantError(msg) from err
        except LinkError as err:
            msg = f"hagent: {err}"
            raise HomeAssistantError(msg) from err
        if isinstance(data, dict):
            result_data(data)

    def _sync_value_at(self) -> None:
        self._value_at = (self.spec or {}).get("value_at")

    def _before_write(self) -> None:
        spec = self.spec
        if spec is not None and spec.get("value_at") != self._value_at:
            self._value_at = spec.get("value_at")
            context_id = spec.get("context_id")
            if context_id:
                user_id = spec.get("user_id")
                self.async_set_context(
                    Context(
                        id=str(context_id), user_id=str(user_id) if user_id else None
                    )
                )


def setup_input_platform(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    platform: str,
    factory: Callable[[HagentRuntime, str, str], Entity],
) -> None:
    """Add an entity for each new managed input of ``platform``."""
    runtime = entry.runtime_data

    @callback
    def add_new() -> None:
        tracked = runtime.tracked(f"input_{platform}")
        new: list[Entity] = []
        for agent_id, agent in runtime.agents.items():
            for item in agent.get("inputs") or ():
                if not isinstance(item, dict) or item.get("platform") != platform:
                    continue
                key = str(item.get("key"))
                unique_id = input_unique_id(agent_id, key)
                if unique_id not in tracked:
                    tracked.add(unique_id)
                    new.append(factory(runtime, agent_id, key))
        if new:
            async_add_entities(new)

    entry.async_on_unload(
        async_dispatcher_connect(hass, signal_agents(entry.entry_id), add_new)
    )
    add_new()


def ha_enum[T](kind: type[T], value: Any) -> T | None:
    """``kind(value)``, or ``None`` for a value that this HA Core lacks."""
    if value is None:
        return None
    try:
        return kind(value)  # type: ignore[call-arg]
    except ValueError:
        return None


def short(value: Any, limit: int) -> str | None:
    """A text form of ``value`` that fits in an HA state."""
    if value is None:
        return None
    text = value if isinstance(value, str) else repr(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"
