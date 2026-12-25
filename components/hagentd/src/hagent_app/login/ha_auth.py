"""The OAuth 2 calls to HA for one login (TASK-267.1).

HA needs no registration of a client: the client ID is the origin of the UI,
and the redirect URI is on the same origin. The app proves with PKCE (RFC
7636, ``S256``) that it started the login.

``person`` exchanges the code, reads the user with ``auth/current_user`` on
the WebSocket, and revokes the token. The token lives only in this call. No
error text and no log line holds the code or a token.

``auth/current_user`` is not in the public documentation of HA.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from typing import Any, Final
from urllib.parse import urlencode, urlsplit

import aiohttp

from hagent_app.login.sessions import Person

_LOG = logging.getLogger(__name__)

SOCKET_PATH: Final = "/api/websocket"
# The time for each call to HA.
CALL_SECONDS: Final = 15.0
_MAX_NAME = 200
_FAULTS = (aiohttp.ClientError, OSError, TimeoutError)


class HaLoginError(Exception):
    """HA did not give the user."""


class HaUnreachableError(HaLoginError):
    """HA did not answer, or not as expected."""


class HaRefusedError(HaLoginError):
    """HA refused the code or the user."""


def challenge(verifier: str) -> str:
    """The PKCE challenge of a verifier (``S256``)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def http_base(socket_url: str) -> str:
    """The HTTP address of HA from the WebSocket URL of the app."""
    parts = urlsplit(socket_url)
    scheme = {"ws": "http", "wss": "https"}.get(parts.scheme, parts.scheme)
    path = parts.path.removesuffix("/").removesuffix(SOCKET_PATH)
    return f"{scheme}://{parts.netloc}{path}"


def authorize_url(ha_origin: str, ui_origin: str, state: str, verifier: str) -> str:
    """The page of HA where the person signs in."""
    query = urlencode(
        {
            "response_type": "code",
            "client_id": client_id(ui_origin),
            "redirect_uri": redirect_uri(ui_origin),
            "state": state,
            "code_challenge": challenge(verifier),
            "code_challenge_method": "S256",
        }
    )
    return f"{ha_origin}/auth/authorize?{query}"


def client_id(ui_origin: str) -> str:
    return f"{ui_origin}/"


def redirect_uri(ui_origin: str) -> str:
    return f"{ui_origin}/api/login/callback"


class HaAuth:
    """The calls to HA at the address that the app uses."""

    def __init__(self, socket_url: str) -> None:
        self._socket_url = socket_url
        self._base = http_base(socket_url)

    async def person(self, code: str, ui_origin: str, verifier: str) -> Person:
        """The user of a login code. Raise ``HaLoginError``."""
        timeout = aiohttp.ClientTimeout(total=CALL_SECONDS)
        async with aiohttp.ClientSession(timeout=timeout) as http:
            tokens = await self._exchange(http, code, ui_origin, verifier)
            try:
                return await self._user(http, tokens.get("access_token"))
            finally:
                await self._revoke(http, tokens.get("refresh_token"))

    async def _exchange(
        self, http: aiohttp.ClientSession, code: str, ui_origin: str, verifier: str
    ) -> dict[str, Any]:
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id(ui_origin),
            "code_verifier": verifier,
        }
        try:
            async with http.post(
                f"{self._base}/auth/token", data=form, allow_redirects=False
            ) as answer:
                status = answer.status
                body = await answer.read()
        except _FAULTS as err:
            msg = f"HA did not answer the token request ({type(err).__name__})"
            raise HaUnreachableError(msg) from None
        if status in {400, 401, 403}:
            msg = f"HA refused the login code (HTTP {status})"
            raise HaRefusedError(msg)
        try:
            tokens = json.loads(body)
        except ValueError:
            tokens = None
        if status != 200 or not isinstance(tokens, dict):  # noqa: PLR2004 - HTTP OK
            msg = f"HA sent an unexpected answer to the token request (HTTP {status})"
            raise HaUnreachableError(msg)
        return tokens

    async def _user(self, http: aiohttp.ClientSession, token: object) -> Person:
        try:
            async with http.ws_connect(self._socket_url) as ws:
                await ws.receive_json(timeout=CALL_SECONDS)
                await ws.send_json({"type": "auth", "access_token": token})
                reply = await ws.receive_json(timeout=CALL_SECONDS)
                if reply.get("type") != "auth_ok":
                    msg = "HA refused the token of the login"
                    raise HaRefusedError(msg)
                await ws.send_json({"id": 1, "type": "auth/current_user"})
                reply = await ws.receive_json(timeout=CALL_SECONDS)
        except (*_FAULTS, TypeError, ValueError, AttributeError) as err:
            msg = f"HA did not give the user ({type(err).__name__})"
            raise HaUnreachableError(msg) from None
        user = reply.get("result") if isinstance(reply, dict) else None
        user_id = user.get("id") if isinstance(user, dict) else None
        if not isinstance(user, dict) or not isinstance(user_id, str) or not user_id:
            msg = "HA sent no user for the login"
            raise HaUnreachableError(msg)
        return Person(user_id, str(user.get("name") or user_id)[:_MAX_NAME])

    async def _revoke(self, http: aiohttp.ClientSession, token: object) -> None:
        """Revoke the refresh token. HA then ends its access tokens too."""
        if not isinstance(token, str):
            _LOG.warning("HA gave no refresh token, so the app revoked nothing")
            return
        fault = ""
        for _ in range(2):
            try:
                async with http.post(
                    f"{self._base}/auth/revoke",
                    data={"token": token},
                    allow_redirects=False,
                ) as answer:
                    if answer.status == 200:  # noqa: PLR2004 - HTTP OK
                        return
                    fault = f"HTTP {answer.status}"
            except _FAULTS as err:
                fault = type(err).__name__
        _LOG.warning(
            "HA did not revoke the token of a login (%s). The app did not keep it. "
            "The person can delete it in the HA profile, under Security",
            fault,
        )
