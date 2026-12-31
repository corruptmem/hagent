"""The root process ``agentd`` with small programs in the place of the agent."""

from __future__ import annotations

import contextlib
import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from agentd.processes import below, look
from agentd.root import Limits, Root

PROGRAM = Path(__file__).with_name("root_program.py")
SRC = PROGRAM.parents[1] / "src"
# The programs of these tests stop at once. The long limits are for a busy host.
FAST = {"wait": 0.1, "longest_wait": 0.4, "good_run": 30} | {
    "stop_main": 30,
    "stop_others": 30,
}
# A main session with the signal. It writes its PID and then does ``{}`` for ever.
RESPONDS = """
import os, signal, socket, sys, time
out = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
address = "\\0" + os.environ["NOTIFY_SOCKET"][1:]
with open("pids", "a") as pids: print(os.getpid(), file=pids)
{}
while True:
    out.sendto(b"WATCHDOG=1", address)
    time.sleep(0.05)
"""


class Running:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.log = folder / "log"
        self._process: subprocess.Popen[bytes] | None = None

    def start(self, *command: str, **limits: float) -> None:
        with self.log.open("wb") as log:
            self._process = subprocess.Popen(  # noqa: S603 - our own program
                [sys.executable, PROGRAM, json.dumps(FAST | limits), *command],
                cwd=self.folder,
                env=os.environ | {"PYTHONPATH": str(SRC)},
                stdout=log,
                stderr=log,
                start_new_session=True,
            )

    def python(self, text: str, **limits: float) -> None:
        self.start(sys.executable, "-c", text, **limits)

    @property
    def pid(self) -> int:
        assert self._process is not None
        return self._process.pid

    def send(self, name: signal.Signals) -> None:
        os.kill(self.pid, name)

    def text(self) -> str:
        return self.log.read_text()

    def pids(self) -> list[int]:
        path = self.folder / "pids"
        return [int(p) for p in path.read_text().split()] if path.exists() else []

    def until(self, good: Callable[[], object], what: str) -> None:
        end = time.monotonic() + 60
        while not good():
            assert time.monotonic() < end, f"{what}: {self.text()}"
            time.sleep(0.02)

    def stop(self) -> None:
        """No process stays."""
        assert self._process is not None
        left = [p.pid for p in below(self.pid)]
        self.send(signal.SIGTERM)
        assert self._process.wait(60) == 0
        # A killed program can take a moment to end on a busy host. The programs of
        # these tests sleep for longer than this wait, so a program with no kill stays.
        self.until(
            lambda: not [p for p in map(look, left) if p is not None and not p.ended],
            "the end of each program",
        )

    def clean(self) -> None:
        if self._process is not None and self._process.poll() is None:
            for process in below(self.pid):
                os.kill(process.pid, signal.SIGKILL)
            self._process.kill()
            self._process.wait()


@pytest.fixture
def root(tmp_path: Path) -> Iterator[Running]:
    running = Running(tmp_path)
    yield running
    running.clean()


def _waits(text: str) -> list[str]:
    return re.findall(r"^<3>agentd: the agent program ended after .*$", text, re.M)


def test_each_end_starts_the_agent_again_with_a_growing_wait(root: Running) -> None:
    started = time.monotonic()
    root.start("/bin/sh", "-c", "date >> starts; exit 3")
    root.until(lambda: len(_waits(root.text())) >= 5, "five ends")
    # 0.1, 0.2, 0.4 and 0.4 s, and no wait grows past the longest one.
    assert time.monotonic() - started > 1.0
    assert "(exit code 3, " in root.text()
    assert len((root.folder / "starts").read_text().splitlines()) >= 5
    root.stop()


def test_a_long_run_makes_the_wait_short_again(root: Running) -> None:
    one = RESPONDS.format(
        'out.sendto(b"WATCHDOG=1", address); time.sleep(0.6); os._exit(1)'
    )
    root.python(one, good_run=0.3, longest_wait=60, wait=0.5)
    root.until(lambda: len(_waits(root.text())) >= 3, "three ends")
    root.stop()
    assert all("in 0 s" in line or "in 1 s" in line for line in _waits(root.text()))


def test_a_program_that_is_not_there_does_not_end_the_root(root: Running) -> None:
    root.start("/gone/agent")
    root.until(lambda: len(_waits(root.text())) >= 2, "two tries")
    assert "no start: No such file or directory" in root.text()
    root.stop()


def test_a_child_that_keeps_the_output_open_stops_no_new_start(root: Running) -> None:
    root.start("/bin/sh", "-c", "echo x >> starts; setsid sleep 60 & exit 1")
    root.until(lambda: len(_waits(root.text())) >= 2, "two ends")
    root.stop()


