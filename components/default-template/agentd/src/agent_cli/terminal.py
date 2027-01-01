"""stdin and stdout of the agent, as text or as JSON lines.

As text, stdout has only the answers that go there. In a terminal, a person also sees
the steps and the answers that go to another place. With ``--json``, stdout has each
event (``record``), and nothing else.

A thread writes, so a reader that takes nothing never stops the agent. The turn waits
for its reader (``drain``), but never without a limit. After it, the reader counts as
gone, and only the work that needs stdout ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import queue
import select
import sys
import threading
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from typing import Any, BinaryIO, TextIO

from agent_cli.journal import log_cause
from agent_cli.record import Event, Listener
from agent_cli.status import Source

log = logging.getLogger(__name__)

# The bytes of one line, and of the prompt that is all of stdin.
MAX_LINE = 1 << 20


class Front(Listener):
    """Writes for the person or the program that started the agent. ``gone`` is true
    after a write failed: nobody reads stdout now."""

    def __init__(
        self, out: TextIO, *, json_lines: bool = False, terminal: bool = False
    ) -> None:
        self._out = out
        self.json_lines = json_lines
        self._terminal = terminal and not json_lines
        self.gone = False
        self._on_gone: Callable[[], None] = lambda: None
        self._lock = threading.Lock()
        # The texts, and a call after the ones before it.
        self._queue: queue.SimpleQueue[str | Callable[[], None]] = queue.SimpleQueue()
        self._writer: threading.Thread | None = None

    def watch(self, on_gone: Callable[[], None]) -> None:
        """Call ``on_gone`` when nobody reads stdout any more, also while nothing goes
        there. The call can come from another thread."""
        self._on_gone = on_gone
        if self.gone:
            on_gone()
            return
        try:
            number = self._out.fileno()
        except (OSError, ValueError):
            return
        threading.Thread(target=self._look, args=(number,), daemon=True).start()

    def _look(self, number: int) -> None:
        poll = select.poll()
        # With no event to wait for, only the end of the reader wakes it.
        poll.register(number, 0)
        poll.poll()
        self._lose("nobody reads it")

    def _lose(self, why: str) -> None:
        with self._lock:
            if self.gone:
                return
            self.gone = True
        log.warning("cannot write to stdout: %s", why)
        self._on_gone()

    def _write(self, text: str) -> None:
        if self.gone:
            return
        if self._writer is None:
            self._writer = threading.Thread(target=self._write_all, daemon=True)
            self._writer.start()
        self._queue.put(text)

    def _write_all(self) -> None:
        """The one writer. A reader that takes nothing blocks only this thread."""
        while True:
            found = self._queue.get()
            if not isinstance(found, str):
                found()
            elif not self.gone:
                try:
                    self._out.write(f"{found}\n")
                    self._out.flush()
                except (OSError, ValueError) as err:
                    self._lose(type(err).__name__)

    @property
    def unread(self) -> int:
        """The lines that the reader did not take yet."""
        return self._queue.qsize()

    async def drain(self, seconds: float) -> None:
        """Wait until the reader has everything. After ``seconds``, the reader counts
        as gone."""
        if self.gone or self._writer is None:
            return
        loop = asyncio.get_running_loop()
        done = loop.create_future()

        def tell() -> None:
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(_finish, done)

        self._queue.put(tell)
        try:
            async with asyncio.timeout(seconds):
                await done
        except TimeoutError:
            self._lose("its reader takes nothing")

    def event(self, event: Event) -> None:
        if self.json_lines:
            # A name of a file can have half of a surrogate pair.
            text = json.dumps(event, ensure_ascii=False, default=str)
            self._write(text.encode(errors="replace").decode())
        elif self._terminal:
            self._show(event)

    def _show(self, event: Event) -> None:
        if event["type"] == "tool_call":
            arguments = event.get("arguments")
            command = (
                arguments.get("command") if isinstance(arguments, Mapping) else None
            )
            first = str(command or event.get("name") or "").strip().splitlines()[:1]
            self._write(f"· {' '.join(first)}")
        elif event["type"] == "turn_finished":
            self._sent(event)
        elif event["type"] == "turn_failed" and event.get("destination") != "stdout":
            # The chat can have texts from before the failure.
            self._sent(event)
            self._write(f"[failed] {event.get('reason')}")

    def _sent(self, event: Event) -> None:
        place = event.get("destination")
        if place not in {None, "stdout"} and event.get("answer"):
            self._write(f"[to {place}]\n{event['answer']}")

    @staticmethod
    def note(text: str) -> None:
        """A line for the person. It goes to stderr, so stdout has only the answers."""
        with contextlib.suppress(OSError, ValueError):
            print(f"agent-cli: {text}", file=sys.stderr, flush=True)

    def answer(self, text: str) -> None:
        """An answer for stdout. With ``--json``, the end of the turn has it."""
        if not self.json_lines:
            self._write(text)


@dataclass(frozen=True, slots=True)
class Prompt:
    text: str


@dataclass(frozen=True, slots=True)
class Stop:
    """End the turn that runs now."""


class InputError(ValueError):
    """A line of stdin that is no command."""


def parse_line(line: str, *, json_lines: bool) -> Prompt | Stop | None:
    """The command in one line of stdin. ``None``: nothing to do."""
    if not line.strip():
        return None
    if not json_lines:
        return Prompt(line.strip())
    try:
        found: Any = json.loads(line)
    except ValueError:
        msg = "the line is no JSON"
        raise InputError(msg) from None
    except RecursionError:
        msg = "the line has too many levels"
        raise InputError(msg) from None
    kind = found.get("type") if isinstance(found, dict) else None
    if kind == "stop":
        return Stop()
    if kind == "prompt":
        text = found.get("text")
        if isinstance(text, str) and text.strip():
            return Prompt(text)
        msg = "a prompt needs a text"
        raise InputError(msg)
    msg = 'the type must be "prompt" or "stop"'
    raise InputError(msg)


async def lines_of(file: Source | None = None) -> AsyncIterator[str | InputError]:
    """The lines of stdin. The read waits in a thread of its own, which never stops the
    end of the program. It reads no further than the program works."""
    source = file or sys.stdin.buffer
    loop = asyncio.get_running_loop()
    lines: asyncio.Queue[str | InputError | None] = asyncio.Queue(1)

    def put(found: str | InputError | None) -> None:
        asyncio.run_coroutine_threadsafe(lines.put(found), loop).result()

    def read() -> None:
        try:
            while line := source.readline(MAX_LINE + 1):
                if len(line) <= MAX_LINE or line.endswith(b"\n"):
                    put(line.decode(errors="replace"))
                    continue
                while (rest := source.readline(MAX_LINE)) and rest[-1:] != b"\n":
                    pass
                put(InputError(f"the line is longer than {MAX_LINE} bytes"))
        except (OSError, ValueError) as err:
            log.warning("cannot read stdin: %s", log_cause(err))
        finally:
            put(None)

    threading.Thread(target=read, daemon=True).start()
    while (line := await lines.get()) is not None:
        yield line


def whole_prompt(file: BinaryIO | None = None) -> str:
    """The prompt that is all of stdin."""
    text = (file or sys.stdin.buffer).read(MAX_LINE + 1)
    if len(text) > MAX_LINE:
        msg = f"the prompt is longer than {MAX_LINE} bytes"
        raise InputError(msg)
    if not text.strip():
        msg = "stdin has no prompt"
        raise InputError(msg)
    return text.decode(errors="replace")


def _finish(done: asyncio.Future[None]) -> None:
    if not done.done():
        done.set_result(None)
