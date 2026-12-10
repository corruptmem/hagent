"""The JSON bodies of one machine agent: one reader with limits for all
channel paths (design-machine sections 6 and 18.6).

The agent is untrusted. The size of a body does not limit the memory of its
values: 2 MiB of empty lists needs about 80 MiB of Python objects. So the
reader of this module:

1. reads the body in parts and counts each part as held bytes of the agent;
2. counts the values and the depth of the JSON before the parse;
3. parses one body of an agent at a time, in a worker thread;
4. counts the parsed value as held bytes until the request ends.

``Bodies`` is one count of one agent. Each agent has one for its model calls
and one for all other requests. So large open model calls do not stop its HA
calls. The traces and the answers of the ``mcp`` port have their own counts.
``Total`` is the count of all agents together, and the turn of the app to
parse.

A request past a limit gets ``rate_limited``. A request that is alone in a
count always fits that count, so no legitimate body gets a refusal for ever.
A small request (``SMALL_BYTES``) always fits the total, so a hostile agent
cannot stop the small requests of the other agents.

Each refusal is a ``BodyError``. Each path puts it into its own error shape
(design-machine section 4).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Iterator
from typing import Any, Final

import aiohttp
from aiohttp import web
from aiohttp.http_exceptions import HttpProcessingError

from hagent_app import json_text

MIB = 1024 * 1024
# The largest body of a model call.
MAX_BODY_BYTES = 32 * MIB
# A body or a WebSocket command of each other path. HA Core has the same
# limit for a WebSocket message.
MAX_COMMAND_BYTES = 4 * MIB
MAX_COMMAND_VALUES = 100_000
# The bytes that the open requests of one agent hold together: the model
# calls, and all other requests.
MAX_MODEL_HELD_BYTES = 256 * MIB
MAX_HELD_BYTES = 128 * MIB
# The bytes that the requests of all agents hold together (the default of
# ``machine.held_mib``). It is more than the two counts of one agent, so one
# agent with only these requests cannot use all of it.
MAX_TOTAL_BYTES = 512 * MIB
# A request that holds at most this always fits the total. The 256 open
# requests of one agent can pass the total by 16 MiB in this way.
SMALL_BYTES = 64 * 1024
# The memory of one parsed value (measured: 80 to 130 bytes), and the most
# bytes of memory for one byte of text (a string with one emoji needs 4
# bytes for each character).
VALUE_BYTES = 130
TEXT_FACTOR = 4
# The part of a body that aiohttp reads or unpacks at a time.
READ_BYTES = 256 * 1024
# A smaller text parses in less time than a change of the thread needs.
INLINE_BYTES = 16 * 1024


class BodyError(Exception):
    """The channel refuses a body. ``code`` is ``bad_request``,
    ``too_large`` or ``rate_limited`` (design-machine section 4.2)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class Hold:
    """The held bytes of one request or one WebSocket command."""

    def __init__(self, bodies: Bodies) -> None:
        self._bodies = bodies
        self.size = 0

    def resize(self, size: int) -> None:
        """Hold ``size`` bytes from now. Raise ``BodyError`` when the agent
        or all agents then hold too much."""
        bodies, total = self._bodies, self._bodies.total
        others, rest = bodies.held - self.size, total.held - self.size
        if size > self.size:
            if others and others + size > bodies.limit:
                msg = "the open requests of the agent hold too much memory"
                raise BodyError("rate_limited", msg)
            if rest and size > SMALL_BYTES and rest + size > total.limit:
                msg = "the open requests of all agents hold too much memory"
                raise BodyError("rate_limited", msg)
        bodies.held, total.held = others + size, rest + size
        self.size = size

    async def parse(self, raw: bytes | bytearray, *, constants: bool = False) -> Any:
        """The value of one command. Raise ``BodyError``. This hold then
        counts the value and not the text. ``constants`` permits ``NaN`` and
        the infinities: the stores of the app write them as ``null``."""
        async with self._bodies.turn(len(raw)):
            value, count = await load(raw, MAX_COMMAND_VALUES, constants=constants)
            self.resize(len(raw) * TEXT_FACTOR + count * VALUE_BYTES)
        return value


