"""The retention of the audit and chat rows (TASK-66.16, TASK-214).

The tests run the prune of ``agents/record_retention.py`` on a file database
with the migrations. They prove the age limit and the cap of each rule, and
that the kept row kinds survive: HA changes, audited tools, denied calls,
pinned posts, waiting items, paid invocations and the top row of each table.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import store
from hagent_app.agents.record_retention import (
    Policy,
    prune,
)
from hagent_app.inspection.queries import cost
from hagent_app.storage import Database
from hagent_app.tools.audit import AuditCall, AuditLog
from helpers.agents import definition

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
POLICY = Policy.from_values({})


def at(days: float) -> str:
    """The time ``days`` before ``NOW``, in the form of the writers."""
    return (NOW - timedelta(days=days)).isoformat()


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    value = await Database.open(tmp_path / "hagent.db")
    try:
        yield value
    finally:
        await value.close()


async def make_agent(db: Database, name: str) -> str:
    def run(conn: sqlite3.Connection) -> str:
        data = definition(name=name)
        return store.create_agent(conn, store.parse_definition(json.dumps(data))).id

    return await db.run(run)


def add_audit(  # noqa: PLR0913 - one argument for each column
    conn: sqlite3.Connection,
    agent_id: str,
    created_at: str,
    *,
    tool: str = "ha.get_state",
    code_read: int = 1,
    decision: str = "allowed",
) -> int:
    cur = conn.execute(
        "INSERT INTO tool_audit (created_at, agent_id, agent_version,"
        " invocation_id, tool, level, request, decision, status, machine,"
        " code_read) VALUES (?, ?, 1, 'inv', ?, 'read', '{}', ?, ?, 1, ?)",
        (
            created_at,
            agent_id,
            tool,
            decision,
            "denied" if decision == "denied" else "ok",
            code_read,
        ),
    )
    return int(cur.lastrowid or 0)


def add_invocation(
    conn: sqlite3.Connection, agent_id: str, created_at: str, status: str = "ok"
) -> str:
    ident = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
        " dry_run, request, status, created_at)"
        " VALUES (?, ?, 'q', 'event', 'k', 0, '{}', ?, ?)",
        (ident, agent_id, status, created_at),
    )
    return ident


def add_post(conn: sqlite3.Connection, agent_id: str, created_at: str) -> str:
    ident = uuid.uuid4().hex
    conn.execute(
        "INSERT INTO code_chat_posts (id, agent_id, origin, text, created_at)"
        " VALUES (?, ?, 'code', 'x', ?)",
        (ident, agent_id, created_at),
    )
    return ident


def add_provider_call(conn: sqlite3.Connection, agent_id: str, invocation: str) -> None:
    conn.execute(
        "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
        " agent_id, provider, call_type, model, status, cost_pusd,"
        " cost_source, invocation_id) VALUES (?, ?, ?, ?, 'p', 'chat', 'm',"
        " 'ok', 1000000, 'price_table', ?)",
        (
            NOW.isoformat(),
            NOW.isoformat(),
            NOW.date().isoformat(),
            agent_id,
            invocation,
        ),
    )


def keys(conn: sqlite3.Connection, table: str) -> set[Any]:
    return {r[0] for r in conn.execute(f"SELECT id FROM {table}")}  # noqa: S608


# ------------------------------------------------------------ the audit


async def test_old_reads_go_and_the_other_kinds_stay(db: Database) -> None:
    agent = await make_agent(db, "A")

    def fill(conn: sqlite3.Connection) -> dict[str, int]:
        service = "ha.call_service"
        return {
            "old_read": add_audit(conn, agent, at(30)),
            "new_read": add_audit(conn, agent, at(1)),
            "change": add_audit(conn, agent, at(30), tool=service, code_read=0),
            "audited": add_audit(conn, agent, at(30), tool="peer.send", code_read=0),
            "denied": add_audit(conn, agent, at(30), code_read=0, decision="denied"),
            "top": add_audit(conn, agent, at(1), tool=service, code_read=0),
        }

    rows = await db.run(fill)
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted == {"tool_audit": 1}
    left = await db.run(lambda c: keys(c, "tool_audit"))
    assert left == set(rows.values()) - {rows["old_read"]}


async def test_the_cap_keeps_the_newest_reads_of_each_agent(db: Database) -> None:
    a = await make_agent(db, "A")
    b = await make_agent(db, "B")

    def fill(conn: sqlite3.Connection) -> None:
        for i in range(50):
            add_audit(conn, a, at(1 - i / 1000))
        for i in range(5):
            add_audit(conn, b, at(1 - i / 1000))
        add_audit(conn, a, at(0), tool="ha.call_service", code_read=0)

    await db.run(fill)
    await prune(db, Policy.from_values({"audit_reads_per_agent": 10}), NOW, pause=0)

    def left(conn: sqlite3.Connection, agent: str) -> tuple[int, str]:
        row = conn.execute(
            "SELECT COUNT(*), MIN(created_at) FROM tool_audit"
            " WHERE agent_id = ? AND code_read = 1",
            (agent,),
        ).fetchone()
        return int(row[0]), str(row[1])

    assert await db.run(lambda c: left(c, a)) == (10, at(1 - 40 / 1000))
    assert (await db.run(lambda c: left(c, b)))[0] == 5


# ------------------------------------------------------------ the chat


async def test_the_invocations_and_the_posts_go_by_age_and_by_the_cap(
    db: Database,
) -> None:
    """The cap keeps the rows of the last CAP_FLOOR_DAYS, each invocation
    that a provider call names, a pinned post and a queued invocation. The
    cost report and the provider calls (the budgets) do not change."""
    agent = await make_agent(db, "A")
    ages = {"old": 500.0, "mid": 300.0, "recent": 20.0, "new": 1.0}

    def fill(conn: sqlite3.Connection) -> dict[str, Any]:
        rows: dict[str, Any] = {
            "inv": {k: add_invocation(conn, agent, at(d)) for k, d in ages.items()},
            "post": {k: add_post(conn, agent, at(d)) for k, d in ages.items()},
            "queued": add_invocation(conn, agent, at(600), "queued"),
            "paid": add_invocation(conn, agent, at(20.5)),
            "pinned": add_post(conn, agent, at(700)),
        }
        add_provider_call(conn, agent, rows["paid"])
        conn.execute(
            "INSERT INTO code_pins (id, agent_id, message_id, title, pinned_at)"
            " VALUES ('p1', ?, ?, 't', ?)",
            (agent, "post-" + rows["pinned"], at(700)),
        )
        # The prune never deletes the top row of a table.
        rows["top"] = {
            "inv": add_invocation(conn, agent, at(0)),
            "post": add_post(conn, agent, at(0)),
        }
        return rows

    rows = await db.run(fill)
    since = (NOW - timedelta(days=366)).date().isoformat()
    cost_before = await db.run(lambda c: cost(c, since, agent))

    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted == {"invocations": 1, "code_chat_posts": 1}
    invocations = await db.run(lambda c: keys(c, "invocations"))
    posts = await db.run(lambda c: keys(c, "code_chat_posts"))
    assert rows["inv"]["old"] not in invocations
    assert rows["post"]["old"] not in posts

    # A cap of 1: the rows past the newest one go, but not inside the floor.
    await prune(db, replace(POLICY, chats_per_agent=1), NOW, pause=0)
    assert await db.run(lambda c: keys(c, "invocations")) == {
        rows["inv"]["new"],
        rows["queued"],
        rows["paid"],
        rows["top"]["inv"],
    }
    assert await db.run(lambda c: keys(c, "code_chat_posts")) == {
        rows["post"]["new"],
        rows["pinned"],
        rows["top"]["post"],
    }
    assert await db.run(lambda c: cost(c, since, agent)) == cost_before


async def test_a_deleted_agent_keeps_only_its_paid_invocations(db: Database) -> None:
    """The first prune after a delete takes the reads, the posts and the
    unpaid invocations of the agent. A paid invocation stays until
    ``chat_days``, and a later prune still finds the agent. An HA change
    stays."""
    gone = await make_agent(db, "Gone")
    live = await make_agent(db, "Live")

    def fill(conn: sqlite3.Connection) -> dict[str, Any]:
        rows: dict[str, Any] = {
            "read": add_audit(conn, gone, at(1)),
            "change": add_audit(conn, gone, at(1), tool="ha.call_service", code_read=0),
            "unpaid": add_invocation(conn, gone, at(1)),
            "paid": add_invocation(conn, gone, at(1)),
            "post": add_post(conn, gone, at(1)),
            "live_inv": add_invocation(conn, live, at(1)),
            "live_post": add_post(conn, live, at(1)),
            "live_read": add_audit(conn, live, at(1)),
        }
        add_provider_call(conn, gone, rows["paid"])
        return rows

    rows = await db.run(fill)
    await db.run(lambda c: store.delete_agent(c, gone))
    await prune(db, POLICY, NOW, pause=0)
    assert await db.run(lambda c: keys(c, "tool_audit")) == {
        rows["change"],
        rows["live_read"],
    }
    assert await db.run(lambda c: keys(c, "code_chat_posts")) == {rows["live_post"]}
    assert await db.run(lambda c: keys(c, "invocations")) == {
        rows["paid"],
        rows["live_inv"],
    }
    later = NOW + timedelta(days=POLICY.chat_days)
    await prune(db, POLICY, later, pause=0)
    assert rows["paid"] not in await db.run(lambda c: keys(c, "invocations"))


# ------------------------------------------------------------ settings


async def test_request_limit_follows_the_final_decision(db: Database) -> None:
    agent = await make_agent(db, "A")
    log = AuditLog(db)
    for size in (8192, 256 * 1024):
        body = {"type": "command", "url_path": "overview", "payload": "x" * size}
        body.update({f"field_{n}": "value" for n in range(300)})
        raw = json.dumps(body, sort_keys=True).encode()
        digest = hashlib.sha256(raw).hexdigest()
        call = AuditCall(agent, 1, None, "ha.admin_change", "admin", body)
        await log.denied(call, "off", "off")
        await log.begin(replace(call, code_read=True))
        await log.refused(await log.begin(call), call, "off", "off")
        for row in await log.entries(limit=3):
            assert len(json.dumps(row.request)) <= 4096
            assert row.request["request_bytes"] == len(raw)
            assert row.request["sha256"] == digest
