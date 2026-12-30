"""The JSON bodies of one machine agent: one reader with limits for all
channel paths (design-machine sections 6 and 18.6).

The agent is untrusted. The size of a body does not limit the memory of its
values: 2 MiB of empty lists needs about 80 MiB of Python objects. So the
reader of this module:

1. reads the body in parts and counts each part as held bytes of the agent;
2. counts the values and the depth of the JSON before the parse;
3. parses one body of an agent at a time. The JSON worker reads a large body
   of a model call (``json_worker``), and a thread each other large body;
4. counts the parsed value as held bytes until the request ends.

``Bodies`` is one count of one agent. Each agent has one for its model calls
and one for all other requests. The traces and the answers of the ``mcp`` port
have their own counts. ``Share`` is the sum of all counts of one agent, and
half of the total is its limit: one agent cannot take the memory of the others.
``Total`` is the count of all agents together, and the turn of the app to
parse.

A request past a limit gets ``rate_limited``. A request that is alone in a
count always fits that count, so no legitimate body gets a refusal for ever.
The open HA WebSockets of the same agent do not change this: they stay open, so
the agent cannot wait for their end. A small request (``SMALL_BYTES``) always
fits the share and the total. So a hostile agent cannot stop the small requests
of the other agents, and large open model calls do not stop the HA calls of
their agent.

Each refusal is a ``BodyError``. Each path puts it into its own error shape
(design-machine section 4).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import mmap
import weakref
from collections.abc import AsyncIterable, AsyncIterator, Iterator
from typing import Any, Final

import aiohttp
from aiohttp import web
from aiohttp.http_exceptions import HttpProcessingError

from hagent_app import json_body, json_text
from hagent_app.json_body import BodyRefusedError, InlineBody, ModelBody
from hagent_app.json_media import Family
from hagent_app.machine.json_worker import JsonWorker

MIB = 1024 * 1024
# The largest body of a model call.
MAX_BODY_BYTES = 32 * MIB
# The largest answer to a decision call. 400 questions with 255 choices each need
# about 5 MiB beside the texts of the choices, and the context window of the model
# limits these texts.
MAX_ANSWER_BYTES = 16 * MIB
# A body or a WebSocket command of each other path. HA Core has the same
# limit for a WebSocket message.
MAX_COMMAND_BYTES = 4 * MIB
MAX_COMMAND_VALUES = 100_000
# The bytes that the requests of all agents hold together: the largest default
# of ``machine.held_mib`` (``config.default_held_mib``).
MAX_TOTAL_BYTES = 512 * MIB
# The parts of the total: the sum of all counts of one agent, its model calls,
# and each other count of it. With 512 MiB, half is enough for the largest model
# call: 32 MiB of text, and 16 bytes for each of 1,000,000 values, is 48 MiB
# (``json_text.dump_size``).
SHARE_PART = 2
MODEL_PART = 2
OTHER_PART = 4
# The longest wait for the next part of a body. The bytes of an upload count
# until it ends, so an upload that stops must end.
IDLE_SECONDS = 30.0
# A request that holds at most this always fits the share and the total. The
# 256 open requests of one agent can pass them by 16 MiB in this way.
SMALL_BYTES = 64 * 1024
# The memory of one parsed value (measured: 80 to 130 bytes), and the most
# bytes of memory for one byte of text (a string with one emoji needs 4
# bytes for each character).
VALUE_BYTES = 130
TEXT_FACTOR = 4
# The part of a body that aiohttp reads or unpacks at a time.
READ_BYTES = 256 * 1024
# A larger body goes into a map (``read_body``). Up to 4 MiB, a ``bytearray``
# is faster (0.1 ms and not 2.5 ms), and no command is larger. The move of 4 MiB
# into the map needs 3 ms, and the move of 8 MiB needs 6 ms (measured).
GROW_BYTES = 4 * MIB
# A text of at most this size parses in the app. The worst one, with empty lists,
# stops the event loop for 3 ms (measured). The JSON worker would add 0.3 ms to
# each small request.
INLINE_BYTES = 16 * 1024


class BodyError(Exception):
    """The channel refuses a body. ``code`` is ``bad_request``,
    ``too_large`` or ``rate_limited`` (design-machine section 4.2). For an answer
    of a provider, it is ``too_large`` or ``upstream_error``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class Hold:
    """The held bytes of one request or one WebSocket command. With
    ``reserve``, the bytes of an open WebSocket connection."""

    def __init__(self, bodies: Bodies, *, reserve: bool = False) -> None:
        self._bodies = bodies
        self._reserve = reserve
        self.size = 0

    @property
    def worker(self) -> JsonWorker:
        return self._bodies.total.worker

    def resize(self, size: int) -> None:
        """Hold ``size`` bytes from now. Raise ``BodyError`` when the agent
        or all agents then hold too much."""
        bodies, share, total = self._bodies, self._bodies.share, self._bodies.total
        others, own = bodies.held - self.size, share.held - self.size
        rest = total.held - self.size
        if size > self.size:
            # What the agent holds when the request is alone.
            idle = 0 if self._reserve else share.reserved
            large = size > SMALL_BYTES
            if (others and others + size > bodies.limit) or (
                large and own > idle and own + size > share.limit
            ):
                msg = "the open requests of the agent hold too much memory"
                raise BodyError("rate_limited", msg)
            if large and rest > idle and rest + size > total.limit:
                msg = "the open requests of all agents hold too much memory"
                raise BodyError("rate_limited", msg)
        bodies.held, share.held = others + size, own + size
        total.held = rest + size
        if self._reserve:
            share.reserved += size - self.size
        self.size = size

    async def parse(self, raw: json_text.Raw, *, constants: bool = False) -> Any:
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
        # The worker for the large model bodies. The lock is its line too.
        self.worker = JsonWorker()
        # A share lives as long as a count of its agent.
        self._shares: weakref.WeakValueDictionary[str, Share] = (
            weakref.WeakValueDictionary()
        )

    def share(self, agent_id: str) -> Share:
        """The one share of ``agent_id``."""
        found = self._shares.get(agent_id)
        if found is None:
            found = self._shares[agent_id] = Share(self)
        return found


