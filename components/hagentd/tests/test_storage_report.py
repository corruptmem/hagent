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
from hagent_app.diagnostics import component as component_module
from hagent_app.diagnostics.database import database_size
from hagent_app.diagnostics.loop_watch import LoopWatch
from hagent_app.http import HttpServer
from hagent_app.storage import Database
from hagent_app.storage.retention import record_run
from helpers.wait import HANG_SECONDS, WAIT_SECONDS

ROUTE = "/api/diagnostics/storage"
type Client = TestClient[Any, Any]


@pytest.fixture
def component() -> DiagnosticsComponent:
    return DiagnosticsComponent(watch=LoopWatch(fallback_seconds=None))


@pytest.fixture
async def app(
    tmp_path: Path, component: DiagnosticsComponent, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[AppContext, Client]]:
    # The limits of the app are below 2 s: a busy host can need more.
    monkeypatch.setattr(storage, "SCAN_SECONDS", 2 * HANG_SECONDS)
    monkeypatch.setattr(component_module, "ANSWER_SECONDS", 2 * HANG_SECONDS)
    config = Config(ha_url="http://ha.invalid", ha_token="t", data_dir=tmp_path)  # noqa: S106
    db = await Database.open(config.database_path)
    ctx = AppContext(config, db, None, None, "test")  # type: ignore[arg-type]
    server = HttpServer()
    server.add_routes(component.routes())
    await component.start(ctx)
    try:
        async with TestClient(TestServer(server.make_app())) as client:
            yield ctx, client
    finally:
        await component.stop()
        await db.close()


def test_the_scan_ends_before_the_answer() -> None:
    assert storage.SCAN_SECONDS < component_module.ANSWER_SECONDS < 2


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


async def test_the_inbox_with_gaps_in_its_numbers(
    app: tuple[AppContext, Client],
) -> None:
    """A new run starts with a higher number (TASK-295)."""
    ctx, client = app

    def seed(conn: sqlite3.Connection) -> int:
        conn.execute(
            "INSERT INTO agents(id, name, current_version, created_at, updated_at)"
            " VALUES('a', 'Garden', 1, 'now', 'now')"
        )
        for first in (1, 1_798_761_600_000):
            conn.executemany(
                "INSERT INTO machine_inbox (id, agent_id, kind, cause, cause_text,"
                " state, trace_id, span_id, data, created_at, updated_at) VALUES"
                " (?, 'a', 'wake', 'app', 'x', 'queued', ?, 's', ?, 'now', 'now')",
                [(first + i, f"t{first + i}", "x" * 1024) for i in range(60)],
            )
        return 120 * 1024

    least = await ctx.db.run(seed)
    tables = {row["name"]: row for row in (await report(client))["tables"]}
    (agent,) = tables["machine_inbox"]["agents"]
    assert agent["name"] == "Garden"
    assert least < agent["bytes"] < 2 * least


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


async def test_message_counters_including_room_creators(
    app: tuple[AppContext, Client],
) -> None:
    ctx, client = app
    await ctx.db.run(
        lambda c: c.executescript("""
        INSERT INTO message_usage VALUES
          ('chat','a',3000),('chat','b',4000),('room','a',5000);
    """)
    )
    tables = {r["name"]: r for r in (await report(client))["tables"]}
    for name, agent, size in (
        ("code_chat_posts", "b", 4000),
        ("room_messages", "a", 5000),
    ):
        row = tables[name]
        assert row["by_agent"] and row["agent_source"] == "counter"
        assert row["agents"][0] == {"agent_id": agent, "name": None, "bytes": size}
    await ctx.db.run(
        lambda c: c.execute("INSERT INTO message_backfill VALUES ('room', 42)")
    )
    result = await report(client)
    assert result["partial"]
    assert (
        next(r for r in result["tables"] if r["name"] == "room_messages")["agents"]
        is None
    )


