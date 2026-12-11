"""The host memory guard of the sandbox (TASK-189, ``sandbox/host_guard.py``).

The decision tests use fake readings: no test allocates real memory. The
run tests stop a real sandbox run with a fake reading of the host.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable, Mapping
from pathlib import Path

import pytest
from hagent_app.sandbox.component import SandboxComponent
from hagent_app.sandbox.host_guard import (
    COOLDOWN_SECONDS,
    LAST_MAX_AGE_SECONDS,
    MIN_STOP_MB,
    GuardedRun,
    HostMemory,
    HostMemoryGuard,
    Thresholds,
    choose_victim,
    parse_meminfo,
    parse_pressure,
    shortage,
)
from hagent_app.sandbox.launcher import MIB, Runtime
from hagent_app.sandbox.service import EffectiveLimits, Sandbox, SandboxUids
from hagent_app.settings.component import SettingsComponent
from hagent_app.settings.model import (
    DEFAULT_SANDBOX_MEMORY_GUARD,
    GENERAL_SETTINGS,
    SettingsPatchError,
    operator_only,
    parse_patch,
    setting_names,
)
from hagent_app.storage import Database
from hagent_app.workspace import Workspaces
from helpers.sandbox import host_runtime
from helpers.sandbox import open_to_others as _open_to_others
from helpers.wait import HANG_SECONDS

AGENT_A = "a" * 32
ON = Thresholds(min_available_mb=256, pressure_percent=20)

MEMINFO = """\
MemTotal:        5976000 kB
MemFree:          120000 kB
MemAvailable:     200000 kB
SwapTotal:       2000000 kB
"""
PSI = """\
some avg10=41.50 avg60=20.00 avg300=5.00 total=123456
full avg10=25.25 avg60=10.00 avg300=2.00 total=65432
"""


def test_the_readings_parse() -> None:
    assert parse_meminfo(MEMINFO) == 200000 * 1024
    assert parse_meminfo("MemTotal: 1 kB\n") is None
    assert parse_pressure(PSI) == pytest.approx(25.25)
    # Only the "full" line counts; a kernel without it gives no value.
    assert parse_pressure("some avg10=90.00 avg60=1 avg300=1 total=1\n") is None
    assert parse_pressure("full avg10=x\n") is None


def test_the_host_is_short_below_the_floor_or_above_the_pressure() -> None:
    assert shortage(HostMemory(100 * MIB, 0.0), ON) == "available"
    assert shortage(HostMemory(1000 * MIB, 30.0), ON) == "pressure"
    assert shortage(HostMemory(1000 * MIB, 20.0), ON) is None
    # An unknown value never counts: a host without PSI uses the available
    # memory only, and a missing meminfo stops nothing.
    assert shortage(HostMemory(1000 * MIB, None), ON) is None
    assert shortage(HostMemory(None, None), ON) is None
    assert shortage(HostMemory(None, 50.0), ON) == "pressure"
    # 0 turns a check off.
    off = Thresholds(min_available_mb=0, pressure_percent=0)
    assert shortage(HostMemory(1 * MIB, 100.0), off) is None


def test_the_victim_is_the_largest_run_above_the_floor() -> None:
    assert choose_victim({1: 300 * MIB, 2: 900 * MIB, 3: 500 * MIB}) == 2
    # A small run does not stop: the cause is elsewhere.
    assert choose_victim({1: (MIN_STOP_MB - 1) * MIB}) is None
    assert choose_victim({}) is None
    # A tie gives the lower key, so the choice is stable.
    assert choose_victim({5: 200 * MIB, 4: 200 * MIB}) == 4


class _Host:
    """A fake host for the guard: the readings, the run sizes and the
    kills."""

    def __init__(self) -> None:
        self.memory = HostMemory(1000 * MIB, 0.0)
        self.sizes: dict[int, int] = {}
        self.killed: list[int] = []
        self.now = 1000.0
        self.alive: set[int] = set()

    def usage(self, pids: Iterable[int]) -> Mapping[int, int]:
        return {pid: self.sizes.get(pid, 0) for pid in pids}

    def guard(self, thresholds: Thresholds = ON) -> HostMemoryGuard:
        return HostMemoryGuard(
            lambda: thresholds,
            read=lambda: self.memory,
            usage=self.usage,
            kill=self.killed.append,
            clock=lambda: self.now,
        )

    def add(self, guard: HostMemoryGuard, pid: int, size_mb: int) -> GuardedRun:
        self.sizes[pid] = size_mb * MIB
        self.alive.add(pid)
        return guard.add(pid, lambda: pid in self.alive)


def test_the_guard_stops_the_largest_run_when_memory_is_short() -> None:
    host = _Host()
    guard = host.guard()
    small = host.add(guard, 101, 200)
    large = host.add(guard, 102, 900)
    assert guard.check() is None
    assert host.killed == []
    host.memory = HostMemory(100 * MIB, None)
    stopped = guard.check()
    assert stopped is large
    assert host.killed == [102]
    assert large.stopped
    assert large.memory_bytes == 900 * MIB
    assert not small.stopped
    assert guard.stops == 1


def test_the_guard_waits_for_the_cooldown_before_the_next_stop() -> None:
    host = _Host()
    guard = host.guard()
    host.add(guard, 101, 200)
    large = host.add(guard, 102, 900)
    host.memory = HostMemory(100 * MIB, None)
    assert guard.check() is large
    guard.remove(large)
    host.alive.discard(102)
    host.now += COOLDOWN_SECONDS - 0.5
    assert guard.check() is None
    host.now += 1.0
    # The available memory reacts at once: after the cool-down, a host that
    # is still short loses the next run.
    second = guard.check()
    assert second is not None
    assert host.killed == [102, 101]


def test_a_second_pressure_stop_needs_a_reading_below_the_threshold() -> None:
    host = _Host()
    guard = host.guard()
    host.add(guard, 101, 200)
    large = host.add(guard, 102, 900)
    host.memory = HostMemory(1000 * MIB, 40.0)
    assert guard.check() is large
    guard.remove(large)
    # avg10 decays over seconds: the pressure of the same episode does not
    # stop a second run, also after the cool-down.
    host.now += 60.0
    assert guard.check() is None
    host.memory = HostMemory(1000 * MIB, 10.0)
    assert guard.check() is None
    host.memory = HostMemory(1000 * MIB, 40.0)
    assert guard.check() is not None
    assert host.killed == [102, 101]


def test_a_stop_for_available_memory_also_needs_the_pressure_to_fall() -> None:
    """A stop for low available memory while the pressure is high: the
    pressure of the same episode does not stop a second run later."""
    host = _Host()
    guard = host.guard()
    host.add(guard, 101, 200)
    large = host.add(guard, 102, 900)
    host.memory = HostMemory(100 * MIB, 40.0)
    assert guard.check() is large
    guard.remove(large)
    host.now += 1.0
    # Still short of available memory, pressure still high: the cool-down.
    assert guard.check() is None
    # The memory of the stopped run is free, but avg10 stays high.
    host.memory = HostMemory(2000 * MIB, 40.0)
    host.now += 60.0
    assert guard.check() is None
    host.memory = HostMemory(2000 * MIB, 5.0)
    assert guard.check() is None
    host.memory = HostMemory(2000 * MIB, 40.0)
    assert guard.check() is not None
    assert host.killed == [102, 101]


def test_the_guard_never_kills_an_ended_or_small_run() -> None:
    host = _Host()
    guard = host.guard()
    host.memory = HostMemory(100 * MIB, None)
    assert guard.check() is None  # no run
    host.add(guard, 101, MIN_STOP_MB - 1)
    assert guard.check() is None
    host.add(guard, 102, 900)
    host.alive.discard(102)
    assert guard.check() is None
    assert host.killed == []


def test_the_guard_is_off_with_zero_thresholds() -> None:
    host = _Host()
    guard = host.guard(Thresholds(min_available_mb=0, pressure_percent=0))
    host.add(guard, 102, 900)
    host.memory = HostMemory(1 * MIB, 100.0)
    assert guard.check() is None
    assert host.killed == []


def test_a_failed_settings_read_stops_nothing() -> None:
    host = _Host()

    def broken() -> Thresholds:
        raise RuntimeError

    guard = HostMemoryGuard(
        broken,
        read=lambda: HostMemory(1 * MIB, None),
        usage=host.usage,
        kill=host.killed.append,
    )
    host.add(guard, 102, 900)
    assert guard.check() is None
    assert host.killed == []


# ------------------------------------------------------------ real runs


@pytest.fixture(scope="module")
def runtime(tmp_path_factory: pytest.TempPathFactory) -> Runtime:
    base = tmp_path_factory.mktemp("guard")
    rt = host_runtime(base)
    status = asyncio.run(Sandbox(None, base / "data", rt, allow_same_uid=True).probe())
    if not status.available:
        pytest.skip(f"bwrap cannot run on this host: {status.reason}")
    return rt


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = await Database.open(tmp_path / "hagent.db")
    yield database
    await database.close()


def short_guard() -> HostMemoryGuard:
    """A guard on a host that is always short, where each run uses 500
    MiB. Its thread checks once each second."""
    return HostMemoryGuard(
        lambda: ON,
        read=lambda: HostMemory(10 * MIB, None),
        usage=lambda pids: dict.fromkeys(pids, 500 * MIB),
    )


def _limits() -> EffectiveLimits:
    return EffectiveLimits(
        cpu_seconds=10,
        wall_seconds=3600,
        memory_mb=1024,
        processes=64,
        run_memory_mb=65536,
        output_kb=32,
        runs_per_turn=100,
    )


async def test_the_guard_stops_a_workspace_run_with_a_note(
    runtime: Runtime, tmp_path: Path, db: Database
) -> None:
    _open_to_others(tmp_path)
    guard = short_guard()
    guard.start()
    try:
        sandbox = Sandbox(
            SandboxUids(db),
            tmp_path / "data",
            runtime,
            allow_same_uid=True,
            memory_guard=guard,
        )
        assert (await sandbox.probe()).available
        workspace = Workspaces(tmp_path / "data" / "workspaces", lambda: 1).get(AGENT_A)
        async with asyncio.timeout(HANG_SECONDS):
            data = await sandbox.run(workspace, _limits(), "bash", "sleep 3600")
    finally:
        guard.close()
    assert data["limit"] == "host_memory", data

    assert any(
        n.startswith("limit host_memory: the host was short of memory")
        and "500 MiB" in n
        for n in data["notes"]
    ), data
    assert guard.stops == 1


async def test_the_guard_never_stops_a_scratch_run(
    runtime: Runtime, tmp_path: Path, db: Database
) -> None:
    """A rule script runs in a scratch run: the guard does not stop it."""
    guard = short_guard()
    guard.start()
    try:
        sandbox = Sandbox(
            SandboxUids(db),
            tmp_path / "data",
            runtime,
            allow_same_uid=True,
            memory_guard=guard,
        )
        assert (await sandbox.probe()).available
        data = await sandbox.run_scratch(AGENT_A, _limits(), "bash", "sleep 2.5")
    finally:
        guard.close()
    assert data["exit_code"] == 0, data
    assert data["limit"] is None, data
    assert guard.stops == 0


# ------------------------------------------------------------ setting


def test_the_setting_has_safe_defaults_bounds_and_is_operator_only() -> None:
    assert "sandbox_memory_guard" in GENERAL_SETTINGS
    assert "code.sandbox_memory_guard" not in setting_names()
    assert operator_only("sandbox_memory_guard")
    patch = parse_patch({"sandbox_memory_guard": {"min_available_mb": 0}})
    assert patch.changes() == {
        "sandbox_memory_guard": {"min_available_mb": 0, "pressure_percent": None}
    }
    for bad in ({"pressure_percent": 101}, {"min_available_mb": -1}, {"x": 1}):
        with pytest.raises(SettingsPatchError):
            parse_patch({"sandbox_memory_guard": bad})
    # Before the start, and with nothing stored, the defaults apply.
    assert SettingsComponent(env={}).sandbox_memory_guard() == (
        DEFAULT_SANDBOX_MEMORY_GUARD
    )
    assert DEFAULT_SANDBOX_MEMORY_GUARD["min_available_mb"] > 0
    assert DEFAULT_SANDBOX_MEMORY_GUARD["pressure_percent"] > 0


def test_the_component_reads_the_setting_with_its_defaults() -> None:
    stored = {"pressure_percent": 0}
    component = SandboxComponent(memory_guard=lambda: stored)
    thresholds = component._thresholds()
    assert thresholds == Thresholds(
        min_available_mb=DEFAULT_SANDBOX_MEMORY_GUARD["min_available_mb"],
        pressure_percent=0,
    )
    assert SandboxComponent()._thresholds() == Thresholds(
        **DEFAULT_SANDBOX_MEMORY_GUARD
    )


def test_the_status_view_shows_the_last_reading_of_the_host() -> None:
    # TASK-231.1: the System health page shows the free memory and the
    # pressure from the last check of the guard.
    host = _Host()
    host.memory = HostMemory(5 * 1024 * MIB, 0.4)
    component = SandboxComponent()
    view = component._guard_view()
    assert view["available_mb"] is None
    assert view["pressure_now_percent"] is None
    component.memory_guard = host.guard()
    component.memory_guard.check()
    view = component._guard_view()
    assert view["available_mb"] == 5 * 1024
    assert view["pressure_now_percent"] == 0.4
    assert view["stops"] == 0


def test_an_old_or_failed_reading_is_not_current() -> None:
    # TASK-231.1: the System health page must not show an old reading as
    # current. A failed read, an old reading and a stopped guard give None.
    host = _Host()
    host.memory = HostMemory(5 * 1024 * MIB, 0.4)
    guard = host.guard()

    def current() -> HostMemory | None:
        return guard.last

    guard.check()
    assert current() == host.memory
    host.now += LAST_MAX_AGE_SECONDS + 0.1
    assert current() is None
    guard.check()
    assert current() == host.memory

    def broken() -> HostMemory:
        raise OSError

    guard._read = broken
    with pytest.raises(OSError):
        guard.check()
    assert current() is None
    guard._read = lambda: host.memory
    guard.check()
    assert current() == host.memory
    guard.close()
    assert current() is None
