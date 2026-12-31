"""The hagent integration: the HA side of the hagent agent manager.

The integration is thin. It holds no agent configuration. It keeps one
link to the hagent app (``link.py``), shows one device per agent, and
forwards invocations: the ``hagent.invoke`` action, the AI Task entities,
the Assist conversation entities and the managed inputs of agents. See
``docs/link.md`` and design sections 6, 9.2, 9.3 and 15. The radio tap
(``radio.py``, TASK-254.1) and the config files (``config_files.py``, TASK-300)
are the stated exceptions to the thin integration. On request from the app, the
first reads the advert table of each Bluetooth scanner. The second reads and
writes the config files of HA, only with its option on.
"""

from __future__ import annotations

from typing import Any

import probatio
from homeassistant.const import ATTR_DEVICE_ID, ATTR_ENTITY_ID, CONF_HOST, CONF_PORT
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.helpers.typing import ConfigType

from .config_link import shared_files
from .const import (
    ATTR_DATA,
    ATTR_INBOX,
    ATTR_ON_TIMEOUT,
    ATTR_RESULT_KEY,
    ATTR_TIMEOUT,
    ATTR_WAIT,
    COMMAND_TIMEOUT,
    CONF_CONFIG_FILES,
    CONF_RADIO_TAP,
    CONF_SECRET,
    DEFAULT_TIMEOUT,
    DOMAIN,
    INBOX_REVISION,
    ISSUE_CONFIG_FILES,
    MAX_RESULT_KEY,
    MAX_TIMEOUT,
    RADIO_RECORDS,
    RESULT_KEY_REVISION,
    SERVICE_INVOKE,
)
from .entity import HagentConfigEntry
from .invoke import invoke_data, link_error, result_data
from .link import LinkClient, LinkError, link_url
from .radio import RadioTap
from .runtime import HagentRuntime, issue_prefixes

