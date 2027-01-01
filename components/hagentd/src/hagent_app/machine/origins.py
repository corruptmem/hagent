"""The sandbox origins of the machine agents (design-machine section 9,
TASK-210.5).

Each machine agent has a listener port of its own, from the range of the
machine settings (``origin_port_first`` to ``origin_port_last``). The
browser sees each port as an origin of its own, so the content of one
agent can never read the UI of hagent or the content of another agent.

The listener serves the ``ui`` and ``api`` ports of its agent at
``/<name>/...`` (TASK-210.6, ``port_proxy.py``), and the MCP Apps sandbox
proxy (the outer frame of the double frame). The proxy page runs on the origin of the
agent with ``allow-same-origin``, as MCP Apps requires. It puts the HTML
of a view into an inner frame with ``sandbox="allow-scripts"`` and no
``allow-same-origin``: the view has an opaque origin. The inner frame
gets the Content-Security-Policy of the proxy page (a ``srcdoc`` frame
inherits the policy of its parent), and the proxy also puts the policy
into the view as a ``meta`` element. The policy allows no network
request: a view gets its data from the host through ``tools/call``.

The proxy page needs a token that the management API gives
(``GET /api/agents/<id>/machine/view``). The token names the agent, the
origin of the UI and an expiry, with an HMAC of a key of the process. So
a foreign page cannot frame the proxy, and the proxy accepts messages only
from the UI origin of the token (``frame-ancestors`` and a check of
``event.origin``).

The listener serves nothing else: no API, no file of the app. Each request
passes these checks first (TASK-210.6, design-machine section 8):

- the address check of the Ingress guard (``ingress.allowed_addresses``);
- a ``Host`` check: the host name must be a host of the UI or a loopback
  name, so that DNS rebinding cannot give a foreign page the origin of an
  agent;
- the session check of the login (TASK-267.1). A browser sends a cookie of the
  UI to each port of the host, so the session cookie arrives here too. The
  forward to the machine drops it (``port_proxy.py``).

Only the operator reaches a sandbox origin: the channel has no route to it. A
linked peer calls an ``api`` port through its own channel (``apis.py``), when
the declaration permits peers.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from aiohttp import web

from hagent_app.ingress.client import Clients, Network, address_allowed
from hagent_app.ingress.origin import (
    LOOPBACK_NAMES,
    UiHosts,
    from_origins,
    host_name,
)
from hagent_app.login import LoginRequiredError, SessionCheck
from hagent_app.machine import port_proxy
from hagent_app.machine.ports import NAME, Port

if TYPE_CHECKING:
    from hagent_app.machine.config import MachineConfig
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

PROXY_PATH = "/view-proxy"
TOKEN_SECONDS = 3600
# A UI origin: a scheme, a host and an optional port. Nothing else, so that
# it can go into a header and a script.
_ORIGIN = re.compile(r"https?://[A-Za-z0-9.\-\[\]:]{1,255}")

# The policy of the proxy page and of each view. A view runs its own
# scripts and styles (inline), and shows images from data URLs. It makes no
# network request and frames nothing.
# Browsers do not know the directive ``webrtc``, so ``GUARD`` removes WebRTC. A
# ``srcdoc`` frame would give a view a new window with WebRTC, and ``frame-src``
# does not stop such a frame. Trusted Types do: each text that a script turns into
# HTML passes the policy of ``GUARD`` first. The proxy page shows no view in a browser
# that does not keep to these two rules (``safe``).
VIEW_CSP = (
    "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
    "img-src data: blob:; font-src data:; media-src data: blob:; "
    "base-uri 'none'; form-action 'none'; "
    "require-trusted-types-for 'script'; trusted-types default"
)

# The first script of each view. The proxy page puts it before the HTML of the view.
GUARD = """
delete window.RTCPeerConnection;
delete window.webkitRTCPeerConnection;
window.trustedTypes.createPolicy("default", {
  createHTML: (text, _type, sink) => {
    if (/srcdoc/i.test(text) || /srcdoc/i.test(sink)) throw new TypeError("no frames");
    return text;
  },
});
document.currentScript.remove();
"""

# The proxy page. ``__UI_ORIGIN__``, ``__VIEW_CSP__`` and ``__GUARD__`` are JSON
# strings.
PROXY_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>view</title>
<meta name="color-scheme" content="light dark">
<style>html,body{margin:0;padding:0;height:100%;overflow:hidden;background:transparent}
iframe{border:0;width:100%;height:100%;display:block}</style></head>
<body><script>
"use strict";
const UI = __UI_ORIGIN__;
const CSP = __VIEW_CSP__;
const GUARD = __GUARD__;
// The test is the behaviour, not the name of the browser: this page has the same
// policy as a view. Without a default policy, a text must not become HTML here.
function safe() {
  try {
    delete window.RTCPeerConnection;
    delete window.webkitRTCPeerConnection;
  } catch {
    return false;
  }
  if (window.RTCPeerConnection || window.webkitRTCPeerConnection) return false;
  try {
    document.createElement("iframe").srcdoc = "x";
    return false;
  } catch {
    return Boolean(window.trustedTypes);
  }
}
const SAFE = safe();
if (SAFE) window.trustedTypes.createPolicy("default", { createHTML: (text) => text });
let inner = null;
function toUi(message) { window.parent.postMessage(message, UI); }
function withPolicy(html) {
  // Always first: a place that the HTML names can be inside a comment.
  const first = '<!doctype html><meta http-equiv="Content-Security-Policy" content="' +
    CSP.replace(/"/g, "&quot;") + '"><script>' + GUARD + "</scr" + "ipt>";
  return first + (/srcdoc/i.test(html) ? "<p>A view cannot have frames.</p>" : html);
}
window.addEventListener("message", (event) => {
  const data = event.data;
  if (!data || data.jsonrpc !== "2.0") return;
  if (event.source === window.parent) {
    if (event.origin !== UI || !SAFE) return;
    if (data.method === "ui/notifications/sandbox-resource-ready") {
      if (inner) inner.remove();
      inner = document.createElement("iframe");
      // Only allow-scripts: the view has an opaque origin.
      inner.setAttribute("sandbox", "allow-scripts");
      inner.setAttribute("referrerpolicy", "no-referrer");
      inner.srcdoc = withPolicy(String(data.params && data.params.html || ""));
      document.body.appendChild(inner);
      return;
    }
    if (inner && inner.contentWindow) inner.contentWindow.postMessage(data, "*");
    return;
  }
  if (inner && event.source === inner.contentWindow) {
    // These names belong to this page. A view that sends one would load again.
    if (String(data.method).startsWith("ui/notifications/sandbox-")) return;
    toUi(data);
  }
});
const state = SAFE ? "sandbox-proxy-ready" : "sandbox-unsafe";
toUi({ jsonrpc: "2.0", method: "ui/notifications/" + state, params: {} });
</script></body></html>
"""


