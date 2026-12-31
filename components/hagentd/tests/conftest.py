"""Shared fixtures."""

from __future__ import annotations

import copy
import dataclasses
import functools
import gc
import os
import socket
import sqlite3
import types
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from hagent_app.diagnostics import component as diagnostics_component
from hagent_app.diagnostics import loop_watch
from hagent_app.machine import lifecycle
from hagent_app.machine.images import Image, Images
from hagent_app.providers import catalogue
from hagent_app.providers import service as providers_service
from hagent_app.storage import database, numbers
from hagent_app.storage.migrate import migrate
from helpers.fake_ha import FakeHA
from helpers.images import TEST_IMAGE
from helpers.providers_env import ProvidersEnv
from pydantic_ai import _function_schema


@pytest.fixture
def closed_port() -> Iterator[int]:
    """Hold a loopback port without listening so connections are refused."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        yield int(sock.getsockname()[1])


@pytest.fixture
def small_numbers(monkeypatch: pytest.MonkeyPatch) -> None:
    """The messages of a room have the numbers 1, 2, 3, …, as on a computer with an
    old clock. ``test_restored_numbers.py`` tests the real ones."""
    monkeypatch.setattr(numbers, "RUN", numbers.Run(lambda: 0.0))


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
    # With the WAL, the copy goes to the disk two times: into the WAL file, and
    # into the database at the checkpoint of the close.
    [mode] = conn.execute("PRAGMA journal_mode").fetchone()
    conn.execute("PRAGMA journal_mode = OFF")
    template.backup(conn)
    conn.execute(f"PRAGMA journal_mode = {mode}")
    return list(applied)


@pytest.fixture(autouse=True, scope="session")
def _template_database() -> Iterator[None]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(database, "migrate", _migrate_from_template)
        yield


@pytest.fixture(autouse=True, scope="session")
def _an_image_for_each_machine() -> Iterator[None]:
    """Most tests make a machine agent with no create route, so it has no image
    record. Such a new machine gets the image of the fake Incus. A test with
    the fixture ``real_images`` runs without this."""
    of_agent = Images.of_agent

    async def find(self: Images, agent_id: str) -> Image:
        if await self.record(agent_id) is None:
            return Image(TEST_IMAGE, 1)
        return await of_agent(self, agent_id)

    async def one(_agent_id: str) -> Image:
        return Image(TEST_IMAGE, 1)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Images, "of_agent", find)
        patch.setattr(lifecycle, "_no_image", one)
        _REAL.append(of_agent)
        yield


_REAL: list[Any] = []


@pytest.fixture
def real_images(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Images, "of_agent", _REAL[0])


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
