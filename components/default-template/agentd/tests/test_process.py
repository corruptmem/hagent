"""The program as a process: stdin, stdout, stderr, the signals and the exit code."""

from __future__ import annotations

import contextlib
import json
import os
import select
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_cli.store import Store
from agent_cli.terminal import MAX_LINE

PROGRAM = Path(__file__).with_name("program.py")
# Only a guard against a hang: the start loads the model libraries.
LIMIT = 90


class Home:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.started: list[subprocess.Popen[str]] = []

    def start(
        self, *argv: str, model: str = "echo", item: str = "", **env: str
    ) -> subprocess.Popen[str]:
        pipe = subprocess.PIPE
        process = subprocess.Popen(  # noqa: S603 - the program of this package
            [sys.executable, str(PROGRAM), model, item, *argv],
            stdin=pipe,
            stdout=pipe,
            stderr=pipe,
            text=True,
            env={**os.environ, "AGENTD_STATE": str(self.folder / "state"), **env},
            cwd=self.folder,
        )
        self.started.append(process)
        return process

    def run(
        self, *argv: str, stdin: str = "", model: str = "echo", item: str = ""
    ) -> tuple[int, str, str]:
        process = self.start(*argv, model=model, item=item)
        out, err = process.communicate(stdin, timeout=LIMIT)
        return process.returncode, out, err


@pytest.fixture
def home(tmp_path: Path) -> Iterator[Home]:
    found = Home(tmp_path)
    yield found
    for process in found.started:
        process.kill()
        process.communicate()


def test_one_turn_from_stdin(home: Home) -> None:
    code, out, err = home.run(
        "--one", "--prompt", "-", "--new", "job", stdin="Long\ntext\n"
    )
    assert (code, out, err) == (0, "You said: text\n", "")


def test_the_lines_of_stdin_and_the_name_of_the_session(home: Home) -> None:
    code, out, err = home.run(stdin="One\nTwo\n")
    assert (code, out) == (0, "You said: One\nYou said: Two\n")
    # The name is the one that --continue takes.
    name = err.strip().removeprefix("agent-cli: the session is ")
    assert (home.folder / "state" / "sessions" / name / "context.json").is_file()


def test_a_failure_is_the_exit_code_1(home: Home) -> None:
    code, out, _ = home.run("--one", "--prompt", "Hi", "--ephemeral", model="fail")
    assert code == 1
    assert "the model call failed (500)" in out


def test_a_session_that_is_not_there_is_the_exit_code_2(home: Home) -> None:
    code, out, err = home.run("--one", "--prompt", "Hi", "--continue", "none")
    assert (code, out) == (2, "")
    assert err == "agent-cli: there is no session none\n"


def test_a_conversation_in_json(home: Home) -> None:
    process = home.start("--json", "--new", "job")
    assert process.stdin is not None
    assert process.stdout is not None
    for text in ("One", "Two"):
        process.stdin.write(json.dumps({"type": "prompt", "text": text}) + "\n")
        process.stdin.flush()
        # Each event comes at once, so a program can wait for it.
        while (event := json.loads(process.stdout.readline()))["type"] != (
            "turn_finished"
        ):
            pass
        assert event["answer"] == f"You said: {text}"
    process.stdin.close()
    assert process.wait(LIMIT) == 0


def test_the_program_responds_during_a_long_command(home: Home) -> None:
    """The parent asks for a signal each second. The turn runs a command, and that
    command cannot see the address. The command ends only after some signals, so a
    command that stops the signals does not end."""
    address = home.folder / "signals"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as signals:
        signals.bind(str(address))
        process = home.start(
            *("--one", "--prompt", "Work", "--ephemeral"),
            model="work",
            NOTIFY_SOCKET=str(address),
            WATCHDOG_USEC="1000000",
        )
        assert process.stdout is not None
        signals.settimeout(LIMIT)
        while not (home.folder / "runs").exists():
            assert signals.recv(100) == b"WATCHDOG=1"
        # The signals from before the command can still wait in the socket.
        signals.setblocking(False)
        with contextlib.suppress(BlockingIOError):
            while signals.recv(100):
                pass
        signals.settimeout(LIMIT)
        for _ in range(5):
            assert signals.recv(100) == b"WATCHDOG=1"
        (home.folder / "go").touch()
        # The end can need more signals than the socket holds.
        signals.close()
        out, _ = process.communicate(timeout=LIMIT)
    assert out == "NOTIFY_SOCKET is empty\n"


