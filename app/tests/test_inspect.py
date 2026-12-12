"""Tests of the inspect routes (task-19, design section 7.2)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.http.events import ChangeEvent, ChangeEvents
from hagent_app.inspection import InspectComponent
from hagent_app.inspection.queries import (
    SummaryRange,
    invocation_summary,
    summary_statements,
)
from hagent_app.link.secret import load_or_create_secret
from hagent_app.pipeline.turns.models import TurnResult
from hagent_app.providers import CallSpec, ConfigKeySource, Meter, PriceTable
from hagent_app.providers import ProvidersConfig as PConfig
from hagent_app.providers.cache import CacheUse
from hagent_app.providers.meter import current_invocation, current_purpose, local_now
from hagent_app.providers.prices import TokenUsage
from hagent_app.router import InvocationRequest
from hagent_app.router.models import InvocationResult
from hagent_app.tools import ToolContext, ToolsComponent
from hagent_app.tools.audit import AuditCall
from helpers.router import make_router, with_pipeline_tools
from helpers.tools import Harness, harness
from helpers.views import TRACE_VIEWS
from helpers.wait import wait_until

PUSD = 10**12
ACTION_ID = "HAGENT_ACCEPT_" + "c" * 32
API_KEY = "sk-test-" + "k" * 40
HALL_ON = {
    "domain": "light",
    "service": "turn_on",
    "target": {"entity_id": "light.hall"},
}


@dataclass
class Env:
    h: Harness
    tools: ToolsComponent
    inspect: InspectComponent
    events: list[ChangeEvent]
    data_dir: Path
    link_secret: str

    async def sql(self, statement: str, *args: Any) -> None:
        def run(conn: sqlite3.Connection) -> None:
            conn.execute(statement, args)

        await self.h.db.run(run)

    async def invocation(  # noqa: PLR0913
        self,
        agent: Agent,
        inv_id: str,
        *,
        path: str | None = "agent_turn",
        status: str = "ok",
        source: str = "invoke",
        request: Any = None,
        result: Any = "done",
        created_at: str | None = None,
        dry_run: bool = False,
        turn_id: str | None = None,
    ) -> None:
        at = created_at or datetime.now(UTC).isoformat()
        await self.sql(
            "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
            " dry_run, request, created_at, started_at, finished_at, status, path,"
            " result, agent_version, turn_id, cost_pusd)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            inv_id,
            agent.id,
            agent.id,
            source,
            source,
            int(dry_run),
            json.dumps(request or {"data": {}}),
            at,
            at,
            at,
            status,
            path,
            json.dumps(result),
            agent.version,
            turn_id,
            0,
        )

    async def provider_call(  # noqa: PLR0913
        self,
        agent_id: str | None,
        invocation_id: str | None,
        *,
        call_type: str = "chat",
        usd: float = 0.01,
        day: str | None = None,
        cache_read: int = 0,
    ) -> None:
        now = datetime.now(UTC).isoformat()
        await self.sql(
            "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
            " agent_id, provider, call_type, model, status, input_tokens,"
            " cache_read_tokens, output_tokens, cost_pusd, cost_source,"
            " invocation_id) VALUES (?, ?, ?, ?, 'openai', ?, 'm', 'ok', 100, ?,"
            " 10, ?, 'price_table', ?)",
            now,
            now,
            day or local_now().date().isoformat(),
            agent_id,
            call_type,
            cache_read,
            int(usd * PUSD),
            invocation_id,
        )


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with harness(tmp_path) as h:
        config = Config(ha_url=h.ha.url, ha_token=h.ha.token, data_dir=tmp_path)
        ctx = AppContext(config, h.db, h.client, h.states, "test-installation")
        events = ChangeEvents()
        seen: list[ChangeEvent] = []
        events.subscribe(seen.append)
        tools = with_pipeline_tools(ToolsComponent())
        link_secret = load_or_create_secret(tmp_path)
        inspect = InspectComponent(
            events,
            tools=tools,
            secrets=lambda: [API_KEY, link_secret, "short"],
            time_zone=lambda: UTC,
            views=TRACE_VIEWS,
        )
        await tools.start(ctx)
        await inspect.start(ctx)
        await wait_until(
            lambda: tools.registry is not None and not tools.registry.stale
        )
        try:
            yield Env(h, tools, inspect, seen, tmp_path, link_secret)
        finally:
            await inspect.stop()
            await tools.stop()


@pytest.fixture
async def api(env: Env) -> AsyncIterator[TestClient[Any, Any]]:
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(env.inspect.routes())
    async with TestClient(TestServer(http.make_app())) as client:
        yield client


async def _get(api: TestClient[Any, Any], path: str) -> tuple[int, Any]:
    resp = await api.get(path)
    return resp.status, await resp.json()


def _hex(char: str) -> str:
    return char * 32


# ---------------------------------------------------------------- invocations


async def test_the_invocation_list_filters(env: Env, api: TestClient[Any, Any]) -> None:
    one = await env.h.agent(name="One")
    two = await env.h.agent(name="Two")
    old = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    await env.invocation(one, _hex("1"), created_at=old)
    await env.invocation(one, _hex("2"), path="rule", source="schedule")
    await env.invocation(two, _hex("3"), path="fallback", status="fallback")
    await env.invocation(two, _hex("4"), dry_run=True)

    status, body = await _get(api, "/api/inspect/invocations")
    assert status == 200
    assert [i["id"] for i in body["invocations"]] == [_hex("3"), _hex("2"), _hex("1")]
    first = body["invocations"][0]
    assert (first["agent_id"], first["path"], first["status"]) == (
        two.id,
        "fallback",
        "fallback",
    )
    assert "request" not in first

    async def ids(query: str) -> list[str]:
        status, body = await _get(api, f"/api/inspect/invocations?{query}")
        assert status == 200, body
        return [i["id"] for i in body["invocations"]]

    assert await ids(f"agent_id={one.id}") == [_hex("2"), _hex("1")]
    assert await ids("path=rule") == [_hex("2")]
    assert await ids("source=schedule") == [_hex("2")]
    assert await ids("status=fallback") == [_hex("3")]
    assert await ids("limit=1") == [_hex("3")]
    assert await ids(f"before={old}") == []
    assert _hex("4") in await ids("dry_run=true")

    for bad in ("limit=0", "path=x", "status=x", "agent_id=zz", "dry_run=1"):
        status, body = await _get(api, f"/api/inspect/invocations?{bad}")
        assert (status, body["error"]["code"]) == (400, "invalid_query"), bad


async def test_the_history_search_matches_requests_results_and_turns(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.h.agent()
    await env.invocation(agent, _hex("1"), request={"data": {"room": "Kitchen"}})
    await env.invocation(agent, _hex("2"), result="Heating 21%_x")
    await env.invocation(agent, _hex("3"), turn_id="t3")
    await env.sql(
        "INSERT INTO turns (id, agent_id, agent_version, invocation_id, source,"
        " source_key, dry_run, started_at, status, input, instructions_sha256,"
        " prompt) VALUES ('t3', ?, ?, ?, 'invoke', 'invoke', 0, ?, 'ok', ?, 'x',"
        " 'p')",
        agent.id,
        agent.version,
        _hex("3"),
        datetime.now(UTC).isoformat(),
        json.dumps({"note": "window open"}),
    )

    async def ids(q: str) -> list[str]:
        _, body = await _get(api, f"/api/inspect/invocations?q={q}")
        return [i["id"] for i in body["invocations"]]

    assert await ids("kitchen") == [_hex("1")]
    assert await ids("21%25_x") == [_hex("2")]
    assert await ids("21%25_y") == []
    assert await ids("window") == [_hex("3")]


async def test_the_invocation_list_has_a_date_range_and_a_result_preview(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.h.agent()
    base = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    at = [(base + timedelta(hours=h)).isoformat() for h in range(4)]
    await env.invocation(agent, _hex("1"), created_at=at[0], result="\n  first\nsecond")
    await env.invocation(agent, _hex("2"), created_at=at[1], result={"t": 21.5})
    await env.invocation(agent, _hex("3"), created_at=at[2], result="x" * 500)
    await env.invocation(
        agent, _hex("4"), created_at=at[3], result=None, status="error"
    )
    await env.sql("UPDATE invocations SET error = 'boom\nmore' WHERE id = ?", _hex("4"))

    _, body = await _get(api, "/api/inspect/invocations")
    previews = {i["id"]: i["result_preview"] for i in body["invocations"]}
    assert previews[_hex("1")] == "first"
    assert previews[_hex("2")] == '{"t": 21.5}'
    assert previews[_hex("3")] == "x" * 159 + "…"
    assert previews[_hex("4")] == "boom"
    assert "result_head" not in body["invocations"][0]

    async def ids(query: str) -> list[str]:
        status, body = await _get(api, f"/api/inspect/invocations?{query}")
        assert status == 200, body
        return [i["id"] for i in body["invocations"]]

    # A time with another offset names the same instant.
    since = (base + timedelta(hours=1)).astimezone(ZoneInfo("Asia/Kolkata"))
    query = f"since={since.isoformat().replace('+', '%2B')}"
    assert await ids(query) == [_hex("4"), _hex("3"), _hex("2")]
    assert await ids(f"{query}&before={at[3].replace('+', '%2B')}") == [
        _hex("3"),
        _hex("2"),
    ]
    # A bucket edge from the summary has a local offset.
    edge = (base + timedelta(hours=3)).astimezone(ZoneInfo("Europe/Paris"))
    assert await ids(f"before={edge.isoformat().replace('+', '%2B')}") == [
        _hex("3"),
        _hex("2"),
        _hex("1"),
    ]
    for bad in ("since=2026-11-20T10:00:00", "since=yesterday"):
        status, body = await _get(api, f"/api/inspect/invocations?{bad}")
        assert (status, body["error"]["code"]) == (400, "invalid_query"), bad


async def test_the_invocation_summary_counts_by_bucket_path_source_and_status(  # noqa: PLR0915 - one scenario
    env: Env, api: TestClient[Any, Any]
) -> None:
    one = await env.h.agent(name="One")
    two = await env.h.agent(name="Two")
    base = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)

    def at(minutes: int) -> str:
        return (base + timedelta(minutes=minutes)).isoformat()

    await env.invocation(one, _hex("1"), created_at=at(5), path="rule")
    await env.invocation(
        one, _hex("2"), created_at=at(20), source="schedule", path="agent_turn"
    )
    await env.invocation(
        one, _hex("3"), created_at=at(70), path="fallback", status="fallback"
    )
    await env.invocation(two, _hex("4"), created_at=at(80), path=None, status="running")
    await env.invocation(one, _hex("5"), created_at=at(30), dry_run=True)
    await env.invocation(one, _hex("6"), created_at=at(-30))
    # A machine invocation: the row holds the stand-in path and the flag
    # (TASK-210.12: the summary failed with KeyError 'machine').
    await env.invocation(one, _hex("7"), created_at=at(100), path="agent_turn")
    await env.sql("UPDATE invocations SET machine_path = 1 WHERE id = ?", _hex("7"))
    await env.sql(
        "UPDATE invocations SET cost_pusd = ? WHERE id = ?", PUSD // 4, _hex("2")
    )
    await env.provider_call(one.id, _hex("2"), cache_read=40)
    await env.provider_call(one.id, _hex("3"))

    since = base.isoformat().replace("+", "%2B")
    until = (base + timedelta(hours=3)).isoformat().replace("+", "%2B")
    status, body = await _get(
        api, f"/api/inspect/invocations/summary?since={since}&until={until}"
    )
    assert status == 200, body
    assert body["bucket"] == "hour"
    assert (body["since"], body["until"]) == (
        "2026-11-20T10:00:00+00:00",
        "2026-11-20T13:00:00+00:00",
    )
    total = body["total"]
    assert total["count"] == 5
    assert total["by_path"] == {
        "rule": 1,
        "agent_turn": 1,
        "fallback": 1,
        "code": 0,
        "conversation": 0,
        "machine": 1,
        "none": 1,
    }
    assert total["by_source"] == {"invoke": 4, "schedule": 1}
    assert total["by_status"] == {"ok": 3, "fallback": 1, "running": 1}
    assert total["cost_usd"] == pytest.approx(0.25)
    assert total["input_tokens"] == 200
    assert total["cache_read_tokens"] == 40
    assert total["uncached_input_tokens"] == 160
    assert total["output_tokens"] == 20
    assert [(b["start"], b["end"], b["count"]) for b in body["buckets"]] == [
        ("2026-11-20T10:00:00+00:00", "2026-11-20T11:00:00+00:00", 2),
        ("2026-11-20T11:00:00+00:00", "2026-11-20T12:00:00+00:00", 3),
        ("2026-11-20T12:00:00+00:00", "2026-11-20T13:00:00+00:00", 0),
    ]
    first = body["buckets"][0]
    assert first["by_path"] == {
        "rule": 1,
        "agent_turn": 1,
        "fallback": 0,
        "code": 0,
        "conversation": 0,
        "machine": 0,
        "none": 0,
    }
    assert first["input_tokens"] == 100
    assert body["buckets"][1]["by_status"] == {"fallback": 1, "running": 1, "ok": 1}
    assert body["buckets"][1]["by_path"]["machine"] == 1

    # The invocation list filters by each path of the summary.
    for path, expected in (("machine", [_hex("7")]), ("conversation", [])):
        status, page = await _get(api, f"/api/inspect/invocations?path={path}")
        assert status == 200, (path, page)
        assert [i["id"] for i in page["invocations"]] == expected, path
        assert all(i["path"] == "machine" for i in page["invocations"])

    _, body = await _get(
        api,
        f"/api/inspect/invocations/summary?since={since}&until={until}"
        f"&agent_id={two.id}",
    )
    assert body["total"]["count"] == 1
    _, body = await _get(
        api,
        f"/api/inspect/invocations/summary?since={since}&until={until}&dry_run=true",
    )
    assert body["total"]["count"] == 6

    # A range that does not start on a full hour: the first bucket is cut.
    late = (base + timedelta(minutes=10)).isoformat().replace("+", "%2B")
    _, body = await _get(
        api, f"/api/inspect/invocations/summary?since={late}&until={until}"
    )
    assert body["buckets"][0]["start"] == "2026-11-20T10:10:00+00:00"
    assert body["buckets"][0]["count"] == 1

    _, body = await _get(api, "/api/inspect/invocations/summary?bucket=day")
    assert body["bucket"] == "day"
    assert len(body["buckets"]) == 31

    for bad in (
        "bucket=week",
        "since=2026-11-20T10:00:00",
        f"since={until}&until={since}",
        "bucket=hour&since=2026-01-01T00:00:00%2B00:00&until=2026-03-01T00:00:00%2B00:00",
        "agent_id=zz",
    ):
        status, body = await _get(api, f"/api/inspect/invocations/summary?{bad}")
        assert (status, body["error"]["code"]) == (400, "invalid_query"), bad


async def test_a_preview_never_shows_a_part_of_a_secret(
    env: Env, api: TestClient[Any, Any]
) -> None:
    """The head of a value can end inside a secret (review L6)."""
    agent = await env.h.agent()
    base = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    values = {
        "1": "\n" * 1990 + API_KEY,
        "2": " " * 1980 + "\n" + ACTION_ID,
        "3": "word " * 396 + API_KEY,
        "4": "first line\n" + "y" * 1985 + API_KEY,
    }
    for n, (char, value) in enumerate(values.items()):
        at = (base + timedelta(minutes=n)).isoformat()
        await env.invocation(agent, _hex(char), created_at=at, result=value)
    await env.invocation(
        agent,
        _hex("5"),
        created_at=(base + timedelta(minutes=9)).isoformat(),
        result=None,
        status="error",
    )
    await env.sql(
        "UPDATE invocations SET error = ? WHERE id = ?",
        " " * 1990 + ACTION_ID,
        _hex("5"),
    )

    resp = await api.get("/api/inspect/invocations")
    text = await resp.text()
    for part in (API_KEY[:8], "HAGENT_ACCEPT"):
        assert part not in text
    previews = {i["id"]: i["result_preview"] for i in json.loads(text)["invocations"]}
    # SQL drops the leading white space, so the secret is whole and replaced.
    assert previews[_hex("1")] == "[redacted]"
    assert previews[_hex("2")] == "[redacted]"
    assert previews[_hex("3")] == ("word " * 32)[:159] + "…"
    assert previews[_hex("4")] == "first line"
    assert previews[_hex("5")] == "[redacted]"


async def test_the_list_gives_the_time_of_the_app(
    env: Env, api: TestClient[Any, Any]
) -> None:
    """The UI asks for newer invocations from ``now`` (review M2)."""
    before = datetime.now(UTC)
    _, body = await _get(api, "/api/inspect/invocations")
    now = datetime.fromisoformat(body["now"])
    assert before <= now <= datetime.now(UTC)


async def test_times_outside_the_supported_years_are_refused(
    env: Env, api: TestClient[Any, Any]
) -> None:
    """Extreme dates give 400, not an overflow (review L8)."""
    for value in (
        "0001-01-01T00:00:00%2B05:00",
        "9999-12-31T23:59:59-05:00",
        "1969-12-31T00:00:00%2B00:00",
        "9001-01-01T00:00:00%2B00:00",
    ):
        for path in (
            f"/api/inspect/invocations/summary?since={value}",
            f"/api/inspect/invocations/summary?until={value}",
            f"/api/inspect/invocations?since={value}",
        ):
            status, body = await _get(api, path)
            assert (status, body["error"]["code"]) == (400, "invalid_query"), path
    status, _ = await _get(
        api, "/api/inspect/invocations?before=0001-01-01T00:00:00%2B05:00"
    )
    assert status == 200


async def test_the_summary_reads_a_time_range_through_an_index(env: Env) -> None:
    """Migration 1170: no full scan of the invocations (review L7)."""
    span = SummaryRange(
        since=datetime(2026, 11, 20, tzinfo=UTC),
        until=datetime(2026, 11, 21, tzinfo=UTC),
        bucket="hour",
        tz=UTC,
    )
    counts_sql, tokens_sql, args = summary_statements(span)

    def plans(conn: sqlite3.Connection) -> list[str]:
        return [
            " ".join(str(r[3]) for r in conn.execute(f"EXPLAIN QUERY PLAN {sql}", args))
            for sql in (counts_sql, tokens_sql)
        ]

    for plan in await env.h.db.run(plans):
        assert "invocations_created" in plan, plan
        assert "SCAN i" not in plan, plan


async def test_summary_buckets_follow_the_local_clock(env: Env) -> None:
    agent = await env.h.agent()
    london = ZoneInfo("Europe/London")
    # 25 October 2026: the clocks in London go back, so the day has 25 hours.
    await env.invocation(
        agent, _hex("1"), created_at="2026-10-25T23:30:00+00:00"
    )  # 23:30 GMT, still 25 October
    await env.invocation(
        agent, _hex("2"), created_at="2026-10-24T23:30:00+00:00"
    )  # 00:30 BST, already 25 October
    await env.invocation(agent, _hex("3"), created_at="2026-10-24T22:30:00+00:00")

    span = SummaryRange(
        since=datetime(2026, 10, 24, 12, tzinfo=london),
        until=datetime(2026, 10, 27, tzinfo=london),
        bucket="day",
        tz=london,
    )
    body = await env.h.db.run(lambda c: invocation_summary(c, span))
    assert [(b["start"], b["end"], b["count"]) for b in body["buckets"]] == [
        ("2026-10-24T12:00:00+01:00", "2026-10-25T00:00:00+01:00", 1),
        ("2026-10-25T00:00:00+01:00", "2026-10-26T00:00:00+00:00", 2),
        ("2026-10-26T00:00:00+00:00", "2026-10-27T00:00:00+00:00", 0),
    ]

    # A zone with a half-hour offset: hour buckets start on its full hours.
    kolkata = ZoneInfo("Asia/Kolkata")
    span = SummaryRange(
        since=datetime(2026, 10, 25, 4, 30, tzinfo=kolkata),
        until=datetime(2026, 10, 25, 6, 0, tzinfo=kolkata),
        bucket="hour",
        tz=kolkata,
    )
    body = await env.h.db.run(lambda c: invocation_summary(c, span))
    # 2026-10-24T23:30 UTC is 05:00 in Kolkata.
    assert [(b["start"], b["count"]) for b in body["buckets"]] == [
        ("2026-10-25T04:30:00+05:30", 0),
        ("2026-10-25T05:00:00+05:30", 1),
    ]


async def test_a_trace_shows_tool_calls_with_their_scope_decision(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.h.agent(
        tools__ha={"level": "control", "scope": {"entities": ["light.hall"]}}
    )
    inv = _hex("a")
    executor = env.tools.executor()
    ctx = ToolContext(agent, invocation_id=inv)
    allowed = await executor.execute(
        ctx,
        "ha.call_service",
        HALL_ON,
    )
    denied = await executor.execute(
        ctx,
        "ha.call_service",
        {"domain": "lock", "service": "unlock", "target": {"entity_id": "lock.front"}},
    )
    read = await executor.execute(ctx, "ha.get_state", {"entity_id": "light.hall"})
    assert allowed.ok and read.ok and not denied.ok
    assert allowed.audit_id is not None and denied.audit_id is not None
    await env.invocation(agent, inv, turn_id="turn1")
    now = datetime.now(UTC).isoformat()
    await env.sql(
        "INSERT INTO turns (id, agent_id, agent_version, invocation_id, source,"
        " source_key, dry_run, started_at, finished_at, status, input,"
        " instructions_sha256, prompt, result, messages, requests, tool_calls,"
        " input_tokens, cache_read_tokens, output_tokens) VALUES"
        " ('turn1', ?, ?, ?, 'invoke', 'invoke', 0, ?, ?, 'ok', ?, 'x', 'prompt',"
        " ?, ?, 2, 3, 500, 300, 40)",
        agent.id,
        agent.version,
        inv,
        now,
        now,
        json.dumps({"data": {}}),
        json.dumps("done"),
        json.dumps([{"kind": "request", "parts": [{"content": ACTION_ID}]}]),
    )
    for seq, (tool, result) in enumerate(
        [
            ("ha.call_service", allowed),
            ("ha.call_service", denied),
            ("ha.get_state", read),
        ],
        start=1,
    ):
        await env.sql(
            "INSERT INTO turn_tool_calls (turn_id, seq, created_at, tool, arguments,"
            " ok, error_code, result, result_chars, cut, audit_id)"
            " VALUES ('turn1', ?, ?, ?, '{}', ?, ?, ?, 2, 0, ?)",
            seq,
            now,
            tool,
            int(result.ok),
            result.error_code,
            json.dumps({"ok": result.ok}),
            result.audit_id,
        )
    await env.sql(
        "INSERT INTO turn_compactions (turn_id, created_at, kind, detail)"
        " VALUES ('turn1', ?, 'tool_result_cut', ?)",
        now,
        json.dumps({"seq": 3}),
    )
    await env.provider_call(agent.id, inv, usd=0.02, cache_read=300)

    status, body = await _get(api, f"/api/inspect/invocations/{inv}")
    assert status == 200
    assert body["invocation"]["request"] == {"data": {}}
    assert body["invocation"]["result"] == "done"
    (turn,) = body["turns"]
    assert turn["prompt"] == "prompt"
    assert turn["usage"]["cache_read_tokens"] == 300
    decisions = [(c["tool"], c["scope_decision"]) for c in turn["tool_calls"]]
    assert decisions == [
        ("ha.call_service", "allowed"),
        ("ha.call_service", "denied"),
        ("ha.get_state", "allowed"),
    ]
    assert turn["tool_calls"][1]["audit"]["reason_code"] is not None
    assert turn["tool_calls"][2]["audit"] is None
    assert [c["kind"] for c in turn["compactions"]] == ["tool_result_cut"]
    assert [a["decision"] for a in body["audit"]] == ["allowed", "denied"]
    assert body["cost"]["total_usd"] == pytest.approx(0.02)
    assert body["cost"]["cache_read_tokens"] == 300
    # An approval action ID never reaches the UI.
    assert ACTION_ID not in json.dumps(body)

    status, body = await _get(api, f"/api/inspect/invocations/{_hex('f')}")
    assert (status, body["error"]["code"]) == (404, "invocation_not_found")


# The stream statistics of a failed streamed call (TASK-110).
STREAM_STATS = {
    "streamed": True,
    "events": 120,
    "first_event_s": 2.5,
    "last_event_s": 298.0,
    "silent_s": 2.0,
    "parts": {"thinking": 1, "text": 1},
    "bytes": 4000,
    "estimated_output_tokens": 1000,
}


async def test_the_trace_route_takes_a_conversation_turn_id(
    env: Env, api: TestClient[Any, Any]
) -> None:
    """TASK-101: the trace of a conversation turn (``code-<agent>-<turn>``)
    has its provider calls, its tool calls with their arguments and
    results, and its cost."""
    agent = await env.h.agent()
    ident = f"code-{agent.id}-7"
    await env.invocation(
        agent, ident, path="conversation", source="wake:chat", result="done"
    )
    await env.provider_call(agent.id, ident, usd=0.02)
    await env.sql(
        "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
        " agent_id, provider, call_type, model, status, error, input_tokens,"
        " cache_read_tokens, output_tokens, cost_pusd, cost_source,"
        " invocation_id, purpose, stream_stats, upstream) VALUES"
        " ('2026-12-01T10:00:00+00:00',"
        " '2026-12-01T10:05:00+00:00', ?, ?, 'openai', 'chat', 'm', 'error',"
        " 'TimeoutError: ', 0, 0, 0, 0, 'none', ?, 'code_turn', ?, 'Anthropic')",
        local_now().date().isoformat(),
        agent.id,
        ident,
        json.dumps(STREAM_STATS),
    )
    await env.sql(
        "INSERT INTO code_turn_tool_calls (invocation_id, seq, created_at,"
        " tool_call_id, tool, arguments, ok, error_code, result, result_chars,"
        " cut) VALUES (?, 1, ?, 'c1', 'run_code', ?, 1, NULL, ?, 2, 0)",
        ident,
        datetime.now(UTC).isoformat(),
        json.dumps({"code": "print(1)"}),
        "1",
    )

    status, body = await _get(api, f"/api/inspect/invocations/{ident}")
    assert status == 200, body
    assert body["invocation"]["id"] == ident
    [turn] = body["turns"]
    [call] = turn["tool_calls"]
    assert (call["tool"], call["arguments"], call["result"]) == (
        "run_code",
        {"code": "print(1)"},
        "1",
    )
    ok, failed = body["provider_calls"]
    assert ok["status"] == "ok"
    assert (failed["status"], failed["purpose"], failed["error"]) == (
        "error",
        "code_turn",
        "TimeoutError: ",
    )
    assert (failed["started_at"], failed["finished_at"]) == (
        "2026-12-01T10:00:00+00:00",
        "2026-12-01T10:05:00+00:00",
    )
    # TASK-110: the stream statistics of each call; null on an old row.
    assert failed["stream"] == STREAM_STATS
    assert ok["stream"] is None
    # TASK-198: the upstream of an OpenRouter call; null on an old row.
    assert failed["upstream"] == "Anthropic"
    assert ok["upstream"] is None
    assert body["cost"]["total_usd"] == pytest.approx(0.02)


async def test_the_trace_route_takes_a_cache_compaction_run_id(
    env: Env, api: TestClient[Any, Any]
) -> None:
    """TASK-101: a cache compaction run (``code-<agent>-<turn>-cache``) has
    no invocation row. Its trace holds its provider calls, its event and
    the turn that it compacted."""
    agent = await env.h.agent()
    other = await env.h.agent(name="Other")
    ident = f"code-{agent.id}-7-cache"
    await env.provider_call(agent.id, ident, usd=0.03)
    await env.sql(
        "INSERT INTO code_repo_events (agent_id, kind, path, detail, created_at)"
        " VALUES (?, 'cache_compaction', '.hagent/history', ?, ?)",
        agent.id,
        json.dumps({"turn_id": 7, "action": "compacted", "cost_usd": 0.03}),
        datetime.now(UTC).isoformat(),
    )

    status, body = await _get(api, f"/api/inspect/invocations/{ident}")
    assert status == 200, body
    inv = body["invocation"]
    assert (inv["id"], inv["agent_id"], inv["source"], inv["status"]) == (
        ident,
        agent.id,
        "cache_compaction",
        "ok",
    )
    assert inv["compacted_turn"] == {
        "invocation_id": f"code-{agent.id}-7",
        "turn_id": 7,
    }
    assert inv["result"]["action"] == "compacted"
    assert inv["cost_usd"] == pytest.approx(0.03)
    [call] = body["provider_calls"]
    assert call["model"] == "m"
    assert body["turns"] == []
    assert body["cost"]["total_usd"] == pytest.approx(0.03)

    # A compaction that failed after ok calls is an error.
    failed = f"code-{agent.id}-9-cache"
    await env.provider_call(agent.id, failed)
    await env.sql(
        "INSERT INTO code_repo_events (agent_id, kind, path, detail, created_at)"
        " VALUES (?, 'cache_compaction', '.hagent/history', ?, ?)",
        agent.id,
        json.dumps({"turn_id": 9, "action": "failed", "error": "no snapshot"}),
        datetime.now(UTC).isoformat(),
    )
    status, body = await _get(api, f"/api/inspect/invocations/{failed}")
    assert status == 200, body
    assert (body["invocation"]["status"], body["invocation"]["error"]) == (
        "error",
        "no snapshot",
    )

    # A well-formed ID with no data, or with the calls of another agent.
    await env.provider_call(agent.id, f"code-{other.id}-3-cache")
    for missing in (
        f"code-{agent.id}-8-cache",
        f"code-{agent.id}-8",
        f"code-{other.id}-3-cache",
    ):
        status, body = await _get(api, f"/api/inspect/invocations/{missing}")
        assert (status, body["error"]["code"]) == (404, "invocation_not_found")


@pytest.mark.parametrize(
    "bad",
    [
        "code-xyz-1",
        f"code-{'a' * 32}-",
        f"code-{'a' * 32}-1-cachex",
        f"code-{'a' * 32}-1-other",
        f"code-{'a' * 31}-1",
        f"code-{'a' * 32}-{'1' * 19}",
        f"x{'a' * 32}",
        "A" * 32,
    ],
)
async def test_the_trace_route_refuses_other_ids(
    api: TestClient[Any, Any], bad: str
) -> None:
    """TASK-101: the route takes only the three ID forms."""
    resp = await api.get(f"/api/inspect/invocations/{bad}")
    assert resp.status == 404


async def test_a_rule_trace_has_the_rule_version_and_its_trial(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.h.agent()
    inv = _hex("b")
    await env.invocation(agent, inv, path="rule")
    await env.sql(
        "UPDATE invocations SET rule_id = ?, rule_version = 2 WHERE id = ?",
        _hex("e"),
        inv,
    )
    await env.sql(
        "INSERT INTO rule_trials (id, agent_id, rule_id, version, invocation_id,"
        " created_at, status, rule_result, agent_result, cost_pusd)"
        " VALUES (?, ?, ?, 2, ?, ?, 'agreed', '1', '1', 5)",
        _hex("d"),
        agent.id,
        _hex("e"),
        inv,
        datetime.now(UTC).isoformat(),
    )
    _, body = await _get(api, f"/api/inspect/invocations/{inv}")
    assert (body["invocation"]["rule_id"], body["invocation"]["rule_version"]) == (
        _hex("e"),
        2,
    )
    assert [t["status"] for t in body["trials"]] == ["agreed"]
    assert body["turns"] == []


# ---------------------------------------------------------------- audit log


async def test_the_audit_log_keeps_previous_versions_and_filters(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.h.agent(
        tools__ha={"level": "control", "scope": {"entities": ["light.hall"]}}
    )
    other = await env.h.agent(name="Other")
    ctx = ToolContext(agent, invocation_id="i1")
    executor = env.tools.executor()
    await executor.execute(
        ctx,
        "ha.call_service",
        HALL_ON,
    )
    await executor.execute(ctx, "ha.get_state", {"entity_id": "lock.front"})
    await executor.execute(
        ToolContext(other, invocation_id="i2"), "ha.get_state", {"entity_id": "x.y"}
    )
    await env.sql(
        "UPDATE tool_audit SET previous = ?, previous_note = NULL WHERE id = 1",
        json.dumps({"name": "old"}),
    )

    status, body = await _get(api, "/api/inspect/audit")
    assert status == 200
    assert [e["id"] for e in body["entries"]] == [3, 2, 1]
    assert body["entries"][2]["previous"] == {"name": "old"}
    assert body["entries"][2]["request"]["service"] == "turn_on"

    _, body = await _get(api, f"/api/inspect/audit?agent_id={agent.id}")
    assert [e["id"] for e in body["entries"]] == [2, 1]
    _, body = await _get(api, "/api/inspect/audit?decision=allowed")
    assert [e["id"] for e in body["entries"]] == [1]
    _, body = await _get(api, "/api/inspect/audit?before=3&limit=1")
    assert [e["id"] for e in body["entries"]] == [2]
    _, body = await _get(api, "/api/inspect/audit?tool=ha.get_state")
    assert [e["id"] for e in body["entries"]] == [3, 2]
    for bad in ("decision=x", "before=x", "limit=501", "view=x"):
        status, body = await _get(api, f"/api/inspect/audit?{bad}")
        assert (status, body["error"]["code"]) == (400, "invalid_query")


async def test_changes_view_lists_only_calls_that_change_ha(
    env: Env, api: TestClient[Any, Any]
) -> None:
    """Manage reads stay in the full audit log, not in "Changes to HA"."""
    agent = await env.h.agent(
        tools__manage=True,
        tools__ha={"level": "control", "scope": {"entities": ["light.hall"]}},
    )
    ctx = ToolContext(agent, invocation_id="i1")
    executor = env.tools.executor()
    change = await executor.execute(ctx, "ha.call_service", HALL_ON)
    read = await executor.execute(ctx, "manage.list_agents", {})
    denied = await executor.execute(ctx, "ha.get_state", {"entity_id": "lock.front"})
    assert change.ok and not denied.ok
    # The harness has no manage reader: the read fails, but its audit row
    # is written before the run.
    assert read.error_code == "unavailable"

    _, body = await _get(api, "/api/inspect/audit")
    assert {e["tool"] for e in body["entries"]} == {
        "ha.call_service",
        "manage.list_agents",
        "ha.get_state",
    }
    _, body = await _get(api, "/api/inspect/audit?view=changes")
    assert [e["tool"] for e in body["entries"]] == ["ha.get_state", "ha.call_service"]
    _, body = await _get(api, "/api/inspect/audit?view=changes&decision=allowed")
    assert [e["tool"] for e in body["entries"]] == ["ha.call_service"]
    _, body = await _get(api, "/api/inspect/audit?decision=allowed")
    assert [e["tool"] for e in body["entries"]] == [
        "manage.list_agents",
        "ha.call_service",
    ]


async def test_changes_view_leaves_out_the_reads_of_code(
    env: Env, api: TestClient[Any, Any]
) -> None:
    """Task-66.5: the audit log records each call from code, also a read.
    A read, also on the read path of ha.call_service, is not a change."""
    agent = await env.h.agent()
    reads = [("ha.get_state", "read"), ("ha.call_service", "read")]
    for tool, level in reads:
        call = AuditCall(agent.id, agent.version, "inv-c", tool, level, {}, "code")
        await env.h.audit.finish(await env.h.audit.begin(call), "ok")
    change = AuditCall(
        agent.id, agent.version, "inv-c", "ha.call_service", "control", {}, "code"
    )
    await env.h.audit.finish(await env.h.audit.begin(change), "ok")
    _, body = await _get(api, "/api/inspect/audit")
    assert [(e["tool"], e["level"], e["origin"]) for e in body["entries"]] == [
        ("ha.call_service", "control", "code"),
        ("ha.call_service", "read", "code"),
        ("ha.get_state", "read", "code"),
    ]
    _, body = await _get(api, "/api/inspect/audit?view=changes")
    assert [(e["tool"], e["level"]) for e in body["entries"]] == [
        ("ha.call_service", "control")
    ]


# ---------------------------------------------------------------- permissions


async def test_permissions_resolve_scopes_to_entity_ids(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.h.agent(
        tools__ha={
            "level": "control",
            "scope": {"areas": ["kitchen"], "domains": ["weather"]},
        },
        inputs__entities=["sensor.lounge_temp"],
        approval__services=["light.turn_on"],
    )
    other = await env.h.agent(name="Other")
    await env.tools.executor().execute(
        ToolContext(agent, invocation_id="i1"),
        "ha.get_state",
        {"entity_id": "lock.front"},
    )
    await env.tools.executor().execute(
        ToolContext(other, invocation_id="i2"), "ha.get_state", {"entity_id": "x.y"}
    )

    status, body = await _get(api, f"/api/inspect/agents/{agent.id}/permissions")
    assert status == 200
    assert body["registry_stale"] is False
    ha = body["ha"]
    assert ha["level"] == "control"
    control = set(ha["control"]["entities"])
    assert {"light.kitchen", "switch.kettle", "weather.home"} <= control
    assert "light.hall" not in control
    assert "sensor.lounge_temp" in ha["read"]["entities"]
    assert "sensor.lounge_temp" not in control
    assert ha["control"]["domains"] == ["weather"]
    assert "ha.call_service" in {t["name"] for t in body["tools"]}
    assert "approval" not in body
    # Only the agent's own denied calls.
    assert [d["agent_id"] for d in body["denied"]] == [agent.id]
    assert body["denied"][0]["request"] == {"entity_id": "lock.front"}


async def test_admin_permissions_say_all_and_do_not_list_entities(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.h.agent(tools__ha={"level": "admin"})
    _, body = await _get(api, f"/api/inspect/agents/{agent.id}/permissions")
    assert body["ha"]["read"] == {"all": True, "entities": [], "domains": []}
    assert body["ha"]["control"]["all"] is True


async def test_permissions_of_an_unknown_agent(
    env: Env, api: TestClient[Any, Any]
) -> None:
    status, body = await _get(api, f"/api/inspect/agents/{_hex('0')}/permissions")
    assert (status, body["error"]["code"]) == (404, "agent_not_found")


# ---------------------------------------------------------------- triggers


async def test_triggers_show_the_last_run_and_event(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.h.agent()
    other = await env.h.agent(name="Other")
    now = datetime.now(UTC).isoformat()
    for item_id, owner, spec in (
        (
            "s1",
            agent,
            {
                "type": "time",
                "cron": "0 * * * *",
                "deliver": "conversation",
                "instructions": "Look at the rules.",
                "note": ACTION_ID,
            },
        ),
        ("b1", agent, {"type": "event", "entity_ids": ["light.hall"]}),
        ("s2", other, {"type": "time", "cron": "0 * * * *", "deliver": "code"}),
    ):
        await env.sql(
            "INSERT INTO scheduler_items (id, agent_id, kind, spec, created_at,"
            " updated_at) VALUES (?, ?, 'trigger', ?, ?, ?)",
            item_id,
            owner.id,
            json.dumps(spec),
            now,
            now,
        )
    for at, run_status in (
        ("2026-11-15T01:00:00+00:00", "submitted"),
        (now, "refused"),
    ):
        await env.sql(
            "INSERT INTO scheduler_runs (agent_id, item_id, source, due_at, at,"
            " status) VALUES (?, 's1', 'review', ?, ?, ?)",
            agent.id,
            at,
            at,
            run_status,
        )
    await env.sql(
        "INSERT INTO scheduler_events (subscription_id, agent_id, event_type,"
        " entity_id, origin, received_at, outcome) VALUES ('b1', ?, 'state_changed',"
        " 'light.hall', 'external', ?, 'delivered')",
        agent.id,
        now,
    )
    asked: list[str | None] = []

    async def next_due(agent_id: str | None) -> dict[str, str | None]:
        asked.append(agent_id)
        return {"s1": "2026-11-23T10:00:00+00:00"}

    env.inspect.next_due = next_due
    status, body = await _get(api, f"/api/inspect/triggers?agent_id={agent.id}")
    assert status == 200
    assert asked == [agent.id]
    items = {i["id"]: i for i in body["items"]}
    assert set(items) == {"s1", "b1"}
    assert items["s1"]["last_run"]["status"] == "refused"
    assert (items["s1"]["type"], items["s1"]["deliver"]) == ("time", "conversation")
    assert items["s1"]["instructions"] == "Look at the rules."
    assert items["s1"]["next_due_at"] == "2026-11-23T10:00:00+00:00"
    assert items["b1"]["last_event"]["outcome"] == "delivered"
    assert (items["b1"]["type"], items["b1"]["deliver"]) == ("event", "code")
    assert items["b1"]["next_due_at"] is None
    assert [r["status"] for r in body["runs"]] == ["refused", "submitted"]
    assert ACTION_ID not in json.dumps(body)

    _, body = await _get(api, "/api/inspect/triggers")
    assert {i["id"] for i in body["items"]} == {"s1", "b1", "s2"}
    # The old route is gone.
    status, _ = await _get(api, "/api/inspect/schedules")
    assert status == 404


# ---------------------------------------------------------------- cost


async def test_cost_by_agent_day_and_path(env: Env, api: TestClient[Any, Any]) -> None:
    one = await env.h.agent(name="One")
    two = await env.h.agent(name="Two")
    await env.invocation(one, _hex("1"), path="agent_turn")
    await env.invocation(two, _hex("2"), path="rule")
    today = local_now().date()
    await env.provider_call(one.id, _hex("1"), usd=0.5, cache_read=200)
    await env.provider_call(two.id, _hex("2"), call_type="decision", usd=0.25)
    await env.provider_call(None, None, call_type="embedding", usd=0.125)
    old = (today - timedelta(days=40)).isoformat()
    await env.provider_call(one.id, _hex("1"), usd=9, day=old)

    status, body = await _get(api, "/api/inspect/cost")
    assert status == 200
    assert body["total"]["cost_usd"] == pytest.approx(0.875)
    assert body["total"]["embedding_cost_usd"] == pytest.approx(0.125)
    assert body["total"]["cache_read_tokens"] == 200
    assert body["total"]["calls"] == 3
    by_path = {p["path"]: p["cost_usd"] for p in body["by_path"]}
    assert by_path == pytest.approx(
        {"agent_turn": 0.5, "rule": 0.25, "embedding": 0.125}
    )
    by_agent = {a["agent_id"]: a["cost_usd"] for a in body["by_agent"]}
    assert by_agent == pytest.approx({None: 0.125, one.id: 0.5, two.id: 0.25})
    # A call of no agent from before TASK-231.6 names no type.
    by_kind = {a["kind"]: a["cost_usd"] for a in body["by_kind"]}
    assert by_kind == pytest.approx({None: 0.125, "pipeline": 0.75})
    assert [d["day"] for d in body["by_day"]] == [today.isoformat()]

    _, body = await _get(api, "/api/inspect/cost?days=60")
    assert body["total"]["cost_usd"] == pytest.approx(9.875)
    assert [d["day"] for d in body["by_day"]] == [old, today.isoformat()]
    _, body = await _get(api, f"/api/inspect/cost?agent_id={two.id}")
    assert body["total"]["cost_usd"] == pytest.approx(0.25)
    for bad in ("days=0", "days=x", "days=367"):
        status, body = await _get(api, f"/api/inspect/cost?{bad}")
        assert (status, body["error"]["code"]) == (400, "invalid_query")


# ---------------------------------------------------------------- token detail

# USD per million tokens. "unpriced" has no price and a reserve.
DETAIL_PRICES = {
    "openai:chat": {"input": 2.0, "output": 8.0, "cache_read": 0.5, "cache_write": 2.5},
    "openai:embed": {"input": 0.02},
}
CHAT_USAGE = TokenUsage(
    input_tokens=1000,
    cache_read_tokens=600,
    cache_write_tokens=100,
    output_tokens=50,
    reasoning_tokens=20,
)


def _detail_meter(env: Env) -> Meter:
    config = PConfig(price_overrides=DETAIL_PRICES, unknown_price_reserve_usd=0.01)
    return Meter(env.h.db, config, PriceTable(DETAIL_PRICES), ConfigKeySource(config))


async def _record_detail_calls(env: Env, agent: Agent, invocation_id: str) -> None:
    """A turn chat call, a summary, a provider-priced decision, a recall
    embedding and an unpriced call, all in one invocation."""
    meter = _detail_meter(env)
    inv = current_invocation.set(invocation_id)
    purpose = current_purpose.set("turn")
    try:
        spec = CallSpec(agent.id, "openai", "chat", "chat", "openai")
        async with meter.call(spec, CHAT_USAGE) as call:
            call.complete(CHAT_USAGE)
        summary = current_purpose.set("summary")
        async with meter.call(spec, CHAT_USAGE) as call:
            call.complete(TokenUsage(input_tokens=400, output_tokens=100))
        current_purpose.reset(summary)
        decision = CallSpec(
            agent.id, "openrouter", "decision", "chat", "openai", "decision"
        )
        async with meter.call(decision, CHAT_USAGE) as call:
            call.complete(TokenUsage(input_tokens=200, output_tokens=10), 0.0009)
        embed = CallSpec(agent.id, "openai", "embedding", "embed", "openai", "recall")
        async with meter.call(embed, TokenUsage(input_tokens=10)) as call:
            call.complete(TokenUsage(input_tokens=10))
        unpriced = CallSpec(agent.id, "openai", "chat", "nothing", "openai")
        async with meter.call(unpriced, TokenUsage(input_tokens=10)) as call:
            call.complete(TokenUsage(input_tokens=10, output_tokens=5))
    finally:
        current_purpose.reset(purpose)
        current_invocation.reset(inv)


async def test_a_trace_shows_the_cache_lifetime_of_each_call(
    env: Env, api: TestClient[Any, Any]
) -> None:
    """Task-29 (and task-30 AC3): the lifetime and the write rate it used."""
    agent = await env.h.agent()
    await env.invocation(agent, _hex("1"), path="agent_turn")
    meter = _detail_meter(env)
    inv = current_invocation.set(_hex("1"))
    try:
        for cache in (
            CacheUse("12h", True, Decimal("2.5")),
            CacheUse("30m", False),
            None,
        ):
            spec = CallSpec(agent.id, "openai", "chat", "chat", "openai", cache=cache)
            async with meter.call(spec, CHAT_USAGE) as call:
                call.complete(CHAT_USAGE)
    finally:
        current_invocation.reset(inv)

    _, body = await _get(api, f"/api/inspect/invocations/{_hex('1')}")
    sent, default, unknown = body["provider_calls"]
    assert (sent["cache_lifetime"], sent["cache_lifetime_sent"]) == ("12h", True)
    # 12 hours: the input rate (2.0) times 2.5.
    assert sent["rates"]["cache_write"] == pytest.approx(5.0)
    assert sent["costs"]["cache_write"] == pytest.approx(0.0005)
    assert sum(sent["costs"].values()) == pytest.approx(sent["cost_usd"])
    assert (default["cache_lifetime"], default["cache_lifetime_sent"]) == (
        "30m",
        False,
    )
    assert default["rates"]["cache_write"] == pytest.approx(2.5)
    assert (unknown["cache_lifetime"], unknown["cache_lifetime_sent"]) == (
        None,
        False,
    )


async def test_a_trace_shows_the_reasoning_effort_of_each_call(
    env: Env, api: TestClient[Any, Any]
) -> None:
    """Task-40 AC3: the effort of each call and whether the request had it."""
    agent = await env.h.agent()
    await env.invocation(agent, _hex("1"), path="agent_turn")
    meter = _detail_meter(env)
    inv = current_invocation.set(_hex("1"))
    try:
        for effort, sent in (("high", True), ("low", False), (None, False)):
            spec = CallSpec(
                agent.id,
                "openai",
                "chat",
                "chat",
                "openai",
                reasoning_effort=effort,
                reasoning_effort_sent=sent,
            )
            async with meter.call(spec, CHAT_USAGE) as call:
                call.complete(CHAT_USAGE)
    finally:
        current_invocation.reset(inv)

    _, body = await _get(api, f"/api/inspect/invocations/{_hex('1')}")
    calls = body["provider_calls"]
    assert [(c["reasoning_effort"], c["reasoning_effort_sent"]) for c in calls] == [
        ("high", True),
        ("low", False),
        (None, False),
    ]
    assert [c["reasoning_tokens"] for c in calls] == [20, 20, 20]


async def test_a_trace_shows_tokens_rates_and_cost_by_type(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.h.agent()
    await env.invocation(agent, _hex("1"), path="agent_turn")
    await _record_detail_calls(env, agent, _hex("1"))

    _, body = await _get(api, f"/api/inspect/invocations/{_hex('1')}")
    chat, summary, decision, embed, unpriced = body["provider_calls"]

    # Uncached input = input - cache read - cache write.
    assert chat["uncached_input_tokens"] == 300
    assert chat["reasoning_tokens"] == 20
    assert chat["purpose"] == "turn"
    assert chat["cache_hit_ratio"] == pytest.approx(0.6)
    assert chat["rates"] == pytest.approx(
        {"input": 2.0, "cache_read": 0.5, "cache_write": 2.5, "output": 8.0}
    )
    costs = {"input": 0.0006, "cache_read": 0.0003, "cache_write": 0.00025}
    assert chat["costs"] == pytest.approx({**costs, "output": 0.0004})
    assert sum(chat["costs"].values()) == pytest.approx(chat["cost_usd"])
    assert chat["cost_source"] == "price_table"
    assert chat["price_source"] == "override"
    assert chat["provider_cost_usd"] is None

    # Summary, decision and embedding calls have the same detail.
    assert summary["purpose"] == "summary"
    assert summary["costs"] == pytest.approx(
        {"input": 0.0008, "cache_read": 0, "cache_write": 0, "output": 0.0008}
    )
    assert summary["cache_hit_ratio"] == 0
    assert decision["purpose"] == "decision"
    assert decision["cost_source"] == "provider"
    assert decision["cost_usd"] == pytest.approx(0.0009)
    assert decision["provider_cost_usd"] == pytest.approx(0.0009)
    assert decision["computed_cost_usd"] == pytest.approx(0.00048)
    assert decision["drift"] == pytest.approx(0.875)
    assert decision["costs"]["input"] == pytest.approx(0.0004)
    assert embed["purpose"] == "recall"
    # A missing cache rate is the input rate.
    assert embed["rates"] == pytest.approx(
        {"input": 0.02, "cache_read": 0.02, "cache_write": 0.02, "output": 0}
    )

    # No price: the reservation counts, and no rates or costs show.
    assert unpriced["cost_source"] == "reserved"
    assert unpriced["rates"] is None
    assert unpriced["costs"] is None
    assert unpriced["purpose"] == "turn"

    total = body["cost"]
    assert total["uncached_input_tokens"] == 300 + 400 + 200 + 10 + 10
    assert total["cache_read_tokens"] == 600
    assert total["reasoning_tokens"] == 20
    assert total["cache_hit_ratio"] == pytest.approx(600 / 1620)
    assert total["unpriced_calls"] == 1
    assert total["costs"]["output"] == pytest.approx(0.0004 + 0.0008 + 0.00008)
    assert total["total_usd"] == pytest.approx(
        sum(c["cost_usd"] for c in body["provider_calls"])
    )


async def test_the_invocation_list_sums_tokens_by_type(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.h.agent()
    await env.invocation(agent, _hex("1"), path="agent_turn")
    await env.invocation(agent, _hex("2"), path="rule")
    await _record_detail_calls(env, agent, _hex("1"))
    # A row whose cache counts exceed its input: uncached input stays 0.
    await env.provider_call(agent.id, _hex("1"), cache_read=150)

    _, body = await _get(api, "/api/inspect/invocations")
    items = {i["id"]: i for i in body["invocations"]}
    one = items[_hex("1")]
    assert one["uncached_input_tokens"] == 920
    assert one["cache_read_tokens"] == 750
    assert one["cache_write_tokens"] == 100
    assert one["output_tokens"] == 50 + 100 + 10 + 0 + 5 + 10
    assert one["reasoning_tokens"] == 20
    two = items[_hex("2")]
    assert (two["uncached_input_tokens"], two["output_tokens"]) == (0, 0)


async def test_cost_has_token_types_by_day_agent_and_purpose(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.h.agent()
    await env.invocation(agent, _hex("1"), path="agent_turn")
    await _record_detail_calls(env, agent, _hex("1"))
    await env.provider_call(None, None, call_type="embedding")

    _, body = await _get(api, "/api/inspect/cost")
    assert body["total"]["uncached_input_tokens"] == 920 + 100
    assert body["total"]["reasoning_tokens"] == 20
    today = local_now().date().isoformat()
    rows = {(r["day"], r["agent_id"]): r for r in body["by_day_agent"]}
    assert set(rows) == {(today, agent.id), (today, None)}
    mine = rows[today, agent.id]
    assert (mine["uncached_input_tokens"], mine["cache_read_tokens"]) == (920, 600)
    assert (mine["cache_write_tokens"], mine["output_tokens"]) == (100, 165)
    purposes = {r["purpose"]: r["calls"] for r in body["by_purpose"]}
    assert purposes == {None: 1, "turn": 2, "summary": 1, "decision": 1, "recall": 1}


# ---------------------------------------------------------------- events


async def test_router_results_publish_invocation_events(env: Env) -> None:
    class Router:
        def __init__(self) -> None:
            self.results: list[Any] = []
            self.activity: list[Any] = []

        def add_result_listener(self, fn: Any) -> None:
            self.results.append(fn)

        def add_activity_listener(self, fn: Any) -> None:
            self.activity.append(fn)

    events = ChangeEvents()
    seen: list[ChangeEvent] = []
    events.subscribe(seen.append)
    router = Router()
    InspectComponent(events, router=router)  # type: ignore[arg-type]
    router.activity[0]("a" * 32, 1)
    router.results[0](InvocationResult(_hex("1"), "a" * 32, "ok", path="agent_turn"))
    assert [(e.topic, e.action, e.id) for e in seen] == [
        ("invocations", "activity", "a" * 32),
        ("invocations", "finished", _hex("1")),
    ]
    assert seen[1].data == {"agent_id": "a" * 32, "status": "ok", "path": "agent_turn"}


# ---------------------------------------------------------------- safety


async def test_no_route_returns_a_secret(env: Env, api: TestClient[Any, Any]) -> None:
    """A secret that leaks into a record never reaches the UI."""
    agent = await env.h.agent()
    leak = f"key {API_KEY} secret {env.link_secret}"
    await env.invocation(agent, _hex("1"), request={"data": {"note": leak}})
    await env.sql("UPDATE invocations SET error = ? WHERE id = ?", leak, _hex("1"))
    # A result whose secret crosses the preview cut.
    await env.invocation(agent, _hex("2"), result="x" * 150 + API_KEY)
    await env.invocation(agent, _hex("3"), result=None, status="error")
    await env.sql(
        "UPDATE invocations SET error = ? WHERE id = ?",
        f"approve {ACTION_ID} now",
        _hex("3"),
    )
    await env.provider_call(agent.id, _hex("1"))
    await env.sql("UPDATE provider_calls SET error = ?", leak)
    await env.tools.executor().execute(
        ToolContext(agent, invocation_id=_hex("1")),
        "ha.get_state",
        {"entity_id": leak},
    )
    paths = [
        "/api/inspect/invocations",
        f"/api/inspect/invocations?q={API_KEY}",
        "/api/inspect/invocations/summary",
        f"/api/inspect/invocations/{_hex('1')}",
        "/api/inspect/audit",
        "/api/inspect/triggers",
        "/api/inspect/cost",
        f"/api/inspect/agents/{agent.id}/permissions",
    ]
    for path in paths:
        resp = await api.get(path)
        text = await resp.text()
        assert resp.status == 200, path
        assert API_KEY not in text, path
        assert env.link_secret not in text, path
        assert API_KEY[:20] not in text, path
    _, body = await _get(api, "/api/inspect/invocations")
    previews = {i["id"]: i["result_preview"] for i in body["invocations"]}
    assert previews[_hex("2")] == "x" * 150 + "[redacted]"
    assert previews[_hex("3")] == "approve [redacted] now"
    _, body = await _get(api, f"/api/inspect/invocations/{_hex('1')}")
    assert body["invocation"]["error"] == "key [redacted] secret [redacted]"
    assert body["provider_calls"][0]["error"] == "key [redacted] secret [redacted]"
    assert "[redacted]" in json.dumps(body["audit"])


async def test_the_real_router_publishes_invocation_events(env: Env) -> None:
    class Turns:
        class History:
            async def get(self, turn_id: str) -> None:
                return None

        history = History()

        async def run_turn(self, agent: Agent, turn: Any, **_: Any) -> TurnResult:
            return TurnResult(turn_id=f"t-{turn.invocation_id}", status="ok", result=1)

    events = ChangeEvents()
    seen: list[ChangeEvent] = []
    events.subscribe(seen.append)
    router = make_router(Turns(), tools=env.tools)
    InspectComponent(events, router=router)
    config = Config(ha_url=env.h.ha.url, ha_token=env.h.ha.token, data_dir=env.data_dir)
    await router.start(AppContext(config, env.h.db, env.h.client, env.h.states, "i"))
    try:
        agent = await env.h.agent()
        result = await router.invoke(InvocationRequest(agent.id, "invoke"))
        assert result.status == "ok"
        await wait_until(lambda: any(e.action == "finished" for e in seen))
    finally:
        await router.stop()
    finished = [e for e in seen if e.action == "finished"]
    assert [(e.topic, e.id) for e in finished] == [
        ("invocations", result.invocation_id)
    ]
    activity = [e for e in seen if e.action == "activity"]
    assert [e.data for e in activity] == [{"running": 1}, {"running": 0}]
    assert all(e.id == agent.id for e in activity)


async def test_routes_answer_503_before_start(tmp_path: Path) -> None:
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(InspectComponent().routes())
    async with TestClient(TestServer(http.make_app())) as client:
        for path in (
            "/api/inspect/invocations",
            "/api/inspect/cost",
            f"/api/inspect/agents/{_hex('a')}/permissions",
        ):
            resp = await client.get(path)
            assert resp.status == 503