# The body of a request to a ui or api port.
MAX_PORT_BODY = 8 * 1024 * 1024
# The time for the whole request body of a ui or api port. Without it, a body
# of 1 byte each 29 s holds a place in the gate for hours.
BODY_SECONDS = 60.0
# The headers of each answer of a ui or api port.
# ``no-store``: a browser keeps the cache of an origin after the delete of
# its agent, and a later agent can get the same origin (``_free_port``).
# The policy of each ui and api answer (TASK-210.6, design-machine
# sections 8 and 9). The machine has no network: one click on a ui link must
# not give it the network of the browser of the operator. A page loads and
# sends only to its own origin. The answer has this policy only: a policy
# header of the machine could add a report address, and a browser sends a
# report with no check of ``connect-src``. A machine can narrow the policy
# with a ``<meta>`` tag, where a browser ignores ``report-uri``.
PORT_POLICY: Final = (
    "default-src 'self' data: blob:; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' data: blob:; "
    "style-src 'self' 'unsafe-inline'; connect-src 'self'; form-action 'self'; "
    "frame-src 'self'; base-uri 'self'; worker-src 'self' blob:"
)
PORT_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
}

# The check of a request: a refusal text, or ``None``.
type Admit = Callable[[web.Request], str | None]
# The socket and the port row of a ui or api port, or ``None``.
type PortOf = Callable[[str, str], Awaitable[tuple[str, Port] | None]]


