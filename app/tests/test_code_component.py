"""Tests of the code component (task-66.4): the wiring around the runtime.

The workers themselves are in ``test_code_runtime.py``. These tests use
small fakes for HA and the other components, and a real database.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from hagent_app.code import CodeComponent
from hagent_app.envs.builder import CURRENT, EnvBuilder
from hagent_app.http.events import ChangeEvents
from hagent_app.storage import Database
from helpers.wait import wait_until

AGENT = "a" * 32


class FakeHA:
    def __init__(self) -> None:
        self.up = asyncio.Event()
        self.state = "RUNNING"
        self.commands: list[dict[str, Any]] = []

    @property
    def connected(self) -> bool:
        return self.up.is_set()

    async def wait_connected(self) -> None:
        await self.up.wait()

    async def command(self, message: dict[str, Any]) -> Any:
        self.commands.append(message)
        return {"time_zone": "Europe/Berlin", "state": self.state}


@dataclass
class FakeCtx:
    db: Database
    ha: FakeHA


@dataclass
class FakeEnvService:
    builder: EnvBuilder
    on_built: list[Any] = field(default_factory=list)


@dataclass
class FakeEnvs:
    service: FakeEnvService


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    database = await Database.open(tmp_path / "hagent.db")
    yield database
    await database.close()


def component(
    tmp_path: Path, flag: list[bool], events: ChangeEvents | None = None
) -> tuple[CodeComponent, FakeEnvs]:
    envs = FakeEnvs(FakeEnvService(EnvBuilder(tmp_path / "envs", tmp_path / "cache")))
    code = CodeComponent(
        events,
        code_agents=lambda: flag[0],
        max_workers=lambda: 4,
        sandbox_limits=dict,
        workspace_quota_mb=lambda: None,
        workspace_max_entries=lambda: None,
        envs=envs,  # type: ignore[arg-type]
        idle_check_seconds=3600,
        running_poll_seconds=0.01,
    )
    return code, envs


async def test_with_the_flag_off_the_component_starts_no_worker(
    tmp_path: Path, db: Database
) -> None:
    flag = [False]
    code, _ = component(tmp_path, flag)
    ha = FakeHA()
    await code.start(FakeCtx(db, ha))  # type: ignore[arg-type]
    try:
        assert not code.enabled()
        calls: list[str] = []
        runtime = code.runtime
        assert runtime is not None

        async def prestart() -> int:
            calls.append("prestart")
            return 0

        runtime.prestart = prestart  # type: ignore[method-assign]
        ha.up.set()
        await asyncio.sleep(0.05)
        assert calls == []
        assert runtime.live_workers() == {}
        # With the flag off, the component sends no command to HA.
        assert ha.commands == []
    finally:
        await code.stop()


async def test_workers_start_after_the_ha_connection(
    tmp_path: Path, db: Database
) -> None:
    flag = [True]
    code, _ = component(tmp_path, flag)
    ha = FakeHA()
    calls: list[str] = []
    await code.start(FakeCtx(db, ha))  # type: ignore[arg-type]
    try:
        runtime = code.runtime
        assert runtime is not None

        async def prestart() -> int:
            calls.append("prestart")
            return 0

        runtime.prestart = prestart  # type: ignore[method-assign]
        await asyncio.sleep(0.05)
        assert calls == []
        ha.up.set()
        await wait_until(lambda: calls == ["prestart"])
        assert str(code._time_zone) == "Europe/Berlin"
    finally:
        await code.stop()


async def test_the_build_comes_from_the_current_link(
    tmp_path: Path, db: Database
) -> None:
    """TASK-66.3 note R1: the build in force comes from the link ``current``,
    not from the database. The builder keeps the builds that workers use."""
    flag = [True]
    code, envs = component(tmp_path, flag)
    await code.start(FakeCtx(db, FakeHA()))  # type: ignore[arg-type]
    try:
        runtime = code.runtime
        assert runtime is not None
        builder = envs.service.builder
        assert runtime.parts.build(AGENT) is None
        folder = builder.folder(AGENT)
        (folder / "b-one").mkdir(parents=True)
        (folder / CURRENT).symlink_to("b-one")
        assert runtime.parts.build(AGENT) == folder / "b-one"
        assert builder.in_use == runtime.builds_in_use
        assert envs.service.on_built
    finally:
        await code.stop()
    assert envs.service.on_built == []


async def test_turning_the_flag_off_stops_each_worker(
    tmp_path: Path, db: Database
) -> None:
    flag = [True]
    events = ChangeEvents()
    code, _ = component(tmp_path, flag, events)
    await code.start(FakeCtx(db, FakeHA()))  # type: ignore[arg-type]
    try:
        runtime = code.runtime
        assert runtime is not None
        stops: list[str] = []

        async def stop_all(reason: str = "stopped") -> None:
            stops.append(reason)

        runtime.stop_all = stop_all  # type: ignore[method-assign]
        events.publish("settings", "updated", "settings")
        await asyncio.sleep(0)
        assert stops == []
        flag[0] = False
        events.publish("settings", "updated", "settings")
        await wait_until(lambda: stops == ["code_agents_off"])
        assert not code.enabled()
    finally:
        await code.stop()


async def test_workers_wait_for_the_end_of_the_ha_boot(
    tmp_path: Path, db: Database
) -> None:
    """The imports of the workers must not slow down the HA boot: the first
    starts wait until HA reports the state RUNNING."""
    flag = [True]
    code, _ = component(tmp_path, flag)
    ha = FakeHA()
    ha.state = "STARTING"
    calls: list[str] = []
    await code.start(FakeCtx(db, ha))  # type: ignore[arg-type]
    try:
        runtime = code.runtime
        assert runtime is not None

        async def prestart() -> int:
            calls.append("prestart")
            return 0

        runtime.prestart = prestart  # type: ignore[method-assign]
        ha.up.set()
        await wait_until(lambda: len(ha.commands) >= 3)
        assert calls == []
        ha.state = "RUNNING"
        await wait_until(lambda: calls == ["prestart"])
    finally:
        await code.stop()
