import sqlite3
from pathlib import Path

import pytest
from hagent_app.storage import Database, MigrationError, connect, database, migrate
from hagent_app.storage.migrate import default_source, discover


def _write(directory: Path, name: str, sql: str) -> None:
    (directory / name).write_text(sql)


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    return {r[0] for r in rows}


def _versions(conn: sqlite3.Connection) -> list[int]:
    rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version")
    return [r[0] for r in rows]


def test_package_migrations_apply_and_are_idempotent(tmp_path: Path) -> None:
    conn = connect(tmp_path / "db.sqlite")
    assert migrate(conn) == _package_versions()
    assert "app_info" in _tables(conn)
    assert migrate(conn) == []
    assert _versions(conn) == _package_versions()


def test_package_migration_names_are_valid() -> None:
    migrations = discover(default_source())
    assert migrations[0].version == 1
    # Each area owns a range of 100 versions (app/README.md).
    assert all(0 < m.version < 10000 for m in migrations)


def _package_versions() -> list[int]:
    return [m.version for m in discover(default_source())]


def test_numeric_order_and_late_lower_version(tmp_path: Path) -> None:
    src = tmp_path / "m"
    src.mkdir()
    _write(src, "0100_agents.sql", "CREATE TABLE agents (id INTEGER PRIMARY KEY);")
    _write(src, "0001_core.sql", "CREATE TABLE core (id INTEGER PRIMARY KEY);")
    _write(src, "README.txt", "ignored")
    conn = connect(":memory:")
    assert migrate(conn, src) == [1, 100]
    # A lower version merges after a higher one has run. It still applies.
    _write(src, "0002_more.sql", "CREATE TABLE more (id INTEGER PRIMARY KEY);")
    assert migrate(conn, src) == [2]
    assert _versions(conn) == [1, 2, 100]
    assert {"core", "agents", "more"} <= _tables(conn)


def test_failed_migration_leaves_nothing(tmp_path: Path) -> None:
    src = tmp_path / "m"
    src.mkdir()
    _write(src, "0001_core.sql", "CREATE TABLE core (id INTEGER PRIMARY KEY);")
    _write(
        src,
        "0002_bad.sql",
        "CREATE TABLE half (id INTEGER PRIMARY KEY);\nTHIS IS NOT SQL;",
    )
    conn = connect(":memory:")
    with pytest.raises(MigrationError, match="0002_bad"):
        migrate(conn, src)
    assert _versions(conn) == [1]
    assert "half" not in _tables(conn)
    assert not conn.in_transaction


@pytest.mark.parametrize(
    ("names", "match"),
    [
        (["0001_a.sql", "0001_b.sql"], "two migrations"),
        (["1_short.sql"], "bad migration file name"),
        (["0003_Upper.sql"], "bad migration file name"),
        (["0000_zero.sql"], "reserved"),
    ],
)
def test_bad_migration_files(tmp_path: Path, names: list[str], match: str) -> None:
    for name in names:
        _write(tmp_path, name, "SELECT 1;")
    with pytest.raises(MigrationError, match=match):
        migrate(connect(":memory:"), tmp_path)


def test_migrate_needs_autocommit() -> None:
    conn = sqlite3.connect(":memory:")
    with pytest.raises(MigrationError, match="autocommit"):
        migrate(conn)


async def test_database_open_runs_migrations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The real migrations, not the copy of the test template (conftest.py).
    monkeypatch.setattr(database, "migrate", migrate)
    path = tmp_path / "hagent.db"
    db = await Database.open(path)
    try:
        assert db.applied_migrations == _package_versions()
        mode = await db.run(lambda c: c.execute("PRAGMA journal_mode").fetchone()[0])
        fks = await db.run(lambda c: c.execute("PRAGMA foreign_keys").fetchone()[0])
        assert mode == "wal"
        assert fks == 1
    finally:
        await db.close()
    db = await Database.open(path)
    try:
        assert db.applied_migrations == []
    finally:
        await db.close()


