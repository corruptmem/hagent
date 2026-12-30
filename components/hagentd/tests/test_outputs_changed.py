"""Tests of the HA entities that an agent changed (TASK-245).

- The list groups the change rows of one agent by target: an entity ID
  (string or list), ``all``, an area of the admin path, the data
  ``entity_id``, and a call without a target.
- Reads, ``output.set``, denied calls and test dry runs do not count.
  A pending call shows as pending.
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
from hagent_app.agents.definition import READ_ALLOWLIST
from hagent_app.http import HttpServer
from hagent_app.inspection.api import HA_ACTION_TOOLS
from hagent_app.outputs import changed, history
from hagent_app.tools.audit import AuditCall, AuditLog
from helpers.outputs_env import Env
from helpers.outputs_env import outputs_env as _start
from helpers.sqlite_steps import count_jobs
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
    assert by_target["climate.x"]["last_status"] == "pending"
    assert by_target["area:kitchen"]["kind"] == "area"
    assert by_target["area:kitchen"]["entity_id"] is None
    assert body["total"] == 4
    assert body["truncated"] is False
    assert body["skipped"] == 0
    # Newest first.
    assert [i["target"] for i in body["items"]][-1] == "light.b"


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


# The list shows the changes of the last days only.
YESTERDAY = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()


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
        "at": f"{YESTERDAY}T10:00:{seq:02d}+00:00",
    }


async def _create_record(env: Env, agent: Agent) -> None:
    # TASK-255.3 removed the tool self.create.
    await env.outputs.create(agent.id, "output", RECORD)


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
        7, "x", "k", None, f"{YESTERDAY}T11:00:00+00:00", state, False, True, attrs
    )
    call = changed.parse_record(write)
    assert call is not None
    assert call.targets == ("light.a", "light.b")
    assert call.at == f"{YESTERDAY}T10:00:03+00:00"
    assert call.truncated is False
    assert call.public()["summary"] == "brightness 40"

    # A cut value: the target does not parse, so the IDs come from the state.
    cut = dict(
        attrs, target='{"entity_id": ["light.a", "li', data='{"bri', truncated=True
    )
    state = "light.turn_on light.a,light.b,light.c…"
    write = history.Write(
        8, "x", "k", None, f"{YESTERDAY}T11:00:00+00:00", state, False, True, cut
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
    assert item["count"] == 2
    assert item["last_status"] == "recorded"
    assert body["skipped"] == 1
    page = await _history(api, agent, "climate.x", source="testing", limit="1")
    assert [w["summary"] for w in page["items"]] == ["temperature 21"]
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


async def test_the_list_uses_the_partial_index(env: Env) -> None:
    agent = await env.agent()
    sql, args = changed._audit_sql(
        " AND created_at >= ? ORDER BY created_at DESC, id DESC"
    )

    def plan(conn: sqlite3.Connection) -> str:
        rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", [agent.id, *args, "2026"])
        return " ".join(str(r[-1]) for r in rows)

    assert "tool_audit_ha_change" in await env.h.db.run(plan)


# ------------------------------------------------------ bounds and secrets


async def _bulk(env: Env, agent: Agent, entity: str, count: int) -> list[int]:
    """``count`` change rows of ``entity``, one second apart, oldest first.
    Return their IDs."""
    start = datetime.now(UTC) - timedelta(days=1)
    request = json.dumps(
        _service("light", "turn_on", {"entity_id": entity}), sort_keys=True
    )

    def run(conn: sqlite3.Connection) -> list[int]:
        ids = []
        for i in range(count):
            cur = conn.execute(
                "INSERT INTO tool_audit (created_at, finished_at, agent_id,"
                " agent_version, invocation_id, tool, level, request, decision,"
                " status) VALUES (?, ?, ?, ?, 'inv-1', 'ha.call_service',"
                " 'control', ?, 'allowed', 'ok')",
                (
                    (start + timedelta(seconds=i)).isoformat(),
                    (start + timedelta(seconds=i)).isoformat(),
                    agent.id,
                    agent.version,
                    request,
                ),
            )
            ids.append(int(cur.lastrowid or 0))
        return ids

    return await env.h.db.run(run)


def _steps(conn: sqlite3.Connection, agent: Agent, target: str) -> tuple[Any, int]:
    """The result of ``audit_history`` and the count of SQLite VM steps (in
    units of 100) that it took."""
    steps = 0

    def count() -> int:
        nonlocal steps
        steps += 1
        return 0

    conn.set_progress_handler(count, 100)
    try:
        result = changed.audit_history(conn, agent.id, target, limit=10)
    finally:
        conn.set_progress_handler(None, 0)
    return result, steps


async def test_the_history_reads_a_bounded_number_of_rows(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The quoted probe does not match a longer ID, and the index gives the
    # order, so SQLite sorts nothing.
    assert changed._probe("light.l3") == '"light.l3"'
    assert changed._probe("service:light.turn_on") == '"turn_on"'
    assert changed._probe("area:kitchen") == '"kitchen"'

    def plan(conn: sqlite3.Connection) -> str:
        sql = changed._history_sql(cursor=True)
        args = [*sorted(changed.READ_SERVICES), "p", "a", "t", 1, 10]
        rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", args)
        return " ".join(str(r[-1]) for r in rows)

    text = await env.h.db.run(plan)
    assert "tool_audit_ha_change" in text
    assert "TEMP B-TREE" not in text

    monkeypatch.setattr(changed, "MAX_SCAN", 50)
    small = await env.agent(name="Small")
    large = await env.agent(name="Large")
    # One call of the target, then many calls of near-match IDs.
    [old] = await _bulk(env, large, "light.l3", 1)
    await _bulk(env, small, "light.l30", 100)
    near = await _bulk(env, large, "light.l31", 2000)

    (items, next_before), small_steps = await env.h.db.run(
        lambda c: _steps(c, small, "light.l3")
    )
    assert items == []
    (items, next_before), large_steps = await env.h.db.run(
        lambda c: _steps(c, large, "light.l3")
    )
    # The page stops at the bound: the work does not grow with the table.
    assert items == []
    assert next_before == near[-50]
    assert large_steps < 2 * small_steps + 10

    # The pages go on from the bound and reach the old call.
    found: list[changed.Call] = []
    pages = 0
    while next_before is not None and not found:

        def page(
            conn: sqlite3.Connection, before: int = next_before
        ) -> tuple[list[changed.Call], int | None]:
            return changed.audit_history(
                conn, large.id, "light.l3", before=before, limit=10
            )

        found, next_before = await env.h.db.run(page)
        pages += 1
    assert [c.id for c in found] == [old]
    # 2001 rows: the first page read 50, so 1951 rows give 40 more pages.
    assert pages == 40


def _value(seq: int) -> tuple[str, bool, dict[str, Any]]:
    state, attrs = _entry("light", "turn_on", ["light.a"], seq % 60)
    return state, True, attrs


async def test_the_list_reads_each_record_write(
    env: Env, api: TestClient[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await env.agent()
    await _create_record(env, agent)
    stamp = datetime.now(UTC).isoformat()

    def run(conn: sqlite3.Connection) -> None:
        for i in range(1200):
            history.record(
                conn,
                agent_id=agent.id,
                writes=[(RECORD["key"], *_value(i))],
                invocation_id=None,
                written_at=stamp,
                shadow=False,
            )

    await env.h.db.run(run)
    body = await _list(api, agent)
    [item] = body["items"]
    assert item["count"] == 1200
    assert body["truncated"] is False
    monkeypatch.setattr(changed, "MAX_SCAN", 1000)
    body = await _list(api, agent)
    assert body["items"][0]["count"] == 1000
    assert body["truncated"] is True


def test_the_time_of_a_record_write() -> None:
    written = "2026-12-13T11:00:00+00:00"
    assert changed.record_time("2026-12-13T10:00:00+00:00", written) == (
        "2026-12-13T10:00:00+00:00"
    )
    # Another offset becomes UTC, so that the times sort as text.
    assert changed.record_time("2026-12-13T11:30:00+01:00", written) == (
        "2026-12-13T10:30:00+00:00"
    )
    # Not a time, not text, or after the write: the write time.
    for bad in ("x", "", None, 3, "2026-12-14T00:00:00+00:00"):
        assert changed.record_time(bad, written) == written
    state, attrs = _entry("light", "turn_on", ["light.a"], 1)
    write = history.Write(
        1, "x", "k", None, written, state, False, True, dict(attrs, at="x")
    )
    call = changed.parse_record(write)
    assert call is not None
    assert call.at == written


@pytest.mark.parametrize(
    "at", ["x", "0001-01-01T00:00:00+23:59", "9999-12-31T23:59:59-23:59"]
)
async def test_a_record_time_that_is_not_a_time_shows_the_write_time(
    at: str, env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.agent()
    await _create_record(env, agent)
    state, attrs = _entry("light", "turn_on", ["light.a"], 1)
    stamp = datetime.now(UTC)
    await _record(env, agent, (state, dict(attrs, at=at)), stamp)
    body = await _list(api, agent)
    [item] = body["items"]
    assert datetime.fromisoformat(item["last_at"]) == stamp
    page = await _history(api, agent, "light.a", source="testing")
    assert datetime.fromisoformat(page["items"][0]["at"]) == stamp


def test_the_summary_leaves_out_secrets() -> None:
    data = {
        "code": "1234",
        "brightness": 40,
        "access_token": "abc",
        "PIN": 9,
        "user-password": "x",
        "api_key": "k",
        "message": "HAGENT_ACCEPT_" + "a" * 32,
    }
    assert changed.data_summary(data) == "brightness 40, message [redacted]"
    for key in ("code", "pin", "token", "secret", "key", "Password", "auth_token"):
        assert changed.secret_key(key), key
    for key in ("brightness", "keyboard", "temperature", "coder"):
        assert not changed.secret_key(key), key


async def test_the_routes_redact_secrets(env: Env, api: TestClient[Any, Any]) -> None:
    agent = await env.agent()
    action = "HAGENT_REJECT_" + "b" * 32
    row = await _row(
        env,
        agent,
        _service("lock", "unlock", {"entity_id": "lock.front"}, {"code": "1234"}),
        status=None,
    )
    await AuditLog(env.h.db).finish(row, "error", error=f"failed {action}")
    body = await _list(api, agent)
    [item] = body["items"]
    assert item["last_error"] == "failed [redacted]"
    page = await _history(api, agent, "lock.front")
    [entry] = page["items"]
    assert entry["summary"] == ""
    assert entry["error"] == "failed [redacted]"
    assert "1234" not in json.dumps(page)
    assert action not in json.dumps(body)


async def test_a_long_target_is_skipped(env: Env, api: TestClient[Any, Any]) -> None:
    agent = await env.agent()
    long = "light." + "x" * changed.MAX_TARGET
    await _row(
        env, agent, _service("light", "turn_on", {"entity_id": [long, "light.short"]})
    )
    body = await _list(api, agent)
    assert [i["target"] for i in body["items"]] == ["light.short"]
    assert body["skipped"] == 1


async def test_change_summary_keeps_target_count(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.agent()
    ids = [f"light.ceiling_panel_{i:05}" for i in range(12000)]
    await _row(
        env, agent, _service("light", "turn_on", {"entity_id": ids}, area_id="office")
    )
    [row] = await AuditLog(env.h.db).entries(agent.id)
    assert row.request["area_id"] == "office"
    assert row.request["target_count"] == len(ids)
    assert row.request["target"]["entity_id"][:2] == ids[:2]
    assert row.request["request_bytes"] > 256 * 1024
    assert len(row.request["sha256"]) == 64
    page = await _list(api, agent)
    assert page["items"][0]["last_target_count"] == len(ids)
    assert page["skipped"] + page["total"] == len(ids)
    assert (await _history(api, agent, ids[0]))["items"][0]["truncated"]


async def test_record_page_uses_one_budget(env: Env, api: TestClient[Any, Any]) -> None:
    agent = await env.agent()
    stamp = datetime.now(UTC).isoformat()

    def load(conn: sqlite3.Connection) -> None:
        state, _, attrs = _value(1)
        conn.executemany(
            "INSERT INTO managed_outputs(id,agent_id,key,spec,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?)",
            [
                (
                    str(n),
                    agent.id,
                    f"key{n}",
                    json.dumps(dict(RECORD, key=f"key{n}")),
                    stamp,
                    stamp,
                )
                for n in range(100)
            ],
        )
        conn.execute(
            """WITH RECURSIVE series(n) AS
        (VALUES(1) UNION ALL SELECT n+1 FROM series WHERE n<2000)
        INSERT INTO output_writes(agent_id,key,written_at,value,shadow,
        changed,attributes)
        SELECT agent_id,key,?,?,0,1,? FROM managed_outputs CROSS JOIN series
        WHERE agent_id=?""",
            (stamp, json.dumps(state), json.dumps(attrs), agent.id),
        )

    def page_steps(conn: sqlite3.Connection) -> int:
        # A page needs primary key lookups even when SQLite has no statistics.
        steps = 0

        def count() -> int:
            nonlocal steps
            steps += 100
            return 0

        conn.set_progress_handler(count, 100)
        try:
            rows = history.by_ids(conn, agent.id, list(range(1, 129)))
        finally:
            conn.set_progress_handler(None, 0)
        assert len(rows) == 128
        return steps

    await env.h.db.run(load)
    assert await env.h.db.run(page_steps) < 50_000
    with count_jobs() as jobs:
        body = await _list(api, agent)
    assert body["truncated"] and body["items"][0]["count"] == changed.MAX_SCAN
    # Each page of 128 writes takes about 16,000 steps.
    assert max(jobs) < 50_000, max(jobs)


@pytest.mark.parametrize("records", [1, 2000])
async def test_only_record_outputs_contribute_history(
    env: Env, monkeypatch: pytest.MonkeyPatch, records: int
) -> None:
    agent = await env.agent()
    now = datetime.now(UTC)
    stamp = now.isoformat()

    def load(conn: sqlite3.Connection) -> None:
        state, _, attrs = _value(1)
        conn.executemany(
            "INSERT INTO managed_outputs(id,agent_id,key,spec,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?)",
            [
                (
                    str(n),
                    agent.id,
                    f"key{n}",
                    json.dumps(dict(RECORD, key=f"key{n}")),
                    stamp,
                    stamp,
                )
                for n in range(101)
            ],
        )
        conn.execute(
            """WITH RECURSIVE series(n) AS
          (VALUES(1) UNION ALL SELECT n+1 FROM series WHERE n<2000)
          INSERT INTO output_writes(
            agent_id,key,written_at,value,shadow,changed,attributes)
          SELECT agent_id,key,?,?,0,1,CASE WHEN key='key0' THEN ? ELSE '{}' END
          FROM managed_outputs CROSS JOIN series
          WHERE agent_id=? AND (key!='key0' OR n<=?)""",
            (stamp, json.dumps(state), json.dumps(attrs), agent.id, records),
        )

    await env.h.db.run(load)
    decoded = 0
    original = history._row

    def counted(row: sqlite3.Row) -> history.Write:
        nonlocal decoded
        decoded += 1
        return original(row)

    monkeypatch.setattr(history, "_row", counted)
    body = await changed.changed(env.h.db, agent.id, now=now)
    assert body["items"][0]["count"] == records and not body["truncated"]
    assert decoded <= 101 + records
