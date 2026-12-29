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
from hagent_app.tools.executor import SURFACE_TOOLS, ToolExecutor
from hagent_app.tools.radio_tools import (
    MAX_MINUTE_ROWS,
    MAX_RAW_MINUTES,
    MAX_RAW_ROWS,
    PAIRS_OVER_LIMIT,
    RADIO_TOOLS,
    RESULT_CHARS,
    auto_bucket,
    fit,
    page,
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


class MinuteStore(FakeStore):
    """A store that makes the minute rows of ``scanners`` scanners that hear
    one device, for each bucket of the range, as the reader does."""

    def __init__(self, scanners: int) -> None:
        super().__init__()
        self.sources = [f"scanner-{i:02d}-living-room-east" for i in range(scanners)]

    async def device(self, address: str) -> dict[str, Any] | None:
        self._check("device", {"address": address})
        return {
            "address": address,
            "scanners": [{"source": s, "rssi": -60} for s in self.sources],
        }

    async def history(self, **kwargs: Any) -> dict[str, Any]:
        self._check("history", kwargs)
        bucket = kwargs["bucket_minutes"] * 60
        first = int(kwargs["since"] // bucket) * bucket
        rows = [
            {
                "time": t,
                "scanner": source,
                "address": kwargs["device"],
                "rssi_mean": -71.23333333333333,
                "rssi_min": -90,
                "rssi_max": -55,
                "count": 1234,
            }
            for t in range(first, int(kwargs["until"]), bucket)
            for source in self.sources
        ]
        limit = kwargs["limit"]
        return {"rows": rows[:limit], "truncated": len(rows) > limit, "gaps": []}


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


async def test_the_radio_group_is_off_by_default() -> None:
    data = definition()
    assert AgentDefinition.from_json(json.dumps(data)).tools.radio is False


def test_the_surface_has_each_radio_tool() -> None:
    names = {t.name for t in SURFACE_TOOLS if t.group == "radio"}
    assert names == {t.name for t in RADIO_TOOLS}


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


async def test_history_needs_a_device_or_a_scanner(tmp_path: Path) -> None:
    store = RaisingStore()
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        result = await env.call(
            agent, "radio.get_history", {"since": "2026-12-18T10:00:00+00:00"}
        )
        assert result.error_code == "invalid_arguments"
        assert store.calls == []


async def test_a_minute_read_gets_a_bucket_from_its_range(tmp_path: Path) -> None:
    store = FakeStore()
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        result = await env.call(
            agent,
            "radio.get_history",
            {
                "device": ADDRESS,
                "since": "2026-12-08T00:00:00+00:00",
                "until": "2026-12-18T00:00:00+00:00",
            },
        )
        assert result.ok, result.error
        # One scanner hears the device: 10 days in at most 500 rows.
        assert result.data["bucket_minutes"] == 30
        assert [name for name, _ in store.calls] == ["device", "history"]
        kwargs = store.calls[1][1]
        assert kwargs["bucket_minutes"] == 30
        assert kwargs["limit"] == MAX_MINUTE_ROWS
        assert kwargs["until"] - kwargs["since"] == 10 * 86400


def test_auto_bucket() -> None:
    assert auto_bucket(3600, 1, 500) == 1
    assert auto_bucket(6 * 3600, 1, 500) == 1
    # Three pairs over 6 hours: 3 x 361 rows do not fit in 500.
    assert auto_bucket(6 * 3600, 3, 500) == 5
    assert auto_bucket(24 * 3600, 1, 500) == 5
    assert auto_bucket(10 * 86400, 8, 500) == 360
    assert auto_bucket(400 * 86400, 1, 500) == 1440
    # M-1: more pairs than the limit: the smallest bucket that covers the
    # range in one or two buckets, not one day.
    assert auto_bucket(3600, 501, 500) == 60
    assert auto_bucket(90 * 60, 501, 500) == 180
    assert auto_bucket(30 * 60, 501, 500) == 30
    assert auto_bucket(10 * 86400, 501, 500) == 1440


async def test_three_pairs_over_six_hours_with_the_defaults(tmp_path: Path) -> None:
    """I-2: a device that three scanners hear gets its whole range with the
    default arguments, inside the result budget."""
    store = MinuteStore(scanners=3)
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        until = time.time()
        result = await env.call(
            agent,
            "radio.get_history",
            {"device": ADDRESS, "since": until - 6 * 3600, "until": until},
        )
        assert result.ok, result.error
        data = result.data
        assert "truncated" not in data
        assert data["bucket_minutes"] == 5
        rows = data["rows"]
        assert {r["scanner"] for r in rows} == set(store.sources)
        assert rows[0]["time"] <= until - 6 * 3600
        assert rows[-1]["time"] > until - 5 * 60 - 1
        assert len(json.dumps(data, separators=(",", ":"))) <= RESULT_CHARS
        # rssi_mean to one decimal place.
        assert rows[0]["rssi_mean"] == -71.2


async def test_the_row_limits_fit_the_result_budget(tmp_path: Path) -> None:
    """A full minute read (one scanner, the minute bucket) stays inside the
    budget: the row limit is the real limit."""
    store = MinuteStore(scanners=1)
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        until = time.time()
        result = await env.call(
            agent,
            "radio.get_history",
            {"device": ADDRESS, "since": until - 86400, "bucket_minutes": 1},
        )
        assert result.ok, result.error
        assert len(result.data["rows"]) < MAX_MINUTE_ROWS
        assert result.data["truncated"] is True
        size = len(json.dumps(result.data, separators=(",", ":")))
        assert size <= RESULT_CHARS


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


async def test_until_after_now_counts_as_now(tmp_path: Path) -> None:
    store = FakeStore()
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        before = time.time()
        result = await env.call(
            agent,
            "radio.get_history",
            {
                "device": ADDRESS,
                "scanner": SCANNER,
                "since": before - 3600,
                "until": before + 10 * 86400,
            },
        )
        assert result.ok, result.error
        [(_, kwargs)] = store.calls
        assert kwargs["until"] <= time.time()
        assert result.data["bucket_minutes"] == 1


async def test_a_store_value_error_is_invalid_arguments(tmp_path: Path) -> None:
    store = FakeStore(history_error=ValueError("a raw history covers at most 60"))
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        result = await env.call(
            agent,
            "radio.get_history",
            {"device": ADDRESS, "scanner": SCANNER, "since": time.time() - 600},
        )
        assert result.error_code == "invalid_arguments"


async def test_an_address_is_upper_case(tmp_path: Path) -> None:
    store = FakeStore()
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        result = await env.call(agent, "radio.get_device", {"address": ADDRESS.lower()})
        assert result.ok
        assert store.calls == [("device", {"address": ADDRESS})]


async def test_a_scanner_is_upper_case(tmp_path: Path) -> None:
    store = FakeStore()
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        result = await env.call(
            agent, "radio.list_devices", {"scanner": SCANNER.lower()}
        )
        assert result.ok
        assert store.calls[0][1]["scanner"] == SCANNER


async def test_a_scanner_read_counts_its_pairs(tmp_path: Path) -> None:
    """M-2: a scanner read without bucket_minutes counts the devices of the
    scanner inside since and until, with a cap one over the limit; it does
    not read a device list."""
    store = FakeStore(pairs=7)
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        # Whole seconds: the tool parses the times to microseconds.
        until = float(int(time.time()) - 60)
        result = await env.call(
            agent,
            "radio.get_history",
            {"scanner": SCANNER, "since": until - 6 * 3600, "until": until},
        )
        assert result.ok, result.error
        assert [name for name, _ in store.calls] == ["pair_count", "history"]
        assert store.calls[0][1] == {
            "scanner": SCANNER,
            "since": until - 6 * 3600,
            "until": until,
            "cap": MAX_MINUTE_ROWS + 1,
        }
        # 7 pairs x 25 buckets of 15 minutes fit in 500 rows.
        assert result.data["bucket_minutes"] == 15


async def test_more_pairs_than_the_limit_says_so(tmp_path: Path) -> None:
    """M-1: a scanner that heard more devices than the limit in one hour
    gets a one-hour bucket, not one day. The rows of one bucket cannot be
    paged, so the result has a message and no next_since."""
    until = time.time() - 60
    bucket = int((until - 1800) // 3600) * 3600
    rows = [
        {"time": bucket, "scanner": SCANNER, "address": f"02:00:00:00:{i:05X}"}
        for i in range(MAX_MINUTE_ROWS + 1)
    ]
    store = FakeStore(history_rows=rows, pairs=10_000)
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        result = await env.call(
            agent,
            "radio.get_history",
            {"scanner": SCANNER, "since": until - 1800, "until": until},
        )
        assert result.ok, result.error
        data = result.data
        assert data["bucket_minutes"] == 30
        assert data["truncated"] is True
        assert "next_since" not in data
        assert data["message"] == PAIRS_OVER_LIMIT
        assert len(data["rows"]) == MAX_MINUTE_ROWS


def test_page_drops_the_last_time() -> None:
    rows = [{"time": t} for t in (0, 0, 300, 300, 600)]
    assert page(rows) == (rows[:4], 600.0)
    same = [{"time": 300}, {"time": 300}]
    assert page(same) == (same, None)
    assert page([]) == ([], None)


async def test_a_long_device_list_is_cut_and_says_so(tmp_path: Path) -> None:
    rows = [{"address": f"AA:BB:CC:00:01:{i:02X}"} for i in range(6)]
    store = FakeStore(devices_rows=rows)
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        result = await env.call(agent, "radio.list_devices", {"limit": 5})
        assert result.ok
        assert len(result.data["devices"]) == 5
        assert result.data["truncated"] is True
        # One more row than asked tells that the list goes on.
        assert store.calls[0][1]["limit"] == 6


async def test_a_large_history_is_cut_under_the_result_limit(tmp_path: Path) -> None:
    # Raw rows with a long scanner source: 800 rows do not fit. Two rows
    # share each time.
    since = time.time() - 3000
    rows = [
        {"time": since + i // 2, "scanner": "s" * 150, "address": ADDRESS, "rssi": -60}
        for i in range(MAX_RAW_ROWS)
    ]
    store = FakeStore(history_rows=rows)
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        result = await env.call(
            agent,
            "radio.get_history",
            {"scanner": SCANNER, "since": since, "resolution": "raw"},
        )
        assert result.ok, result.error
        data = result.data
        assert data["truncated"] is True
        assert 0 < len(data["rows"]) < MAX_RAW_ROWS
        assert len(json.dumps(data, separators=(",", ":"))) <= RESULT_CHARS
        # M-5: the cut keeps the first rows and drops each row of the last
        # time; next_since starts the next read at that time.
        assert data["rows"][0] == rows[0]
        assert data["rows"][-1]["time"] < data["next_since"]
        assert len([r for r in rows if r["time"] < data["next_since"]]) == len(
            data["rows"]
        )


def test_fit_keeps_a_small_result() -> None:
    assert fit({"rows": [1, 2]}) == {"rows": [1, 2]}


def test_fit_keeps_found_and_address() -> None:
    data = {"found": True, "address": ADDRESS, "payload": {"name": "x" * 500}}
    cut = fit(data, budget=200)
    assert cut["found"] is True
    assert cut["address"] == ADDRESS
    assert cut["truncated"] is True


async def test_present_lists_the_present_devices(tmp_path: Path) -> None:
    store = FakeStore()
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        result = await env.call(agent, "radio.list_present", {})
        assert result.ok
        assert result.data["devices"][0]["address"] == ADDRESS
        assert result.data["identities"] == []


async def test_a_closed_store_is_unavailable(tmp_path: Path) -> None:
    store = FakeStore(closed=True)
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        result = await env.call(agent, "radio.list_scanners", {})
        assert result.error_code == "unavailable"


async def test_an_unknown_device_is_not_found(tmp_path: Path) -> None:
    async with radio_env(tmp_path, FakeStore()) as env:
        agent = await env.agent(radio=True)
        result = await env.call(
            agent, "radio.get_device", {"address": "AA:BB:CC:00:00:99"}
        )
        assert result.ok
        assert result.data == {"found": False, "address": "AA:BB:CC:00:00:99"}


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


async def test_a_missing_agent_is_not_found(tmp_path: Path) -> None:
    """M-2: ``not_found`` on a radio route means that the agent of the
    socket does not exist."""
    store = RaisingStore()
    async with radio_env(tmp_path, store) as env:
        agent = await env.agent(radio=True)
        await env.agents.delete(agent.id)
        async with channel(env, agent) as client:
            response = await client.get(f"/radio/devices/{ADDRESS}")
            assert response.status == 404
            assert (await response.json())["error"]["code"] == "not_found"
        assert store.calls == []
