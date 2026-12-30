"""The connection of a machine container to the stand-in for Incus: the orders, the
streams of the ports, of the terminal and of the files, and the log. ``runner.py`` uses
it.

Only the standard library: it runs with the Python of the machine.
"""

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import json
import os
import re
import struct
import termios
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from files import Files
from use import Use

CONTROL = "/playground/ctl/ctl.sock"
UNIT = "agentd.service"
JOURNAL_LINES = 20_000
# The app reads this many bytes of a log and no more (``journal.LogLimits``).
READ_BYTES = 1024 * 1024
_LEVEL = re.compile(r"<([0-7])>")
_PRIORITY = {"info": 6, "warning": 4, "err": 3}

type Json = dict[str, Any]


class Host(Protocol):
    """What the orders change: ``runner.Machine``."""

    journal: Journal
    use: Use
    # The process sessions of the open terminals.
    terminals: set[int]

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    def leave(self) -> None: ...


class Journal:
    """The newest lines of the agent, and the answer to the one ``journalctl``
    command that the app runs."""

    def __init__(self) -> None:
        self._boot = os.urandom(16).hex()
        self._number = 0
        self._lines: deque[Json] = deque(maxlen=JOURNAL_LINES)
        self._about: Json | None = None

    def add(self, text: str, unit: str = UNIT) -> Json:
        print(text, flush=True)
        # systemd takes the level out of the start of a line.
        level = _LEVEL.match(text)
        self._number += 1
        line = {
            "__CURSOR": f"s={self._boot};i={self._number:x}",
            "__REALTIME_TIMESTAMP": str(time.time_ns() // 1000),
            "PRIORITY": level[1] if level else "6",
            "_SYSTEMD_UNIT": unit,
            "MESSAGE": text[level.end() :] if level else text,
        }
        self._lines.append(line)
        return line

    def note(self, text: str) -> Json:
        """A line of the playground itself."""
        return self.add(f"playground: {text}", "init.scope")

    def explain(self, text: str) -> None:
        """A note that says what this log does not have. Each first read of the whole
        log has it, also when it is older than the lines of this read."""
        self._about = self.note(text)

    def read(self, command: list[str]) -> tuple[bytes, int]:
        """The output and the exit status of ``command``."""
        priority, count, after, reverse, units = 6, 500, None, False, set[str]()
        # "+" and UNIT= ask for the lines of systemd. This machine has none.
        since = 0
        for part in command[1:]:
            name, _, value = part.partition("=")
            if name == "--priority":
                priority = _PRIORITY[value]
            elif name == "--lines":
                count = int(value.lstrip("+"))
            elif name == "--after-cursor":
                after = value
            elif name == "--since":
                days = int(value.strip("-d"))
                since = (int(time.time()) - days * 86_400) * 1_000_000
            elif name == "--reverse":
                reverse = True
            elif name == "_SYSTEMD_UNIT":
                units.add(value)
        lines = list(self._lines)
        if after is not None:
            boot, _, number = after.partition(";i=")
            if boot != f"s={self._boot}":
                return b"", 1
            place = int(number, 16)
            lines = [e for e in lines if _place(e) > place]
        lines = [
            e
            for e in lines
            if int(e["PRIORITY"]) <= priority
            and int(e["__REALTIME_TIMESTAMP"]) >= since
            and (not units or e["_SYSTEMD_UNIT"] in units)
        ]
        if reverse:
            lines = lines[::-1]
            if self._about is not None and not units and priority >= _PRIORITY["info"]:
                lines = _with(lines, self._about, count)
        return b"".join(map(_line, lines[:count])), 0


def _place(line: Json) -> int:
    return int(line["__CURSOR"].split("=")[2], 16)


def _line(line: Json) -> bytes:
    return json.dumps(line).encode() + b"\n"


def _with(lines: list[Json], about: Json, count: int) -> list[Json]:
    """The lines, the newest first, with ``about`` in the part that the app reads. It
    keeps its place when it is in this part. Else it follows the last line that leaves
    room for it, so the lines that it takes the place of are the oldest ones."""
    newer = [e for e in lines if _place(e) > _place(about)]
    older = [e for e in lines if _place(e) < _place(about)]
    room, taken = READ_BYTES - len(_line(about)), 0
    for line in newer[: count - 1]:
        room -= len(_line(line))
        if room < 0:
            break
        taken += 1
    return [*newer[:taken], about, *newer[taken:], *older]


async def pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Copy one direction, then end it."""
    with contextlib.suppress(OSError):
        while data := await reader.read(65_536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()


async def join(
    one: tuple[asyncio.StreamReader, asyncio.StreamWriter],
    two: tuple[asyncio.StreamReader, asyncio.StreamWriter],
) -> None:
    """Copy both directions until both ended."""
    try:
        await asyncio.gather(pump(one[0], two[1]), pump(two[0], one[1]))
    finally:
        one[1].close()
        two[1].close()


class Commands:
    """The commands of the stand-in on one control connection."""

    def __init__(self, machine: Host, writer: asyncio.StreamWriter) -> None:
        self._machine = machine
        self._writer = writer
        self._running: dict[int, asyncio.subprocess.Process] = {}
        self._screens: dict[int, int] = {}

    async def run(self, order: Json) -> None:
        kinds: dict[str, Callable[[Json], Awaitable[Json]]] = {
            "start": self._start,
            "stop": self._stop,
            "leave": self._leave,
            "connect": self._connect,
            "exec": self._exec,
            "signal": self._signal,
            "resize": self._resize,
            "use": self._use,
            "files": self._files,
        }
        try:
            answer = {"ok": True, **await kinds[order["op"]](order)}
        except Exception as err:  # the stand-in gives it to the app
            answer = {"ok": False, "error": f"{type(err).__name__}: {err}"}
        self._writer.write(json.dumps({"id": order["id"], **answer}).encode() + b"\n")
        with contextlib.suppress(OSError):
            await self._writer.drain()

    async def _start(self, _order: Json) -> Json:
        await self._machine.start()
        return {}

    async def _stop(self, _order: Json) -> Json:
        await self._machine.stop()
        return {}

    async def _leave(self, _order: Json) -> Json:
        self._machine.leave()
        return {}

    @staticmethod
    async def _stream(order: Json) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        reader, writer = await asyncio.open_unix_connection(CONTROL)
        writer.write(json.dumps({"stream": order["stream"]}).encode() + b"\n")
        return reader, writer

    async def _connect(self, order: Json) -> Json:
        """Connect the stand-in to a port of the agent."""
        port = await asyncio.open_connection("127.0.0.1", int(order["port"]))
        await join(port, await self._stream(order))
        return {}

    async def _use(self, _order: Json) -> Json:
        return self._machine.use.now()

    async def _files(self, order: Json) -> Json:
        """Give the stand-in the files of this machine, to read."""
        await Files().serve(*await self._stream(order))
        return {}

    async def _exec(self, order: Json) -> Json:
        command = [str(part) for part in order["command"]]
        reader, writer = await self._stream(order)
        try:
            if order["tty"]:
                return {"return": await self._terminal(order, command, reader, writer)}
            if command[0] != "/usr/bin/journalctl":
                msg = f"the playground does not run {command[0]}"
                raise ValueError(msg)
            output, code = self._machine.journal.read(command)
            writer.write(output)
            await writer.drain()
            return {"return": code}
        finally:
            writer.close()

    async def _terminal(
        self,
        order: Json,
        command: list[str],
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> int:
        """Run ``command`` with a terminal of its own."""
        screen, inner = os.openpty()
        self._size(screen, order)
        loop = asyncio.get_running_loop()
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=str(order.get("cwd") or "/root"),
                env={str(k): str(v) for k, v in order["env"].items()},
                stdin=inner,
                stdout=inner,
                stderr=inner,
                start_new_session=True,
                preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),
            )
        finally:
            os.close(inner)
        ident, session = int(order["id"]), process.pid
        self._running[ident], self._screens[ident] = process, screen
        self._machine.terminals.add(session)
        ended = asyncio.Event()

        def shown() -> None:
            try:
                data = os.read(screen, 65_536)
            except OSError:  # the last program of the terminal ended
                data = b""
            if data:
                writer.write(data)
            else:
                loop.remove_reader(screen)
                ended.set()

        async def typed() -> None:
            while data := await reader.read(65_536):
                while data:
                    data = data[await asyncio.to_thread(os.write, screen, data) :]

        loop.add_reader(screen, shown)
        keys = asyncio.create_task(typed())
        try:
            code = await process.wait()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(1):
                    await ended.wait()
            with contextlib.suppress(OSError):
                await writer.drain()
            return code
        finally:
            keys.cancel()
            loop.remove_reader(screen)
            del self._running[ident], self._screens[ident]
            self._machine.terminals.discard(session)
            os.close(screen)

    @staticmethod
    def _size(screen: int, order: Json) -> None:
        size = struct.pack("HHHH", int(order["rows"]), int(order["cols"]), 0, 0)
        fcntl.ioctl(screen, termios.TIOCSWINSZ, size)

    async def _signal(self, order: Json) -> Json:
        process = self._running.get(int(order["exec"]))
        if process is not None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, int(order["signal"]))
        return {}

    async def _resize(self, order: Json) -> Json:
        screen = self._screens.get(int(order["exec"]))
        if screen is not None:
            self._size(screen, order)
        return {}
