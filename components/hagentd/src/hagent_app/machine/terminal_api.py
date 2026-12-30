"""The terminal of the operator in a machine (TASK-258).

``GET /api/agents/<id>/machine/terminal?cols=<n>&rows=<n>`` opens a
WebSocket. The app opens one login shell as root in the running machine of
the agent (``IncusClient.terminal``) and copies the bytes in both
directions:

- A binary message of the browser is input of the terminal. A text message
  of the browser is a JSON object: ``{"type": "resize", "cols": <n>,
  "rows": <n>}``.
- A binary message of the app is output of the terminal. A text message of
  the app is a JSON object: ``{"type": "exit"}`` when the shell ends, or
  ``{"type": "error", "code": <code>, "message": <text>}``. The app closes
  the WebSocket after each of them.

Only the management API has this route: the channel of the agent has none.
The WebSocket must come from a page of the UI: the route refuses a request
without an ``Origin`` header, or with an ``Origin`` that is not the host
of the request (cross-site WebSocket hijacking). The route checks this
itself, also where the Origin guard skips a request. The audit log
records each terminal. No log of the app keeps a byte of the terminal.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from aiohttp import ClientError, WSMsgType, web

from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError
from hagent_app.machine.allowlist import TERMINAL_COMMAND
from hagent_app.machine.browse import BrowseError
from hagent_app.machine.incus import (
    TERMINAL_COLUMNS,
    TERMINAL_ROWS,
    IncusError,
    Terminal,
)
from hagent_app.machine.lifecycle import MachineError
from hagent_app.tools.audit import MACHINE_ORIGIN, AuditCall

if TYPE_CHECKING:
    from hagent_app.agents import Agent, AgentReader
    from hagent_app.machine.incus import IncusClient
    from hagent_app.machine.lifecycle import Machine
    from hagent_app.tools.audit import AuditLog, Status

_LOG = logging.getLogger(__name__)

BASE = "/api/agents/{agent_id:[A-Za-z0-9_-]{1,64}}/machine"
# The largest message of the browser: a paste of text.
MAX_INPUT = 64 * 1024
# The time to open the shell.
OPEN_SECONDS = 15.0
# The time that one input can wait for the machine. A program that reads no input
# fills the buffers, and the terminal would hold its slot.
INPUT_SECONDS = 10.0
DEFAULT_COLUMNS = 80
DEFAULT_ROWS = 24


@dataclass(frozen=True, slots=True)
class TerminalLimits:
    """The number of terminals that can be open at the same time."""

    agent_terminals: int = 2
    all_terminals: int = 8


@dataclass(frozen=True, slots=True)
class TerminalParts:
    """``running`` gives the machine of an agent, or raises the
    ``BrowseError`` of a machine that does not run."""

    reader: AgentReader
    incus: IncusClient
    running: Callable[[str], Awaitable[Machine]]
    audit: AuditLog | None


class _RefusedError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class TerminalApi:
    """The route. ``parts`` gives the running parts of the machine harness,
    or ``None`` while it does not run."""

    def __init__(
        self,
        parts: Callable[[], TerminalParts | None],
        limits: TerminalLimits | None = None,
    ) -> None:
        self._parts = parts
        self._limits = limits or TerminalLimits()
        self._open: Counter[str] = Counter()

    def routes(self) -> list[web.RouteDef]:
        return [web.get(f"{BASE}/terminal", self._terminal)]

    def places(self) -> int:
        """The number of the terminals that are open now."""
        return self._open.total()

    @contextlib.contextmanager
    def _slot(self, agent_id: str) -> Iterator[None]:
        if (
            self._open[agent_id] >= self._limits.agent_terminals
            or self._open.total() >= self._limits.all_terminals
        ):
            raise _RefusedError("busy", "too many terminals are open; close one")
        self._open[agent_id] += 1
        try:
            yield
        finally:
            self._open[agent_id] -= 1
            if not self._open[agent_id]:
                del self._open[agent_id]

    async def _terminal(self, request: web.Request) -> web.StreamResponse:
        # A browser always sends Origin with a WebSocket. A page of another
        # site sends its own origin, and the Origin guard refuses it.
        origin = request.headers.get("Origin")
        if origin is None:
            raise ApiError(403, "origin_required", "a terminal needs an Origin header")
        # The terminal gives root, so it checks the origin itself too.
        parts = urlsplit(origin)
        if parts.scheme not in {"http", "https"} or (
            parts.netloc.lower() != request.headers.get("Host", "").lower()
        ):
            raise ApiError(
                403, "foreign_origin", "the request comes from another origin"
            )
        columns = _size(request, "cols", DEFAULT_COLUMNS, TERMINAL_COLUMNS)
        rows = _size(request, "rows", DEFAULT_ROWS, TERMINAL_ROWS)
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=MAX_INPUT)
        await ws.prepare(request)
        try:
            await self._serve(request, ws, columns, rows)
        except _RefusedError as err:
            with contextlib.suppress(ConnectionError, RuntimeError):
                await ws.send_json(
                    {"type": "error", "code": err.code, "message": err.message}
                )
        finally:
            await ws.close()
        return ws

    async def _serve(
        self, request: web.Request, ws: web.WebSocketResponse, columns: int, rows: int
    ) -> None:
        parts = self._parts()
        if parts is None:
            raise _RefusedError(
                "harness_unavailable", "the machine harness does not run"
            )
        agent = await parts.reader.get(request.match_info["agent_id"])
        if agent is None or not MACHINE.owns(agent.definition):
            raise _RefusedError("agent_not_found", "no machine agent with this ID")
        with self._slot(agent.id):
            try:
                row = await _begin(parts.audit, agent)
            except Exception as err:
                _LOG.exception("cannot record a terminal of %s", agent.id)
                raise _RefusedError(
                    "audit_failed", "the app could not record the terminal"
                ) from err
            status: Status = "error"
            error: str | None = "the terminal did not open"
            try:
                async with _opened(parts, agent.id, columns, rows) as terminal:
                    error = None
                    try:
                        ended = await _pump(ws, terminal)
                    except TimeoutError as err:
                        error = "the machine did not read the input in time"
                        raise _RefusedError("timeout", error) from err
                    status = "ok"
                if ended:
                    with contextlib.suppress(ConnectionError, RuntimeError):
                        await ws.send_json({"type": "exit"})
            finally:
                if parts.audit is not None and row is not None:
                    await parts.audit.finish(row, status, error=error)


@contextlib.asynccontextmanager
async def _opened(
    parts: TerminalParts, agent_id: str, columns: int, rows: int
) -> AsyncIterator[Terminal]:
    """The terminal of the running machine of the agent. Each fault of the
    open is a ``_RefusedError`` with no text of the machine."""
    async with contextlib.AsyncExitStack() as stack:
        try:
            async with asyncio.timeout(OPEN_SECONDS):
                machine = await parts.running(agent_id)
                terminal = await stack.enter_async_context(
                    parts.incus.terminal(machine.name, machine.paths, columns, rows)
                )
        except BrowseError as err:
            raise _RefusedError(err.code, err.message) from err
        except TimeoutError as err:
            raise _RefusedError(
                "timeout", "the machine did not answer in time"
            ) from err
        except (IncusError, MachineError, ClientError, OSError) as err:
            _LOG.warning("cannot open a terminal in the machine of %s", agent_id)
            raise _RefusedError(
                "open_failed", "the app could not open a terminal in the machine"
            ) from err
        yield terminal


async def _pump(ws: web.WebSocketResponse, terminal: Terminal) -> bool:
    """Copy the bytes until one side ends. Return true when the shell ended. Raise
    ``TimeoutError`` when an input waited too long for the machine."""
    to_machine = asyncio.create_task(_from_browser(ws, terminal))
    to_browser = asyncio.create_task(_from_machine(ws, terminal))
    try:
        done, _ = await asyncio.wait(
            {to_machine, to_browser}, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        for task in (to_machine, to_browser):
            task.cancel()
        await asyncio.gather(to_machine, to_browser, return_exceptions=True)
    if to_machine in done and isinstance(to_machine.exception(), TimeoutError):
        raise TimeoutError
    return to_browser in done


async def _from_browser(ws: web.WebSocketResponse, terminal: Terminal) -> None:
    async for message in ws:
        if message.type is WSMsgType.BINARY:
            async with asyncio.timeout(INPUT_SECONDS):
                await terminal.data.send_bytes(message.data)
        elif message.type is WSMsgType.TEXT:
            size = _resize(message.data)
            if size is not None:
                with contextlib.suppress(ValueError):
                    async with asyncio.timeout(INPUT_SECONDS):
                        await terminal.resize(*size)
        else:
            return


async def _from_machine(ws: web.WebSocketResponse, terminal: Terminal) -> None:
    """Incus ends the stream of a shell that ended with a close."""
    with contextlib.suppress(ClientError, OSError):
        while (message := await terminal.data.receive()).type is WSMsgType.BINARY:
            await ws.send_bytes(message.data)


def _resize(text: str) -> tuple[int, int] | None:
    """The size of a resize message, or ``None`` for each other text."""
    try:
        body = json.loads(text)
    except ValueError:
        return None
    if not isinstance(body, dict) or body.get("type") != "resize":
        return None
    columns, rows = body.get("cols"), body.get("rows")
    if type(columns) is not int or type(rows) is not int:
        return None
    return columns, rows


async def _begin(audit: AuditLog | None, agent: Agent) -> int | None:
    if audit is None:
        return None
    call = AuditCall(
        agent.id,
        agent.version,
        None,
        "terminal",
        "terminal",
        {"command": list(TERMINAL_COMMAND)},
        MACHINE_ORIGIN,
    )
    return await audit.begin(call)


def _size(request: web.Request, name: str, default: int, allowed: range) -> int:
    text = request.query.get(name)
    if text is None:
        return default
    if not (text.isascii() and text.isdigit()) or int(text) not in allowed:
        msg = f"{name} must be from {allowed.start} to {allowed.stop - 1}"
        raise ApiError(400, "invalid_query", msg)
    return int(text)
