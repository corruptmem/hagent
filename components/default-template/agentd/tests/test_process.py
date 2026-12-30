"""The program as a process: stdin, stdout, stderr, the signals and the exit code."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_cli.store import Store

PROGRAM = Path(__file__).with_name("program.py")
# Only a guard against a hang: the start loads the model libraries.
LIMIT = 90


class Home:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.started: list[subprocess.Popen[str]] = []

    def start(
        self, *argv: str, model: str = "echo", item: str = ""
    ) -> subprocess.Popen[str]:
        pipe = subprocess.PIPE
        process = subprocess.Popen(  # noqa: S603 - the program of this package
            [sys.executable, str(PROGRAM), model, item, *argv],
            stdin=pipe,
            stdout=pipe,
            stderr=pipe,
            text=True,
            env={**os.environ, "AGENTD_STATE": str(self.folder / "state")},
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


def test_a_signal_ends_the_wait_for_an_item(home: Home) -> None:
    process = home.start("--inbox", "jobs", "--json", "--new", "job")
    assert process.stdout is not None
    assert json.loads(process.stdout.readline())["type"] == "session"
    start = time.monotonic()
    process.send_signal(signal.SIGTERM)
    assert process.wait(LIMIT) == 0
    # A long poll can take 50 s: the end does not wait for it.
    assert time.monotonic() - start < 25
    # Another process can use the session and the inbox now.
    store = Store(home.folder / "state")
    store.existing("job").close()
    store.inbox("jobs").close()


def test_an_answer_that_nobody_reads_is_a_failure(home: Home) -> None:
    process = home.start("--one", "--inbox", "jobs", "--session", "job", item="Go")
    assert process.stdout is not None
    process.stdout.close()
    assert process.wait(LIMIT) == 1
    ready = home.folder / "state" / "inboxes" / "jobs"
    assert "You said" in "".join(p.read_text() for p in ready.rglob("*") if p.is_file())
