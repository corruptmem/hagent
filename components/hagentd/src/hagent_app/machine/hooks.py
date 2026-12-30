"""Webhook ports of machine agents (design-machine section 8, TASK-210.6).

An outside service calls ``/hooks/<agent>/<name>/...`` on the main HTTP port
of the app. The app forwards the call to the ``webhook`` port ``<name>`` of
the agent, with these rules:

- The port is off until the operator turns it on. The opt-in row keeps the
  port, the methods and the path prefix that the operator saw. A changed
  declaration waits for a new decision. A port that is off, refused or
  unknown answers 404, so a caller learns nothing about it.
- The operator can give a port a secret (``hook_secrets.py``, TASK-293.17). A call
  without it answers 404 as an unknown port does, before each other check and before
  the rate count. The record has the code ``bad_secret``. A port gets at most 60 such
  records in 60 s, so a caller cannot fill the table.
- The app forwards only the declared methods (else 405) and only paths
  under the declared prefix (else 404). The check uses the decoded path. A
  path with ``.`` or ``..`` segments, an empty segment or an encoded ``/``
  or ``\\`` answers 404.
- The body has at most 1 MiB (413). A port takes at most 60 calls in 60 s
  (429), and has at most 16 open calls (429). A call ends after 60 s.
- The body can take long. So the app reads the agent, the port and the decision
  again after it: a port that is off then, or that has a new secret, gets no call.
- Each call that passes the opt-in and the rate is a record
  (``machine_port_calls``).
- Each answer gets ``Content-Security-Policy: sandbox`` and
  ``X-Content-Type-Options: nosniff``. So a browser runs no script of the
  answer, also when the operator opens the link. The answer loses its
  cookies (``port_proxy.py``): the route is on the origin of the UI. Only
  a short list of answer headers passes (``port_proxy.WEBHOOK``), and
  ``Location`` only as a path of the same origin.
- The app does not start a stopped machine for a webhook call: the call
  answers 502.

The Ingress guard of the app applies (``ingress.allowed_addresses``): the
route is not exempt. So a webhook is reachable from the LAN only when the
operator allows the address, and only after the opt-in. The route needs no
login session, and the forward drops the cookies of a browser.
"""

from __future__ import annotations

import asyncio
import collections
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

from aiohttp import web

from hagent_app.harness.kinds import MACHINE
from hagent_app.machine import hook_secrets, port_proxy
from hagent_app.machine import ports as port_rows
from hagent_app.machine.a2a import record_call
from hagent_app.machine.hook_secrets import HookSecret

if TYPE_CHECKING:
    from hagent_app.agents.service import AgentReader
    from hagent_app.storage import Database

