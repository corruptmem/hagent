"""The interpreter settings of the app process (TASK-234)."""

import asyncio
import gc
import sys
from collections.abc import Coroutine
from typing import Any, cast

import pytest
from hagent_app import __main__ as app_main
from hagent_app.app import AppContext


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
    return log


async def test_freeze_waits_for_the_first_states(calls: list[str]) -> None:
    states = _States()
    task = asyncio.create_task(
        app_main.freeze_start_heap(_ctx(states), asyncio.Event())
    )
    await asyncio.sleep(0.01)
    assert calls == []
    states.ready.set()
    await asyncio.wait_for(task, 5)
    assert calls == ["collect", "freeze"]


async def test_no_freeze_after_a_stop_signal(calls: list[str]) -> None:
    stop = asyncio.Event()
    task = asyncio.create_task(app_main.freeze_start_heap(_ctx(_States()), stop))
    await asyncio.sleep(0.01)
    stop.set()
    await asyncio.wait_for(task, 5)
    assert calls == []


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
