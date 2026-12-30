"""The check of an automation with HA, before a person sees it (TASK-290).

``check_automation`` changes nothing in HA. It uses the WebSocket command
``validate_config`` for the triggers, the conditions and the actions. HA first
fills a blueprint (``blueprint/substitute``). HA has no command that checks
the other fields, for example ``mode``: it checks them when the app writes the
item, and then it writes nothing if one is wrong.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from hagent_app.ha.client import HAClient, HACommandError
from hagent_app.ha.config_items import ContentError

# The field, and its name before HA 2024.10.
_PARTS: Final = (
    ("triggers", "trigger"),
    ("conditions", "condition"),
    ("actions", "action"),
)
_NEEDED: Final = frozenset({"triggers", "actions"})
MAX_TEXT: Final = 1000


async def _filled(ha: HAClient, item: Mapping[str, Any]) -> Mapping[str, Any]:
    """The item with its blueprint filled in."""
    use = item.get("use_blueprint")
    if use is None:
        return item
    path = use.get("path") if isinstance(use, Mapping) else None
    values = use.get("input", {}) if isinstance(use, Mapping) else None
    if not isinstance(path, str) or not isinstance(values, Mapping):
        msg = "use_blueprint needs a path and an object input"
        raise ContentError(msg)
    try:
        found = await ha.command(
            {
                "type": "blueprint/substitute",
                "domain": "automation",
                "path": path,
                "input": dict(values),
            }
        )
    except HACommandError as err:
        msg = f"HA refuses the blueprint: {err.message[:MAX_TEXT]}"
        raise ContentError(msg) from None
    config = found.get("substituted_config") if isinstance(found, Mapping) else None
    if not isinstance(config, Mapping):
        msg = "HA did not fill the blueprint"
        raise ContentError(msg)
    return config


async def check_automation(ha: HAClient, item: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the content that HA checked: ``item``, or its filled blueprint.
    Raise ``ContentError`` with the reason of HA, or ``HAError`` when HA does
    not answer."""
    config = await _filled(ha, item)
    message: dict[str, Any] = {"type": "validate_config"}
    for part, old in _PARTS:
        if part in config and old in config:
            msg = f"give {part} or {old}, not both"
            raise ContentError(msg)
        value = config.get(part, config.get(old))
        if value is not None:
            message[part] = value
        elif part in _NEEDED:
            msg = f"an automation needs {part}"
            raise ContentError(msg)
    try:
        found = await ha.command(message)
    except HACommandError as err:
        msg = f"HA cannot check the automation: {err.message[:MAX_TEXT]}"
        raise ContentError(msg) from None
    for part, _ in _PARTS:
        result = found.get(part) if isinstance(found, Mapping) else None
        if part in message and (
            not isinstance(result, Mapping) or result.get("valid") is not True
        ):
            text = result.get("error") if isinstance(result, Mapping) else None
            msg = f"HA refuses the {part}: {str(text or 'no reason')[:MAX_TEXT]}"
            raise ContentError(msg)
    return config
