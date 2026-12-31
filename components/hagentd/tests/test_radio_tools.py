"""The radio tools and the channel routes of the radio store (TASK-254.3).

The scope tests prove that a call without the ``radio`` tool group never
reaches the store: the store double raises on each method and records each
call. The addresses, identities, scanners and areas are made up.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.agents.service import AgentService
from hagent_app.http.events import ChangeEvents
from hagent_app.machine.channel import AGENT, channel_error
from hagent_app.machine.radio_routes import RadioChannel, RadioRoutes
from hagent_app.storage import Database
from hagent_app.tools import ToolContext, ToolResult
from hagent_app.tools.audit import MACHINE_ORIGIN, AuditLog
from hagent_app.tools.base import ToolEnv
from hagent_app.tools.basis import Definitions, Grounds
from hagent_app.tools.executor import ToolExecutor
from hagent_app.tools.radio_tools import (
    MAX_MINUTE_ROWS,
    MAX_RAW_MINUTES,
    MAX_RAW_ROWS,
    RADIO_TOOLS,
)
from helpers.agents import definition

ADDRESS = "AA:BB:CC:00:00:01"
# The store keeps each scanner source in upper case (M-5).
SCANNER = "AA:BB:CC:00:00:0F"

# One valid call of each tool.
CALLS: list[tuple[str, dict[str, Any]]] = [
    ("radio.list_scanners", {}),
    ("radio.list_devices", {"area": "kitchen", "limit": 5}),
    ("radio.get_device", {"address": ADDRESS}),
    (
        "radio.get_history",
        {"device": ADDRESS, "since": "2026-12-18T10:00:00+00:00"},
    ),
    ("radio.list_present", {}),
]


class RaisingStore:
    """A store that must never be reached: each method records and raises."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        async def method(*_args: Any, **_kwargs: Any) -> Any:
            self.calls.append(name)
            msg = f"the store was reached: {name}"
            raise AssertionError(msg)

        return method


@dataclass
class FakeStore:
    """A store with fixed answers. ``calls`` records each read."""

    devices_rows: list[dict[str, Any]] = field(default_factory=list)
    history_rows: list[dict[str, Any]] = field(default_factory=list)
    history_error: Exception | None = None
    # The devices that the scanner heard, for ``pair_count``.
    pairs: int = 1
    closed: bool = False
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    def _check(self, name: str, kwargs: dict[str, Any]) -> None:
        self.calls.append((name, kwargs))
        if self.closed:
            msg = "the radio store is not open"
            raise RuntimeError(msg)

    async def scanners(self) -> list[dict[str, Any]]:
        self._check("scanners", {})
        return [{"source": SCANNER, "area_id": "kitchen"}]

    async def devices(self, **filters: Any) -> list[dict[str, Any]]:
        self._check("devices", filters)
        return self.devices_rows[: filters["limit"]]

    async def device(self, address: str) -> dict[str, Any] | None:
        self._check("device", {"address": address})
        if address != ADDRESS:
            return None
        return {"address": ADDRESS, "scanners": [{"source": SCANNER, "rssi": -60}]}

    async def history(self, **kwargs: Any) -> dict[str, Any]:
        self._check("history", kwargs)
        if self.history_error is not None:
            raise self.history_error
        limit = kwargs["limit"]
        rows = self.history_rows
        return {"rows": rows[:limit], "truncated": len(rows) > limit, "gaps": []}

    async def pair_count(self, **kwargs: Any) -> int:
        self._check("pair_count", kwargs)
        return min(self.pairs, int(kwargs["cap"]))

    async def present(self) -> dict[str, list[dict[str, Any]]]:
        self._check("present", {})
        return {
            "devices": [{"address": ADDRESS, "identity": None, "last_seen": 1.0}],
            "identities": [],
        }


@dataclass
class Env:
    db: Database
    agents: AgentService
    executor: ToolExecutor
    store: Any

    async def agent(self, *, radio: bool) -> Agent:
        data = definition(tools__radio=radio)
        return await self.agents.create(AgentDefinition.from_json(json.dumps(data)))

    async def call(self, agent: Agent, tool: str, args: dict[str, Any]) -> ToolResult:
        ctx = ToolContext(agent, origin=MACHINE_ORIGIN)
        return await self.executor.execute(ctx, tool, args)


@asynccontextmanager
async def radio_env(tmp_path: Path, store: Any) -> AsyncIterator[Env]:
    db = await Database.open(tmp_path / "hagent.db")
    try:
        # The radio tools use no HA service of the env.
        ha = cast("Any", SimpleNamespace(link=0))
        agents = AgentService(db, events := ChangeEvents())
        env = ToolEnv(
            ha=ha,
            states=cast("Any", None),
            registry=cast("Any", None),
            grounds=Grounds(Definitions(agents.reader, events), ha, lambda: None),
            radio=store,
        )
        executor = ToolExecutor(env, AuditLog(db), tools=RADIO_TOOLS)
        yield Env(db, agents, executor, store)
    finally:
        await db.close()


