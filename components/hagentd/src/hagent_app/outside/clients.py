"""The OAuth clients that can ask for access (TASK-274).

A client ID is a URL of the vendor of the program (a **client ID metadata
document**, CIMD): the app reads the name and the return addresses from it. Only
the holder of the domain can write there, so the consent page shows the host of
the URL. The name is only text of the client.

``CLI`` is the one client that the app knows by itself: the command-line program
of this repository. Only it can use a short code (RFC 8628). There is no
registration of clients (RFC 7591): the MCP specification replaced it.

A program on a computer takes the answer at a loopback address, with a port that
it chooses at each login. So the port of a loopback address does not count, as
RFC 8252 says. Each other part must be equal.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Protocol
from urllib.parse import unquote, urlsplit

from hagent_app.common.people import clean_name
from hagent_app.skills.fetch import Download, FetchError, HttpFetcher, check_url

CLI: Final = "hagent-remote"
MAX_DOCUMENT: Final = 64 * 1024
FETCH_SECONDS: Final = 10.0
CACHE_SECONDS: Final = 3600.0
MAX_CACHED: Final = 100
_MAX_URI: Final = 2000
_LOOPBACK: Final = frozenset({"localhost", "127.0.0.1", "::1"})


class ClientError(Exception):
    """The app does not accept the client. The text is for the person."""


@dataclass(frozen=True, slots=True)
class Client:
    """``host`` is the proof of the vendor, or ``None`` for ``CLI``."""

    id: str
    name: str
    host: str | None
    redirect_uris: tuple[str, ...]

    def accepts(self, redirect_uri: str) -> bool:
        return any(same_uri(redirect_uri, known) for known in self.redirect_uris)


_CLI_CLIENT: Final = Client(
    CLI, "hagent command line", None, ("http://127.0.0.1/callback",)
)


class Fetcher(Protocol):
    async def get(self, url: str) -> Download: ...


def is_loopback(uri: str) -> bool:
    """True for a plain HTTP address of the computer of the browser."""
    parts = urlsplit(uri)
    return parts.scheme == "http" and parts.hostname in _LOOPBACK


def usable_uri(uri: object) -> bool:
    """True for a return address that OAuth 2.1 permits: HTTPS or loopback, with
    no user name and no fragment."""
    if not isinstance(uri, str) or not uri.isascii() or len(uri) > _MAX_URI:
        return False
    if any(c <= " " or c in '\\"<>;,' or c == "\x7f" for c in uri):
        return False
    try:
        parts = urlsplit(uri)
        _ = parts.port
    except ValueError:
        return False
    if not parts.hostname or "@" in parts.netloc or "#" in uri:
        return False
    return parts.scheme == "https" or is_loopback(uri)


def same_uri(uri: str, known: str) -> bool:
    if uri == known:
        return True
    if not is_loopback(uri) or not is_loopback(known):
        return False
    a, b = urlsplit(uri), urlsplit(known)
    return (a.hostname, a.path, a.query) == (b.hostname, b.path, b.query)


def origin_of(uri: str) -> str:
    parts = urlsplit(uri)
    return f"{parts.scheme}://{parts.netloc}"


class Clients:
    """The clients, with a cache of their documents."""

    def __init__(
        self,
        fetcher: Fetcher | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetcher = fetcher or HttpFetcher(
            max_bytes=MAX_DOCUMENT, timeout=FETCH_SECONDS
        )
        self._clock = clock
        self._cache: dict[str, tuple[float, Client]] = {}

    async def find(self, client_id: str) -> Client:
        """The client of an ID. Raise ``ClientError``."""
        if client_id == CLI:
            return _CLI_CLIENT
        check_client_id(client_id)
        cached = self._cache.get(client_id)
        if cached is not None and cached[0] > self._clock():
            return cached[1]
        try:
            found = await self._fetcher.get(client_id)
        except FetchError as err:
            msg = f"hagent cannot read the document of the program: {err.message}"
            raise ClientError(msg) from None
        if found.url != client_id:
            msg = "the document of the program is at another address"
            raise ClientError(msg)
        client = read_document(client_id, found.data)
        self._cache.pop(client_id, None)
        while len(self._cache) >= MAX_CACHED:
            del self._cache[next(iter(self._cache))]
        self._cache[client_id] = (self._clock() + CACHE_SECONDS, client)
        return client


def check_client_id(client_id: str) -> None:
    """The rules of the draft for the URL. ``HttpFetcher`` also refuses each
    address that is not public."""
    msg = "the ID of the program is not a valid https address"
    try:
        check_url(client_id)
        parts = urlsplit(client_id)
    except FetchError, ValueError:
        raise ClientError(msg) from None
    segments = unquote(parts.path).split("/")
    if (
        client_id != client_id.strip()
        or not client_id.isascii()
        or parts.path in {"", "/"}
        or "#" in client_id
        or any(s in {".", ".."} for s in segments)
    ):
        raise ClientError(msg)


def read_document(client_id: str, data: bytes) -> Client:
    try:
        document: Any = json.loads(data)
    except ValueError:
        document = None
    if not isinstance(document, dict) or document.get("client_id") != client_id:
        msg = "the document of the program does not name its own address"
        raise ClientError(msg)
    if document.get("token_endpoint_auth_method", "none") != "none":
        msg = "the program wants a way to prove itself that hagent does not know"
        raise ClientError(msg)
    raw = document.get("redirect_uris")
    uris = tuple(u for u in raw if usable_uri(u)) if isinstance(raw, list) else ()
    if not uris:
        msg = "the document of the program has no return address that hagent accepts"
        raise ClientError(msg)
    host = urlsplit(client_id).hostname or ""
    return Client(client_id, clean_name(document.get("client_name"), host), host, uris)
