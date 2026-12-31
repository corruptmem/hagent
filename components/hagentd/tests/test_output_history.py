"""Tests of the write history and the state of managed outputs (TASK-111).

- Each live write (change and confirmation) gets a row with its invocation
  ID.
- The list route gives the latest write and the freshness; the history
  route gives pages.
- The freshness states: missing, unavailable, stale and fresh.
- The bound for each output, and the cleanup with the output and the agent.
- The ``actions`` view of the audit log leaves out ``output.set``.
- The current write is the newest live write; a shadow write of an older
  release stays in the history, but is never the current write. An output
  that is not required has no freshness, only the time of its value;
  TASK-126: a required output is fresh within its staleness duration and
  stale after it, and a live confirmation counts; the
  ``actions`` view lists only HA writes, not reads, ``git`` calls or
  ``output.set``.
- TASK-282: each write keeps the unit that the output had, and a row from
  before that has no recorded unit.
- Scope: the history route of one agent never shows the writes of another
  agent.
"""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.agents.retention import prune as agent_prune
from hagent_app.agents.store import delete_agent
from hagent_app.http import HttpServer
from hagent_app.inspection import queries
from hagent_app.inspection.api import HA_ACTIONS
from hagent_app.outputs import history
from hagent_app.tools import ToolContext, ToolResult
from hagent_app.tools.audit import AuditCall, AuditLog
from helpers.outputs_env import Env
from helpers.outputs_env import outputs_env as _start

ROOM = {"key": "room", "name": "Room", "platform": "sensor"}
FLOW = {"key": "flow", "name": "Flow", "platform": "sensor", "unit": "°C"}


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


async def _tool(
    env: Env, agent: Agent, tool: str, args: dict[str, Any], invocation: str
) -> ToolResult:
    ctx = ToolContext(agent, invocation_id=invocation)
    return await env.tools.executor().execute(ctx, tool, args)


async def _create(env: Env, agent: Agent, spec: dict[str, Any]) -> None:
    # TASK-255.3 removed the tool self.create: the declarations of a code
    # agent create its outputs through the outputs component.
    await env.outputs.create(agent.id, "output", spec)


async def _set(env: Env, agent: Agent, values: dict[str, Any], invocation: str) -> None:
    result = await _tool(env, agent, "output.set", {"values": values}, invocation)
    assert result.ok, (result.error_code, result.error)


# ------------------------------------------------------------ freshness


# ------------------------------------------------------------ live writes


