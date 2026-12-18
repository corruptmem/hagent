"""The diagnostics area (TASK-180): the stall watch, the memory report, the
allocation trace and the routes.

- A deliberately blocked loop gives one stall record with the stack of the
  blocking call, and one record with the stall length when the loop runs
  again.
- A healthy loop gives no stall record.
- The memory report reads fixture ``/proc`` and cgroup trees: it names the
  role and the agent of each process, adds the sums, and falls back when
  no cgroup file is readable.
- The routes give the documented shape and refuse bad input.
- Scope: no agent tool reaches the diagnostics area, and the Ingress guard
  refuses a request from a non-allowed address.
"""

from __future__ import annotations

import ast
import asyncio
import faulthandler
import logging
import os
import sys
import threading
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.config import Config
from hagent_app.diagnostics import DiagnosticsComponent
from hagent_app.diagnostics.allocations import AllocationTrace
from hagent_app.diagnostics.loop_watch import (
    LOG_LIMIT_SECONDS,
    LOG_PREFIX,
    LoopWatch,
    Stall,
)
from hagent_app.diagnostics.memory import (
    Owners,
    cgroup_report,
    memory_report,
    scan_processes,
)
from hagent_app.http import HttpServer
from hagent_app.ingress import IngressGuard
from hagent_app.pipeline.tools import ALL_TOOLS
from hagent_app.settings.component import SettingsComponent
from hagent_app.settings.model import (
    DEFAULT_STALL_THRESHOLD_MS,
    SettingsPatchError,
    operator_only,
    parse_patch,
)
from helpers.source import trees_with
from helpers.wait import HANG_SECONDS, wait_until

SRC = Path(__file__).resolve().parents[1] / "src" / "hagent_app"
APP_PID = 100


# ------------------------------------------------------------ stall watch


class WatchClock:
    """The clock of a watch. It does not run on a slow host: only the test
    moves it. During a block, each step of the watch thread moves it by 0.25 s.
    Call it in the event loop."""

    def __init__(self) -> None:
        self.now = 100.0
        self.steps = 0
        self.end = 0.0
        self.done = threading.Event()
        self._loop_thread = threading.get_ident()

    def __call__(self) -> float:
        if threading.get_ident() != self._loop_thread:
            self.steps += 1
            if self.now < self.end and self._loop_waits():
                self.now += 0.25
                if self.now >= self.end:
                    self.done.set()
        return self.now

    def _loop_waits(self) -> bool:
        frame = sys._current_frames()[self._loop_thread]
        return frame.f_code is threading.Condition.wait.__code__


def _block_the_loop(clock: WatchClock, seconds: float) -> None:
    clock.end = clock.now + seconds
    assert clock.done.wait(HANG_SECONDS)


