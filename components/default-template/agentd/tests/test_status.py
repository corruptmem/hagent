"""The status for the terminal (OSC 7501), and the text that a person types."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import fcntl
import io
import os
import re
import select
import subprocess
import sys
import termios
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo
from test_agent import SILENT, SPENT, Reply, _prompts, _until, settings
from test_cli import Program, _fails, program
from test_process import LIMIT, PROGRAM

from agent_cli import status, worker
from agent_cli.status import BLOCKED, DONE, ERROR, IDLE, WORKING, Status, Typed, ask

__all__ = ["program", "settings"]

GOOD = b"\x1b]7501;?:states=idle,working,done,blocked,error:kinds=question\x1b\\"
ATTRIBUTES = b"\x1b[?62;22c"
ALL = frozenset({IDLE, WORKING, DONE, BLOCKED, ERROR})
REPORT = re.compile(rb"\x1b\]7501;(state=[^\x1b\x07]*)\x1b\\")


def _reports(data: bytes) -> list[tuple[str, str]]:
    """The state and the message of each report."""
    found = []
    for body in REPORT.findall(data):
        pairs = dict(p.split("=", 1) for p in body.decode().split(":"))
        assert pairs["state"] == "clear" or pairs["app"] == "agent-cli"
        text = base64.b64decode(pairs.get("msg", ""), validate=True).decode()
        found.append((pairs["state"], text))
    return found


class Screen:
    """A terminal. ``answer`` goes to the program when it asks for the status."""

    def __init__(self, answer: bytes = b"") -> None:
        self.master, self.slave = os.openpty()
        self.answer = answer
        self.shown = b""
        self.process: subprocess.Popen[bytes] | None = None
        self.ends = threading.Event()
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self) -> None:
        asked = False
        while not self.ends.is_set():
            if not select.select([self.master], [], [], 0.05)[0]:
                continue
            try:
                self.shown += os.read(self.master, 65536)
            except OSError:
                return
            if not asked and status.QUESTION in self.shown:
                asked = True
                os.write(self.master, self.answer)

    def start(self, *argv: str, folder: Path, **options: Any) -> None:
        def take() -> None:
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        streams = {"stdin": self.slave, "stdout": self.slave, "stderr": self.slave}
        env = {**os.environ, "AGENTD_STATE": str(folder / "state"), "TERM": "xterm"}
        self.process = subprocess.Popen(  # noqa: S603 - the program of this package
            [sys.executable, *argv],
            env=env,
            cwd=folder,
            start_new_session=True,
            preexec_fn=take,  # noqa: PLW1509 - no other thread holds a lock here
            **{**streams, **options},
        )

    def until(self, found: Callable[[], object]) -> None:
        end = time.monotonic() + LIMIT
        while not found():
            assert time.monotonic() < end, self.shown
            time.sleep(0.02)

    def type(self, text: bytes) -> None:
        os.write(self.master, text)

    def states(self) -> list[str]:
        return [state for state, _ in _reports(self.shown)]

    def close(self) -> None:
        if self.process is not None:
            self.process.kill()
            self.process.wait()
        self.ends.set()
        self.thread.join()
        os.close(self.master)
        os.close(self.slave)


@pytest.fixture
def screens() -> Iterator[Callable[[bytes], Screen]]:
    found: list[Screen] = []

    def make(answer: bytes = b"") -> Screen:
        found.append(Screen(answer))
        return found[-1]

    yield make
    for screen in found:
        screen.close()


Screens = Callable[[bytes], Screen]


# ------------------------------------------------------- the question


@pytest.mark.parametrize(
    ("answer", "states", "typed", "ended"),
    [
        (GOOD + ATTRIBUTES, ALL, b"", False),
        (b"\x1b]7501;?\x07" + ATTRIBUTES, ALL, b"", False),
        (b"\x1b]7501;?:new=1:states=idle,working,odd\x1b\\" + ATTRIBUTES, None, b"", 0),
        (ATTRIBUTES, frozenset(), b"", False),
        (b"Hel" + GOOD + b"lo\nnext" + ATTRIBUTES, ALL, b"Hello\nnext", False),
        (b"caf\xc3\xa9\x7fe" + ATTRIBUTES, frozenset(), b"cafe", False),
        (b"one\ntwo\x15three" + GOOD + ATTRIBUTES, ALL, b"one\nthree", False),
        (b"one\n\x7f\x7fx" + GOOD + ATTRIBUTES, ALL, b"one\nx", False),
        (b"bye\n\x04" + GOOD + ATTRIBUTES, ALL, b"bye\n", True),
    ],
)
def test_the_answer_and_the_typed_text(
    screens: Screens,
    answer: bytes,
    states: frozenset[str] | None,
    typed: bytes,
    ended: int,
) -> None:
    screen = screens(answer)
    before = termios.tcgetattr(screen.slave)
    if states is None:
        states = frozenset({IDLE, WORKING, "odd"})
    assert ask(screen.slave, 20) == (states, typed, bool(ended))
    assert termios.tcgetattr(screen.slave) == before
    screen.until(lambda: screen.shown.endswith(typed.replace(b"\n", b"\r\n")))


def test_text_from_before_the_question_and_after_the_answer_stays(
    screens: Screens,
) -> None:
    screen = screens(GOOD + ATTRIBUTES + b"three\n")
    screen.type(b"one\ntw")
    states, typed, ended = ask(screen.slave, 20)
    assert (states, typed, ended) == (ALL, b"one\ntw", False)
    with os.fdopen(os.dup(screen.slave), "rb") as file:
        lines = Typed(file, typed)
        assert [lines.readline(), lines.readline()] == [b"one\n", b"twthree\n"]


def test_a_terminal_with_no_answer_costs_a_short_time(screens: Screens) -> None:
    screen = screens(b"")
    screen.type(b"Hi")
    started = time.monotonic()
    assert ask(screen.slave, 0.2) == (frozenset(), b"Hi", False)
    assert 0.2 <= time.monotonic() - started < 5


def test_a_late_answer_is_no_text_of_a_person() -> None:
    late = Typed(io.BytesIO(GOOD + b"Hello\n" + ATTRIBUTES + b"you\n"))
    assert [late.readline(), late.readline()] == [b"Hello\n", b"you\n"]


def test_the_end_of_the_input_comes_after_the_typed_text() -> None:
    lines = Typed(io.BytesIO(b"never\n"), b"one\ntwo", ended=True)
    assert [lines.readline() for _ in range(3)] == [b"one\n", b"two", b""]


# --------------------------------------------------------- the reports


def test_a_report_is_one_clean_line(
    screens: Screens, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(status, "in_front", lambda _: True)
    screen = screens(b"")
    shows = Status(os.dup(screen.slave), ALL)
    evil = "a\x1b]0;x\x07\nb\u202e" + "é" * 400
    shows.show(WORKING, evil)
    shows.show(WORKING, evil)
    screen.until(lambda: len(screen.states()) == 1)
    ((_, text),) = _reports(screen.shown)
    assert text.startswith("a ]0;x b é")
    assert text.isprintable()
    assert len(text) == status.MAX_MESSAGE
    # The record of the terminal must not stay after the end of the program.
    shows.close()
    screen.until(lambda: screen.states() == [WORKING, "clear"])


@pytest.mark.parametrize("last", [DONE, ERROR])
def test_a_result_stays_after_the_end(
    screens: Screens, monkeypatch: pytest.MonkeyPatch, last: str
) -> None:
    monkeypatch.setattr(status, "in_front", lambda _: True)
    screen = screens(b"")
    shows = Status(os.dup(screen.slave), ALL)
    shows.show(last)
    shows.close()
    screen.until(lambda: screen.states() == [last])


def test_a_state_that_the_terminal_does_not_know(
    screens: Screens, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(status, "in_front", lambda _: True)
    screen = screens(b"")
    shows = Status(os.dup(screen.slave), frozenset({IDLE, WORKING}))
    shows.show(WORKING, "Works")
    shows.show(BLOCKED, "No budget")
    screen.until(lambda: _reports(screen.shown) == [(WORKING, "Works"), (IDLE, "")])


def test_a_terminal_that_takes_nothing_does_not_stop_the_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(status, "in_front", lambda _: True)
    master, slave = os.openpty()
    os.set_blocking(slave, False)
    shows = Status(slave, ALL)
    started = time.monotonic()
    for number in range(2000):
        shows.show(WORKING, f"{number} " + "x" * 100)
    assert time.monotonic() - started < 10
    # What arrived has no broken report before its end.
    data = os.read(master, 1 << 20)
    assert REPORT.sub(b"", data).count(b"\x1b]7501") <= 1
    shows.close()
    os.close(master)


BACKGROUND = """
import os, sys, time
from agent_cli import status
if os.fork() == 0:
    os.setpgid(0, 0)
    found, _ = status.of_stdin()
    shows = status.Status(os.open("/dev/tty", os.O_RDWR), frozenset({"working"}))
    shows.show("working", "hidden")
    os.write(1, b"none" if found is None else b"found")
    os._exit(0)
