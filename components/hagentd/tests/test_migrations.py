import sqlite3
from pathlib import Path

import pytest
from hagent_app import __main__ as entry
from hagent_app.storage import Database, MigrationError, connect, database, migrate
from hagent_app.storage.migrate import NewerDatabaseError, default_source, discover
from helpers.migrations import DROP_PIPELINE, before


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


# The four-digit versions from before the timestamp rule (TASK-96). A new
# migration uses a 14-digit UTC timestamp. Do not add to this set.
_LEGACY_VERSIONS = frozenset(
    {
        1, 100, 101, 102, 200, 300, 301, 302, 400, 401, 402, 403, 404, 500,
        600, 601, 700, 750, 800, 900, 901, 1000, 1002, 1120, 1130, 1131,
        1140, 1150, 1160, 1170, 1300, 1310, 1320, 1330, 1340, 1350, 1360,
        1370, 1380, 1390, 1400, 1410, 1420, 1430, 1440, 1450, 1460, 1470,
        1480, 1490, 1495, 1500, 1510, 1520,
    }
)  # fmt: skip


def test_package_migration_names_are_valid() -> None:
    migrations = discover(default_source())
    assert migrations[0].version == 1
    new_legacy = {m.version for m in migrations if m.version < 10000}
    new_legacy -= _LEGACY_VERSIONS
    assert not new_legacy, (
        f"new migrations need a timestamp version "
        f"(date -u +%Y%m%d%H%M%S), not {sorted(new_legacy)}"
    )
    # Each other version is a 14-digit UTC timestamp (discover checks it).
    assert all(
        m.version in _LEGACY_VERSIONS or len(str(m.version)) == 14 for m in migrations
    )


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


def test_timestamp_versions_run_after_legacy_versions(tmp_path: Path) -> None:
    src = tmp_path / "m"
    src.mkdir()
    _write(src, "0001_core.sql", "CREATE TABLE core (id INTEGER PRIMARY KEY);")
    _write(src, "20261201203000_new.sql", "CREATE TABLE new (id INTEGER);")
    conn = connect(":memory:")
    assert migrate(conn, src) == [1, 20261201203000]
    # A legacy version and an older timestamp merge late. Both still apply.
    _write(src, "0100_late.sql", "CREATE TABLE late (id INTEGER);")
    _write(src, "20261130090000_older.sql", "CREATE TABLE older (id INTEGER);")
    assert migrate(conn, src) == [100, 20261130090000]
    assert _versions(conn) == [1, 100, 20261130090000, 20261201203000]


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
        (
            ["20261201203000_a.sql", "20261201203000_b.sql"],
            "two migrations",
        ),
        (["1_short.sql"], "bad migration file name"),
        (["12345_five.sql"], "bad migration file name"),
        (["202612012030_minutes.sql"], "bad migration file name"),
        (["20261301203000_month13.sql"], "bad migration timestamp"),
        (["20261201250000_hour25.sql"], "bad migration timestamp"),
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


async def test_the_template_database_holds_each_migration() -> None:
    """The tests open a copy of a migrated template (``conftest.py``). The
    real runner finds nothing to apply in it."""
    assert vars(database)["migrate"] is not migrate
    db = await Database.open(":memory:")
    try:
        assert db.applied_migrations == _package_versions()
        assert await db.run(_versions) == _package_versions()
        assert await db.run(migrate) == []
    finally:
        await db.close()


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
    # Later migrations run too, up to the drop of the pipeline tables.
    assert migrate(conn, before(tmp_path, DROP_PIPELINE))[0] == 1131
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
    assert migrate(conn, before(tmp_path, DROP_PIPELINE))[0] == 1150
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


def _newer(path: Path) -> None:
    """The database after a newer version of the app ran on it."""
    conn = connect(path)
    migrate(conn)
    conn.execute(
        "INSERT INTO schema_migrations (version, name, applied_at)"
        " VALUES (20990101000000, 'from_the_future', '2099-01-01')"
    )
    conn.close()


async def test_a_database_of_a_newer_version_does_not_open(tmp_path: Path) -> None:
    """TASK-292.19: the error names the migration and the way back, and the
    database stays as it was."""
    path = tmp_path / "db.sqlite"
    _newer(path)
    conn = connect(path)
    # A migration that did not run yet does not run before the refusal.
    conn.execute("DELETE FROM schema_migrations WHERE version = 1520")
    before = list(conn.iterdump())
    conn.close()
    with pytest.raises(NewerDatabaseError) as err:
        await Database.open(path)
    text = str(err.value)
    assert "20990101000000_from_the_future" in text
    assert "newer version" in text
    assert "copy of the data folder" in text
    conn = connect(path)
    assert list(conn.iterdump()) == before
    conn.close()


def test_a_lower_version_of_a_parallel_branch_still_applies(tmp_path: Path) -> None:
    source = tmp_path / "migrations"
    source.mkdir()
    _write(source, "0001_a.sql", "CREATE TABLE a (x INTEGER) STRICT;")
    _write(source, "20260201000000_c.sql", "CREATE TABLE c (x INTEGER) STRICT;")
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, source)
    _write(source, "20260101000000_b.sql", "CREATE TABLE b (x INTEGER) STRICT;")
    assert migrate(conn, source) == [20260101000000]
    assert {"a", "b", "c"} <= _tables(conn)


def test_the_app_ends_with_the_error_of_a_newer_database(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The log has one line for a person, and no traceback."""
    path = tmp_path / "db.sqlite"
    _newer(path)

    async def run() -> None:
        await Database.open(path)

    monkeypatch.setattr(entry, "_main", run)
    monkeypatch.setattr(entry, "set_umask", lambda: None)
    assert entry.main() == 3
    (record,) = [r for r in caplog.records if r.levelname == "ERROR"]
    assert "20990101000000_from_the_future" in record.getMessage()
    assert record.exc_info is None
