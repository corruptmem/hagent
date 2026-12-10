"""The OTLP paths of the channel (design-machine section 5.11.1):
``POST /otel/v1/traces``, ``/otel/v1/metrics`` and ``/otel/v1/logs``.

An OTLP exporter sends a request again after 429, 502, 503 and 504. A retry
of a refused request adds load in a loop, so these paths never answer one of
them:

- A limit drops spans and answers 200 with ``partialSuccess``.
- The limit of open channel requests does not apply (``PREFIX``). One
  request of an agent is read at a time; the others wait with no body in
  memory.
- A fault of the app answers 500, which an exporter does not send again.

The agent comes from the socket of the request (``agent_of``). The channel
takes traces only: it rejects each metric and log record with a 200.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

import aiohttp
from aiohttp import web
from aiohttp.http_exceptions import HttpProcessingError

from hagent_app.machine import otlp
from hagent_app.machine.traces import Traces, drop_text

_LOG = logging.getLogger(__name__)

PREFIX = "/otel/"
MAX_COMPRESSED_BYTES = 8 * 1024 * 1024
INTERNAL = 13  # google.rpc.Code

type AgentOf = Callable[[web.Request], str]


class _RefusedError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


async def _read(request: web.Request) -> bytes:
    """The body after gzip. aiohttp removes the content encoding and stops
    at ``client_max_size`` bytes of the result."""
    packed = request.headers.get("Content-Encoding", "identity").lower() != "identity"
    too_large = _RefusedError(413, "the compressed body is above 8 MiB")
    if packed and (request.content_length or 0) > MAX_COMPRESSED_BYTES:
        raise too_large
    try:
        body = await request.read()
    except web.HTTPRequestEntityTooLarge:
        raise _RefusedError(413, "the body is above 32 MiB") from None
    except (
        aiohttp.ClientPayloadError,
        web.RequestPayloadError,
        HttpProcessingError,
    ) as err:
        msg = f"the body does not unpack: {type(err).__name__}"
        raise _RefusedError(400, msg) from None
    if packed and request.content.total_raw_bytes > MAX_COMPRESSED_BYTES:
        raise too_large
    return body


class TraceRoutes:
    """The routes of one channel."""

    def __init__(self, traces: Traces, agent_of: AgentOf) -> None:
        self._traces = traces
        self._agent_of = agent_of
        self._lock = asyncio.Lock()

    def add(self, app: web.Application) -> None:
        app.router.add_post("/otel/v1/traces", self._spans)
        app.router.add_post("/otel/v1/metrics", self._metrics)
        app.router.add_post("/otel/v1/logs", self._logs)

    async def _spans(self, request: web.Request) -> web.Response:
        return await self._run(request, "traces")

    async def _metrics(self, request: web.Request) -> web.Response:
        return await self._run(request, "metrics")

    async def _logs(self, request: web.Request) -> web.Response:
        return await self._run(request, "logs")

    async def _run(self, request: web.Request, signal: otlp.Signal) -> web.Response:
        encoding = otlp.encoding_of(request.headers.get("Content-Type"))
        shape: otlp.Encoding = encoding or "json"
        try:
            if encoding is None:
                msg = f"send {otlp.PROTOBUF_TYPE} or {otlp.JSON_TYPE}"
                raise _RefusedError(400, msg)  # noqa: TRY301 - one error path
            async with self._lock:
                body = await _read(request)
                rejected, text = await self._take(request, body, encoding, signal)
        except _RefusedError as err:
            return _error(shape, err.status, err.message)
        except otlp.MalformedError as err:
            return _error(shape, 400, str(err))
        except Exception:
            _LOG.exception("the traces of agent %s failed", self._agent_of(request))
            return _error(shape, 500, "the channel failed", INTERNAL)
        data, kind = otlp.answer(signal, encoding, rejected, text)
        return web.Response(body=data, content_type=kind)

    async def _take(
        self,
        request: web.Request,
        body: bytes,
        encoding: otlp.Encoding,
        signal: otlp.Signal,
    ) -> tuple[int, str]:
        if signal == "traces":
            dropped = await self._traces.ingest(self._agent_of(request), body, encoding)
            return dropped.total(), drop_text(dropped)
        count = await asyncio.to_thread(otlp.count_items, body, encoding, signal)
        return count, "hagent: traces only" if count else ""


def _error(
    encoding: otlp.Encoding,
    status: int,
    message: str,
    code: int = otlp.INVALID_ARGUMENT,
) -> web.Response:
    data, kind = otlp.error(encoding, code, f"hagent: {message}")
    return web.Response(body=data, status=status, content_type=kind)