def test_orphans_go_on_and_get_their_end(root: Running) -> None:
    """A sub-agent outlives the main session, and nothing stays as a zombie."""
    root.python(
        RESPONDS.format(
            "if len(open('pids').read().split()) == 1:\n"
            "    os.system('setsid sh -c \"echo \\\\$\\\\$ > job; sleep 61\" &')\n"
            "    os.system('(exit 7) & (sleep 0.2; exit 8) &')\n"
            "    open('started', 'w').close()"
        )
    )
    job = root.folder / "job"
    # The job can write its PID before the main session starts the orphans.
    # So the test also waits for the main session: only then can it end it.
    root.until(
        lambda: (
            (root.folder / "started").exists()
            and job.exists()
            and job.read_text().strip()
        ),
        "the job and the orphans",
    )
    pid = int(job.read_text())
    os.kill(root.pids()[0], signal.SIGKILL)
    root.until(lambda: len(root.pids()) == 2, "the second start")
    found = look(pid)
    assert found is not None and found.parent == root.pid
    root.until(lambda: "(exit code 8, " in root.text(), "the end of an orphan")
    assert "signal SIGKILL" in root.text()
    os.kill(pid, signal.SIGKILL)
    root.until(lambda: look(pid) is None, "the end of the job")
    root.until(lambda: f"[{pid}] ended after" in root.text(), "the line of the job")
    root.stop()


def test_the_server_of_tmux_outlives_the_agent(root: Running) -> None:
    """tmux starts its server as a process with no parent."""
    tmux = "tmux -S ./socket"
    main = f"{tmux} new-session -d 'sleep 62'; exit 1"
    # No second start during the test: it could make a new server in the place of a
    # killed one.
    root.start("/bin/sh", "-c", main, wait=60, longest_wait=60)
    root.until(lambda: _waits(root.text()), "the end of the agent")
    # The server starts the command of its pane after the client ended. On a busy
    # host, the shell of the pane is not yet ``sleep``.
    root.until(
        lambda: (
            {"tmux", "sleep"} <= {p.name.partition(":")[0] for p in below(root.pid)}
        ),
        "the command of the pane",
    )
    root.stop()


def test_a_program_that_hangs_starts_again(root: Running) -> None:
    first = 'out.sendto(b"WATCHDOG=1", address); open("signalled", "w").close()'
    root.python(RESPONDS.format(first), signal=1, last_words=0.3)
    root.until((root.folder / "signalled").exists, "the first signal")
    # It takes no signal, so only SIGKILL ends it. On a busy host, the root process can
    # end it before this line.
    with contextlib.suppress(ProcessLookupError):
        os.kill(root.pids()[0], signal.SIGSTOP)
    root.until(lambda: len(root.pids()) == 2, "the second start")
    assert "did not respond for 1 s" in root.text()
    root.stop()


def test_a_program_with_no_first_signal_starts_again(root: Running) -> None:
    root.start("/bin/sh", "-c", "echo $$ >> pids; exec sleep 63", first_signal=0.5)
    root.until(lambda: len(root.pids()) == 2, "the second start")
    assert "signal SIGUSR1" in root.text()
    root.stop()


def test_the_signal_of_a_child_does_not_count(root: Running) -> None:
    """The main session hangs, and a child of it still has the address."""
    child = RESPONDS.format("").replace('"pids"', '"child"')
    root.python(
        RESPONDS.format(
            "import subprocess\n"
            f"subprocess.Popen([sys.executable, '-c', {child!r}])\n"
            "time.sleep(64)"
        ),
        first_signal=1,
        signal=1,
    )
    root.until(lambda: len(root.pids()) >= 2, "the second start")
    root.stop()