os.wait()
"""


def test_a_program_in_the_background_shows_nothing(
    screens: Screens, tmp_path: Path
) -> None:
    screen = screens(GOOD + ATTRIBUTES)
    screen.start("-c", BACKGROUND, folder=tmp_path)
    screen.until(lambda: screen.shown)
    assert screen.shown == b"none"


# --------------------------------------------------------- the program


def test_a_session_in_a_terminal(screens: Screens, tmp_path: Path) -> None:
    """stdout is a pipe, so its reader must not get a byte of the protocol."""
    screen = screens(b"Hel" + GOOD + ATTRIBUTES + b"lo\n")
    screen.start(str(PROGRAM), "echo", "", folder=tmp_path, stdout=subprocess.PIPE)
    screen.until(lambda: DONE in screen.states())
    assert screen.states() == [IDLE, WORKING, DONE]
    screen.type(b"Again\n")
    screen.until(lambda: screen.states().count(DONE) == 2)
    screen.type(b"\x04")
    assert screen.process is not None
    assert screen.process.stdout is not None
    out = screen.process.stdout.read()
    assert screen.process.wait(LIMIT) == 0
    assert out == b"You said: Hello\nYou said: Again\n"
    assert screen.states()[-1] == DONE


@pytest.mark.parametrize("argv", [("--no-tty",), ("--one", "--prompt", "Hi")])
def test_a_run_that_does_not_ask(
    screens: Screens, tmp_path: Path, argv: tuple[str, ...]
) -> None:
    """With ``--one``, nobody could give the typed text back."""
    screen = screens(GOOD + ATTRIBUTES)
    screen.type(b"Hi\n")
    screen.start(str(PROGRAM), "tty", "", *argv, folder=tmp_path)
    # The command of the shell tool looks for the terminal of its parent.
    screen.until(lambda: b"the command has no terminal" in screen.shown)
    assert b"\x1b" not in screen.shown


# ---------------------------------------------------------- the states


class Seen(Status):
    def __init__(self) -> None:
        self.states: list[str] = []
        self.texts: list[str] = []

    def show(self, state: str, message: str = "") -> None:
        if not self.states or (self.states[-1], self.texts[-1]) != (state, message):
            self.states.append(state)
            self.texts.append(message)

    def close(self) -> None:
        """Nothing is open."""


async def test_the_states_of_the_prompts(program: Program) -> None:
    program.status = seen = Seen()

    def script(messages: list[ModelMessage], info: AgentInfo) -> Reply:
        if "Fail" in _prompts(messages)[-1]:
            return _fails(messages, info)
        return "Hello."

    assert await program.run(script=script, stdin=["One", "Fail", "Two"]) == 0
    assert seen.states == [IDLE, WORKING, DONE, WORKING, ERROR, WORKING, DONE]
    # A terminal can show the text to others: it has nothing of the prompt.
    assert not any("One" in text or "Hello" in text for text in seen.texts)
    assert seen.texts[4]


async def test_a_stopped_prompt_is_at_rest(program: Program) -> None:
    program.status = seen = Seen()
    stop = '{"type": "stop"}'
    command = '{"type": "prompt", "text": "Work"}'
    slow: Reply = {"shell": {"command": "sleep 20"}}
    await program.run("--json", script=lambda *_: slow, stdin=[command, stop])
    assert seen.states[-1] == IDLE


async def test_an_item_that_waits_for_its_budget(
    program: Program, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(worker, "RENEW_SECONDS", 0.05)
    program.status = seen = Seen()
    budget = {"daily_usd": 0.5, "day_ends": "2026-12-11T00:00:00+00:00"}
    program.fake.facts["budget"] = budget
    program.fake.event("jobs", "Do it")
    replies: list[Reply] = [SPENT]
    argv = ("--inbox", "jobs", "--default-reply", "none")
    run = program.run(*argv, script=lambda *_: (replies or [SILENT])[0])
    task = asyncio.create_task(run)
    await _until(lambda: BLOCKED in seen.states)
    replies.clear()
    budget["daily_usd"] = 2.0
    # The result went to its place, and nobody must look at it here.
    await _until(lambda: seen.states[-1] == IDLE)
    assert seen.states == [IDLE, WORKING, BLOCKED, WORKING, IDLE]
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
