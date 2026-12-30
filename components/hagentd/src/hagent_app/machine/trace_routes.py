"""The OTLP paths of the channel (design-machine section 5.11.1):
``POST /otel/v1/traces``, ``/otel/v1/metrics`` and ``/otel/v1/logs``.

An OTLP exporter sends a request again after 429, 502, 503 and 504. A retry
of a refused request adds load in a loop, so these paths never answer one of
them:

- A limit drops spans and answers 200 with ``partialSuccess``.
- These requests have their own limit, ``MAX_OPEN``. They never count
  against the open requests of the agent (``PREFIX``), so a slow trace store
  does not stop its model calls. Past the limit, the app answers 200 with a
  text and reads nothing. It also answers 200 when the open requests of all
  agents hold too much memory (``bodies.Total``).
- One request of an agent is read at a time; the others wait with no body in
  memory.
- A fault of the app answers 500, which an exporter does not send again.

The agent comes from the socket of the request (``agent_of``). The channel
takes traces only: it rejects each metric and log record with a 200.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from aiohttp import web

from hagent_app import json_text
from hagent_app.machine import otlp
from hagent_app.machine.bodies import (
    MAX_BODY_BYTES,
    Bodies,
    BodyError,
    Hold,
    packed,
    read_body,
)
from hagent_app.machine.traces import Traces, drop_text

_LOG = logging.getLogger(__name__)

PREFIX = "/otel/"
MAX_COMPRESSED_BYTES = 8 * 1024 * 1024
# One JSON value costs more time than its protobuf form. The default exporters
# send protobuf.
MAX_JSON_BYTES = 8 * 1024 * 1024
# The open requests of one agent. An exporter of the OTel SDK sends one
# request at a time.
MAX_OPEN = 64
INTERNAL = 13  # google.rpc.Code

type AgentOf = Callable[[web.Request], str]


class _RefusedError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class _FullError(Exception):
    """The open requests of all agents hold too much memory."""


async def _read(
    request: web.Request, encoding: otlp.Encoding, hold: Hold
) -> json_text.Raw:
    """The body after gzip. aiohttp removes the content encoding."""
    compressed = packed(request)
    too_large = _RefusedError(413, "the compressed body is above 8 MiB")
    if compressed and (request.content_length or 0) > MAX_COMPRESSED_BYTES:
        raise too_large
    try:
        body = await read_body(request, hold, MAX_BODY_BYTES)
    except BodyError as err:
        if err.code == "rate_limited":
            raise _FullError from None
        status = 413 if err.code == "too_large" else 400
        raise _RefusedError(status, err.message) from None
    if compressed and request.content.total_raw_bytes > MAX_COMPRESSED_BYTES:
        raise too_large
    if encoding == "json" and len(body) > MAX_JSON_BYTES:
        raise _RefusedError(413, "the JSON body is above 8 MiB")
    return body


class TraceRoutes:
    """The routes of one channel."""

    def __init__(self, traces: Traces, agent_of: AgentOf, bodies: Bodies) -> None:
        self._bodies = bodies
        self._traces = traces
        self._agent_of = agent_of
        self._lock = asyncio.Lock()
        self._open = 0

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
            if self._open >= MAX_OPEN:
                rejected, text = self._drop(
                    request, signal, "too many open trace requests"
                )
            else:
                self._open += 1
                try:
                    async with self._lock:
                        with self._bodies.hold() as hold:
                            body = await _read(request, encoding, hold)
                            rejected, text = await self._take(
                                request, body, encoding, signal
                            )
                except _FullError:
                    rejected, text = self._drop(
                        request, signal, "the app holds too many request bytes"
                    )
                finally:
                    self._open -= 1
        except _RefusedError as err:
            return _error(shape, err.status, err.message)
        except otlp.MalformedError as err:
            return _error(shape, 400, str(err))
        except Exception:
            _LOG.exception("the traces of agent %s failed", self._agent_of(request))
            return _error(shape, 500, "the channel failed", INTERNAL)
        data, kind = otlp.answer(signal, encoding, rejected, text)
        return web.Response(body=data, content_type=kind)

    def _drop(
        self, request: web.Request, signal: otlp.Signal, reason: str
    ) -> tuple[int, str]:
        """Drop a request with a 200. The count of its spans is not known
        without a decode."""
        if signal == "traces":
            self._traces.refuse(self._agent_of(request))
        return 0, f"hagent: dropped: {reason}"

    async def _take(
        self,
        request: web.Request,
        body: json_text.Raw,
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
