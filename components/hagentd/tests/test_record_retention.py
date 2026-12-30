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
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import record_retention as retention
from hagent_app.agents import store
from hagent_app.agents.record_retention import (
    Policy,
    RecordRetentionComponent,
    prune,
)
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.inspection.queries import cost
from hagent_app.machine.trace_view import hour_of, outside_ha_calls
from hagent_app.settings.component import SettingsComponent
from hagent_app.settings.model import (
    DEFAULT_RECORD_RETENTION,
    SettingsPatchError,
    operator_only,
    parse_patch,
    setting_names,
)
from hagent_app.storage import Database, message_limits
from hagent_app.tools import ToolContext, audit
from hagent_app.tools.audit import AuditCall, AuditLog
from helpers.agents import definition
from helpers.tools import Harness, harness

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
POLICY = Policy.from_values({})
SETTING = "machine.record_retention"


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


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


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


def add_inbox_item(
    conn: sqlite3.Connection, agent_id: str, created_at: str, kind: str, state: str
) -> int:
    ended = None if state in ("queued", "leased") else created_at
    cursor = conn.execute(
        "INSERT INTO machine_inbox (agent_id, kind, cause, cause_text, state,"
        " attempt, trace_id, span_id, data, created_at, updated_at, ended_at)"
        " VALUES (?, ?, 'operator', 'x', ?, 0, 't', 's', '{}', ?, ?, ?)",
        (agent_id, kind, state, created_at, created_at, ended),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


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


async def test_the_executor_flags_only_the_permitted_reads(h: Harness) -> None:
    """The channel of a machine calls the executor with the origin
    ``machine``: a read is a row that the prune can delete, and a change or a
    denied call is not."""
    scope = {"level": "control", "scope": {"entities": ["light.kitchen"]}}
    agent = await h.agent(tools__ha=scope)
    ctx = ToolContext(agent, invocation_id="i", origin="machine")
    turn_on = {
        "domain": "light",
        "service": "turn_on",
        "target": {"entity_id": "light.kitchen"},
    }
    for tool, args, ok in (
        ("ha.get_state", {"entity_id": "light.kitchen"}, True),
        ("ha.call_service", turn_on, True),
        ("ha.get_state", {"entity_id": "lock.front"}, False),
    ):
        assert (await h.executor.execute(ctx, tool, args)).ok is ok

    def rows(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
        return [
            tuple(r)
            for r in conn.execute(
                "SELECT tool, decision, code_read FROM tool_audit ORDER BY id"
            )
        ]

    assert await h.db.run(rows) == [
        ("ha.get_state", "allowed", 1),
        ("ha.call_service", "allowed", 0),
        ("ha.get_state", "denied", 0),
    ]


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


async def test_the_two_sides_of_the_chat_go_together(db: Database) -> None:
    """TASK-210.16: the posts (the agent side) and the messages and answers
    of the operator go by one rule. A waiting operator item and the other
    item kinds stay (the agent retention deletes them)."""
    agent = await make_agent(db, "Machine")

    def fill(conn: sqlite3.Connection) -> dict[str, Any]:
        ages = {"old": 500.0, "mid": 300.0}
        return {
            "post": {k: add_post(conn, agent, at(d)) for k, d in ages.items()},
            "message": {
                k: add_inbox_item(conn, agent, at(d), "message", "acked")
                for k, d in ages.items()
            },
            "answer": add_inbox_item(conn, agent, at(500), "answer", "acked"),
            "waiting": add_inbox_item(conn, agent, at(500), "message", "queued"),
            "wake": add_inbox_item(conn, agent, at(500), "wake", "acked"),
            "top": add_inbox_item(conn, agent, at(1), "wake", "queued"),
        }

    rows = await db.run(fill)
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted == {"code_chat_posts": 1, "machine_inbox": 2}
    assert await db.run(lambda c: keys(c, "code_chat_posts")) == {rows["post"]["mid"]}
    assert await db.run(lambda c: keys(c, "machine_inbox")) == {
        rows["message"]["mid"],
        rows["waiting"],
        rows["wake"],
        rows["top"],
    }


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


def test_the_setting_has_defaults_floors_and_an_operator_only_flag() -> None:
    assert SETTING in setting_names()
    assert operator_only(SETTING)
    patch = parse_patch({SETTING: {"chat_days": 30, "audit_read_days": None}})
    assert patch.changes() == {
        SETTING: {
            "audit_read_days": None,
            "audit_reads_per_agent": None,
            "chat_days": 30,
            "chats_per_agent": None,
        }
    }
    for bad in ({"chat_days": 1}, {"audit_reads_per_agent": 10}, {"unknown": 1}):
        with pytest.raises(SettingsPatchError):
            parse_patch({SETTING: bad})
    policy = Policy.from_values({"chat_days": 30, "audit_read_days": None})
    assert policy.chat_days == 30
    assert policy.audit_read_days == DEFAULT_RECORD_RETENTION["audit_read_days"]


async def test_run_once_reads_the_stored_setting(tmp_path: Path) -> None:
    config = Config(ha_url="http://ha.invalid", ha_token="t", data_dir=tmp_path)  # noqa: S106 - a fake token
    db = await Database.open(tmp_path / "hagent.db")
    settings = SettingsComponent(env={})
    ctx = AppContext(config, db, None, None, "test")  # type: ignore[arg-type]
    component = RecordRetentionComponent(
        settings.harness("machine").record_retention, clock=lambda: NOW
    )
    try:
        await settings.start(ctx)
        await component.start(ctx)
        await component.stop()
        agent = await make_agent(db, "A")
        await db.run(lambda c: [add_audit(c, agent, at(d)) for d in (20, 10, 5, 1)])
        # The default (14 days) deletes the read of day 20 only.
        assert (await component.run_once()).deleted == {"tool_audit": 1}
        await settings.service().update({SETTING: {"audit_read_days": 3}})
        # The stored value (3 days) deletes the reads of day 10 and day 5.
        assert (await component.run_once()).deleted == {"tool_audit": 2}
        row = await db.run(
            lambda c: c.execute(
                "SELECT deleted FROM retention_runs WHERE job = 'record_retention'"
            ).fetchone()
        )
        assert json.loads(row[0]) == {"tool_audit": 2}
    finally:
        await settings.stop()
        await db.close()


def _seconds(work: Callable[[], object]) -> float:
    """The CPU time of ``work``, the best of three."""
    found = []
    for _ in range(3):
        start = time.thread_time()
        work()
        found.append(time.thread_time() - start)
    return min(found)


async def test_audit_request_size_and_hour(db: Database) -> None:

    agent = await make_agent(db, "A")
    log = AuditLog(db)
    body = {"domain": "light", "data": "🎵" * 50000}
    call = AuditCall(agent, 1, None, "ha.call_service", "control", body)
    await log.denied(call, "off", "off")
    await log.begin(call)
    original = json.dumps(body, sort_keys=True).encode()
    for row in await log.entries():
        assert len(json.dumps(row.request)) <= 4096
        assert row.request["domain"] == "light"
        assert row.request["request_bytes"] == len(original)
        assert row.request["sha256"] == hashlib.sha256(original).hexdigest()

    def measure(conn: sqlite3.Connection) -> None:
        hour = hour_of("2026-12-09T12:00:00Z")
        assert hour
        with conn:
            conn.executemany(
                "INSERT INTO tool_audit(created_at,agent_id,agent_version,tool,level,"
                "request,decision,status)"
                " VALUES(?,?,1,'ha.get_state','read',?,'allowed','ok')",
                [(at(0), agent, "[" + "0," * 2046 + "10]")] * 1000,
            )
        # The time of one full read of the same requests, in the same run.
        full = _seconds(
            lambda: conn.execute(
                "SELECT SUM(json_valid(request)) FROM tool_audit"
            ).fetchone()
        )
        took = _seconds(lambda: outside_ha_calls(conn, agent, hour, 0, 50))
        # The page takes about 5 times that: it reads up to 7 fields of each request.
        assert took < 50 * full, (took, full)
        page = outside_ha_calls(conn, agent, hour, 0, 50)
        assert page["ha_calls"] == 1000

    await db.run(measure)


async def test_denial_summary_and_expiry(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:

    monkeypatch.setattr(audit, "DENIALS_PER_DAY", 2, raising=False)
    monkeypatch.setattr(audit, "_now", lambda: at(40))
    agent = await make_agent(db, "A")
    other = await make_agent(db, "B")
    log = audit.AuditLog(db)
    call = audit.AuditCall(agent, 1, None, "ha.get_state", "read", {})
    for _ in range(5):
        await log.denied(call, "off", "off")
    await log.refused(await log.begin(call), call, "off", "off")
    rows = await log.entries()
    assert len(rows) == 3
    assert rows[0].request == {"count": 4}
    monkeypatch.setattr(audit, "_now", lambda: at(1))
    kept = await log.denied(call, "off", "off")
    last = await log.denied(replace(call, agent_id=other), "off", "off")
    await db.run(lambda c: store.delete_agent(c, other))
    await prune(db, POLICY, NOW, pause=0)
    assert await db.run(lambda c: keys(c, "tool_audit")) == {kept}
    assert await log.begin(call) > last


async def test_expire_denials_including_last_id(db: Database) -> None:
    agent = await make_agent(db, "A")
    gone = await make_agent(db, "B")

    def fill(c: sqlite3.Connection) -> None:
        add_audit(c, agent, at(31), decision="denied", code_read=0)
        add_audit(c, gone, at(1), decision="denied", code_read=0)
        store.delete_agent(c, gone)

    await db.run(fill)
    await prune(db, POLICY, NOW, pause=0)
    assert not await db.run(lambda c: keys(c, "tool_audit"))


async def test_chat_upgrade_in_small_batches(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await make_agent(db, "A")
    monkeypatch.setattr(message_limits, "CHAT_BYTES", 2048)
    monkeypatch.setattr(message_limits, "BATCH", 2)

    def legacy(c: sqlite3.Connection) -> list[str]:
        posts = [add_post(c, agent, at(i)) for i in range(5)]
        c.execute("DELETE FROM message_sizes")
        c.execute(
            "INSERT INTO message_backfill SELECT 'chat',MAX(rowid) FROM code_chat_posts"
        )
        return posts

    posts = await db.run(legacy)
    assert await db.run(message_limits.backfill) == 2
    assert await db.run(lambda c: keys(c, "code_chat_posts")) == set(posts)
    await prune(db, POLICY, NOW, pause=0)
    assert await db.run(lambda c: keys(c, "code_chat_posts")) == set(posts[:2])


async def test_closed_and_deleted_pin_history(db: Database) -> None:
    agent = await make_agent(db, "A")

    def fill(c: sqlite3.Connection) -> str:
        for state in ("closed", "open"):
            post = add_post(c, agent, at(600))
            c.execute(
                "INSERT INTO"
                " code_pins(id,agent_id,message_id,title,pinned_at,unpinned_at)"
                " VALUES(?,?,?,'Note',?,?)",
                (
                    state,
                    agent,
                    "post-" + post,
                    at(600),
                    at(500) if state == "closed" else None,
                ),
            )
            c.execute(
                "INSERT INTO code_pin_replies(pin_id,invocation_id,text,created_at)"
                " VALUES(?,'i','answer',?)",
                (state, at(550)),
            )
        return post

    keep = await db.run(fill)
    await prune(db, POLICY, NOW, pause=0)
    assert await db.run(lambda c: keys(c, "code_pins")) == {"open"}
    assert await db.run(lambda c: keys(c, "code_chat_posts")) == {keep}
    assert await db.run(lambda c: keys(c, "code_pin_replies")) == {2}
    await db.run(lambda c: store.delete_agent(c, agent))
    await prune(db, POLICY, NOW, pause=0)
    for table in ("code_pins", "code_chat_posts", "code_pin_replies"):
        assert not await db.run(partial(keys, table=table))


async def test_recently_closed_pin_keeps_its_older_post(db: Database) -> None:
    agent = await make_agent(db, "A")

    def fill(c: sqlite3.Connection) -> str:
        post = add_post(c, agent, at(500))
        c.execute(
            "INSERT INTO code_pins(id,agent_id,message_id,title,pinned_at,unpinned_at)"
            " VALUES('closed',?,?,'Note',?,?)",
            (agent, "post-" + post, at(500), at(1)),
        )
        return post

    keep = await db.run(fill)
    await prune(db, POLICY, NOW, pause=0)
    assert await db.run(lambda c: keys(c, "code_chat_posts")) == {keep}


async def test_denial_batches_limit_request_bytes(db: Database) -> None:
    agent = await make_agent(db, "A")

    def run(c: sqlite3.Connection) -> None:
        for _ in range(6):
            ident = add_audit(c, agent, at(40), decision="denied", code_read=0)
            c.execute(
                "UPDATE tool_audit SET request=? WHERE id=?",
                ('"' + "x" * (4 * 1024**2 - 2) + '"', ident),
            )
        count, cursor = retention._denials(c, at(30), ("", 0))
        assert count == 4 and cursor
        assert retention._denials(c, at(30), cursor) == (2, None)

    await db.run(run)


async def test_hour_of_full_change_requests(db: Database) -> None:
    agent = await make_agent(db, "A")

    def run(c: sqlite3.Connection) -> None:
        hour = hour_of("2026-12-09T12:00:00Z")
        assert hour
        body = '{"type":"lovelace/config/save","payload":""}'
        request = body[:-2] + "x" * (256 * 1024 - len(body)) + '"}'
        c.execute(
            "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<1000)"
            " INSERT INTO tool_audit(created_at,agent_id,agent_version,tool,level,"
            "request,decision,status)"
            " SELECT ?,?,1,'ha.admin_change','admin',?,'allowed','ok' FROM n",
            (at(0), agent, request),
        )
        # The time of one full read of the same requests, in the same run.
        full = _seconds(
            lambda: c.execute("SELECT SUM(length(request)) FROM tool_audit").fetchone()
        )
        took = _seconds(lambda: outside_ha_calls(c, agent, hour, 0, 50))
        # The page takes about 0.5 % of that: it does not read the requests.
        assert took < full / 10, (took, full)
        page = outside_ha_calls(c, agent, hour, 0, 50)
        assert page["ha_calls"] == 1000
        assert page["groups"][0]["target"] == "lovelace/config/save"

    await db.run(run)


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
