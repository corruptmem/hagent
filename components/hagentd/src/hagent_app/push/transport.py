"""The request to a push service.

A browser gives the address (the **endpoint**), and the app sends to it. So a
person could make the app call a host of the home network. These rules stop it:

- only ``https`` on port 443, with no user name in the address;
- only public addresses: ``PublicResolver`` checks the addresses that aiohttp
  connects to, and ``check_url`` checks an address with no name;
- no redirect, and no proxy of the environment;
- the app reads only the status of the answer, never the body.

The app checks the endpoint when it stores it and again at each send. An
endpoint is a secret of the browser: no log and no answer holds one.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from typing import Final, Protocol
from urllib.parse import urlsplit

import aiohttp
from yarl import URL

from hagent_app.skills.fetch import FetchError, PublicResolver, check_url

SEND_SECONDS: Final = 8.0
MAX_ENDPOINT: Final = 1000
_HTTPS_PORT = 443
_PLAIN = re.compile(r"https://[!-\[\]-~]+", re.IGNORECASE)


class EndpointError(Exception):
    """The app does not send to this endpoint. The text holds no part of it."""


class UnreachableError(Exception):
    """The push service gave no answer."""


def check_endpoint(endpoint: str) -> str:
    """The origin of the push service. Raise ``EndpointError``."""
    msg = "the endpoint must be a public https address"
    if len(endpoint) > MAX_ENDPOINT or not _PLAIN.fullmatch(endpoint):
        raise EndpointError(msg)
    try:
        checked = check_url(endpoint)
        # The host that aiohttp uses must be the host that the check saw.
        same = URL(endpoint).host == checked.host
    except FetchError, ValueError:
        raise EndpointError(msg) from None
    if checked.port != _HTTPS_PORT or not same or "#" in endpoint:
        raise EndpointError(msg)
    return f"https://{urlsplit(endpoint).netloc.lower().removesuffix(':443')}"


class Transport(Protocol):
    """The network of the push service. A test gives a fake one."""

    async def post(self, endpoint: str, headers: Mapping[str, str], body: bytes) -> int:
        """Send the body. Return the HTTP status. Raise ``EndpointError`` or
        ``UnreachableError``."""
        ...


class HttpTransport:
    """The real network. ``allow_private`` is for the tests of this class
    only: it also permits plain HTTP and each port."""

    def __init__(self, *, allow_private: bool = False) -> None:
        self._allow_private = allow_private

    async def post(self, endpoint: str, headers: Mapping[str, str], body: bytes) -> int:
        """See ``Transport``."""
        if not self._allow_private:
            check_endpoint(endpoint)
        connector = aiohttp.TCPConnector(
            resolver=PublicResolver(allow_private=self._allow_private),
            use_dns_cache=False,
            force_close=True,
        )
        try:
            async with (
                asyncio.timeout(SEND_SECONDS),
                aiohttp.ClientSession(
                    connector=connector,
                    trust_env=False,
                    cookie_jar=aiohttp.DummyCookieJar(),
                ) as session,
                session.post(
                    endpoint, data=body, headers=headers, allow_redirects=False
                ) as response,
            ):
                return response.status
        except (aiohttp.ClientError, OSError, ValueError) as err:
            # The text of the error can hold the endpoint. ``TimeoutError`` is
            # an ``OSError``.
            msg = type(err).__name__
            raise UnreachableError(msg) from None