PLATFORMS = [
    "binary_sensor",
    "sensor",
    "switch",
    "button",
    "select",
    "number",
    "text",
    "date",
    "time",
    "datetime",
    "climate",
    "fan",
    "light",
    "todo",
    "event",
    "device_tracker",
    "image",
    "ai_task",
    "conversation",
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

INVOKE_SCHEMA = probatio.Schema(
    {
        probatio.Optional(ATTR_DEVICE_ID): probatio.All(cv.ensure_list, [cv.string]),
        probatio.Optional(ATTR_ENTITY_ID): cv.entity_ids,
        probatio.Optional(ATTR_DATA): dict,
        probatio.Optional(ATTR_WAIT, default=True): cv.boolean,
        probatio.Optional(ATTR_TIMEOUT, default=DEFAULT_TIMEOUT): probatio.All(
            probatio.Coerce(float), probatio.Range(min=0.1, max=MAX_TIMEOUT)
        ),
        probatio.Optional(ATTR_ON_TIMEOUT): probatio.In(["cancel", "continue"]),
        probatio.Optional(ATTR_INBOX): probatio.All(
            cv.string, probatio.Match(r"^[a-z0-9][a-z0-9_-]{0,63}\Z")
        ),
        probatio.Optional(ATTR_RESULT_KEY): probatio.All(
            cv.string, probatio.Match(r"\s*\S"), probatio.Length(max=MAX_RESULT_KEY)
        ),
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the ``hagent.invoke`` action as an admin action.

    Admin users and calls without a user (automations, scripts) may call
    it. Other users get ``Unauthorized``, because an agent can act with
    more rights than the user has (see docs/link.md).
    """

    async def handle_invoke(call: ServiceCall) -> ServiceResponse:
        return await _async_invoke(hass, call)

    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_INVOKE,
        handle_invoke,
        schema=INVOKE_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    # Before any link: end a write of config files that a stop of HA cut.
    files = shared_files(hass)

    @callback
    def tell_cut() -> None:
        ir.async_create_issue(
            hass,
            DOMAIN,
            ISSUE_CONFIG_FILES,
            is_fixable=False,
            is_persistent=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_CONFIG_FILES,
            translation_placeholders={"files": ", ".join(files.cut)},
        )

    files.on_cut = tell_cut
    await files.recover()
    return True


async def async_setup_entry(hass: HomeAssistant, entry: HagentConfigEntry) -> bool:
    """Start the link. The entry loads also when the app is down."""
    runtime = HagentRuntime(hass, entry)
    runtime.client = LinkClient(
        async_get_clientsession(hass),
        link_url(entry.data[CONF_HOST], int(entry.data[CONF_PORT])),
        entry.data[CONF_SECRET],
        on_hello=runtime.on_hello,
        on_message=runtime.on_message,
        on_connection=runtime.on_connection,
        on_refused=runtime.on_refused,
        on_another_app=runtime.on_another_app,
        installation_id=entry.unique_id,
    )
    client = runtime.client

    async def send_radio(body: str) -> Any:
        return await client.call_encoded(RADIO_RECORDS, body, COMMAND_TIMEOUT)

    runtime.radio = RadioTap(hass, send_radio)
    runtime.config_files.allow(bool(entry.options.get(CONF_CONFIG_FILES, False)))
    runtime.radio.allowed = bool(entry.options.get(CONF_RADIO_TAP, True))
    entry.async_on_unload(runtime.radio.stop)
    used = entry.data

    async def updated(hass: HomeAssistant, entry: HagentConfigEntry) -> None:
        """Load the entry again for a new address or a new secret. The options
        need no reload."""
        runtime.config_files.allow(bool(entry.options.get(CONF_CONFIG_FILES, False)))
        if entry.data != used:
            hass.config_entries.async_schedule_reload(entry.entry_id)
        elif runtime.radio is not None:
            runtime.radio.set_allowed(bool(entry.options.get(CONF_RADIO_TAP, True)))

    entry.async_on_unload(entry.add_update_listener(updated))
    entry.runtime_data = runtime
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_create_background_task(
        hass, runtime.client.run(), name=f"hagent link {entry.entry_id}"
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HagentConfigEntry) -> bool:
    """Stop the link and unload the platforms."""
    runtime = entry.runtime_data
    if runtime.client is not None:
        await runtime.client.stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: HagentConfigEntry) -> None:
    """Remove the repair issues of the removed config entry."""
    prefixes = issue_prefixes(entry.entry_id)
    for domain, ident in list(ir.async_get(hass).issues):
        if domain == DOMAIN and ident.startswith(prefixes):
            ir.async_delete_issue(hass, DOMAIN, ident)


def _target_agents(
    hass: HomeAssistant, call: ServiceCall
) -> list[tuple[HagentRuntime, str]]:
    """The agents that the action targets: devices, or entities of devices."""
    runtimes = [
        entry.runtime_data for entry in hass.config_entries.async_loaded_entries(DOMAIN)
    ]
    device_ids = list(call.data.get(ATTR_DEVICE_ID, []))
    entities = er.async_get(hass)
    for entity_id in call.data.get(ATTR_ENTITY_ID, []):
        entry = entities.async_get(entity_id)
        if entry is None or entry.platform != DOMAIN or entry.device_id is None:
            msg = f"{entity_id} is not an entity of a hagent agent"
            raise ServiceValidationError(msg)
        device_ids.append(entry.device_id)
    found: list[tuple[HagentRuntime, str]] = []
    for device_id in dict.fromkeys(device_ids):
        for runtime in runtimes:
            agent_id = runtime.agent_for_device(device_id)
            if agent_id is not None:
                if (runtime, agent_id) not in found:
                    found.append((runtime, agent_id))
                break
        else:
            msg = f"device {device_id} is not a hagent agent"
            raise ServiceValidationError(msg)
    return found


async def _async_invoke(hass: HomeAssistant, call: ServiceCall) -> ServiceResponse:
    targets = _target_agents(hass, call)
    if len(targets) != 1:
        msg = "hagent.invoke needs exactly one agent device or agent entity"
        raise ServiceValidationError(msg)
    runtime, agent_id = targets[0]
    fields: dict[str, Any] = {
        "agent_id": agent_id,
        "source": "invoke",
        "data": invoke_data(call.data.get(ATTR_DATA) or {}),
        "wait": call.data[ATTR_WAIT],
        "timeout": call.data[ATTR_TIMEOUT],
        "caller": {
            "context_id": call.context.id,
            "user_id": call.context.user_id,
        },
    }
    if ATTR_ON_TIMEOUT in call.data:
        fields["on_timeout"] = call.data[ATTR_ON_TIMEOUT]
    if ATTR_INBOX in call.data:
        if runtime.revision < INBOX_REVISION:
            msg = "hagent.invoke with an inbox needs a newer hagent app"
            raise ServiceValidationError(msg)
        fields["inbox"] = call.data[ATTR_INBOX]
    if ATTR_RESULT_KEY in call.data:
        if runtime.revision < RESULT_KEY_REVISION:
            msg = "hagent.invoke with a result key needs a newer hagent app"
            raise ServiceValidationError(msg)
        fields["result_key"] = call.data[ATTR_RESULT_KEY]
    try:
        data = await runtime.invoke(fields)
    except LinkError as err:
        raise link_error(err) from err
    if not isinstance(data, dict):
        msg = "hagent: the app sent no response data"
        raise HomeAssistantError(msg)
    result_data(data)  # raises for status error or cancelled
    return data if call.return_response else None
