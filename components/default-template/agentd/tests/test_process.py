"""The program as a process: stdin, stdout, stderr, the signals and the exit code."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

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


def test_a_closed_terminal_ends_the_program_in_order(home: Home) -> None:
    process = home.start("--inbox", "jobs", "--json", "--new", "job")
    assert process.stdout is not None
    assert json.loads(process.stdout.readline())["type"] == "session"
    process.send_signal(signal.SIGHUP)
    assert process.wait(LIMIT) == 0


def test_a_reader_that_takes_nothing_cannot_hold_the_agent(home: Home) -> None:
    """The answer is larger than the pipe. The agent keeps its limits and ends."""
    argv = ("--one", "--prompt", "Hi", "--max-time", "1", "--ephemeral")
    found = [home.start(*argv, *e, model="long") for e in ((), ("--json",))]
    assert [process.wait(LIMIT) for process in found] == [1, 1]
