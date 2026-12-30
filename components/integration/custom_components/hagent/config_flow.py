"""The config flow of the hagent integration.

The user enters the host, the port and the secret of the hagent app. The
app shows them in ``GET api/integration`` (see docs/api.md).

The flow connects once and reads the ``hello`` message. The installation ID
from that message is the unique ID of the entry. A second set-up of the
same installation updates the host, the port and the secret of the entry.

When the app refuses the secret, the link starts the re-authentication flow. It
asks only for the new secret. When another installation answers at the address, the
flow shows which agents go from HA, and changes the entry only after a
confirmation.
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

from .const import CONF_RADIO_TAP, CONF_SECRET, DEFAULT_PORT, DOMAIN
from .link import (
    LinkAuthError,
    LinkError,
    LinkProtocolError,
    Message,
    link_url,
    open_link,
)
from .replace import what_goes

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
CONF_REPLACE = "replace"
REPLACE_SCHEMA = probatio.Schema({probatio.Required(CONF_REPLACE, default=False): bool})


class HagentConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up the link to the hagent app."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry[Any]) -> OptionsFlow:
        """The options: the switch of the radio tap (TASK-254.1)."""
        return HagentOptionsFlow()

    # The confirmation of another app: its installation ID and the list of what
    # goes, as the user saw them, and the secret.
    _shown: tuple[str, str] | None = None
    _new_secret: str = ""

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

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the host, the port and the secret."""
        errors: dict[str, str] = {}
        if user_input is not None:
            hello, error = await self._check(user_input)
            if error is None:
                await self.async_set_unique_id(_installation(hello))
                # The update listener of the entry loads it again.
                self._abort_if_unique_id_configured(
                    updates=user_input, reload_on_update=False
                )
                # One address has one app. The entry that is there asks the user
                # itself when another app answers.
                for entry in self._async_current_entries():
                    if _address(entry.data) == _address(user_input):
                        return self.async_abort(reason="same_address")
                return self.async_create_entry(title="hagent", data=user_input)
            errors["base"] = error
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """The app refused the secret of the entry, or it is another app. A check
        with the present secret tells which."""
        return await self._repair(entry_data[CONF_SECRET], first=True)

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new secret."""
        if user_input is not None:
            return await self._repair(user_input[CONF_SECRET])
        return self._ask_secret({})

    async def async_step_reauth_replace(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before another app replaces the app of the entry."""
        if user_input is None or self._shown is None:
            return self._ask_replace({})
        if user_input[CONF_REPLACE] is not True:
            return self._ask_replace({"base": "not_confirmed"})
        return await self._repair(self._new_secret, confirmed=self._shown)

    async def _repair(
        self,
        secret: str,
        *,
        first: bool = False,
        confirmed: tuple[str, str] | None = None,
    ) -> ConfigFlowResult:
        """Check the secret, then change the entry.

        ``confirmed`` is what the user agreed to: the new installation ID and the
        list of what goes. For another list, the user must agree again.
        """
        entry = self._get_reauth_entry()
        seen = (entry.data, entry.unique_id)
        hello, error = await self._check({**entry.data, CONF_SECRET: secret})
        # The check takes time. In this time, another step or the user can change
        # the entry, and the link can open again: this result is then too old.
        if (
            self.hass.config_entries.async_get_entry(entry.entry_id) is not entry
            or (entry.data, entry.unique_id) != seen
            or not self._in_progress()
        ):
            return self.async_abort(reason="entry_changed")
        if error is not None:
            # No error before the user entered a secret.
            return self._ask_secret({} if first else {"base": error})
        found = _installation(hello) or entry.unique_id
        other = self.hass.config_entries.async_entry_for_domain_unique_id(
            DOMAIN, found or ""
        )
        if other is not None and other.entry_id != entry.entry_id:
            return self.async_abort(reason="already_configured")
        if found != entry.unique_id:
            now = (str(found), what_goes(self.hass, entry, hello))
            if now != confirmed:
                self._new_secret, self._shown = secret, now
                return self._ask_replace({})
        # The update listener of the entry loads it again.
        return self.async_update_and_abort(
            entry, unique_id=found, data_updates={CONF_SECRET: secret}
        )

    def _in_progress(self) -> bool:
        flows = self.hass.config_entries.flow.async_progress_by_handler(
            DOMAIN, include_uninitialized=True
        )
        return any(flow["flow_id"] == self.flow_id for flow in flows)

    def _ask_secret(self, errors: dict[str, str]) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=SECRET_SCHEMA,
            errors=errors,
            description_placeholders=_address(entry.data),
        )

    def _ask_replace(self, errors: dict[str, str]) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        new, goes = self._shown or ("", "")
        return self.async_show_form(
            step_id="reauth_replace",
            data_schema=REPLACE_SCHEMA,
            errors=errors,
            description_placeholders={
                **_address(entry.data),
                "old": entry.unique_id or "?",
                "new": new,
                "goes": goes,
            },
        )


def _installation(hello: Mapping[str, Any]) -> str:
    return str(hello.get("installation_id") or "")


def _address(data: Mapping[str, Any]) -> dict[str, str]:
    return {"host": str(data.get(CONF_HOST)), "port": str(data.get(CONF_PORT))}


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
