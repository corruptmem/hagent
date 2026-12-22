"""Migration 1480: the conversation turns of code agents (TASK-71).

The test builds a database at migration 1470 with a code agent, a chat
invocation, a test invocation and a dry run of a chat message (all with
the path ``code``), three
turns (ok, stopped by the budget, interrupted) and their provider calls.
Then it applies migration 1480 and checks that the earlier rows stay with
their rowids, that only the chat invocation that is not a dry run gets the
path ``conversation``, that each turn gets an invocation row with the cost
of the meter, that the chat links of the turns are filled, and that the
indexes stay.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import old_agent
from helpers.migrations import DROP_CODE_HARNESS, before

NOW = "2026-11-29T00:00:00+00:00"
DEFINITION = {
    "name": "Coder",
    "kind": "code",
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}
INDEXES = {
    "invocations_status",
    "invocations_agent",
    "invocations_last_result",
    "invocations_created",
    "invocations_parent",
    "invocations_coalesced",
}
PUSD = 10**12


def _db_at_1470(tmp_path: Path) -> sqlite3.Connection:
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) <= 1470:
            (early / item.name).write_text(item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    return conn


def _invocation(
    conn: sqlite3.Connection,
    agent_id: str,
    ident: str,
    source: str,
    *,
    dry_run: bool = False,
) -> None:
    conn.execute(
        "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
        " dry_run, request, created_at, status, path)"
        " VALUES (?, ?, ?, ?, ?, ?, '{}', ?, 'ok', 'code')",
        (ident, agent_id, agent_id, source, source, int(dry_run), NOW),
    )


def _turn(  # noqa: PLR0913 - one argument for each column
    conn: sqlite3.Connection,
    agent_id: str,
    turn_id: int,
    status: str,
    *,
    reasons: list[str],
    chat: list[str] | None = None,
    error: str | None = None,
    reply: str | None = None,
) -> None:
    wake = {"chat": [{"invocation_id": i, "text": "hi"} for i in chat or []]}
    conn.execute(
        "INSERT INTO code_turns (id, agent_id, started_at, ended_at, reasons,"
        " wake, status, error, reply) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            turn_id,
            agent_id,
            NOW,
            NOW,
            json.dumps(reasons),
            json.dumps(wake),
            status,
            error,
            reply,
        ),
    )


def _call(conn: sqlite3.Connection, agent_id: str, ident: str, usd: float) -> None:
    conn.execute(
        "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
        " agent_id, provider, call_type, model, status, cost_pusd, cost_source,"
        " invocation_id) VALUES (?, ?, '2026-11-29', ?, 'openai', 'chat', 'm',"
        " 'ok', ?, 'price_table', ?)",
        (NOW, NOW, agent_id, int(usd * PUSD), ident),
    )


def test_the_turns_get_rows_and_the_chat_gets_the_conversation_path(
    tmp_path: Path,
) -> None:
    conn = _db_at_1470(tmp_path)
    agent = old_agent(conn, DEFINITION)
    a = agent.id
    _invocation(conn, a, "chat-1", "chat")
    _invocation(conn, a, "test-1", "test")
    # A dry run of a chat message: the router ran it as a code test.
    _invocation(conn, a, "chat-test", "chat", dry_run=True)
    _turn(conn, a, 1, "ok", reasons=["chat", "schedule"], chat=["chat-1"], reply="hi")
    _turn(conn, a, 2, "failed", reasons=["error"], error="budget: spent")
    _turn(conn, a, 3, "interrupted", reasons=["attention"])
    _turn(conn, "gone", 4, "ok", reasons=["schedule"])
    _call(conn, a, f"code-{a}-1", 0.003)
    _call(conn, a, f"code-{a}-1", 0.002)
    rows_before = conn.execute(
        "SELECT rowid, id, source, status FROM invocations ORDER BY rowid"
    ).fetchall()
    migrate(conn, before(tmp_path, DROP_CODE_HARNESS))
    after = conn.execute(
        "SELECT rowid, id, source, status FROM invocations ORDER BY rowid"
    ).fetchall()
    assert [tuple(r) for r in after[: len(rows_before)]] == [
        tuple(r) for r in rows_before
    ]
    paths = dict(conn.execute("SELECT id, path FROM invocations").fetchall())
    assert paths["chat-1"] == "conversation"
    assert paths["test-1"] == "code"
    assert paths["chat-test"] == "code"
    rows = {
        r["id"]: r
        for r in conn.execute(
            "SELECT * FROM invocations WHERE source LIKE 'wake:%' ORDER BY rowid"
        )
    }
    # No row for a turn of an agent that the database does not hold.
    assert list(rows) == [f"code-{a}-1", f"code-{a}-2", f"code-{a}-3"]
    first = rows[f"code-{a}-1"]
    assert (first["source"], first["path"], first["status"]) == (
        "wake:chat+schedule",
        "conversation",
        "ok",
    )
    assert first["queue_key"] == f"{a}/wake"
    assert first["agent_version"] == agent.version
    assert first["cost_pusd"] == int(0.005 * PUSD)
    assert json.loads(first["result"]) == "hi"
    request = json.loads(first["request"])
    assert (request["turn_id"], request["chat"]) == (1, ["chat-1"])
    second = rows[f"code-{a}-2"]
    assert (second["status"], second["error_code"]) == ("error", "budget")
    third = rows[f"code-{a}-3"]
    assert (third["status"], third["error_code"]) == ("cancelled", "interrupted")
    names = {
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' "
            "AND tbl_name = 'invocations'"
        )
    }
    assert names >= INDEXES
    # The chat links of the earlier turns.
    links = conn.execute(
        "SELECT chat_invocation_id, turn_id FROM code_turn_chats"
    ).fetchall()
    assert [tuple(r) for r in links] == [("chat-1", 1)]
    plan = " ".join(
        str(r[3])
        for r in conn.execute(
            "EXPLAIN QUERY PLAN SELECT turn_id FROM code_turn_chats"
            " WHERE chat_invocation_id = 'chat-1'"
        )
    )
    assert "SCAN" not in plan
    assert conn.execute("SELECT history_commit FROM code_turns").fetchall()
    with pytest.raises(sqlite3.IntegrityError):
        _invocation(conn, a, "bad", "event")
        conn.execute("UPDATE invocations SET path = 'other' WHERE id = 'bad'")
    conn.close()
