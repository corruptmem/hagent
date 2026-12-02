"""The runtime of one hagent config entry.

``HagentRuntime`` owns the link client and the agent list that the app
sends. It keeps HA in step with the app:

- After each connect, the app sends the full agent list. The runtime
  removes the device of each agent that is not in the list, also an agent
  that the user deleted while the link was down.
- An ``agent`` message adds or updates one agent. An ``agent_removed``
  message removes its device, and so all its entities.
- When an agent stops allowing Assist, the runtime removes its
  conversation entity.
- A ``result`` message that no caller received as response data fires the
  ``hagent_result`` event (design section 9.2).
- Managed outputs (link revision 2, task-64): each agent snapshot holds
  the complete list of the managed outputs of the agent. The runtime
  removes the entity of each output that left the list. After a connect,
  it also removes each output entity of an agent whose list does not name
  it. A snapshot without the field ``outputs`` (an app of revision 1)
  changes no output entity. An app of revision 2 leaves the field out when
  it cannot read the outputs or when the snapshot is too large. The
  runtime then keeps the last output list of the agent, so the entities
  keep their values.
- Blocked fingerprints (link revision 3, TASK-66.8.1): the snapshot of a
  code agent lists the failures that the agent could not fix in its fix
  attempts. Since TASK-82.4 the list holds the failures that three issues
  turns did not fix, and the issue is a notification only (severity
  warning): the agent keeps going. The runtime raises an HA repair issue
  for an agent with a non-empty list, and removes it when the list is
  empty, when the agent goes, and when the config entry is removed. A
  snapshot without the field (an older app) changes no issue.
- Declared inputs (link revision 4, TASK-83): each snapshot of a code agent
  holds the complete list of its declared inputs. The runtime removes the
  entity of each input that left the list, and after a connect each input
  entity that no agent lists. A snapshot without the field ``inputs``
  changes no input entity: the runtime keeps the last list. A change of an
  input entity in HA sends the command ``input``.
- Spent budgets (link revision 5, TASK-131): each snapshot lists the spent
  daily budgets that stop the calls of the agent. The runtime raises one
  repair issue for each agent with a spent budget of its own, and one
  repair issue for the installation while a snapshot reports the spent
  installation budget. Both are notifications only (severity warning).
  An empty list removes the issue of the agent, and the installation issue
  when no other snapshot reports it. A snapshot without the field changes
  no budget issue.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .const import (
    COMMAND_TIMEOUT,
    DOMAIN,
    EVENT_RESULT,
    INPUTS_REVISION,
    ISSUE_AGENT_BUDGET,
    ISSUE_BLOCKED,
    ISSUE_INSTALLATION_BUDGET,
    OUTPUTS_REVISION,
    TRANSPORT_GRACE,
    signal_agents,
    signal_connection,
)
from .link import LinkClient

_LOGGER = logging.getLogger(__name__)

type Agent = dict[str, Any]

OUTPUT_PLATFORMS = ("sensor", "binary_sensor")
INPUT_PLATFORMS = ("button", "select", "number", "text", "switch")


def output_unique_id(agent_id: str, key: str) -> str:
    """The unique ID of a managed output entity."""
    return f"{agent_id}_output_{key}"


def output_ids(agent: Mapping[str, Any]) -> set[tuple[str, str]] | None:
    """The (platform, unique ID) of each managed output of the agent, or
    ``None`` if the snapshot has no output list (an app of revision 1)."""
    outputs = agent.get("outputs")
    if not isinstance(outputs, list):
        return None
    agent_id = str(agent["id"])
    return {
        (str(o.get("platform")), output_unique_id(agent_id, str(o.get("key"))))
        for o in outputs
        if isinstance(o, Mapping)
    }


def input_unique_id(agent_id: str, key: str) -> str:
    """The unique ID of a declared input entity."""
    return f"{agent_id}_input_{key}"


def input_ids(agent: Mapping[str, Any]) -> set[tuple[str, str]] | None:
    """The (platform, unique ID) of each declared input of the agent, or
    ``None`` if the snapshot has no input list (an app before revision 4,
    or an app that could not read the inputs)."""
    inputs = agent.get("inputs")
    if not isinstance(inputs, list):
        return None
    agent_id = str(agent["id"])
    return {
        (str(i.get("platform")), input_unique_id(agent_id, str(i.get("key"))))
        for i in inputs
        if isinstance(i, Mapping)
    }


def find_input(agent: Mapping[str, Any], key: str) -> dict[str, Any] | None:
    """The declared input ``key`` of the agent snapshot, or ``None``."""
    for item in agent.get("inputs") or ():
        if isinstance(item, Mapping) and item.get("key") == key:
            return dict(item)
    return None


def find_output(agent: Mapping[str, Any], key: str) -> dict[str, Any] | None:
    """The managed output ``key`` of the agent snapshot, or ``None``."""
    for output in agent.get("outputs") or ():
        if isinstance(output, Mapping) and output.get("key") == key:
            return dict(output)
    return None


def issue_id(entry_id: str, agent_id: str) -> str:
    """The ID of the repair issue of a blocked code agent."""
    return f"{ISSUE_BLOCKED}_{entry_id}_{agent_id}"


def budget_issue_id(entry_id: str, agent_id: str) -> str:
    """The ID of the repair issue of a spent agent budget (TASK-131)."""
    return f"{ISSUE_AGENT_BUDGET}_{entry_id}_{agent_id}"


def installation_issue_id(entry_id: str) -> str:
    """The ID of the repair issue of the spent installation budget."""
    return f"{ISSUE_INSTALLATION_BUDGET}_{entry_id}"


def issue_prefixes(entry_id: str) -> tuple[str, ...]:
    """The ID prefixes of all repair issues of a config entry."""
    return (
        issue_id(entry_id, ""),
        budget_issue_id(entry_id, ""),
        installation_issue_id(entry_id),
    )


def spent_budget(agent: Mapping[str, Any], scope: str) -> dict[str, Any] | None:
    """The spent budget of ``scope`` in the snapshot, or ``None``. For the
    scope ``agent``, only the budget of the agent itself counts."""
    for item in agent.get("budgets") or ():
        if not isinstance(item, Mapping) or item.get("scope") != scope:
            continue
        if scope == "agent" and item.get("agent_id", agent.get("id")) != agent.get(
            "id"
        ):
            continue
        return dict(item)
    return None


def _usd(value: Any) -> str:
    try:
        return f"{float(value):.2f}"
    except TypeError, ValueError:
        return "?"


def _reset_time(value: Any) -> str:
    """The local time of the next budget day, for the issue text."""
    moment = dt_util.parse_datetime(str(value)) if value else None
    if moment is None:
        return "?"
    return dt_util.as_local(moment).strftime("%Y-%m-%d %H:%M")


def device_version(agent: Mapping[str, Any]) -> str:
    """The ``sw_version`` of an agent device: the definition version."""
    return f"definition {agent.get('version')}"


class HagentRuntime:
    """The link and the agent list of one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry[Any]) -> None:
        self.hass = hass
        self.entry = entry
        self.agents: dict[str, Agent] = {}
        self.client: LinkClient | None = None
        self.installation_id: str | None = entry.unique_id
        self.revision = 1
        # Agent IDs that each platform added entities for.
        self.added: dict[str, set[str]] = {}

    # ------------------------------------------------------------ state

    @property
    def connected(self) -> bool:
        """True while the link to the app is open."""
        return self.client is not None and self.client.connected

    @property
    def hub_identifier(self) -> tuple[str, str]:
        """The device registry identifier of the hagent device."""
        return (DOMAIN, f"app_{self.entry.entry_id}")

    def tracked(self, platform: str) -> set[str]:
        """The agent IDs that ``platform`` added entities for."""
        return self.added.setdefault(platform, set())

    # -------------------------------------------------------- callbacks

    @callback
    def on_connection(self, connected: bool) -> None:
        """The link opened or closed."""
        async_dispatcher_send(
            self.hass, signal_connection(self.entry.entry_id), connected
        )

    @callback
    def on_hello(self, hello: Mapping[str, Any]) -> None:
        """Replace the agent list with the full list from the app."""
        self.installation_id = str(hello.get("installation_id") or "") or None
        revision = hello.get("revision")
        self.revision = revision if isinstance(revision, int) else 1
        agents = {str(a["id"]): dict(a) for a in hello.get("agents") or []}
        for agent_id, agent in agents.items():
            self._keep_outputs(self.agents.get(agent_id), agent)
            self._keep_inputs(self.agents.get(agent_id), agent)
        for agent_id in set(self.agents) - set(agents):
            self._forget(agent_id)
        for agent_id, agent in agents.items():
            old = self.agents.get(agent_id)
            if old is not None and old.get("assist") and not agent.get("assist"):
                self._remove_conversation(agent_id)
        self.agents = agents
        self._remove_stale_devices()
        self._remove_stale_outputs()
        self._remove_stale_inputs()
        self._remove_stale_issues()
        for agent in agents.values():
            self._update_device(agent)
            self._sync_issue(agent)
            self._sync_budget_issue(agent)
        self._sync_installation_issue()
        async_dispatcher_send(self.hass, signal_agents(self.entry.entry_id))

    @callback
    def on_message(self, msg: Mapping[str, Any]) -> None:
        """Handle an ``agent``, ``agent_removed`` or ``result`` message."""
        kind = msg.get("type")
        if kind == "agent":
            agent = dict(msg["agent"])
            agent_id = str(agent["id"])
            old = self.agents.get(agent_id)
            if old is not None and old.get("assist") and not agent.get("assist"):
                self._remove_conversation(agent_id)
            self._keep_outputs(old, agent)
            self._keep_inputs(old, agent)
            self.agents[agent_id] = agent
            if old is not None:
                self._remove_gone_outputs(old, agent)
                self._remove_gone_inputs(old, agent)
            self._update_device(agent)
            self._sync_issue(agent)
            self._sync_budget_issue(agent)
            self._sync_installation_issue()
            async_dispatcher_send(self.hass, signal_agents(self.entry.entry_id))
        elif kind == "agent_removed":
            agent_id = str(msg["agent_id"])
            self.agents.pop(agent_id, None)
            self._forget(agent_id)
            self._sync_installation_issue()
            async_dispatcher_send(self.hass, signal_agents(self.entry.entry_id))
        elif kind == "result" and not msg.get("delivered"):
            self.hass.bus.async_fire(EVENT_RESULT, dict(msg.get("result") or {}))

    def _keep_outputs(self, old: Agent | None, new: dict[str, Any]) -> None:
        """Keep the last output list if an app of revision 2 left it out."""
        if (
            self.revision >= OUTPUTS_REVISION
            and "outputs" not in new
            and old is not None
            and "outputs" in old
        ):
            new["outputs"] = old["outputs"]

    def _keep_inputs(self, old: Agent | None, new: dict[str, Any]) -> None:
        """Keep the last input list if an app of revision 4 left it out."""
        if (
            self.revision >= INPUTS_REVISION
            and "inputs" not in new
            and old is not None
            and "inputs" in old
        ):
            new["inputs"] = old["inputs"]

    # ---------------------------------------------------------- registry

    def _forget(self, agent_id: str) -> None:
        """Remove the device of ``agent_id``, all its entities and its
        repair issue."""
        ir.async_delete_issue(
            self.hass, DOMAIN, issue_id(self.entry.entry_id, agent_id)
        )
        ir.async_delete_issue(
            self.hass, DOMAIN, budget_issue_id(self.entry.entry_id, agent_id)
        )
        for ids in self.added.values():
            ids.discard(agent_id)
            prefixes = (output_unique_id(agent_id, ""), input_unique_id(agent_id, ""))
            ids.difference_update({i for i in ids if i.startswith(prefixes)})
        devices = dr.async_get(self.hass)
        device = devices.async_get_device_by_identifier(
            (DOMAIN, agent_id), self.entry.entry_id
        )
        if device is not None:
            devices.async_update_device(
                device.id, remove_config_entry_id=self.entry.entry_id
            )

    def _sync_issue(self, agent: Agent) -> None:
        """Raise or remove the repair issue of a code agent with failures
        that it did not fix (a notification only, TASK-82.4)."""
        blocked = agent.get("blocked")
        if not isinstance(blocked, list):
            return  # An older app, or a pipeline agent.
        agent_id = str(agent["id"])
        ident = issue_id(self.entry.entry_id, agent_id)
        if not blocked:
            ir.async_delete_issue(self.hass, DOMAIN, ident)
            return
        # Agent code controls the fingerprint texts, and HA shows the issue
        # as Markdown, so the issue shows only their count. The hagent app
        # shows the texts.
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ident,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_BLOCKED,
            translation_placeholders={
                "agent": str(agent.get("name") or agent_id),
                "count": str(len(blocked)),
            },
        )

    def _sync_budget_issue(self, agent: Agent) -> None:
        """Raise or remove the repair issue of the spent budget of the agent
        itself (TASK-131, a notification only)."""
        if not isinstance(agent.get("budgets"), list):
            return  # An older app, or the app could not read the budgets.
        agent_id = str(agent["id"])
        ident = budget_issue_id(self.entry.entry_id, agent_id)
        spent = spent_budget(agent, "agent")
        if spent is None:
            ir.async_delete_issue(self.hass, DOMAIN, ident)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ident,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_AGENT_BUDGET,
            translation_placeholders={
                "agent": str(agent.get("name") or agent_id),
                "budget": _usd(spent.get("budget_usd")),
                "spent": _usd(spent.get("spent_usd")),
                "resets": _reset_time(spent.get("resets_at")),
            },
        )

    def _sync_installation_issue(self) -> None:
        """Raise the repair issue of the spent installation budget while a
        snapshot reports it, and remove it when the snapshots with the
        field ``budgets`` report none (TASK-131)."""
        ident = installation_issue_id(self.entry.entry_id)
        known = [a for a in self.agents.values() if isinstance(a.get("budgets"), list)]
        if not known:
            if not self.agents:
                ir.async_delete_issue(self.hass, DOMAIN, ident)
            return  # An older app: no change.
        spent = next(
            (s for a in known if (s := spent_budget(a, "installation")) is not None),
            None,
        )
        if spent is None:
            ir.async_delete_issue(self.hass, DOMAIN, ident)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ident,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_INSTALLATION_BUDGET,
            translation_placeholders={
                "budget": _usd(spent.get("budget_usd")),
                "spent": _usd(spent.get("spent_usd")),
                "resets": _reset_time(spent.get("resets_at")),
            },
        )

    def _remove_stale_issues(self) -> None:
        """Remove the repair issues of agents that the full list does not
        name."""
        prefixes = (
            issue_id(self.entry.entry_id, ""),
            budget_issue_id(self.entry.entry_id, ""),
        )
        for domain, ident in list(ir.async_get(self.hass).issues):
            if domain != DOMAIN:
                continue
            for prefix in prefixes:
                if ident.startswith(prefix):
                    if ident.removeprefix(prefix) not in self.agents:
                        ir.async_delete_issue(self.hass, DOMAIN, ident)
                    break

    def _update_device(self, agent: Agent) -> None:
        """Give the agent device the current name and definition version.

        A name that the user set in HA (``name_by_user``) still wins.
        """
        devices = dr.async_get(self.hass)
        device = devices.async_get_device_by_identifier(
            (DOMAIN, str(agent["id"])), self.entry.entry_id
        )
        if device is None:
            return
        name = str(agent.get("name") or agent["id"])
        version = device_version(agent)
        if device.name != name or device.sw_version != version:
            devices.async_update_device(device.id, name=name, sw_version=version)

    def _remove_conversation(self, agent_id: str) -> None:
        self.tracked("conversation").discard(agent_id)
        entities = er.async_get(self.hass)
        entity_id = entities.async_get_entity_id(
            "conversation", DOMAIN, f"{agent_id}_conversation"
        )
        if entity_id is not None:
            entities.async_remove(entity_id)

    def _remove_output_entity(self, platform: str, unique_id: str) -> None:
        self.tracked(f"output_{platform}").discard(unique_id)
        entities = er.async_get(self.hass)
        entity_id = entities.async_get_entity_id(platform, DOMAIN, unique_id)
        if entity_id is not None:
            entities.async_remove(entity_id)

    def _remove_gone_outputs(self, old: Agent, new: Agent) -> None:
        """Remove the entity of each output that the new snapshot dropped."""
        before, after = output_ids(old), output_ids(new)
        if before is None or after is None:
            return
        for platform, unique_id in before - after:
            self._remove_output_entity(platform, unique_id)

    def _remove_stale_outputs(self) -> None:
        """Remove output entities that the full agent list does not name."""
        wanted: set[tuple[str, str]] = set()
        for agent in self.agents.values():
            ids = output_ids(agent)
            if ids is None:
                return  # An app of revision 1: keep every output entity.
            wanted |= ids
        entities = er.async_get(self.hass)
        for entry in er.async_entries_for_config_entry(entities, self.entry.entry_id):
            if "_output_" not in (entry.unique_id or ""):
                continue
            if entry.domain not in OUTPUT_PLATFORMS:
                continue
            if (entry.domain, entry.unique_id) not in wanted:
                self._remove_output_entity(entry.domain, entry.unique_id)

    def _remove_input_entity(self, platform: str, unique_id: str) -> None:
        self.tracked(f"input_{platform}").discard(unique_id)
        entities = er.async_get(self.hass)
        entity_id = entities.async_get_entity_id(platform, DOMAIN, unique_id)
        if entity_id is not None:
            entities.async_remove(entity_id)

    def _remove_gone_inputs(self, old: Agent, new: Agent) -> None:
        """Remove the entity of each input that the new snapshot dropped."""
        before, after = input_ids(old), input_ids(new)
        if before is None or after is None:
            return
        for platform, unique_id in before - after:
            self._remove_input_entity(platform, unique_id)

    def _remove_stale_inputs(self) -> None:
        """Remove input entities that the full agent list does not name.

        Only the entities with an input unique ID count, so the enabled
        switch of an agent (``<agent ID>_enabled``) never goes. An agent
        without the field ``inputs`` keeps the input entities of its own
        device."""
        wanted: set[tuple[str, str]] = set()
        kept: list[str] = []
        for agent_id, agent in self.agents.items():
            ids = input_ids(agent)
            if ids is None:
                kept.append(input_unique_id(agent_id, ""))
            else:
                wanted |= ids
        entities = er.async_get(self.hass)
        for entry in er.async_entries_for_config_entry(entities, self.entry.entry_id):
            unique_id = entry.unique_id or ""
            if "_input_" not in unique_id or entry.domain not in INPUT_PLATFORMS:
                continue
            if unique_id.startswith(tuple(kept)):
                continue
            if (entry.domain, unique_id) not in wanted:
                self._remove_input_entity(entry.domain, unique_id)

    def _remove_stale_devices(self) -> None:
        """Remove agent devices that HA kept from an earlier run."""
        devices = dr.async_get(self.hass)
        for device in dr.async_entries_for_config_entry(devices, self.entry.entry_id):
            agent_ids = [
                ident for domain, ident in device.identifiers if domain == DOMAIN
            ]
            if not agent_ids or (DOMAIN, agent_ids[0]) == self.hub_identifier:
                continue
            if agent_ids[0] not in self.agents:
                devices.async_update_device(
                    device.id, remove_config_entry_id=self.entry.entry_id
                )

    # ---------------------------------------------------------- commands

    def _client(self) -> LinkClient:
        if self.client is None:
            from .link import LinkUnavailableError  # noqa: PLC0415

            msg = "the hagent integration is not running"

            raise LinkUnavailableError(msg)
        return self.client

    async def invoke(self, fields: Mapping[str, Any]) -> Any:
        """Send an ``invoke`` command and return its response data."""
        timeout = float(fields.get("timeout", 30)) + TRANSPORT_GRACE
        if fields.get("wait") is False:
            timeout = COMMAND_TIMEOUT
        return await self._client().call("invoke", fields, timeout)

    async def set_enabled(self, agent_id: str, enabled: bool) -> None:
        """Turn an agent on or off in the app."""
        await self._client().call(
            "set_enabled", {"agent_id": agent_id, "enabled": enabled}, COMMAND_TIMEOUT
        )

    async def set_input(
        self, agent_id: str, key: str, value: Any, context: Context | None
    ) -> Any:
        """Send the change of a declared input: the command ``input``.

        ``context`` is the HA context of the change. Its user ID is the user
        who acted, or ``None`` for an automation.
        """
        return await self._client().call(
            "input",
            {
                "agent_id": agent_id,
                "key": key,
                "value": value,
                "user_id": None if context is None else context.user_id,
                "context_id": None if context is None else context.id,
            },
            COMMAND_TIMEOUT,
        )

    def agent_for_device(self, device_id: str) -> str | None:
        """The agent ID of an HA device, or ``None``."""
        device = dr.async_get(self.hass).async_get(device_id)
        if device is None or self.entry.entry_id not in device.config_entries:
            return None
        for domain, ident in device.identifiers:
            if domain == DOMAIN and (domain, ident) != self.hub_identifier:
                return ident
        return None
