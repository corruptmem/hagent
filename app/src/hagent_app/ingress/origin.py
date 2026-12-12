"""The Origin and Host check of the management API (design-machine
section 9.1, TASK-210.5).

A standalone install has no login. The Ingress guard admits each request
from an allowed address, so a hostile web page in a browser on the LAN can
send requests to the API. Two attacks follow:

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
- An ``Origin`` header must have the same host and port as ``Host``. A
  sandbox origin has another port, so the guard refuses it.
- A request that can change data (not GET, HEAD or OPTIONS) must have an
  ``Origin`` header or the header ``X-Hagent-UI: 1``. A page of another
  origin cannot set ``X-Hagent-UI`` without a CORS preflight, which the
  API refuses.

The allowed UI origins are ``ingress.ui_origins`` and, from the
``link.host`` option, ``http://<link.host>:<port>`` and
``http://<link.host>``.

The guard does not check a request from the Supervisor address on an HA
app install. Ingress forwards the ``Origin`` and ``Host`` of the browser,
which name the HA host, and the HA login protects Ingress. The guard also
does not check the integration link path: HA Core connects there with the
link secret. The guard refuses every request until it starts.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from aiohttp import web
from aiohttp.typedefs import Handler

from hagent_app.config import SUPERVISOR_WS_URL, ConfigError
from hagent_app.http.errors import ApiError
from hagent_app.http.users import SUPERVISOR_ADDRESS
from hagent_app.ingress.config import IngressConfig
from hagent_app.ingress.guard import address_allowed, parse_networks
from hagent_app.link.config import LinkConfig

if TYPE_CHECKING:
    from hagent_app.app import AppContext

_LOG = logging.getLogger(__name__)

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
UI_HEADER = "X-Hagent-UI"
LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "[::1]"})
API_PREFIX = "/api/"
# The Supervisor address, as the Ingress guard matches it (an IPv4-mapped
# IPv6 address too).
_SUPERVISOR = parse_networks([SUPERVISOR_ADDRESS])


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


@dataclass(frozen=True, slots=True)
class UiHosts:
    """The hosts of the UI: ``host[:port]`` as a browser sends them in
    ``Host``, and whether the install is an HA app install."""

    hosts: frozenset[str]
    app_install: bool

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
    return UiHosts(frozenset(hosts), ctx.config.ha_url == SUPERVISOR_WS_URL)


class OriginGuard:
    """A component with the Origin and Host middleware.

    Add the middleware after the Ingress guard:
    ``http.add_middleware(origin.middleware)``. ``exempt_paths`` lists
    exact raw paths that the guard does not check (the integration link).
    """

    name = "origin_guard"

    def __init__(self, *, exempt_paths: Sequence[str] = ()) -> None:
        self._exempt = frozenset(exempt_paths)
        self._hosts: UiHosts | None = None

    async def start(self, ctx: AppContext) -> None:
        self._hosts = ui_hosts(ctx)
        if not self._hosts.app_install:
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
        if hosts.app_install and address_allowed(request.remote, _SUPERVISOR):
            return await handler(request)
        check_request(request, hosts)
        return await handler(request)


def check_request(request: web.Request, hosts: UiHosts) -> None:
    """Raise ``ApiError`` 403 if the request is not from the UI."""
    host = request.headers.get("Host", "")
    if not hosts.allows(host):
        msg = (
            f"the API does not answer the host {host!r}; "
            "add its origin to ingress.ui_origins"
        )
        raise ApiError(403, "foreign_host", msg)
    origin = request.headers.get("Origin")
    if origin is not None:
        parts = urlsplit(origin)
        if parts.scheme not in {"http", "https"} or parts.netloc.lower() != (
            host.lower()
        ):
            msg = "the request comes from another origin"
            raise ApiError(403, "foreign_origin", msg)
    elif request.method not in SAFE_METHODS and request.headers.get(UI_HEADER) != "1":
        msg = f"a change needs an Origin header or {UI_HEADER}: 1"
        raise ApiError(403, "origin_required", msg)