async def test_only_a_bounded_sample_of_values(
    app: tuple[AppContext, Client], monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, client = app
    await ctx.db.run(
        lambda c: c.executescript("""
        CREATE TABLE ranked(agent_id TEXT, data BLOB);
        WITH RECURSIVE ids(i) AS (
          VALUES(1) UNION ALL SELECT i+1 FROM ids WHERE i<10000
        ) INSERT INTO ranked SELECT 'a', zeroblob(100) FROM ids;
    """)
    )
    seen = 0
    original = storage._agents

    def rank(
        conn: sqlite3.Connection, table: str, columns: list[str]
    ) -> list[dict[str, Any]] | None:
        def length(value: str | bytes) -> int:
            nonlocal seen
            seen += 1
            return len(value)

        if table == "ranked":
            conn.create_function("octet_length", 1, length)
        return original(conn, table, columns)

    monkeypatch.setattr(storage, "_agents", rank)
    result = await report(client)
    row = next(r for r in result["tables"] if r["name"] == "ranked")
    assert 0 < seen <= 256
    assert row["agents"][0]["bytes"] == 1010000
    assert row["agent_source"] == "sample"


async def test_interrupt_one_page_count_and_keep_rankings(
    app: tuple[AppContext, Client], monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, client = app
    await ctx.db.run(
        lambda c: c.executescript("""
        CREATE TABLE ranked(agent_id TEXT, data BLOB);
        INSERT INTO ranked VALUES('a',zeroblob(1048576));
        CREATE TABLE later(x);
    """)
    )
    original = storage._pages

    class Timer:
        now = 0.0

        def monotonic(self) -> float:
            return self.now

    timer = Timer()

    def pages(conn: sqlite3.Connection, names: list[str]) -> int:
        if "ranked" in names:
            timer.now += 1
        return original(conn, names)

    monkeypatch.setattr(storage, "time", timer)
    monkeypatch.setattr(storage, "_pages", pages)
    result = await report(client)
    assert result["partial"]
    rows = result["tables"]
    assert rows[-1]["name"] == "ranked"
    assert rows[-1]["used_bytes"] is None
    assert rows[-1]["agents"][0]["agent_id"] == "a"
    assert next(r for r in rows if r["name"] == "later")["used_bytes"] > 0
    sizes = [r["used_bytes"] for r in rows[:-1]]
    assert sizes == sorted(sizes, reverse=True)


async def test_stop_interrupts_sqlite_and_releases_snapshot(
    app: tuple[AppContext, Client],
    component: DiagnosticsComponent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx, client = app
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    exited = threading.Event()
    release = threading.Event()

    def rank(
        conn: sqlite3.Connection, table: str, columns: list[str]
    ) -> list[dict[str, Any]]:
        conn.create_function("done", 0, release.is_set)
        loop.call_soon_threadsafe(entered.set)
        try:
            conn.execute(
                "WITH RECURSIVE n(i) AS (VALUES(1) UNION ALL SELECT i+1"
                " FROM n WHERE NOT done()) SELECT max(i) FROM n"
            ).fetchone()
        finally:
            exited.set()
        return []

    monkeypatch.setattr(storage, "_agents", rank)
    request = asyncio.create_task(report(client))
    try:
        await asyncio.wait_for(entered.wait(), WAIT_SECONDS)
        await ctx.db.run(lambda c: c.execute("CREATE TABLE last_write(x)"))
        await asyncio.wait_for(component.stop(), WAIT_SECONDS)
        assert exited.is_set()
        busy = await ctx.db.run(
            lambda c: c.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        )
        assert not busy
    finally:
        release.set()
        await request


async def test_overlapping_requests_share_one_worker(
    app: tuple[AppContext, Client], monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, client = app
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    calls = 0

    def scan(
        path: Path, deadline: float, stop: threading.Event | None = None
    ) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(HANG_SECONDS)
        return {"partial": True}

    monkeypatch.setattr("hagent_app.diagnostics.storage.scan", scan)
    first = asyncio.create_task(report(client))
    try:
        await asyncio.wait_for(entered.wait(), WAIT_SECONDS)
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
