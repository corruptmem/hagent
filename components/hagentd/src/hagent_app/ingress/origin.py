"""The Origin and Host check of the management API (design-machine
section 9.1, TASK-210.5).

The Ingress guard admits each request from an allowed address, and a browser
adds the session cookie by itself (``hagent_app.login``). So a hostile web page
in a browser on the LAN can send requests to the API. Two attacks follow:

- **Cross-site requests.** The page sends a request with a simple content
  type. The browser sends it without a CORS preflight.
- **DNS rebinding.** The page points its own host name at the address of
  hagent. The browser then treats the API as the origin of the page.

The sandbox origins of the machine agents are on the same host as the UI,
on other ports, so a view page is also a foreign origin.

The guard checks each request to ``/api/``:

- The ``Host`` of the request must be a **UI host**: a loopback name on
  any port, or the host of an allowed UI origin. A rebound host name is
  not on the list. This applies to each method, also GET.
- An ``Origin`` header must name the origin of the UI at this ``Host``
  (``from_ui``). A sandbox origin has another port, so the guard refuses it. When
  the options name only an ``https`` origin for the host, a page on plain HTTP is
  another origin too: anybody in the network path can write such a page.
- A request that can change data (not GET, HEAD or OPTIONS) must have an
  ``Origin`` header or the header ``X-Hagent-UI: 1``. A page of another
  origin cannot set ``X-Hagent-UI`` without a CORS preflight, which the
  API refuses.

The allowed UI origins are ``ingress.ui_origins`` and, from the
``link.host`` option, ``http://<link.host>:<port>`` and
``http://<link.host>``.

The guard does not check the integration link path: HA Core connects there
with the link secret. The guard refuses every request until it starts.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.typedefs import Handler

from hagent_app.config import ConfigError
from hagent_app.http.errors import ApiError
from hagent_app.ingress.config import IngressConfig
from hagent_app.link.config import LinkConfig

if TYPE_CHECKING:
    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
UI_HEADER = "X-Hagent-UI"
LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "[::1]"})
API_PREFIX = "/api/"


def host_name(host: str) -> str:
    """The name part of a ``Host`` value, without the port."""
    host = host.lower()
    if host.startswith("["):
        return host[: host.find("]") + 1] if "]" in host else host
    return host.rsplit(":", 1)[0] if ":" in host else host


def parse_origins(values: Iterable[str]) -> frozenset[str]:
    """The ``host[:port]`` of each UI origin. Raise ``ConfigError``."""
    if isinstance(values, str):
        msg = "option 'ingress.ui_origins' must be a list"
        raise ConfigError(msg)
    hosts = set()
    for value in values:
        parts = urlsplit(str(value).strip())
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            msg = (
                "option 'ingress.ui_origins' is not valid: "
                f"{value!r} (use scheme://host[:port])"
            )
            raise ConfigError(msg)
        if parts.path not in {"", "/"} or parts.query or "@" in parts.netloc:
            msg = f"option 'ingress.ui_origins' is not an origin: {value!r}"
            raise ConfigError(msg)
        try:
            _ = parts.port
        except ValueError:
            msg = f"option 'ingress.ui_origins' has a bad port: {value!r}"
            raise ConfigError(msg) from None
        hosts.add(parts.netloc.lower())
    return frozenset(hosts)


def origin_ports(values: Iterable[str]) -> frozenset[int]:
    """The port of each UI origin, with the default port of its scheme. A
    reverse proxy in front of the app listens there. Raise ``ConfigError``."""
    parse_origins(values)
    found = set()
    for value in values:
        parts = urlsplit(str(value).strip())
        found.add(parts.port or (443 if parts.scheme == "https" else 80))
    return frozenset(found)


def https_origins(values: Iterable[str]) -> dict[str, str]:
    """The ``https`` origins of the UI by the ``Host`` value that a browser
    sends for them, in the order of the option. Raise ``ConfigError``."""
    parse_origins(values)
    found = {}
    for value in values:
        parts = urlsplit(str(value).strip())
        if parts.scheme == "https":
            # A browser leaves the default port out of Host.
            host = parts.netloc.lower().removesuffix(":443")
            found[host] = f"https://{host}"
    return found


# The scheme that the browser uses. ``OriginGuard`` sets it.
UI_SCHEME: Final = web.RequestKey("ui_scheme", str)


def ui_scheme(request: web.Request) -> str:
    """``https`` when the ``Host`` of the request is the host of an ``https``
    origin in ``ingress.ui_origins``, else the scheme of the connection. A TLS
    proxy in front of the app sends plain HTTP, and the app trusts no header
    that says otherwise (TASK-267.1)."""
    scheme: str = request.get(UI_SCHEME, request.scheme)
    return scheme


# The origins of the UI at the ``Host`` of the request. ``check_request`` sets
# them, because it knows the options.
_UI_ORIGINS: Final = web.RequestKey("ui_origins", frozenset)


def from_origins(request: web.Request, origins: Collection[str]) -> bool:
    """True when no page of another origin sent the request. ``origins`` has the
    origins that count as the own one. A browser adds ``Origin`` to each change and
    to each WebSocket, and a page cannot change it. Each check of an ``Origin``
    header calls this function (TASK-292.32)."""
    origin = request.headers.get("Origin")
    return origin is None or origin.lower() in origins


def from_ui(request: web.Request) -> bool:
    """``from_origins`` with the origins of the UI at the ``Host`` of the
    request. Without the Origin guard, both schemes pass."""
    origins = request.get(_UI_ORIGINS) or _origins(request.headers.get("Host", ""))
    return from_origins(request, origins)


def _origins(host: str, *, https: bool = False) -> frozenset[str]:
    schemes = ("https",) if https else ("http", "https")
    return frozenset(f"{scheme}://{host.lower()}" for scheme in schemes)


@dataclass(frozen=True, slots=True)
class UiHosts:
    """The hosts of the UI: ``host[:port]`` as a browser sends them in
    ``Host``. ``https`` has the ones that ``ingress.ui_origins`` names only with
    ``https``. The app does not know the scheme of the others: a TLS proxy can be
    in front of them."""

    hosts: frozenset[str]
    https: frozenset[str] = frozenset()

    def origins(self, host: str) -> frozenset[str]:
        """The origins of the UI at this ``Host``."""
        return _origins(host, https=host.lower() in self.https)

    def allows(self, host: str) -> bool:
        host = host.lower()
        return host in self.hosts or host_name(host) in LOOPBACK_NAMES


def ui_hosts(ctx: AppContext) -> UiHosts:
    """The UI hosts from the options."""
    config = ctx.config.section("ingress", IngressConfig)
    hosts = set(parse_origins(config.ui_origins))
    link_host = ctx.config.section("link", LinkConfig).host.strip().lower()
    if link_host:
        name = f"[{link_host}]" if ":" in link_host else link_host
        hosts.update({f"{name}:{ctx.config.port}", name})
    plain = {
        urlsplit(value.strip()).netloc.lower().removesuffix(":80")
        for value in config.ui_origins
        if value.strip().lower().startswith("http://")
    }
    https = frozenset(https_origins(config.ui_origins)) - plain
    return UiHosts(frozenset(hosts), https)


class OriginGuard:
    """A component with the Origin and Host middleware.

    Add the middleware after the Ingress guard:
    ``http.add_middleware(origin.middleware)``. ``exempt_paths`` lists
    exact raw paths that the guard does not check (the integration link).
    A route of ``own_scheme_paths`` calls ``from_ui`` itself: the login answers a
    browser on plain HTTP with the address of the UI.
    """

    name = "origin_guard"

    def __init__(
        self,
        *,
        exempt_paths: Sequence[str] = (),
        own_scheme_paths: Sequence[str] = (),
    ) -> None:
        self._exempt = frozenset(exempt_paths)
        self._own_scheme = frozenset(own_scheme_paths)
        self._hosts: UiHosts | None = None
        self._https: frozenset[str] = frozenset()

    async def start(self, ctx: AppContext) -> None:
        self._hosts = ui_hosts(ctx)
        config = ctx.config.section("ingress", IngressConfig)
        self._https = frozenset(https_origins(config.ui_origins))
        _LOG.info(
            "the API accepts the UI hosts %s and loopback",
            ", ".join(sorted(self._hosts.hosts)) or "(none)",
        )

    async def stop(self) -> None:
        self._hosts = None

    @web.middleware
    async def middleware(
        self, request: web.Request, handler: Handler
    ) -> web.StreamResponse:
        raw = request.rel_url.raw_path
        # The raw and the decoded path: "/api%2Fagents" is no API path for
        # the router, but the guard does not depend on that.
        api = raw.startswith(API_PREFIX) or request.path.startswith(API_PREFIX)
        if not api or raw in self._exempt:
            return await handler(request)
        hosts = self._hosts
        if hosts is None:
            raise ApiError(503, "not_ready", "the app is starting or stopping")
        check_request(request, hosts, any_scheme=raw in self._own_scheme)
        if request.headers.get("Host", "").lower() in self._https:
            request[UI_SCHEME] = "https"
        return await handler(request)


def check_request(
    request: web.Request, hosts: UiHosts, *, any_scheme: bool = False
) -> None:
    """Raise ``ApiError`` 403 if the request is not from the UI. With
    ``any_scheme``, the handler checks the scheme of the origin."""
    host = request.headers.get("Host", "")
    if not hosts.allows(host):
        msg = (
            f"the API does not answer the host {host!r}; "
            "add its origin to ingress.ui_origins"
        )
        raise ApiError(403, "foreign_host", msg)
    request[_UI_ORIGINS] = hosts.origins(host)
    if not (from_origins(request, _origins(host)) if any_scheme else from_ui(request)):
        msg = "the request comes from another origin"
        raise ApiError(403, "foreign_origin", msg)
    if "Origin" in request.headers:
        return
    if request.method not in SAFE_METHODS and request.headers.get(UI_HEADER) != "1":
        msg = f"a change needs an Origin header or {UI_HEADER}: 1"
        raise ApiError(403, "origin_required", msg)
