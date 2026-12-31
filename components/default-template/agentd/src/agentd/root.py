"""The root process of the agent.

It starts one program, the main session of the agent, and starts it again after each
end. It is also the parent of each process below it that lost its own parent, for
example of the server of tmux. So a sub-agent goes on when the main session starts
again. It never reads the output of a program: only the end of the process counts, and
a child can keep the output open.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import secrets
import selectors
import signal
import socket
import struct
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from agentd.processes import Process, below, look

ERROR, WARNING, INFO = 3, 4, 6
_SET_CHILD_SUBREAPER = 36
# ``struct ucred``: the process that sent a datagram.
_CREDENTIALS = struct.Struct("iii")
_MB = 1024 * 1024


@dataclass(frozen=True, slots=True)
class Limits:
    """All times are in seconds."""

    # The wait before the next start. It doubles after each end, up to the longest one.
    wait: float = 2.0
    longest_wait: float = 60.0
    # After a run of this time, the wait is short again.
    good_run: float = 60.0
    # The load of the model libraries can take long on a small machine.
    first_signal: float = 180.0
    signal: float = 120.0
    # From SIGUSR1 to SIGKILL for a program that hangs. A program that had no time for a
    # while can still answer.
    last_words: float = 10.0
    # The two parts of a stop. Together they are shorter than the time of the unit.
    stop_main: float = 8.0
    stop_others: float = 4.0
    report: float = 600.0
    # The longest sleep of this program. A pause of the whole machine counts at most
    # this time (``Root._clock``).
    step: float = 5.0
    # The end of a shorter process is only news when it failed.
    long_run: float = 10.0
    shown: int = 8


def say(level: int, text: str) -> None:
    """One line for the journal. It takes the level from the start of the line."""
    with contextlib.suppress(OSError):
        print(f"<{level}>agentd: {text}", file=sys.stderr, flush=True)


def adopt() -> None:
    """Become the parent of each process below this one that loses its parent."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def how(status: int) -> str:
    """The end of a process in words, from its wait status."""
    code = os.waitstatus_to_exitcode(status)
    if code >= 0:
        return f"exit code {code}"
    with contextlib.suppress(ValueError):
        return f"signal {signal.Signals(-code).name}"
    return f"signal {-code}"