async def _no_port(_agent_id: str, _name: str) -> tuple[str, Port] | None:
    return None


class OriginError(Exception):
    """No sandbox origin: the range is full, or the listener did not start."""


@dataclass(frozen=True, slots=True)
class Token:
    agent_id: str
    ui_origin: str
    expires: int


class Tokens:
    """The tokens of the proxy page: ``<expiry>.<agent>.<origin>.<mac>``,
    each part in URL-safe base64 without padding."""

    def __init__(self, key: bytes | None = None) -> None:
        self._key = key or secrets.token_bytes(32)

    def make(self, agent_id: str, ui_origin: str, now: float | None = None) -> str:
        expires = int((time.time() if now is None else now) + TOKEN_SECONDS)
        parts = [str(expires), _b64(agent_id), _b64(ui_origin)]
        body = ".".join(parts)
        return f"{body}.{self._mac(body)}"

    def check(self, token: str, now: float | None = None) -> Token | None:
        parts = token.split(".")
        if len(parts) != 4:  # noqa: PLR2004
            return None
        body = ".".join(parts[:3])
        if not hmac.compare_digest(parts[3], self._mac(body)):
            return None
        try:
            expires = int(parts[0])
            agent_id = _unb64(parts[1])
            ui_origin = _unb64(parts[2])
        except ValueError:
            return None
        if expires < (time.time() if now is None else now):
            return None
        if not _ORIGIN.fullmatch(ui_origin):
            return None
        return Token(agent_id, ui_origin, expires)

    def _mac(self, body: str) -> str:
        digest = hmac.new(self._key, body.encode(), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def _unb64(text: str) -> str:
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4)).decode()
    except (ValueError, UnicodeDecodeError) as err:
        raise ValueError(str(err)) from err


def valid_ui_origin(origin: str) -> bool:
    return bool(_ORIGIN.fullmatch(origin))


def proxy_page(ui_origin: str) -> str:
    return (
        PROXY_PAGE.replace("__UI_ORIGIN__", json.dumps(ui_origin))
        .replace("__VIEW_CSP__", json.dumps(VIEW_CSP))
        .replace("__GUARD__", json.dumps(GUARD))
    )


def _headers(ui_origin: str) -> dict[str, str]:
    return {
        "Content-Type": "text/html; charset=utf-8",
        "Content-Security-Policy": f"{VIEW_CSP}; frame-ancestors {ui_origin}",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
        "Cross-Origin-Resource-Policy": "same-origin",
        "X-DNS-Prefetch-Control": "off",
    }