class Paused:
    """A root process on a clock of the test. This process is its main session, and
    it stands for the agent. A sleep takes the time that the root process asks for,
    and ``pause`` more."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, limits: Limits) -> None:
        self.now = 100.0
        self.pause = 0.0
        self.sent: list[signal.Signals] = []
        clock = SimpleNamespace(monotonic=lambda: self.now)
        monkeypatch.setattr("agentd.root.time", clock)
        # No signal handler of the tests changes.
        monkeypatch.setattr(signal, "signal", lambda *_: None)
        monkeypatch.setattr(signal, "set_wakeup_fd", lambda *_, **__: -1)
        self.root = Root(["/bin/true"], limits)
        monkeypatch.setattr(self.root, "_send", lambda _, name: self.sent.append(name))
        monkeypatch.setattr(self.root, "_reap", lambda: None)
        self.root._listen()
        monkeypatch.setattr(self.root, "_selector", SimpleNamespace(select=self._took))
        self.root._report_at = float("inf")
        self.root._main = os.getpid()
        self.signals = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.respond()
        self.root._sleep(0)

    def _took(self, seconds: float) -> None:
        self.now += seconds + self.pause
        self.pause = 0.0

    def respond(self) -> None:
        self.signals.sendto(b"WATCHDOG=1", "\0" + self.root._address)

    def turn(self) -> None:
        """One turn of ``Root.run``."""
        self.root._step()
        wait = max(0.0, self.root._next_event() - self.root._clock)
        self.root._sleep(min(wait, self.root._limits.step))


def test_a_pause_of_the_whole_machine_is_no_hang(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """The pause can come at any moment, and the root process works again before the
    agent does. A frozen agent with no pause is a hang."""
    machine = Paused(monkeypatch, Limits(signal=120, step=5))
    for turns in range(20):
        for _ in range(turns):
            machine.turn()
        machine.pause = 1000
        machine.turn()
        machine.turn()
        assert machine.sent == []
        machine.respond()
        machine.turn()
    assert capfd.readouterr().err == ""
    for _ in range(26):
        machine.turn()
    assert machine.sent == [signal.SIGUSR1]
    assert "did not respond for 120 s" in capfd.readouterr().err


def test_a_late_signal_keeps_the_agent(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """The agent had no time for a while, for example with a full memory."""
    machine = Paused(monkeypatch, Limits(signal=120, step=5, last_words=10))
    while not machine.sent:
        machine.turn()
    machine.respond()
    for _ in range(100):
        machine.turn()
        machine.respond()
    assert machine.sent == [signal.SIGUSR1]
    assert "responds again" in capfd.readouterr().err
    assert machine.root._main == os.getpid()


def test_no_agent_starts_after_a_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    """The stop comes while the root process takes the end of the main session."""
    root = Root(["/bin/true"])
    monkeypatch.setattr(root, "_reap", lambda: setattr(root, "_stop", True))
    monkeypatch.setattr(root, "_start", lambda: pytest.fail("a new start"))
    root._step()


def test_a_stop_ends_the_main_session_first(root: Running) -> None:
    """The main session gives its items back while the others still run."""
    first = (
        "trap 'sleep 0.3; echo main >> order; exit 0' TERM;"
        "(trap 'echo other >> order; exit 0' TERM; touch ready; while :; do sleep 0.05;"
        " done) & while :; do sleep 0.05; done"
    )
    root.start("/bin/sh", "-c", first)
    root.until((root.folder / "ready").exists, "the start")
    root.stop()
    assert (root.folder / "order").read_text().split() == ["main", "other"]
    # A stop is no failure, so hagent must not count it.
    assert not _waits(root.text())
    assert "<6>agentd: the agent program stopped (exit code 0, " in root.text()


def test_a_stop_has_an_end_for_deaf_programs(root: Running) -> None:
    deaf = "trap '' TERM; (setsid sleep 605 &) ; touch ready; sleep 606"
    root.start("/bin/sh", "-c", deaf, stop_main=0.5, stop_others=0.5)
    root.until((root.folder / "ready").exists, "the start")
    # The programs sleep for longer than ``stop`` waits.
    root.stop()


def test_a_slow_look_at_the_processes_leaves_no_program(root: Running) -> None:
    """On a busy host, one look at the processes can take more than the second that
    the parent gives to ``SIGKILL``. Each program that stays must get it."""
    deaf = "trap '' TERM; (setsid sleep 605 &) ; touch ready; sleep 606"
    root.start("/bin/sh", "-c", deaf, stop_main=0.5, stop_others=0.5, slow_look=1.1)
    root.until((root.folder / "ready").exists, "the start")
    root.stop()


def test_a_reload_starts_only_the_main_session_again(root: Running) -> None:
    root.python(
        RESPONDS.format(
            "if len(open('pids').read().split()) == 1: os.system('setsid sleep 67 &')"
        ),
        wait=30,
    )
    root.until(lambda: "sleep" in {p.name for p in below(root.pid)}, "the start")
    root.send(signal.SIGHUP)
    root.until(lambda: len(root.pids()) == 2, "the second start")
    assert "sleep" in {p.name for p in below(root.pid)}
    # This is no failure, so hagent must not count it.
    assert not _waits(root.text())
    assert "starts again, as asked" in root.text()
    root.stop()


def test_the_journal_shows_the_processes_and_no_command_line(root: Running) -> None:
    root.start("/bin/sh", "-c", "sleep 68 & exec sleep 69.5", report=2)

    def both() -> list[str]:
        # On a busy host, a first report can come before the shell started both.
        return [x for x in root.text().splitlines() if " 2 processes use " in x]

    root.until(both, "a report of both processes")
    time.sleep(2.5)  # One more report time: nothing came or went, so no new line.
    root.stop()
    (line,) = both()
    assert line.startswith("<6>agentd: 2 processes use ")
    assert re.search(r"agent program\[\d+\] \d+ MB \d\.\d s", line)
    assert re.search(r"sleep\[\d+\] \d+ MB \d\.\d s", line)
    assert "69.5" not in root.text()


def test_the_root_process_is_small_and_loads_no_model_library(root: Running) -> None:
    root.python(RESPONDS.format(""))
    root.until(root.pids, "the start")
    found = look(root.pid)
    assert found is not None
    assert found.memory < 40 * 1024 * 1024
    names = "import agentd.__main__, sys; print(*sys.modules)"
    loaded = subprocess.run(  # noqa: S603 - our own program
        [sys.executable, "-c", names],
        env=os.environ | {"PYTHONPATH": str(SRC)},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    own = {name.partition(".")[0] for name in loaded}
    assert "agentd" in own
    assert own - {"agentd", "__main__"} <= sys.stdlib_module_names
    root.stop()
