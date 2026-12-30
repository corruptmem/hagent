"""Operator storage diagnostics on a migrated file with a live app writer."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents.retention import AgentRetentionComponent
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.diagnostics import DiagnosticsComponent, storage
from hagent_app.diagnostics.database import database_size
from hagent_app.diagnostics.loop_watch import LoopWatch
from hagent_app.http import HttpServer
from hagent_app.storage import Database
from hagent_app.storage.retention import record_run

ROUTE = "/api/diagnostics/storage"
type Client = TestClient[Any, Any]


@pytest.fixture
async def app(tmp_path: Path) -> AsyncIterator[tuple[AppContext, Client]]:
    config = Config(ha_url="http://ha.invalid", ha_token="t", data_dir=tmp_path)  # noqa: S106
    db = await Database.open(config.database_path)
    ctx = AppContext(config, db, None, None, "test")  # type: ignore[arg-type]
    component = DiagnosticsComponent(watch=LoopWatch(fallback_seconds=None))
    server = HttpServer()
    server.add_routes(component.routes())
    await component.start(ctx)
    try:
        async with TestClient(TestServer(server.make_app())) as client:
            yield ctx, client
    finally:
        await component.stop()
        await db.close()


async def report(client: Client) -> dict[str, Any]:
    response = await client.get(ROUTE)
    assert response.status == 200
    body: dict[str, Any] = await response.json()
    return body


async def test_table_pages_indexes_and_top_agents(
    app: tuple[AppContext, Client],
) -> None:
    ctx, client = app

    def seed(conn: sqlite3.Connection) -> tuple[int, set[str]]:
        conn.executescript("""
            INSERT INTO agents(id, name, current_version, created_at, updated_at)
            VALUES('a', 'Garden', 1, 'now', 'now');
            CREATE TABLE "sample data"(agent_id TEXT, "a""b" BLOB);
            CREATE INDEX by_owner ON "sample data"(agent_id);
            INSERT INTO "sample data" VALUES(NULL, zeroblob(30000)), ('a', 'é');
        """)
        conn.executemany(
            'INSERT INTO "sample data" VALUES(?, zeroblob(?))',
            [(letter, 10000 - i) for i, letter in enumerate("bacdefg")],
        )
        size = conn.execute(
            "SELECT sum(pgsize) FROM dbstat WHERE name IN ('sample data', 'by_owner')"
        ).fetchone()[0]
        return size, {
            r[0]
            for r in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")
        }

    size, names = await ctx.db.run(seed)
    result = await report(client)
    assert not result["partial"]
    tables = {row["name"]: row for row in result["tables"]}
    assert names <= tables.keys()
    total = (await ctx.db.run(database_size))["used_bytes"]
    assert sum(t["used_bytes"] for t in tables.values()) == total
    assert tables["agents"]["agents"] is None
    assert tables["tool_audit"]["agents"] == []
    sample = tables["sample data"]
    assert sample["used_bytes"] == size
    assert [a["agent_id"] for a in sample["agents"]] == list("abcde")
    assert sample["agents"][0] == {"agent_id": "a", "name": "Garden", "bytes": 10003}


async def test_last_completed_run_including_zero(
    app: tuple[AppContext, Client],
) -> None:
    ctx, client = app
    assert (await report(client))["retention"]["agent_retention"] is None
    job = AgentRetentionComponent()
    await job.start(ctx)
    before = datetime.now(UTC)
    try:
        await job.run_once()
    finally:
        await job.stop()
    run = (await report(client))["retention"][job.name]
    assert before <= datetime.fromisoformat(run["finished_at"]) <= datetime.now(UTC)
    assert run["deleted"] == {}


async def test_deadline_keeps_the_job_results(
    app: tuple[AppContext, Client], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, client = app
    monkeypatch.setattr("hagent_app.diagnostics.storage.SCAN_SECONDS", 0)
    result = await report(client)
    assert result["partial"]
    assert "record_retention" in result["retention"]
    assert all(table["used_bytes"] is None for table in result["tables"])


async def test_sqlite_interrupt_during_a_ranking(
    app: tuple[AppContext, Client], monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, client = app
    await ctx.db.run(
        lambda c: c.executescript("""
        CREATE TABLE ranked(agent_id TEXT, data BLOB);
        WITH RECURSIVE ids(i) AS (
          VALUES(1) UNION ALL SELECT i+1 FROM ids WHERE i<2000
        ) INSERT INTO ranked SELECT 'a', zeroblob(100) FROM ids;
    """)
    )

    # Advance only the scanner's clock, after the page scan and before
    # SQLite runs the largest ranking. The handler must stop this query.
    class Timer:
        now = 0

        def monotonic(self) -> int:
            return self.now

    timer = Timer()
    original = storage._agents

    def rank(
        conn: sqlite3.Connection, table: str, columns: list[str]
    ) -> list[dict[str, Any]]:
        timer.now = 10**12
        return original(conn, table, columns)

    monkeypatch.setattr(storage, "time", timer)
    monkeypatch.setattr(storage, "_agents", rank)
    result = await report(client)
    assert result["partial"]
    biggest = result["tables"][0]
    assert biggest["name"] == "ranked"
    assert biggest["used_bytes"] > 200000
    assert biggest["agents"] is None


async def test_overlapping_requests_share_one_worker(
    app: tuple[AppContext, Client], monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, client = app
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    calls = 0

    def scan(path: Path, deadline: float) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(5)
        return {"partial": True}

    monkeypatch.setattr("hagent_app.diagnostics.storage.scan", scan)
    first = asyncio.create_task(report(client))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        second = asyncio.create_task(report(client))
        await ctx.db.run(lambda c: c.execute("CREATE TABLE other(x)"))
        await asyncio.sleep(0.05)
    finally:
        release.set()
    assert await first == await second
    assert calls == 1


async def test_latest_counts_survive_reopening_the_database(tmp_path: Path) -> None:
    path = tmp_path / "hagent.db"
    db = await Database.open(path)
    try:
        await record_run(db, "record_retention", {"tool_audit": 12})
        await record_run(db, "record_retention", {"tool_audit": 4})
    finally:
        await db.close()
    result = await asyncio.to_thread(storage.scan, path, time.monotonic() + 10)
    assert result["retention"]["record_retention"]["deleted"] == {"tool_audit": 4}
