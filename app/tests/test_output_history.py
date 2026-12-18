"""Tests of the write history and the state of managed outputs (TASK-111).

- Each live write (change and confirmation) and each shadow write gets a
  row with its invocation ID.
- The list route gives the latest write and the freshness; the history
  route gives pages.
- The freshness states: missing, unavailable, stale and fresh.
- The bound for each output, and the cleanup with the output and the agent.
- The ``actions`` view of the audit log leaves out ``output.set``.
- TASK-150: the current write is the newest live write in both modes (a
  shadow agent sets its outputs for real); a shadow write from before
  TASK-150 stays in the history and counts for the staleness, but is never
  the current write; a mode switch does not change the count. An output
  that is not required has no freshness, only the time of its value;
  TASK-126: a required output is fresh within its staleness duration and
  stale after it, and a live confirmation counts; the
  ``actions`` view lists only HA writes (live, shadow or refused), not
  reads, ``git`` calls or ``output.set``.
- Scope: the history route of one agent never shows the writes of another
  agent.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.agents.retention import prune as agent_prune
from hagent_app.agents.store import delete_agent
from hagent_app.http import HttpServer
from hagent_app.inspection import queries
from hagent_app.inspection.api import HA_ACTION_TOOLS, HA_ACTIONS
from hagent_app.outputs import history
from hagent_app.outputs.overview import freshness
from hagent_app.outputs.overview import overview as output_overview
from hagent_app.outputs.staleness import stale_outputs
from hagent_app.outputs.store import list_for
from hagent_app.tools import ToolContext, ToolResult
from hagent_app.tools.audit import AuditCall, AuditLog
from hagent_app.tools.executor import HA_CHANGE_TOOLS
from hagent_app.tools.output_tools import output_entries
from hagent_app.tools.registry import parse_snapshot
from hagent_app.tools.shadow import insert as shadow_insert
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


def _write(value: Any, at: str = "2026-12-02T10:00:00+00:00") -> history.Write:
    return history.Write(1, "a", "k", "inv", at, value, shadow=False, changed=True)


# ------------------------------------------------------------ freshness


NOW = datetime(2026, 12, 2, 10, 10, tzinfo=UTC)


def test_the_freshness_states() -> None:
    def state(last: history.Write | None, **kw: Any) -> str | None:
        parts: dict[str, Any] = {
            "stale_after": None,
            "now": NOW,
            "link": None,
        }
        return freshness(last, **(parts | kw))

    # _write is at 10:00:00, ten minutes before NOW.
    assert state(None) == "missing"
    assert state(None, link="link_down") == "missing"
    assert state(_write(None)) == "unavailable"
    assert state(_write("")) == "unavailable"
    assert state(_write(""), stale_after=300) == "unavailable"
    assert state(_write(1), link="link_down") == "unavailable"
    assert state(_write(1), link="withheld") == "unavailable"
    # TASK-150: a shadow agent has its entities in HA, so the link counts.
    # Another write (an old shadow write) moves the start of the count.
    assert state(_write(1), stale_after=300, also="2026-12-02T10:06:00+00:00") == (
        "fresh"
    )
    # Required: fresh within the duration, stale after it.
    assert state(_write(1), stale_after=600) == "fresh"
    assert state(_write(1), stale_after=599) == "stale"
    assert state(_write(1), stale_after=300) == "stale"
    # 0 and false are values.
    assert state(_write(0), stale_after=900) == "fresh"
    assert state(_write(False), stale_after=900) == "fresh"
    # Optional: no freshness, whatever the age.
    assert state(_write(1, at="2000-01-01T00:00:00+00:00")) is None
    assert state(_write(1), link="link_down") == "unavailable"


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
    assert item["mode"] == "live"
    assert item["last"] == item["last_live"]
    # Not required: no freshness. The test sets no link state.
    assert item["freshness"] is None
    # The value "Lounge" came with inv-3.
    assert item["changed_at"] == item["last_live"]["written_at"]


async def test_the_history_comes_in_pages(env: Env, api: TestClient[Any, Any]) -> None:
    agent = await env.agent()
    await _create(env, agent, FLOW)
    for i in range(5):
        await _set(env, agent, {"flow": float(i)}, f"inv-{i}")
    url = f"/api/agents/{agent.id}/outputs/flow/history"
    resp = await api.get(url, params={"limit": "2"})
    first = await resp.json()
    assert [w["value"] for w in first["items"]] == [4.0, 3.0]
    resp = await api.get(url, params={"limit": "2", "before": first["next_before"]})
    second = await resp.json()
    assert [w["value"] for w in second["items"]] == [2.0, 1.0]
    resp = await api.get(url, params={"limit": "2", "before": second["next_before"]})
    last = await resp.json()
    assert [w["value"] for w in last["items"]] == [0.0]
    assert last["next_before"] is None
    for bad in ({"limit": "0"}, {"before": "x"}, {"mode": "other"}):
        resp = await api.get(url, params=bad)
        assert resp.status == 400
    resp = await api.get(f"/api/agents/{'0' * 32}/outputs/flow/history")
    assert resp.status == 404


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


async def test_a_link_problem_makes_a_live_output_unavailable(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _create(env, agent, FLOW)
    await _set(env, agent, {"room": "Hall", "flow": None}, "inv-1")
    resp = await api.get(f"/api/agents/{agent.id}/outputs")
    states = {i["key"]: i["freshness"] for i in (await resp.json())["items"]}
    assert states == {"flow": "unavailable", "room": None}
    env.outputs.link_state = lambda _agent_id: "link_down"
    resp = await api.get(f"/api/agents/{agent.id}/outputs")
    states = {i["key"]: i["freshness"] for i in (await resp.json())["items"]}
    assert states == {"flow": "unavailable", "room": "unavailable"}


# ------------------------------------------------------- required and stale


def _at(conn: sqlite3.Connection, agent_id: str, at: str) -> None:
    """Move each write of the agent to the time ``at``."""
    conn.execute(
        "UPDATE output_writes SET written_at = ? WHERE agent_id = ?", (at, agent_id)
    )


async def test_a_required_output_is_fresh_within_its_duration(env: Env) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _create(env, agent, FLOW)
    await _set(env, agent, {"room": "Hall", "flow": 20.0}, "inv-1")
    await env.h.db.run(lambda c: _at(c, agent.id, "2026-01-02T10:00:00+00:00"))

    def state(now: datetime) -> Any:
        def run(conn: sqlite3.Connection) -> dict[str, Any]:
            items = output_overview(
                conn,
                agent.id,
                list_for(conn, agent.id),
                required={"room": 300, "flow": 900},
                shadow=False,
                link=None,
                now=now,
            )
            return {
                i["key"]: (i["freshness"], i["required"], i["stale_after_seconds"])
                for i in items
            }

        return run

    at = datetime(2026, 1, 2, 10, 0, tzinfo=UTC)
    assert await env.h.db.run(state(at + timedelta(minutes=4))) == {
        "room": ("fresh", True, 300),
        "flow": ("fresh", True, 900),
    }
    assert await env.h.db.run(state(at + timedelta(minutes=6))) == {
        "room": ("stale", True, 300),
        "flow": ("fresh", True, 900),
    }
    # A confirmation (the same value sent again) counts as a write.
    await _set(env, agent, {"room": "Hall"}, "inv-2")
    now = datetime.now(UTC)
    states = await env.h.db.run(state(now + timedelta(minutes=1)))
    assert states["room"][0] == "fresh"
    assert states["flow"][0] == "stale"


async def test_the_stale_rule_of_the_periodic_check(env: Env) -> None:
    """``stale_outputs``: the same rule for the wake service, live and
    shadow, with the creation time when an output has no write."""
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _create(env, agent, FLOW)

    def stale(now: datetime, **req: int) -> Any:
        def run(conn: sqlite3.Connection) -> list[tuple[str, int]]:
            found = stale_outputs(
                conn,
                agent.id,
                req or {"room": 300, "flow": 300},
                now=now,
            )
            return [(s.key, s.seconds) for s in found]

        return run

    now = datetime.now(UTC)
    # New outputs with no write get the full duration from their creation.
    assert await env.h.db.run(stale(now)) == []
    assert await env.h.db.run(stale(now + timedelta(minutes=6))) == [
        ("flow", 300),
        ("room", 300),
    ]
    # An optional output (not in the map) never counts.
    assert await env.h.db.run(stale(now + timedelta(minutes=6), room=300)) == [
        ("room", 300)
    ]
    await _set(env, agent, {"room": "Hall"}, "inv-1")
    later = datetime.now(UTC) + timedelta(minutes=2)
    assert await env.h.db.run(stale(later, room=60, flow=600)) == [("room", 60)]
    # TASK-150: the rule has no mode. A shadow write from before TASK-150
    # counts as a write too.
    old = "2026-01-01T00:00:00+00:00"
    await env.h.db.run(
        lambda c: c.execute(
            "UPDATE managed_outputs SET created_at = ?, value_at = ?,"
            " last_confirmed = ? WHERE agent_id = ?",
            (old, old, old, agent.id),
        )
    )
    await env.h.db.run(
        lambda c: c.execute("UPDATE output_writes SET written_at = ?", (old,))
    )
    assert await env.h.db.run(stale(later, room=600)) == [("room", 600)]
    await env.h.db.run(lambda c: _shadow_output(c, agent.id, "x", "inv-s"))
    assert await env.h.db.run(stale(later, room=600)) == []


async def test_no_write_is_missing_and_an_old_value_counts(env: Env) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)

    def state(conn: sqlite3.Connection) -> dict[str, Any]:
        [item] = output_overview(
            conn,
            agent.id,
            list_for(conn, agent.id),
            required={},
            shadow=False,
            link=None,
            now=datetime.now(UTC),
        )
        return item

    assert (await env.h.db.run(state))["freshness"] == "missing"
    await _set(env, agent, {"room": "Hall"}, "inv-1")
    # A value from before the history (TASK-111): no row, but a value.
    await env.h.db.run(lambda c: c.execute("DELETE FROM output_writes"))
    item = await env.h.db.run(state)
    assert item["freshness"] is None
    assert item["changed_at"] is not None
    assert (item["last_live"]["id"], item["last_live"]["invocation_id"]) == (0, None)
    assert item["last_live"]["value"] == "Hall"


# ------------------------------------------------------------ shadow writes


async def test_an_old_shadow_write_stays_in_the_history(env: Env) -> None:
    """TASK-150: a shadow write from before TASK-150 keeps its row and shows
    as ``last_shadow``. It is not the current write, but it counts for the
    staleness, so an agent in shadow mode at the upgrade is not stale."""
    agent = await env.agent()
    await _create(env, agent, FLOW)

    def write(conn: sqlite3.Connection) -> None:
        shadow_insert(
            conn,
            agent_id=agent.id,
            invocation_id="inv-shadow",
            tool="result",
            entries=output_entries({"flow": 21.5}),
            audit_id=None,
        )

    await env.h.db.run(write)

    def state(conn: sqlite3.Connection) -> dict[str, Any]:
        [item] = output_overview(
            conn,
            agent.id,
            list_for(conn, agent.id),
            required={"flow": 300},
            shadow=True,
            link=None,
            now=datetime.now(UTC),
        )
        return item

    item = await env.h.db.run(state)
    assert item["last_shadow"]["invocation_id"] == "inv-shadow"
    assert item["last_shadow"]["value"] == 21.5
    assert item["last_shadow"]["shadow"] is True
    assert item["last_live"] is None
    assert item["mode"] == "shadow"
    assert item["last"] is None
    assert item["freshness"] == "missing"
    stale = await env.h.db.run(
        lambda c: stale_outputs(c, agent.id, {"flow": 300}, now=datetime.now(UTC))
    )
    assert stale == []
    page = await env.h.db.run(lambda c: history.page(c, agent.id, "flow", shadow=False))
    assert page == []


async def test_a_shadow_agent_writes_live_rows(env: Env) -> None:
    """TASK-150 AC4: output.set of a shadow agent is a real write: a live
    row, the current write of the tab, and fresh."""
    agent = await env.agent(kind="code", mode="shadow")
    await env.outputs.create(agent.id, "output", ROOM)
    await _set(env, agent, {"room": "Hall"}, "inv-1")
    await _set(env, agent, {"room": "Hall"}, "inv-2")
    rows = await env.h.db.run(lambda c: history.page(c, agent.id, "room"))
    assert [(r.invocation_id, r.shadow, r.changed) for r in rows] == [
        ("inv-2", False, False),
        ("inv-1", False, True),
    ]

    def state(conn: sqlite3.Connection) -> dict[str, Any]:
        [item] = output_overview(
            conn,
            agent.id,
            list_for(conn, agent.id),
            required={"room": 300},
            shadow=True,
            link=None,
            now=datetime.now(UTC),
        )
        return item

    item = await env.h.db.run(state)
    assert item["mode"] == "shadow"
    assert item["last"]["invocation_id"] == "inv-2"
    assert item["last"]["shadow"] is False
    assert item["last_shadow"] is None
    assert item["freshness"] == "fresh"
    assert (
        await env.h.db.run(
            lambda c: c.execute("SELECT COUNT(*) FROM code_shadow_writes").fetchone()[0]
        )
        == 0
    )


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
    await env.h.db.run(lambda c: delete_agent(c, agent.id, "delete"))
    # TASK-219: the background prune of the rows of a deleted agent deletes
    # its write history, in batches (agents/retention.py since TASK-255.3).
    assert await env.h.db.run(keys) == ["flow"]
    await agent_prune(env.h.db, datetime.now(UTC), pause=0)
    assert await env.h.db.run(keys) == []


# ------------------------------------------------------------ audit view


async def test_the_actions_view_leaves_out_output_writes(env: Env) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _set(env, agent, {"room": "Hall"}, "inv-1")

    def tools(change_tools: frozenset[str]) -> Any:
        def run(conn: sqlite3.Connection) -> list[str]:
            rows = queries.list_audit(
                conn, queries.AuditFilter(agent_id=agent.id, change_tools=change_tools)
            )
            return [r["tool"] for r in rows]

        return run

    assert "output.set" in await env.h.db.run(tools(HA_CHANGE_TOOLS))
    rows = await env.h.db.run(
        lambda c: queries.list_audit(
            c, queries.AuditFilter(agent_id=agent.id, ha_actions=HA_ACTIONS)
        )
    )
    assert rows == []
    assert "ha.call_service" in HA_ACTION_TOOLS
    assert "output.set" not in HA_ACTION_TOOLS


# ------------------------------------------------- spec change and entity ID


async def test_a_spec_change_that_clears_the_value_has_a_history_row(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _set(env, agent, {"room": "Hall"}, "inv-1")
    rows = await env.outputs.specs(agent.id)
    # The new spec permits only these options, so "Hall" goes.
    spec = {**rows["room"].spec, "options": ["a", "b"]}
    await env.outputs.update(agent.id, "output", rows["room"].id, spec)
    resp = await api.get(f"/api/agents/{agent.id}/outputs")
    [item] = (await resp.json())["items"]
    assert item["last_live"]["value"] is None
    assert item["last_live"]["invocation_id"] is None
    assert item["freshness"] == "unavailable"


async def test_the_list_gives_the_ha_entity_of_each_output(
    env: Env, api: TestClient[Any, Any]
) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _create(env, agent, FLOW)
    snapshot = parse_snapshot(
        entities=[
            {
                "entity_id": "sensor.probe_room",
                "platform": "hagent",
                "unique_id": f"{agent.id}_output_room",
            },
            {
                "entity_id": "sensor.other_room",
                "platform": "other",
                "unique_id": f"{agent.id}_output_flow",
            },
        ],
        devices=[],
        areas=[],
        floors=[],
        labels=[],
        services={},
    )

    def find(unique_id: str) -> str | None:
        for entry in snapshot.entities.values():
            if entry.platform == "hagent" and entry.unique_id == unique_id:
                return entry.entity_id
        return None

    env.outputs.entity_id = find
    resp = await api.get(f"/api/agents/{agent.id}/outputs")
    found = {i["key"]: i["entity_id"] for i in (await resp.json())["items"]}
    assert found == {"room": "sensor.probe_room", "flow": None}


# ------------------------------------------------------- TASK-125 rows


def _shadow_output(
    conn: sqlite3.Connection, agent_id: str, value: Any, inv: str
) -> None:
    shadow_insert(
        conn,
        agent_id=agent_id,
        invocation_id=inv,
        tool="result",
        entries=output_entries({"room": value}),
        audit_id=None,
    )


def _items(agent_id: str, *, shadow: bool, required: Any = None) -> Any:
    def run(conn: sqlite3.Connection) -> dict[str, Any]:
        [item] = output_overview(
            conn,
            agent_id,
            list_for(conn, agent_id),
            required={} if required is None else {"room": required},
            shadow=shadow,
            link=None,
            now=datetime(2026, 12, 2, 8, 30, tzinfo=UTC),
        )
        return item

    return run


async def test_the_current_write_is_the_ha_value_in_both_modes(
    env: Env,
) -> None:
    """TASK-150: the tab shows the live write (the HA value) for a live and
    for a shadow agent. An old shadow write never takes its place."""
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _set(env, agent, {"room": "Hall"}, "inv-live")
    await env.h.db.run(lambda c: _shadow_output(c, agent.id, "ok", "inv-s1"))
    for shadow in (True, False):
        item = await env.h.db.run(_items(agent.id, shadow=shadow))
        assert item["mode"] == ("shadow" if shadow else "live")
        assert item["last"]["value"] == "Hall"
        assert item["last"]["shadow"] is False
        assert item["last_shadow"]["value"] == "ok"


async def test_an_old_output_that_is_not_required_shows_only_its_age(
    env: Env,
) -> None:
    agent = await env.agent()
    await _create(env, agent, ROOM)

    def write(value: Any, inv: str, at: str) -> Any:
        def run(conn: sqlite3.Connection) -> None:
            history.record(
                conn,
                agent_id=agent.id,
                writes=[("room", value, True)],
                invocation_id=inv,
                written_at=at,
                shadow=False,
            )
            conn.execute(
                "UPDATE managed_outputs SET value = ?, value_at = COALESCE("
                "(SELECT value_at FROM managed_outputs WHERE agent_id = ?"
                " AND value IS ?), ?) WHERE agent_id = ?",
                (json.dumps(value), agent.id, json.dumps(value), at, agent.id),
            )

        return run

    await env.h.db.run(write("heat", "inv-1", "2026-12-01T20:00:00+00:00"))
    await env.h.db.run(write("idle", "inv-2", "2026-12-02T00:28:22+00:00"))
    await env.h.db.run(write("idle", "inv-3", "2026-12-02T04:00:00+00:00"))
    await env.h.db.run(write("idle", "inv-4", "2026-12-02T08:00:00+00:00"))
    for shadow in (False, True):
        item = await env.h.db.run(_items(agent.id, shadow=shadow))
        assert item["freshness"] is None
        assert item["last"]["written_at"] == "2026-12-02T08:00:00+00:00"
        # The value "idle" is unchanged since its first write.
        assert item["changed_at"] == "2026-12-02T00:28:22+00:00"
        # Required, the same output is stale 30 min after its last write.
        required = await env.h.db.run(_items(agent.id, shadow=shadow, required=300))
        assert required["freshness"] == "stale"
        required = await env.h.db.run(_items(agent.id, shadow=shadow, required=3600))
        assert required["freshness"] == "fresh"
    # An empty value is unavailable, required or not.
    await env.h.db.run(write("", "inv-5", "2026-12-02T09:00:00+00:00"))
    item = await env.h.db.run(_items(agent.id, shadow=True))
    assert item["freshness"] == "unavailable"
    assert item["changed_at"] == "2026-12-02T09:00:00+00:00"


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
    await env.h.db.run(
        lambda c: c.execute(
            "INSERT INTO code_shadow_writes (agent_id, invocation_id, created_at,"
            " kind, tool, target, arguments, audit_id)"
            " VALUES (?, 'i6', '2026-12-02T00:00:00', 'ha_write', 'ha.call_service',"
            " 'switch.turn_on', '{}', ?)",
            (agent.id, shadow),
        )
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
    assert [(r["id"], r["shadow"]) for r in done] == [
        (test_run, False),
        (shadow, True),
        (write, False),
    ]
    denied = await env.h.db.run(rows("denied"))
    assert [r["id"] for r in denied] == [shadow_refused, refused]
    assert denied[1]["reason"] == "light.b is not in the control scope"
    every = await env.h.db.run(rows(None))
    assert {r["id"] for r in every} == {r["id"] for r in done + denied}


def _switch(agent_id: str, mode: str, at: str) -> Any:
    """Add an agent version with ``mode`` at the time ``at``: a copy of the
    newest version."""

    def run(conn: sqlite3.Connection) -> None:
        conn.execute(
            "INSERT INTO agent_versions (agent_id, version, definition, change,"
            " created_at) SELECT agent_id, version + 1,"
            " json_set(definition, '$.mode', ?), 'edit', ? FROM agent_versions"
            " WHERE agent_id = ? ORDER BY version DESC LIMIT 1",
            (mode, at, agent_id),
        )

    return run


async def test_the_count_starts_no_earlier_than_the_ha_recovery(env: Env) -> None:
    """TASK-136 S5: the invocations that write an output cannot run during
    an HA outage. The count starts no earlier than the recovery (the end of
    the grace time after the last outage). The review example: a 30 min
    duration, the last write 32 min ago, HA down for 25 min, back 6 min
    ago with a 2 min grace time."""
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _set(env, agent, {"room": "Hall"}, "inv-1")
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    written = (now - timedelta(minutes=32)).isoformat()

    def age(conn: sqlite3.Connection) -> None:
        conn.execute(
            "UPDATE managed_outputs SET created_at = ?, value_at = ?,"
            " last_confirmed = ? WHERE agent_id = ?",
            (written, written, written, agent.id),
        )
        conn.execute(
            "UPDATE output_writes SET written_at = ? WHERE agent_id = ?",
            (written, agent.id),
        )

    await env.h.db.run(age)

    def stale(floor: datetime | None) -> Any:
        def run(conn: sqlite3.Connection) -> list[str]:
            found = stale_outputs(
                conn,
                agent.id,
                {"room": 1800},
                now=now,
                floor=None if floor is None else floor.isoformat(),
            )
            return [s.key for s in found]

        return run

    assert await env.h.db.run(stale(None)) == ["room"]
    recovery = now - timedelta(minutes=4)
    assert await env.h.db.run(stale(recovery)) == []
    # A floor older than the last write changes nothing.
    assert await env.h.db.run(stale(now - timedelta(hours=1))) == ["room"]


async def test_a_mode_switch_does_not_change_the_count(env: Env) -> None:
    """TASK-150 AC3: the outputs work the same in both modes, so a switch
    between live and shadow mode does not restart the count, for the check
    and for the tab."""
    agent = await env.agent()
    await _create(env, agent, ROOM)
    await _set(env, agent, {"room": "Hall"}, "inv-1")
    old = "2026-01-01T00:00:00+00:00"

    def age(conn: sqlite3.Connection) -> None:
        conn.execute(
            "UPDATE managed_outputs SET created_at = ?, value_at = ?,"
            " last_confirmed = ? WHERE agent_id = ?",
            (old, old, old, agent.id),
        )
        conn.execute(
            "UPDATE output_writes SET written_at = ? WHERE agent_id = ?",
            (old, agent.id),
        )
        conn.execute(
            "UPDATE agent_versions SET created_at = ? WHERE agent_id = ?",
            (old, agent.id),
        )

    await env.h.db.run(age)
    switch = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)

    def stale(now: datetime) -> Any:
        def run(conn: sqlite3.Connection) -> list[str]:
            found = stale_outputs(conn, agent.id, {"room": 300}, now=now)
            return [s.key for s in found]

        return run

    def tab(now: datetime, *, shadow: bool) -> Any:
        def run(conn: sqlite3.Connection) -> Any:
            [item] = output_overview(
                conn,
                agent.id,
                list_for(conn, agent.id),
                required={"room": 300},
                shadow=shadow,
                link=None,
                now=now,
            )
            return item["freshness"]

        return run

    assert await env.h.db.run(stale(switch)) == ["room"]
    await env.h.db.run(_switch(agent.id, "shadow", switch.isoformat()))
    soon = switch + timedelta(minutes=1)
    assert await env.h.db.run(stale(soon)) == ["room"]
    assert await env.h.db.run(tab(soon, shadow=True)) == "stale"
    back = switch + timedelta(hours=1)
    await env.h.db.run(_switch(agent.id, "live", back.isoformat()))
    later = back + timedelta(minutes=1)
    assert await env.h.db.run(stale(later)) == ["room"]
    assert await env.h.db.run(tab(later, shadow=False)) == "stale"
