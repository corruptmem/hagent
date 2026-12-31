"""Tests of the write-behind job store of the scheduler (TASK-188).

A slow SQLite commit must never hold the event loop. The tests hold each
commit until the event loop did its work (``HeldWrite``), so they do not
measure a time.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from apscheduler.executors.asyncio import AsyncIOExecutor
from apscheduler.jobstores.base import BaseJobStore
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from hagent_app import app as app_module
from hagent_app.scheduler import component as component_module
from hagent_app.scheduler import jobstore
from hagent_app.scheduler.jobstore import Batch, WriteBehindJobStore, load_rows
from helpers.wait import HANG_SECONDS, WAIT_SECONDS, wait_until

FIRED: list[str] = []
SLOW = 1.0


def record(name: str) -> None:
    FIRED.append(name)


JOB_FUNC = f"{__name__}:record"


def _scheduler(store: BaseJobStore) -> AsyncIOScheduler:
    return AsyncIOScheduler(
        jobstores={"default": store},
        executors={"default": AsyncIOExecutor()},
        job_defaults={"coalesce": True, "max_instances": 1},
        timezone=UTC,
    )


class HeldWrite:
    """A commit that takes until the test calls ``go.set()``.

    A commit on the event loop would hold the code that lets it go. It fails
    after the limit then, and ``on_loop`` names the fault."""

    def __init__(self, after: float = 0.0) -> None:
        self.loop_thread = threading.get_ident()
        self.started = threading.Event()
        self.go = threading.Event()
        self.on_loop = False
        self._after = after
        self._write = jobstore.write_batch

    def __call__(self, conn: sqlite3.Connection, batch: Batch) -> None:
        if threading.get_ident() == self.loop_thread:
            self.on_loop = True
            msg = "the commit runs on the event loop"
            raise AssertionError(msg)
        self.started.set()
        assert self.go.wait(HANG_SECONDS)
        time.sleep(self._after)
        self._write(conn, batch)


def _add_jobs(scheduler: AsyncIOScheduler) -> None:
    for n in range(3):
        scheduler.add_job(
            JOB_FUNC,
            trigger=IntervalTrigger(seconds=1, timezone=UTC),
            id=f"item:{n}",
            name=f"job {n}",
            kwargs={"name": f"item:{n}"},
            next_run_time=datetime.now(UTC) + timedelta(milliseconds=100),
        )


def _change_job(scheduler: AsyncIOScheduler) -> None:
    job = scheduler.get_job("item:0")
    assert job is not None
    job.modify(next_run_time=datetime.now(UTC) + timedelta(milliseconds=100))


async def test_a_slow_commit_never_holds_the_loop(tmp_path: Path) -> None:
    path = tmp_path / "jobs.sqlite"
    held = HeldWrite()
    store = WriteBehindJobStore(
        path, await asyncio.to_thread(load_rows, path), write=held
    )
    scheduler = _scheduler(store)
    FIRED.clear()
    try:
        scheduler.start()
        _add_jobs(scheduler)
        # One commit runs now. The jobs fire, and a job changes, all the same.
        await wait_until(held.started.is_set)
        await wait_until(lambda: {"item:0", "item:1", "item:2"} <= set(FIRED))
        _change_job(scheduler)
        scheduler.shutdown(wait=False)
        assert store.pending() > 0
    finally:
        held.go.set()
        assert await asyncio.to_thread(store.close, WAIT_SECONDS)
    assert not held.on_loop
    # The file holds the last state of each job.
    rows = dict(await asyncio.to_thread(load_rows, path))
    assert set(rows) == {"item:0", "item:1", "item:2"}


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
    assert await asyncio.to_thread(store.close, WAIT_SECONDS)

    again = WriteBehindJobStore(path, await asyncio.to_thread(load_rows, path))
    third = _scheduler(again)
    third.start(paused=True)
    restored = third.get_job("item:a")
    assert restored is not None
    assert restored.next_run_time == due + timedelta(hours=1)
    third.shutdown(wait=False)
    assert await asyncio.to_thread(again.close, WAIT_SECONDS)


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
    assert await asyncio.to_thread(store.close, WAIT_SECONDS)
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
    assert await asyncio.to_thread(store.flush, WAIT_SECONDS)
    assert store.pending() == 0
    assert [r[0] for r in await asyncio.to_thread(load_rows, path)] == ["item:a"]
    scheduler.shutdown(wait=False)
    assert await asyncio.to_thread(store.close, WAIT_SECONDS)


async def test_the_scheduler_component_keeps_the_loop_free(
    fake_ha: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app scheduler with a slow commit: a timer fires during the commit,
    and the stop waits for the writer (the file holds the last state)."""
    from helpers.home import populate  # noqa: PLC0415
    from test_scheduler import READ_HALL, scheduler_env  # noqa: PLC0415

    populate(fake_ha)
    held = HeldWrite(after=SLOW)
    monkeypatch.setattr(jobstore, "write_batch", held)
    close = WriteBehindJobStore.close

    def close_after_go(self: WriteBehindJobStore, timeout: float) -> bool:
        # The commit goes on only now, so the stop always has to wait for it.
        held.go.set()
        return close(self, timeout)

    monkeypatch.setattr(WriteBehindJobStore, "close", close_after_go)
    monkeypatch.setattr(component_module, "_CLOSE_SECONDS", HANG_SECONDS)
    monkeypatch.setattr(app_module, "COMPONENT_STOP_SECONDS", HANG_SECONDS)
    async with scheduler_env(fake_ha, tmp_path) as env:
        agent = await env.agent(scheduling__min_interval_seconds=1, **READ_HALL)
        await env.create(agent, "schedule", {"type": "timer", "delay_seconds": 1})
        await env.create(agent, "schedule", {"type": "cron", "cron": "0 4 * * *"})
        await wait_until(lambda: len(env.router.requests) == 1)
        assert held.started.is_set()
        assert not held.on_loop
        path = tmp_path / env.scheduler._config.job_store
        jobs = {job.id: job.next_run_time for job in env.scheduler._jobs.get_jobs()}
        assert jobs
        # A write is still in progress: the stop must wait for it.
        assert env.scheduler._store is not None
        assert env.scheduler._store.pending() > 0
    rows = await asyncio.to_thread(load_rows, path)
    assert {job_id for job_id, _ in rows} == set(jobs)