class Share:
    """The sum of all counts of one agent. ``reserved`` is the part of its
    open WebSocket connections."""

    def __init__(self, total: Total) -> None:
        self.total = total
        self.held = 0
        self.reserved = 0

    @property
    def limit(self) -> int:
        return self.total.limit // SHARE_PART


class Bodies:
    """One count of held bytes of an agent, and its turn to parse. The default
    limit is a quarter of the total. Without ``share``, the count stands alone
    (tests)."""

    def __init__(self, share: Share | None = None, limit: int | None = None) -> None:
        self.share = share or Share(Total())
        self.total = self.share.total
        self.limit = self.total.limit // OTHER_PART if limit is None else limit
        self.held = 0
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
    def hold(self, *, reserve: bool = False) -> Iterator[Hold]:
        hold = Hold(self, reserve=reserve)
        try:
            yield hold
        finally:
            hold.resize(0)


async def load(
    raw: json_text.Raw, max_values: int, *, constants: bool = False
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


async def open_model_body(
    worker: JsonWorker, raw: json_text.Raw, family: Family
) -> ModelBody:
    """The parsed body of a model call. Raise ``BodyError``. The caller has the
    turn (``Bodies.turn``)."""
    try:
        if len(raw) <= INLINE_BYTES:
            return InlineBody(raw, family)
        return await worker.read(raw, family)
    except BodyRefusedError as err:
        raise BodyError("bad_request", str(err)) from None


async def read_answer(
    parts: AsyncIterable[bytes], hold: Hold, bodies: Bodies
) -> tuple[bytearray, Any]:
    """The whole answer of a provider in ``parts``, and its field ``usage`` (or
    ``None``). ``hold`` counts the answer next to what it holds now. Raise
    ``BodyError``: the provider did the call, so no code of it makes an SDK send the
    call again."""
    before = hold.size
    raw = bytearray()
    paid = "The provider did the call, and it has a cost"
    async for part in parts:
        if len(raw) + len(part) > MAX_ANSWER_BYTES:
            msg = f"the answer is above {MAX_ANSWER_BYTES // MIB} MiB. {paid}"
            raise BodyError("too_large", msg)
        raw += part
        try:
            hold.resize(before + len(raw))
        except BodyError as err:
            msg = f"no memory for the answer: {err.message}. {paid}"
            raise BodyError("too_large", msg) from None
    async with bodies.turn(len(raw)):
        view = memoryview(raw)
        if len(raw) <= INLINE_BYTES:
            status, found = json_body.answer(view)
        else:
            try:
                (found,) = await hold.worker.run(json_body.answer, view)
                status = json_body.OK
            except BodyRefusedError as err:
                status, found = json_body.REFUSED, str(err)
    if status != json_body.OK:
        raise BodyError("upstream_error", f"the provider reply has a fault: {found}")
    return raw, json.loads(found)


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


async def read_body(
    request: web.Request, hold: Hold, max_bytes: int
) -> bytearray | memoryview:
    """The body of a channel request. ``hold`` counts its bytes.

    A large body goes into a map of ``max_bytes``. The kernel gives a page only
    for written bytes. A ``bytearray`` above about 28 MiB copies itself when it
    grows, and that stopped the event loop for up to 52 ms.

    It does not use ``request.read``: that function keeps the body until the
    request ends. A body with no new part for ``IDLE_SECONDS`` is a
    ``bad_request``: an SDK sends a request again after a 408."""
    too_large = BodyError(
        "too_large", f"the request body is above {max_bytes // MIB} MiB"
    )
    if (request.content_length or 0) > max_bytes:
        raise too_large
    body: bytearray | memoryview = bytearray()
    size = 0
    request.content.set_read_chunk_size(READ_BYTES)
    try:
        while True:
            async with asyncio.timeout(IDLE_SECONDS):
                chunk = await request.content.readany()
            if not chunk:
                break
            end = size + len(chunk)
            if end > max_bytes:
                raise too_large
            hold.resize(end)
            if isinstance(body, bytearray) and end > GROW_BYTES:
                large = memoryview(mmap.mmap(-1, max_bytes))
                large[:size] = body
                body = large
            if isinstance(body, bytearray):
                body += chunk
            else:
                body[size:end] = chunk
            size = end
    except (
        aiohttp.ClientPayloadError,
        web.RequestPayloadError,
        HttpProcessingError,
    ) as err:
        msg = f"the body does not unpack: {type(err).__name__}"
        raise BodyError("bad_request", msg) from None
    except TimeoutError:
        msg = f"no new part of the body arrived for {IDLE_SECONDS:g} s"
        raise BodyError("bad_request", msg) from None
    return body if isinstance(body, bytearray) else body[:size].toreadonly()


async def read_json(request: web.Request) -> Any:
    """The JSON body of each channel path that is not a model path and not a
    trace path. Raise ``BodyError``; the channel server makes a hagent error
    of it. An empty body is not JSON."""
    hold = request[HOLD]
    raw = await read_body(request, hold, MAX_COMMAND_BYTES)
    return await hold.parse(raw, constants=True)