async def test_a_blocked_loop_logs_one_stall_with_the_stack(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = WatchClock()
    watch = LoopWatch(
        stall_seconds=0.5, beat_seconds=0.05, fallback_seconds=None, clock=clock
    )
    watch.stall_seconds = 0.5
    caplog.set_level(logging.WARNING, logger="hagent_app.diagnostics.loop_watch")
    watch.start()
    try:
        await wait_until(lambda: len(watch._beats) > 0)
        _block_the_loop(clock, 1.25)
        await wait_until(lambda: "runs again" in caplog.text)
        # The watch looks again: there is no second record.
        steps = clock.steps
        await wait_until(lambda: clock.steps >= steps + 3)
    finally:
        watch.stop()
    records = [r.getMessage() for r in caplog.records]
    starts = [m for m in records if "ran no callback" in m]
    ends = [m for m in records if "runs again" in m]
    assert len(starts) == 1
    assert len(ends) == 1
    assert starts[0].startswith(LOG_PREFIX)
    # The stack names the blocking call, innermost last.
    assert "_block_the_loop" in starts[0]
    assert "clock.done.wait(HANG_SECONDS)" in starts[0]
    snap = watch.snapshot()
    assert snap["stall_count"] == 1
    assert not snap["stalled"]
    stall = snap["stalls"][0]
    assert 0.9 <= stall["seconds"] <= 1.3
    assert not stall["starved"]
    assert any("_block_the_loop" in line for line in stall["stack"])
    assert snap["max_lag_seconds"] >= 0.9


async def test_a_healthy_loop_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    clock = WatchClock()
    watch = LoopWatch(
        stall_seconds=0.5, beat_seconds=0.05, fallback_seconds=None, clock=clock
    )
    caplog.set_level(logging.WARNING, logger="hagent_app.diagnostics.loop_watch")
    watch.start()
    try:
        # Two thresholds of time. Between two steps of the clock, the loop
        # gives a heartbeat and the watch thread looks.
        for _ in range(20):
            steps, beats = clock.steps, len(watch._beats)
            await wait_until(
                lambda steps=steps, beats=beats: (  # type: ignore[misc]
                    clock.steps > steps and len(watch._beats) > beats
                )
            )
            clock.now += 0.05
    finally:
        watch.stop()
    assert not caplog.records
    snap = watch.snapshot()
    assert snap["stall_count"] == 0
    assert snap["recent_max_lag_seconds"] < 0.5
    assert not snap["running"]


def test_a_starved_watch_thread_records_a_stall(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # A call that holds the GIL stops the watch thread too. When the loop
    # ran first, the watch records a closed stall with no stack.
    now = [100.0]
    watch = LoopWatch(stall_seconds=1.0, fallback_seconds=None, clock=lambda: now[0])
    caplog.set_level(logging.WARNING, logger="hagent_app.diagnostics.loop_watch")
    watch._last_beat = 99.9
    watch._last_lag = 4.8
    watch._check(100.0, starved=True, late=5.0)
    snap = watch.snapshot()
    assert snap["stall_count"] == 1
    stall = snap["stalls"][0]
    assert stall["starved"] is True
    assert stall["seconds"] == 5.0
    assert not snap["stalled"]
    message = caplog.records[0].getMessage()
    assert "held the GIL" in message
    assert "the process did not run (swap, CPU limit)" in message


def test_a_stall_counts_from_the_due_time_of_the_heartbeat(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # TASK-231.1: the next heartbeat is due one beat after the last one. A
    # pause shorter than the threshold past that time is no stall, also
    # when the last heartbeat is older than the threshold.
    watch = LoopWatch(stall_seconds=0.5, beat_seconds=0.25, fallback_seconds=None)
    caplog.set_level(logging.WARNING, logger="hagent_app.diagnostics.loop_watch")
    watch._last_beat = 100.0
    watch._check(100.7, starved=False, late=0.0)
    assert watch.snapshot()["stall_count"] == 0
    assert not caplog.records
    watch._check(101.05, starved=False, late=0.0)
    assert watch.snapshot()["stall_count"] == 1
    assert "ran no callback for 0.8 s" in caplog.records[0].getMessage()


def test_the_pulse_is_the_largest_lag_of_each_second() -> None:
    now = [200.0]
    watch = LoopWatch(fallback_seconds=None, clock=lambda: now[0])
    watch._beats.extend(
        [(196.5, 0.010), (196.6, 0.300), (198.2, 0.002), (199.5, 0.040), (199.9, 0.1)]
    )
    assert watch.pulse_ms() == 100
    history = watch.pulse_history(5)
    # Oldest first: 4 s ago, 3 s ago (two beats), 2 s ago (none), 1 s ago,
    # this second.
    assert history == [None, 300, None, 2, 100]
    assert len(watch.pulse_history()) == 120


def test_a_pulse_covers_the_beats_since_the_last_pulse() -> None:
    # TASK-231.1: the pulse task wakes a little more than 1 s after the
    # last pulse. A beat in that gap is in the next pulse, not in none.
    now = [200.0]
    watch = LoopWatch(fallback_seconds=None, clock=lambda: now[0])
    watch._last_beat = 200.0
    watch._beats.append((199.5, 0.040))
    assert watch.pulse_ms() == 40
    now[0] = 201.2
    watch._last_beat = 201.2
    watch._beats.extend([(200.1, 0.090), (201.1, 0.020)])
    assert watch.pulse_ms() == 90
    # The next pulse does not take a beat of the last one again.
    now[0] = 202.2
    watch._last_beat = 202.2
    assert watch.pulse_ms() == 0
    # After a long time with no pulse, a pulse looks back at most 2 s.
    watch._beats.append((210.0, 0.300))
    now[0] = 300.0
    watch._last_beat = 300.0
    assert watch.pulse_ms() == 0


def test_the_log_limit_holds_back_stall_records(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # TASK-231.1: at most one stall record each 60 s, then one summary
    # record with the count. The API keeps each stall.
    watch = LoopWatch(stall_seconds=0.5, beat_seconds=0.25, fallback_seconds=None)
    caplog.set_level(logging.WARNING, logger="hagent_app.diagnostics.loop_watch")

    def stall_and_end(at: float) -> None:
        watch._last_beat = at
        watch._check(at + 1.0, starved=False, late=0.0)
        watch._beats.append((at + 1.1, 0.85))
        watch._last_beat = at + 1.1
        watch._check(at + 1.2, starved=False, late=0.0)
        watch._flush_held(at + 1.2)

    stall_and_end(100.0)
    assert len(caplog.records) == 2  # the stack record and the end record
    assert "loop thread stack" in caplog.records[0].getMessage()
    stall_and_end(110.0)
    stall_and_end(120.0)
    # A starved stall shares the same limit.
    watch._last_beat = 129.9
    watch._last_lag = 2.0
    watch._check(130.0, starved=True, late=2.0)
    assert len(caplog.records) == 2
    assert watch.snapshot()["stall_count"] == 4
    assert len(watch.snapshot()["stalls"]) == 4
    # The time of the limit ends: one summary record, with no new stall.
    watch._last_beat = 101.0 + LOG_LIMIT_SECONDS
    watch._flush_held(101.0 + LOG_LIMIT_SECONDS)
    assert len(caplog.records) == 3
    summary = caplog.records[2].getMessage()
    assert summary.startswith(f"{LOG_PREFIX}: 3 more stalls in 60 s had no record")
    assert "the longest was 2.0 s" in summary
    # The next stall gets its stack record again.
    stall_and_end(200.0)
    assert len(caplog.records) == 5
    assert "loop thread stack" in caplog.records[3].getMessage()


def test_a_closed_stall_takes_the_largest_lag_after_it() -> None:
    # The watch can wake after the second heartbeat after a stall. The
    # length then comes from the first one, not from the last lag.
    watch = LoopWatch(stall_seconds=1.0, fallback_seconds=None)
    watch._open_beat = 10.0
    watch._beats.extend([(9.0, 0.5), (10.0, 0.0), (13.1, 3.0), (13.3, 0.01)])
    watch._last_lag = 0.01
    stall = Stall(started_at=datetime.now(UTC), stack=[], starved=False)
    watch._close(stall)
    assert stall.seconds == 3.0


async def test_a_restart_drops_a_stall_that_was_open_at_stop() -> None:
    watch = LoopWatch(beat_seconds=0.05, fallback_seconds=None)
    watch._open = Stall(started_at=datetime.now(UTC), stack=[], starved=False)
    watch.start()
    try:
        assert watch._open is None
    finally:
        watch.stop()


def test_no_rearm_after_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[float] = []
    monkeypatch.setattr(
        faulthandler, "dump_traceback_later", lambda t, **_k: calls.append(t)
    )
    watch = LoopWatch(fallback_seconds=10.0)
    watch._stop.set()
    watch._rearm(1.0)
    assert calls == []


def test_the_watch_thread_ends_when_the_loop_closes() -> None:
    loop = asyncio.new_event_loop()
    watch = LoopWatch(beat_seconds=0.05, fallback_seconds=None)

    async def _start() -> None:
        watch.start()

    loop.run_until_complete(_start())
    thread = watch._thread
    assert thread is not None
    loop.close()
    thread.join(HANG_SECONDS)
    assert not thread.is_alive()


def test_a_failing_fallback_turns_itself_off(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[float] = []

    def broken(timeout: float, **_kwargs: object) -> None:
        calls.append(timeout)
        raise ValueError

    monkeypatch.setattr(faulthandler, "dump_traceback_later", broken)
    watch = LoopWatch(fallback_seconds=10.0)
    watch._rearm(1.0)
    watch._rearm(5.0)
    assert calls == [10.0]
    assert len(caplog.records) == 1


async def test_the_watch_stops_and_starts_cleanly() -> None:
    watch = LoopWatch(beat_seconds=0.05, fallback_seconds=None)
    watch.start()
    watch.start()  # a second start does nothing
    assert watch.running
    watch.stop()
    watch.stop()
    assert watch.snapshot()["running"] is False
    with pytest.raises(ValueError, match="stall_seconds"):
        watch.stall_seconds = 0.1


# ------------------------------------------------------------ /proc fixture


def _process(  # noqa: PLR0913 - one fixture process
    root: Path,
    pid: int,
    ppid: int,
    *,
    name: str = "python3",
    uid: int = 0,
    rss_kib: int = 1000,
    swap_kib: int = 10,
    pss_kib: int | None = 800,
    cmdline: bytes = b"python3\0",
) -> None:
    folder = root / str(pid)
    folder.mkdir(parents=True)
    (folder / "status").write_text(
        f"Name:\t{name}\nPPid:\t{ppid}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n"
        f"VmRSS:\t{rss_kib} kB\nRssAnon:\t{rss_kib - 100} kB\n"
        f"RssFile:\t100 kB\nVmSwap:\t{swap_kib} kB\n",
        encoding="utf-8",
    )
    if pss_kib is not None:
        (folder / "smaps_rollup").write_text(
            f"Rss: {rss_kib} kB\nPss: {pss_kib} kB\nSwapPss: {swap_kib} kB\n",
            encoding="utf-8",
        )
    (folder / "cmdline").write_bytes(cmdline)


def _proc_tree(root: Path) -> Owners:
    """s6 (1) -> app (100) -> chain (200) -> init (201) -> worker (202) ->
    child (203); app -> render worker (300); app -> sandbox run (400, UID
    200002); app -> git (500)."""
    _process(root, 1, 0, name="s6-svscan", rss_kib=500)
    _process(root, APP_PID, 1, rss_kib=400_000, pss_kib=390_000)
    _process(root, 200, APP_PID, name="bwrap", rss_kib=2000)
    _process(root, 201, 200, name="bwrap", uid=200_001, pss_kib=None)
    _process(root, 202, 201, uid=200_001, rss_kib=90_000, pss_kib=None)
    _process(root, 203, 202, name="bash", uid=200_001, pss_kib=None)
    _process(
        root,
        300,
        APP_PID,
        rss_kib=30_000,
        cmdline=b"python3\0-I\0-m\0hagent_app.pipeline.rules.render_worker\0",
    )
    _process(root, 400, APP_PID, name="python3", uid=200_002, pss_kib=None)
    _process(root, 500, APP_PID, name="git", rss_kib=5000)
    # A kernel thread or a zombie has no VmRSS: the report skips it.
    (root / "600").mkdir()
    (root / "600" / "status").write_text("Name:\tzombie\nPPid:\t1\n")
    return Owners(
        app_pid=APP_PID,
        worker_chains={200: "a" * 32},
        sandbox_uids={200_001: "a" * 32, 200_002: "b" * 32},
    )


def test_processes_get_their_role_and_agent(tmp_path: Path) -> None:
    owners = _proc_tree(tmp_path)
    found = {p.pid: p for p in scan_processes(owners, tmp_path)}
    assert set(found) == {1, APP_PID, 200, 201, 202, 203, 300, 400, 500}
    assert found[APP_PID].role == "app"
    for pid in (200, 201, 202, 203):
        assert found[pid].role == "code_worker"
        assert found[pid].agent_id == "a" * 32
    assert found[300].role == "render_worker"
    assert (found[400].role, found[400].agent_id) == ("sandbox", "b" * 32)
    assert found[500].role == "child"
    assert found[1].role == "other"
    app = found[APP_PID]
    assert app.rss_bytes == 400_000 * 1024
    assert app.pss_bytes == 390_000 * 1024
    assert app.swap_bytes == 10 * 1024
    assert app.rss_anon_bytes == (400_000 - 100) * 1024
    assert found[202].pss_bytes is None


def test_the_totals_add_up_per_role_and_agent(tmp_path: Path) -> None:
    owners = _proc_tree(tmp_path)
    report = memory_report(owners, tmp_path, tmp_path / "no-cgroup")
    totals = report["totals"]
    assert totals["all"]["processes"] == 9
    assert totals["all"]["rss_bytes"] == sum(
        p["rss_bytes"] for p in report["processes"]
    )
    assert not totals["all"]["pss_complete"]
    worker = totals["roles"]["code_worker"]
    assert worker["processes"] == 4
    agents = {a["agent_id"]: a for a in totals["agents"]}
    assert agents["a" * 32]["processes"] == 4
    assert agents["b" * 32]["processes"] == 1
    # Largest first; no command line in the response.
    assert report["processes"][0]["pid"] == APP_PID
    assert "cmdline" not in report["processes"][0]
    assert report["cgroup"]["available"] is False


def _cgroup_v2(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "memory.stat").write_text(
        "anon 734003200\nfile 314572800\nkernel 20971520\nshmem 1048576\n"
        "slab 10485760\nsock 4096\n",
        encoding="utf-8",
    )
    (root / "memory.current").write_text("1073741824\n", encoding="utf-8")
    (root / "memory.peak").write_text("1400000000\n", encoding="utf-8")
    (root / "memory.max").write_text("max\n", encoding="utf-8")
    (root / "memory.swap.current").write_text("268435456\n", encoding="utf-8")
    (root / "memory.pressure").write_text(
        "some avg10=1.50 avg60=0.40 avg300=0.10 total=123456\n"
        "full avg10=0.75 avg60=0.20 avg300=0.05 total=65432\n",
        encoding="utf-8",
    )
    (root / "cpu.stat").write_text(
        "usage_usec 900\nnr_periods 40\nnr_throttled 3\nthrottled_usec 2500000\n",
        encoding="utf-8",
    )


def test_cgroup_v2_in_a_cgroup_namespace(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "self" / "cgroup").write_text("0::/\n", encoding="utf-8")
    _cgroup_v2(tmp_path / "cg")
    report = cgroup_report(proc, tmp_path / "cg")
    assert report["available"] is True
    assert report["version"] == 2
    assert report["anon_bytes"] == 734003200
    assert report["file_bytes"] == 314572800
    assert report["current_bytes"] == 1073741824
    assert report["swap_bytes"] == 268435456
    assert report["max_bytes"] is None
    assert report["stat"]["sock"] == 4096
    assert report["memory_pressure"]["some"]["avg10"] == 1.5
    assert report["memory_pressure"]["full"]["total_usec"] == 65432
    assert report["cpu"]["nr_throttled"] == 3
    assert report["cpu"]["throttled_usec"] == 2500000


def test_cgroup_v2_below_the_root(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "self" / "cgroup").write_text("0::/docker/abc\n", encoding="utf-8")
    _cgroup_v2(tmp_path / "cg" / "docker" / "abc")
    report = cgroup_report(proc, tmp_path / "cg")
    assert report["available"] is True
    assert report["anon_bytes"] == 734003200


def test_cgroup_v1_fallback(tmp_path: Path) -> None:
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "self" / "cgroup").write_text(
        "12:cpu,cpuacct:/\n4:memory:/\n", encoding="utf-8"
    )
    folder = tmp_path / "cg" / "memory"
    folder.mkdir(parents=True)
    (folder / "memory.stat").write_text(
        "total_rss 500\ntotal_cache 300\ntotal_shmem 0\ntotal_swap 7\n"
    )
    (folder / "memory.usage_in_bytes").write_text("800\n")
    (folder / "memory.limit_in_bytes").write_text(str(1 << 62) + "\n")
    report = cgroup_report(proc, tmp_path / "cg")
    assert report["version"] == 1
    assert (report["anon_bytes"], report["file_bytes"]) == (500, 300)
    assert report["current_bytes"] == 800
    assert report["max_bytes"] is None


def test_the_live_proc_scan_finds_this_process() -> None:
    owners = Owners(app_pid=os.getpid(), worker_chains={}, sandbox_uids={})
    found = [p for p in scan_processes(owners) if p.role == "app"]
    assert len(found) == 1
    assert found[0].rss_bytes > 0


# ------------------------------------------------------------ tracemalloc


def test_the_allocation_trace_reports_growth() -> None:
    if tracemalloc.is_tracing():
        pytest.skip("tracemalloc already runs in this process")
    trace = AllocationTrace()
    assert trace.status()["enabled"] is False
    trace.enable()
    try:
        held = [bytearray(1024) for _ in range(2000)]
        report = trace.report(5)
        assert report["enabled"] is True
        assert report["traced_bytes"] > 0
        assert report["growth"]
        assert any("test_diagnostics.py" in g["where"] for g in report["growth"])
        assert len(report["largest"]) <= 5
        del held
    finally:
        trace.disable()
    assert not tracemalloc.is_tracing()


def _alloc_growth(count: int) -> list[bytearray]:
    return [bytearray(1024) for _ in range(count)]


def test_growth_is_against_the_previous_report() -> None:
    # A site that grew before the last report and not after it is not in
    # the growth list of the next report.
    if tracemalloc.is_tracing():
        pytest.skip("tracemalloc already runs in this process")
    trace = AllocationTrace()
    trace.enable()
    try:
        held = _alloc_growth(2000)
        first = trace.report(50)
        assert any(g["size_diff_bytes"] >= 1_000_000 for g in first["growth"]), first[
            "growth"
        ]
        second = trace.report(50)
        assert all(g["size_diff_bytes"] < 1_000_000 for g in second["growth"])
        assert second["since"] is not None
        more = _alloc_growth(2000)
        third = trace.report(50)
        assert any(g["size_diff_bytes"] >= 1_000_000 for g in third["growth"])
        del held, more
    finally:
        trace.disable()


def test_a_second_enable_keeps_the_frame_count() -> None:
    if tracemalloc.is_tracing():
        pytest.skip("tracemalloc already runs in this process")
    trace = AllocationTrace()
    trace.enable(5)
    try:
        trace.enable()
        assert tracemalloc.get_traceback_limit() == 5
        assert trace.status()["frames"] == 5
    finally:
        trace.disable()


def test_a_trace_of_another_user_stays_on() -> None:
    if tracemalloc.is_tracing():
        pytest.skip("tracemalloc already runs in this process")
    tracemalloc.start(3)
    try:
        trace = AllocationTrace()
        trace.enable()
        assert trace.status()["frames"] == 3
        trace.disable()
        assert tracemalloc.is_tracing()
    finally:
        tracemalloc.stop()


# ------------------------------------------------------------ routes


class _Db:
    async def run(self, fn: Any) -> Any:
        class _Conn:
            def execute(self, _sql: str) -> Any:
                class _Rows:
                    def fetchall(self) -> list[tuple[int, str]]:
                        return [(200_001, "a" * 32)]

                return _Rows()

        return fn(_Conn())


class _Ctx:
    db = _Db()


async def _client(component: DiagnosticsComponent) -> TestClient[Any, Any]:
    server = HttpServer()
    server.add_routes(component.routes())
    await component.start(_Ctx())  # type: ignore[arg-type]
    client: TestClient[Any, Any] = TestClient(TestServer(server.make_app()))
    await client.start_server()
    return client


async def test_the_routes_give_the_documented_shape(tmp_path: Path) -> None:
    _proc_tree(tmp_path / "proc")
    component = DiagnosticsComponent(
        watch=LoopWatch(beat_seconds=0.05, fallback_seconds=None),
        proc_root=tmp_path / "proc",
        cgroup_root=tmp_path / "cg",
    )
    client = await _client(component)
    try:
        status = await (await client.get("/api/diagnostics")).json()
        assert set(status) == {"now", "loop", "tracemalloc", "database", "radio"}
        # TASK-254.1: no link wired, no radio figures.
        assert status["radio"] is None
        component.radio = lambda: {"settings": {}, "counts": {"records": 3}}
        status = await (await client.get("/api/diagnostics")).json()
        assert status["radio"]["counts"] == {"records": 3}
        loop = status["loop"]
        assert loop["running"] is True
        assert loop["stall_seconds"] == 0.5
        assert loop["stall_ms"] == 500
        for key in (
            "max_lag_seconds",
            "recent_max_lag_seconds",
            "recent_mean_lag_seconds",
            "stall_count",
            "stalls",
        ):
            assert key in loop
        assert status["tracemalloc"]["enabled"] is False

        memory = await (await client.get("/api/diagnostics/memory")).json()
        assert set(memory) == {
            "now",
            "processes",
            "totals",
            "cgroup",
            "heap",
            "allocations",
        }
        heap = memory["heap"]
        assert isinstance(heap["trims"], int)
        if heap["available"]:
            # glibc (TASK-192): the heap figures of the app process.
            assert set(heap) == {
                "available",
                "heap_bytes",
                "in_use_bytes",
                "free_bytes",
                "mapped_bytes",
                "trims",
            }
            assert heap["in_use_bytes"] > 0
        assert memory["allocations"]["enabled"] is False
        process = memory["processes"][0]
        assert set(process) == {
            "pid",
            "ppid",
            "name",
            "role",
            "agent_id",
            "uid",
            "rss_bytes",
            "rss_anon_bytes",
            "rss_file_bytes",
            "swap_bytes",
            "pss_bytes",
            "swap_pss_bytes",
        }
        # The sandbox UID table names the agent of UID 200001.
        roles = {p["pid"]: (p["role"], p["agent_id"]) for p in memory["processes"]}
        assert roles[202] == ("sandbox", "a" * 32)

        changed = await client.patch("/api/diagnostics", json={"stall_seconds": 5})
        assert changed.status == 200
        assert (await changed.json())["loop"]["stall_seconds"] == 5.0
        assert component.watch.stall_seconds == 5.0

        for body in (
            {},
            {"stall_seconds": 0.1},
            {"stall_seconds": True},
            {"tracemalloc": "yes"},
            {"tracemalloc": True, "tracemalloc_frames": 99},
            {"tracemalloc_frames": 5},
            {"tracemalloc": False, "tracemalloc_frames": 5},
            {"other": 1},
        ):
            bad = await client.patch("/api/diagnostics", json=body)
            assert bad.status == 400, body
        assert not tracemalloc.is_tracing()
        bad_top = await client.get("/api/diagnostics/memory?top=0")
        assert bad_top.status == 400
    finally:
        await client.close()
        await component.stop()


async def test_the_stall_threshold_is_a_setting_in_ms(tmp_path: Path) -> None:
    # TASK-231.1: the watch takes the setting stall_threshold_ms. The old
    # key stall_seconds stores its value in ms.
    stored = [700]
    saved: list[int] = []

    async def save(ms: int, _request: object) -> None:
        saved.append(ms)
        stored[0] = ms

    component = DiagnosticsComponent(
        watch=LoopWatch(beat_seconds=0.05, fallback_seconds=None),
        proc_root=tmp_path,
        cgroup_root=tmp_path,
        stall_threshold_ms=lambda: stored[0],
        save_stall_threshold_ms=save,
    )
    client = await _client(component)
    try:
        assert component.watch.stall_seconds == 0.7
        assert component.pulse()["stall_ms"] == 700
        assert len(component.pulse_history()["pulses"]) == 120
        changed = await client.patch("/api/diagnostics", json={"stall_seconds": 2.5})
        assert changed.status == 200
        assert saved == [2500]
        loop = (await changed.json())["loop"]
        assert loop["stall_ms"] == 2500
        assert component.watch.stall_seconds == 2.5
    finally:
        await client.close()
        await component.stop()


def test_the_stall_setting_has_bounds_and_is_operator_only() -> None:
    assert DEFAULT_STALL_THRESHOLD_MS == 500
    assert operator_only("stall_threshold_ms")
    assert parse_patch({"stall_threshold_ms": 750}).changes() == {
        "stall_threshold_ms": 750
    }
    for bad in (499, 60_001, 0.7, True):
        with pytest.raises(SettingsPatchError):
            parse_patch({"stall_threshold_ms": bad})
    settings = SettingsComponent(env={})
    assert settings.stall_threshold_ms() == 500
    # A call before the start runs after the start read the stored values.
    calls: list[int] = []
    settings.when_loaded(lambda: calls.append(1))
    assert calls == []


async def test_the_tracemalloc_toggle(tmp_path: Path) -> None:
    if tracemalloc.is_tracing():
        pytest.skip("tracemalloc already runs in this process")
    component = DiagnosticsComponent(
        watch=LoopWatch(beat_seconds=0.05, fallback_seconds=None),
        proc_root=tmp_path,
        cgroup_root=tmp_path,
    )
    client = await _client(component)
    try:
        on = await client.patch("/api/diagnostics", json={"tracemalloc": True})
        assert (await on.json())["tracemalloc"]["enabled"] is True
        memory = await (await client.get("/api/diagnostics/memory?top=3")).json()
        allocations = memory["allocations"]
        assert allocations["enabled"] is True
        assert len(allocations["largest"]) <= 3
        assert "growth" in allocations
        off = await client.patch("/api/diagnostics", json={"tracemalloc": False})
        assert (await off.json())["tracemalloc"]["enabled"] is False
    finally:
        await client.close()
        await component.stop()
    assert not tracemalloc.is_tracing()


# ------------------------------------------------------------ scope


def test_no_agent_tool_reaches_the_diagnostics_area() -> None:
    # No tool of any group names the area.
    for tool in ALL_TOOLS:
        assert "diagnostic" not in tool.name
        assert "diagnostic" not in tool.group
    # Only the composition root and the area itself import it: the tools,
    # the code runtime (and so each call of a code worker), the manage
    # reader and the client library never hold a handle to it.
    importers = []
    for path, tree in trees_with(SRC, "diagnostics"):
        if path.relative_to(SRC).parts[0] == "diagnostics":
            continue
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            if any(n.startswith("hagent_app.diagnostics") for n in names):
                importers.append(path.relative_to(SRC).as_posix())
    assert importers == ["app.py"]


async def test_the_ingress_guard_refuses_other_addresses() -> None:
    component = DiagnosticsComponent(
        watch=LoopWatch(beat_seconds=0.05, fallback_seconds=None)
    )

    class _GuardCtx:
        config = Config(ha_url="ws://x", ha_token="t" * 20, data_dir=Path())

    guard = IngressGuard()
    await guard.start(_GuardCtx())  # type: ignore[arg-type]
    server = HttpServer()
    server.add_middleware(guard.middleware)
    server.add_routes(component.routes())
    async with TestClient(TestServer(server.make_app())) as client:
        # The test client connects from 127.0.0.1, which the default
        # allowed addresses (the Supervisor only) do not hold.
        for method, path in (
            ("GET", "/api/diagnostics"),
            ("GET", "/api/diagnostics/memory"),
            ("PATCH", "/api/diagnostics"),
        ):
            response = await client.request(method, path, json={})
            assert response.status == 403, path
    await guard.stop()
