"""Tests of the write-behind job store of the scheduler (TASK-188).

A slow SQLite commit must never hold the event loop. The tests measure the
loop lag with a ticker coroutine: it sleeps 10 ms and records how late it
wakes. A control test shows that the same measurement catches the stall
with the APScheduler ``SQLAlchemyJobStore``.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from apscheduler.executors.asyncio import AsyncIOExecutor
from apscheduler.jobstores.base import BaseJobStore
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from hagent_app.diagnostics.loop_watch import LoopWatch
from hagent_app.scheduler import jobstore
from hagent_app.scheduler.jobstore import Batch, WriteBehindJobStore, load_rows
from sqlalchemy import event

FIRED: list[str] = []
SLOW = 1.0
MAX_LAG = 0.2


def record(name: str) -> None:
    FIRED.append(name)


JOB_FUNC = f"{__name__}:record"


@asynccontextmanager
async def lag_meter() -> AsyncIterator[list[float]]:
    """Record the loop lag (how late a 10 ms sleep wakes) while it runs."""
    lags: list[float] = []
    stop = asyncio.Event()

    async def tick() -> None:
        while not stop.is_set():
            start = time.monotonic()
            await asyncio.sleep(0.01)
            lags.append(time.monotonic() - start - 0.01)

    task = asyncio.create_task(tick())
    try:
        yield lags
    finally:
        stop.set()
        await task


def _watch() -> LoopWatch:
    """The app loop watchdog, with its shortest stall threshold (0.5 s)."""
    watch = LoopWatch(stall_seconds=0.5, beat_seconds=0.05, fallback_seconds=None)
    watch.start()
    return watch


def _stall_stacks(watch: LoopWatch) -> list[str]:
    return ["".join(s["stack"]) for s in watch.snapshot()["stalls"]]


def _scheduler(store: BaseJobStore) -> AsyncIOScheduler:
    return AsyncIOScheduler(
        jobstores={"default": store},
        executors={"default": AsyncIOExecutor()},
        job_defaults={"coalesce": True, "max_instances": 1},
        timezone=UTC,
    )


def _slow_write(
    calls: list[float],
) -> Callable[[sqlite3.Connection, Batch], None]:
    def write(conn: sqlite3.Connection, batch: Batch) -> None:
        calls.append(time.monotonic())
        time.sleep(SLOW)
        jobstore.write_batch(conn, batch)

    return write


async def _drive(scheduler: AsyncIOScheduler) -> None:
    """Fire jobs and change them for 1.5 s, as the component does."""
    FIRED.clear()
    for n in range(3):
        scheduler.add_job(
            JOB_FUNC,
            trigger=IntervalTrigger(seconds=1, timezone=UTC),
            id=f"item:{n}",
            name=f"job {n}",
            kwargs={"name": f"item:{n}"},
            next_run_time=datetime.now(UTC) + timedelta(milliseconds=100),
        )
    await asyncio.sleep(0.5)
    job = scheduler.get_job("item:0")
    assert job is not None
    job.modify(next_run_time=datetime.now(UTC) + timedelta(milliseconds=100))
    await asyncio.sleep(1.0)


async def test_a_slow_commit_never_holds_the_loop(tmp_path: Path) -> None:
    path = tmp_path / "jobs.sqlite"
    calls: list[float] = []
    store = WriteBehindJobStore(
        path, await asyncio.to_thread(load_rows, path), write=_slow_write(calls)
    )
    scheduler = _scheduler(store)
    watch = _watch()
    try:
        async with lag_meter() as lags:
            scheduler.start()
            await _drive(scheduler)
            scheduler.shutdown(wait=False)
            assert await asyncio.to_thread(store.close, 30.0)
    finally:
        watch.stop()
    assert {"item:0", "item:1", "item:2"} <= set(FIRED)
    assert calls  # the slow write ran, in the writer thread
    assert max(lags) < MAX_LAG
    assert _stall_stacks(watch) == []
    # The file holds the last state of each job.
    rows = dict(await asyncio.to_thread(load_rows, path))
    assert set(rows) == {"item:0", "item:1", "item:2"}


async def test_the_control_store_holds_the_loop(tmp_path: Path) -> None:
    """The lag meter and the loop watchdog catch the stall of the APScheduler
    SQLAlchemy store, and the watchdog stack names the job store commit."""
    store = SQLAlchemyJobStore(url=f"sqlite:///{tmp_path / 'jobs.sqlite'}")
    scheduler = _scheduler(store)
    watch = _watch()
    # Two slow commits prove the stall. A job fires each second, so a sleep
    # in each commit would keep the loop busy for most of a minute.
    slow = [SLOW, SLOW]

    def commit(_conn: object) -> None:
        if slow:
            time.sleep(slow.pop())

    try:
        async with lag_meter() as lags:
            scheduler.start()
            # The meter and the watchdog run before the first slow commit.
            await asyncio.sleep(0.2)
            event.listen(store.engine, "commit", commit)
            await _drive(scheduler)
            scheduler.shutdown(wait=False)
    finally:
        watch.stop()
    assert slow == []
    assert max(lags) > 0.8
    stacks = _stall_stacks(watch)
    assert stacks
    # Back-to-back commits make one long stall; its stack is the first
    # commit of the job store.
    assert any(
        "apscheduler/jobstores/sqlalchemy.py" in s and "commit" in s for s in stacks
    )


async def test_jobs_of_the_sqlalchemy_store_survive_the_upgrade(
    tmp_path: Path,
) -> None:
    path = tmp_path / "scheduler.sqlite"
    due = datetime(2030, 1, 1, 4, 0, tzinfo=UTC)
    old = _scheduler(SQLAlchemyJobStore(url=f"sqlite:///{path}"))
    old.start(paused=True)
    old.add_job(
        JOB_FUNC,
        trigger=IntervalTrigger(hours=1, timezone=UTC),
        id="item:a",
        name="interval 3600",
        kwargs={"name": "item:a"},
        next_run_time=due,
    )
    old.shutdown(wait=False)

    store = WriteBehindJobStore(path, await asyncio.to_thread(load_rows, path))
    new = _scheduler(store)
    new.start(paused=True)
    job = new.get_job("item:a")
    assert job is not None
    assert job.next_run_time == due
    assert job.name == "interval 3600"
    # The job belongs to the new store: a change goes to the file.
    job.modify(next_run_time=due + timedelta(hours=1))
    new.shutdown(wait=False)
    assert await asyncio.to_thread(store.close, 10.0)

    again = WriteBehindJobStore(path, await asyncio.to_thread(load_rows, path))
    third = _scheduler(again)
    third.start(paused=True)
    restored = third.get_job("item:a")
    assert restored is not None
    assert restored.next_run_time == due + timedelta(hours=1)
    third.shutdown(wait=False)
    assert await asyncio.to_thread(again.close, 10.0)


async def test_a_shutdown_keeps_the_jobs_and_a_removal_deletes_one(
    tmp_path: Path,
) -> None:
    path = tmp_path / "jobs.sqlite"
    store = WriteBehindJobStore(path, await asyncio.to_thread(load_rows, path))
    scheduler = _scheduler(store)
    scheduler.start(paused=True)
    for name in ("item:a", "item:b"):
        scheduler.add_job(
            JOB_FUNC, "interval", seconds=60, id=name, kwargs={"name": name}
        )
    scheduler.remove_job("item:b")
    scheduler.shutdown(wait=False)
    assert await asyncio.to_thread(store.close, 10.0)
    assert [r[0] for r in await asyncio.to_thread(load_rows, path)] == ["item:a"]


async def test_a_failed_write_is_tried_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobstore, "RETRY_SECONDS", 0.05)
    path = tmp_path / "jobs.sqlite"
    failures = [1]

    def flaky(conn: sqlite3.Connection, batch: Batch) -> None:
        if failures:
            failures.pop()
            raise sqlite3.OperationalError("locked")
        jobstore.write_batch(conn, batch)

    store = WriteBehindJobStore(
        path, await asyncio.to_thread(load_rows, path), write=flaky
    )
    scheduler = _scheduler(store)
    scheduler.start(paused=True)
    scheduler.add_job(
        JOB_FUNC, "interval", seconds=60, id="item:a", kwargs={"name": "a"}
    )
    assert await asyncio.to_thread(store.flush, 10.0)
    assert store.pending() == 0
    assert [r[0] for r in await asyncio.to_thread(load_rows, path)] == ["item:a"]
    scheduler.shutdown(wait=False)
    assert await asyncio.to_thread(store.close, 10.0)


async def test_a_job_that_cannot_be_restored_is_dropped(tmp_path: Path) -> None:
    path = tmp_path / "jobs.sqlite"
    await asyncio.to_thread(load_rows, path)
    conn = sqlite3.connect(path)
    with conn:
        conn.execute(
            "INSERT INTO apscheduler_jobs VALUES (?, ?, ?)", ("item:bad", 1.0, b"x")
        )
    conn.close()
    store = WriteBehindJobStore(path, await asyncio.to_thread(load_rows, path))
    scheduler = _scheduler(store)
    scheduler.start(paused=True)
    assert scheduler.get_jobs() == []
    scheduler.shutdown(wait=False)
    assert await asyncio.to_thread(store.close, 10.0)
    assert await asyncio.to_thread(load_rows, path) == []


async def test_a_permanent_failure_retries_at_the_retry_rate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A write that always fails: new changes do not speed up the retry, the
    traceback logs once, and each try uses a new connection."""
    monkeypatch.setattr(jobstore, "RETRY_SECONDS", 0.2)
    connects: list[int] = []
    real_connect = jobstore._connect

    def connect(path: Path) -> sqlite3.Connection:
        connects.append(1)
        return real_connect(path)

    monkeypatch.setattr(jobstore, "_connect", connect)
    tries: list[float] = []

    def broken(conn: sqlite3.Connection, batch: Batch) -> None:
        tries.append(time.monotonic())
        raise sqlite3.OperationalError("full")

    path = tmp_path / "jobs.sqlite"
    store = WriteBehindJobStore(
        path, await asyncio.to_thread(load_rows, path), write=broken
    )
    connects.clear()  # load_rows connects too
    scheduler = _scheduler(store)
    scheduler.start(paused=True)
    caplog.set_level("INFO", logger=jobstore.__name__)
    job = scheduler.add_job(
        JOB_FUNC, "interval", seconds=60, id="item:a", kwargs={"name": "a"}
    )
    # 100 changes in 0.5 s: each one notifies the writer.
    for n in range(100):
        job.modify(name=f"job {n}")
        await asyncio.sleep(0.005)
    await asyncio.sleep(0.1)
    scheduler.shutdown(wait=False)
    started = time.monotonic()
    assert await asyncio.to_thread(store.close, 10.0)
    # The close ends the retry wait at once.
    assert time.monotonic() - started < 1.0
    # About 0.6 s at one try each 0.2 s: 3 or 4 tries, not 100.
    assert 2 <= len(tries) <= 5
    assert len(connects) == len(tries)
    tracebacks = [r for r in caplog.records if r.exc_info]
    assert len(tracebacks) == 1
    assert "failed" in tracebacks[0].getMessage()
    assert any("not written" in r.getMessage() for r in caplog.records)


