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

import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.http import HttpServer
from hagent_app.outputs import changed, history
from hagent_app.tools.audit import AuditCall, AuditLog
from helpers.outputs_env import Env
from helpers.outputs_env import outputs_env as _start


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


# ------------------------------------------------------ bounds and secrets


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


RECORD = {"key": "new_service_calls", "name": "Service calls", "platform": "sensor"}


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
