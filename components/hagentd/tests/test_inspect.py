"""Tests of the inspect routes (task-19, design section 7.2)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.app import AppContext
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.http.events import ChangeEvent, ChangeEvents
from hagent_app.inspection import InspectComponent
from hagent_app.link.secret import load_or_create_secret
from hagent_app.machine.inspect_view import MachineTraceView
from hagent_app.providers.meter import local_now
from hagent_app.tools import ToolContext, ToolsComponent
from helpers.tools import Harness, harness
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
        tools = ToolsComponent()
        link_secret = load_or_create_secret(tmp_path)
        inspect = InspectComponent(
            events,
            tools=tools,
            secrets=lambda: [API_KEY, link_secret, "short"],
            time_zone=lambda: UTC,
            views=(MachineTraceView(),),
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


async def test_the_trace_route_shows_the_provider_calls(
    env: Env, api: TestClient[Any, Any]
) -> None:
    """TASK-101: the trace of an invocation has its provider calls and its
    cost."""
    agent = await env.h.agent()
    ident = _hex("7")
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
    status, body = await _get(api, f"/api/inspect/invocations/{ident}")
    assert status == 200, body
    assert body["invocation"]["id"] == ident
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


# ---------------------------------------------------------------- audit log


async def test_changes_view_lists_only_calls_that_change_ha(
    env: Env, api: TestClient[Any, Any]
) -> None:
    """A denied read is in "Changes to HA"; an allowed change is too. The
    test had a manage read until TASK-255.3 removed the manage tools; the
    next test covers the reads of code."""
    agent = await env.h.agent(
        tools__ha={"level": "control", "scope": {"entities": ["light.hall"]}},
    )
    ctx = ToolContext(agent, invocation_id="i1")
    executor = env.tools.executor()
    change = await executor.execute(ctx, "ha.call_service", HALL_ON)
    denied = await executor.execute(ctx, "ha.get_state", {"entity_id": "lock.front"})
    assert change.ok and not denied.ok

    _, body = await _get(api, "/api/inspect/audit")
    assert {e["tool"] for e in body["entries"]} == {
        "ha.call_service",
        "ha.get_state",
    }
    _, body = await _get(api, "/api/inspect/audit?view=changes")
    assert [e["tool"] for e in body["entries"]] == ["ha.get_state", "ha.call_service"]
    _, body = await _get(api, "/api/inspect/audit?view=changes&decision=allowed")
    assert [e["tool"] for e in body["entries"]] == ["ha.call_service"]
    _, body = await _get(api, "/api/inspect/audit?decision=allowed")
    assert [e["tool"] for e in body["entries"]] == ["ha.call_service"]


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


# ---------------------------------------------------------------- triggers


# ---------------------------------------------------------------- cost


# ---------------------------------------------------------------- token detail


# ---------------------------------------------------------------- events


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


async def test_permissions_subtract_exceptions(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.h.agent(
        tools__ha={
            "read": {"domains": ["light"], "except": {"entities": ["light.hall"]}},
            "control": {"all": True, "except": {"entities": ["light.kitchen"]}},
        }
    )
    status, body = await _get(api, f"/api/inspect/agents/{agent.id}/permissions")
    assert status == 200
    ha = body["ha"]
    for scope in (ha["read"], ha["control"]):
        assert not scope["all"]
        assert not scope["domains"]
        assert "light.hall" not in scope["entities"]
    assert "light.kitchen" in ha["read"]["entities"]
    assert "light.kitchen" not in ha["control"]["entities"]
