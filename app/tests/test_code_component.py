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
from hagent_app.http.events import ChangeEvent, ChangeEvents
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
    asked: list[str] = field(default_factory=list)
    error: Exception | None = None

    async def build(self, agent_id: str) -> str:
        """Make the build ``b-one`` in force, or raise ``error``."""
        self.asked.append(agent_id)
        if self.error is not None:
            raise self.error
        folder = self.builder.folder(agent_id)
        (folder / "b-one").mkdir(parents=True, exist_ok=True)
        (folder / "b-one" / "pyvenv.cfg").write_text("version_info = 3.14.0\n")
        (folder / CURRENT).unlink(missing_ok=True)
        (folder / CURRENT).symlink_to("b-one")
        return "built"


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
        (folder / "b-one" / "pyvenv.cfg").write_text("version_info = 3.14.0\n")
        (folder / CURRENT).symlink_to("b-one")
        assert runtime.parts.build(AGENT) == folder / "b-one"
        assert builder.in_use == runtime.builds_in_use
        assert envs.service.on_built
    finally:
        await code.stop()
    assert envs.service.on_built == []


async def test_each_runner_builds_a_missing_environment_on_demand(
    tmp_path: Path, db: Database
) -> None:
    """TASK-178: the worker starts, the one-off runs and the test runs share
    one hook ``ensure_build``. It builds through the environment service and
    gives the new build. An error of the service gives ``None``."""
    flag = [True]
    code, envs = component(tmp_path, flag)
    ctx = FakeCtx(db, FakeHA())
    await code.start(ctx)  # type: ignore[arg-type]
    try:
        runtime = code.runtime
        assert runtime is not None
        ensure = runtime.parts.ensure_build
        assert ensure is not None
        oneoff = code._oneoff_runner
        assert oneoff is not None
        assert oneoff.parts.ensure_build is ensure
        files = code._file_tools(ctx)  # type: ignore[arg-type]
        assert files.tests().parts.ensure_build is ensure
        folder = envs.service.builder.folder(AGENT)
        assert await ensure(AGENT) == folder / "b-one"
        assert envs.service.asked == [AGENT]
        (folder / CURRENT).unlink()
        envs.service.error = RuntimeError("the build broke")
        assert await ensure(AGENT) is None
        assert envs.service.asked == [AGENT, AGENT]
    finally:
        await code.stop()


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


async def test_the_wake_timers_start_turns_only_with_the_flag_on(
    tmp_path: Path, db: Database
) -> None:
    """TASK-66.8.1: the component drives the wake service with its timers.
    With the flag off, a failure adds no reason and no turn starts."""
    import json  # noqa: PLC0415

    from hagent_app.agents import store  # noqa: PLC0415
    from hagent_app.code.waker import TurnOutcome  # noqa: PLC0415
    from hagent_app.code.wakes import Failure  # noqa: PLC0415
    from helpers.code import CODE_DEFINITION  # noqa: PLC0415

    flag = [False]
    envs = FakeEnvs(FakeEnvService(EnvBuilder(tmp_path / "envs", tmp_path / "cache")))
    code = CodeComponent(
        None,
        code_agents=lambda: flag[0],
        max_workers=lambda: 4,
        sandbox_limits=dict,
        workspace_quota_mb=lambda: None,
        workspace_max_entries=lambda: None,
        envs=envs,  # type: ignore[arg-type]
        idle_check_seconds=3600,
        running_poll_seconds=0.01,
        wake_seconds=(0.01, 3600, 3600),
    )
    agent = await db.run(
        lambda c: store.create_agent(
            c, store.parse_definition(json.dumps(CODE_DEFINITION))
        )
    )
    await code.start(FakeCtx(db, FakeHA()))  # type: ignore[arg-type]
    turns: list[str] = []

    async def starter(agent: Any, wake: Any, turn_id: int) -> TurnOutcome:
        turns.append(agent.id)
        return TurnOutcome()

    try:
        waker = code.waker
        assert waker is not None
        waker.starter = starter
        failure = Failure("limit:wall:event", "error", "2026-11-01T08:00:00+00:00")
        await waker.failure(agent.id, failure)
        await asyncio.sleep(0.05)
        assert turns == []
        assert await code.blocked(agent.id) == ()
        flag[0] = True
        await waker.failure(agent.id, failure)
        await wait_until(lambda: turns == [agent.id])
    finally:
        await code.stop()


async def test_a_change_of_an_agent_or_the_settings_checks_the_pending_wakes(
    tmp_path: Path,
) -> None:
    """TASK-131: a budget increase (an agent update or a settings change)
    starts a held wake at once, not at the next tick."""
    code, _ = component(tmp_path, [True])
    ticks: list[str] = []

    class _Waker:
        async def tick(self) -> None:
            ticks.append("tick")

        async def stop_turn(self, _agent_id: str, _cause: str) -> bool:
            return False

    class _Runtime:
        def enabled(self) -> bool:
            return False

    code._waker = _Waker()  # type: ignore[assignment]
    code._runtime = _Runtime()  # type: ignore[assignment]
    code._on_change(ChangeEvent("agents", "updated", "a1"))
    code._on_change(ChangeEvent("settings", "updated", "settings"))
    await asyncio.gather(*code._tasks)
    assert ticks == ["tick", "tick"]


async def test_the_runner_parts_redact_the_secrets_that_the_app_binds_later(
    tmp_path: Path, db: Database
) -> None:
    """TASK-176 (review S2): the component gives the runner a step store and
    a secret list that read ``CodeComponent.secrets`` at each write. The app
    binds ``secrets`` after the runner is built."""
    from types import SimpleNamespace  # noqa: PLC0415

    from hagent_app.code.redaction import REDACTED  # noqa: PLC0415
    from hagent_app.code.work_log import (  # noqa: PLC0415
        WORK_LOG_FILE,
        BrainWorkLogStore,
        read_entries,
    )
    from pydantic_ai_harness.step_persistence import RunRecord  # noqa: PLC0415
    from pydantic_ai_harness.work_log import WorkLogRecord  # noqa: PLC0415

    secret = "app-secret-0123456789abcdef"
    code, _ = component(tmp_path, [False])
    code.models = object()  # type: ignore[assignment]
    config = SimpleNamespace(database_path=":memory:", data_dir=tmp_path / "data")
    ctx = SimpleNamespace(db=db, config=config)
    runner = code._make_runner(ctx)  # type: ignore[arg-type]
    assert runner is not None
    # The app binds the list after the build.
    code.secrets = lambda: [secret]
    parts = runner.parts
    assert list(parts.secrets()) == [secret]

    root = tmp_path / "history"
    store = parts.store(AGENT, root)
    await store.register_run(RunRecord(run_id="r1", metadata={"note": secret}))
    work_log = BrainWorkLogStore(root, "r1", secrets=parts.secrets)
    await work_log.append(
        "log",
        WorkLogRecord(
            key="k1",
            run_id="r1",
            step=1,
            context=0,
            kind="tool",
            tool_name="read_config",
            tool_call_id="c1",
            parent_tool_call_id=None,
            args="{}",
            outcome="success",
            content=f"token {secret}",
            chars=0,
            timestamp="2026-12-09T00:00:00+00:00",
        ),
    )
    files = [p for p in root.rglob("*") if p.is_file()]
    assert files
    for path in files:
        assert secret.encode() not in path.read_bytes(), path
    [entry] = read_entries(root / "r1" / WORK_LOG_FILE)
    assert entry["content"] == f"token {REDACTED}"
    # The chat file of the runner uses the same list.
    assert runner._redactor.value({"reply": secret}) == {"reply": REDACTED}
