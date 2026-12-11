"""Shared fixtures."""

from __future__ import annotations

import functools
import os
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from hagent_app.code.fixed import clear_for_tests
from hagent_app.diagnostics import component as diagnostics_component
from hagent_app.diagnostics import loop_watch
from hagent_app.providers import service as providers_service
from hagent_app.storage import database
from hagent_app.storage.migrate import migrate
from helpers.fake_ha import FakeHA
from helpers.providers_env import ProvidersEnv
from helpers.reset_check import check_resets

_connect = sqlite3.connect


def _connect_without_sync(*args: Any, **options: Any) -> sqlite3.Connection:
    """``sqlite3.connect`` for the tests: a commit does not wait for the disk."""
    conn: sqlite3.Connection = _connect(*args, **options)
    conn.execute("PRAGMA synchronous = OFF")
    return conn


@pytest.fixture(autouse=True, scope="session")
def _no_disk_sync() -> Iterator[None]:
    """No test needs its files after a power cut. With real syncs, the
    suite waits for the disk most of the time (TASK-236). An app that a
    test starts as its own process still syncs."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sqlite3, "connect", _connect_without_sync)
        patch.setattr(os, "fsync", lambda _fd: None)
        yield


# A migrated in-memory database, made once per test process: (connection,
# the versions that its migrate call applied).
_TEMPLATE: list[tuple[sqlite3.Connection, list[int]]] = []


def _migrate_from_template(conn: sqlite3.Connection) -> list[int]:
    """``migrate`` for ``Database.open`` in the tests.

    The migrations of a new database take about 40 ms, and the suite opens
    about 2,700 new databases. So a new, empty database gets a copy of a
    migrated template (SQLite backup API). A database with any table runs
    the real migrations. ``test_migrations.py`` and the
    ``test_migration_*.py`` files call ``migrate`` directly.
    """
    if conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] != 0:
        return migrate(conn)
    if not _TEMPLATE:
        template = database.connect(":memory:")
        _TEMPLATE.append((template, migrate(template)))
    template, applied = _TEMPLATE[0]
    template.backup(conn)
    # The copy has every migration, so this applies none.
    assert migrate(conn) == []
    return list(applied)


@pytest.fixture(autouse=True, scope="session")
def _template_database() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(database, "migrate", _migrate_from_template)
        yield


class _NoPriceUpdate:
    """Stands in for genai-prices ``UpdatePrices``: it never fetches."""

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None


@pytest.fixture(autouse=True, scope="session")
def _no_genai_prices_fetch() -> Iterator[None]:
    """The setting ``genai_prices_auto_update`` is on by default, and no
    test may fetch the genai-prices data from GitHub."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(providers_service, "UpdatePrices", _NoPriceUpdate)
        yield


@pytest.fixture(autouse=True, scope="session")
def _no_stall_fallback() -> Iterator[None]:
    """The default stall watch of ``default_components`` arms the
    process-global faulthandler timer. A test that does not stop its app
    leaves that timer for the rest of the worker, so tests turn it off."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            diagnostics_component,
            "LoopWatch",
            functools.partial(loop_watch.LoopWatch, fallback_seconds=None),
        )
        yield


@pytest.fixture(autouse=True)
def fixed_values() -> Iterator[None]:
    """Remove the test values of the fixed capabilities and worker limits
    (``helpers/fixed.py``) after each test."""
    yield
    clear_for_tests()


@pytest.fixture(autouse=True)
def reset_pairing(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[list[str]]:
    """The check of each reset in each ``test_code_*`` module (TASK-207,
    ``helpers/reset_check.py``). Other modules get an empty list."""
    if not request.module.__name__.startswith("test_code_"):
        yield []
        return
    yield from check_resets(monkeypatch)


@pytest.fixture
async def fake_ha() -> AsyncIterator[FakeHA]:
    """A running fake HA WebSocket server."""
    async with FakeHA() as ha:
        yield ha


@pytest.fixture
async def providers_env(
    tmp_path: Path,
) -> AsyncIterator[Callable[..., Awaitable[ProvidersEnv]]]:
    """Start a ``ProvidersComponent`` on a temporary database.

    Call the fixture value with optional ``providers`` options and a clock.
    ``http_client`` replaces the client of the fake provider API.
    """
    envs: list[ProvidersEnv] = []

    async def start(
        clock: Callable[[], datetime] | None = None,
        *,
        http_client: httpx2.AsyncClient | None = None,
        **options: Any,
    ) -> ProvidersEnv:
        env = await ProvidersEnv.start(
            tmp_path / f"env{len(envs)}", clock, options, http_client=http_client
        )
        envs.append(env)
        return env

    yield start
    for env in envs:
        await env.close()