def test_1131_keeps_backtests_and_cases_and_allows_time_limit(
    tmp_path: Path,
) -> None:
    """The rebuild of rule_backtests keeps the cases (ON DELETE CASCADE)."""
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) < 1131:
            _write(early, item.name, item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    conn.execute(
        "INSERT INTO rule_backtests (id, agent_id, rule_id, version, agent_version,"
        " status, started_at, since, until) VALUES"
        " ('b1', 'a', 'r', 1, 1, 'ok', 't', 's', 'u')"
    )
    conn.execute(
        "INSERT INTO rule_backtest_cases (backtest_id, seq, invocation_id,"
        " invocation_at, outcome) VALUES ('b1', 0, 'i', 't', 'agreed')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE rule_backtests SET status = 'time_limit'")
    # Later migrations run too.
    assert migrate(conn)[0] == 1131
    assert conn.execute("SELECT COUNT(*) FROM rule_backtest_cases").fetchone()[0] == 1
    conn.execute("UPDATE rule_backtests SET status = 'time_limit'")
    # The cascade still works after the rebuild.
    conn.execute("DELETE FROM rule_backtests WHERE id = 'b1'")
    assert conn.execute("SELECT COUNT(*) FROM rule_backtest_cases").fetchone()[0] == 0


def test_1140_adds_the_reasoning_effort_to_old_calls(tmp_path: Path) -> None:
    """Task-40: older provider calls have no effort and were not sent one."""
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) < 1140:
            _write(early, item.name, item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    conn.execute(
        "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
        " provider, call_type, model, status, input_tokens, cache_read_tokens,"
        " cache_write_tokens, output_tokens, cost_pusd, cost_source, reserved_pusd)"
        " VALUES ('t', 't', 'd', 'openai', 'chat', 'm', 'ok', 1, 0, 0, 1, 1,"
        " 'price_table', 1)"
    )
    assert 1140 in migrate(conn)
    row = conn.execute(
        "SELECT reasoning_effort, reasoning_effort_sent FROM provider_calls"
    ).fetchone()
    assert tuple(row) == (None, 0)


def test_1150_keeps_rules_versions_and_stats_and_allows_shadow(
    tmp_path: Path,
) -> None:
    """Task-42: the rebuild of rules keeps every row and every reference."""
    early = tmp_path / "early"
    early.mkdir()
    for item in default_source().iterdir():
        if item.name.endswith(".sql") and int(item.name[:4]) < 1150:
            _write(early, item.name, item.read_text())
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, early)
    conn.execute(
        "INSERT INTO agents (id, name, current_version, created_at, updated_at)"
        " VALUES ('a', 'A', 1, 't', 't')"
    )
    for n, state in enumerate(("draft", "active", "off")):
        rule = f"r{n}"
        conn.execute(
            "INSERT INTO rules (id, agent_id, position, state, current_version,"
            " latest_version, created_at, updated_at) VALUES (?, 'a', ?, ?, 1, 1,"
            " 't', 't')",
            (rule, n, state),
        )
        conn.execute(
            "INSERT INTO rule_versions (rule_id, version, spec, created_at)"
            " VALUES (?, 1, '{}', 't')",
            (rule,),
        )
        conn.execute(
            "INSERT INTO rule_stats (rule_id, version, matched, last_decline)"
            " VALUES (?, 1, ?, 'why')",
            (rule, n + 1),
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE rules SET state = 'shadow' WHERE id = 'r0'")
    assert migrate(conn)[0] == 1150
    states = dict(conn.execute("SELECT id, state FROM rules").fetchall())
    assert states == {"r0": "draft", "r1": "active", "r2": "off"}
    stats = conn.execute(
        "SELECT rule_id, matched, last_decline FROM rule_stats ORDER BY rule_id"
    ).fetchall()
    assert [tuple(r) for r in stats] == [
        ("r0", 1, "why"),
        ("r1", 2, "why"),
        ("r2", 3, "why"),
    ]
    assert conn.execute("SELECT COUNT(*) FROM rule_versions").fetchone()[0] == 3
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.execute("UPDATE rules SET state = 'shadow' WHERE id = 'r0'")
    # The references still hold after the rebuild.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO rule_versions (rule_id, version, spec, created_at)"
            " VALUES ('missing', 1, '{}', 't')"
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO rule_stats (rule_id, version) VALUES ('r0', 9)")
    columns = {r[1] for r in conn.execute("PRAGMA table_info(rule_backtests)")}
    assert "answered" in columns
    columns = {r[1] for r in conn.execute("PRAGMA table_info(rule_backtest_cases)")}
    assert "seen" in columns