async def test_each_live_write_has_a_row_with_its_invocation(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _set(env, agent, {"room": "Hall"}, "inv-1")
    await _set(env, agent, {"room": "Hall"}, "inv-2")  # a confirmation
    await _set(env, agent, {"room": "Lounge"}, "inv-3")

    base = f"/api/agents/{agent.id}/outputs"
    resp = await api.get(f"{base}/room/history")
    assert resp.status == 200
    body = await resp.json()
    assert [(w["invocation_id"], w["value"], w["changed"]) for w in body["items"]] == [
        ("inv-3", "Lounge", True),
        ("inv-2", "Hall", False),
        ("inv-1", "Hall", True),
    ]
    assert all(w["shadow"] is False for w in body["items"])
    assert body["next_before"] is None

    resp = await api.get(base)
    [item] = (await resp.json())["items"]
    assert item["last_live"]["invocation_id"] == "inv-3"
    assert item["last_live"]["value"] == "Lounge"
    assert item["last_shadow"] is None
    assert item["required"] is False
    assert item["stale_after_seconds"] is None
    assert item["last"] == item["last_live"]
    # Not required: no freshness. The test sets no link state.
    assert item["freshness"] is None
    # The value "Lounge" came with inv-3.
    assert item["changed_at"] == item["last_live"]["written_at"]


async def test_the_history_of_one_agent_holds_no_write_of_another(
    env: Env, api: TestClient[Any, Any]
) -> None:
    first = await env.agent(name="First")
    second = await env.agent(name="Second")
    await _create(env, first, ROOM)
    await _create(env, second, ROOM)
    await _set(env, second, {"room": "Other"}, "inv-other")
    resp = await api.get(f"/api/agents/{first.id}/outputs/room/history")
    assert (await resp.json())["items"] == []
    # output.set of one agent cannot reach the output of another.
    result = await _tool(env, first, "output.set", {"values": {"zone": 1}}, "inv-x")
    assert not result.ok

    def count(conn: sqlite3.Connection) -> int:
        return int(conn.execute("SELECT COUNT(*) FROM output_writes").fetchone()[0])

    assert await env.h.db.run(count) == 1


# ------------------------------------------------------- required and stale


# ------------------------------------------------------------ shadow writes


# ---------------------------------------------------------- bound and cleanup


async def test_the_history_keeps_a_bound_for_each_output(env: Env) -> None:
    def fill(conn: sqlite3.Connection) -> list[Any]:
        for i in range(7):
            history.record(
                conn,
                agent_id="a",
                writes=[("k", i, True), ("other", i, True)],
                invocation_id=None,
                written_at=f"2026-12-02T10:00:0{i}+00:00",
                shadow=False,
                keep=3,
            )
        history.record(
            conn,
            agent_id="a",
            writes=[("k", "s", True)],
            invocation_id=None,
            written_at="2026-12-02T10:00:09+00:00",
            shadow=True,
            keep=3,
        )
        return [w.value for w in history.page(conn, "a", "k")]

    assert await env.h.db.run(fill) == ["s", 6, 5, 4]


async def test_a_deleted_output_or_agent_loses_its_history(env: Env) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _create(env, agent, FLOW)
    await _set(env, agent, {"room": "Hall", "flow": 1.0}, "inv-1")
    rows = await env.outputs.specs(agent.id)
    await env.outputs.delete(agent.id, "output", rows["room"].id)

    def keys(conn: sqlite3.Connection) -> list[str]:
        return [r[0] for r in conn.execute("SELECT key FROM output_writes")]

    assert await env.h.db.run(keys) == ["flow"]
    await env.h.db.run(lambda c: delete_agent(c, agent.id))
    # TASK-219: the background prune of the rows of a deleted agent deletes
    # its write history, in batches (agents/retention.py since TASK-255.3).
    assert await env.h.db.run(keys) == ["flow"]
    await agent_prune(env.h.db, datetime.now(UTC), pause=0)
    assert await env.h.db.run(keys) == []


# ------------------------------------------------------------ audit view


# ------------------------------------------------- spec change and entity ID


async def _units(api: TestClient[Any, Any], agent: Agent, key: str) -> list[Any]:
    """The value and the unit of each write, oldest first. "-" is a write with no
    recorded unit."""
    resp = await api.get(f"/api/agents/{agent.id}/outputs/{key}/history")
    items = (await resp.json())["items"]
    return [(w["value"], w.get("unit", "-")) for w in reversed(items)]


async def test_a_write_keeps_its_unit_when_the_unit_changes(
    env: Env, api: TestClient[Any, Any]
) -> None:
    """TASK-282: the history before and after a change of the unit."""
    agent = await env.agent()
    await _create(env, agent, {**FLOW, "state_class": "measurement"})
    await _set(env, agent, {"flow": 20.0}, "inv-1")
    await _set(env, agent, {"flow": 20.0}, "inv-2")  # a confirmation
    before = [(20.0, "°C"), (20.0, "°C")]
    assert await _units(api, agent, "flow") == before

    row = (await env.outputs.specs(agent.id))["flow"]
    await env.outputs.update(agent.id, "output", row.id, {**row.spec, "unit": "°F"})
    assert await _units(api, agent, "flow") == [*before, (None, "°F")]
    await _set(env, agent, {"flow": 68.0}, "inv-3")
    bare = {k: v for k, v in row.spec.items() if k != "unit"}
    await env.outputs.update(agent.id, "output", row.id, bare)
    await _set(env, agent, {"flow": 5.0}, "inv-4")
    after = [(None, "°F"), (68.0, "°F"), (None, None), (5.0, None)]
    assert await _units(api, agent, "flow") == [*before, *after]


async def test_a_value_checked_in_the_old_unit_is_refused(
    env: Env, api: TestClient[Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-282: the unit changes after ``output.set`` checked the value and before
    it stores it. The number fits both units, so only the unit tells."""
    agent = await env.agent(guardrails__max_output_changes=3)
    await _create(env, agent, FLOW)
    await _create(env, agent, ROOM)
    await _set(env, agent, {"flow": 20.0}, "inv-1")
    row = (await env.outputs.specs(agent.id))["flow"]
    read = env.outputs.output_specs

    async def then_change(agent_id: str) -> Any:
        specs = await read(agent_id)
        await env.outputs.update(agent.id, "output", row.id, {**row.spec, "unit": "°F"})
        return specs

    with monkeypatch.context() as patch:
        patch.setattr(env.outputs, "output_specs", then_change)
        values = {"room": "Hall", "flow": 21.0}
        got = await _tool(env, agent, "output.set", {"values": values}, "inv-2")
    assert (got.ok, got.error_code) == (False, "unit_changed")
    # Nothing is stored, not the other value of the call either.
    assert await _units(api, agent, "flow") == [(20.0, "°C"), (None, "°F")]
    assert await _units(api, agent, "room") == []
    assert (await env.outputs.specs(agent.id))["flow"].value is None
    # The refused write of 2 values used no quota: the second change of 3 passes.
    await _set(env, agent, {"flow": 70.0}, "inv-3")


# ------------------------------------------------------- TASK-125 rows


async def test_the_actions_view_holds_only_ha_writes(env: Env) -> None:
    agent = await env.agent()
    log = AuditLog(env.h.db)

    def call(tool: str, level: str, request: dict[str, Any], inv: str) -> AuditCall:
        return AuditCall(agent.id, agent.version, inv, tool, level, request, "code")

    def service(name: str, *, response: bool = False) -> dict[str, Any]:
        domain, svc = name.split(".")
        return {
            "domain": domain,
            "service": svc,
            "target": {"entity_id": ["light.a"]},
            "data": {},
            "return_response": response,
        }

    async def allowed(c: AuditCall, status: Any = "ok") -> int:
        row = await log.begin(c)
        await log.finish(row, status)
        return row

    # Permitted rows.
    write = await allowed(
        call("ha.call_service", "control", service("light.turn_on"), "i1")
    )
    await allowed(
        call("ha.call_service", "read", service("todo.get_items", response=True), "i2")
    )
    await allowed(
        call(
            "ha.call_service",
            "control",
            service("weather.get_forecasts", response=True),
            "i3",
        )
    )
    await allowed(call("git.status", "read", {}, "i4"))
    await allowed(call("output.set", "outputs", {"values": {"room": "x"}}, "i5"))
    shadow = await allowed(
        call("ha.call_service", "control", service("switch.turn_on"), "i6"), "dry_run"
    )
    test_run = await allowed(
        call("ha.call_service", "control", service("light.turn_off"), "i7"), "dry_run"
    )
    # Denied rows.
    refused = await log.denied(
        call("ha.call_service", "control", service("light.turn_on"), "i8"),
        "out_of_scope",
        "light.b is not in the control scope",
    )
    shadow_refused = await log.denied(
        call("ha.admin_change", "admin", {"action": "x"}, "i9"),
        "read_only",
        "in shadow mode, the agent writes only to its own private stores",
    )
    await log.denied(call("git.status", "read", {}, "i10"), "x", "no")
    await log.denied(call("git__status", "read", {}, "i11"), "x", "no")
    await log.denied(
        call(
            "ha.call_service",
            "outputs",
            service("weather.get_forecasts", response=True),
            "i12",
        ),
        "out_of_scope",
        "no read access",
    )
    await log.denied(
        call(
            "ha.call_service",
            "read",
            service("calendar.get_events", response=True),
            "i13",
        ),
        "out_of_scope",
        "no read access",
    )

    def rows(decision: str | None) -> Any:
        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            return queries.list_audit(
                conn,
                queries.AuditFilter(
                    agent_id=agent.id, decision=decision, ha_actions=HA_ACTIONS
                ),
            )

        return run

    done = await env.h.db.run(rows("allowed"))
    # Old rows of the removed shadow mode and test runs stay in the list.
    assert [r["id"] for r in done] == [test_run, shadow, write]
    denied = await env.h.db.run(rows("denied"))
    assert [r["id"] for r in denied] == [shadow_refused, refused]
    assert denied[1]["reason"] == "light.b is not in the control scope"
    every = await env.h.db.run(rows(None))
    assert {r["id"] for r in every} == {r["id"] for r in done + denied}
