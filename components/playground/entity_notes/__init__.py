"""A small stand-in for the custom integration Entity Notes in the playground.

It has the services and the event that the app uses (``hagent_app.tools.notes``), and
nothing else: no page, no options and no storage. The notes are gone after a restart of
HA. HA loads this file with its own interpreter.
"""

from __future__ import annotations

from typing import Any

from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ServiceValidationError

DOMAIN = "entity_notes"
CHANGED = "entity_notes_storage_updated"
MAX_LENGTH = 200


async def async_setup(hass: Any, config: Any) -> bool:
    """Add the four services of the entities and the four of the devices."""
    _add(hass, "entity_id", "")
    _add(hass, "device_id", "device_")
    return True


def _add(hass: Any, key: str, word: str) -> None:
    notes: dict[str, str] = {}

    def put(target: str, text: str) -> None:
        if len(text) > MAX_LENGTH:
            msg = f"a note has at most {MAX_LENGTH} characters"
            raise ServiceValidationError(msg)
        notes.pop(target, None)
        if text:
            notes[target] = text
        hass.bus.async_fire(CHANGED)

    async def get_all(call: Any) -> Any:
        return {"notes": dict(notes)}

    async def get(call: Any) -> Any:
        return {"note": notes.get(call.data[key], "")}

    async def write(call: Any) -> None:
        put(call.data[key], str(call.data["note"]).strip())

    async def delete(call: Any) -> None:
        put(call.data[key], "")

    only = SupportsResponse.ONLY
    add = hass.services.async_register
    add(DOMAIN, f"list_{word}notes", get_all, supports_response=only)
    add(DOMAIN, f"get_{word}note", get, supports_response=only)
    add(DOMAIN, f"set_{word}note", write)
    add(DOMAIN, f"delete_{word}note", delete)