# ------------------------------------------------------------ scope


@pytest.mark.parametrize(("tool", "args"), CALLS)
async def test_a_call_without_the_radio_scope_never_reaches_the_store(
    tmp_path: Path, tool: str, args: dict[str, Any]
) -> None:
    store = RaisingStore()
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=False)
        result = await env.call(agent, tool, args)
        assert not result.ok
        assert result.error_code == "tool_off"
        assert store.calls == []


@pytest.mark.parametrize(("tool", "args"), CALLS)
async def test_a_call_with_the_radio_scope_reads_the_store(
    tmp_path: Path, tool: str, args: dict[str, Any]
) -> None:
    store = FakeStore()
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        result = await env.call(agent, tool, args)
        assert result.ok, result.error
        assert store.calls


# ------------------------------------------------------------ limits


async def test_a_long_raw_read_is_refused_before_the_store(tmp_path: Path) -> None:
    store = RaisingStore()
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        result = await env.call(
            agent,
            "radio.get_history",
            {
                "scanner": SCANNER,
                "resolution": "raw",
                "since": "2026-12-18T10:00:00+00:00",
                "until": "2026-12-18T11:00:01+00:00",
            },
        )
        assert result.error_code == "invalid_arguments"
        assert f"{MAX_RAW_MINUTES} minutes" in str(result.error)
        assert store.calls == []


@pytest.mark.parametrize(
    "args",
    [
        {"resolution": "minute", "limit": MAX_MINUTE_ROWS + 1},
        {"resolution": "raw", "limit": MAX_RAW_ROWS + 1},
    ],
)
async def test_a_limit_over_the_cap_is_refused(
    tmp_path: Path, args: dict[str, Any]
) -> None:
    store = RaisingStore()
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        result = await env.call(
            agent,
            "radio.get_history",
            {"device": ADDRESS, "since": time.time() - 600, **args},
        )
        assert result.error_code == "invalid_arguments"
        assert store.calls == []


# ----------------------------------------------------------- channel


@asynccontextmanager
async def channel(env: Env, agent: Agent) -> AsyncIterator[TestClient[Any, Any]]:
    app = web.Application()
    app[AGENT] = agent.id
    radio = RadioChannel(env.agents.reader, lambda: env.executor)
    RadioRoutes(radio, channel_error, lambda r: r.app[AGENT]).add(app)
    async with TestClient(TestServer(app)) as client:
        yield client


async def test_a_route_without_the_radio_scope_never_reaches_the_store(
    tmp_path: Path,
) -> None:
    store = RaisingStore()
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=False)
        async with channel(env, agent) as client:
            for path in (
                "/radio/scanners",
                "/radio/devices?area=kitchen",
                f"/radio/devices/{ADDRESS}",
                f"/radio/history?device={ADDRESS}&since=2026-12-18T10:00:00Z",
                "/radio/present",
            ):
                response = await client.get(path)
                assert response.status == 403, path
                body = await response.json()
                assert body["error"]["code"] == "scope_denied"
        assert store.calls == []
        # Each refusal has an audit row with the origin machine.
        rows = await env.db.run(
            lambda c: c.execute("SELECT tool, machine FROM tool_audit").fetchall()
        )
        assert len(rows) == 5
        assert {r[1] for r in rows} == {1}


async def test_the_routes_read_the_store(tmp_path: Path) -> None:
    store = FakeStore()
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        async with channel(env, agent) as client:
            response = await client.get("/radio/scanners")
            assert response.status == 200
            assert (await response.json())["scanners"][0]["source"] == SCANNER
            response = await client.get(
                "/radio/devices?resolved=true&manufacturer=76&limit=3"
            )
            assert response.status == 200
            assert store.calls[-1][1]["resolved"] is True
            assert store.calls[-1][1]["manufacturer"] == 76
            response = await client.get(f"/radio/devices/{ADDRESS}")
            assert (await response.json())["address"] == ADDRESS
            # M-2: an unknown address is no error; it has the tool shape.
            response = await client.get("/radio/devices/AA:BB:CC:00:00:99")
            assert response.status == 200
            assert await response.json() == {
                "found": False,
                "address": "AA:BB:CC:00:00:99",
            }
            response = await client.get(
                f"/radio/history?device={ADDRESS}&since=1766052000&until=1766053800"
                "&resolution=raw"
            )
            assert response.status == 200, await response.text()
            response = await client.get("/radio/present")
            assert response.status == 200
            assert (await response.json())["devices"][0]["address"] == ADDRESS
            response = await client.get("/radio/devices?colour=red")
            assert response.status == 400
            # M-4: no code prefix outside scope_denied.
            message = (await response.json())["error"]["message"]
            assert not message.startswith("invalid_arguments")
            # M-8: a repeated key is a bad request.
            calls = len(store.calls)
            response = await client.get("/radio/devices?area=a&area=b")
            assert response.status == 400
            assert "area" in (await response.json())["error"]["message"]
            assert len(store.calls) == calls
