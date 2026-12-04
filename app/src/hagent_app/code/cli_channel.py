"""The channel of the commands of a code turn (TASK-84, design-code-first
9.5 and 10.4).

A command of the ``run_command`` tool runs in a new sandbox process in
place on the tree (``code/test_runs.py``). The ``hagent`` command-line
program and the client library in that process call the app through the
**channel of the command**:

- The app makes a ``SOCK_SEQPACKET`` socket pair for each command. The
  command inherits one end, the **control socket**, with the same number in
  each process (``CHANNEL_ENV``). The app closes both ends when the command
  ends.
- The seccomp filter of the sandbox refuses ``connect``, ``bind``,
  ``listen`` and ``accept`` on each socket, Unix sockets too. It allows a
  stream socket pair (``socketpair(AF_UNIX, SOCK_STREAM)``) and
  ``sendmsg``. So each process makes its own stream socket pair and sends
  one end to the app over the control socket (``SCM_RIGHTS``). The app then
  serves that stream. Each process has its own stream, so the frames of
  two processes never mix. The sandbox keeps its own network namespace,
  and the filter stays as it is: the channel is the only way out.
- The app checks each received descriptor: one descriptor in each message,
  a Unix stream socket, else the app closes it. A message without exactly
  one descriptor is a bad message: the app skips it and serves the next
  message. The app holds the other end of the control socket until the
  command ends, so a read of 0 bytes is the end of the stream only when the
  socket also reports a hang-up. Else it is an empty message.
- The app serves at most ``MAX_OPEN_CONNECTIONS`` streams of a command at
  the same time. A stream above that cap waits in a queue of at most
  ``MAX_WAITING`` streams, for at most ``WAIT_SECONDS``. A stream above the
  queue, or past its wait, gets one ``call_result`` frame with the error
  ``channel_busy`` (sequence number 0), and then the app closes it. The
  call of that stream never ran, so the client tries it again. The calls
  of a command run one at a time (``CliCalls``), so the queue costs no
  throughput. The app does not count the streams in all: the call limit
  ``worker.tool_calls`` counts the calls of the command.
- Each frame is a 4-byte big-endian length and UTF-8 JSON, as on the
  channel of a worker (``code/channel.py``). The app reads the length first
  and checks it against the frame limit. A frame holds a sequence number,
  the tool name, the arguments and the ``live`` flag, and nothing else. The
  agent, the turn and the mode come from the control socket: the app made
  it for one command of one turn.
- Each call goes through the tool executor (``CliCalls``) with the origin
  ``code``. So each call has an audit row, and a call that needs approval
  fails with ``approval_required``. The audit request of each call holds
  ``live``: the choice of the process (``ToolContext.live``).
- Without ``live`` a call is a dry run: reads and LLM calls run, and each
  write is only recorded (``ToolContext.record_own``). The audit row of a
  recorded write has the status ``dry_run``. With ``live`` a write is real,
  under the normal checks. The mode of the agent caps ``live`` (fail
  closed, ``CodeCalls.shadow_now``): in shadow mode the app records the
  write with ``live`` too, and the reply is the result of a live write
  (TASK-146). Only a write without ``live`` gets a ``dry_run`` reply.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import select
import socket
import stat
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter

from hagent_app.code.channel import CallFrame, FrameError, call_result, read_frame

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent
    from hagent_app.code.calls import CodeCalls
    from hagent_app.code.conversation import ConversationTools
    from hagent_app.tools.base import ToolResult
    from hagent_app.tools.conversation_tools import TurnServices

_LOG = logging.getLogger(__name__)

# The variable that names the control socket in the sandbox: a descriptor
# number.
CHANNEL_ENV = "HAGENT_CHANNEL_FD"
# The most streams of one command that the app serves at the same time.
MAX_OPEN_CONNECTIONS = 8
# The most streams of one command that wait for a free place, and the
# longest wait of one stream in seconds. A long-lived process keeps its
# stream, so a wait has an end: the stream then gets ``channel_busy``.
MAX_WAITING = 64
WAIT_SECONDS = 10.0
# The error code of a stream that the app does not serve.
BUSY = "channel_busy"
# The most descriptors that one control message can carry before the app
# sees a truncated message.
_MAX_FDS = 4


class CliCallFrame(CallFrame):
    """One call of the ``hagent`` program or of the client library in a
    command. ``live`` asks for real writes. The frame has no agent, turn or
    mode field (``extra="forbid"``)."""

    live: bool = False


_CLI_FRAMES: TypeAdapter[CliCallFrame] = TypeAdapter(CliCallFrame)

type CallHandler = Callable[[CliCallFrame], Awaitable[dict[str, Any]]]


@dataclass(slots=True)
class CliCalls:
    """The call handler of one command.

    ``calls`` is the handler of the calls from code (``CodeCalls``) with the
    executor of ``for_code`` and the CLI tools of the turn. It counts the
    calls of the command toward ``worker.tool_calls`` and
    ``worker.model_calls``. ``services`` are the services of the turn, for
    the CLI tools of the turn (``logs.*`` and ``code.test_invoke``). The
    calls run one at a time.
    """

    calls: CodeCalls
    services: TurnServices | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def __call__(self, frame: CliCallFrame) -> dict[str, Any]:
        """Run one call. Return the JSON form of the tool result."""
        result = await self.run(frame.tool, frame.args, live=frame.live)
        if not frame.live and result.ok and result.recorded is not None:
            # A dry run of the command: the reply says so, as the reply of a
            # test invocation does. A write with live in shadow mode gets
            # the result of a live write (TASK-146).
            return {
                "ok": True,
                "data": {"dry_run": True, "request": dict(result.recorded)},
            }
        return result.to_data()

    async def run(self, tool: str, args: dict[str, Any], *, live: bool) -> ToolResult:
        """Run one call of ``tool`` with ``args``."""
        from hagent_app.tools.conversation_tools import SERVICES  # noqa: PLC0415 - cycle

        async with self._lock:
            # A dry run by default: the executor records each write, also a
            # write to the agent's own private store. With live the call
            # keeps the mode of the agent.
            self.calls.record_own = not live
            self.calls.live = live
            token = SERVICES.set(self.services)
            try:
                return await self.calls.run(tool, args)
            finally:
                SERVICES.reset(token)


def cli_calls(
    tools: ConversationTools,
    agent: Agent,
    turn_id: str,
    services: TurnServices | None,
) -> CliCalls:
    """The call handler of one command of the turn ``turn_id``.

    The executor knows the code tools and the CLI tools of the turn. Its
    would-be writes go back to the command, not into
    ``code_shadow_writes``: a command is no invocation. The calls have the
    mode of the turn, and the current mode is read before each call (fail
    closed). The audit rows have the turn as their invocation.
    """
    from hagent_app.code.calls import CodeCalls  # noqa: PLC0415 - cycle
    from hagent_app.tools.conversation_tools import (  # noqa: PLC0415 - cycle
        CLI_TOOLS,
        MemoryShadow,
    )

    executor = tools.executor.for_code(CLI_TOOLS).with_shadow(MemoryShadow())
    calls = CodeCalls(
        executor,
        agent,
        turn_id,
        "code_turn",
        shadow=tools.shadow,
        shadow_now=tools.shadow_now,
    )
    return CliCalls(calls, services)


def _busy(stream: socket.socket, why: str) -> None:
    """Send the ``channel_busy`` frame on ``stream`` and close it. The frame
    is small, so it fits in the buffer of a new socket: the send does not
    block."""
    frame = call_result(0, {"ok": False, "error": {"code": BUSY, "message": why}})
    with contextlib.suppress(OSError):
        stream.setblocking(False)
        stream.send(frame)
    stream.close()


@dataclass(slots=True)
class _Server:
    handler: CallHandler
    open: int = 0
    closing: bool = False
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    # The streams that a task serves, and the streams that wait for a
    # place with the time at which they came.
    streams: set[socket.socket] = field(default_factory=set)
    waiting: deque[tuple[float, socket.socket]] = field(default_factory=deque)

    def offer(self, stream: socket.socket) -> None:
        """Serve ``stream`` now, or queue it, or refuse it with
        ``channel_busy``."""
        if self.closing:
            stream.close()
        elif self.open < MAX_OPEN_CONNECTIONS:
            self.start(stream)
        elif len(self.waiting) < MAX_WAITING:
            self.waiting.append((time.monotonic(), stream))
            asyncio.get_running_loop().call_later(WAIT_SECONDS + 0.05, self.expire)
        else:
            _busy(stream, "the channel has too many waiting streams")

    def start(self, stream: socket.socket) -> None:
        """Serve one stream in a task of its own."""
        self.open += 1
        self.streams.add(stream)
        task = asyncio.get_running_loop().create_task(self.connection(stream))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def next_waiting(self) -> None:
        """Start the streams that wait, while there is a place. A stream
        that waited longer than ``WAIT_SECONDS`` gets ``channel_busy``."""
        now = time.monotonic()
        while not self.closing and self.waiting and self.open < MAX_OPEN_CONNECTIONS:
            since, stream = self.waiting.popleft()
            if now - since > WAIT_SECONDS:
                _busy(stream, "the stream waited too long for a free place")
                continue
            self.start(stream)

    def expire(self) -> None:
        """Refuse each stream at the head of the queue that waited longer
        than ``WAIT_SECONDS``: all places stay taken, for example by
        long-lived processes."""
        now = time.monotonic()
        while not self.closing and self.waiting:
            since, stream = self.waiting[0]
            if now - since < WAIT_SECONDS:
                return
            self.waiting.popleft()
            _busy(stream, "the stream waited too long for a free place")

    async def connection(self, stream: socket.socket) -> None:
        writer: asyncio.StreamWriter | None = None
        try:
            stream.setblocking(False)
            reader, writer = await asyncio.open_unix_connection(sock=stream)
            await self._serve(reader, writer)
        except OSError:
            return
        finally:
            self.open -= 1
            if writer is not None:
                writer.close()
                with contextlib.suppress(Exception):
                    await writer.wait_closed()
            else:
                stream.close()
            self.streams.discard(stream)
            self.next_waiting()

    async def close(self) -> None:
        """Stop each stream and wait for its task. Close each stream that
        waits, and each stream whose task never started."""
        self.closing = True
        while self.waiting:
            self.waiting.popleft()[1].close()
        for task in list(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.wait(set(self.tasks))
        for stream in list(self.streams):
            stream.close()
        self.streams.clear()

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        while True:
            try:
                frame = await read_frame(reader, _CLI_FRAMES)
            except FrameError as err:
                _LOG.info("a command sent a bad frame: %s", err)
                return
            except OSError:
                return
            if frame is None:
                return
            assert isinstance(frame, CliCallFrame)  # noqa: S101 - the adapter
            try:
                reply = await self.handler(frame)
            except Exception:
                _LOG.exception("a call of a command failed in the app")
                reply = {
                    "ok": False,
                    "error": {
                        "code": "call_failed",
                        "message": "the call failed in the app",
                    },
                }
            try:
                writer.write(call_result(frame.seq, reply))
                await writer.drain()
            except OSError:
                return


def _stream_of(fds: list[int], flags: int) -> socket.socket | None:
    """The stream socket of one control message, or ``None``. The sender is
    untrusted: a message must carry exactly one descriptor, and it must be
    a Unix stream socket. The app closes every other descriptor."""
    if flags & socket.MSG_CTRUNC or len(fds) != 1:
        for fd in fds:
            os.close(fd)
        return None
    fd = fds[0]
    try:
        if not stat.S_ISSOCK(os.fstat(fd).st_mode):
            os.close(fd)
            return None
        sock = socket.socket(fileno=fd)
    except OSError:
        os.close(fd)
        return None
    if sock.family != socket.AF_UNIX or sock.type != socket.SOCK_STREAM:
        sock.close()
        return None
    return sock


@dataclass(slots=True)
class _Control:
    """The app end of the control socket of one command."""

    sock: socket.socket
    server: _Server
    closed: bool = False

    def readable(self) -> None:
        """Take each waiting control message and serve its stream."""
        while not self.closed:
            try:
                data, fds, flags, _ = socket.recv_fds(
                    self.sock,
                    16,
                    _MAX_FDS,
                    socket.MSG_DONTWAIT | socket.MSG_CMSG_CLOEXEC,
                )
            except BlockingIOError:
                return
            except OSError:
                self.stop()
                return
            if not data and not fds and not flags and self._hung_up():
                # The end of the stream: no process holds the control socket.
                self.stop()
                return
            stream = _stream_of(fds, flags)
            if stream is None:
                # A bad message (no descriptor, an empty message, more than
                # one descriptor): skip it, serve the next message.
                continue
            self.server.offer(stream)

    def _hung_up(self) -> bool:
        """True when the other end of the control socket is closed. A read
        of 0 bytes is also an empty message of a process."""
        poll = select.poll()
        poll.register(self.sock.fileno(), select.POLLIN | select.POLLRDHUP)
        return any(
            events & (select.POLLHUP | select.POLLRDHUP) for _, events in poll.poll(0)
        )

    def stop(self) -> None:
        if not self.closed:
            self.closed = True
            asyncio.get_running_loop().remove_reader(self.sock.fileno())


@contextlib.asynccontextmanager
async def open_channel(handler: CallHandler) -> AsyncIterator[int]:
    """Open the channel of one command. Yield the descriptor of the control
    socket for the command (``inherit_fds`` of the launch), with
    ``CHANNEL_ENV``. At the exit, the app closes each stream and both ends
    of the control socket."""
    app_end, run_end = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    app_end.setblocking(False)
    server = _Server(handler)
    control = _Control(app_end, server)
    loop = asyncio.get_running_loop()
    loop.add_reader(app_end.fileno(), control.readable)
    try:
        yield run_end.fileno()
    finally:
        control.stop()
        run_end.close()
        app_end.close()
        await server.close()