class Total:
    """The held bytes of all agents, and the turn of the app to parse."""

    def __init__(self, limit: int = MAX_TOTAL_BYTES) -> None:
        self.limit = limit
        self.held = 0
        self.lock = asyncio.Lock()


class Bodies:
    """One count of held bytes of an agent, and its turn to parse. Without
    ``total``, the count stands alone (tests)."""

    def __init__(self, limit: int = MAX_HELD_BYTES, total: Total | None = None) -> None:
        self.limit = limit
        self.held = 0
        self.total = total or Total()
        self._lock = asyncio.Lock()

    @contextlib.asynccontextmanager
    async def turn(self, size: int) -> AsyncIterator[None]:
        """The turn to parse a text of ``size`` bytes. One text of the app is
        in the parse at a time: the parse needs more memory than the text and
        the value together. First comes the turn of this count, so many
        waiting texts of one agent take one place in the line of the app. A
        small text needs no turn: it does not wait for the large texts."""
        if size <= INLINE_BYTES:
            yield
            return
        async with self._lock, self.total.lock:
            yield

    @contextlib.contextmanager
    def hold(self) -> Iterator[Hold]:
        hold = Hold(self)
        try:
            yield hold
        finally:
            hold.resize(0)


async def load(
    raw: bytes | bytearray, max_values: int, *, constants: bool = False
) -> tuple[Any, int]:
    """The value of a JSON text of an agent, and its count of values. Raise
    ``BodyError``. The caller has the turn (``Bodies.turn``)."""
    refuse = None if constants else json_text.refuse_constant
    try:
        if len(raw) <= INLINE_BYTES:
            return json_text.loads_counted(raw, max_values, refuse)
        return await asyncio.to_thread(json_text.loads_counted, raw, max_values, refuse)
    except json_text.JsonLimitError as err:
        raise BodyError("bad_request", str(err)) from None
    except ValueError:
        raise BodyError("bad_request", "the body is not JSON") from None


async def dump_size(raw: bytes | bytearray, count: int) -> int:
    """``json_text.dump_size``, in a worker thread for a large text."""
    if len(raw) <= INLINE_BYTES:
        return json_text.dump_size(raw, count)
    return await asyncio.to_thread(json_text.dump_size, raw, count)


BODIES: Final = web.AppKey("bodies", Bodies)
MODEL_BODIES: Final = web.AppKey("model_bodies", Bodies)
HOLD: Final = web.RequestKey("hold", Hold)


def packed(request: web.Request) -> bool:
    """True when the body has a content encoding. aiohttp unpacks it. With
    more than one header, aiohttp uses the last one, so each one counts."""
    return any(
        part.strip().lower() != "identity"
        for value in request.headers.getall("Content-Encoding", ())
        for part in value.split(",")
    )


async def read_body(request: web.Request, hold: Hold, max_bytes: int) -> bytearray:
    """The body of a channel request. ``hold`` counts its bytes.

    It does not use ``request.read``: that function keeps the body until the
    request ends."""
    too_large = BodyError(
        "too_large", f"the request body is above {max_bytes // MIB} MiB"
    )
    if (request.content_length or 0) > max_bytes:
        raise too_large
    body = bytearray()
    request.content.set_read_chunk_size(READ_BYTES)
    try:
        while chunk := await request.content.readany():
            if len(body) + len(chunk) > max_bytes:
                raise too_large
            hold.resize(len(body) + len(chunk))
            body += chunk
    except (
        aiohttp.ClientPayloadError,
        web.RequestPayloadError,
        HttpProcessingError,
    ) as err:
        msg = f"the body does not unpack: {type(err).__name__}"
        raise BodyError("bad_request", msg) from None
    return body


async def read_json(request: web.Request) -> Any:
    """The JSON body of each channel path that is not a model path and not a
    trace path. Raise ``BodyError``; the channel server makes a hagent error
    of it. An empty body is not JSON."""
    hold = request[HOLD]
    raw = await read_body(request, hold, MAX_COMMAND_BYTES)
    return await hold.parse(raw, constants=True)
