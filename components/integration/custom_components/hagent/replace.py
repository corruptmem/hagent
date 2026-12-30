"""What Home Assistant removes when another app takes over a config entry.

The hello of an app is the full list of its agents, so the integration removes
the devices and the entities of each agent that is not in it (``runtime.py``).
For another installation, the re-authentication flow shows this list first and
asks the user (``config_flow.py``).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .runtime import (
    INPUT_PART,
    OUTPUT_PART,
    agent_of,
    hub_identifier,
    input_ids,
    item_part,
    output_ids,
)

_MARKDOWN = re.compile(r"([\\`*_{}\[\]()#+!|<>~])")


def _plain(name: str) -> str:
    """A name on one line, with no Markdown."""
    return _MARKDOWN.sub(r"\\\1", " ".join(name.split()))


def _goes(entity: er.RegistryEntry, agent: Mapping[str, Any]) -> bool:
    """True if the entity of an agent that stays goes."""
    part = item_part(entity.unique_id)
    if part.startswith(OUTPUT_PART):
        wanted = output_ids(agent)
    elif part.startswith(INPUT_PART):
        wanted = input_ids(agent)
    else:
        return entity.domain == "conversation" and not agent.get("assist")
    return wanted is not None and (entity.domain, entity.unique_id) not in wanted


def what_goes(
    hass: HomeAssistant, entry: ConfigEntry[Any], hello: Mapping[str, Any]
) -> str:
    """The agents that lose their device or entities, as a Markdown list."""
    agents = {str(a["id"]): a for a in hello.get("agents") or []}
    names: dict[str, str] = {}
    for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id):
        for domain, ident in device.identifiers:
            hub = (domain, ident) == hub_identifier(entry.entry_id)
            if domain == DOMAIN and ident == agent_of(ident) and not hub:
                names[ident] = device.name_by_user or device.name or ident
    count: Counter[str] = Counter()
    for entity in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        agent_id = entity.unique_id.partition("_")[0]
        agent = agents.get(agent_id)
        if agent is None or _goes(entity, agent):
            count[agent_id] += 1
    lines = []
    for agent_id, name in names.items():
        found = count[agent_id]
        entities = "1 entity" if found == 1 else f"{found} entities"
        if agent_id in agents:
            if found:
                lines.append(f"- {_plain(name)}: {entities}")
        else:
            lines.append(f"- {_plain(name)}: the device and {entities}")
    return "\n".join(sorted(lines)) or "- Nothing"
