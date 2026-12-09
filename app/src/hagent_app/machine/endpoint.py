"""The agent endpoints of a machine: the app connects in (design-machine
section 7).

An agent endpoint is a port of a reserved mode (``agui``, ``mcp``). The
outer shell forwards it to a UNIX socket in the host directory of the
machine (``ports.py``). This module waits for a port, starts AG-UI runs on
the ``agui`` port and records them (``runs.py``), and sends the MCP
requests of MCP Apps views to the ``mcp`` port.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import aiohttp

from hagent_app.agui_runs.store import RunRecord, Runs
from hagent_app.machine import agui
from hagent_app.machine import ports as port_rows

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# How long a run waits for the port of a machine that starts (section 7.2).
PORT_WAIT_SECONDS = 60.0
_POLL_SECONDS = 0.5
# The time limit to connect to an endpoint and to wait for its first byte.
CONNECT_SECONDS = 10.0
# The time limit for the response headers of a run, after the connect.
HEADERS_SECONDS = 30.0
MCP_SECONDS = 60.0
MAX_MCP_BYTES = 8 * 1024 * 1024
MCP_PROTOCOL = "2025-06-18"

type SocketOf = Callable[[str, str], str]


class EndpointBusyError(RuntimeError):
    """The agent endpoint does not answer (section 7.2: ``machine_busy``)."""


class EndpointTakenError(EndpointBusyError):
    """The agent took the connection, but sent no response headers in
    time. It can have taken the run, so the caller sends it no second
    time."""


class EndpointError(RuntimeError):
    """The endpoint answered with an error."""


@dataclass(frozen=True, slots=True)
class Target:
    """One reachable endpoint: its socket and its HTTP path."""

    socket: str
    path: str


class Endpoints:
    """The agent endpoints of the machines of one install.

    ``socket_of(agent_id, mode)`` gives the host socket of a port.
    """

    def __init__(
        self,
        db: Database,
        runs: Runs,
        socket_of: SocketOf,
        *,
        wait_seconds: float = PORT_WAIT_SECONDS,
    ) -> None:
        self._db = db
        self._runs = runs
        self._socket_of = socket_of
        self.wait_seconds = wait_seconds
        # The MCP session of each agent (``Mcp-Session-Id``).
        self._mcp_sessions: dict[str, str] = {}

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

    # ------------------------------------------------------------ AG-UI

    async def run(  # noqa: PLR0913
        self,
        agent_id: str,
        *,
        thread: str,
        text: str,
        hagent: Mapping[str, Any],
        invocation_id: str | None,
        source: str,
    ) -> agui.RunState:
        """Start one AG-UI run on the ``agui`` port and follow it to its
        end. Record each event. Raise ``EndpointBusyError`` when the port
        does not answer; every later fault ends the run state with an
        error."""
        run_id = agui.new_run_id()
        sent = agui.run_input(thread=thread, run_id=run_id, text=text, hagent=hagent)
        stack, response = await self._connect(agent_id, sent)
        try:
            record = await self._runs.start(
                run_id=run_id,
                agent_id=agent_id,
                thread=thread,
                source=source,
                invocation_id=invocation_id,
                sent=sent,
            )
        except BaseException:
            await stack.aclose()
            raise
        state = agui.RunState(thread=thread, run_id=run_id)
        try:
            async with stack, asyncio.timeout(agui.MAX_RUN_SECONDS):
                await self._stream(response, state, record)
        except TimeoutError:
            await self._fail(
                state, record, "the run took longer than 1 hour", "timeout"
            )
        except agui.EventError as err:
            await self._fail(state, record, str(err), "bad_request")
        except (aiohttp.ClientError, OSError, EndpointError) as err:
            await self._fail(
                state, record, f"the agui port failed: {err}", "upstream_error"
            )
        except asyncio.CancelledError:
            await asyncio.shield(
                self._fail(state, record, "the app cancelled the run", "cancelled")
            )
            raise
        if not state.ended:
            await self._fail(
                state, record, "the run ended without RUN_FINISHED", "bad_request"
            )
        else:
            await record.end(state.status, error=state.error, result=state.outcome())
        return state

    async def _connect(
        self, agent_id: str, sent: Mapping[str, Any]
    ) -> tuple[AsyncExitStack, aiohttp.ClientResponse]:
        """Send the run to the ``agui`` port and wait for the response
        headers. Return the open response and the stack that closes it.

        A machine that starts keeps its port row and its proxy device, so
        the socket exists before the agent listens. A connect fault or a
        close before the response headers thus means "not ready yet": the
        app tries again until ``wait_seconds`` ends, then raises
        ``EndpointBusyError`` (section 7.2). The same run ID goes in each
        attempt.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.wait_seconds
        fault = "the agent has no agui port that answers"
        while True:
            target = await self.target(agent_id, "agui")
            if target is not None:
                stack = AsyncExitStack()
                try:
                    async with asyncio.timeout(HEADERS_SECONDS):
                        response = await self._open(stack, target, sent)
                except TimeoutError as err:
                    await stack.aclose()
                    if not isinstance(err, aiohttp.ClientConnectionError):
                        # The header limit (TimeoutError is an OSError, so
                        # this comes first): the agent took the connection
                        # and can have taken the run. No second send.
                        msg = f"the agui port sent no answer in {HEADERS_SECONDS:g} s"
                        raise EndpointTakenError(msg) from err
                    fault = f"the agui port does not answer: {type(err).__name__}"
                except (aiohttp.ClientConnectionError, OSError) as err:
                    # Not connected, or closed before the headers: the
                    # agent did not take the run.
                    await stack.aclose()
                    fault = (
                        f"the agui port does not answer: {err or type(err).__name__}"
                    )
                except BaseException:
                    await stack.aclose()
                    raise
                else:
                    return stack, response
            if loop.time() >= deadline:
                raise EndpointBusyError(fault)
            await asyncio.sleep(_POLL_SECONDS)

    @staticmethod
    async def _open(
        stack: AsyncExitStack, target: Target, sent: Mapping[str, Any]
    ) -> aiohttp.ClientResponse:
        timeout = aiohttp.ClientTimeout(
            total=None, connect=CONNECT_SECONDS, sock_connect=CONNECT_SECONDS
        )
        connector = aiohttp.UnixConnector(path=target.socket)
        session = await stack.enter_async_context(
            aiohttp.ClientSession(connector=connector, timeout=timeout)
        )
        return await stack.enter_async_context(
            session.post(
                f"http://machine{target.path}",
                json=sent,
                headers={"Accept": "text/event-stream"},
            )
        )

    async def _stream(
        self,
        response: aiohttp.ClientResponse,
        state: agui.RunState,
        record: RunRecord,
    ) -> None:
        # No idle read limit: a hung agent holds the run up to
        # MAX_RUN_SECONDS. The limits catch runaways only.
        if response.status != 200:  # noqa: PLR2004
            body = (await response.content.read(2000)).decode(errors="replace")
            msg = f"the agui port answered HTTP {response.status}: {body}"
            raise EndpointError(msg)
        async for data in agui.read_sse(agui.stream_lines(response.content)):
            event = agui.check_event(data)
            state.feed(event)
            await record.add(event)
            if state.ended:
                break

    async def _fail(
        self, state: agui.RunState, record: RunRecord, message: str, code: str
    ) -> None:
        """End the run with an error that the surface records."""
        if not state.ended:
            await record.add(agui.error_event(message, code))
        state.ended = True
        state.status = "error"
        state.error = state.error or message
        state.error_code = state.error_code or code
        await record.end("error", error=state.error)

    # -------------------------------------------------------------- MCP

    async def mcp(self, agent_id: str, method: str, params: Any) -> Any:
        """Send one MCP request of a view (``tools/call``,
        ``resources/read``) to the ``mcp`` port. Return the JSON-RPC
        result. Raise ``EndpointBusyError`` or ``EndpointError``."""
        target = await self.target(agent_id, "mcp")
        if target is None:
            msg = "the agent has no mcp port"
            raise EndpointBusyError(msg)
        for attempt in (1, 2):
            session = self._mcp_sessions.get(agent_id)
            if session is None:
                session = await self._mcp_init(agent_id, target)
            try:
                return await self._mcp_call(target, session, method, params)
            except _SessionGoneError:
                self._mcp_sessions.pop(agent_id, None)
                if attempt == 2:  # noqa: PLR2004
                    break
        msg = "the mcp port lost the session"
        raise EndpointError(msg)

    async def _mcp_init(self, agent_id: str, target: Target) -> str:
        params = {
            "protocolVersion": MCP_PROTOCOL,
            "capabilities": {},
            "clientInfo": {"name": "hagent", "version": "1"},
        }
        result, session = await self._mcp_post(target, None, "initialize", params, 1)
        del result
        await self._mcp_post(target, session, "notifications/initialized", None, None)
        key = session or ""
        self._mcp_sessions[agent_id] = key
        return key

    async def _mcp_call(
        self, target: Target, session: str, method: str, params: Any
    ) -> Any:
        result, _ = await self._mcp_post(target, session or None, method, params, 2)
        return result

    async def _mcp_post(
        self,
        target: Target,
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
                if response.status == 404 and session:  # noqa: PLR2004
                    raise _SessionGoneError
                if ident is None:
                    return None, new_session
                if response.status != 200:  # noqa: PLR2004
                    msg = f"the mcp port answered HTTP {response.status}"
                    raise EndpointError(msg)
                kind = response.headers.get("Content-Type", "")
                if kind.startswith("text/event-stream"):
                    message = await _sse_response(response.content, ident)
                else:
                    raw = await response.content.read(MAX_MCP_BYTES + 1)
                    if len(raw) > MAX_MCP_BYTES:
                        msg = "the mcp answer is too large"
                        raise EndpointError(msg)
                    message = json.loads(raw)
        except (aiohttp.ClientError, OSError, TimeoutError, ValueError) as err:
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


async def _sse_response(content: aiohttp.StreamReader, ident: int) -> Any:
    """The JSON-RPC response with ``ident`` in an SSE answer."""
    async for data in agui.read_sse(agui.stream_lines(content), limit=MAX_MCP_BYTES):
        if isinstance(data, dict) and data.get("id") == ident:
            return data
    msg = "the mcp port sent no response"
    raise EndpointError(msg)
