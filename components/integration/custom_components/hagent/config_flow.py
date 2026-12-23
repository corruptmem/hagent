"""The config flow of the hagent integration.

The user enters the host, the port and the secret of the hagent app. The
app shows them in ``GET api/integration`` (see docs/api.md).

The flow connects once and reads the ``hello`` message. The installation ID
from that message is the unique ID of the entry. A second set-up of the
same installation updates the host, the port and the secret of the entry.
"""

from __future__ import annotations

from typing import Any

import probatio
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_RADIO_TAP, CONF_SECRET, DEFAULT_PORT, DOMAIN
from .link import (
    LinkAuthError,
    LinkError,
    LinkProtocolError,
    link_url,
    open_link,
)

USER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_HOST): str,
        probatio.Required(CONF_PORT, default=DEFAULT_PORT): probatio.All(
            probatio.Coerce(int), probatio.Range(min=1, max=65535)
        ),
        probatio.Required(CONF_SECRET): str,
    }
)


class HagentConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up the link to the hagent app."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry[Any]) -> OptionsFlow:
        """The options: the switch of the radio tap (TASK-254.1)."""
        return HagentOptionsFlow()

    async def _check(self, data: dict[str, Any]) -> tuple[str | None, str | None]:
        """Connect once. Return (installation ID, error key)."""
        try:
            ws, hello = await open_link(
                async_get_clientsession(self.hass),
                link_url(data[CONF_HOST], int(data[CONF_PORT])),
                data[CONF_SECRET],
                heartbeat=None,
            )
        except LinkAuthError:
            return None, "invalid_auth"
        except LinkProtocolError:
            return None, "protocol"
        except LinkError:
            return None, "cannot_connect"
        await ws.close()
        return str(hello.get("installation_id") or ""), None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the host, the port and the secret."""
        errors: dict[str, str] = {}
        if user_input is not None:
            installation_id, error = await self._check(user_input)
            if error is None:
                await self.async_set_unique_id(installation_id)
                self._abort_if_unique_id_configured(updates=user_input)
                return self.async_create_entry(title="hagent", data=user_input)
            errors["base"] = error
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )


class HagentOptionsFlow(OptionsFlow):
    """Allow or forbid the radio tap (TASK-254.1).

    The tap runs only when the app asks for it. With the option off, it stays
    off also when the app asks.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the switch of the radio tap."""
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_RADIO_TAP: bool(user_input[CONF_RADIO_TAP])}
            )
        current = bool(self.config_entry.options.get(CONF_RADIO_TAP, True))
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {probatio.Required(CONF_RADIO_TAP, default=current): bool}
            ),
        )