def test_a_closed_terminal_ends_the_program_in_order(home: Home) -> None:
    process = home.start("--inbox", "jobs", "--json", "--new", "job")
    assert process.stdout is not None
    assert json.loads(process.stdout.readline())["type"] == "session"
    process.send_signal(signal.SIGHUP)
    assert process.wait(LIMIT) == 0


def test_a_program_that_hangs_shows_its_place_and_no_text(home: Home) -> None:
    process = home.start("--inbox", "jobs", "--json", "--new", "job")
    assert process.stdout is not None
    assert json.loads(process.stdout.readline())["type"] == "session"
    assert process.stderr is not None
    # Python shows no places when a thread ends in this moment, as at the start. A
    # program that hangs rests, so one signal is enough there.
    err, end = b"", time.monotonic() + LIMIT
    while b"most recent call first" not in err:
        assert time.monotonic() < end, err
        process.send_signal(signal.SIGUSR1)
        if select.select([process.stderr], [], [], 0.3)[0]:
            err += os.read(process.stderr.fileno(), 65_536)
    process.send_signal(signal.SIGTERM)
    process.communicate(timeout=LIMIT)


def test_a_signal_ends_the_wait_for_an_item(home: Home) -> None:
    process = home.start("--inbox", "jobs", "--json", "--new", "job")
    assert process.stdout is not None
    assert json.loads(process.stdout.readline())["type"] == "session"
    process.send_signal(signal.SIGTERM)
    assert process.wait(LIMIT) == 0
    # Another process can use the session and the inbox now.
    store = Store(home.folder / "state")
    store.existing("job").close()
    store.inbox("jobs").close()


def test_no_turn_starts_when_nobody_reads_the_answer(home: Home) -> None:
    """Such a turn costs money and one attempt of the item, for nothing."""
    process = home.start("--one", "--inbox", "jobs", "--session", "job", item="Go")
    assert process.stdout is not None
    process.stdout.close()
    assert process.wait(LIMIT) == 1
    state = home.folder / "state"
    assert list(state.glob("deliveries/*.json")) == []
    assert list(state.glob("sessions/job/turns/*/*")) == []


def test_a_reader_that_goes_ends_the_wait_for_an_item(home: Home) -> None:
    process = home.start("--inbox", "jobs", "--json", "--new", "job")
    assert process.stdout is not None
    assert json.loads(process.stdout.readline())["type"] == "session"
    process.stdout.close()
    assert process.wait(LIMIT) == 1


def test_a_reader_that_takes_nothing_cannot_hold_the_agent(home: Home) -> None:
    """The answer is larger than the pipe. The agent keeps its limits and ends."""
    argv = ("--one", "--prompt", "Hi", "--max-time", "1", "--ephemeral")
    found = [home.start(*argv, *e, model="long") for e in ((), ("--json",))]
    assert [process.wait(LIMIT) for process in found] == [1, 1]


def test_a_line_that_is_no_command_does_not_stop_the_next_one(home: Home) -> None:
    deep = "[" * 100_000 + "]" * 100_000
    long = json.dumps({"type": "prompt", "text": "x" * MAX_LINE})
    good = json.dumps({"type": "prompt", "text": "Hi"})
    code, out, _ = home.run("--json", stdin=f"{deep}\n{long}\n{good}\n")
    assert code == 0
    events = [json.loads(line) for line in out.splitlines()]
    reasons = [e["reason"] for e in events if e["type"] == "error"]
    assert reasons == [
        "the line has too many levels",
        "the line is longer than 1048576 bytes",
    ]
    assert events[-1]["answer"] == "You said: Hi"


def test_a_prompt_has_a_largest_size(home: Home) -> None:
    code, out, err = home.run("--one", "--prompt", "-", stdin="x" * (MAX_LINE + 1))
    assert (code, out) == (2, "")
    assert err == "agent-cli: the prompt is longer than 1048576 bytes\n"
    assert list((home.folder / "state").glob("sessions/*")) == []
