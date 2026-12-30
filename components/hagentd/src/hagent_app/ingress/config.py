"""The ``ingress`` section of the app options."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# In a source checkout, the UI build is in ``components/web/dist`` at the root of
# the repository. The app image keeps the same layout in /opt/hagent, so
# this path also holds there (see deploy/standalone/Dockerfile).
SOURCE_UI_DIR = Path(__file__).resolve().parents[4] / "web" / "dist"


@dataclass(frozen=True)
class IngressConfig:
    """Options for the source-address check and the UI files.

    ``allowed_addresses`` lists the addresses and networks (CIDR) that can
    connect. The default is the empty list: the app then refuses each UI
    and API request. For local development, use ``["127.0.0.1"]``.

    ``trusted_proxies`` lists the addresses and networks of the HTTP proxies in
    front of the app. Only a connection from one of them can give the address of the
    client, in ``X-Forwarded-For`` (``client.py``). ``allowed_addresses`` then lists
    the clients and not the proxy. With an empty list, the app reads no such header.

    ``ui_dir`` is the directory of the built UI. An empty value selects
    ``components/web/dist`` in the source checkout.

    ``ui_origins`` lists the origins (``scheme://host[:port]``) of the UI,
    for the Origin and Host check of the API (``origin.py``). ``link.host``
    with the app port and with port 80, and loopback names, are always
    allowed.
    """

    allowed_addresses: list[str] = field(default_factory=list)
    trusted_proxies: list[str] = field(default_factory=list)
    ui_origins: list[str] = field(default_factory=list)
    ui_dir: str = ""

    def ui_path(self) -> Path:
        """The UI directory."""
        return Path(self.ui_dir) if self.ui_dir else SOURCE_UI_DIR
