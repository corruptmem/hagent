"""The config flow of the hagent integration.

The user enters the host, the port and the secret of the hagent app. The
app shows them in ``GET api/integration`` (see docs/api.md).

The flow connects once and reads the ``hello`` message. The installation ID
from that message is the unique ID of the entry. A second set-up of the
same installation updates the host, the port and the secret of the entry.

When the app refuses the secret, the link starts the re-authentication flow. It
asks only for the new secret. The entry keeps its installation: when another one
answers at the address, the flow changes nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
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

from .const import CONF_CONFIG_FILES, CONF_RADIO_TAP, CONF_SECRET, DEFAULT_PORT, DOMAIN
from .link import (
    LinkAuthError,
    LinkError,
    LinkProtocolError,
    Message,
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
SECRET_SCHEMA = probatio.Schema({probatio.Required(CONF_SECRET): str})


class HagentConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up the link to the hagent app."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry[Any]) -> OptionsFlow:
        """The options: the radio tap and the config files."""
        return HagentOptionsFlow()

    async def _check(self, data: dict[str, Any]) -> tuple[Message, str | None]:
        """Connect once. Return (hello, error key)."""
        try:
            ws, hello = await open_link(
                async_get_clientsession(self.hass),
                link_url(data[CONF_HOST], int(data[CONF_PORT])),
                data[CONF_SECRET],
                heartbeat=None,
            )
        except LinkAuthError:
            return {}, "invalid_auth"
        except LinkProtocolError:
            return {}, "protocol"
        except LinkError:
            return {}, "cannot_connect"
        await ws.close()
        return hello, None

    async def _save(
        self, data: dict[str, Any], repairs: ConfigEntry[Any] | None = None
    ) -> ConfigFlowResult | str:
        """Check ``data`` with the app, then write it to the entry of the app, or
        make a new entry. Return an error key when the check fails.

        Only this function writes an entry. The check takes time, and in this time
        another step or the user can change the entry. The result is then too old,
        so it changes nothing. ``repairs`` is the entry that asked for the secret.
        """
        before = self._entries()
        hello, error = await self._check(data)
        now = self._entries()
        app = hello.get("installation_id")
        if repairs is not None:
            ident: str | None = repairs.entry_id
        else:
            both = (before | now).items()
            ident = next((i for i, (_, found) in both if app and found == app), None)
        if not self._in_progress() or before.get(ident) != now.get(ident):
            return self.async_abort(reason="entry_changed")
        if error is not None:
            return error
        if repairs is not None and repairs.unique_id not in {None, app}:
            return self.async_abort(reason="another_app")
        # One address has one app. An entry that keeps its address passes.
        used = [_address(found) for found, _ in now.values()]
        keeps = ident in now and _address(now[ident][0]) == _address(data)
        if _address(data) in used and not keeps:
            return self.async_abort(reason="same_address")
        entry = self.hass.config_entries.async_get_entry(ident) if ident else None
        if entry is None:
            await self.async_set_unique_id(app)
            return self.async_create_entry(title="hagent", data=data)
        reason = "already_configured" if repairs is None else "reauth_successful"
        # The update listener of the entry loads it again.
        return self.async_update_and_abort(entry, data_updates=data, reason=reason)

    def _entries(self) -> dict[str | None, tuple[Mapping[str, Any], str | None]]:
        """The data and the installation ID of each entry, by its entry ID."""
        return {
            entry.entry_id: (entry.data, entry.unique_id)
            for entry in self._async_current_entries()
        }

    def _in_progress(self) -> bool:
        flows = self.hass.config_entries.flow.async_progress_by_handler(
            DOMAIN, include_uninitialized=True
        )
        return any(flow["flow_id"] == self.flow_id for flow in flows)

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the host, the port and the secret."""
        errors: dict[str, str] = {}
        if user_input is not None:
            result = await self._save(user_input)
            if not isinstance(result, str):
                return result
            errors["base"] = result
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reauth(
        self, _entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """The app refused the secret of the entry."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new secret."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            result = await self._save({**entry.data, **user_input}, entry)
            if not isinstance(result, str):
                return result
            errors["base"] = result
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=SECRET_SCHEMA,
            errors=errors,
            description_placeholders=_address(entry.data),
        )


def _address(data: Mapping[str, Any]) -> dict[str, str]:
    return {"host": str(data.get(CONF_HOST)), "port": str(data.get(CONF_PORT))}


class HagentOptionsFlow(OptionsFlow):
    """Allow or forbid what the app can ask for: the radio tap (TASK-254.1) and
    the config files (TASK-300).

    With an option off, the integration refuses also when the app asks.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the switches."""
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_RADIO_TAP: bool(user_input[CONF_RADIO_TAP]),
                    CONF_CONFIG_FILES: bool(user_input[CONF_CONFIG_FILES]),
                }
            )
        options = self.config_entry.options
        current = bool(options.get(CONF_RADIO_TAP, True))
        files = bool(options.get(CONF_CONFIG_FILES, False))
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_RADIO_TAP, default=current): bool,
                    probatio.Required(CONF_CONFIG_FILES, default=files): bool,
                }
            ),
        )
