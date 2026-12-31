"""The interpreter settings of the app process (TASK-234, TASK-284)."""

import asyncio
import gc
import json
import os
import signal
import sys
from collections.abc import Coroutine
from pathlib import Path
from typing import Any, cast

import pytest
from hagent_app import __main__ as app_main
from hagent_app.app import AppContext
from helpers.fake_ha import FakeHA
from helpers.wait import HANG_SECONDS, WAIT_SECONDS

# Runs the app as ``python -m hagent_app`` does. Each ``gc.collect`` writes one
# line: whether the stall watch runs, and the objects that the collection
# visits. The count does not depend on the speed of the computer. A frozen
# object is not in ``gc.get_objects``.
COLLECTIONS = """
import gc, json, runpy, threading
collect = gc.collect
def record(*args):
    watched = any(t.name == "hagent-loop-watch" for t in threading.enumerate())
    print(json.dumps([watched, len(gc.get_objects())]), flush=True)
    return collect(*args)
gc.collect = record
runpy.run_module("hagent_app", run_name="__main__", alter_sys=True)
"""
# The first collection gets a stop signal.
STOPPED = """
import gc, os, runpy, signal
collect = gc.collect
def stopped(*args):
    gc.collect = collect
    os.kill(os.getpid(), signal.SIGTERM)
    return collect(*args)
gc.collect = stopped
runpy.run_module("hagent_app", run_name="__main__", alter_sys=True)
"""


class _States:
    def __init__(self) -> None:
        self.ready = asyncio.Event()

    async def wait_ready(self) -> None:
        await self.ready.wait()


def _ctx(states: _States) -> AppContext:
    return cast("AppContext", type("Ctx", (), {"states": states})())


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record ``gc.collect`` and ``gc.freeze`` instead of running them: a
    real freeze would change the garbage collection of the test process."""
    log: list[str] = []

    def collect(*_args: object) -> int:
        log.append("collect")
        return 0

    monkeypatch.setattr(gc, "collect", collect)
    monkeypatch.setattr(gc, "freeze", lambda: log.append("freeze"))
    # It visits each frozen object, so it stops the loop too (TASK-284).
    monkeypatch.setattr(gc, "get_freeze_count", lambda: log.append("count"))
    return log


async def test_freeze_waits_for_the_first_states(calls: list[str]) -> None:
    states = _States()
    task = asyncio.create_task(
        app_main.freeze_start_heap(_ctx(states), asyncio.Event())
    )
    await asyncio.sleep(0.01)
    assert calls == []
    states.ready.set()
    await asyncio.wait_for(task, WAIT_SECONDS)
    assert calls == ["collect", "freeze"]


async def test_no_freeze_after_a_stop_signal(calls: list[str]) -> None:
    stop = asyncio.Event()
    task = asyncio.create_task(app_main.freeze_start_heap(_ctx(_States()), stop))
    await asyncio.sleep(0.01)
    stop.set()
    await asyncio.wait_for(task, WAIT_SECONDS)
    assert calls == []


def _environment(fake_ha: FakeHA, tmp_path: Path) -> dict[str, str]:
    data = tmp_path / "data"
    data.mkdir()
    return {
        **os.environ,
        "HAGENT_DATA_DIR": str(data),
        "HAGENT_HA_URL": fake_ha.url,
        "HAGENT_HA_TOKEN": fake_ha.token,
        "HAGENT_PORT": "0",
        "HAGENT_CONTROL_SOCKET": str(tmp_path / "control.sock"),
    }


async def test_a_stop_signal_in_the_first_collection_ends_the_app_as_usual(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        STOPPED,
        env=_environment(fake_ha, tmp_path),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(HANG_SECONDS):
            assert await proc.wait() == 0
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def test_the_long_collection_runs_before_the_watched_start(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """TASK-284: the collection of the imported objects takes 300 ms to 1 s.
    It must end before the stall watch and the HTTP server start. Else the
    status shows Slow or Stalled after each start. The collection after the
    first states visits only the objects of the start."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        COLLECTIONS,
        env=_environment(fake_ha, tmp_path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert proc.stdout is not None
    seen: list[tuple[bool, int]] = []
    try:
        async with asyncio.timeout(HANG_SECONDS):
            while not any(watched for watched, _ in seen):
                line = await proc.stdout.readline()
                assert line, f"the app ended early: {seen}"
                seen.append(tuple(json.loads(line)))
            proc.send_signal(signal.SIGTERM)
            await proc.wait()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    unwatched = sum(count for watched, count in seen if not watched)
    [after_start] = [count for watched, count in seen if watched]
    assert unwatched > 100_000
    assert after_start < unwatched / 3, seen


def test_main_sets_the_switch_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(coro: Coroutine[Any, Any, None]) -> None:
        coro.close()

    before = sys.getswitchinterval()
    monkeypatch.setattr(asyncio, "run", fake_run)
    monkeypatch.setattr(app_main, "set_umask", lambda: None)
    try:
        assert app_main.main() == 0
        assert sys.getswitchinterval() == pytest.approx(0.001)
    finally:
        sys.setswitchinterval(before)
