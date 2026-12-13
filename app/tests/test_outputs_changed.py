"""Tests of the HA entities that an agent changed (TASK-245).

- The list groups the change rows of one agent by target: an entity ID
  (string or list), ``all``, an area of the admin path, the data
  ``entity_id``, and a call without a target.
- Reads, ``output.set``, denied calls and test dry runs do not count. A
  shadow write counts as would change. A pending call shows as pending.
- The window and the paging bounds of the list and of the history.
- The parser of the record writes of the testing switch (design-machine
  20.6): a full value, a cut value and an unknown shape (skipped, counted).
- Isolation: the list and the history of one agent never show the calls
  of another agent, also for the same entity.
- The list query uses the partial index ``tool_audit_ha_change``.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.http import HttpServer
from hagent_app.inspection.api import HA_ACTION_TOOLS
from hagent_app.outputs import changed, history
from hagent_app.tools import ToolContext
from hagent_app.tools.audit import AuditCall, AuditLog
from hagent_app.tools.base import ShadowEntry
from hagent_app.tools.scope import READ_ALLOWLIST
from hagent_app.tools.shadow import insert as shadow_insert
from test_backtest import Env, _start
from yarl import URL

RECORD = {"key": "new_service_calls", "name": "Service calls", "platform": "sensor"}


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with _start(tmp_path) as value:
        yield value


@pytest.fixture
async def api(env: Env) -> AsyncIterator[TestClient[Any, Any]]:
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(env.outputs.routes())
    async with TestClient(TestServer(http.make_app())) as client:
        yield client


def _service(
    domain: str,
    service: str,
    target: Any = None,
    data: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "domain": domain,
        "service": service,
        "target": target,
        "data": data or {},
        "return_response": False,
        **extra,
    }


async def _row(  # noqa: PLR0913 - one argument for each part of a row
    env: Env,
    agent: Agent,
    request: Any,
    *,
    tool: str = "ha.call_service",
    level: str = "control",
    status: str | None = "ok",
    at: datetime | None = None,
    origin: str | None = None,
    invocation: str = "inv-1",
    context_id: str | None = "ctx-1",
) -> int:
    audit = AuditLog(env.h.db)
    call = AuditCall(agent.id, agent.version, invocation, tool, level, request, origin)
    row_id = await audit.begin(call)
    if status is not None:
        await audit.finish(row_id, status, context_id=context_id)  # type: ignore[arg-type]
    if at is not None:
        stamp = at.isoformat()
        await env.h.db.run(
            lambda c: c.execute(
                "UPDATE tool_audit SET created_at = ? WHERE id = ?", (stamp, row_id)
            )
        )
    return row_id


async def _list(api: TestClient[Any, Any], agent: Agent, **params: str) -> Any:
    resp = await api.get(f"/api/agents/{agent.id}/outputs/changed", params=params)
    assert resp.status == 200, await resp.text()
    return await resp.json()


async def _history(
    api: TestClient[Any, Any], agent: Agent, target: str, **params: str
) -> Any:
    url = f"/api/agents/{agent.id}/outputs/changed/calls"
    resp = await api.get(url, params={"target": target, **params})
    assert resp.status == 200, await resp.text()
    return await resp.json()


def test_the_change_tools_are_the_ha_action_tools() -> None:
    # The partial index names these tools literally.
    assert changed.CHANGE_TOOLS == HA_ACTION_TOOLS
    assert changed.READ_SERVICES == READ_ALLOWLIST


def test_the_targets_of_a_call() -> None:
    targets = changed.call_targets
    assert targets(
        "ha.call_service", _service("light", "turn_on", {"entity_id": "light.a"})
    ) == ("light.a",)
    assert targets(
        "ha.call_service",
        _service("light", "turn_on", {"entity_id": ["light.a", "light.b"]}),
    ) == ("light.a", "light.b")
    assert targets(
        "ha.call_service", _service("light", "turn_off", {"entity_id": "all"})
    ) == ("all",)
    assert targets(
        "ha.call_service", _service("light", "turn_on", {"area_id": ["kitchen"]})
    ) == ("area:kitchen",)
    assert targets(
        "ha.call_service", _service("scene", "turn_on", None, {"entity_id": "scene.x"})
    ) == ("scene.x",)
    assert targets("ha.call_service", _service("notify", "notify")) == (
        "service:notify.notify",
    )
    assert targets(
        "ha.admin_change",
        {"type": "config/entity_registry/update", "entity_id": "light.a"},
    ) == ("light.a",)
    assert targets("ha.admin_change", {"type": "lovelace/config/save"}) == (
        "command:lovelace/config/save",
    )
    assert changed.target_kind("area:kitchen") == "area"
    assert changed.target_kind("light.a") == "entity"
    assert changed.target_kind("all") == "all"


def test_the_data_summary_is_short_text() -> None:
    summary = changed.data_summary(
        {"entity_id": "light.a", "brightness": 40, "rgb_color": [1, 2, 3], "x": {}}
    )
    assert summary == "brightness 40, rgb_color 1/2/3, x …"
    assert len(changed.data_summary({"t": "a" * 500})) == changed.SUMMARY_CHARS


async def test_the_list_groups_the_changes_by_target(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.agent()
    now = datetime.now(UTC)
    await _row(
        env,
        agent,
        _service(
            "light",
            "turn_on",
            {"entity_id": ["light.a", "light.b"]},
            {"brightness": 40},
        ),
        at=now - timedelta(hours=3),
    )
    await _row(
        env,
        agent,
        _service("light", "turn_off", {"entity_id": "light.a"}),
        at=now - timedelta(hours=1),
        status="error",
    )
    await _row(
        env,
        agent,
        _service("climate", "set_temperature", {"entity_id": "climate.x"}),
        status=None,
    )
    await _row(
        env, agent, _service("light", "turn_on", {"area_id": "kitchen"}), level="admin"
    )
    # Not changes: a read, output.set, a denied call, a test dry run.
    await _row(
        env,
        agent,
        _service(
            "weather", "get_forecasts", {"entity_id": "weather.h"}, return_response=True
        ),
        level="read",
    )
    await _row(env, agent, {"values": {"flow": 1}}, tool="output.set", level="outputs")
    await AuditLog(env.h.db).denied(
        AuditCall(
            agent.id,
            agent.version,
            "inv-d",
            "ha.call_service",
            "control",
            _service("light", "turn_on", {"entity_id": "light.d"}),
        ),
        "out_of_scope",
        "no",
    )
    await _row(
        env,
        agent,
        _service("light", "turn_on", {"entity_id": "light.t"}),
        status="dry_run",
    )

    body = await _list(api, agent)
    by_target = {i["target"]: i for i in body["items"]}
    assert set(by_target) == {"light.a", "light.b", "climate.x", "area:kitchen"}
    light_a = by_target["light.a"]
    assert light_a["count"] == 2
    assert light_a["last_service"] == "light.turn_off"
    assert light_a["last_status"] == "error"
    assert light_a["kind"] == "entity"
    assert light_a["entity_id"] == "light.a"
    assert light_a["would_change"] is False
    assert by_target["climate.x"]["last_status"] == "pending"
    assert by_target["area:kitchen"]["kind"] == "area"
    assert by_target["area:kitchen"]["entity_id"] is None
    assert body["total"] == 4
    assert body["truncated"] is False
    assert body["skipped"] == 0
    # Newest first.
    assert [i["target"] for i in body["items"]][-1] == "light.b"


async def test_a_shadow_write_would_change(env: Env, api: TestClient[Any, Any]) -> None:
    agent = await env.agent()
    request = _service("switch", "turn_on", {"entity_id": "switch.pump"})
    row_id = await _row(env, agent, request, status="dry_run", invocation="inv-s")
    entry = ShadowEntry(kind="ha_write", target="switch.turn_on", arguments=request)
    await env.h.db.run(
        lambda c: shadow_insert(
            c,
            agent_id=agent.id,
            invocation_id="inv-s",
            tool="ha.call_service",
            entries=[entry],
            audit_id=row_id,
        )
    )
    body = await _list(api, agent)
    [item] = body["items"]
    assert item["target"] == "switch.pump"
    assert item["would_change"] is True
    assert item["would_change_count"] == 1
    page = await _history(api, agent, "switch.pump")
    assert page["items"][0]["would_change"] is True


async def test_the_window_bounds_the_list(env: Env, api: TestClient[Any, Any]) -> None:
    agent = await env.agent()
    now = datetime.now(UTC)
    await _row(
        env,
        agent,
        _service("light", "turn_on", {"entity_id": "light.old"}),
        at=now - timedelta(days=10),
    )
    await _row(
        env,
        agent,
        _service("light", "turn_on", {"entity_id": "light.new"}),
        at=now - timedelta(days=1),
    )
    body = await _list(api, agent)
    assert [i["target"] for i in body["items"]] == ["light.new"]
    assert body["days"] == changed.DEFAULT_DAYS
    body = await _list(api, agent, days="30")
    assert [i["target"] for i in body["items"]] == ["light.new", "light.old"]
    for bad in (
        {"days": "0"},
        {"days": "91"},
        {"limit": "0"},
        {"offset": "-1"},
        {"days": "x"},
    ):
        resp = await api.get(f"/api/agents/{agent.id}/outputs/changed", params=bad)
        assert resp.status == 400
    resp = await api.get(f"/api/agents/{'0' * 32}/outputs/changed")
    assert resp.status == 404


async def test_the_list_comes_in_pages(env: Env, api: TestClient[Any, Any]) -> None:
    agent = await env.agent()
    now = datetime.now(UTC)
    for i in range(5):
        await _row(
            env,
            agent,
            _service("light", "turn_on", {"entity_id": f"light.l{i}"}),
            at=now - timedelta(minutes=10 - i),
        )
    first = await _list(api, agent, limit="2")
    assert [i["target"] for i in first["items"]] == ["light.l4", "light.l3"]
    assert first["next_offset"] == 2
    assert first["total"] == 5
    last = await _list(api, agent, limit="2", offset="4")
    assert [i["target"] for i in last["items"]] == ["light.l0"]
    assert last["next_offset"] is None


async def test_the_history_comes_in_pages(env: Env, api: TestClient[Any, Any]) -> None:
    agent = await env.agent()
    for i in range(5):
        await _row(
            env,
            agent,
            _service("light", "turn_on", {"entity_id": "light.a"}, {"brightness": i}),
            context_id=f"ctx-{i}",
        )
        # A row of another entity whose request holds the same text.
        await _row(env, agent, _service("light", "turn_on", {"entity_id": "light.ab"}))
    first = await _history(api, agent, "light.a", limit="2")
    assert [w["summary"] for w in first["items"]] == ["brightness 4", "brightness 3"]
    assert first["items"][0]["context_id"] == "ctx-4"
    assert first["items"][0]["service"] == "light.turn_on"
    second = await _history(
        api, agent, "light.a", limit="2", before=str(first["next_before"])
    )
    assert [w["summary"] for w in second["items"]] == ["brightness 2", "brightness 1"]
    last = await _history(
        api, agent, "light.a", limit="2", before=str(second["next_before"])
    )
    assert [w["summary"] for w in last["items"]] == ["brightness 0"]
    assert last["next_before"] is None
    url = f"/api/agents/{agent.id}/outputs/changed/calls"
    for target in ("", "x" * 256):
        resp = await api.get(url, params={"target": target})
        assert resp.status == 400
    for bad in ({"limit": "0"}, {"before": "x"}, {"source": "other"}):
        resp = await api.get(url, params={"target": "light.a", **bad})
        assert resp.status == 400
    resp = await api.get(url)
    assert resp.status == 400
    resp = await api.get(
        f"/api/agents/{'0' * 32}/outputs/changed/calls", params={"target": "light.a"}
    )
    assert resp.status == 404


async def test_another_agents_calls_never_appear(
    env: Env, api: TestClient[Any, Any]
) -> None:
    first = await env.agent(name="First")
    second = await env.agent(name="Second")
    request = _service("light", "turn_on", {"entity_id": "light.shared"})
    await _row(env, second, request)
    await _row(env, second, _service("light", "turn_on", {"entity_id": "light.other"}))
    await _create_record(env, second)
    await _record(env, second, _entry("switch", "turn_on", ["switch.other"], 1))
    body = await _list(api, first)
    assert body["items"] == []
    page = await _history(api, first, "light.shared")
    assert page["items"] == []
    page = await _history(api, first, "switch.other", source="testing")
    assert page["items"] == []
    await _row(env, first, request)
    body = await _list(api, first)
    assert [(i["target"], i["count"]) for i in body["items"]] == [("light.shared", 1)]


# ---------------------------------------------------------- record writes


def _entry(
    domain: str, service: str, entities: list[str], seq: int, **data: Any
) -> tuple[str, dict[str, Any]]:
    state = f"{domain}.{service} " + ",".join(entities)
    return state, {
        "domain": domain,
        "service": service,
        "target": json.dumps({"entity_id": entities}),
        "data": json.dumps(data),
        "invocation_id": "a" * 32,
        "seq": seq,
        "at": f"2026-12-13T10:00:{seq:02d}+00:00",
    }


async def _create_record(env: Env, agent: Agent) -> None:
    ctx = ToolContext(agent, invocation_id="inv-setup")
    result = await env.tools.executor().execute(
        ctx, "self.create", {"kind": "output", "spec": RECORD}
    )
    assert result.ok, (result.error_code, result.error)


async def _record(
    env: Env,
    agent: Agent,
    value: tuple[Any, dict[str, Any]],
    at: datetime | None = None,
) -> None:
    stamp = (at or datetime.now(UTC)).isoformat()

    def run(conn: sqlite3.Connection) -> None:
        history.record(
            conn,
            agent_id=agent.id,
            writes=[(RECORD["key"], value[0], True, value[1])],
            invocation_id=None,
            written_at=stamp,
            shadow=False,
        )

    await env.h.db.run(run)


def test_the_parser_of_a_record_write() -> None:
    state, attrs = _entry("light", "turn_on", ["light.a", "light.b"], 3, brightness=40)
    write = history.Write(
        7, "x", "k", None, "2026-12-13T11:00:00+00:00", state, False, True, attrs
    )
    call = changed.parse_record(write)
    assert call is not None
    assert call.targets == ("light.a", "light.b")
    assert call.at == "2026-12-13T10:00:03+00:00"
    assert call.would_change is True
    assert call.truncated is False
    assert call.public()["summary"] == "brightness 40"

    # A cut value: the target does not parse, so the IDs come from the state.
    cut = dict(
        attrs, target='{"entity_id": ["light.a", "li', data='{"bri', truncated=True
    )
    state = "light.turn_on light.a,light.b,light.c…"
    write = history.Write(
        8, "x", "k", None, "2026-12-13T11:00:00+00:00", state, False, True, cut
    )
    call = changed.parse_record(write)
    assert call is not None
    assert call.targets == ("light.a", "light.b")
    assert call.truncated is True
    assert call.public()["summary"] == changed.CUT_DATA

    # Unknown shapes.
    for bad in (
        {"seq": 1},
        {"domain": "light", "service": 3, "seq": 1},
        {"domain": "", "service": "x"},
    ):
        write = history.Write(9, "x", "k", None, "t", "v", False, True, bad)
        assert changed.parse_record(write) is None


async def test_record_writes_would_change(env: Env, api: TestClient[Any, Any]) -> None:
    agent = await env.agent()
    await _create_record(env, agent)
    await _record(
        env,
        agent,
        _entry("climate", "set_temperature", ["climate.x"], 1, temperature=20),
    )
    # A value of another shape in the record output: skipped and counted.
    await _record(env, agent, ("odd", {"domain": "x", "seq": 2, "service": None}))
    await _record(
        env,
        agent,
        _entry("climate", "set_temperature", ["climate.x"], 3, temperature=21),
    )
    body = await _list(api, agent)
    [item] = body["items"]
    assert item["target"] == "climate.x"
    assert item["source"] == "testing"
    assert item["would_change"] is True
    assert item["count"] == 2
    assert item["last_status"] == "recorded"
    assert body["skipped"] == 1
    page = await _history(api, agent, "climate.x", source="testing", limit="1")
    assert [w["summary"] for w in page["items"]] == ["temperature 21"]
    assert page["items"][0]["would_change"] is True
    page = await _history(
        api,
        agent,
        "climate.x",
        source="testing",
        limit="1",
        before=str(page["next_before"]),
    )
    assert [w["summary"] for w in page["items"]] == ["temperature 20"]
    assert page["next_before"] is None
    # The audit source holds no row of the record writes.
    page = await _history(api, agent, "climate.x")
    assert page["items"] == []


async def test_each_kind_of_target_has_a_history(
    env: Env, api: TestClient[Any, Any]
) -> None:
    # The browser encodes the target (encodeURIComponent): ":" and "/" too.
    agent = await env.agent()
    await _row(
        env, agent, _service("light", "turn_on", {"area_id": "kitchen"}), level="admin"
    )
    await _row(env, agent, _service("notify", "notify", None, {"message": "hi"}))
    await _row(env, agent, _service("light", "turn_off", {"entity_id": "all"}))
    await _row(
        env,
        agent,
        {"type": "lovelace/config/save", "config": {}},
        tool="ha.admin_change",
        level="admin",
    )
    body = await _list(api, agent)
    targets = {i["target"] for i in body["items"]}
    assert targets == {
        "area:kitchen",
        "service:notify.notify",
        "all",
        "command:lovelace/config/save",
    }
    for target in targets:
        path = f"/api/agents/{agent.id}/outputs/changed/calls"
        url = URL(f"{path}?target={quote(target, safe='')}", encoded=True)
        resp = await api.get(url)
        assert resp.status == 200, target
        items = (await resp.json())["items"]
        assert len(items) == 1, target
        assert target in items[0]["targets"]


async def test_an_output_named_changed_keeps_its_routes(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.agent()
    ctx = ToolContext(agent, invocation_id="inv-setup")
    spec = {"key": "changed", "name": "Changed", "platform": "sensor"}
    result = await env.tools.executor().execute(
        ctx, "self.create", {"kind": "output", "spec": spec}
    )
    assert result.ok, (result.error_code, result.error)
    resp = await api.get(f"/api/agents/{agent.id}/outputs/changed/history")
    assert resp.status == 200
    assert (await resp.json())["items"] == []
    resp = await api.delete(f"/api/agents/{agent.id}/outputs/changed")
    assert resp.status == 200
    assert (await resp.json()) == {"deleted": "changed"}


async def test_the_list_uses_the_partial_index(env: Env) -> None:
    agent = await env.agent()
    sql, args = changed._audit_sql(
        " AND created_at >= ? ORDER BY created_at DESC, id DESC"
    )

    def plan(conn: sqlite3.Connection) -> str:
        rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", [agent.id, *args, "2026"])
        return " ".join(str(r[-1]) for r in rows)

    assert "tool_audit_ha_change" in await env.h.db.run(plan)
