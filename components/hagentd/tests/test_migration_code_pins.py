"""The migration of the pins (TASK-158): the open operator questions become
pinned chat messages, and the setting pin_notify gets the phone approvers.

The tables exist after ``migrate``. The test runs the data part of the file
again on rows that an older release wrote.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition, old_agent
from helpers.migrations import REMOVE_APPROVALS, before

MIGRATION = "20261205011418_code_pins.sql"
MARK = "-- The migration of the open questions."
# The question of a goal stall, as the code harness wrote it.
STALL_QUESTION = (
    "The agent paused its goal: {reason}. Goal: {goal} What should the agent "
    "do now? Your reply to this pin resumes the goal."
)
USER_A = "a" * 32
USER_B = "b" * 32
USER_C = "c" * 32


def _data_part() -> str:
    text = (default_source() / MIGRATION).read_text()
    return text[text.index(MARK) :]


def _question(  # noqa: PLR0913, PLR0917 - one column each
    conn: sqlite3.Connection,
    agent: tuple[str, int],
    ident: str,
    status: str,
    question: dict[str, object],
    kind: str = "question",
) -> None:
    conn.execute(
        "INSERT INTO approval_requests (id, created_at, expires_at, agent_id, "
        "agent_version, tool, summary, request, approvers, status, mode, kind, "
        "question) VALUES (?, '2026-12-01T10:00:00+00:00', 't', ?, ?, "
        "'operator.ask', 's', '{}', '[]', ?, 'async', ?, ?)",
        (ident, *agent, status, kind, json.dumps(question)),
    )


def _db(tmp_path: Path) -> tuple[sqlite3.Connection, tuple[str, int]]:
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, REMOVE_APPROVALS))
    # The store reads the agents.kind column of a later schema
    # (TASK-255.3), so the test writes the agent with plain SQL.
    agent = old_agent(conn, definition(kind="code")).id
    return conn, (agent, 1)


def test_open_questions_become_pinned_posts(tmp_path: Path) -> None:
    conn, agent = _db(tmp_path)
    long = "Which room\nis cold? " + "x" * 200
    _question(conn, agent, "1" * 32, "pending", {"question": long, "options": []})
    _question(
        conn,
        agent,
        "2" * 32,
        "pending",
        {
            "question": "Heat the bath?",
            "options": [{"label": "yes"}, {"label": "no"}],
        },
    )
    _question(conn, agent, "3" * 32, "answered", {"question": "Old?", "options": []})
    conn.executescript(_data_part())

    posts = {
        r["id"]: r for r in conn.execute("SELECT * FROM code_chat_posts").fetchall()
    }
    assert set(posts) == {"1" * 32, "2" * 32}
    assert posts["2" * 32]["text"] == "Heat the bath?\n\nOptions: yes, no"
    assert posts["1" * 32]["text"] == long
    assert posts["1" * 32]["origin"] == "migration"
    assert posts["1" * 32]["agent_id"] == agent[0]
    pins = {
        r["message_id"]: r for r in conn.execute("SELECT * FROM code_pins").fetchall()
    }
    assert set(pins) == {"post-" + "1" * 32, "post-" + "2" * 32}
    title = pins["post-" + "1" * 32]["title"]
    assert len(title) == 120
    assert "\n" not in title
    assert title.startswith("Which room is cold?")
    assert pins["post-" + "2" * 32]["unpinned_at"] is None
    # The questions end, and the delivery gives no decision to the agent.
    rows = {
        r["id"]: (r["status"], r["delivered_at"] is not None)
        for r in conn.execute("SELECT id, status, delivered_at FROM approval_requests")
    }
    assert rows["1" * 32] == ("cancelled", True)
    assert rows["2" * 32] == ("cancelled", True)
    assert rows["3" * 32] == ("answered", False)


def test_pending_calls_stay(tmp_path: Path) -> None:
    conn, agent = _db(tmp_path)
    _question(conn, agent, "4" * 32, "pending", {}, kind="call")
    conn.executescript(_data_part())
    assert conn.execute("SELECT COUNT(*) FROM code_pins").fetchone()[0] == 0
    status = conn.execute("SELECT status FROM approval_requests").fetchone()[0]
    assert status == "pending"


def test_pin_notify_gets_the_phone_approvers(tmp_path: Path) -> None:
    conn, _ = _db(tmp_path)
    approvals = {
        "approvers": [USER_A, USER_B],
        "api_approvers": [USER_C],
        "notify_services": {USER_B: ["mobile_app_one", "mobile_app_two"]},
        "timeout_seconds": 300,
    }
    conn.execute(
        "INSERT INTO app_settings (key, value, updated_at) VALUES "
        "('approvals', ?, 't')",
        (json.dumps(approvals),),
    )
    conn.executescript(_data_part())
    raw = conn.execute(
        "SELECT value FROM app_settings WHERE key = 'pin_notify'"
    ).fetchone()[0]
    assert json.loads(raw) == {
        "users": [USER_A],
        "services": ["mobile_app_one", "mobile_app_two"],
    }
    # A second run keeps the stored value.
    conn.execute(
        'UPDATE app_settings SET value = \'{"users":[],"services":[]}\' '
        "WHERE key = 'pin_notify'"
    )
    conn.executescript(_data_part())
    raw = conn.execute(
        "SELECT value FROM app_settings WHERE key = 'pin_notify'"
    ).fetchone()[0]
    assert json.loads(raw) == {"users": [], "services": []}


def test_no_approvals_no_pin_notify(tmp_path: Path) -> None:
    conn, _ = _db(tmp_path)
    conn.executescript(_data_part())
    found = conn.execute("SELECT 1 FROM app_settings WHERE key = 'pin_notify'")
    assert found.fetchone() is None


def test_goal_stall_questions_stay(tmp_path: Path) -> None:
    conn, agent = _db(tmp_path)
    stall = STALL_QUESTION.format(reason="no progress", goal="Warm the hall.")
    _question(conn, agent, "5" * 32, "pending", {"question": stall, "options": []})
    _question(conn, agent, "6" * 32, "pending", {"question": "Ask?", "options": []})
    conn.executescript(_data_part())

    posts = {r[0] for r in conn.execute("SELECT id FROM code_chat_posts")}
    assert posts == {"6" * 32}
    pins = {r[0] for r in conn.execute("SELECT message_id FROM code_pins")}
    assert pins == {"post-" + "6" * 32}
    rows = dict(conn.execute("SELECT id, status FROM approval_requests").fetchall())
    assert rows["5" * 32] == "pending"
    assert rows["6" * 32] == "cancelled"


def test_titles_are_one_clean_line(tmp_path: Path) -> None:
    conn, agent = _db(tmp_path)
    messy = "  Which\troom\r\n\n   is" + " " * 40 + "cold?  "
    _question(conn, agent, "7" * 32, "pending", {"question": messy, "options": []})
    _question(conn, agent, "8" * 32, "pending", {"question": " \n\t ", "options": []})
    conn.executescript(_data_part())

    titles = dict(conn.execute("SELECT id, title FROM code_pins").fetchall())
    assert titles["7" * 32] == "Which room is cold?"
    assert titles["8" * 32] == "Question of the agent"
