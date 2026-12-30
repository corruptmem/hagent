"""stdin and stdout of the agent, as text or as JSON lines.

As text, stdout has only the answers that go there. In a terminal, a person also sees
the steps and the answers that go to another place. With ``--json``, stdout has each
event (``record``), and nothing else.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sys
import threading
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import IO, Any, TextIO

from agent_cli.record import Event

log = logging.getLogger(__name__)


class Front:
    """Writes for the person or the program that started the agent. ``gone`` is true
    after a write failed: nobody reads stdout now."""

    def __init__(
        self, out: TextIO, *, json_lines: bool = False, terminal: bool = False
    ) -> None:
        self._out = out
        self.json_lines = json_lines
        self._terminal = terminal and not json_lines
        self.gone = False

    def _write(self, text: str) -> None:
        if self.gone:
            return
        try:
            self._out.write(f"{text}\n")
            self._out.flush()
        except (OSError, ValueError) as err:
            log.warning("cannot write to stdout: %s", err)
            self.gone = True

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
            place = event.get("destination")
            if place not in {None, "stdout"} and event.get("answer"):
                self._write(f"[to {place}]\n{event['answer']}")
        elif event["type"] == "turn_failed" and event.get("destination") != "stdout":
            self._write(f"[failed] {event.get('reason')}")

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


async def lines_of(file: IO[str] | None = None) -> AsyncIterator[str]:
    """The lines of stdin. The read waits in a thread of its own, which never stops the
    end of the program."""
    source = file or sys.stdin
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    def read() -> None:
        try:
            for line in source:
                loop.call_soon_threadsafe(queue.put_nowait, line)
        except (OSError, ValueError) as err:
            log.warning("cannot read stdin: %s", err)
        finally:
            loop.call_soon_threadsafe(queue.put_nowait, None)

    threading.Thread(target=read, daemon=True).start()
    while (line := await queue.get()) is not None:
        yield line
