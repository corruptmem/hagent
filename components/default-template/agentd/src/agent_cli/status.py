"""The status of this program for its terminal: OSC 7501, the Program Status Protocol.

A terminal that knows it can show that the agent works, waits, is blocked or is done.
The status is for people. A program reads the JSON lines and the exit code.

The reports go to the terminal itself (``/dev/tty``) and never to stdout. The program
asks first, and reports only after a good answer. The answer comes in the same stream as
the typed text, and nothing can put such text back. So only a session that reads its
prompts there asks: ``Typed`` gives it the text. A command of the shell tool has no
terminal, because the tool starts it in a session of its own.
"""

from __future__ import annotations

import base64
import contextlib
import logging
import os
import re
import select
import sys
import termios
import time
from dataclasses import dataclass
from typing import Protocol

from agent_cli.journal import log_cause

log = logging.getLogger(__name__)

IDLE, WORKING, DONE, BLOCKED, ERROR = "idle", "working", "done", "blocked", "error"
CLEAR = "clear"
APP = "agent-cli"
# The question, and then the question for the attributes of the terminal. Each terminal
# answers the second one, so the program does not wait for one that knows no status.
QUESTION = b"\x1b]7501;?\x1b\\\x1b[c"
# The most that the start of the program waits for the terminal.
ANSWER_SECONDS = 0.5
# The characters of a message. The protocol allows 2048 bytes.
MAX_MESSAGE = 200
_GOOD = re.compile(rb"\x1b\]7501;\s*\?([^\x07\x1b]*)(?:\x1b\\|\x07)")
_ATTRIBUTES = re.compile(rb"\x1b\[\?[0-9;]*c")
_STATES = re.compile(rb"(?:^|:)\s*states\s*=([^:]*)")
# The input modes: whole lines, and the echo of the typed text.
_LINES, _FLAGS, _KEYS = termios.ICANON | termios.ECHO, 3, 6


class Source(Protocol):
    def readline(self, limit: int = -1, /) -> bytes: ...


@dataclass(slots=True)
class Typed:
    """The lines of the terminal ``source``, after the text ``first`` that a person
    typed while the program waited for the answer. ``ended``: the end of the input
    (Ctrl-D) came in this time. A late answer is no text of a person."""

    source: Source
    first: bytes = b""
    ended: bool = False

    def readline(self, limit: int = -1, /) -> bytes:
        line, newline, rest = self.first.partition(b"\n")
        self.first = rest
        line += newline
        if not newline and not self.ended:
            line += _text(self.source.readline(limit))
        return line


class Status:
    """Reports to the terminal with the open file ``number``."""

    def __init__(self, number: int, states: frozenset[str]) -> None:
        self._number = number
        self._states = states
        self._state = CLEAR
        self._last = b""
        self._rest = b""

    def show(self, state: str, message: str = "") -> None:
        """Report ``state``. It never waits for the terminal, and it does nothing while
        another program is in the foreground."""
        if state != CLEAR and state not in self._states:
            state, message = (IDLE if IDLE in self._states else CLEAR), ""
        report = _report(state, message)
        if report == self._last or not in_front(self._number):
            return
        try:
            _, ready, _ = select.select([], [self._number], [], 0)
            if ready:
                data = self._rest + report
                self._rest = data[os.write(self._number, data) :]
                self._state, self._last = state, report
        except OSError as err:
            log.info("cannot write to the terminal: %s", log_cause(err))

    def close(self) -> None:
        """The program ends. Only a result that a person did not see yet stays."""
        if self._state not in {DONE, ERROR, CLEAR}:
            self.show(CLEAR)
        with contextlib.suppress(OSError):
            os.close(self._number)


def of_stdin() -> tuple[Status | None, Source]:
    """The status for the terminal of stdin, and the lines of stdin. No status when the
    terminal does not know it, or when this program is not in the foreground there."""
    source = sys.stdin.buffer
    if not in_front(sys.stdin.fileno()) or os.environ.get("TERM", "dumb") == "dumb":
        return None, source
    try:
        # A new open file: its mode does not change the one of stdin.
        flags = os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK | os.O_CLOEXEC
        number = os.open("/dev/tty", flags)
    except OSError:
        return None, source
    states, typed, ended = ask(number)
    status = Status(number, states) if states else None
    if status is None:
        os.close(number)
    return status, Typed(source, typed, ended)