class Root:
    """``command`` is the main session. ``run`` ends only after a stop signal."""

    def __init__(self, command: Sequence[str], limits: Limits | None = None) -> None:
        self._command = list(command)
        self._limits = limits or Limits()
        self._main: int | None = None
        self._started = 0.0
        self._signalled = False
        self._alive_until = 0.0
        self._kill_at: float | None = None
        self._next_start = 0.0
        self._bad_ends = 0
        self._stop = False
        self._again = False
        self._asked = False
        self._report_at = 0.0
        self._reported: dict[int, float] = {}
        # The time that the computer gave to this program. In a frozen machine, the
        # agent has no time to answer either, so a pause must only make each wait
        # longer. Each sleep adds what it took, and at most what it asked for.
        self._clock = 0.0
        self._looked = time.monotonic()
        self._selector = selectors.DefaultSelector()
        self._wake, self._waker = socket.socketpair()
        self._signals = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self._address = f"agentd-{os.getpid()}-{secrets.token_hex(8)}"

    def run(self) -> None:
        adopt()
        self._listen()
        self._report_at = self._clock + self._limits.report
        while not self._stop:
            self._step()
            wait = max(0.0, self._next_event() - self._clock)
            self._sleep(min(wait, self._limits.step))
        self._end_all()

    # ---------------------------------------------------------------- signals

    def _listen(self) -> None:
        for end in (self._wake, self._waker, self._signals):
            end.setblocking(False)
        signal.set_wakeup_fd(self._waker.fileno(), warn_on_full_buffer=False)
        for name in (signal.SIGTERM, signal.SIGINT):
            signal.signal(name, self._on_stop)
        signal.signal(signal.SIGHUP, self._on_again)
        signal.signal(signal.SIGCHLD, lambda *_: None)
        # A name with no file: nothing stays after a crash.
        self._signals.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        self._signals.bind(f"\0{self._address}")
        self._selector.register(self._wake, selectors.EVENT_READ)
        self._selector.register(self._signals, selectors.EVENT_READ)

    def _on_stop(self, *_: object) -> None:
        self._stop = True

    def _on_again(self, *_: object) -> None:
        self._again = True

    def _sleep(self, seconds: float) -> None:
        """Wait for a signal, for the end of a child or for the time."""
        self._selector.select(seconds)
        before, self._looked = self._looked, time.monotonic()
        self._clock += min(self._looked - before, seconds)
        with contextlib.suppress(BlockingIOError):
            while self._wake.recv(4096):
                pass
        while self._take_signal():
            pass

    def _take_signal(self) -> bool:
        """Read one message of the socket. Only the main session itself counts: a child
        can still have the address."""
        try:
            data, extra, *_ = self._signals.recvmsg(
                4096, socket.CMSG_SPACE(_CREDENTIALS.size)
            )
        except BlockingIOError:
            return False
        for level, kind, value in extra:
            if (level, kind) != (socket.SOL_SOCKET, socket.SCM_CREDENTIALS):
                continue
            sender = _CREDENTIALS.unpack(value[: _CREDENTIALS.size])[0]
            if sender == self._main and b"WATCHDOG=1" in data.split(b"\n"):
                self._signalled = True
                self._alive_until = self._clock + self._limits.signal
                if self._kill_at is not None and not self._asked:
                    self._kill_at = None
                    say(WARNING, "the agent program responds again, so it goes on")
        return True

    # ------------------------------------------------------------------- work

    def _next_event(self) -> float:
        times = [self._report_at]
        if self._main is None:
            times.append(self._next_start)
        else:
            times.append(self._alive_until if self._kill_at is None else self._kill_at)
        return min(times)

    def _step(self) -> None:
        self._reap()
        if self._stop:
            # The signal can come at any moment. Nothing starts after it.
            return
        now = self._clock
        if self._again:
            self._again = False
            self._start_again()
        if self._main is None:
            if now >= self._next_start:
                self._start()
        elif self._kill_at is not None:
            if now >= self._kill_at:
                self._send(self._main, signal.SIGKILL)
                self._kill_at = now + self._limits.last_words
        elif now >= self._alive_until:
            limit = (
                self._limits.signal if self._signalled else self._limits.first_signal
            )
            say(
                ERROR,
                f"the agent program did not respond for {limit:.0f} s, so it ends now",
            )
            # The program writes the places of its threads into the journal. SIGABRT
            # would also write its memory to the disk, with private text.
            self._send(self._main, signal.SIGUSR1)
            self._kill_at = now + self._limits.last_words
        if now >= self._report_at:
            self._report()
            self._report_at = now + self._limits.report

    def _start(self) -> None:
        env = dict(os.environ)
        # The convention of ``sd_notify``. "@" is a name with no file.
        env["NOTIFY_SOCKET"] = f"@{self._address}"
        env["WATCHDOG_USEC"] = str(int(self._limits.signal * 1_000_000))
        env.pop("WATCHDOG_PID", None)
        self._started, self._signalled = time.monotonic(), False
        self._alive_until = self._clock + self._limits.first_signal
        self._kill_at = None
        try:
            self._main = os.posix_spawn(
                self._command[0],
                self._command,
                env,
                # Python ignores this signal, and a child would do the same.
                setsigdef=[signal.SIGPIPE],
            )
        except OSError as err:
            self._ended(f"no start: {err.strerror}", "")

    def _start_again(self) -> None:
        """Start only the main session again. The other processes go on."""
        self._bad_ends = 0
        if self._main is None:
            self._next_start = 0.0
        elif not self._asked:
            self._asked = True
            self._send(self._main, signal.SIGTERM)
            self._kill_at = self._clock + self._limits.stop_main

    def _ended(self, end: str, use: str) -> None:
        """Note the end of the main session, and plan the next start.

        hagent looks for the start of the line in the journal, to show the operator
        that the agent does not start (README.md, "The contract with hagent")."""
        lived = time.monotonic() - self._started
        self._main = self._kill_at = None
        if self._stop:
            say(INFO, f"the agent program stopped ({end}{use})")
            return
        if self._asked:
            self._asked, self._next_start = False, self._clock
            say(INFO, f"the agent program starts again, as asked ({end}{use})")
            return
        if self._signalled and lived >= self._limits.good_run:
            self._bad_ends = 0
        wait = min(self._limits.wait * 2**self._bad_ends, self._limits.longest_wait)
        # The limit is only for the size of the number.
        self._bad_ends = min(self._bad_ends + 1, 30)
        self._next_start = self._clock + wait
        say(
            ERROR,
            f"the agent program ended after {lived:.0f} s ({end}{use}). It starts"
            f" again in {wait:.0f} s",
        )

    def _reap(self) -> None:
        """Take the end of each child, also of an adopted one."""
        while True:
            try:
                # The process keeps its name until ``wait4``.
                found = os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            except ChildProcessError:
                return
            if found is None:
                return
            seen = look(found.si_pid)
            pid, status, used = os.wait4(found.si_pid, 0)
            self._reported.pop(pid, None)
            cpu = used.ru_utime + used.ru_stime
            use = f", {cpu:.1f} s CPU, at most {used.ru_maxrss // 1024} MB"
            if pid == self._main:
                self._ended(how(status), use)
            elif seen is not None:
                self._gone(seen, status, use)

    def _gone(self, seen: Process, status: int, use: str) -> None:
        lived = time.clock_gettime(time.CLOCK_BOOTTIME) - seen.started
        if status != 0 or lived >= self._limits.long_run:
            say(
                INFO,
                f"the process {seen.name}[{seen.pid}] ended after {lived:.0f} s"
                f" ({how(status)}{use})",
            )

    def _report(self) -> None:
        """One line with the processes. No line when nothing worked and no process came
        or went."""
        found = below(os.getpid())
        spent = {p.pid: p.cpu - self._reported.get(p.pid, 0.0) for p in found}
        same = {p.pid for p in found} == self._reported.keys()
        self._reported = {p.pid: p.cpu for p in found}
        if same and sum(spent.values()) < 1:
            return
        found.sort(key=lambda p: p.memory, reverse=True)
        shown = [
            f"{'agent program' if p.pid == self._main else p.name}[{p.pid}]"
            f" {p.memory // _MB} MB {spent[p.pid]:.1f} s"
            for p in found[: self._limits.shown]
        ]
        if more := len(found) - len(shown):
            shown.append(f"{more} more")
        total = sum(p.memory for p in found) // _MB
        say(
            INFO,
            f"{len(found)} processes use {total} MB. Memory and new CPU time: "
            + ", ".join(shown),
        )

    # ------------------------------------------------------------------- stop

    @staticmethod
    def _send(pid: int, name: signal.Signals) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, name)

    def _end_all(self) -> None:
        """End the main session first, so that it gives its inbox items back. Then end
        each other process."""
        main = self._main
        if main is not None:
            self._send(main, signal.SIGTERM)
            self._wait(self._limits.stop_main, lambda: not self._has(main))
            if self._has(main):
                self._send(main, signal.SIGKILL)
        others = below(os.getpid())
        for process in others:
            self._send(process.pid, signal.SIGTERM)
        if others:
            self._wait(self._limits.stop_others, lambda: not below(os.getpid()))
        # A process can start another one in the meantime. Each round sends the signal
        # before it reads the clock: on a busy host one look can take more than the
        # limit.
        end = time.monotonic() + 1
        while left := below(os.getpid()):
            for process in left:
                self._send(process.pid, signal.SIGKILL)
            if time.monotonic() >= end:
                break
            self._sleep(0.02)
            self._reap()

    @staticmethod
    def _has(pid: int) -> bool:
        """True while ``pid`` is a child of this program."""
        found = look(pid)
        return found is not None and found.parent == os.getpid()

    def _wait(self, seconds: float, done: Callable[[], bool]) -> None:
        end = time.monotonic() + seconds
        while True:
            self._reap()
            left = end - time.monotonic()
            if done() or left <= 0:
                return
            # A grandchild gives no signal at its end.
            self._sleep(min(left, 0.1))
