"""The configuration items of HA over its REST API (TASK-290).

HA changes the automations only through ``/api/config/<domain>/config/<id>``.
Its WebSocket API has no such command. This is the only REST client of the
app for HA, and it is small on purpose: one item, three methods.

- ``get`` reads the item as it stands in the file of HA (``automations.yaml``).
  ``None`` means that the file has no such item: the item does not exist, or
  it comes from another file, for example from a package.
- ``put`` writes the whole item. HA checks it first. It writes nothing when
  the check fails (``ConfigRefusedError``).
- ``delete`` removes the item.

HA has no compare-and-swap. It loads the item again in the background after
the answer, so the entity follows a little later.

Limits: one address (the one of the WebSocket URL), no redirect, no proxy,
``CALL_SECONDS`` for each call and ``MAX_BYTES`` for each answer. No error
text and no log line holds the token or the content of an item. The one
exception is the text of ``ConfigRefusedError``: HA wrote it for the author of
the item, and it can quote the item. Never log it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import quote

import aiohttp
from yarl import URL

from hagent_app import json_text
from hagent_app.ha.client import HAError
from hagent_app.ha.urls import http_base

CALL_SECONDS: Final = 15.0
MAX_BYTES: Final = 1024 * 1024
# The longest text of HA that goes to the author of an item.
MAX_REFUSAL: Final = 1000
# The domains that this client can write. Scripts and scenes have the same API.
DOMAINS: Final = frozenset({"automation"})
_OK, _BAD, _MISSING, _SERVER_ERROR = 200, 400, 404, 500
_FAULTS = (aiohttp.ClientError, OSError, TimeoutError)
# No connection: HA got nothing of the call.
_UNSENT = (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError)
REMOVED: Final = "[removed]"
_BEARER = re.compile(r"\bbearer\s+[^\s\"',;]+", re.IGNORECASE)


class ConfigApiError(HAError):
    """HA did not do the call. With ``unsure``, the app does not know if HA
    did it: a lost answer, or an error of the server."""

    def __init__(self, message: str, *, unsure: bool = False) -> None:
        super().__init__(message)
        self.unsure = unsure


class ConfigRefusedError(HAError):
    """HA checked the item and refused it. HA wrote nothing."""


def valid_id(ident: object) -> bool:
    """True if ``ident`` can be an item in a URL. ``.`` and ``..`` change
    the path."""
    if not isinstance(ident, str) or ident in ("", ".", ".."):
        return False
    return not any(c in "/\\{}" or not c.isprintable() for c in ident)


class HAConfigApi:
    """The calls to HA at the address that the app uses."""

    def __init__(self, socket_url: str, token: str) -> None:
        self._base = http_base(socket_url)
        self._token = token

    async def get(self, domain: str, ident: str) -> dict[str, Any] | None:
        """The item, or ``None``. Raise ``ConfigApiError``."""
        status, body = await self._call("GET", domain, ident)
        if status == _MISSING:
            return None
        found = _parsed(body) if status == _OK else None
        if not isinstance(found, dict):
            msg = f"HA did not give the {domain} item (HTTP {status})"
            raise ConfigApiError(msg)
        return found

    async def put(self, domain: str, ident: str, item: Mapping[str, Any]) -> None:
        """Write the item. An ``id`` in it would win over the ID of the URL,
        so it stays out. Raise ``ConfigRefusedError`` and ``ConfigApiError``."""
        body = {k: v for k, v in item.items() if k != "id"}
        await self._change("POST", domain, ident, body)

    async def delete(self, domain: str, ident: str) -> None:
        """Remove the item. Raise as ``put``."""
        await self._change("DELETE", domain, ident, None)

    async def _change(
        self, method: str, domain: str, ident: str, body: Mapping[str, Any] | None
    ) -> None:
        status, answer = await self._call(method, domain, ident, body)
        if status == _OK:
            return
        if status == _BAD:
            found = _parsed(answer)
            text = found.get("message") if isinstance(found, dict) else None
            text = text if isinstance(text, str) else "HA gave no reason"
            raise ConfigRefusedError(self._safe(text)[:MAX_REFUSAL])
        msg = f"HA did not change the {domain} item (HTTP {status})"
        raise ConfigApiError(msg, unsure=status >= _SERVER_ERROR)

    def _safe(self, text: str) -> str:
        """The text of the other side, for an agent. A server or a proxy can
        repeat the header of the call, so the token goes out before the cut."""
        text = text.replace(self._token, REMOVED) if self._token else text
        return _BEARER.sub(REMOVED, text)

    async def _call(
        self,
        method: str,
        domain: str,
        ident: str,
        body: Mapping[str, Any] | None = None,
    ) -> tuple[int, bytes]:
        if domain not in DOMAINS or not valid_id(ident):
            msg = f"the app cannot name this {domain} item in a URL"
            raise ConfigApiError(msg)
        path = f"{self._base}/api/config/{domain}/config/{quote(ident, safe='')}"
        headers = {"Authorization": f"Bearer {self._token}"}
        data = None
        if body is not None:
            data = json_text.encode(json_text.dumps(body, ensure_ascii=False))
            headers["Content-Type"] = "application/json"
        timeout = aiohttp.ClientTimeout(total=CALL_SECONDS)
        try:
            async with (
                aiohttp.ClientSession(timeout=timeout) as http,
                http.request(
                    method,
                    URL(path, encoded=True),
                    data=data,
                    headers=headers,
                    allow_redirects=False,
                ) as answer,
            ):
                parts, size = [], 0
                async for part in answer.content.iter_chunked(64 * 1024):
                    size += len(part)
                    if size > MAX_BYTES:
                        msg = f"the answer of HA has more than {MAX_BYTES} bytes"
                        raise ConfigApiError(msg, unsure=True)
                    parts.append(part)
                return answer.status, b"".join(parts)
        except _FAULTS as err:
            msg = f"HA did not answer the {domain} call ({type(err).__name__})"
            raise ConfigApiError(msg, unsure=not isinstance(err, _UNSENT)) from None


def _parsed(body: bytes) -> Any:
    try:
        return json.loads(body)
    except ValueError:
        return None