PREFIX: Final = "/hooks"
# The routes, as the router names them. They need no login (TASK-267.1): the
# caller is a program, and each port has its opt-in.
ROUTES: Final = (PREFIX + "/{agent}/{name}", PREFIX + "/{agent}/{name}/{tail}")
MAX_BODY: Final = 1024 * 1024
MAX_CALLS: Final = 60
WINDOW_SECONDS: Final = 60.0
# The time of the whole call, from the connect to the last byte of the answer.
CALL_SECONDS: Final = 60.0
HEADERS: Final = {
    "Content-Security-Policy": "sandbox",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


@dataclass(frozen=True, slots=True)
class HookParts:
    db: Database
    reader: AgentReader
    socket_of: Callable[[str, str], str]
    # The ports of the sandbox origins: a page there must not call a webhook.
    origin_ports: range = range(0)


def _text(status: int, text: str) -> web.Response:
    return web.Response(
        status=status,
        text=text,
        headers={**HEADERS, "Content-Type": "text/plain; charset=utf-8"},
    )


def under(path: str, prefix: str) -> bool:
    """True when ``path`` is ``prefix`` or under it, by whole segments."""
    base = prefix.rstrip("/")
    return not base or path == base or path.startswith(base + "/")


def clean_tail(raw_tail: str, tail: str) -> bool:
    """True for a request path that the prefix check can trust."""
    lowered = raw_tail.lower()
    if "%2f" in lowered or "%5c" in lowered or "\\" in tail:
        return False
    if not tail:
        return True
    parts = tail.split("/")
    if parts[-1] == "":
        parts = parts[:-1]
    return all(p and p not in {".", ".."} for p in parts)


def _from_sandbox(request: web.Request, ports: range) -> bool:
    """The request comes from a page of a sandbox origin: its ``Origin`` has a
    port of the range. A page of a ``ui`` port of one agent could else call
    the webhooks of each agent from the browser of the operator."""
    origin = request.headers.get("Origin")
    if origin is None:
        return False
    try:
        port = urlsplit(origin).port
    except ValueError:
        return False
    return port is not None and port in ports


@dataclass(frozen=True, slots=True)
class _Open:
    """An active port, as the operator and the agent left it."""

    port: port_rows.Port
    secret: HookSecret | None
    # The agent is on.
    enabled: bool


async def _open_port(parts: HookParts, agent_id: str, name: str) -> _Open | None:
    """The port, or ``None`` when a caller must learn nothing about it."""
    agent = await parts.reader.get(agent_id)
    if agent is None or not MACHINE.owns(agent.definition):
        return None
    port, opt_in = await parts.db.run(
        lambda c: (
            port_rows.named(c, agent_id, name),
            port_rows.opt_ins(c, agent_id).get(name),
        )
    )
    if (
        port is None
        or port.mode != "webhook"
        or port_rows.state_of(port, opt_in) != port_rows.ACTIVE
    ):
        return None
    return _Open(port, None if opt_in is None else opt_in.secret, agent.enabled)


class _Call:
    """One call of an active port. The time of the call covers the read of the body and
    the forward."""

    def __init__(
        self,
        request: web.Request,
        parts: HookParts,
        opened: _Open,
        path: str,
        start: float,
    ) -> None:
        self.request = request
        self.parts = parts
        self.opened = opened
        self.port = opened.port
        self.path = path
        self.key = (request.match_info["agent"], opened.port.name)
        self.deadline = start + CALL_SECONDS
        self._body: bytes | None = None

    async def read(self) -> bytes:
        """The body. The check of a signature and the forward read it one time."""
        if self._body is None:
            self._body = await port_proxy.read_body(
                self.request, MAX_BODY, deadline=self.deadline
            )
        return self._body

    async def record(self, status: int, code: str | None) -> None:
        await self.parts.db.run(
            lambda c: record_call(
                c,
                agent_id=self.key[0],
                kind="webhook",
                port=self.port.name,
                method=self.request.method,
                path=self.path,
                status=status,
                code=code,
            )
        )


def _hidden(secret: HookSecret | None) -> str | None:
    """The header that holds the secret itself: the machine does not get it."""
    if secret is None or secret.way != hook_secrets.HEADER:
        return None
    return secret.header


class Hooks:
    """The webhook route of the main HTTP port."""

    def __init__(self, parts: Callable[[], HookParts | None]) -> None:
        self._parts = parts
        # The times of the recent calls of each port, by (agent, name).
        self._calls: dict[tuple[str, str], collections.deque[float]] = {}
        # The times of the recent records of calls with no right secret.
        self._refused: dict[tuple[str, str], collections.deque[float]] = {}
        self.gate = port_proxy.Gate()
        # The calls whose signature the app checks. A caller with no secret can hold
        # these places, but not the ones of the forwards.
        self.checks = port_proxy.Gate()

    def routes(self) -> list[web.RouteDef]:
        return [
            web.route("*", PREFIX + "/{agent}/{name}", self._handle),
            web.route("*", PREFIX + "/{agent}/{name}/{tail:.*}", self._handle),
        ]

    @staticmethod
    def _rate(
        times: dict[tuple[str, str], collections.deque[float]], key: tuple[str, str]
    ) -> bool:
        """Count one call. False when the port had its 60 calls."""
        now = time.monotonic()
        calls = times.setdefault(key, collections.deque())
        while calls and calls[0] <= now - WINDOW_SECONDS:
            calls.popleft()
        if len(calls) >= MAX_CALLS:
            return False
        calls.append(now)
        return True

    async def _handle(  # noqa: PLR0911 - one answer for each check
        self, request: web.Request
    ) -> web.StreamResponse:
        parts = self._parts()
        if parts is None:
            return _text(503, "the machine harness does not run")
        agent_id = request.match_info["agent"]
        name = request.match_info["name"]
        tail = request.match_info.get("tail", "")
        raw = request.rel_url.raw_path
        raw_tail = raw.split("/", 4)[4] if raw.count("/") >= 4 else ""  # noqa: PLR2004
        if not port_rows.NAME.fullmatch(name) or not clean_tail(raw_tail, tail):
            return _text(404, "not found")
        opened = await _open_port(parts, agent_id, name)
        if opened is None:
            return _text(404, "not found")
        port, secret = opened.port, opened.secret
        path = "/" + tail
        call = _Call(request, parts, opened, path, asyncio.get_running_loop().time())
        if secret is not None and not await self._has_secret(call, secret):
            return _text(404, "not found")
        if not under(path, port.path):
            return _text(404, "not found")
        if request.method not in port.methods:
            response = _text(405, "method not allowed")
            response.headers["Allow"] = ", ".join(port.methods)
            return response
        if _from_sandbox(request, parts.origin_ports):
            return _text(403, "a page of a sandbox origin cannot call a webhook")
        # A webhook is for programs. A navigation of a browser (a link, a
        # new window) carries no Origin, so a page could call a GET webhook.
        if request.headers.get("Sec-Fetch-Mode", "").strip().lower() == "navigate":
            return _text(403, "a browser navigation cannot call a webhook")
        if not self._rate(self._calls, (agent_id, name)):
            response = _text(429, "too many calls")
            response.headers["Retry-After"] = str(int(WINDOW_SECONDS))
            return response
        try:
            with self.gate.hold((agent_id, name)):
                return await self._forward(call, "/" + raw_tail)
        except port_proxy.PortBusyError:
            response = _text(429, "too many open calls")
            response.headers["Retry-After"] = "1"
            return response

    async def _has_secret(self, call: _Call, secret: HookSecret) -> bool:
        """The call shows the secret. Else make a record."""
        value = hook_secrets.sent(secret, call.request.headers)
        code = "bad_secret"
        if value is not None and secret.way == hook_secrets.HEADER:
            if hook_secrets.right_value(secret, value):
                return True
        elif value is not None and hook_secrets.may_sign(value):
            try:
                with self.checks.hold(call.key):
                    body = await call.read()
                if hook_secrets.right_signature(secret, value, body):
                    return True
            except port_proxy.BodyTooLargeError:
                code = "too_large"
            except port_proxy.BodyUnpackError:
                code = "bad_body"
            except port_proxy.BodyTimeoutError:
                code = "timeout"
            except port_proxy.PortBusyError:
                code = "busy"
        if self._rate(self._refused, call.key):
            await call.record(404, code)
        return False

    @staticmethod
    async def _closed(call: _Call) -> web.Response | None:
        """The refusal of a call whose port changed during the body."""
        now = await _open_port(call.parts, *call.key)
        if now is None or now.port != call.port:
            await call.record(404, "port_closed")
            return _text(404, "not found")
        if now.secret != call.opened.secret:
            await call.record(404, "bad_secret")
            return _text(404, "not found")
        if not now.enabled:
            await call.record(503, "agent_off")
            return _text(503, "the agent is off")
        return None

    async def _body(self, call: _Call) -> bytes | web.Response:
        """The body for the machine, or the refusal."""
        record = call.record
        try:
            body = await call.read()
        except port_proxy.BodyTooLargeError:
            await record(413, "too_large")
            return _text(413, "the body is larger than 1 MiB")
        except port_proxy.BodyUnpackError:
            await record(400, "bad_body")
            wrong = _text(400, "the request body does not unpack")
            wrong.force_close()
            return wrong
        except port_proxy.BodyTimeoutError:
            await record(408, "timeout")
            stopped = _text(408, "the request body stopped")
            stopped.force_close()
            return stopped
        refused = await self._closed(call)
        return body if refused is None else refused

    async def _forward(self, call: _Call, raw_path: str) -> web.StreamResponse:
        request, record = call.request, call.record
        if not call.opened.enabled:
            await record(503, "agent_off")
            return _text(503, "the agent is off")
        body = await self._body(call)
        if isinstance(body, web.Response):
            return body
        query = request.rel_url.raw_query_string
        try:
            response = await port_proxy.forward(
                request,
                call.parts.socket_of(call.key[0], call.port.key),
                call.port.port,
                f"{raw_path}?{query}" if query else raw_path,
                body,
                rule=port_proxy.WEBHOOK,
                drop=_hidden(call.opened.secret),
                extra=HEADERS,
                location=lambda v: v if port_proxy.same_origin_path(v) else None,
                total=max(call.deadline - asyncio.get_running_loop().time(), 0.001),
            )
        except port_proxy.PortDownError:
            await record(502, "port_down")
            return _text(502, "the port does not answer")
        await record(response.status, None)
        return response
