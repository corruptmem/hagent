"""Base classes of the hagent entities."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any, ClassVar, cast

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import (
    AddConfigEntryEntitiesCallback,
    async_get_current_platform,
)
from homeassistant.helpers.json import json_bytes

from .const import (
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
    device_fields,
    device_identifier,
    device_version,
    input_unique_id,
    output_device,
    output_unique_id,
)
from .values import number, text

_LOGGER = logging.getLogger(__name__)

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
            **device_fields(found),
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
        self._after_write()

    def _before_write(self) -> None:
        """Prepare a state write after an agent change."""

    def _after_write(self) -> None:
        """Follow a state write after an agent change."""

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


def add_own_entities(
    runtime: HagentRuntime,
    domain: str,
    new: list[Entity],
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the entities, except each one that belongs to another config entry.
    Two installs can have the same agent IDs (``HagentRuntime.own_entity``)."""
    own: list[Entity] = []
    for entity in new:
        unique_id = str(entity.unique_id)
        if runtime.is_foreign(domain, unique_id):
            _LOGGER.warning(
                "hagent: did not add the %s %s: it belongs to another hagent entry",
                domain,
                unique_id,
            )
        else:
            own.append(entity)
    if own:
        async_add_entities(own)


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
    domain = async_get_current_platform().domain

    @callback
    def add_new() -> None:
        tracked = runtime.tracked(platform)
        new: list[Entity] = []
        for agent_id, agent in runtime.agents.items():
            if agent_id not in tracked and wanted(agent):
                tracked.add(agent_id)
                new.extend(factory(runtime, agent_id))
        add_own_entities(runtime, domain, new, async_add_entities)

    entry.async_on_unload(
        async_dispatcher_connect(hass, signal_agents(entry.entry_id), add_new)
    )
    add_new()


class HagentItemEntity(HagentAgentEntity):
    """An output or an input of an agent: the entity follows one item of the
    agent snapshot.

    The integration does not trust the app. Each option passes a check of
    ``values.py``, and an option that HA would refuse counts as not set.
    """

    # The platform of the item. An item with the same key and another
    # platform is not the item of this entity: the runtime removes the entity
    # and another platform adds the new one.
    item_platform: ClassVar[str]
    # The list of the snapshot that holds the item.
    item_list: ClassVar[str]
    # The categories that HA accepts for this kind of item.
    categories: ClassVar[frozenset[EntityCategory]] = frozenset(EntityCategory)

    key: str
    item_unique_id: str
    _value_at: Any = None

    @property
    def item(self) -> Mapping[str, Any] | None:
        """The item in the agent snapshot, or ``None`` if it is gone. The
        mapping belongs to the snapshot: do not change it."""
        found = self._items().get(self.key)
        if found is None or found.get("platform") != self.item_platform:
            return None
        return found

    def _items(self) -> Mapping[str, Mapping[str, Any]]:
        """The items of the agent snapshot, by key."""
        raise NotImplementedError

    def option(self, name: str) -> Any:
        """The raw option ``name`` of the item. The reader checks it."""
        return (self.item or {}).get(name)

    @property
    def device_info(self) -> DeviceInfo | None:
        """The device of the item, from the current agent snapshot.

        A managed device (TASK-137): the runtime made it, below the agent
        device, before the platform adds the entity, and it moves the
        entity when its device changes. HA reads this again when it adds
        the same entity object again (for example after an entity ID
        change), so it must follow the snapshot, not the state at
        construction (review S1). An app before revision 20 names no device
        for an input.
        """
        return self._device_info_of(self.item or {})

    def _source(self) -> Any:
        """The item, the name and the availability. The name also reads
        the registries, so a new area or device name writes too."""
        return (self.available, self.item, self.name)

    @property
    def available(self) -> bool:
        """Available while the link is open and the agent has the item. After a
        connect, the app must first send the list of the item: an older value
        must not show as a live state."""
        return (
            super().available
            and self.item is not None
            and self.runtime.current(self.agent_id, self.item_list)
        )

    @property
    def name(self) -> str | None:
        """The name that the agent gave the item, without a leading area
        name or device name (TASK-154)."""
        item = self.item
        if item is None:
            return self.key
        return self.runtime.output_name(self.agent, item, self.item_unique_id)

    @property
    def icon(self) -> str | None:
        """The icon of the item, if the agent set one."""
        icon = self.option("icon")
        return str(icon) if icon else None

    @property
    def entity_category(self) -> EntityCategory | None:
        """The category of the item, if HA accepts it for this kind."""
        found = ha_enum(EntityCategory, self.option("entity_category"))
        return found if found in self.categories else None

    @property
    def entity_registry_enabled_default(self) -> bool:
        """False: HA adds the entity as disabled. HA reads this only when it
        registers the entity for the first time."""
        return self.option("enabled_default") is not False

    @property
    def entity_registry_visible_default(self) -> bool:
        """False: HA adds the entity as hidden, as for the enabled state."""
        return self.option("visible_default") is not False

    @property
    def attribution(self) -> str | None:
        """The source of the data, as a text."""
        return text(self.option("attribution"))

    def _sync_value_at(self) -> None:
        self._value_at = self.option("value_at")

    def _before_write(self) -> None:
        item = self.item
        if item is not None and item.get("value_at") != self._value_at:
            self._value_at = item.get("value_at")
            context_id = item.get("context_id")
            if context_id:
                user_id = item.get("user_id")
                self.async_set_context(
                    Context(
                        id=str(context_id), user_id=str(user_id) if user_id else None
                    )
                )

    def _after_write(self) -> None:
        """HA stores the category when it adds the entity, and a state write
        does not change it. The registry change comes after the write, so that
        the write has the context of the change."""
        entry = self.registry_entry
        if (
            entry is not None
            and self.item is not None
            and entry.entity_category != self.entity_category
        ):
            er.async_get(self.hass).async_update_entity(
                entry.entity_id, entity_category=self.entity_category
            )


