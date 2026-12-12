"""The retention of the audit and trace rows of code agents (TASK-66.16).

The tests run the prune of ``code/retention.py`` on a file database with the
migrations. They prove the age limit and the cap of each rule, and that the
kept row kinds survive: HA changes, audited tools, denied calls, running
turns, the newest turn of a live agent, pinned turns and the top row of each
table. ``test_prune_benchmark`` measures a prune of 1,000,000 rows when
``HAGENT_RETENTION_BENCH=1``.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import store
from hagent_app.app import AppContext
from hagent_app.code import retention, turn_rows, wake_store
from hagent_app.code.outcomes import write_rows
from hagent_app.code.retention import CodeRetentionComponent, Policy, prune
from hagent_app.code.turn_rows import ToolCallRecord, invocation_id
from hagent_app.code.wakes import Wake
from hagent_app.config import Config
from hagent_app.http.events import ChangeEvents
from hagent_app.http.server import HttpServer
from hagent_app.inspection import InspectComponent
from hagent_app.inspection.queries import cost
from hagent_app.settings.component import SettingsComponent
from hagent_app.settings.model import (
    DEFAULT_CODE_RETENTION,
    SettingsPatchError,
    operator_only,
    parse_patch,
    setting_names,
)
from hagent_app.storage import Database
from hagent_app.storage.migrate import migrate
from helpers.agents import definition
from helpers.migrations import before
from helpers.tools import Harness, harness
from helpers.views import TRACE_VIEWS
from test_code_calls import CONTROL_LIGHT, TURN_ON, _calls
from test_code_shadow import _calls as shadow_calls
from test_code_shadow import _forecast_handler
from test_tool_executor import READ_LOUNGE_LIGHT, STRONG, _add_services, _ro_call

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
    origin: str | None = "code",
    decision: str = "allowed",
) -> int:
    cur = conn.execute(
        "INSERT INTO tool_audit (created_at, agent_id, agent_version,"
        " invocation_id, tool, level, request, decision, status, origin,"
        " code_read) VALUES (?, ?, 1, 'inv', ?, 'read', '{}', ?, ?, ?, ?)",
        (
            created_at,
            agent_id,
            tool,
            decision,
            "denied" if decision == "denied" else "ok",
            origin,
            code_read,
        ),
    )
    return int(cur.lastrowid or 0)


def add_turn(
    conn: sqlite3.Connection,
    agent_id: str,
    started_at: str,
    *,
    status: str = "ok",
    calls: int = 2,
) -> int:
    """A turn with its invocation row, a chat link and ``calls`` rows of the
    tool call index, through the writers of the wake service (review N1)."""
    chat_id = f"chat-{agent_id}-{started_at}"
    wake = Wake(chat=[{"invocation_id": chat_id, "text": "hi"}])
    turn_id = wake_store.start_turn(conn, agent_id, started_at, wake)
    if status != "running":
        wake_store.end_turn(conn, turn_id, started_at, status, reloaded=False)
    records = [
        ToolCallRecord("read_file", f"c{seq}", {}, ok=True, result="x")
        for seq in range(calls)
    ]
    turn_rows.add_tool_calls(
        conn, invocation_id(agent_id, turn_id), records, started_at
    )
    return turn_id


def count(conn: sqlite3.Connection, sql: str, *args: Any) -> int:
    return int(conn.execute(sql, args).fetchone()[0])


# ------------------------------------------------------------ the audit


async def test_old_reads_go_and_the_other_kinds_stay(db: Database) -> None:
    agent = await make_agent(db, "A")

    def fill(conn: sqlite3.Connection) -> dict[str, int]:
        return {
            "old_read": add_audit(conn, agent, at(30)),
            "new_read": add_audit(conn, agent, at(1)),
            "change": add_audit(
                conn, agent, at(30), tool="ha.call_service", code_read=0
            ),
            "audited": add_audit(conn, agent, at(30), tool="peer.send", code_read=0),
            "denied": add_audit(conn, agent, at(30), code_read=0, decision="denied"),
            "turn_read": add_audit(conn, agent, at(30), origin=None, code_read=0),
            "top": add_audit(conn, agent, at(1), tool="ha.call_service", code_read=0),
        }

    rows = await db.run(fill)
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted == {"tool_audit": 1}

    def left(conn: sqlite3.Connection) -> set[int]:
        return {r[0] for r in conn.execute("SELECT id FROM tool_audit")}

    assert await db.run(left) == set(rows.values()) - {rows["old_read"]}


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

    def left(conn: sqlite3.Connection) -> tuple[int, int, str]:
        return (
            count(
                conn,
                "SELECT COUNT(*) FROM tool_audit WHERE agent_id = ? AND code_read = 1",
                a,
            ),
            count(
                conn,
                "SELECT COUNT(*) FROM tool_audit WHERE agent_id = ? AND code_read = 1",
                b,
            ),
            conn.execute(
                "SELECT MIN(created_at) FROM tool_audit WHERE agent_id = ?"
                " AND code_read = 1",
                (a,),
            ).fetchone()[0],
        )

    kept_a, kept_b, oldest = await db.run(left)
    assert (kept_a, kept_b) == (10, 5)
    assert oldest == at(1 - 40 / 1000)


async def test_the_legacy_pass_deletes_old_reads_by_tool_name(db: Database) -> None:
    """Rows from before the flag: an old read goes, a newer one stops the
    pass, a write and a turn row stay. A later prune goes on."""
    agent = await make_agent(db, "A")

    def fill(conn: sqlite3.Connection) -> dict[str, int]:
        rows = {
            "old_read": add_audit(conn, agent, at(30), code_read=0),
            "old_write": add_audit(
                conn, agent, at(30), tool="knowledge.write", code_read=0
            ),
            "old_turn": add_audit(conn, agent, at(30), origin=None, code_read=0),
            "new_read": add_audit(conn, agent, at(2), code_read=0),
            "top": add_audit(conn, agent, at(2), tool="ha.call_service", code_read=0),
        }
        conn.execute(
            "UPDATE code_retention_legacy SET through = ?, next_id = 0",
            (rows["top"],),
        )
        return rows

    rows = await db.run(fill)
    await prune(db, POLICY, NOW, pause=0)

    def left(conn: sqlite3.Connection) -> set[int]:
        return {r[0] for r in conn.execute("SELECT id FROM tool_audit")}

    assert await db.run(left) == set(rows.values()) - {rows["old_read"]}
    # 20 days later the newer read is old too.
    await prune(db, POLICY, NOW + timedelta(days=20), pause=0)
    assert rows["new_read"] not in await db.run(left)
    state = await db.run(
        lambda c: c.execute(
            "SELECT through, next_id FROM code_retention_legacy"
        ).fetchone()
    )
    assert state[1] > state[0]


# ------------------------------------------------------------ the turns


async def test_old_turns_go_with_their_rows(db: Database) -> None:
    agent = await make_agent(db, "A")

    def fill(conn: sqlite3.Connection) -> list[int]:
        return [add_turn(conn, agent, at(500 - i)) for i in range(3)] + [
            add_turn(conn, agent, at(40)),
            add_turn(conn, agent, at(1)),
        ]

    old1, old2, old3, mid, new = await db.run(fill)
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted["code_turns"] == 3

    def state(conn: sqlite3.Connection) -> dict[str, Any]:
        return {
            "turns": [
                r[0] for r in conn.execute("SELECT id FROM code_turns ORDER BY id")
            ],
            "chats": count(conn, "SELECT COUNT(*) FROM code_turn_chats"),
            "invocations": count(
                conn, "SELECT COUNT(*) FROM invocations WHERE source LIKE 'wake:%'"
            ),
            "calls": [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT invocation_id FROM code_turn_tool_calls"
                )
            ],
            "marks": retention.marks(conn, agent),
            "pruned": retention.pruned_turn(conn, invocation_id(agent, old2)),
            "kept": retention.pruned_turn(conn, invocation_id(agent, mid)),
            "mid_calls": retention.calls_pruned(conn, agent, mid),
            "new_calls": retention.calls_pruned(conn, agent, new),
        }

    found = await db.run(state)
    assert found["turns"] == [mid, new]
    assert found["chats"] == 2
    assert found["invocations"] == 2
    # The index of the 40-day turn is past trace_days (30).
    assert found["calls"] == [invocation_id(agent, new)]
    assert found["marks"] == (old3, mid)
    assert found["pruned"] == {
        "id": invocation_id(agent, old2),
        "agent_id": agent,
        "turn_id": old2,
    }
    assert found["kept"] is None
    assert (found["mid_calls"], found["new_calls"]) == (True, False)
    assert old1 < old2


async def test_the_turn_cap_and_the_kept_turns(db: Database) -> None:
    """The cap keeps the newest turns. A pinned turn and a running turn stay,
    and the newest turn of a live agent stays even when it is old."""
    a = await make_agent(db, "A")
    b = await make_agent(db, "B")

    def fill(conn: sqlite3.Connection) -> dict[str, Any]:
        ids = [add_turn(conn, a, at(10 - i / 100)) for i in range(8)]
        conn.execute(
            "INSERT INTO code_pins (id, agent_id, message_id, title, pinned_at,"
            " unpinned_at) VALUES ('p1', ?, ?, 't', ?, ?)",
            (a, f"turn-{ids[1]}", at(9), at(8)),
        )
        lone = add_turn(conn, b, at(900))
        return {"a": ids, "lone": lone}

    rows = await db.run(fill)
    await prune(db, Policy.from_values({"turns_per_agent": 3}), NOW, pause=0)

    def left(conn: sqlite3.Connection, agent: str) -> list[int]:
        return [
            r[0]
            for r in conn.execute(
                "SELECT id FROM code_turns WHERE agent_id = ? ORDER BY id", (agent,)
            )
        ]

    ids = rows["a"]
    assert await db.run(lambda c: left(c, a)) == [ids[1], *ids[5:]]
    assert await db.run(lambda c: left(c, b)) == [rows["lone"]]


async def test_the_goal_outcomes_go_with_their_turn(db: Database) -> None:
    """TASK-224: the verdicts of the goal verifier and the reviews of the
    trajectory judge go with their turn. The outcomes of a pinned turn and of
    the newest turn stay."""
    agent = await make_agent(db, "A")

    def fill(conn: sqlite3.Connection) -> list[int]:
        ids = [add_turn(conn, agent, at(500 - i)) for i in range(3)]
        conn.execute(
            "INSERT INTO code_pins (id, agent_id, message_id, title, pinned_at)"
            " VALUES ('p1', ?, ?, 't', ?)",
            (agent, f"turn-{ids[1]}", at(9)),
        )
        for turn_id in ids:
            write_rows(
                conn,
                [
                    (invocation_id(agent, turn_id), "openai", "m", kind, at(1))
                    for kind in ("accepted", "steer")
                ],
            )
        return ids

    old, pinned, newest = await db.run(fill)
    await prune(db, POLICY, NOW, pause=0)
    left = await db.run(
        lambda c: sorted(
            {r[0] for r in c.execute("SELECT invocation_id FROM code_goal_outcomes")}
        )
    )
    assert left == sorted([invocation_id(agent, pinned), invocation_id(agent, newest)])
    assert old < pinned


async def test_the_turn_cap_moves_the_cost_of_a_pruned_turn_to_path_none(
    db: Database,
) -> None:
    """Review S2: the cap deletes turns inside the 366-day window of the
    cost report, with their invocation rows. The provider calls stay, so
    the totals stay. The cost of a pruned turn shows under the path
    ``none``. The docs state this rule."""
    agent = await make_agent(db, "A")

    def fill(conn: sqlite3.Connection) -> list[int]:
        ids = [add_turn(conn, agent, at(10 - i)) for i in range(4)]
        for turn_id in ids:
            conn.execute(
                "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
                " agent_id, provider, call_type, model, status, cost_pusd,"
                " cost_source, invocation_id) VALUES (?, ?, ?, ?, 'p', 'chat',"
                " 'm', 'ok', 1000000, 'price_table', ?)",
                (
                    NOW.isoformat(),
                    NOW.isoformat(),
                    NOW.date().isoformat(),
                    agent,
                    invocation_id(agent, turn_id),
                ),
            )
        return ids

    await db.run(fill)
    since = (NOW - timedelta(days=366)).date().isoformat()
    before = await db.run(lambda c: cost(c, since, agent))
    assert before["by_path"] == [{**before["total"], "path": "conversation"}]
    await prune(db, Policy.from_values({"turns_per_agent": 100}), NOW, pause=0)
    assert await db.run(lambda c: cost(c, since, agent)) == before
    # A cap below the floor of the setting shows the effect on 4 turns.
    await prune(db, replace(POLICY, turns_per_agent=1), NOW, pause=0)
    after = await db.run(lambda c: cost(c, since, agent))
    assert after["total"] == before["total"]
    paths = {r["path"]: r["calls"] for r in after["by_path"]}
    assert paths == {"none": 3, "conversation": 1}


async def test_run_once_reads_the_stored_setting(tmp_path: Path) -> None:
    """Review N1: the component reads the ``code_retention`` setting through
    the settings component at each prune."""
    config = Config(ha_url="http://ha.invalid", ha_token="t", data_dir=tmp_path)  # noqa: S106 - a fake token
    db = await Database.open(tmp_path / "hagent.db")
    settings = SettingsComponent(env={})
    ctx = AppContext(config, db, None, None, "test")  # type: ignore[arg-type]
    component = CodeRetentionComponent(
        settings.harness("code").code_retention, clock=lambda: NOW
    )
    try:
        await settings.start(ctx)
        await component.start(ctx)
        await component.stop()
        agent = await make_agent(db, "A")
        await db.run(
            lambda c: [add_audit(c, agent, at(days)) for days in (20, 10, 5, 1)]
        )
        report = await component.run_once()
        # The default (14 days) deletes the read of day 20 only.
        assert report.deleted == {"tool_audit": 1}
        await settings.service().update({"code.code_retention": {"audit_read_days": 3}})
        report = await component.run_once()
        # The stored value (3 days) deletes the reads of day 10 and day 5.
        assert report.deleted == {"tool_audit": 2}
    finally:
        await settings.stop()
        await db.close()


async def test_a_running_turn_stops_the_prune(db: Database) -> None:
    agent = await make_agent(db, "A")

    def fill(conn: sqlite3.Connection) -> list[int]:
        return [
            add_turn(conn, agent, at(600)),
            add_turn(conn, agent, at(590), status="running"),
            add_turn(conn, agent, at(580)),
            add_turn(conn, agent, at(1)),
        ]

    ids = await db.run(fill)
    await prune(db, POLICY, NOW, pause=0)
    left = await db.run(
        lambda c: [r[0] for r in c.execute("SELECT id FROM code_turns ORDER BY id")]
    )
    assert left == ids[1:]


# ------------------------------------------------------------ the rest


async def test_old_shadow_writes_go(db: Database) -> None:
    agent = await make_agent(db, "A")

    def fill(conn: sqlite3.Connection) -> None:
        for days in (60, 40, 1, 0.5):
            conn.execute(
                "INSERT INTO code_shadow_writes (agent_id, invocation_id,"
                " created_at, kind, tool, arguments) VALUES (?, 'i', ?, 'output',"
                " 'output.set', '{}')",
                (agent, at(days)),
            )

    await db.run(fill)
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted == {"code_shadow_writes": 2}


async def test_blocked_fingerprints_past_the_cap_go(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(retention, "MAX_BLOCKED_FINGERPRINTS", 3)
    agent = await make_agent(db, "A")

    def fill(conn: sqlite3.Connection) -> None:
        for i in range(5):
            conn.execute(
                "INSERT INTO code_fingerprints (agent_id, fingerprint, blocked_at,"
                " last_at) VALUES (?, ?, ?, ?)",
                (agent, f"fp{i}", at(10), at(5 - i)),
            )
        conn.execute(
            "INSERT INTO code_fingerprints (agent_id, fingerprint, last_at)"
            " VALUES (?, 'open', ?)",
            (agent, at(20)),
        )

    await db.run(fill)
    await prune(db, POLICY, NOW, pause=0)
    left = await db.run(
        lambda c: sorted(
            r[0] for r in c.execute("SELECT fingerprint FROM code_fingerprints")
        )
    )
    assert left == ["fp2", "fp3", "fp4", "open"]


async def test_a_deleted_agent_takes_its_rows(db: Database) -> None:
    """The small tables go with the delete. The prune then deletes the
    other rows of the agent, but the top row of each table stays."""
    gone = await make_agent(db, "Gone")
    live = await make_agent(db, "Live")

    def fill(conn: sqlite3.Connection) -> dict[str, Any]:
        conn.execute(
            "INSERT INTO code_wakes (agent_id, pending, updated_at) VALUES (?, ?, ?)",
            (gone, '{"schedule": true}', at(0)),
        )
        conn.execute(
            "INSERT INTO code_fingerprints (agent_id, fingerprint, last_at)"
            " VALUES (?, 'fp', ?)",
            (gone, at(0)),
        )
        live_turn = add_turn(conn, live, at(3))
        turns = [add_turn(conn, gone, at(2)), add_turn(conn, gone, at(1))]
        read = add_audit(conn, gone, at(1))
        change = add_audit(conn, gone, at(1), tool="ha.call_service", code_read=0)
        top_read = add_audit(conn, gone, at(0))
        conn.execute(
            "INSERT INTO code_shadow_writes (agent_id, invocation_id, created_at,"
            " kind, tool, arguments) VALUES (?, 'i', ?, 'output', 'output.set', '{}')",
            (gone, at(1)),
        )
        return {
            "live_turn": live_turn,
            "turns": turns,
            "read": read,
            "change": change,
            "top_read": top_read,
        }

    rows = await db.run(fill)
    await db.run(lambda c: store.delete_agent(c, gone, "keep"))

    def small(conn: sqlite3.Connection) -> tuple[int, int]:
        return (
            count(conn, "SELECT COUNT(*) FROM code_wakes WHERE agent_id = ?", gone),
            count(
                conn, "SELECT COUNT(*) FROM code_fingerprints WHERE agent_id = ?", gone
            ),
        )

    assert await db.run(small) == (0, 0)
    await prune(db, POLICY, NOW, pause=0)

    def state(conn: sqlite3.Connection) -> dict[str, Any]:
        return {
            "turns": [
                r[0] for r in conn.execute("SELECT id FROM code_turns ORDER BY id")
            ],
            "audit": {r[0] for r in conn.execute("SELECT id FROM tool_audit")},
            "shadow": count(conn, "SELECT COUNT(*) FROM code_shadow_writes"),
        }

    found = await db.run(state)
    # The newest turn of the deleted agent is the top row of the table.
    assert found["turns"] == [rows["live_turn"], rows["turns"][1]]
    # The HA change stays; the top read stays as the top row.
    assert found["audit"] == {rows["change"], rows["top_read"]}
    # The only row is the top row.
    assert found["shadow"] == 1


async def test_the_migration_removes_the_rows_of_deleted_agents(tmp_path: Path) -> None:
    version = 20261209024912
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path, autocommit=True)
    conn.row_factory = sqlite3.Row
    migrate(conn, before(tmp_path / "migrations", version))
    conn.execute(
        "INSERT INTO agents (id, name, current_version, created_at, updated_at,"
        " deleted_at) VALUES ('gone', 'Gone', 1, 'x', 'x', 'x'),"
        " ('live', 'Live', 1, 'x', 'x', NULL)"
    )
    for agent in ("gone", "live"):
        conn.execute(
            "INSERT INTO code_wakes (agent_id, updated_at) VALUES (?, 'x')", (agent,)
        )
        conn.execute(
            "INSERT INTO code_fingerprints (agent_id, fingerprint, last_at)"
            " VALUES (?, 'fp', 'x')",
            (agent,),
        )
    migrate(conn)
    assert [r[0] for r in conn.execute("SELECT agent_id FROM code_wakes")] == ["live"]
    assert [r[0] for r in conn.execute("SELECT agent_id FROM code_fingerprints")] == [
        "live"
    ]
    assert conn.execute(
        "SELECT through, next_id FROM code_retention_legacy"
    ).fetchone()[:] == (0, 0)
    conn.close()


# ------------------------------------------------------------ the executor


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    async with harness(tmp_path) as value:
        yield value


async def test_the_executor_flags_only_the_permitted_reads_from_code(
    h: Harness,
) -> None:
    agent = await h.agent(kind="code", **CONTROL_LIGHT, tools__peer=True)
    calls = _calls(h, agent)
    assert (await calls.run("ha.get_state", {"entity_id": "light.kitchen"})).ok
    assert (await calls.run("ha.call_service", TURN_ON)).ok
    assert (await calls.run("peer.list", {})).ok
    denied = await calls.run("ha.get_state", {"entity_id": "lock.front"})
    assert not denied.ok

    def rows(conn: sqlite3.Connection) -> list[tuple[str, str, int]]:
        return [
            (r[0], r[1], r[2])
            for r in conn.execute(
                "SELECT tool, decision, code_read FROM tool_audit"
                " WHERE agent_id = ? ORDER BY id",
                (agent.id,),
            )
        ]

    assert await h.db.run(rows) == [
        ("ha.get_state", "allowed", 1),
        ("ha.call_service", "allowed", 0),
        ("peer.list", "allowed", 1),
        ("ha.get_state", "denied", 0),
    ]


@pytest.mark.parametrize("mode", ["live", "shadow"])
async def test_a_read_path_service_call_is_a_read_until_shadow_records_it(
    h: Harness, mode: str
) -> None:
    """Review S1 and S3: a service call on the read path changes no HA state
    and writes nothing, so it is a permitted read (``code_read = 1``) and it
    goes by age. In shadow mode the tool records the call. The recorded
    audit row has ``code_read = 0``, so it stays while its would-be write
    points at it, also after the age limit of the reads."""
    await _add_services(h)
    _forecast_handler(h)
    agent = await h.agent(kind="code", mode=mode, **READ_LOUNGE_LIGHT)
    calls = shadow_calls(h, agent, shadow=mode == "shadow")
    result = await calls.run("ha.call_service", _ro_call("light.lounge", "get_info"))
    assert result.ok, result.error
    assert (result.recorded is not None) == (mode == "shadow")

    def rows(conn: sqlite3.Connection) -> list[tuple[int, str, int]]:
        return [
            (r[0], r[1], r[2])
            for r in conn.execute(
                "SELECT id, status, code_read FROM tool_audit WHERE agent_id = ?"
                " AND tool = 'ha.call_service'",
                (agent.id,),
            )
        ]

    [(audit_id, status, flag)] = await h.db.run(rows)
    assert (status, flag) == (("ok", 1) if mode == "live" else ("dry_run", 0))
    # The top row of tool_audit always stays (its ID must not come back), so
    # a later row of another kind goes on top.
    later = datetime.now(UTC) + timedelta(days=15)
    await h.db.run(
        lambda c: add_audit(c, agent.id, later.isoformat(), code_read=0, origin=None)
    )
    # 15 days later: past audit_read_days (14), inside shadow_write_days (30).
    await prune(h.db, POLICY, datetime.now(UTC) + timedelta(days=15), pause=0)
    left = await h.db.run(rows)
    links = await h.db.run(
        lambda c: [
            r[0]
            for r in c.execute(
                "SELECT audit_id FROM code_shadow_writes WHERE agent_id = ?",
                (agent.id,),
            )
        ]
    )
    if mode == "live":
        assert left == []
        assert links == []
    else:
        assert left == [(audit_id, "dry_run", 0)]
        assert links == [audit_id]


# ------------------------------------------------------------ TASK-214


def add_invocation(
    conn: sqlite3.Connection,
    agent_id: str,
    created_at: str,
    *,
    source: str = "event",
    status: str = "ok",
) -> str:
    """An invocation row that is not a turn row."""
    row_id = f"{source}-{agent_id}-{created_at}"
    conn.execute(
        "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
        " dry_run, request, created_at, status, path) VALUES (?, ?, 'q', ?, 'k',"
        " 0, '{}', ?, ?, 'code')",
        (row_id, agent_id, source, created_at, status),
    )
    return row_id


def add_code_invocation(conn: sqlite3.Connection, agent_id: str, at_: str) -> str:
    row_id = f"code-inv-{agent_id}-{at_}"
    conn.execute(
        "INSERT INTO code_invocations (invocation_id, agent_id, kind, mode,"
        " started_at, ended_at, wall_ms, status, stdout) VALUES (?, ?, 'event',"
        " 'live', ?, ?, 1.0, 'ok', 'out')",
        (row_id, agent_id, at_, at_),
    )
    return row_id


def add_post(
    conn: sqlite3.Connection, agent_id: str, at_: str, turn_id: int | None = None
) -> str:
    # A post ID has no prefix; a pin names the post as ``post-<ID>``.
    post_id = f"{agent_id[:8]}-{at_}"
    conn.execute(
        "INSERT INTO code_chat_posts (id, agent_id, turn_id, invocation_id,"
        " origin, text, created_at) VALUES (?, ?, ?, NULL, ?, 'text', ?)",
        (post_id, agent_id, turn_id, "turn" if turn_id else "code", at_),
    )
    return post_id


def add_provider_call(conn: sqlite3.Connection, agent_id: str, invocation: str) -> None:
    conn.execute(
        "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
        " agent_id, provider, call_type, model, status, cost_pusd,"
        " cost_source, invocation_id) VALUES (?, ?, ?, ?, 'p', 'chat',"
        " 'm', 'ok', 1000000, 'price_table', ?)",
        (
            NOW.isoformat(),
            NOW.isoformat(),
            NOW.date().isoformat(),
            agent_id,
            invocation,
        ),
    )


def _keys(conn: sqlite3.Connection, table: str, key: str) -> set[str]:
    return {str(r[0]) for r in conn.execute(f"SELECT {key} FROM {table}")}  # noqa: S608


async def test_the_other_rows_of_a_code_agent_follow_the_turn_rule(
    db: Database,
) -> None:
    """TASK-214: code_invocations, the invocation rows that are not turn rows
    and the posts with no turn go by turn_days and turns_per_agent. The cap
    keeps the rows of the last CAP_FLOOR_DAYS, each invocation that a
    provider call names, a pinned post and a queued invocation. The cost
    report and the provider calls (the budgets) do not change."""
    agent = await make_agent(db, "A")

    def fill(conn: sqlite3.Connection) -> dict[str, Any]:
        add_turn(conn, agent, at(1))
        ages = {"old": 500.0, "mid": 300.0, "recent": 20.0, "new": 1.0}
        rows: dict[str, Any] = {
            "code": {
                k: add_code_invocation(conn, agent, at(d)) for k, d in ages.items()
            },
            "inv": {k: add_invocation(conn, agent, at(d)) for k, d in ages.items()},
            "post": {k: add_post(conn, agent, at(d)) for k, d in ages.items()},
        }
        rows["queued"] = add_invocation(conn, agent, at(600), status="queued")
        rows["paid"] = add_invocation(conn, agent, at(20.5), source="test")
        add_provider_call(conn, agent, rows["paid"])
        rows["pinned"] = add_post(conn, agent, at(700))
        conn.execute(
            "INSERT INTO code_pins (id, agent_id, message_id, title, pinned_at)"
            " VALUES ('p1', ?, ?, 't', ?)",
            (agent, "post-" + rows["pinned"], at(700)),
        )
        return rows

    rows = await db.run(fill)
    since = (NOW - timedelta(days=366)).date().isoformat()
    cost_before = await db.run(lambda c: cost(c, since, agent))

    def state(conn: sqlite3.Connection) -> dict[str, set[str]]:
        return {
            "code": _keys(conn, "code_invocations", "invocation_id"),
            "inv": {
                str(r[0])
                for r in conn.execute(
                    "SELECT id FROM invocations WHERE source NOT LIKE 'wake:%'"
                )
            },
            "post": _keys(conn, "code_chat_posts", "id"),
        }

    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted == {
        "code_invocations": 1,
        "invocations": 1,
        "code_chat_posts": 1,
    }
    found = await db.run(state)
    for kind in ("code", "inv", "post"):
        assert rows[kind]["old"] not in found[kind], kind
        assert rows[kind]["mid"] in found[kind], kind

    # A cap of 1: the rows past the newest one go, but not inside the floor.
    await prune(db, replace(POLICY, turns_per_agent=1), NOW, pause=0)
    found = await db.run(state)
    r = rows
    assert found["code"] == {r["code"]["new"]}
    assert found["inv"] == {r["inv"]["new"], r["queued"], r["paid"]}
    assert found["post"] == {r["post"]["new"], r["pinned"]}
    assert await db.run(lambda c: cost(c, since, agent)) == cost_before
    paid = await db.run(
        lambda c: count(
            c, "SELECT COUNT(*) FROM provider_calls WHERE agent_id = ?", agent
        )
    )
    assert paid == 1

    # The floor: a cap of 1 keeps each row of the last 8 days.
    def recent(conn: sqlite3.Connection) -> list[str]:
        return [add_code_invocation(conn, agent, at(d)) for d in (7.0, 6.0)]

    kept = await db.run(recent)
    await prune(db, replace(POLICY, turns_per_agent=1), NOW, pause=0)
    found = await db.run(state)
    assert found["code"] == {r["code"]["new"], *kept}


def add_inbox_item(
    conn: sqlite3.Connection, agent_id: str, at_: str, kind: str, state: str
) -> int:
    ended = None if state in ("queued", "leased") else at_
    cursor = conn.execute(
        "INSERT INTO machine_inbox (agent_id, kind, cause, cause_text, state,"
        " attempt, trace_id, span_id, data, created_at, updated_at, ended_at)"
        " VALUES (?, ?, 'operator', 'x', ?, 0, 't', 's', '{}', ?, ?, ?)",
        (agent_id, kind, state, at_, at_, ended),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


async def test_the_chat_of_a_machine_agent_follows_the_turn_rule(
    db: Database,
) -> None:
    """TASK-210.16: a machine agent has no turns. Its posts (the agent side
    of the chat) go by the rule of the free posts, and its operator
    messages and answers (the operator side) go by the same rule. A waiting
    operator item and the other item kinds stay (the pipeline retention
    deletes them)."""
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
    assert await db.run(lambda c: count(c, "SELECT COUNT(*) FROM turns")) == 0
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted == {"code_chat_posts": 1, "machine_inbox": 2}
    found = await db.run(
        lambda c: {
            "post": _keys(c, "code_chat_posts", "id"),
            "inbox": {int(k) for k in _keys(c, "machine_inbox", "id")},
        }
    )
    assert found["post"] == {rows["post"]["mid"]}
    assert found["inbox"] == {
        rows["message"]["mid"],
        rows["waiting"],
        rows["wake"],
        rows["top"],
    }


async def test_a_turn_takes_its_posts_and_its_chat_messages(db: Database) -> None:
    """TASK-214: the posts of a deleted turn and the chat message that it
    answered go with it; a pinned post stays. The cap does not take a chat
    message that a kept turn answered."""
    agent = await make_agent(db, "A")

    def fill(conn: sqlite3.Connection) -> dict[str, Any]:
        old = add_turn(conn, agent, at(500))
        new = add_turn(conn, agent, at(30))
        last = add_turn(conn, agent, at(1))
        chats = {}
        for turn_id, days in ((old, 500), (new, 30)):
            chat = add_invocation(conn, agent, at(days + 0.01), source="chat")
            conn.execute(
                "INSERT INTO code_turn_chats (chat_invocation_id, turn_id)"
                " VALUES (?, ?)",
                (chat, turn_id),
            )
            chats[turn_id] = chat
        posts = {
            "old": add_post(conn, agent, at(500), old),
            "pinned": add_post(conn, agent, at(499.5), old),
            "new": add_post(conn, agent, at(30), new),
        }
        conn.execute(
            "INSERT INTO code_pins (id, agent_id, message_id, title, pinned_at)"
            " VALUES ('p1', ?, ?, 't', ?)",
            (agent, "post-" + posts["pinned"], at(499)),
        )
        return {"old": old, "new": new, "last": last, "chats": chats, "posts": posts}

    rows = await db.run(fill)
    await prune(db, replace(POLICY, turns_per_agent=100), NOW, pause=0)

    def state(conn: sqlite3.Connection) -> tuple[set[str], set[str]]:
        chats = {
            str(r[0])
            for r in conn.execute("SELECT id FROM invocations WHERE source = 'chat'")
        }
        return chats, _keys(conn, "code_chat_posts", "id")

    chats, posts = await db.run(state)
    assert chats == {rows["chats"][rows["new"]]}
    assert posts == {rows["posts"]["pinned"], rows["posts"]["new"]}
    # A cap of 2 keeps both turns. Two newer events fill the cap of the
    # other rows, but the chat message that a kept turn answered stays.
    await db.run(lambda c: [add_invocation(c, agent, at(d)) for d in (20.0, 10.0)])
    await prune(db, replace(POLICY, turns_per_agent=2), NOW, pause=0)
    chats, _ = await db.run(state)
    assert await db.run(lambda c: _keys(c, "code_turns", "id")) == {
        str(rows["new"]),
        str(rows["last"]),
    }
    assert chats == {rows["chats"][rows["new"]]}


async def test_the_dry_run_audit_row_goes_with_its_last_shadow_row(
    db: Database,
) -> None:
    """TASK-214: a would-be write past shadow_write_days takes its dry_run
    audit row, when no other shadow row of the call names it. An HA change
    stays."""
    agent = await make_agent(db, "A")

    def audit(conn: sqlite3.Connection, invocation: str, days: float) -> int:
        cur = conn.execute(
            "INSERT INTO tool_audit (created_at, agent_id, agent_version,"
            " invocation_id, tool, level, request, decision, status, origin,"
            " code_read) VALUES (?, ?, 1, ?, 'ha.call_service', 'control', '{}',"
            " 'allowed', 'dry_run', 'code', 0)",
            (at(days), agent, invocation),
        )
        return int(cur.lastrowid or 0)

    def shadow(
        conn: sqlite3.Connection, invocation: str, days: float, aid: int
    ) -> None:
        conn.execute(
            "INSERT INTO code_shadow_writes (agent_id, invocation_id, created_at,"
            " kind, tool, arguments, audit_id) VALUES (?, ?, ?, 'ha_write',"
            " 'ha.call_service', '{}', ?)",
            (agent, invocation, at(days), aid),
        )

    def fill(conn: sqlite3.Connection) -> dict[str, int]:
        gone = audit(conn, "i1", 60)
        shadow(conn, "i1", 60, gone)
        shadow(conn, "i1", 60, gone)
        split = audit(conn, "i2", 40)
        shadow(conn, "i2", 40, split)
        shadow(conn, "i2", 1, split)
        change = add_audit(conn, agent, at(60), tool="ha.call_service", code_read=0)
        top = audit(conn, "i3", 0.5)
        shadow(conn, "i3", 0.5, top)
        return {"gone": gone, "split": split, "change": change, "top": top}

    rows = await db.run(fill)
    report = await prune(db, POLICY, NOW, pause=0)
    assert report.deleted == {"code_shadow_writes": 3, "tool_audit": 1}
    left = await db.run(
        lambda c: {int(r[0]) for r in c.execute("SELECT id FROM tool_audit")}
    )
    assert left == {rows["split"], rows["change"], rows["top"]}


async def test_a_deleted_agent_keeps_its_paid_invocations_for_turn_days(
    db: Database,
) -> None:
    """Review S3: the first prune after a delete takes the code invocations,
    the posts and the unpaid invocation rows of the agent. An invocation that
    a provider call names stays. A later prune still finds the agent, and
    the paid invocation goes after turn_days."""
    gone = await make_agent(db, "Gone")
    live = await make_agent(db, "Live")

    def fill(conn: sqlite3.Connection) -> dict[str, str]:
        rows = {
            "paid": add_invocation(conn, gone, at(10)),
            "free": add_invocation(conn, gone, at(10.5)),
            "code": add_code_invocation(conn, gone, at(10)),
            "post": add_post(conn, gone, at(10)),
        }
        add_provider_call(conn, gone, rows["paid"])
        # The top rows of each table belong to the live agent.
        add_invocation(conn, live, at(0.5))
        add_code_invocation(conn, live, at(0.5))
        add_post(conn, live, at(0.5))
        return rows

    rows = await db.run(fill)
    await db.run(lambda c: store.delete_agent(c, gone, "keep"))

    def state(conn: sqlite3.Connection) -> tuple[int, int, set[str]]:
        return (
            count(
                conn, "SELECT COUNT(*) FROM code_invocations WHERE agent_id = ?", gone
            ),
            count(
                conn, "SELECT COUNT(*) FROM code_chat_posts WHERE agent_id = ?", gone
            ),
            {
                str(r[0])
                for r in conn.execute(
                    "SELECT id FROM invocations WHERE agent_id = ?", (gone,)
                )
            },
        )

    await prune(db, POLICY, NOW, pause=0)
    assert await db.run(state) == (0, 0, {rows["paid"]})
    # Only the mark row and the paid invocation find the agent now.
    assert gone in await db.run(retention.other_agents)
    await prune(db, POLICY, NOW + timedelta(days=POLICY.turn_days - 20), pause=0)
    assert await db.run(state) == (0, 0, {rows["paid"]})

    later = NOW + timedelta(days=POLICY.turn_days)
    await prune(db, POLICY, later, pause=0)
    assert await db.run(state) == (0, 0, set())
    assert gone not in await db.run(retention.other_agents)
    # The provider call stays for the budgets and the cost totals.
    paid = await db.run(
        lambda c: count(
            c, "SELECT COUNT(*) FROM provider_calls WHERE agent_id = ?", gone
        )
    )
    assert paid == 1


async def test_a_chat_message_of_a_kept_and_a_deleted_turn_stays(
    db: Database,
) -> None:
    """Review N6: a chat message that a deleted turn and a kept turn both
    answered stays with the kept turn. The cap of the other rows does not
    take it either."""
    agent = await make_agent(db, "A")

    def fill(conn: sqlite3.Connection) -> dict[str, Any]:
        old = add_turn(conn, agent, at(500))
        new = add_turn(conn, agent, at(30))
        add_turn(conn, agent, at(1))
        chat = add_invocation(conn, agent, at(500.01), source="chat")
        for turn_id in (old, new):
            conn.execute(
                "INSERT INTO code_turn_chats (chat_invocation_id, turn_id)"
                " VALUES (?, ?)",
                (chat, turn_id),
            )
        # Newer rows fill the cap of the other rows, and the top rowid of
        # invocations is not the chat message.
        for days in (20.0, 10.0):
            add_invocation(conn, agent, at(days))
        return {"old": old, "new": new, "chat": chat}

    rows = await db.run(fill)
    await prune(db, replace(POLICY, turns_per_agent=2), NOW, pause=0)

    def state(conn: sqlite3.Connection) -> tuple[set[str], set[str], list[int]]:
        return (
            _keys(conn, "code_turns", "id"),
            {
                str(r[0])
                for r in conn.execute(
                    "SELECT id FROM invocations WHERE source = 'chat'"
                )
            },
            [
                int(r[0])
                for r in conn.execute(
                    "SELECT turn_id FROM code_turn_chats WHERE chat_invocation_id = ?",
                    (rows["chat"],),
                )
            ],
        )

    turns, chats, links = await db.run(state)
    assert str(rows["old"]) not in turns
    assert str(rows["new"]) in turns
    assert chats == {rows["chat"]}
    assert links == [rows["new"]]


async def test_the_executor_flags_a_model_call_from_code_as_a_read(
    h: Harness,
) -> None:
    """TASK-214: llm.ask from code changes no HA state; its audit row is a
    read for the retention rule."""
    agent = await h.agent(kind="code", tools__peer=True)
    calls = _calls(h, agent)
    result = await calls.run("llm.ask", {"model": STRONG, "question": "Cold?"})
    assert result.ok, result.error
    flags = await h.db.run(
        lambda c: [
            (r[0], r[1])
            for r in c.execute(
                "SELECT tool, code_read FROM tool_audit WHERE agent_id = ?",
                (agent.id,),
            )
        ]
    )
    assert flags == [("llm.ask", 1)]
    assert {"llm.ask", "llm.decide"} <= set(retention.LEGACY_READ_TOOLS)


# ------------------------------------------------------------ inspect


async def test_the_trace_of_a_pruned_turn_is_a_state(tmp_path: Path) -> None:
    db = await Database.open(tmp_path / "hagent.db")
    try:
        agent = await make_agent(db, "A")
        old, kept, new = await db.run(
            lambda c: [
                add_turn(c, agent, at(500)),
                add_turn(c, agent, at(40)),
                add_turn(c, agent, at(1)),
            ]
        )
        await prune(db, POLICY, NOW, pause=0)
        inspect = InspectComponent(
            ChangeEvents(), secrets=list, time_zone=lambda: UTC, views=TRACE_VIEWS
        )
        ctx = AppContext(None, db, None, None, "test")  # type: ignore[arg-type]
        await inspect.start(ctx)
        http = HttpServer(host="127.0.0.1", port=0)
        http.add_routes(inspect.routes())
        async with TestClient(TestServer(http.make_app())) as client:
            resp = await client.get(f"/api/inspect/invocations/code-{agent}-{old}")
            assert resp.status == 410
            body = await resp.json()
            assert body["error"]["code"] == "invocation_pruned"
            assert body["error"]["details"]["turn_id"] == old
            resp = await client.get(f"/api/inspect/invocations/code-{agent}-{new + 5}")
            assert resp.status == 404
            resp = await client.get(f"/api/inspect/invocations/code-{agent}-{kept}")
            assert resp.status == 200
            [turn] = (await resp.json())["turns"]
            assert turn["calls_pruned"] is True
            assert turn["tool_calls"] == []
            resp = await client.get(f"/api/inspect/invocations/code-{agent}-{new}")
            [turn] = (await resp.json())["turns"]
            assert turn["calls_pruned"] is False
            assert len(turn["tool_calls"]) == 2
        await inspect.stop()
    finally:
        await db.close()


# ------------------------------------------------------------ settings


def test_the_setting_has_defaults_floors_and_an_operator_only_flag() -> None:
    # TASK-208.4: a setting of the code harness only.
    assert "code.code_retention" in setting_names()
    assert "pipeline.code_retention" not in setting_names()
    assert operator_only("code.code_retention")
    patch = parse_patch({"code.code_retention": {"turn_days": 30, "trace_days": None}})
    assert patch.changes() == {
        "code.code_retention": {
            "audit_read_days": None,
            "audit_reads_per_agent": None,
            "turn_days": 30,
            "turns_per_agent": None,
            "trace_days": None,
            "shadow_write_days": None,
        }
    }
    for bad in (
        {"turn_days": 1},
        {"shadow_write_days": 1},
        {"audit_reads_per_agent": 10},
        {"unknown": 1},
    ):
        with pytest.raises(SettingsPatchError):
            parse_patch({"code.code_retention": bad})
    policy = Policy.from_values({"turn_days": 30, "trace_days": None})
    assert policy.turn_days == 30
    assert policy.trace_days == DEFAULT_CODE_RETENTION["trace_days"]


# ------------------------------------------------------------ benchmark


@pytest.mark.skipif(
    os.environ.get("HAGENT_RETENTION_BENCH") != "1",
    reason="set HAGENT_RETENTION_BENCH=1 to measure a prune of 1,000,000 rows",
)
async def test_prune_benchmark(db: Database) -> None:
    """Prune 1,000,000 old permitted reads of 4 agents while a writer adds an
    audit row each 10 ms. Print the time, the longest batch and the longest
    wait of a write."""
    agents = [await make_agent(db, f"A{i}") for i in range(4)]
    request = json.dumps({"entity_id": "sensor.x", "pad": "a" * 300})

    def fill(conn: sqlite3.Connection) -> None:
        conn.execute("BEGIN")
        conn.executemany(
            "INSERT INTO tool_audit (created_at, agent_id, agent_version,"
            " invocation_id, tool, level, request, decision, status, origin,"
            " code_read) VALUES (?, ?, 1, 'inv', 'ha.get_state', 'read', ?,"
            " 'allowed', 'ok', 'code', 1)",
            ((at(30 - i / 100_000), agents[i % 4], request) for i in range(1_000_000)),
        )
        conn.execute("COMMIT")

    await db.run(fill)
    waits: list[float] = []
    done = asyncio.Event()

    async def writer() -> None:
        while not done.is_set():
            t0 = time.perf_counter()
            await db.run(lambda c: add_audit(c, agents[0], at(0)))
            waits.append((time.perf_counter() - t0) * 1000)
            await asyncio.sleep(0.01)

    task = asyncio.create_task(writer())
    report = await prune(db, POLICY, NOW)
    done.set()
    await task
    left = await db.run(
        lambda c: count(
            c, "SELECT COUNT(*) FROM tool_audit WHERE created_at < ?", at(14)
        )
    )
    print(
        f"\nprune of {report.deleted}: {report.total_ms / 1000:.1f} s,"
        f" {report.batches} batches, longest batch {report.max_batch_ms:.1f} ms;"
        f" {len(waits)} writes, longest wait {max(waits):.1f} ms,"
        f" median {sorted(waits)[len(waits) // 2]:.2f} ms"
    )
    assert report.deleted == {"tool_audit": 1_000_000}
    assert left == 0
