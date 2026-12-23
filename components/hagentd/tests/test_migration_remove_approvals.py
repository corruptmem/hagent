"""The migration that removes the approvals and the change requests
(TASK-159), and its revert file.

The test builds a database at the version before the migration, with rows
of each kind that an older release wrote: held calls, questions, a stall
question of a goal, answers, change requests, the removed settings and the
approval rules of a definition. It checks:

- each removed table has a backup with every row;
- each pending held call, question and change request has a denied row in
  the audit log;
- the pending stall question is a pin with the same ID;
- the removed settings and the approval rules are gone, with backups;
- the revert file builds the old tables again, and the migration runs
  again after it.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition, old_agent
from helpers.migrations import REMOVE_APPROVALS, before

REVERT = (
    Path(__file__).resolve().parents[1]
    / "src/hagent_app/storage/revert/20261205123517_remove_approvals.sql"
)
# The question of a goal stall, as the code harness wrote it.
STALL_QUESTION = (
    "The agent paused its goal: {reason}. Goal: {goal} What should the agent "
    "do now? Your reply to this pin resumes the goal."
)
STALL_ID = "5" * 32
USER = "a" * 32
RULES = {"tools": ["manage.*"], "services": ["light.turn_on"], "entities": []}


def _request(  # noqa: PLR0913 - one column each
    conn: sqlite3.Connection,
    agent: tuple[str, int],
    ident: str,
    status: str,
    *,
    mode: str = "async",
    kind: str = "call",
    question: dict[str, object] | None = None,
    origin: str | None = "code",
) -> None:
    conn.execute(
        "INSERT INTO approval_requests (id, created_at, expires_at, agent_id, "
        "agent_version, invocation_id, tool, summary, request, approvers, "
        "status, mode, kind, origin, arguments, question) VALUES (?, "
        "'2026-12-01T10:00:00+00:00', 't', ?, ?, 'inv1', ?, 's', ?, '[]', ?, "
        "?, ?, ?, ?, ?)",
        (
            ident,
            *agent,
            "operator.ask" if kind == "question" else "ha.call_service",
            json.dumps({"domain": "light", "service": "turn_on"}),
            status,
            mode,
            kind,
            origin,
            None if kind == "question" else json.dumps({"domain": "light"}),
            None if question is None else json.dumps(question),
        ),
    )


def _change_request(
    conn: sqlite3.Connection, agent_id: str, ident: str, status: str, kind: str
) -> None:
    conn.execute(
        "INSERT INTO code_requests (id, agent_id, kind, status, commit_sha, "
        "blob, text, reason, created_at, updated_at) VALUES (?, ?, ?, ?, "
        "'c1', ?, 'budget = 2', 'more budget', 't', 't')",
        (ident, agent_id, kind, status, ident),
    )


def _db(tmp_path: Path) -> tuple[sqlite3.Connection, tuple[str, int]]:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, REMOVE_APPROVALS))
    # The store reads the agents.kind column of a later schema
    # (TASK-255.3), so the test writes the agent with plain SQL.
    agent = old_agent(conn, definition(kind="code"))
    key = (agent.id, 1)
    # The approval rules of a definition of an older release.
    conn.execute(
        "UPDATE agent_versions SET definition = json_set(definition, "
        "'$.approval', json(?)) WHERE agent_id = ?",
        (json.dumps(RULES), agent.id),
    )
    _request(conn, key, "held", "pending")
    _request(conn, key, "waits", "pending", mode="wait", origin=None)
    _request(conn, key, "done", "accepted")
    _request(conn, key, "asked", "pending", kind="question", question={"question": "?"})
    stall = STALL_QUESTION.format(reason="no progress", goal="Warm rooms.")
    _request(
        conn,
        key,
        STALL_ID,
        "pending",
        kind="question",
        question={"question": stall},
        origin="turn",
    )
    conn.execute(
        "INSERT INTO approval_answers (request_id, received_at, decision, via, "
        "outcome) VALUES ('done', 't', 'accept', 'api', 'applied')"
    )
    _change_request(conn, agent.id, "core1", "pending", "core")
    _change_request(conn, agent.id, "pkg1", "approved", "packages")
    for name, value in (
        ("approvals", {"approvers": [USER], "timeout_seconds": 300}),
        ("guard_judge_model", "openai:gpt-5-mini"),
        ("pin_notify", {"users": [USER], "services": []}),
    ):
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, 't')",
            (name, json.dumps(value)),
        )
    conn.commit()
    return conn, key


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }


def _count(conn: sqlite3.Connection, sql: str, *args: object) -> int:
    return int(conn.execute(sql, args).fetchone()[0])


def test_the_migration_backs_up_records_and_drops(tmp_path: Path) -> None:
    conn, agent = _db(tmp_path)
    migrate(conn, default_source())

    tables = _tables(conn)
    assert not {"approval_requests", "approval_answers", "code_requests"} & tables
    assert _count(conn, "SELECT count(*) FROM approval_requests_backup") == 5
    assert _count(conn, "SELECT count(*) FROM approval_answers_backup") == 1
    assert _count(conn, "SELECT count(*) FROM code_requests_backup") == 2

    # One denied audit row for each pending request, except the stall
    # question, which is a pin now.
    audit = conn.execute(
        "SELECT tool, level, request, reason_code, status, origin, invocation_id "
        "FROM tool_audit ORDER BY id"
    ).fetchall()
    ids = sorted(
        json.loads(r["request"]).get("approval_request_id")
        or json.loads(r["request"])["change_request_id"]
        for r in audit
    )
    assert ids == ["asked", "core1", "held", "waits"]
    assert {r["reason_code"] for r in audit} == {"approvals_removed"}
    assert {r["status"] for r in audit} == {"denied"}
    held = next(r for r in audit if "held" in r["request"])
    assert held["tool"] == "ha.call_service"
    assert held["origin"] == "code"
    assert held["invocation_id"] == "inv1"
    assert json.loads(held["request"])["arguments"] == {"domain": "light"}
    core = next(r for r in audit if "core1" in r["request"])
    assert core["tool"] == "change_request.core"

    # The stall question is a pin with the same ID: the goal file finds it.
    pin = conn.execute(
        "SELECT agent_id, message_id, title, unpinned_at FROM code_pins WHERE id = ?",
        (STALL_ID,),
    ).fetchone()
    assert tuple(pin) == (
        agent[0],
        "post-" + STALL_ID,
        "Goal paused: the agent needs the operator",
        None,
    )
    post = conn.execute(
        "SELECT text, origin FROM code_chat_posts WHERE id = ?", (STALL_ID,)
    ).fetchone()
    assert post["text"].startswith("The agent paused its goal: no progress")
    assert post["origin"] == "migration"

    # The removed settings are gone, with a backup; pin_notify stays.
    keys = {r[0] for r in conn.execute("SELECT key FROM app_settings")}
    assert "pin_notify" in keys
    assert not {"approvals", "guard_judge_model"} & keys
    backed = {r[0] for r in conn.execute("SELECT key FROM settings_backup_task159")}
    assert backed == {"approvals", "guard_judge_model"}

    # The approval rules are gone, with a backup.
    row = conn.execute(
        "SELECT definition FROM agent_versions WHERE agent_id = ?", (agent[0],)
    ).fetchone()
    assert "approval" not in json.loads(row[0])
    [rules] = conn.execute("SELECT approval FROM approval_rules_backup").fetchall()
    assert json.loads(rules[0]) == RULES
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_revert_builds_the_old_tables_again(tmp_path: Path) -> None:
    conn, agent = _db(tmp_path)
    migrate(conn, default_source())
    conn.executescript(REVERT.read_text())

    tables = _tables(conn)
    assert {"approval_requests", "approval_answers", "code_requests"} <= tables
    assert (
        not {
            "approval_requests_backup",
            "approval_answers_backup",
            "code_requests_backup",
            "settings_backup_task159",
            "approval_rules_backup",
        }
        & tables
    )
    assert _count(conn, "SELECT count(*) FROM approval_requests") == 5
    assert _count(conn, "SELECT count(*) FROM approval_answers") == 1
    assert _count(conn, "SELECT count(*) FROM code_requests") == 2
    assert (
        _count(conn, "SELECT count(*) FROM approval_requests WHERE status = 'pending'")
        == 4
    )
    keys = {r[0] for r in conn.execute("SELECT key FROM app_settings")}
    assert {"approvals", "guard_judge_model", "pin_notify"} <= keys
    row = conn.execute(
        "SELECT definition FROM agent_versions WHERE agent_id = ?", (agent[0],)
    ).fetchone()
    assert json.loads(row[0])["approval"] == RULES
    assert (
        _count(
            conn,
            "SELECT count(*) FROM schema_migrations WHERE version = ?",
            REMOVE_APPROVALS,
        )
        == 0
    )
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

    # The migration runs again after the revert.
    migrate(conn, default_source())
    assert "approval_requests" not in _tables(conn)
    assert _count(conn, "SELECT count(*) FROM approval_requests_backup") == 5
    # N4 of the TASK-159 review: the second run writes no second audit row
    # for a request that is still pending.
    assert (
        _count(
            conn,
            "SELECT count(*) FROM tool_audit WHERE reason_code = 'approvals_removed'",
        )
        == 4
    )