_NOT_FOUND = {
    "Content-Type": "text/plain; charset=utf-8",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


class SandboxOrigins:
    """The listeners of the sandbox origins, one for each machine agent."""

    def __init__(  # noqa: PLR0913 - the checks and the parts
        self,
        db: Database,
        config: MachineConfig,
        tokens: Tokens | None = None,
        *,
        admit: Admit | None = None,
        session: SessionCheck,
        port_of: PortOf = _no_port,
    ) -> None:
        self._db = db
        self._config = config
        self.tokens = tokens or Tokens()
        self.gate = port_proxy.Gate()
        # No check given: refuse each request, so that a listener never
        # serves without the checks.
        self.admit: Admit = admit or (lambda _r: "the checks are not ready")
        self.session = session
        self.port_of = port_of
        self._runners: dict[str, web.AppRunner] = {}
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        """Open the listener of each agent that has a port."""
        rows = await self._db.run(
            lambda c: c.execute("SELECT agent_id, port FROM machine_origins").fetchall()
        )
        for row in rows:
            try:
                await self._listen(str(row["agent_id"]), int(row["port"]))
            except OriginError:
                _LOG.exception("no sandbox origin for agent %s", row["agent_id"])

    async def stop(self) -> None:
        for runner in self._runners.values():
            await runner.cleanup()
        self._runners.clear()

    async def port(self, agent_id: str) -> int:
        """The port of the sandbox origin of the agent. The first call
        takes a free port of the range and opens its listener."""
        async with self._lock:
            port: int = await self._db.run(
                lambda c: _allocate(c, agent_id, self._config)
            )
            if agent_id not in self._runners:
                await self._listen(agent_id, port)
            return port

    async def close(self, agent_id: str) -> None:
        """Close the listener of a deleted agent."""
        runner = self._runners.pop(agent_id, None)
        if runner is not None:
            await runner.cleanup()

    def ports(self) -> dict[str, int]:
        """The open listeners: port by agent ID (for tests)."""
        out: dict[str, int] = {}
        for agent_id, runner in self._runners.items():
            for site in runner.sites:
                server = getattr(site, "_server", None)
                for sock in getattr(server, "sockets", None) or ():
                    out[agent_id] = int(sock.getsockname()[1])
        return out

    async def _listen(self, agent_id: str, port: int) -> None:
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self._handler(agent_id))
        # A closed tab ends its request at once. A quiet stream would else keep its
        # place in the gate until ``READ_SECONDS`` (TASK-292.31).
        runner = web.AppRunner(app, access_log=None, handler_cancellation=True)
        await runner.setup()
        site = web.TCPSite(runner, self._config.origin_host, port)
        try:
            await site.start()
        except OSError as err:
            await runner.cleanup()
            msg = f"the sandbox origin port {port} did not open: {err}"
            raise OriginError(msg) from err
        self._runners[agent_id] = runner

    def _handler(
        self, agent_id: str
    ) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
        async def handle(request: web.Request) -> web.StreamResponse:
            refusal = self.admit(request)
            if refusal is not None:
                return web.Response(status=403, text=refusal, headers=_NOT_FOUND)
            try:
                with self.session(request):
                    return await serve(request)
            except LoginRequiredError:
                return web.Response(
                    status=401, text="sign in to hagent first", headers=_NOT_FOUND
                )

        async def serve(request: web.Request) -> web.StreamResponse:
            if request.path != PROXY_PATH:
                return await self._port(request, agent_id)
            if request.method != "GET":
                return web.Response(status=404, text="not found", headers=_NOT_FOUND)
            token = self.tokens.check(request.query.get("t", ""))
            if token is None or token.agent_id != agent_id:
                return web.Response(status=403, text="forbidden", headers=_NOT_FOUND)
            return web.Response(
                text=proxy_page(token.ui_origin), headers=_headers(token.ui_origin)
            )

        return handle

    async def _port(  # noqa: PLR0911 - one answer for each check
        self, request: web.Request, agent_id: str
    ) -> web.StreamResponse:
        """Forward a request of ``/<name>/...`` to the ui or api port
        ``<name>`` of the agent."""
        name = request.path.removeprefix("/").partition("/")[0]
        found = await self.port_of(agent_id, name) if NAME.fullmatch(name) else None
        if found is None:
            return web.Response(status=404, text="not found", headers=_NOT_FOUND)
        sock, port = found
        refusal = _port_refusal(request)
        if refusal is not None:
            return web.Response(status=403, text=refusal, headers=_NOT_FOUND)
        raw = request.rel_url.raw_path.removeprefix("/").partition("/")[2]
        query = request.rel_url.raw_query_string
        path = "/" + raw
        # The gate counts the request from the start: a slow body holds a
        # socket and its bytes too.
        try:
            with self.gate.hold((agent_id, name)):
                try:
                    body = await port_proxy.read_body(
                        request,
                        MAX_PORT_BODY,
                        deadline=asyncio.get_running_loop().time() + BODY_SECONDS,
                    )
                except port_proxy.BodyTooLargeError:
                    return web.Response(
                        status=413, text="too large", headers=_NOT_FOUND
                    )
                except port_proxy.BodyUnpackError:
                    return _closed(400, "the request body does not unpack")
                except port_proxy.BodyTimeoutError:
                    return _closed(408, "the request body stopped")
                return await port_proxy.forward(
                    request,
                    sock,
                    port.port,
                    f"{path}?{query}" if query else path,
                    body,
                    # No policy, no report address and no header that starts a
                    # load or a navigation that the policy does not control.
                    rule=port_proxy.PAGE,
                    extra={**PORT_HEADERS, "Content-Security-Policy": PORT_POLICY},
                    # A script of the page can open each address too.
                    location=lambda value: value,
                )
        except port_proxy.PortBusyError:
            return web.Response(
                status=429,
                text="too many open calls",
                headers={**_NOT_FOUND, "Retry-After": "1"},
            )
        except port_proxy.PortDownError:
            return web.Response(
                status=502, text="the port does not answer", headers=_NOT_FOUND
            )