def in_front(number: int) -> bool:
    """True when ``number`` is the terminal of this program, and this program is in the
    foreground of it."""
    try:
        return os.tcgetpgrp(number) == os.getpgrp()
    except OSError:
        return False


def ask(
    number: int, seconds: float = ANSWER_SECONDS
) -> tuple[frozenset[str], bytes, bool]:
    """Ask the terminal for the states that it shows; none: it does not know the
    protocol. With them come the text that a person typed until then, and if they ended
    the input."""
    got = b""
    try:
        old = termios.tcgetattr(number)
        new = termios.tcgetattr(number)
        # The answer has no end of a line, and the terminal must not show it. Ctrl-C
        # works on.
        new[_FLAGS] &= ~_LINES
        termios.tcsetattr(number, termios.TCSANOW, new)
        try:
            os.write(number, QUESTION)
            end = time.monotonic() + seconds
            while not _ATTRIBUTES.search(got):
                left = max(end - time.monotonic(), 0)
                if not select.select([number], [], [], left)[0]:
                    break
                # One byte: what comes after the answer stays in the terminal.
                found = os.read(number, 1)
                if not found:
                    break
                got += found
        finally:
            termios.tcsetattr(number, termios.TCSANOW, old)
        typed, ended = _edited(_text(got), old[_KEYS])
        if typed:
            # The terminal did not show it.
            os.write(number, typed)
    except (OSError, termios.error) as err:
        log.info("cannot ask the terminal: %s", log_cause(err))
        return frozenset(), _text(got), False
    return _states(got), typed, ended


def _states(got: bytes) -> frozenset[str]:
    good = _GOOD.search(got)
    if good is None:
        return frozenset()
    named = _STATES.search(good[1])
    if named is None:
        # The protocol fixes the meaning of an answer with no list.
        return frozenset({IDLE, WORKING, DONE, BLOCKED, ERROR})
    names = named[1].decode(errors="replace").split(",")
    return frozenset(name.strip() for name in names) - {"", CLEAR}


def _text(got: bytes) -> bytes:
    """``got`` without the answers of the terminal."""
    return _ATTRIBUTES.sub(b"", _GOOD.sub(b"", got))


def _edited(typed: bytes, keys: list[bytes | int]) -> tuple[bytes, bool]:
    """The typed text after its own keys: erase a character, erase the line, and end the
    input. The terminal does this only for whole lines."""
    text = ""
    # The terminal has a zero for an end that came before the question.
    ends = {_key(keys[termios.VEOF]), "\0"}
    for char in typed.decode(errors="surrogateescape"):
        start = text.rfind("\n") + 1
        if char in ends:
            return text.encode(errors="surrogateescape"), True
        if char == _key(keys[termios.VERASE]):
            text = text[: max(len(text) - 1, start)]
        elif char == _key(keys[termios.VKILL]):
            text = text[:start]
        else:
            text += char
    return text.encode(errors="surrogateescape"), False


def _key(key: bytes | int) -> str:
    return (bytes([key]) if isinstance(key, int) else key).decode("latin-1")


def _report(state: str, message: str) -> bytes:
    pairs = [f"state={state}"]
    if state != CLEAR:
        pairs.append(f"app={APP}")
        # One line with no control characters, or the terminal refuses the report.
        line = "".join(c if c.isprintable() else " " for c in message)
        line = " ".join(line.split())
        if len(line) > MAX_MESSAGE:
            line = line[: MAX_MESSAGE - 1] + "…"
        if line:
            data = line.encode(errors="replace")
            pairs.append(f"msg={base64.b64encode(data).decode()}")
    return f"\x1b]7501;{':'.join(pairs)}\x1b\\".encode()
