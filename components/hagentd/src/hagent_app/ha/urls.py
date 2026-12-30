"""The addresses of HA that follow from the WebSocket URL of the app."""

from __future__ import annotations

from typing import Final
from urllib.parse import urlsplit

SOCKET_PATH: Final = "/api/websocket"


def http_base(socket_url: str) -> str:
    """The HTTP address of HA from the WebSocket URL of the app."""
    parts = urlsplit(socket_url)
    scheme = {"ws": "http", "wss": "https"}.get(parts.scheme, parts.scheme)
    path = parts.path.removesuffix("/").removesuffix(SOCKET_PATH)
    return f"{scheme}://{parts.netloc}{path}"
