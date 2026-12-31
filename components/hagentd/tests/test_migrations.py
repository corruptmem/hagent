import sqlite3
from pathlib import Path

import pytest
from hagent_app import __main__ as entry
from hagent_app.storage import Database, MigrationError, connect, database, migrate
from hagent_app.storage.migrate import NewerDatabaseError, default_source, discover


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