async def test_a_failure_streak_logs_a_warning_per_period(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """During a streak, a short warning logs once per period; the first good
    write after the streak logs that the write works again."""
    monkeypatch.setattr(jobstore, "RETRY_SECONDS", 0.05)
    monkeypatch.setattr(jobstore, "FAILURE_LOG_SECONDS", 0.0)
    failures = [1, 1, 1]

    def flaky(conn: sqlite3.Connection, batch: Batch) -> None:
        if failures:
            failures.pop()
            raise sqlite3.OperationalError("full")
        jobstore.write_batch(conn, batch)

    path = tmp_path / "jobs.sqlite"
    caplog.set_level("INFO", logger=jobstore.__name__)
    store = WriteBehindJobStore(
        path, await asyncio.to_thread(load_rows, path), write=flaky
    )
    scheduler = _scheduler(store)
    scheduler.start(paused=True)
    scheduler.add_job(
        JOB_FUNC, "interval", seconds=60, id="item:a", kwargs={"name": "a"}
    )
    assert await asyncio.to_thread(store.flush, 10.0)
    scheduler.shutdown(wait=False)
    assert await asyncio.to_thread(store.close, 10.0)
    messages = [r.getMessage() for r in caplog.records]
    assert len([r for r in caplog.records if r.exc_info]) == 1
    assert len([m for m in messages if "still fails" in m]) == 2
    assert any("works again after 3 failures" in m for m in messages)
    assert [r[0] for r in await asyncio.to_thread(load_rows, path)] == ["item:a"]


async def test_a_job_that_cannot_be_stored_is_refused(tmp_path: Path) -> None:
    """A callable without a text reference cannot be pickled. The store
    refuses the add as a whole, as SQLAlchemyJobStore does."""
    path = tmp_path / "jobs.sqlite"
    store = WriteBehindJobStore(path, await asyncio.to_thread(load_rows, path))
    scheduler = _scheduler(store)
    scheduler.start(paused=True)

    def local() -> None:
        return None

    with pytest.raises(ValueError, match="serialized"):
        scheduler.add_job(local, "interval", seconds=60, id="item:local")
    assert scheduler.get_jobs() == []
    assert store.pending() == 0
    scheduler.shutdown(wait=False)
    assert await asyncio.to_thread(store.close, 10.0)
    assert await asyncio.to_thread(load_rows, path) == []


async def test_the_scheduler_component_keeps_the_loop_free(
    fake_ha: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app scheduler with a slow commit: a timer fires, the loop lag stays
    low, and the stop waits for the writer (the file holds the last state)."""
    from helpers.home import populate  # noqa: PLC0415
    from helpers.wait import wait_until  # noqa: PLC0415
    from test_scheduler import READ_HALL, scheduler_env  # noqa: PLC0415

    populate(fake_ha)
    calls: list[float] = []
    monkeypatch.setattr(jobstore, "write_batch", _wrap_slow(calls))
    async with scheduler_env(fake_ha, tmp_path) as env:
        agent = await env.agent(scheduling__min_interval_seconds=1, **READ_HALL)
        async with lag_meter() as lags:
            await env.create(agent, "schedule", {"type": "timer", "delay_seconds": 1})
            await env.create(agent, "schedule", {"type": "cron", "cron": "0 4 * * *"})
            await wait_until(lambda: len(env.router.requests) == 1, 10.0)
            await asyncio.sleep(0.3)
        assert calls
        assert max(lags) < MAX_LAG
        path = tmp_path / env.scheduler._config.job_store
        jobs = {job.id: job.next_run_time for job in env.scheduler._jobs.get_jobs()}
        assert jobs
        # A write is still in progress: the stop must wait for it.
        assert env.scheduler._store is not None
        assert env.scheduler._store.pending() > 0
    rows = await asyncio.to_thread(load_rows, path)
    assert {job_id for job_id, _ in rows} == set(jobs)


async def test_a_cancelled_stop_still_clears_the_component(
    fake_ha: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The app cancels a component stop at its time limit. A slow writer at
    the stop must not leave the component registered or its context set."""
    from hagent_app import app as app_module  # noqa: PLC0415
    from hagent_app.scheduler import component as component_module  # noqa: PLC0415
    from helpers.home import populate  # noqa: PLC0415
    from test_scheduler import READ_HALL, scheduler_env  # noqa: PLC0415

    populate(fake_ha)
    calls: list[float] = []
    monkeypatch.setattr(jobstore, "write_batch", _wrap_slow(calls))
    monkeypatch.setattr(app_module, "COMPONENT_STOP_SECONDS", 0.3)
    caplog.set_level("WARNING", logger=component_module.__name__)
    async with scheduler_env(fake_ha, tmp_path) as env:
        agent = await env.agent(scheduling__min_interval_seconds=1, **READ_HALL)
        await env.create(agent, "schedule", {"type": "cron", "cron": "0 4 * * *"})
        component = env.scheduler
        store = component._store
        key = component._key
        assert store is not None
        assert key in component_module._RUNNING
    assert key not in component_module._RUNNING
    assert component.tracker is None
    assert component._ctx is None
    assert component._store is None
    assert any("did not stop in time" in r.getMessage() for r in caplog.records)
    # Let the writer finish before the test removes its folder.
    assert await asyncio.to_thread(store.close, 10.0)


def _wrap_slow(calls: list[float]) -> Callable[[sqlite3.Connection, Batch], None]:
    real = jobstore.write_batch

    def write(conn: sqlite3.Connection, batch: Batch) -> None:
        calls.append(time.monotonic())
        time.sleep(SLOW)
        real(conn, batch)

    return write
