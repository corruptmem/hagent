"""The ``config_files`` messages of the link (revision 27, TASK-300, see
docs/link.md, "Config files").

The app sends a question with an ID. The integration answers one time, with
``config_files_result``. The answer has no response.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .config_files import OPTION_OFF, OPTION_OFF_TEXT, ConfigFiles
from .config_rules import RuleError
from .const import CONFIG_FILES_RESULT, DOMAIN
from .link import LinkError
from .values import text

if TYPE_CHECKING:
    from .runtime import HagentRuntime

_LOGGER = logging.getLogger(__name__)
_KEY: HassKey[ConfigFiles] = HassKey(f"{DOMAIN}_config_files")
# The operations that touch no config file, so they need no option.
_ALWAYS = frozenset({"state", "status"})


@callback
def shared_files(hass: HomeAssistant) -> ConfigFiles:
    """The config files of this HA. All entries share them."""
    if _KEY not in hass.data:
        hass.data[_KEY] = ConfigFiles(hass)
    return hass.data[_KEY]


class ConfigFilesLink:
    """The questions of one app about the config files."""

    def __init__(self, runtime: HagentRuntime) -> None:
        self._runtime = runtime
        # The option of the config entry. The set-up of the entry sets it.
        self.allowed = False

    @callback
    def receive(self, msg: Mapping[str, Any]) -> None:
        """Handle one message. The link goes on during the work."""
        if text(msg.get("id")) is not None:
            # The task belongs to HA, not to the entry: a reload of the entry must
            # not cancel a write.
            self._runtime.hass.async_create_background_task(
                self._answer(msg), "hagent config files"
            )

    async def _answer(self, msg: Mapping[str, Any]) -> None:
        answer: dict[str, Any] = {"type": CONFIG_FILES_RESULT, "id": msg["id"]}
        try:
            answer |= {"ok": True, "data": await self._data(msg)}
        except RuleError as err:
            error = {"code": err.code, "message": err.message}
            answer |= {"ok": False, "error": error}
        except Exception:
            _LOGGER.exception("hagent: a call for config files failed")
            error = {"code": "failed", "message": "see the log of Home Assistant"}
            answer |= {"ok": False, "error": error}
        client = self._runtime.client
        if client is None:
            return
        try:
            await client.send(answer)
        except LinkError:
            # The app asks for the state of a write again.
            return

    async def _data(self, msg: Mapping[str, Any]) -> dict[str, Any]:
        if not self.allowed and msg.get("op") not in _ALWAYS:
            raise RuleError(OPTION_OFF, OPTION_OFF_TEXT)
        if msg.get("op") == "state":
            return {"allowed": self.allowed}
        files = shared_files(self._runtime.hass)
        return await files.handle(msg, lambda: self.allowed)