class HagentOutputEntity(HagentItemEntity):
    """A managed output of an agent (link revision 2, task-64).

    The agent defines it and sets its value. Only the app writes it: the
    entity offers no service. The app value wins. Before the app sends a
    value, the entity shows the state that HA restored after a restart.
    While the link is down, the entity is unavailable.

    Each value change carries the HA context ID that the app made for the
    write. The entity writes the new state with this context, so that the
    app knows the change as a write of the agent (design section 12).
    """

    item_list = "outputs"
    # HA refuses a sensor with the category ``config``: an output is no
    # setting.
    categories = frozenset({EntityCategory.DIAGNOSTIC})
    # The attribute names that the HA platform sets itself, on top of
    # ``RESERVED_ATTRIBUTES``.
    platform_attributes: ClassVar[frozenset[str]] = frozenset()

    def __init__(self, runtime: HagentRuntime, agent_id: str, key: str) -> None:
        super().__init__(runtime, agent_id, f"output_{key}")
        self.key = key
        self.item_unique_id = output_unique_id(agent_id, key)

    def _items(self) -> Mapping[str, Mapping[str, Any]]:
        return self.runtime.index(self.agent).outputs

    @property
    def output(self) -> Mapping[str, Any] | None:
        """The output in the agent snapshot, or ``None`` if it is gone."""
        return self.item

    @property
    def has_value(self) -> bool:
        """True if the app has a value for the output."""
        return self.option("value_at") is not None

    @property
    def output_value(self) -> Any:
        """The value from the app, or ``None`` before the first value."""
        return self.option("value") if self.has_value else None

    @property
    def available(self) -> bool:
        """Available while the link is open and the agent has the output.

        When the app leaves out the outputs for their size, the entity keeps
        its last spec but shows unavailable, so that no automation acts on
        a frozen value (review R2). Since revision 21, the agent can set the
        output to not available.
        """
        return (
            super().available
            and not self.agent.get(OUTPUTS_WITHHELD)
            and self.option("available") is not False
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """The attributes of the value (link revision 9, TASK-152).

        An app before revision 9 sends none. The entity drops each name
        that HA sets itself. Since revision 17 (TASK-253) a value can be any
        JSON value. The entity drops a value that HA cannot encode.
        """
        return output_attributes(self.item, self.platform_attributes)


def output_attributes(
    output: Mapping[str, Any] | None, reserved: frozenset[str] = frozenset()
) -> dict[str, Any] | None:
    """The extra state attributes of an output entity, or ``None``."""
    return safe_attributes((output or {}).get("attributes"), reserved)


def safe_attributes(
    found: Any, reserved: frozenset[str] = frozenset()
) -> dict[str, Any] | None:
    """The attributes of ``found`` that HA can show. A name in ``reserved``
    or in ``RESERVED_ATTRIBUTES`` belongs to HA."""
    if not isinstance(found, dict):
        return None
    attributes: dict[str, Any] = {}
    for name in sorted(n for n in found if isinstance(n, str)):
        value = found[name]
        if name in RESERVED_ATTRIBUTES or name in reserved:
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
    domain = async_get_current_platform().domain

    @callback
    def add_new() -> None:
        tracked = runtime.tracked(f"output_{platform}")
        new: list[Entity] = []
        for agent_id, agent in runtime.agents.items():
            for key, item in runtime.index(agent).outputs.items():
                if item.get("platform") != platform:
                    continue
                unique_id = output_unique_id(agent_id, key)
                if unique_id not in tracked:
                    tracked.add(unique_id)
                    new.append(factory(runtime, agent_id, key))
        add_own_entities(runtime, domain, new, async_add_entities)

    entry.async_on_unload(
        async_dispatcher_connect(hass, signal_agents(entry.entry_id), add_new)
    )
    add_new()


class HagentInputEntity(HagentItemEntity):
    """A managed input of an agent (link revision 4, TASK-83, TASK-271).

    The agent defines it. A person, an automation or a dashboard changes it.
    The entity sends the change to the app with the command ``input``, and the
    app puts an item into an inbox of the agent.
    The app holds the value: the entity shows the value of the snapshot, so
    a refused change never shows in HA.

    Each value change of the snapshot carries the HA context of the change,
    so the logbook names the user who acted.
    """

    item_list = "inputs"

    def __init__(self, runtime: HagentRuntime, agent_id: str, key: str) -> None:
        super().__init__(runtime, agent_id, f"input_{key}")
        self.key = key
        self.item_unique_id = input_unique_id(agent_id, key)
        # The snapshot that adds the entity gives its first state. That state
        # is no new action, so it gets no context: after an HA restart, the
        # logbook must not name the user of the last change again.
        self._sync_value_at()

    def _items(self) -> Mapping[str, Mapping[str, Any]]:
        return self.runtime.index(self.agent).inputs

    @property
    def spec(self) -> Mapping[str, Any] | None:
        """The input in the agent snapshot, or ``None`` if it is gone."""
        return self.item

    @property
    def input_value(self) -> Any:
        """The value of the input from the app."""
        return self.option("value")

    @property
    def assumed_state(self) -> bool:
        """True if the agent cannot read back the real state."""
        return self.option("assumed_state") is True

    async def _send(self, value: Any, fields: Mapping[str, Any] | None = None) -> None:
        """Send the change with the context of the action that made it."""
        await self._send_as(value, self._context, fields)

    async def _send_as(
        self,
        value: Any,
        context: Context | None,
        fields: Mapping[str, Any] | None = None,
    ) -> None:
        """Send the change with ``context``.

        Raise ``HomeAssistantError`` when the app refuses the change (for
        example ``agent_off``, ``queue_full`` or ``inbox_full``), so HA shows
        the error to the person. An older app can answer with the result of a
        refused invocation instead.
        """
        try:
            data = await self.runtime.set_input(
                self.agent_id, self.key, value, context, fields
            )
        except LinkCommandError as err:
            msg = f"hagent: {err.message}"
            raise HomeAssistantError(msg) from err
        except LinkError as err:
            msg = f"hagent: {err}"
            raise HomeAssistantError(msg) from err
        if isinstance(data, dict):
            result_data(data)


class HagentObjectInput(HagentInputEntity):
    """An input whose value is an object: climate, fan and light."""

    def field(self, name: str) -> Any:
        """The raw field ``name`` of the value. The reader checks it."""
        value = self.input_value
        return value.get(name) if isinstance(value, dict) else None

    def _number(self, name: str) -> float | None:
        found = number(self.field(name))
        return None if found is None else float(found)

    def _text(self, name: str) -> str | None:
        return text(self.field(name))


def setup_input_platform(
    hass: HomeAssistant,
    entry: HagentConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    platform: str,
    factory: Callable[[HagentRuntime, str, str], Entity],
) -> None:
    """Add an entity for each new managed input of ``platform``."""
    runtime = entry.runtime_data
    domain = async_get_current_platform().domain

    @callback
    def add_new() -> None:
        tracked = runtime.tracked(f"input_{platform}")
        new: list[Entity] = []
        for agent_id, agent in runtime.agents.items():
            for key, item in runtime.index(agent).inputs.items():
                if item.get("platform") != platform:
                    continue
                unique_id = input_unique_id(agent_id, key)
                if unique_id not in tracked:
                    tracked.add(unique_id)
                    new.append(factory(runtime, agent_id, key))
        add_own_entities(runtime, domain, new, async_add_entities)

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
    except ValueError, TypeError:
        return None


def short(value: Any, limit: int) -> str | None:
    """A text form of ``value`` that fits in an HA state."""
    if value is None:
        return None
    text = value if isinstance(value, str) else repr(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"
