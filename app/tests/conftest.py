"""Shared fixtures."""

from __future__ import annotations

import copy
import dataclasses
import functools
import gc
import os
import sqlite3
import types
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from hagent_app.builtin import component as builtin_component
from hagent_app.builtin.reference import reference_documents
from hagent_app.code.fixed import clear_for_tests
from hagent_app.diagnostics import component as diagnostics_component
from hagent_app.diagnostics import loop_watch
from hagent_app.providers import catalogue
from hagent_app.providers import service as providers_service
from hagent_app.storage import database
from hagent_app.storage.migrate import migrate
from helpers.fake_ha import FakeHA
from helpers.providers_env import ProvidersEnv
from helpers.reset_check import check_resets
from pydantic_ai import _function_schema

# The imports of the suite make about a million objects that live to the end.
# A search for garbage in them finds nothing, and the suite does many
# searches (TASK-236). So no search runs during the imports, and then
# ``pytest_collection_finish`` takes these objects out of each later search.
# The objects that a test makes stay in the search, but a search starts after
# 20,000 new objects and not after 2,000: the searches took 7 % of the CPU
# time of the suite. A test that needs a search calls ``gc.collect``.
gc.disable()


def pytest_collection_finish() -> None:
    gc.collect()
    gc.freeze()
    gc.set_threshold(20_000)
    gc.enable()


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
    return list(applied)


@pytest.fixture(autouse=True, scope="session")
def _template_database() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(database, "migrate", _migrate_from_template)
        yield


@pytest.fixture(autouse=True, scope="session")
def _one_catalogue_build() -> Iterator[None]:
    """Each providers component builds the model catalogue of genai-prices
    for itself, in about 20 ms, and about 1,000 tests start one (TASK-236).
    A catalogue with no OpenRouter facts depends only on the snapshot, so
    the tests build it once for each snapshot. The entries are frozen."""
    build = catalogue.ModelCatalogue._build
    last: list[tuple[object, dict[Any, Any]]] = []

    def build_once(self: catalogue.ModelCatalogue) -> dict[Any, Any]:
        if self._facts:
            return build(self)
        snapshot = vars(catalogue)["get_snapshot"]()
        if not last or last[0][0] is not snapshot:
            last[:] = [(snapshot, build(self))]
        return dict(last[0][1])

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(catalogue.ModelCatalogue, "_build", build_once)
        yield


# These tests check the reference text, so their app writes all of it.
_FULL_REFERENCE = {"test_builtin"}


@functools.cache
def _short_reference() -> dict[str, str]:
    """Each reference document of the app, cut to its first lines."""
    return {path: text[:400] for path, text in reference_documents().items()}


@pytest.fixture(autouse=True, scope="module")
def _small_reference_store(request: pytest.FixtureRequest) -> Iterator[None]:
    """Each start of the app component ``builtin`` in a new database indexes
    about 400 kB of reference text two times, in about 180 ms, and about 190
    tests start it (TASK-236). Only ``test_builtin.py`` looks at the text. The
    other tests get the same documents, but short. An app that a test starts
    as its own process still writes the full text."""
    if request.module.__name__ in _FULL_REFERENCE:
        yield
        return
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            builtin_component, "reference_documents", lambda _dir: _short_reference()
        )
        yield


@pytest.fixture(autouse=True, scope="session")
def _one_schema_for_each_method() -> Iterator[None]:
    """pydantic-ai makes the schema of each tool method again for each new
    agent, and each turn of a code agent makes a new agent (TASK-236). The
    schema depends on the method, not on its object. So the tests make it
    once, and each caller gets its own copy of the JSON schemas."""
    make = _function_schema.function_schema
    made: dict[Any, _function_schema.FunctionSchema] = {}

    def make_once(
        function: Callable[..., Any], schema_generator: Any, **options: Any
    ) -> _function_schema.FunctionSchema:
        if not isinstance(function, types.MethodType):
            return make(function, schema_generator, **options)
        key = (function.__func__, schema_generator, *sorted(options.items()))
        if key not in made:
            made[key] = make(function, schema_generator, **options)
        found = made[key]
        return dataclasses.replace(
            found,
            function=function,
            json_schema=copy.deepcopy(found.json_schema),
            return_schema=copy.deepcopy(found.return_schema),
        )

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_function_schema, "function_schema", make_once)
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