def _closed(status: int, text: str) -> web.Response:
    """An answer that closes the connection: the rest of the body would
    follow."""
    response = web.Response(status=status, text=text, headers=_NOT_FOUND)
    response.force_close()
    return response


# The methods that a page of another origin can send with no effect: a
# browser sends a form POST of a foreign page with no check.
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _port_refusal(request: web.Request) -> str | None:
    """The checks of a request to a ui or api port, after the admission.

    - A service worker would stay on the origin after the delete of the
      agent, and control the pages of the next agent there.
    - A request that can change something must come from a page of this
      origin. A request with no ``Origin`` passes: a browser sends one with
      each such request of a page. The port must still check ``Origin``
      itself (design-machine section 8)."""
    if request.headers.get("Service-Worker", "").strip().lower() == "script":
        return "a service worker is not allowed"
    # A TLS proxy in front of the sandbox ports makes the origin "https".
    host = request.host.lower()
    own = {f"http://{host}", f"https://{host}"}
    if request.method not in SAFE_METHODS and not from_origins(request, own):
        return "the request comes from another origin"
    return None


def admission(clients: Clients, networks: Sequence[Network], hosts: UiHosts) -> Admit:
    """The checks of each request to a sandbox origin: the address check of
    the Ingress guard, and the host name of a UI host."""
    names = {host_name(h) for h in hosts.hosts}

    def admit(request: web.Request) -> str | None:
        if not address_allowed(clients.address(request), networks):
            return "the address is not allowed"
        name = host_name(request.headers.get("Host", ""))
        if name not in names and name not in LOOPBACK_NAMES:
            return "the host is not a host of the UI"
        return None

    return admit


def _allocate(conn: sqlite3.Connection, agent_id: str, config: MachineConfig) -> int:
    row = conn.execute(
        "SELECT port FROM machine_origins WHERE agent_id = ?", (agent_id,)
    ).fetchone()
    if row is not None:
        return int(row["port"])
    port = _free_port(conn, config)
    with conn:
        conn.execute(
            "INSERT INTO machine_origins (agent_id, port, created_at)"
            " VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))",
            (agent_id, port),
        )
    return port


def _free_port(conn: sqlite3.Connection, config: MachineConfig) -> int:
    """A free port of the range. A browser keeps the data of an origin after
    the delete of its agent: the HTTP cache, ``localStorage`` and service
    workers. So a port that no agent had comes first. Then comes the port that
    the app freed longest ago (``machine_origin_freed``)."""
    used = {int(r["port"]) for r in conn.execute("SELECT port FROM machine_origins")}
    freed = {
        int(r["port"]): str(r["freed_at"])
        for r in conn.execute("SELECT port, freed_at FROM machine_origin_freed")
    }
    free = [
        port
        for port in range(config.origin_port_first, config.origin_port_last + 1)
        if port not in used
    ]
    if not free:
        msg = "each port of the sandbox origin range is in use"
        raise OriginError(msg)
    return min(free, key=lambda port: (port in freed, freed.get(port, ""), port))
