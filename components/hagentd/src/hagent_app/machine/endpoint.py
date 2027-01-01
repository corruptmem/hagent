"""The agent endpoints of a machine: the app connects in (design-machine
section 7).

An agent endpoint is a port of a reserved mode (``mcp``). The outer shell
forwards it to a UNIX socket in the host directory of the machine
(``ports.py``). This module sends the MCP requests of MCP Apps views to
the ``mcp`` port. The chat and the invocations go through the inbox
(TASK-210.16), not through an endpoint.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import aiohttp

from hagent_app.machine import ports as port_rows
from hagent_app.machine.bodies import Bodies, BodyError, Hold, Total
from hagent_app.machine.sse import read_sse, stream_lines

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

MCP_SECONDS = 60.0
MAX_MCP_BYTES = 8 * 1024 * 1024
# The open MCP requests of one agent. The page of a view comes from the agent,
# so it can send many.
MAX_MCP_CALLS = 8
MCP_PROTOCOL = "2025-06-18"

type SocketOf = Callable[[str, str], str]


class EndpointBusyError(RuntimeError):
    """The agent endpoint does not answer (section 7.2: ``machine_busy``)."""


class EndpointError(RuntimeError):
    """The endpoint answered with an error."""


@dataclass(frozen=True, slots=True)
class Target:
    """One reachable endpoint: its socket and its HTTP path."""

    socket: str
    path: str


class Endpoints:
    """The agent endpoints of the machines of one install.

    ``socket_of(agent_id, mode)`` gives the host socket of a port. ``total``
    counts the memory of the answers with the requests of all agents.
    """

    def __init__(
        self,
        db: Database,
        socket_of: SocketOf,
        total: Total | None = None,
    ) -> None:
        self._db = db
        self._total = total or Total()
        self._socket_of = socket_of
        # The MCP session of each agent (``Mcp-Session-Id``).
        self._mcp_sessions: dict[str, str] = {}
        # The answers of the agents with an open request.
        self._answers: dict[str, _Answers] = {}

    async def declared(self, agent_id: str, mode: str) -> port_rows.Port | None:
        return await self._db.run(lambda c: port_rows.port_of(c, agent_id, mode))

    async def target(self, agent_id: str, mode: str) -> Target | None:
        """The endpoint of ``mode`` when it is declared and its socket
        exists, else ``None``."""
        port = await self.declared(agent_id, mode)
        if port is None:
            return None
        sock = self._socket_of(agent_id, mode)
        if not await asyncio.to_thread(os.path.exists, sock):
            return None
        return Target(sock, port.path)

    # -------------------------------------------------------------- MCP

    async def mcp(self, agent_id: str, method: str, params: Any) -> Any:
        """Send one MCP request of a view (``views.py``) to the ``mcp`` port.
        Return the JSON-RPC result. Raise ``EndpointBusyError`` or ``EndpointError``."""
        target = await self.target(agent_id, "mcp")
        if target is None:
            msg = "the agent has no mcp port"
            raise EndpointBusyError(msg)
        answers = self._answers.setdefault(
            agent_id, _Answers(Bodies(self._total.share(agent_id)))
        )
        if answers.calls >= MAX_MCP_CALLS:
            msg = f"more than {MAX_MCP_CALLS} requests to the mcp port are open"
            raise EndpointBusyError(msg)
        answers.calls += 1
        try:
            with answers.bodies.hold() as hold:
                return await self._mcp(agent_id, target, hold, method, params)
        finally:
            answers.calls -= 1
            if not answers.calls:
                self._answers.pop(agent_id, None)

    async def _mcp(
        self, agent_id: str, target: Target, hold: Hold, method: str, params: Any
    ) -> Any:
        for attempt in (1, 2):
            session = self._mcp_sessions.get(agent_id)
            if session is None:
                session = await self._mcp_init(agent_id, target, hold)
            try:
                return await self._mcp_call(target, hold, session, method, params)
            except _SessionGoneError:
                self._mcp_sessions.pop(agent_id, None)
                if attempt == 2:  # noqa: PLR2004
                    break
        msg = "the mcp port lost the session"
        raise EndpointError(msg)

    async def _mcp_init(self, agent_id: str, target: Target, hold: Hold) -> str:
        params = {
            "protocolVersion": MCP_PROTOCOL,
            "capabilities": {},
            "clientInfo": {"name": "hagent", "version": "1"},
        }
        result, session = await self._mcp_post(
            target, hold, None, "initialize", params, 1
        )
        del result
        await self._mcp_post(
            target, hold, session, "notifications/initialized", None, None
        )
        key = session or ""
        self._mcp_sessions[agent_id] = key
        return key

    async def _mcp_call(
        self, target: Target, hold: Hold, session: str, method: str, params: Any
    ) -> Any:
        result, _ = await self._mcp_post(
            target, hold, session or None, method, params, 2
        )
        return result

    async def _mcp_post(  # noqa: PLR0913, PLR0917 - one request and its answer
        self,
        target: Target,
        hold: Hold,
        session: str | None,
        method: str,
        params: Any,
        ident: int | None,
    ) -> tuple[Any, str | None]:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            body["params"] = params
        if ident is not None:
            body["id"] = ident
        headers = {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": MCP_PROTOCOL,
        }
        if session:
            headers["Mcp-Session-Id"] = session
        connector = aiohttp.UnixConnector(path=target.socket)
        timeout = aiohttp.ClientTimeout(total=MCP_SECONDS)
        try:
            async with (
                aiohttp.ClientSession(connector=connector, timeout=timeout) as http,
                http.post(
                    f"http://machine{target.path}", json=body, headers=headers
                ) as response,
            ):
                new_session = response.headers.get("Mcp-Session-Id") or session
                # A server that started again. Some versions of the SDK say 400.
                if response.status in {400, 404} and session:
                    raise _SessionGoneError
                if ident is None:
                    return None, new_session
                if response.status != 200:  # noqa: PLR2004
                    msg = f"the mcp port answered HTTP {response.status}"
                    raise EndpointError(msg)
                message = await _answer(response, ident, hold)
        except (
            aiohttp.ClientError,
            OSError,
            TimeoutError,
            ValueError,
            BodyError,
        ) as err:
            msg = f"the mcp port failed: {err}"
            raise EndpointError(msg) from err
        if not isinstance(message, dict):
            msg = "the mcp port sent no JSON-RPC object"
            raise EndpointError(msg)
        if "error" in message:
            error = message["error"]
            text = error.get("message") if isinstance(error, dict) else error
            msg = f"the mcp port refused the request: {text}"
            raise EndpointError(msg)
        return message.get("result"), new_session


class _SessionGoneError(Exception):
    """The MCP server lost the session (HTTP 404)."""


@dataclass(slots=True)
class _Answers:
    """The open MCP requests of one agent and the memory of their answers."""

    bodies: Bodies
    calls: int = 0


async def _answer(response: aiohttp.ClientResponse, ident: int, hold: Hold) -> Any:
    """The JSON-RPC message of an answer: JSON or SSE."""
    if response.headers.get("Content-Type", "").startswith("text/event-stream"):
        return await _sse_response(response.content, ident, hold)
    raw = bytearray()
    async for chunk in response.content.iter_any():
        raw += chunk
        if len(raw) > MAX_MCP_BYTES:
            msg = "the mcp answer is too large"
            raise EndpointError(msg)
        hold.resize(len(raw))
    return await hold.parse(raw, constants=True)


async def _sse_response(content: aiohttp.StreamReader, ident: int, hold: Hold) -> Any:
    """The JSON-RPC response with ``ident`` in an SSE answer."""
    async for data in read_sse(
        stream_lines(content),
        limit=MAX_MCP_BYTES,
        parse=lambda raw: hold.parse(raw, constants=True),
    ):
        if isinstance(data, dict) and data.get("id") == ident:
            return data
    msg = "the mcp port sent no response"
    raise EndpointError(msg)
