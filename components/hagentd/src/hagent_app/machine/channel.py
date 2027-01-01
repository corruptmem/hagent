"""The channel server of the machine harness (design-machine sections 3
to 5).

Each machine has one host endpoint: a UNIX socket in its own host
directory. The server knows the agent from the socket that accepted the
connection. No header, token, path or body field names the agent.

This module holds the routing, the error model of section 4, the runaway
limits of the channel, ``GET /self`` and ``GET /self/scope``, the model
paths (``/llm/...``, through ``providers.relay``). The other route
families have their own modules: the HA paths (``/ha/api/...``,
``ha_routes``), the outputs and inputs (``output_routes``, ``input_routes``) and so
on. The paths of later tasks answer 501 in the hagent error shape.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections import deque
from collections.abc import AsyncIterable, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app import json_text
from hagent_app.common.traces import current_trace
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import json_response
from hagent_app.machine.a2a import A2aRoutes
from hagent_app.machine.apis import ApiRoutes
from hagent_app.machine.automation_routes import AutomationRoutes
from hagent_app.machine.bodies import (
    BODIES,
    HOLD,
    MAX_BODY_BYTES,
    MODEL_BODIES,
    MODEL_PART,
    Bodies,
    BodyError,
    Hold,
    Total,
    open_model_body,
    packed,
    read_answer,
    read_body,
)
from hagent_app.machine.channel_index import route_list
from hagent_app.machine.config_file_routes import ConfigFileRoutes
from hagent_app.machine.directory_routes import DirectoryRoutes
from hagent_app.machine.ha_routes import HARoutes
from hagent_app.machine.harness import item_result_problem
from hagent_app.machine.header_routes import HeaderRoutes
from hagent_app.machine.input_routes import InputRoutes
from hagent_app.machine.message_routes import MessageRoutes
from hagent_app.machine.messages import parse_traceparent
from hagent_app.machine.note_routes import NoteRoutes
from hagent_app.machine.origin_routes import GIT_PREFIX, OriginRoutes
from hagent_app.machine.output_routes import OutputRoutes
from hagent_app.machine.radio_routes import RadioChannel, RadioRoutes
from hagent_app.machine.radio_stream import RadioStreamRoutes, RadioStreams
from hagent_app.machine.repo_routes import RepoRoutes
from hagent_app.machine.request_routes import RequestRoutes
from hagent_app.machine.room_routes import RoomRoutes
from hagent_app.machine.shutdown_routes import ShutdownPort, ShutdownRoutes
from hagent_app.machine.sockets import give_socket
from hagent_app.machine.trace_routes import PREFIX as TRACE_PREFIX
from hagent_app.machine.trace_routes import TraceRoutes
from hagent_app.machine.ui_routes import UiRoutes
from hagent_app.machine.version_routes import VersionRoutes
from hagent_app.maintenance.gate import CODE, TEXT, MaintenanceError, RunGate
from hagent_app.providers.relay import (
    ChannelWriter,
    Family,
    ModelRelay,
    PreparedCall,
    RelayRefusal,
    family_error,
    stream_error,
)

if TYPE_CHECKING:
    from hagent_app.ha.client import HAClient
    from hagent_app.inputs.component import InputsComponent
    from hagent_app.machine.a2a import A2a
    from hagent_app.machine.apis import PeerApis
    from hagent_app.machine.automations import Automations
    from hagent_app.machine.config_files import ConfigFileChanges
    from hagent_app.machine.directory import Directory
    from hagent_app.machine.files import Files
    from hagent_app.machine.ha_api import HAGateway
    from hagent_app.machine.header import HeaderLinks
    from hagent_app.machine.inbox import Inbox
    from hagent_app.machine.messages import Messages
    from hagent_app.machine.options import Options
    from hagent_app.machine.repos import MachineRepos
    from hagent_app.machine.requests import Requests
    from hagent_app.machine.traces import Traces
    from hagent_app.machine.ui import MachineUi
    from hagent_app.machine.versions import MachineVersions
    from hagent_app.outputs.component import OutputsComponent
    from hagent_app.rooms.service import RoomService
    from hagent_app.tools.executor import ToolExecutor

_LOG = logging.getLogger(__name__)

# 2 since TASK-210.16: messages and the inbox replace AG-UI.
CHANNEL_VERSION = 2
# Runaway limits of section 6.
MAX_OPEN_REQUESTS = 256
MAX_CONNECTIONS = 300
KEEPALIVE_SECONDS = 60.0
MAX_MODEL_CALLS = 16
# After a refusal, aiohttp reads and drops the rest of the body for this time,
# so that the agent gets the answer. It also waits for this time when the agent
# is gone, and the close of the channel waits for it.
LINGER_SECONDS = 2.0
# The close of a channel waits for its open requests for this time, then cancels
# them. aiohttp can wait for it twice. The default of aiohttp is 60 s, and the
# whole app has only 5 s for the stop of all machines (TASK-292.31).
SHUTDOWN_SECONDS = 0.5
# How long ``cut`` waits for the requests that it cancelled.
CUT_SECONDS = 5.0
OFF_TEXT = "the operator turned this agent off"

# The paths of later tasks, by prefix, with the task. None now: TASK-241.4
# built ``/outputs``.
LATER_PATHS: tuple[tuple[str, str], ...] = ()

# The codes of section 4.2 that the channel uses so far, with their HTTP
# status. The surface refusals carry ``x-should-retry: false``.
STATUS: Mapping[str, int] = {
    "bad_request": 400,
    "not_found": 404,
    "person_not_found": 404,
    "not_supported": 404,
    "scope_denied": 403,
    # The agent is turned off, or it is gone (TASK-292.12).
    "agent_off": 403,
    "model_not_allowed": 403,
    "budget_spent": 402,
    "rate_limited": 429,
    "too_large": 413,
    "conflict": 409,
    # The operator stopped the turn that the message belongs to (TASK-293.1).
    "stopped": 409,
    "inbox_full": 409,
    "expired": 409,
    "request_not_allowed": 403,
    "outputs_too_large": 413,
    "device_in_use": 409,
    # HA cannot edit the automation (TASK-290).
    "not_editable": 409,
    "upstream_error": 502,
    "ha_unavailable": 503,
    # The errors of an event output (TASK-272).
    "delivery_unknown": 504,
    "entity_disabled": 409,
    "not_ready": 503,
    "radio_unavailable": 503,
    # The app is in the maintenance mode (TASK-288).
    "maintenance": 503,
}
NO_RETRY = frozenset(
    {
        "delivery_unknown",
        "entity_disabled",
        "scope_denied",
        "agent_off",
        "model_not_allowed",
        "budget_spent",
        "too_large",
        "not_supported",
        "request_not_allowed",
        "not_editable",
    }
)


# Match the HA read allowance. Each channel has one agent.
RADIO_CALLS = 600
RADIO_WINDOW = 60


@dataclass
class _Count:
    """The open requests of one channel."""

    value: int = 0
    radio: deque[float] = field(default_factory=deque)

    def admit_radio(self) -> bool:
        now = time.monotonic()
        while self.radio and self.radio[0] <= now - RADIO_WINDOW:
            self.radio.popleft()
        if len(self.radio) >= RADIO_CALLS:
            return False
        self.radio.append(now)
        return True


AGENT = web.AppKey("agent_id", str)
OPEN = web.AppKey("open", _Count)
MODEL_SLOTS = web.AppKey("model_slots", asyncio.Semaphore)
# The ID of the record of one request (header ``Hagent-Request``).
RECORD = web.RequestKey("hagent_request", str)
# The family of each model path.
LLM_PATHS: Mapping[str, Family] = {
    "/llm/openai/v1/chat/completions": "openai_chat",
    "/llm/openai/v1/responses": "openai_responses",
    "/llm/openai/v1/decisions": "openai_decisions",
    "/llm/anthropic/v1/messages": "anthropic_messages",
}
_SERVER_ERROR = 500

type Facts = Callable[[str], Awaitable[dict[str, Any] | None]]
type Scope = Callable[[str], Awaitable[dict[str, Any] | None]]


@dataclass(frozen=True, slots=True)
class ChannelServices:
    """The app services of the channel paths. ``relay`` returns ``None``
    while the providers do not run. ``ha`` is ``None`` without the HA
    paths (the tests of the skeleton)."""

    relay: Callable[[], ModelRelay | None] = lambda: None
    ha: HAGateway | None = None
    ha_client: HAClient | None = None
    # The names of everything in HA (TASK-289).
    directory: Directory | None = None
    scope: Scope | None = None
    # The use and the limits of the machine (TASK-301).
    limits: Scope | None = None
    # The budget of ``GET /self`` alone (TASK-297.4).
    budget: Scope | None = None
    # The ports (TASK-210.5).
    ui: MachineUi | None = None
    # The links in the header of the agent page (TASK-297.5).
    header: HeaderLinks | None = None
    # The OpenTelemetry traces (TASK-210.18).
    traces: Traces | None = None
    # The messages, the pins and the inbox (TASK-210.16).
    messages: Messages | None = None
    inbox: Inbox | None = None
    before_delivery: Callable[[str], Awaitable[None]] | None = None
    options: Options | None = None
    files: Files | None = None
    # The harness requests (TASK-210.17). The service decides nothing.
    requests: Requests | None = None
    # The automations of HA (TASK-290). It approves nothing.
    automations: Automations | None = None
    # The config files of HA (TASK-300). It approves nothing.
    config_files: ConfigFileChanges | None = None
    executor: Callable[[], ToolExecutor | None] = lambda: None
    # The versions and the backup exclusions (TASK-210.7).
    versions: MachineVersions | None = None
    # The agent calls over A2A (TASK-210.6).
    a2a: A2a | None = None
    # The calls to the api ports of peers (TASK-268.4).
    apis: PeerApis | None = None
    # The managed outputs and devices (TASK-241.4).
    outputs: OutputsComponent | None = None
    # The managed inputs (TASK-271).
    inputs: InputsComponent | None = None
    # The registered git repositories (TASK-241.7).
    repos: MachineRepos | None = None
    # The reads of the radio store (TASK-254.3).
    radio: RadioChannel | None = None
    # The live radio streams (TASK-254.4).
    radio_streams: RadioStreams | None = None
    # The rooms (TASK-268.2).
    rooms: RoomService | None = None
    # The planned shutdown, and the gate of the maintenance mode (TASK-288).
    shutdown: ShutdownPort | None = None
    # Whether the agent is on, for each request (TASK-292.12).
    agent_on: Callable[[str], Awaitable[bool]] | None = None
    gate: RunGate = field(default_factory=RunGate)


def _no_retry(response: web.StreamResponse, code: str | None) -> None:
    if (code is not None and code in NO_RETRY) or response.status >= _SERVER_ERROR:
        response.headers["x-should-retry"] = "false"
    if code == "rate_limited":
        response.headers["retry-after"] = "1"
        response.headers["retry-after-ms"] = "1000"


def family_refusal(
    family: Family, code: str, message: str, *, never: bool = False
) -> web.Response:
    """A refusal of a model path in the error shape of its family. ``never``: the call
    needs more than the budget of a whole day."""
    body = family_error(family, code, message)
    if never:
        body["error"]["exceeds_daily_budget"] = True
    response = json_response(body, status=STATUS.get(code, 400))
    _no_retry(response, code)
    return response


def _maintenance_refusal(path: str) -> web.Response:
    """The app is in the maintenance mode. A program on the host can start a machine:
    the app stops it again, and the agent does nothing before that."""
    family = LLM_PATHS.get(path)
    if family is not None:
        return family_refusal(family, CODE, TEXT)
    if path.startswith(GIT_PREFIX):
        # git shows only plain text.
        return web.Response(status=503, text=f"{TEXT}\n")
    return channel_error(CODE, TEXT, retry_after=60)


def _off_refusal(path: str) -> web.Response:
    """The agent is off, and its machine still stops."""
    family = LLM_PATHS.get(path)
    if family is not None:
        return family_refusal(family, "agent_off", OFF_TEXT)
    return channel_error("agent_off", OFF_TEXT)


class _Writer(ChannelWriter):
    """The reply of one model call (``providers.relay.ChannelWriter``)."""

    def __init__(self, request: web.Request) -> None:
        self._request = request
        self.response: web.StreamResponse | None = None
        # The held bytes of the call.
        self.hold: Hold | None = None
        self._counted = False

    def _common(self, response: web.StreamResponse, headers: Mapping[str, str]) -> None:
        # A provider status passes with its own retry headers (section 4.2):
        # a short 5xx fault must not stop the retry of the SDK. The relay
        # adds ``x-should-retry: false`` to its own errors.
        response.headers.update(headers)
        response.headers["Hagent-Request"] = self._request[RECORD]

    def closed(self) -> bool:
        transport = self._request.transport
        return transport is None or transport.is_closing()

    async def json(self, status: int, body: Any, headers: Mapping[str, str]) -> None:
        response = json_response(body, status=status)
        self._common(
            response, {k: v for k, v in headers.items() if k != "content-type"}
        )
        self.response = response

    async def read(self, parts: AsyncIterable[bytes]) -> tuple[bytearray, Any]:
        if self.hold is None:
            msg = "the call holds no bytes"
            raise RuntimeError(msg)
        return await read_answer(parts, self.hold, self._request.app[MODEL_BODIES])

    async def raw(
        self, status: int, data: bytearray, headers: Mapping[str, str]
    ) -> None:
        response = web.Response(body=data, status=status)
        self._common(response, {"content-type": "application/json", **headers})
        self.response = response
        self._counted = True

    async def flush(self) -> None:
        """Send an answer whose bytes the hold counts, before the hold ends. The
        record of the call is complete, so a slow agent holds no reservation."""
        if self._counted and self.response is not None:
            with contextlib.suppress(ConnectionError):
                await self.response.prepare(self._request)
                await self.response.write_eof()

    async def start_stream(self, status: int, headers: Mapping[str, str]) -> None:
        response = web.StreamResponse(status=status)
        self._common(response, headers)
        response.headers["Cache-Control"] = "no-cache"
        await response.prepare(self._request)
        self.response = response

    async def write(self, data: bytes) -> None:
        if self.response is None:
            msg = "the stream did not start"
            raise ConnectionError(msg)
        await self.response.write(data)


def channel_error(
    code: str,
    message: str,
    *,
    status: int | None = None,
    retry_after: float | None = None,
) -> web.Response:
    """A hagent error response (section 4.1)."""
    response = json_response(
        {"error": {"code": code, "message": message, "retry_after": retry_after}},
        status=status or STATUS.get(code, 400),
    )
    if code in NO_RETRY or response.status >= 500:  # noqa: PLR2004
        # The SDKs retry each status of 500 or above unless told not to.
        # This also covers faults that can pass, such as ha_unavailable
        # (503). That is intended: the SDK retries in a tight loop, and the
        # agent code decides when to try again (design-machine section 5).
        response.headers["x-should-retry"] = "false"
    if retry_after is not None:
        response.headers["retry-after"] = str(int(retry_after))
        response.headers["retry-after-ms"] = str(int(retry_after * 1000))
    return response


class _ChannelHTTPServer(web.Server):
    """One server per socket. Count connections before the first request."""

    def connection_made(
        self, handler: web.RequestHandler, transport: asyncio.Transport
    ) -> None:
        if len(self.connections) >= MAX_CONNECTIONS:
            transport.abort()
            return
        super().connection_made(handler, transport)


class _ChannelRunner(web.AppRunner):
    async def _make_server(self) -> web.Server:
        # AppRunner sets up the application and its request factory. Keep
        # those and all protocol options when adding the connection limit.
        server = await super()._make_server()
        return _ChannelHTTPServer(
            server.request_handler,
            request_factory=server.request_factory,
            handler_cancellation=server.handler_cancellation,
            **server._kwargs,
        )


@dataclass
class _Site:
    runner: web.AppRunner
    path: Path


class ChannelServer:
    """The channel server: one HTTP site on one UNIX socket per machine.

    ``facts`` returns the facts of ``GET /self`` for an agent ID, or
    ``None`` when the agent does not exist. ``total`` counts the held bytes of
    all channels together.
    """

    def __init__(
        self,
        facts: Facts,
        services: ChannelServices | None = None,
        total: Total | None = None,
    ) -> None:
        self._facts = facts
        self._total = total or Total()
        self._services = services or ChannelServices()
        repos = self._services.repos
        self._origins = None if repos is None else OriginRoutes(repos)
        self._sites: dict[str, _Site] = {}
        # Two opens for one agent must not both pass the check: the second
        # would unlink the socket of the first and leak its runner.
        self._open_lock = asyncio.Lock()
        # The tasks of the open requests of each agent, for ``cut``.
        self._requests: dict[str, set[asyncio.Task[Any]]] = {}
        self._cuts = 0

    def is_open(self, agent_id: str) -> bool:
        return agent_id in self._sites

    async def open(self, agent_id: str, path: Path, owner: int | None) -> None:
        """Serve the channel of ``agent_id`` on the socket ``path``. Replace
        only the socket file, never the directory (the bind mount of the
        machine keeps the directory inode). ``owner`` is the host user ID
        that maps to root in the machine, or ``None``."""
        async with self._open_lock:
            if agent_id not in self._sites:
                await self._open(agent_id, path, owner)

    async def _open(  # noqa: PLR0912, PLR0915 - one branch for each service
        self, agent_id: str, path: Path, owner: int | None
    ) -> None:
        app = web.Application(
            client_max_size=MAX_BODY_BYTES,
            middlewares=[self._middleware],
        )
        app[AGENT] = agent_id
        app[OPEN] = _Count()
        share = self._total.share(agent_id)
        app[BODIES] = Bodies(share)
        app[MODEL_BODIES] = Bodies(share, self._total.limit // MODEL_PART)
        app[MODEL_SLOTS] = asyncio.Semaphore(MAX_MODEL_CALLS)
        app.router.add_get("/self", self._self)
        app.router.add_get("/self/scope", self._self_scope)
        app.router.add_get("/self/limits", self._self_limits)
        app.router.add_get("/llm/openai/v1/models", self._models)
        for llm_path in LLM_PATHS:
            app.router.add_post(llm_path, self._llm)
        app.router.add_route("*", "/llm/{tail:.*}", self._llm_other)
        services = self._services
        if services.ha is not None and services.ha_client is not None:
            HARoutes(
                services.ha, services.ha_client, lambda r: r.app[AGENT], services.gate
            ).add(app)
        if services.directory is not None:
            DirectoryRoutes(
                services.directory, channel_error, lambda r: r.app[AGENT]
            ).add(app)
            NoteRoutes(
                services.directory.services,
                services.directory.gateway,
                channel_error,
                lambda r: r.app[AGENT],
            ).add(app)
        if services.ui is not None:
            UiRoutes(services.ui, channel_error, lambda r: r.app[AGENT]).add(app)
        if services.header is not None:
            HeaderRoutes(services.header, channel_error, lambda r: r.app[AGENT]).add(
                app
            )
        if services.traces is not None:
            TraceRoutes(services.traces, lambda r: r.app[AGENT], Bodies(share)).add(app)
        if services.messages is not None and services.inbox is not None:
            MessageRoutes(
                services.messages,
                services.inbox,
                channel_error,
                lambda r: r.app[AGENT],
                item_result_problem,
                options=services.options,
                files=services.files,
                before_delivery=services.before_delivery,
                reveal=None if services.inputs is None else services.inputs.reveal,
            ).add(app)
        if services.requests is not None:
            RequestRoutes(services.requests, channel_error, lambda r: r.app[AGENT]).add(
                app
            )
        if services.automations is not None:
            AutomationRoutes(
                services.automations,
                services.executor,
                channel_error,
                lambda r: r.app[AGENT],
            ).add(app)
        if services.config_files is not None:
            ConfigFileRoutes(
                services.config_files,
                services.executor,
                channel_error,
                lambda r: r.app[AGENT],
            ).add(app)
        if services.a2a is not None:
            A2aRoutes(services.a2a, channel_error, lambda r: r.app[AGENT]).add(app)
        if services.apis is not None:
            ApiRoutes(services.apis, channel_error, lambda r: r.app[AGENT]).add(app)
        if services.versions is not None:
            VersionRoutes(services.versions, channel_error, lambda r: r.app[AGENT]).add(
                app
            )
        if services.outputs is not None:
            OutputRoutes(
                services.outputs,
                channel_error,
                lambda r: r.app[AGENT],
                Bodies(share),
                services.directory,
            ).add(app)
        if services.inputs is not None:
            InputRoutes(
                services.inputs,
                channel_error,
                lambda r: r.app[AGENT],
                services.directory,
            ).add(app)
        if services.repos is not None:
            RepoRoutes(services.repos, channel_error, lambda r: r.app[AGENT]).add(app)
        if self._origins is not None:
            self._origins.add(app, agent_id)
        if services.radio is not None:
            RadioRoutes(services.radio, channel_error, lambda r: r.app[AGENT]).add(app)
        if services.radio_streams is not None:
            RadioStreamRoutes(
                services.radio_streams,
                channel_error,
                lambda r: r.app[AGENT],
                agent_id,
                lambda r: r.get(RECORD),
            ).add(app)
        if services.rooms is not None:
            RoomRoutes(services.rooms, channel_error, lambda r: r.app[AGENT]).add(app)
        if services.shutdown is not None:
            ShutdownRoutes(
                services.shutdown, channel_error, lambda r: r.app[AGENT]
            ).add(app)
        app.router.add_route("*", "/{tail:.*}", self._other)
        runner = _ChannelRunner(
            app,
            access_log=None,
            handle_signals=False,
            lingering_time=LINGER_SECONDS,
            keepalive_timeout=KEEPALIVE_SECONDS,
            shutdown_timeout=SHUTDOWN_SECONDS,
        )
        await runner.setup()
        path.unlink(missing_ok=True)  # noqa: ASYNC240 - one local unlink
        site = web.UnixSite(runner, str(path))
        await site.start()
        give_socket(path, owner)
        self._sites[agent_id] = _Site(runner, path)
        _LOG.info("channel of agent %s open on %s", agent_id, path)

    async def close(self, agent_id: str) -> None:
        site = self._sites.pop(agent_id, None)
        if site is None:
            return
        await site.runner.cleanup()
        site.path.unlink(missing_ok=True)

    async def close_all(self) -> None:
        # Together: the stop of the app has a time limit for all machines.
        await asyncio.gather(*(self.close(a) for a in list(self._sites)))
        await self._total.worker.close()

    async def cut(self, agent_id: str) -> None:
        """End each open request of the agent now: the HA WebSockets, the radio
        streams, the model calls and the long polls. The channel stays open. A new
        request meets the check of ``_admit``."""
        self._cuts += 1
        tasks = set(self._requests.get(agent_id, ())) - {asyncio.current_task()}
        for task in tasks:
            task.cancel()
        if tasks:
            _LOG.info("ended %d open requests of agent %s", len(tasks), agent_id)
            await asyncio.wait(tasks, timeout=CUT_SECONDS)

    # --------------------------------------------------------- handlers

    async def _admit(
        self,
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        """Serve the request of an agent that is on. A ``cut`` during the check
        makes it check again, and a later one finds it in the list. So the off
        switch either refuses a request or ends it.

        An agent that is off can still send its traces: they only record what it
        did."""
        agent_on = self._services.agent_on
        if agent_on is None or request.path.startswith(TRACE_PREFIX):
            return await self._serve(request, handler)
        agent_id = request.app[AGENT]
        task = asyncio.current_task()
        assert task is not None  # noqa: S101 - aiohttp runs a handler in a task
        cuts = -1
        while cuts != self._cuts:
            cuts = self._cuts
            if not await agent_on(agent_id):
                return _off_refusal(request.path)
        mine = self._requests.setdefault(agent_id, set())
        mine.add(task)
        try:
            return await self._serve(request, handler)
        finally:
            mine.discard(task)
            if not mine and self._requests.get(agent_id) is mine:
                del self._requests[agent_id]

    @web.middleware
    async def _middleware(
        self,
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        record = uuid.uuid4().hex
        request[RECORD] = record
        # The records of this call get its trace context (section 5.11.4).
        # A handler runs in the task of its connection, and that task serves
        # the next request too: reset the value after the call.
        trace = current_trace.set(parse_traceparent(request.headers.get("traceparent")))
        try:
            # The gate counts the call until its end: the maintenance mode waits for
            # it (TASK-288).
            with self._services.gate.enter("channel"):
                response = await self._admit(request, handler)
        except MaintenanceError:
            response = _maintenance_refusal(request.path)
        finally:
            current_trace.reset(trace)
        if not response.prepared:
            response.headers["Hagent-Request"] = record
        if packed(request) and not request.content.is_eof():
            # After the answer, aiohttp reads and drops the rest of a body.
            # For a small compressed body, the rest can be many GiB: close
            # the connection instead.
            await response.prepare(request)
            await response.write_eof()
            request.protocol.force_close()
        return response

    async def _serve(
        self,
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        # The trace paths have their own count and limit (``trace_routes``):
        # an OTLP exporter sends a request again after a 429, and waiting
        # trace requests must not stop the other calls of the agent.
        counted = not request.path.startswith(TRACE_PREFIX)
        count = request.app[OPEN]
        if counted and count.value >= MAX_OPEN_REQUESTS:
            return channel_error(
                "rate_limited", "too many open channel requests", retry_after=1
            )
        if request.path.startswith("/radio/") and not count.admit_radio():
            return channel_error("rate_limited", "too many radio calls", retry_after=1)
        count.value += counted
        try:
            with request.app[BODIES].hold() as hold:
                request[HOLD] = hold
                return await handler(request)
        except BodyError as err:
            retry = 1 if err.code == "rate_limited" else None
            return channel_error(err.code, err.message, retry_after=retry)
        except web.HTTPException as err:
            return channel_error(
                "bad_request", err.reason or "bad request", status=err.status
            )
        except Exception:
            _LOG.exception("channel request %s failed", request[RECORD])
            return channel_error("upstream_error", "the channel failed")
        finally:
            count.value -= counted

    async def _self(self, request: web.Request) -> web.Response:
        agent_id = request.app[AGENT]
        budget = self._services.budget
        if request.query.get("only") == "budget" and budget is not None:
            # An agent asks for it before each model call. All facts can need more
            # than a second when the operator allows 1,000 models.
            found = await budget(agent_id)
            if found is None:
                return channel_error("not_found", "the agent does not exist")
            return json_response({"agent_id": agent_id, "budget": found})
        facts = await self._facts(agent_id)
        if facts is None:
            return channel_error("not_found", "the agent does not exist")
        return json_response(
            {
                "agent_id": agent_id,
                "channel_version": CHANNEL_VERSION,
                **facts,
                "routes": route_list(request.app),
            }
        )

    async def _self_scope(self, request: web.Request) -> web.Response:
        scope = self._services.scope
        found = None if scope is None else await scope(request.app[AGENT])
        if found is None:
            return channel_error("not_found", "the agent has no scope")
        return json_response(found)

    async def _self_limits(self, request: web.Request) -> web.Response:
        limits = self._services.limits
        found = None if limits is None else await limits(request.app[AGENT])
        if found is None:
            return channel_error("not_found", "the agent has no machine")
        return json_response(found)

    # ------------------------------------------------------------ models

    async def _models(self, request: web.Request) -> web.Response:
        relay = self._services.relay()
        if relay is None:
            return family_refusal(
                "openai_chat", "upstream_error", "the providers do not run yet"
            )
        del request
        return json_response(relay.models_reply(MACHINE.kind))

    async def _llm_other(self, request: web.Request) -> web.Response:
        path = request.path
        message = f"{path} is not in the model subset"
        if path.startswith("/llm/anthropic/"):
            return family_refusal("anthropic_messages", "not_supported", message)
        if path.startswith("/llm/openai/"):
            return family_refusal("openai_chat", "not_supported", message)
        return channel_error("not_supported", message)

    async def _llm(self, request: web.Request) -> web.StreamResponse:
        family = LLM_PATHS[request.path]
        relay = self._services.relay()
        if relay is None:
            return family_refusal(
                family, "upstream_error", "the providers do not run yet"
            )
        # Before the read: a call with no slot must not hold its body.
        slots = request.app[MODEL_SLOTS]
        if slots.locked():
            msg = f"more than {MAX_MODEL_CALLS} model calls at the same time"
            return family_refusal(family, "rate_limited", msg)
        writer = _Writer(request)
        async with slots:
            try:
                with request.app[MODEL_BODIES].hold() as hold:
                    writer.hold = hold
                    prepared = await self._prepare(request, hold, family, relay)
                    await relay.send(prepared, writer)
                    await writer.flush()
            except (BodyError, RelayRefusal) as err:
                never = isinstance(err, RelayRefusal) and err.never
                return family_refusal(family, err.code, err.message, never=never)
            except Exception:
                _LOG.exception("model call of agent %s failed", request.app[AGENT])
                if writer.response is None:
                    return family_refusal(
                        family, "upstream_error", "the model call failed"
                    )
                if writer.response.prepared:
                    with contextlib.suppress(ConnectionError):
                        await writer.write(
                            stream_error(family, "upstream_error", "the call failed")
                        )
        if writer.response is None:
            return family_refusal(family, "upstream_error", "the provider sent nothing")
        return writer.response

    @staticmethod
    async def _prepare(
        request: web.Request, hold: Hold, family: Family, relay: ModelRelay
    ) -> PreparedCall:
        """Read and check a model call. After it, ``hold`` counts only the
        bytes for the provider. Raise ``BodyError`` or ``RelayRefusal``."""
        raw = await read_body(request, hold, MAX_BODY_BYTES)
        # One large parsed body of the app exists at a time. So the turn
        # limits it, and not the held bytes.
        async with request.app[MODEL_BODIES].turn(len(raw)):
            body = await open_model_body(hold.worker, raw, family)
            try:
                # Before the dump: a number can grow, and ``raw`` goes now.
                hold.resize(json_text.dump_size(len(raw), body.fields.values))
                del raw
                prepared = await relay.prepare(
                    family, request.app[AGENT], body, request.headers
                )
            finally:
                await body.drop()
        hold.resize(prepared.size)
        return prepared

    async def _other(self, request: web.Request) -> web.Response:
        path = request.path
        for prefix, task in LATER_PATHS:
            if path == prefix.rstrip("/") or path.startswith(prefix):
                return channel_error(
                    "not_supported",
                    f"{path} is not built yet ({task})",
                    status=501,
                )
        return channel_error("not_supported", f"{path} is not a channel path")
