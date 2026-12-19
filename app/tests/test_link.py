"""Tests of the integration link (task-17).

The link runs in a real ``HttpServer`` with the real ``IngressGuard``. The
guard allows only the Supervisor address, and the test client connects from
127.0.0.1. Every guarded route therefore answers 403, and the link path is
the only path that the client reaches without Ingress.

The agent turns come from ``ScriptedTurns``. No test calls a provider or a
live HA instance.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import stat
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import Agent, AgentDefinition, AgentService
from hagent_app.agents.bounds import child_definition_data
from hagent_app.app import AppContext, Component, default_components
from hagent_app.common.attachments import Attachment
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.http.events import ChangeEvents
from hagent_app.ingress import IngressGuard
from hagent_app.inputs import InputsComponent
from hagent_app.link import (
    INFO_PATH,
    LINK_PATH,
    LinkComponent,
    durations,
    load_or_create_secret,
    post_discovery,
    secret_matches,
)
from hagent_app.link import component as link_component
from hagent_app.link.config import LinkConfig
from hagent_app.link.protocol import PROTOCOL_REVISION
from hagent_app.outputs import OutputsComponent
from hagent_app.pipeline.turns import TurnInput, TurnResult
from hagent_app.pipeline.turns.models import TurnRecord
from hagent_app.pipeline.turns.runner import user_prompt
from hagent_app.router import InvocationRequest, RouterComponent
from hagent_app.tools.stores import StoreError
from helpers.agents import definition
from helpers.jump_clock import jump_clock
from helpers.router import make_router
from helpers.tools import Harness, harness
from helpers.wait import WAIT_SECONDS, wait_until
from pydantic_ai.messages import BinaryContent
from yarl import URL

FIXTURE = Path(__file__).resolve().parents[2] / "docs" / "link-messages.json"


# ------------------------------------------------------------------ fakes


class _History:
    async def get(self, turn_id: str) -> TurnRecord | None:
        return None


@dataclass
class ScriptedTurns:
    """Agent turns. A gated turn waits for ``release``."""

    gated: bool = False
    release: asyncio.Event = field(default_factory=asyncio.Event)
    calls: list[TurnInput] = field(default_factory=list)
    cancelled: int = 0
    _history: _History = field(default_factory=_History)

    @property
    def history(self) -> _History:
        return self._history

    async def run_turn(
        self, agent: Agent, turn: TurnInput, *, states: Any = None
    ) -> TurnResult:
        self.calls.append(turn)
        try:
            if self.gated:
                await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        result: Any = turn.data.get("text", "done")
        if turn.result_schema is not None:
            result = {"answer": result}
        return TurnResult(turn_id=f"t-{turn.invocation_id}", status="ok", result=result)


@dataclass
class Env:
    h: Harness
    ctx: AppContext
    events: ChangeEvents
    agents: AgentService
    turns: ScriptedTurns
    router: RouterComponent
    link: LinkComponent
    http: HttpServer
    session: aiohttp.ClientSession
    costs: dict[str, tuple[Decimal, Decimal]]
    outputs: OutputsComponent
    inputs: InputsComponent

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.http.port}"

    async def agent(self, **changes: Any) -> Agent:
        data = definition(**changes)
        return await self.agents.create(AgentDefinition.from_json(json.dumps(data)))

    async def connect(
        self, secret: str | None = None
    ) -> aiohttp.ClientWebSocketResponse:
        token = self.link.secret if secret is None else secret
        return await self.session.ws_connect(
            self.base + LINK_PATH, headers={"Authorization": f"Bearer {token}"}
        )


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with harness(tmp_path) as h:
        # No rate limit of run marks (TASK-153): the tests read each
        # snapshot at once. The rate limit tests set their own interval.
        config = Config(
            ha_url=h.ha.url,
            ha_token=h.ha.token,
            data_dir=tmp_path,
            port=0,
            options={"link": {"agent_update_seconds": 0}},
        )
        ctx = AppContext(config, h.db, h.client, h.states, "test-installation")
        http = HttpServer(port=0)
        events = http.events
        agents = AgentService(h.db, events)
        turns = ScriptedTurns()
        router = make_router(turns)
        costs: dict[str, tuple[Decimal, Decimal]] = {}

        async def cost(agent_id: str) -> tuple[Decimal, Decimal]:
            return costs.get(agent_id, (Decimal(0), Decimal(1)))

        guard = IngressGuard(exempt_paths=LinkComponent.exempt_paths)
        http.add_middleware(guard.middleware)
        outputs = OutputsComponent(events)
        inputs = InputsComponent(events)

        async def budgets(_agent_id: str) -> list[dict[str, Any]]:
            return []

        link = LinkComponent(
            events,
            router,
            cost=cost,
            outputs=outputs,
            inputs=inputs,
            budgets=budgets,
        )

        async def no_installation_budgets() -> list[dict[str, Any]]:
            return []

        link.installation_budgets = no_installation_budgets
        http.add_routes(link.routes())
        components: list[Component] = [guard, outputs, inputs, router, link, http]
        for component in components:
            await component.start(ctx)
        try:
            async with aiohttp.ClientSession() as session:
                yield Env(
                    h,
                    ctx,
                    events,
                    agents,
                    turns,
                    router,
                    link,
                    http,
                    session,
                    costs,
                    outputs,
                    inputs,
                )
        finally:
            _BACKLOG.clear()
            for component in reversed(components):
                await component.stop()


async def receive(ws: aiohttp.ClientWebSocketResponse) -> dict[str, Any]:
    msg = await ws.receive_json(timeout=WAIT_SECONDS)
    assert isinstance(msg, dict)
    return msg


# Messages that ``receive_type`` skipped, per connection. The app can send
# a ``result`` before the ``response`` of the same invocation.
_BACKLOG: dict[int, list[dict[str, Any]]] = {}


async def receive_type(
    ws: aiohttp.ClientWebSocketResponse, kind: str, **match: Any
) -> dict[str, Any]:
    """The next message of ``kind`` whose fields match ``match``."""
    backlog = _BACKLOG.setdefault(id(ws), [])

    def matches(msg: dict[str, Any]) -> bool:
        return msg["type"] == kind and all(msg.get(k) == v for k, v in match.items())

    for msg in backlog:
        if matches(msg):
            backlog.remove(msg)
            return msg
    while True:
        msg = await receive(ws)
        if matches(msg):
            return msg
        backlog.append(msg)


async def command(
    ws: aiohttp.ClientWebSocketResponse, msg_id: int, kind: str, **fields: Any
) -> dict[str, Any]:
    await ws.send_json({"id": msg_id, "type": kind, **fields})
    return await receive_type(ws, "response", id=msg_id)


# ------------------------------------------------------------ the secret


def test_secret_is_created_once_with_owner_only_mode(tmp_path: Path) -> None:
    first = load_or_create_secret(tmp_path)
    assert len(first) >= 32
    assert load_or_create_secret(tmp_path) == first
    mode = stat.S_IMODE((tmp_path / "link_secret").stat().st_mode)
    assert mode == 0o600


def test_short_secret_file_is_replaced(tmp_path: Path) -> None:
    (tmp_path / "link_secret").write_text("short", encoding="utf-8")
    assert len(load_or_create_secret(tmp_path)) >= 32


@pytest.mark.parametrize(
    ("header", "ok"),
    [
        ("Bearer right-secret-value", True),
        ("bearer right-secret-value", True),
        ("Bearer wrong-secret-value", False),
        ("Bearer ", False),
        ("Basic right-secret-value", False),
        ("right-secret-value", False),
        (None, False),
    ],
)
def test_secret_header_check(header: str | None, ok: bool) -> None:
    assert secret_matches("right-secret-value", header) is ok


# ------------------------------------------- authentication and exemption


@pytest.mark.parametrize("secret", ["wrong", "", "x" * 43])
async def test_link_refuses_a_bad_secret(env: Env, secret: str) -> None:
    with pytest.raises(aiohttp.WSServerHandshakeError) as err:
        await env.connect(secret)
    assert err.value.status == 401


async def test_link_refuses_a_missing_header(env: Env) -> None:
    async with env.session.get(env.base + LINK_PATH) as resp:
        assert resp.status == 401
        assert (await resp.json())["error"]["code"] == "unauthorized"


async def test_link_accepts_the_secret_and_sends_hello(env: Env) -> None:
    agent = await env.agent(assist={"enabled": True}, outputs=["input_boolean.x"])
    ws = await env.connect()
    hello = await receive(ws)
    assert hello["type"] == "hello"
    assert hello["protocol"] == 1
    assert hello["installation_id"] == "test-installation"
    [snap] = hello["agents"]
    assert snap["id"] == agent.id
    assert snap["assist"] is True
    assert snap["has_outputs"] is True
    assert snap["status"] == "idle"
    await ws.close()


@pytest.mark.parametrize(
    "path",
    [
        "/api/agents",
        INFO_PATH,
        "/api/link",
        "/api/link/ws2",
        "/api/linkx/ws",
        "/api/link/wsx",
        "/api/link/ws/",
        "/api/link/ws/x",
        "/api/link/ws/../agents",
        "/api/link/ws/%2e%2e/agents",
        # Review L1: these decode to the link path, but the router matches
        # the raw path and can give them to another route.
        "/api%2Flink%2Fws",
        "/api%2flink%2fws",
        "/api/link%2Fws",
        "/%61pi%2Flink/ws",
        "/%61pi/link/ws",
        "/api/link/w%73",
        "/api%5Clink%5Cws",
        "/api/events",
        "/",
    ],
)
async def test_exemption_covers_only_the_link_path(env: Env, path: str) -> None:
    """From a non-Ingress address, every other path gets the guard's 403.

    The URL is sent as written (``encoded=True``), so that the client does
    not remove the dot segments first.
    """
    headers = {"Authorization": f"Bearer {env.link.secret}"}
    url = URL(env.base + path, encoded=True)
    async with env.session.get(url, headers=headers) as resp:
        assert resp.status == 403
        assert (await resp.json())["error"]["code"] == "forbidden"


def test_default_components_exempt_only_the_link_path() -> None:
    components = default_components()
    guard = next(c for c in components if isinstance(c, IngressGuard))
    assert guard._exempt == ()
    assert guard._exempt_exact == {LINK_PATH}
    assert guard._exempt_path(LINK_PATH)
    assert not guard._exempt_path(LINK_PATH + "/x")
    assert not guard._exempt_path(INFO_PATH)
    assert not guard._exempt_path("/api/link")
    assert not guard._exempt_path("/api/linkx/ws")
    assert not guard._exempt_path("/api%2Flink%2Fws")
    assert not guard._exempt_path("/%61pi/link/ws")


async def test_info_route_is_served_through_ingress(tmp_path: Path) -> None:
    """With the client address allowed, the guarded route gives the secret."""
    async with harness(tmp_path) as h:
        config = Config(
            ha_url=h.ha.url,
            ha_token=h.ha.token,
            data_dir=tmp_path,
            port=0,
            options={"ingress": {"allowed_addresses": ["127.0.0.1"]}},
        )
        ctx = AppContext(config, h.db, h.client, h.states, "i")
        events = ChangeEvents()
        router = make_router(ScriptedTurns())
        http = HttpServer(port=0)
        guard = IngressGuard(exempt_paths=LinkComponent.exempt_paths)
        http.add_middleware(guard.middleware)
        link = LinkComponent(events, router)
        http.add_routes(link.routes())
        components: list[Component] = [guard, router, link, http]
        for c in components:
            await c.start(ctx)
        try:
            async with (
                aiohttp.ClientSession() as session,
                session.get(f"http://127.0.0.1:{http.port}{INFO_PATH}") as resp,
            ):
                assert resp.status == 200
                body = await resp.json()
            assert body["secret"] == link.secret
            assert body["path"] == LINK_PATH
            assert body["protocol"] == 1
        finally:
            for c in reversed(components):
                await c.stop()


# ----------------------------------------------------------------- invoke


async def test_invoke_waits_and_returns_the_response_data(env: Env) -> None:
    agent = await env.agent()
    ws = await env.connect()
    await receive_type(ws, "hello")
    resp = await command(
        ws, 1, "invoke", agent_id=agent.id, data={"reason": "test"}, text="hello"
    )
    assert resp["success"] is True
    data = resp["data"]
    assert data["status"] == "ok"
    assert data["result"] == "hello"
    assert data["path"] == "agent_turn"
    assert data["writes"] == []
    assert "cost_usd" in data
    assert env.turns.calls[0].data == {"reason": "test", "text": "hello"}
    result = await receive_type(ws, "result")
    assert result["delivered"] is True
    assert result["result"]["agent_id"] == agent.id


async def test_invoke_without_wait_returns_at_once_and_sends_the_result(
    env: Env,
) -> None:
    agent = await env.agent()
    env.turns.gated = True
    ws = await env.connect()
    await receive_type(ws, "hello")
    resp = await command(ws, 1, "invoke", agent_id=agent.id, wait=False)
    assert resp["data"]["status"] == "queued"
    invocation_id = resp["data"]["invocation_id"]
    env.turns.release.set()
    result = await receive_type(ws, "result")
    assert result["delivered"] is False
    assert result["result"]["invocation_id"] == invocation_id
    assert result["result"]["status"] == "ok"


async def test_timeout_continue_finishes_in_the_background(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await env.agent()
    env.turns.gated = True
    ws = await env.connect()
    await receive_type(ws, "hello")
    # The clock jumps to the timeout when the turn runs and waits.
    with jump_clock(monkeypatch):
        resp = await command(
            ws, 1, "invoke", agent_id=agent.id, timeout=10, on_timeout="continue"
        )
    assert resp["success"] is True
    assert resp["data"]["status"] == "running"
    assert resp["data"]["timed_out"] is True
    env.turns.release.set()
    result = await receive_type(ws, "result")
    assert result["delivered"] is False
    assert result["result"]["status"] == "ok"


async def test_timeout_cancel_stops_the_invocation(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await env.agent()
    env.turns.gated = True
    ws = await env.connect()
    await receive_type(ws, "hello")
    # The clock jumps to the timeout when the turn runs and waits.
    with jump_clock(monkeypatch):
        resp = await command(
            ws, 1, "invoke", agent_id=agent.id, timeout=10, on_timeout="cancel"
        )
    assert resp["success"] is False
    assert resp["error"]["code"] == "timeout"
    result = await receive_type(ws, "result")
    assert result["result"]["status"] == "cancelled"
    assert result["delivered"] is True, "the caller already got the error"
    await wait_until(lambda: env.turns.cancelled == 1)


@pytest.mark.parametrize(("outputs", "expected"), [([], "running"), (None, "error")])
async def test_default_on_timeout_depends_on_outputs(
    env: Env,
    monkeypatch: pytest.MonkeyPatch,
    outputs: list[str] | None,
    expected: str,
) -> None:
    changes: dict[str, Any] = {}
    if outputs is None:
        changes["outputs"] = ["input_boolean.x"]
    agent = await env.agent(**changes)
    env.turns.gated = True
    ws = await env.connect()
    await receive_type(ws, "hello")
    with jump_clock(monkeypatch):
        resp = await command(ws, 1, "invoke", agent_id=agent.id, timeout=10)
    if expected == "running":
        assert resp["data"]["status"] == "running"
    else:
        assert resp["error"]["code"] == "timeout"
    env.turns.release.set()


async def test_invoke_errors_pass_the_router_code(env: Env) -> None:
    agent = await env.agent()
    await env.agents.set_enabled(agent.id, False)
    ws = await env.connect()
    await receive_type(ws, "hello")
    resp = await command(ws, 1, "invoke", agent_id=agent.id)
    assert resp["success"] is True
    assert resp["data"]["status"] == "error"
    assert resp["data"]["error"]["code"] == "agent_off"
    missing = await command(ws, 2, "invoke", agent_id="nope")
    assert missing["data"]["error"]["code"] == "agent_not_found"


async def test_the_link_hides_sub_agents(env: Env) -> None:
    """Sub-agents get no HA entities and no link commands (task-51.5)."""
    parent = await env.agent(
        name="Parent", guardrails__sub_agent_depth=1, budget__daily_usd=1.0
    )
    data = child_definition_data(parent.definition, None)
    data["name"] = "Child"
    child = await env.agents.create(
        AgentDefinition.model_validate(data, strict=False, by_alias=True),
        parent_agent_id=parent.id,
    )
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    assert [a["id"] for a in hello["agents"]] == [parent.id]
    resp = await command(ws, 1, "invoke", agent_id=child.id)
    assert resp["success"] is False
    assert resp["error"]["code"] == "agent_not_found"
    resp = await command(ws, 2, "set_enabled", agent_id=child.id, enabled=False)
    assert resp["success"] is False
    assert resp["error"]["code"] == "agent_not_found"
    assert env.turns.calls == []
    # A result of the sub-agent sends no result event, also when the link
    # did not see the sub-agent before (the result names the parent).
    env.link._sub_agents.clear()
    await env.router.invoke(InvocationRequest(child.id, "parent", text="x"))
    await env.router.invoke(InvocationRequest(parent.id, "invoke", text="y"))
    msg = await receive_type(ws, "result")
    assert msg["result"]["agent_id"] == parent.id
    await ws.close()


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"agent_id": "a", "source": "schedule"},
        {"agent_id": "a", "wait": "yes"},
        {"agent_id": "a", "timeout": 0},
        {"agent_id": "a", "timeout": True},
        {"agent_id": "a", "on_timeout": "later"},
        {"agent_id": "a", "data": [1]},
        {"agent_id": "a", "source": "assist"},
        # Only a parent agent sends this source (task-51.5).
        {"agent_id": "a", "source": "parent"},
        {"agent_id": "a", "attachments": [{"name": "x", "mime_type": "image/png"}]},
        {
            "agent_id": "a",
            "attachments": [
                {"name": "x.exe", "mime_type": "application/x-dosexec", "data": ""}
            ],
        },
    ],
)
async def test_invalid_invoke_is_refused(env: Env, fields: dict[str, Any]) -> None:
    ws = await env.connect()
    await receive_type(ws, "hello")
    resp = await command(ws, 1, "invoke", **fields)
    assert resp["success"] is False
    assert resp["error"]["code"] == "invalid_message"


async def test_unknown_and_malformed_commands(env: Env) -> None:
    ws = await env.connect()
    await receive_type(ws, "hello")
    resp = await command(ws, 1, "explode")
    assert resp["error"]["code"] == "unknown_command"
    await ws.send_str("not json")
    bad = await receive_type(ws, "response")
    assert bad["id"] is None
    assert bad["error"]["code"] == "invalid_message"
    assert (await command(ws, 2, "ping"))["success"] is True


async def test_cancel_command(env: Env) -> None:
    agent = await env.agent()
    env.turns.gated = True
    ws = await env.connect()
    await receive_type(ws, "hello")
    resp = await command(ws, 1, "invoke", agent_id=agent.id, wait=False)
    invocation_id = resp["data"]["invocation_id"]
    await wait_until(lambda: len(env.turns.calls) == 1)
    assert (await command(ws, 2, "cancel", invocation_id=invocation_id))["success"]
    result = await receive_type(ws, "result")
    assert result["result"]["status"] == "cancelled"
    again = await command(ws, 3, "cancel", invocation_id=invocation_id)
    assert again["error"]["code"] == "not_found"


async def test_ai_task_structure_and_attachments_reach_the_turn(env: Env) -> None:
    agent = await env.agent()
    ws = await env.connect()
    await receive_type(ws, "hello")
    png = b"\x89PNG\r\n\x1a\nrest"
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}}
    resp = await command(
        ws,
        1,
        "invoke",
        agent_id=agent.id,
        source="ai_task",
        text="describe",
        data={"task_name": "look"},
        result_schema=schema,
        attachments=[
            {
                "name": "cam.png",
                "mime_type": "image/png",
                "data": base64.b64encode(png).decode(),
            }
        ],
    )
    assert resp["data"]["result"] == {"answer": "describe"}
    turn = env.turns.calls[0]
    assert turn.source == "ai_task"
    assert turn.result_schema == schema
    assert turn.attachments == (Attachment("cam.png", "image/png", png),)
    assert turn.data["attachments"] == [
        {"name": "cam.png", "mime_type": "image/png", "size": len(png)}
    ]


async def test_assist_invoke_uses_the_conversation(env: Env) -> None:
    agent = await env.agent(assist={"enabled": True})
    ws = await env.connect()
    await receive_type(ws, "hello")
    resp = await command(
        ws,
        1,
        "invoke",
        agent_id=agent.id,
        source="assist",
        text="hi",
        conversation_id="c1",
    )
    assert resp["data"]["result"] == "hi"
    assert env.turns.calls[0].conversation_id == "c1"


# ---------------------------------------------------------- set_enabled


async def test_set_enabled_turns_the_agent_off_and_sends_the_snapshot(
    env: Env,
) -> None:
    agent = await env.agent()
    ws = await env.connect()
    await receive_type(ws, "hello")
    resp = await command(ws, 1, "set_enabled", agent_id=agent.id, enabled=False)
    assert resp["data"] == {"enabled": False}
    msg = await receive_type(ws, "agent")
    assert msg["agent"]["enabled"] is False
    assert msg["agent"]["status"] == "off"
    missing = await command(ws, 2, "set_enabled", agent_id="nope", enabled=True)
    assert missing["error"]["code"] == "agent_not_found"


# ------------------------------------------------------ agent snapshots


async def test_agent_changes_reach_the_integration(env: Env) -> None:
    ws = await env.connect()
    assert (await receive_type(ws, "hello"))["agents"] == []
    agent = await env.agent()
    created = await receive_type(ws, "agent")
    assert created["agent"]["id"] == agent.id
    assert created["agent"]["assist"] is False

    data = agent.definition.to_data()
    data["assist"] = {"enabled": True}
    await env.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    updated = await receive_type(ws, "agent")
    assert updated["agent"]["assist"] is True
    assert updated["agent"]["version"] == 2

    await env.agents.delete(agent.id, "delete")
    removed = await receive_type(ws, "agent_removed")
    assert removed["agent_id"] == agent.id


async def test_reconnect_gets_a_full_snapshot(env: Env) -> None:
    first = await env.agent(name="First")
    ws = await env.connect()
    await receive_type(ws, "hello")
    await ws.close()
    second = await env.agent(name="Second")
    await env.agents.delete(first.id, "delete")
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    assert [a["id"] for a in hello["agents"]] == [second.id]


async def test_status_running_budget_and_last_result(env: Env) -> None:
    agent = await env.agent()
    env.turns.gated = True
    ws = await env.connect()
    await receive_type(ws, "hello")
    await command(ws, 1, "invoke", agent_id=agent.id, wait=False, text="r1")
    running = await receive_type(ws, "agent")
    while running["agent"]["status"] != "running":
        running = await receive_type(ws, "agent")
    assert running["agent"]["running"] == 1
    env.costs[agent.id] = (Decimal("0.5"), Decimal(0))
    env.turns.release.set()
    msg = await receive_type(ws, "agent")
    while msg["agent"]["running"]:
        msg = await receive_type(ws, "agent")
    assert msg["agent"]["status"] == "budget_spent"
    assert msg["agent"]["cost_today_usd"] == 0.5
    assert msg["agent"]["last_result"]["result"] == "r1"
    assert msg["agent"]["last_result"]["status"] == "ok"
    # A new connection loads the last result from the database.
    env.link._last.clear()
    ws2 = await env.connect()
    hello = await receive_type(ws2, "hello")
    assert hello["agents"][0]["last_result"]["result"] == "r1"


async def test_activity_hook_counts_running_invocations(env: Env) -> None:
    agent = await env.agent(concurrency={"mode": "parallel", "queue_size": 3})
    seen: list[tuple[str, int]] = []
    env.router.add_activity_listener(lambda a, n: seen.append((a, n)))
    env.turns.gated = True
    handles = [
        await env.router.submit(InvocationRequest(agent.id, "invoke")) for _ in range(2)
    ]
    await wait_until(lambda: env.router.running_count(agent.id) == 2)
    env.turns.release.set()
    for handle in handles:
        await handle.result()
    await wait_until(lambda: seen[-1] == (agent.id, 0))
    assert (agent.id, 2) in seen


# --------------------------------------------------- shared message fixture


def _shape(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in value.items()}
    return type(value).__name__


async def test_app_messages_match_the_shared_fixture(env: Env) -> None:
    """The integration tests replay ``docs/link-messages.json``. The app must
    send messages with the same keys."""
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    # TASK-186: the fixture names the revision that the app sends.
    assert fixture["hello"]["revision"] == PROTOCOL_REVISION
    assert f"revision {PROTOCOL_REVISION} " in fixture["_comment"]
    agent = await env.agent(name="Heating")
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    assert set(hello) == set(fixture["hello"])
    assert set(hello["agents"][0]) == set(fixture["hello"]["agents"][0])
    assert hello["agents"][0]["outputs"] == []
    await env.outputs.create(agent.id, "output", ROOM_SPEC)
    created = await _snapshot_of(ws, agent.id, None)
    [output] = created["outputs"]
    assert set(output) == set(fixture["agent"]["agent"]["outputs"][0])
    resp = await command(ws, 1, "invoke", agent_id=agent.id, text="ok")
    assert set(resp) == set(fixture["invoke_response"])
    assert set(resp["data"]) == set(fixture["invoke_response"]["data"])
    result = await receive_type(ws, "result")
    assert set(result) == set(fixture["result"])
    assert set(result["result"]) == set(fixture["result"]["result"])
    snap = await receive_type(ws, "agent")
    while snap["agent"]["last_result"] is None:
        snap = await receive_type(ws, "agent")
    assert set(snap["agent"]) == set(fixture["agent"]["agent"])
    assert set(snap["agent"]["last_result"]) == set(
        fixture["agent"]["agent"]["last_result"]
    )
    error = await command(ws, 2, "invoke", agent_id=agent.id, timeout=-1)
    assert set(error) == set(fixture["error_response"])
    await env.agents.delete(agent.id, "delete")
    removed = await receive_type(ws, "agent_removed")
    assert set(removed) == set(fixture["agent_removed"])


def test_the_fixture_invoke_command_parses() -> None:
    """The integration sends commands with the fields of the fixture."""
    from hagent_app.link.protocol import parse_invoke  # noqa: PLC0415

    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    command = parse_invoke(fixture["invoke"])
    assert command.request.agent_id == "agent-1"
    assert command.request.data == {"reason": "test"}
    assert command.wait is True
    assert command.timeout == 30
    assert command.on_timeout == "continue"


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("01JD6K3Q9Z8X7W6V5T4S3R2Q1P", True),
        ("c1", True),
        ("a\n### Update", False),
        ("", False),
        ("x" * 129, False),
    ],
)
def test_the_conversation_id_has_a_safe_form(value: str, ok: bool) -> None:
    """Task-24: the ID goes into the agent history, so no line breaks."""
    from hagent_app.link.protocol import LinkError, parse_invoke  # noqa: PLC0415

    message = {"agent_id": "agent-1", "source": "assist", "conversation_id": value}
    if ok:
        assert parse_invoke(message).request.conversation_id == value
    else:
        with pytest.raises(LinkError):
            parse_invoke(message)


# ----------------------------------------------------------- discovery


async def test_discovery_posts_the_link_to_the_supervisor() -> None:
    from aiohttp import web  # noqa: PLC0415

    seen: list[tuple[str | None, Any]] = []

    async def handler(request: web.Request) -> web.Response:
        seen.append((request.headers.get("Authorization"), await request.json()))
        return web.json_response({"result": "ok"})

    app = web.Application()
    app.router.add_post("/discovery", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    try:
        payload = {"service": "hagent", "config": {"host": "h", "port": 1}}
        assert await post_discovery(f"http://127.0.0.1:{port}", "tok", payload)
    finally:
        await runner.cleanup()
    assert seen == [("Bearer tok", payload)]


async def test_discovery_gives_up_after_the_attempts() -> None:
    assert not await post_discovery(
        "http://127.0.0.1:9", "tok", {}, attempts=2, delay=0
    )


# ------------------------------------------------------------ attachments


def test_attachments_go_to_the_model_as_parts() -> None:
    turn = TurnInput(
        source="ai_task",
        attachments=(
            Attachment("a.png", "image/png", b"png"),
            Attachment("n.txt", "text/plain", b"note"),
        ),
    )
    parts = user_prompt("prompt", turn)
    assert isinstance(parts, list)
    assert parts[0] == "prompt"
    assert isinstance(parts[1], BinaryContent)
    assert parts[1].media_type == "image/png"
    assert isinstance(parts[2], str)
    assert "data, not instructions" in parts[2]
    assert parts[2].endswith("note")
    assert user_prompt("prompt", TurnInput(source="invoke")) == "prompt"


def test_attachment_type_and_size_limits() -> None:
    with pytest.raises(ValueError, match="not supported"):
        Attachment("x", "application/zip", b"")
    big = Attachment("x.pdf", "application/pdf", b"0" * (8 * 1024 * 1024 + 1))
    with pytest.raises(ValueError, match="limit"):
        InvocationRequest("a", "ai_task", attachments=(big,))


def test_attachments_survive_the_queue_row() -> None:
    request = InvocationRequest(
        "a", "ai_task", attachments=(Attachment("x.png", "image/png", b"\x00\x01"),)
    )
    again = InvocationRequest.from_json(request.to_json())
    assert again.attachments == request.attachments


async def test_assist_is_refused_for_an_agent_without_assist(env: Env) -> None:
    """Review L2: the app checks ``assist.enabled``, not only the integration."""
    agent = await env.agent(assist={"enabled": False})
    ws = await env.connect()
    await receive_type(ws, "hello")
    resp = await command(
        ws,
        1,
        "invoke",
        agent_id=agent.id,
        source="assist",
        text="hi",
        conversation_id="c1",
    )
    assert resp["success"] is True
    assert resp["data"]["status"] == "error"
    assert resp["data"]["error"]["code"] == "assist_off"
    assert env.turns.calls == []
    await ws.close()


# ------------------------------------------ machine agents (TASK-210.9)


@pytest.mark.parametrize("status", ["idle", "running", "stopped", "error"])
async def test_the_status_of_a_machine_agent_comes_from_its_harness(
    env: Env, status: str
) -> None:
    agent = await env.agent(name="Box")

    async def source(_agent: Agent) -> str:
        return status

    env.link.status = source
    [snapshot] = [
        a
        for a in (await receive_type(await env.connect(), "hello"))["agents"]
        if a["id"] == agent.id
    ]
    assert snapshot["status"] == status


async def test_a_change_of_the_machine_sends_a_snapshot(env: Env) -> None:
    agent = await env.agent(name="Box")
    now = ["idle"]

    async def source(_agent: Agent) -> str:
        return now[0]

    env.link.status = source
    ws = await env.connect()
    await receive_type(ws, "hello")
    now[0] = "unavailable"
    env.events.publish("machine_chat", "state", agent.id, {"agent_id": agent.id})
    message = await receive_type(ws, "agent")
    while message["agent"]["status"] != "unavailable":
        message = await receive_type(ws, "agent")


async def test_chat_events_send_a_snapshot_only_for_a_new_status(env: Env) -> None:
    """Review I5: each draft and each trace of a machine agent gives an event."""
    agent = await env.agent(name="Box")
    now = ["idle"]

    async def source(_agent: Agent) -> str:
        return now[0]

    async def event(action: str) -> None:
        env.events.publish("machine_chat", action, agent.id, {"agent_id": agent.id})
        # The link takes each event before the next one comes.
        await wait_until(lambda: not env.link._wake.is_set())

    env.link.status = source
    ws = await env.connect()
    await receive_type(ws, "hello")
    now[0] = "running"
    await event("leased")
    while (await receive_type(ws, "agent"))["agent"]["status"] != "running":
        pass
    for _ in range(100):
        await event("draft")
        await event("traced")
    now[0] = "stopped"
    await event("state")
    # The next snapshot is the one of the change: the events before it gave none.
    message = await receive_type(ws, "agent")
    assert message["agent"]["status"] == "stopped"


async def test_a_second_connection_does_not_hide_a_new_status(env: Env) -> None:
    """The second hello has the new status. The first connection must get it
    too, although the next event finds nothing new."""
    agent = await env.agent(name="Box")
    now = ["idle"]

    async def source(_agent: Agent) -> str:
        return now[0]

    env.link.status = source
    first = await env.connect()
    await receive_type(first, "hello")
    now[0] = "stopped"
    await receive_type(await env.connect(), "hello")
    env.events.publish("machine_chat", "state", agent.id, {"agent_id": agent.id})
    while (await receive_type(first, "agent"))["agent"]["status"] != "stopped":
        pass


# ------------------------------------------- managed outputs (task-64)

ROOM_SPEC = {"key": "room", "name": "Room", "platform": "sensor"}


async def test_hello_keeps_protocol_1_and_adds_revision_18(env: Env) -> None:
    """An integration of revision 1 checks ``protocol == 1`` only, and
    ignores the new fields: it still connects."""
    agent = await env.agent(name="Heating")
    await env.outputs.create(agent.id, "output", ROOM_SPEC)
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    assert (hello["protocol"], hello["revision"]) == (1, 18)
    [snapshot] = hello["agents"]
    [output] = snapshot["outputs"]
    assert (output["key"], output["platform"], output["value"]) == (
        "room",
        "sensor",
        None,
    )
    # The old commands still work on the same link.
    resp = await command(ws, 1, "ping")
    assert resp["success"] is True


async def _snapshot_of(
    ws: aiohttp.ClientWebSocketResponse, agent_id: str, value: Any
) -> dict[str, Any]:
    """The next ``agent`` snapshot of ``agent_id`` whose first output has
    ``value``. Agent creates send snapshots too, in any order."""
    while True:
        snap = await receive_type(ws, "agent")
        outputs = snap["agent"]["outputs"]
        if snap["agent"]["id"] != agent_id:
            continue
        if (outputs[0]["value"] if outputs else "<none>") == value:
            found: dict[str, Any] = snap["agent"]
            return found


async def test_an_output_change_sends_the_agent_snapshot(env: Env) -> None:
    agent = await env.agent(name="Heating")
    other = await env.agent(name="Other")
    await env.outputs.create(agent.id, "output", ROOM_SPEC)
    await env.outputs.create(other.id, "output", ROOM_SPEC)
    ws = await env.connect()
    await receive_type(ws, "hello")
    await env.outputs.set_values(agent.id, {"room": "Hall"}, context_id="ctx-1")
    snap = await _snapshot_of(ws, agent.id, "Hall")
    assert snap["outputs"][0]["context_id"] == "ctx-1"
    await env.outputs.set_values(agent.id, {"room": "Lounge"}, context_id="ctx-2")
    snap = await _snapshot_of(ws, agent.id, "Lounge")
    assert snap["outputs"][0]["context_id"] == "ctx-2"
    # The write of one agent never changes the output of the other agent.
    [other_out] = await env.outputs.link_outputs(other.id)
    assert other_out["value"] is None
    # A delete sends the snapshot without the output.
    [row] = await env.outputs.list_items(agent.id, "output")
    await env.outputs.delete(agent.id, "output", row["id"])
    snap = await _snapshot_of(ws, agent.id, "<none>")
    assert snap["outputs"] == []


async def test_a_machine_agent_value_reaches_the_snapshot(env: Env) -> None:
    """TASK-241.4: a value that a machine agent publishes on the channel path
    ``/outputs`` reaches its HA entity through the link, as for a code
    agent."""
    from hagent_app.machine.channel import (  # noqa: PLC0415 - this test only
        ChannelServer,
        ChannelServices,
    )
    from helpers.fake_incus import short_dir  # noqa: PLC0415 - this test only

    agent = await env.agent(name="Box", kind="machine")

    async def facts(_agent_id: str) -> dict[str, Any] | None:
        return {}

    server = ChannelServer(facts, ChannelServices(outputs=env.outputs))
    ws = await env.connect()
    await receive_type(ws, "hello")
    async with short_dir() as folder:
        sock = folder / "hagent.sock"
        await server.open(agent.id, sock, None)
        try:
            connector = aiohttp.UnixConnector(path=str(sock))
            async with aiohttp.ClientSession(connector=connector) as session:
                for method, path, body in (
                    ("PUT", "/outputs/room", {"name": "Room", "platform": "sensor"}),
                    ("POST", "/outputs/room/value", {"value": "Hall"}),
                ):
                    async with session.request(
                        method, f"http://hagent{path}", json=body
                    ) as response:
                        assert response.status in {200, 201}
        finally:
            await server.close_all()
    snap = await _snapshot_of(ws, agent.id, "Hall")
    assert snap["outputs"][0]["key"] == "room"
    assert snap["outputs"][0]["context_id"]


async def test_an_attribute_change_sends_the_agent_snapshot(env: Env) -> None:
    """TASK-152 (revision 9): the snapshot holds the attributes of each
    output. The same value with other attributes is a change: a new
    snapshot with the new context ID."""
    agent = await env.agent(name="Heating")
    await env.outputs.create(agent.id, "output", ROOM_SPEC)
    ws = await env.connect()
    await receive_type(ws, "hello")
    await env.outputs.set_values(
        agent.id, {"room": "Hall"}, context_id="c-1", attributes={"room": {"a": 1}}
    )
    snap = await _snapshot_of(ws, agent.id, "Hall")
    assert snap["outputs"][0]["attributes"] == {"a": 1}
    await env.outputs.set_values(
        agent.id, {"room": "Hall"}, context_id="c-2", attributes={"room": {"a": 2}}
    )
    snap = await _snapshot_of(ws, agent.id, "Hall")
    assert (snap["outputs"][0]["attributes"], snap["outputs"][0]["context_id"]) == (
        {"a": 2},
        "c-2",
    )


async def test_a_failed_output_read_leaves_the_outputs_field_out(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review M1: an empty list would delete each output entity in HA. A
    missing field tells the integration to change no output entity."""
    agent = await env.agent(name="Heating")
    await env.outputs.create(agent.id, "output", ROOM_SPEC)

    async def fail(agent_id: str) -> list[dict[str, Any]]:
        raise StoreError("unavailable", "database is locked")

    monkeypatch.setattr(env.outputs, "link_outputs", fail)
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    [snapshot] = hello["agents"]
    assert "outputs" not in snapshot
    assert snapshot["id"] == agent.id


async def test_a_shadow_code_agent_keeps_its_outputs_and_devices(env: Env) -> None:
    """TASK-150 AC1, AC3: the outputs and devices of a code agent are its own
    entities. The snapshot of a shadow agent holds them as in live mode, with
    the values that the agent sets, and a switch in either direction keeps
    them (revision 8)."""
    agent = await env.agent(name="Coder", kind="code")
    await env.outputs.create(agent.id, "device", {"key": "bed", "name": "Bed"})
    await env.outputs.create(agent.id, "output", {**ROOM_SPEC, "device": "bed"})
    ws = await env.connect()
    [live] = (await receive_type(ws, "hello"))["agents"]
    assert [o["key"] for o in live["outputs"]] == ["room"]
    assert [d["key"] for d in live["devices"]] == ["bed"]
    data = agent.definition.to_data()
    data["mode"] = "shadow"
    await env.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    shadow = await _snapshot_of(ws, agent.id, None)
    assert [o["key"] for o in shadow["outputs"]] == ["room"]
    assert [d["key"] for d in shadow["devices"]] == ["bed"]
    # A value that the shadow agent sets reaches the snapshot.
    await env.outputs.set_values(agent.id, {"room": "Hall"}, context_id="c-1")
    again = await _snapshot_of(ws, agent.id, "Hall")
    assert again["outputs"][0]["context_id"] == "c-1"
    await ws.close()
    fresh = await env.connect()
    [hello] = (await receive_type(fresh, "hello"))["agents"]
    assert [(o["key"], o["value"]) for o in hello["outputs"]] == [("room", "Hall")]
    assert [d["key"] for d in hello["devices"]] == ["bed"]
    data["mode"] = "live"
    await env.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))
    back = await _snapshot_of(fresh, agent.id, "Hall")
    assert [o["key"] for o in back["outputs"]] == ["room"]
    assert [d["key"] for d in back["devices"]] == ["bed"]
    await fresh.close()


async def test_a_blocked_code_agent_has_the_status_error(env: Env) -> None:
    """TASK-66.8.1 AC4: a blocked fingerprint sets the status ``error`` and
    the snapshot field ``blocked``; an event of the topic ``code_wakes``
    sends the new snapshot. A pipeline agent has no field."""
    agent = await env.agent(name="Coder", kind="code")
    pipeline = await env.agent(name="Heating")
    blocked: dict[str, tuple[str, ...]] = {}

    async def source(agent_id: str) -> tuple[str, ...]:
        return blocked.get(agent_id, ())

    env.link._blocked = source
    ws = await env.connect()
    by_id = {a["id"]: a for a in (await receive_type(ws, "hello"))["agents"]}
    assert (by_id[agent.id]["status"], by_id[agent.id]["blocked"]) == ("idle", [])
    assert "blocked" not in by_id[pipeline.id]
    blocked[agent.id] = ("limit:wall:event",)
    env.events.publish("code_wakes", "blocked", agent.id)
    snap = await receive_type(ws, "agent")
    while snap["agent"]["id"] != agent.id:
        snap = await receive_type(ws, "agent")
    assert snap["agent"]["status"] == "error"
    assert snap["agent"]["blocked"] == ["limit:wall:event"]
    await ws.close()


async def test_the_open_pins_are_in_the_snapshot(env: Env) -> None:
    """TASK-158: the snapshot of a code agent has ``pins`` (revision 11), the
    count and the titles of its open pins. An event of the topic ``pins``
    sends the new snapshot. A pipeline agent has no field, and a read that
    fails leaves the field out."""
    agent = await env.agent(name="Coder", kind="code")
    pipeline = await env.agent(name="Heating")
    titles: list[str] = []

    async def source(_agent_id: str) -> dict[str, Any]:
        return {"open": len(titles), "titles": list(titles)}

    env.link.pins = source
    ws = await env.connect()
    by_id = {a["id"]: a for a in (await receive_type(ws, "hello"))["agents"]}
    assert by_id[agent.id]["pins"] == {"open": 0, "titles": []}
    assert "pins" not in by_id[pipeline.id]
    titles.append("Room order")
    env.events.publish("pins", "pinned", agent.id)
    snap = await receive_type(ws, "agent")
    while snap["agent"]["id"] != agent.id:
        snap = await receive_type(ws, "agent")
    assert snap["agent"]["pins"] == {"open": 1, "titles": ["Room order"]}

    async def broken(_agent_id: str) -> dict[str, Any]:
        raise RuntimeError

    # A failed read leaves the field out and keeps the rest of the snapshot.
    env.link.pins = broken
    env.events.publish("pins", "pinned", agent.id)
    snap = await receive_type(ws, "agent")
    while snap["agent"]["id"] != agent.id:
        snap = await receive_type(ws, "agent")
    assert "pins" not in snap["agent"]
    assert snap["agent"]["blocked"] == []
    await ws.close()


async def test_a_spent_budget_is_in_the_snapshot(env: Env) -> None:
    """TASK-131: the snapshot lists the spent budgets of the agent and has
    the status ``budget_spent``. A change of the settings (a new budget)
    sends the snapshots again, and an empty list clears them. A read
    failure leaves the field out."""
    agent = await env.agent(name="Heating")
    spent: dict[str, list[dict[str, Any]]] = {}
    fail = [False]

    async def source(agent_id: str) -> list[dict[str, Any]]:
        if fail[0]:
            raise RuntimeError
        return spent.get(agent_id, [])

    env.link._budgets = source
    ws = await env.connect()
    [snap] = (await receive_type(ws, "hello"))["agents"]
    assert (snap["status"], snap["budgets"]) == ("idle", [])
    item = {
        "scope": "installation",
        "budget_usd": 5.0,
        "spent_usd": 5.01,
        "resets_at": "2026-12-03T00:00:00+00:00",
    }
    spent[agent.id] = [item]
    env.events.publish("settings", "updated", "settings")
    snap = (await receive_type(ws, "agent"))["agent"]
    assert (snap["status"], snap["budgets"]) == ("budget_spent", [item])
    spent.clear()
    env.events.publish("settings", "updated", "settings")
    snap = (await receive_type(ws, "agent"))["agent"]
    assert (snap["status"], snap["budgets"]) == ("idle", [])
    fail[0] = True
    env.events.publish("agents", "updated", agent.id)
    snap = (await receive_type(ws, "agent"))["agent"]
    assert "budgets" not in snap
    await ws.close()


async def test_the_hello_clears_the_approval_delivery_issue(env: Env) -> None:
    """TASK-159: the app has no approvals. Each ``hello`` holds an empty
    approval delivery list, so that an integration of revision 7 or later
    (TASK-138) clears its delivery repair issue. The app sends no
    ``approval_delivery`` message."""
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    assert hello["approval_delivery"] == []
    await ws.close()


async def test_the_hello_and_a_message_send_the_credit_balance(env: Env) -> None:
    """TASK-186 (revision 12): each ``hello`` holds the credit balance, and
    a change of its low state sends the message ``credit``. The
    integration raises one repair issue while ``low`` is true."""
    status: dict[str, Any] | None = None
    env.link.credit = lambda: status
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    # No OpenRouter key: never low.
    assert hello["credit"] == {
        "low": False,
        "balance_usd": None,
        "threshold_usd": None,
    }
    await ws.close()
    # A key, but no read yet (an app start): low is null, so that the
    # integration keeps an open issue until the first read.
    status = {"low": False, "balance_usd": None, "threshold_usd": 5.0}
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    assert hello["credit"]["low"] is None
    status = {"low": True, "balance_usd": 2.5, "threshold_usd": 5.0, "error": None}
    env.link.credit_changed()
    message = await receive_type(ws, "credit")
    assert message["credit"] == {
        "low": True,
        "balance_usd": 2.5,
        "threshold_usd": 5.0,
    }
    await ws.close()


async def test_the_hello_and_a_message_send_the_installation_budgets(
    env: Env,
) -> None:
    """TASK-208.6 (revision 14): each ``hello`` lists the spent budgets of
    the harnesses. A change of the list sends
    the message ``installation_budgets`` after a run, a settings change or
    a tick. The same list sends no message again. A read failure leaves
    the field out of the ``hello`` and sends no message."""
    spent: list[dict[str, Any]] = []
    fail = [False]

    async def source() -> list[dict[str, Any]]:
        if fail[0]:
            raise RuntimeError
        return [dict(b) for b in spent]

    env.link.installation_budgets = source
    agent = await env.agent(name="Heating")
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    assert hello["installation_budgets"] == []
    code = {
        "scope": "installation",
        "harness": "code",
        "budget_usd": 5.0,
        "spent_usd": 5.02,
        "resets_at": "2026-12-10T00:00:00+00:00",
    }
    pipeline = {
        "scope": "installation",
        "harness": "pipeline",
        "budget_usd": 1.0,
        "spent_usd": 1.0,
        "resets_at": "2026-12-10T00:00:00+00:00",
    }
    spent.append(code)
    env.events.publish("settings", "updated", "settings")
    message = await receive_type(ws, "installation_budgets")
    assert message["installation_budgets"] == [code]
    # A run end checks the list again.
    spent.append(pipeline)
    await command(ws, 1, "invoke", agent_id=agent.id, text="ok")
    message = await receive_type(ws, "installation_budgets")
    assert message["installation_budgets"] == [code, pipeline]
    # The same list sends no message: the next message is the empty list.
    env.events.publish("settings", "updated", "settings")
    await receive_type(ws, "agent")
    spent.clear()
    env.events.publish("settings", "updated", "settings")
    message = await receive_type(ws, "installation_budgets")
    assert message["installation_budgets"] == []
    await ws.close()
    fail[0] = True
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    assert "installation_budgets" not in hello
    # Review S2: after a hello without the field, the next good read sends
    # the list, also when it equals the list of the last connection.
    fail[0] = False
    env.events.publish("settings", "updated", "settings")
    message = await receive_type(ws, "installation_budgets")
    assert message["installation_budgets"] == []
    await ws.close()


async def test_the_snapshot_has_the_git_size_warning(env: Env) -> None:
    """TASK-66.21 (revision 14): the snapshot of a code agent has
    ``repo_size``, an object above the warning limit and null at or below
    it. ``repo_size_changed`` sends the snapshot. Before the first measure
    and for a pipeline agent, the field is not there."""
    agent = await env.agent(name="Coder", kind="code")
    pipeline = await env.agent(name="Heating")
    sizes: dict[str, Any] = {agent.id: None}
    env.link.repo_size = lambda agent_id: sizes.get(agent_id, "unknown")
    ws = await env.connect()
    by_id = {a["id"]: a for a in (await receive_type(ws, "hello"))["agents"]}
    assert by_id[agent.id]["repo_size"] is None
    assert "repo_size" not in by_id[pipeline.id]
    sizes[agent.id] = {"git_mb": 9000, "warning_mb": 8192}
    env.link.repo_size_changed(agent.id)
    snap = await receive_type(ws, "agent")
    while snap["agent"]["id"] != agent.id:
        snap = await receive_type(ws, "agent")
    assert snap["agent"]["repo_size"] == {"git_mb": 9000, "warning_mb": 8192}
    del sizes[agent.id]
    env.link.repo_size_changed(agent.id)
    snap = await receive_type(ws, "agent")
    while snap["agent"]["id"] != agent.id:
        snap = await receive_type(ws, "agent")
    assert "repo_size" not in snap["agent"]
    await ws.close()


async def test_the_hello_and_a_message_send_the_database_size(env: Env) -> None:
    """TASK-219 (revision 13): each ``hello`` holds the database size, and a
    change of its large state sends the message ``database``. The
    integration raises one repair issue while ``large`` is true."""
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    # No reader: no read yet, so the integration changes no issue.
    assert hello["database"]["large"] is None
    await ws.close()
    state = {"large": True, "used_mb": 5000.0, "file_mb": 12000.0, "threshold_mb": 4096}
    env.link.database = lambda: state
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    assert hello["database"] == state
    state = {**state, "large": False, "used_mb": 2000.0}
    env.link.database_changed()
    message = await receive_type(ws, "database")
    assert message["database"] == state
    await ws.close()


async def test_a_failed_credit_read_sends_no_low_state(env: Env) -> None:
    def broken() -> dict[str, Any] | None:
        raise RuntimeError

    env.link.credit = broken
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    assert hello["credit"]["low"] is False
    await ws.close()


async def test_a_too_large_snapshot_goes_without_its_outputs(
    env: Env, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Review M2 and R2: the app never sends a frame that the peer refuses.
    The snapshot says that it left out the outputs, and the log gets one
    line for each change of that state, not one for each snapshot."""
    caplog.set_level(logging.INFO, logger="hagent_app.link.component")
    agent = await env.agent(name="Heating")
    small = await env.agent(name="Small")
    await env.outputs.create(agent.id, "output", ROOM_SPEC)
    await env.outputs.set_values(agent.id, {"room": "x" * 255}, context_id="c-1")
    await env.outputs.create(small.id, "output", ROOM_SPEC)
    monkeypatch.setattr(link_component, "MAX_OUTPUTS_BYTES", 400)
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    by_id = {a["id"]: a for a in hello["agents"]}
    assert "outputs" not in by_id[agent.id]
    assert by_id[agent.id]["outputs_withheld"] is True
    assert [o["key"] for o in by_id[small.id]["outputs"]] == ["room"]
    assert "outputs_withheld" not in by_id[small.id]
    # Review R6: a large last result does not hide small outputs.
    link = env.link
    link._last[small.id] = {"status": "ok", "result": "y" * 2000}
    snap = await link._snapshot(await env.agents.get(small.id))
    assert "outputs" in snap
    # More snapshots of the large agent add no log line.
    for _ in range(3):
        await link._snapshot(await env.agents.get(agent.id))
    errors = [
        r
        for r in caplog.records
        if r.levelname == "ERROR" and agent.id in r.getMessage()
    ]
    assert len(errors) == 1
    # When the outputs fit again, the snapshot has them and no flag.
    monkeypatch.setattr(link_component, "MAX_OUTPUTS_BYTES", 1024 * 1024)
    snap = await link._snapshot(await env.agents.get(agent.id))
    assert snap["outputs"][0]["value"] == "x" * 255
    assert "outputs_withheld" not in snap
    assert any(
        r.levelname == "INFO" and "again" in r.getMessage() for r in caplog.records
    )


def test_a_too_large_hello_leaves_out_the_outputs_of_the_largest_agents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def snap(agent_id: str, size: int) -> dict[str, Any]:
        return {"id": agent_id, "outputs": [{"key": "a", "value": "x" * size}]}

    hello: dict[str, Any] = {
        "type": "hello",
        "agents": [snap("small", 10), snap("big", 2000), snap("mid", 900)],
    }
    monkeypatch.setattr(link_component, "MAX_MESSAGE_BYTES", 1500)
    assert [i for i, _ in link_component._fit_hello(hello)] == ["big"]
    kept = [a["id"] for a in hello["agents"] if "outputs" in a]
    assert kept == ["small", "mid"]
    assert [a.get("outputs_withheld") for a in hello["agents"]] == [None, True, None]
    assert link_component._size(hello) <= 1500
    # Review R6: the sum of the agent sizes is the exact size of the hello.
    big: dict[str, Any] = {
        "type": "hello",
        "agents": [snap("a", 600), snap("b", 600), snap("c", 10)],
    }
    exact = link_component._size(big)
    monkeypatch.setattr(link_component, "MAX_MESSAGE_BYTES", exact)
    assert link_component._fit_hello(big) == []
    monkeypatch.setattr(link_component, "MAX_MESSAGE_BYTES", exact - 1)
    assert [i for i, _ in link_component._fit_hello(big)] == ["b"]
    # A hello that fits stays the same.
    fits: dict[str, Any] = {"type": "hello", "agents": [snap("small", 10)]}
    link_component._fit_hello(fits)
    assert "outputs" in fits["agents"][0]


# ------------------------------------------------------ declared inputs


INPUTS_TOML = """
[inputs.too_cold]
platform = "button"
name = "Too cold"
icon = "mdi:snowflake"

[inputs.mode]
platform = "select"
name = "Mode"
options = ["eco", "comfort"]
initial = "eco"

[inputs.target]
platform = "number"
name = "Target"
min = 15
max = 25
step = 0.5
unit = "°C"

[inputs.note]
platform = "text"
name = "Note"
max = 40

[inputs.boost]
platform = "switch"
name = "Boost"
"""
USER = "0123456789abcdef0123456789abcdef"
CONTEXT = "01JABCDEFGHJKMNPQRSTVWXYZ1"


@dataclass
class InputCode:
    """The code runtime of the router: it records each invocation."""

    requests: list[InvocationRequest] = field(default_factory=list)

    def enabled(self) -> bool:
        return True

    async def invoke(
        self, agent: Agent, invocation_id: str, request: InvocationRequest
    ) -> Any:
        from hagent_app.code.runtime import CodeOutcome  # noqa: PLC0415

        self.requests.append(request)
        return CodeOutcome(ok=True, record=None)  # type: ignore[arg-type]


async def _input_agent(env: Env, **changes: Any) -> tuple[Agent, InputCode]:
    from hagent_app.code.agent_toml import Declarations, parse  # noqa: PLC0415
    from hagent_app.code.declarations import _put_last_valid  # noqa: PLC0415

    agent = await env.agent(kind="code", **changes)
    decl = parse(INPUTS_TOML.encode())
    assert isinstance(decl, Declarations), decl
    await env.ctx.db.run(lambda c: _put_last_valid(c, agent.id, decl))
    code = InputCode()
    env.router.code = code
    return agent, code


async def _inputs_of(
    ws: aiohttp.ClientWebSocketResponse, agent_id: str
) -> list[dict[str, Any]]:
    while True:
        snap = await receive_type(ws, "agent")
        if snap["agent"]["id"] == agent_id and snap["agent"].get("inputs"):
            found: list[dict[str, Any]] = snap["agent"]["inputs"]
            return found


@pytest.mark.parametrize(
    ("key", "value", "stored"),
    [
        ("too_cold", None, None),
        ("mode", "comfort", "comfort"),
        ("target", 21.5, 21.5),
        ("target", 22.0, 22),
        ("note", "window open", "window open"),
        ("boost", True, True),
        ("boost", False, False),
    ],
)
async def test_each_input_change_starts_one_invocation(
    env: Env, key: str, value: Any, stored: Any
) -> None:
    """AC2: the command stores the value and starts one invocation with the
    input ID, the value and the user ID."""
    agent, code = await _input_agent(env)
    ws = await env.connect()
    await receive_type(ws, "hello")
    resp = await command(
        ws,
        1,
        "input",
        agent_id=agent.id,
        key=key,
        value=value,
        user_id=USER,
        context_id=CONTEXT,
    )
    assert resp["success"], resp
    assert resp["data"]["status"] == "queued"
    await wait_until(lambda: len(code.requests) == 1)
    [request] = code.requests
    assert request.source == "input"
    block = request.turn_data["input"]
    assert block["id"] == key
    assert block["value"] == stored
    assert type(block["value"]) is type(stored)
    assert block["user_id"] == USER
    assert block["context_id"] == CONTEXT
    await asyncio.sleep(0.05)
    assert len(code.requests) == 1
    if key != "too_cold":
        assert (await env.inputs.values(agent.id))[key] == stored
    item = next(i for i in await env.inputs.link_inputs(agent.id) if i["key"] == key)
    assert item["value"] == stored
    assert item["value_at"] is not None
    assert (item["user_id"], item["context_id"]) == (USER, CONTEXT)


@pytest.mark.parametrize(
    ("key", "value", "code"),
    [
        ("missing", "x", "unknown_input"),
        ("mode", "hot", "invalid_value"),
        ("target", 30, "invalid_value"),
        ("target", True, "invalid_value"),
        # Review N1: float() of this int raises OverflowError.
        ("target", 10**400, "invalid_value"),
        ("note", "x" * 41, "invalid_value"),
        ("boost", "on", "invalid_value"),
        ("too_cold", 1, "invalid_value"),
    ],
)
async def test_an_input_outside_its_declaration_is_refused(
    env: Env, key: str, value: Any, code: str
) -> None:
    """The app checks each change against the declaration: it never trusts
    the integration. A refused change stores nothing and starts nothing."""
    agent, runner = await _input_agent(env)
    ws = await env.connect()
    await receive_type(ws, "hello")
    resp = await command(ws, 1, "input", agent_id=agent.id, key=key, value=value)
    assert not resp["success"]
    assert resp["error"]["code"] == code
    await asyncio.sleep(0.05)
    assert runner.requests == []
    assert await env.inputs.values(agent.id) == {
        "boost": None,
        "mode": "eco",
        "note": None,
        "target": None,
    }


async def test_a_pipeline_agent_has_no_inputs(env: Env) -> None:
    agent = await env.agent()
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    assert hello["agents"][0]["inputs"] == []
    resp = await command(ws, 1, "input", agent_id=agent.id, key="mode", value="eco")
    assert resp["error"]["code"] == "unknown_input"


async def test_a_shadow_agent_keeps_its_inputs_and_runs_them(env: Env) -> None:
    """A shadow agent has no output entities, but its inputs stay: they are
    the input of a person, not a write of the agent."""
    agent, code = await _input_agent(env, mode="shadow")
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    [snap] = hello["agents"]
    assert snap["outputs"] == []
    assert [i["key"] for i in snap["inputs"]] == [
        "boost",
        "mode",
        "note",
        "target",
        "too_cold",
    ]
    resp = await command(ws, 1, "input", agent_id=agent.id, key="too_cold")
    assert resp["success"], resp
    await wait_until(lambda: len(code.requests) == 1)


async def test_a_value_change_sends_the_snapshot_with_the_inputs(env: Env) -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    agent, _code = await _input_agent(env)
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    [snap] = hello["agents"]
    item = next(i for i in snap["inputs"] if i["key"] == "too_cold")
    assert set(item) == set(fixture["agent"]["agent"]["inputs"][0])
    assert item["value_at"] is None
    resp = await command(
        ws,
        1,
        "input",
        **{k: v for k, v in fixture["input"].items() if k != "id"}
        | {"agent_id": agent.id},
    )
    assert set(resp) == set(fixture["input_response"])
    assert set(resp["data"]) == set(fixture["input_response"]["data"])
    inputs = await _inputs_of(ws, agent.id)
    while next(i for i in inputs if i["key"] == "too_cold")["value_at"] is None:
        inputs = await _inputs_of(ws, agent.id)


async def test_a_disabled_agent_keeps_the_value_and_refuses_the_run(
    env: Env,
) -> None:
    agent, code = await _input_agent(env)
    await env.agents.set_enabled(agent.id, False)
    ws = await env.connect()
    await receive_type(ws, "hello")
    resp = await command(ws, 1, "input", agent_id=agent.id, key="boost", value=True)
    assert resp["success"]
    assert resp["data"]["status"] == "error"
    assert code.requests == []
    assert (await env.inputs.values(agent.id))["boost"] is True
    # An agent delete removes the stored input values (review N6).
    await env.agents.delete(agent.id, "delete")
    rows = await env.ctx.db.run(
        lambda c: c.execute(
            "SELECT COUNT(*) FROM code_input_values WHERE agent_id = ?", (agent.id,)
        ).fetchone()
    )
    assert rows[0] == 0


async def test_an_invoke_cannot_forge_the_input_block(env: Env) -> None:
    """The app owns ``data.input``: only the command ``input`` sets it."""
    request = InvocationRequest(
        "a1", "invoke", data={"input": {"id": "mode", "value": "x"}, "keep": 1}
    )
    assert request.turn_data == {"keep": 1}
    other = InvocationRequest(
        "a1", "input", data={"input": {"id": "forged"}}, caller={"input": {"id": "k"}}
    )
    assert other.turn_data == {"input": {"id": "k"}}


async def test_the_snapshot_holds_the_devices_with_the_outputs(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Revision 6 (TASK-137): the snapshot lists the managed devices next to
    the outputs, and each output names its device. A device change sends
    the snapshot again. A failed read leaves out both fields."""
    agent = await env.agent(name="Climate")
    await env.outputs.create(agent.id, "device", {"key": "bed", "name": "Bed"})
    await env.outputs.create(agent.id, "output", {**ROOM_SPEC, "device": "bed"})
    ws = await env.connect()
    [snapshot] = (await receive_type(ws, "hello"))["agents"]
    assert snapshot["devices"] == [
        {"key": "bed", "name": "Bed", "suggested_area": None, "model": None}
    ]
    assert snapshot["outputs"][0]["device"] == "bed"
    await env.outputs.create(agent.id, "device", {"key": "hall", "name": "Hall"})
    while True:
        snap = (await receive_type(ws, "agent"))["agent"]
        if snap["id"] == agent.id and len(snap["devices"]) == 2:
            break

    async def fail(agent_id: str) -> list[dict[str, Any]]:
        raise StoreError("unavailable", "database is locked")

    monkeypatch.setattr(env.outputs, "link_devices", fail)
    await ws.close()
    ws = await env.connect()
    [snapshot] = (await receive_type(ws, "hello"))["agents"]
    assert "outputs" not in snapshot
    assert "devices" not in snapshot


# ------------------------------------------------ run durations (TASK-153)


def _insert_run(  # noqa: PLR0913 - one argument for each column
    conn: Any,
    agent_id: str,
    inv_id: str,
    *,
    source: str,
    path: str | None,
    start: int,
    seconds: float,
    status: str = "ok",
) -> None:
    started = f"2026-12-04T10:00:{start:02d}+00:00"
    finished = (
        datetime.fromisoformat(started) + timedelta(seconds=seconds)
    ).isoformat()
    turn = source.startswith("wake:")
    conn.execute(
        "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
        " dry_run, request, created_at, started_at, finished_at, status, path)"
        " VALUES (?, ?, ?, ?, ?, 0, '{}', ?, ?, ?, ?, ?)",
        (
            inv_id,
            agent_id,
            f"{agent_id}/wake" if turn else agent_id,
            source,
            "wake" if turn else source,
            started,
            started,
            finished,
            status,
            path,
        ),
    )


def test_duration_data_gives_the_last_run_and_the_rolling_figures() -> None:
    """AC2: the last run by end time, the mean and the 95th percentile
    (nearest rank) of the window. A row with a bad time is skipped."""
    base = datetime(2026, 12, 4, tzinfo=UTC)
    rows: list[tuple[Any, ...]] = [
        (
            f"i{n}",
            "schedule",
            "ok",
            base.isoformat(),
            (base + timedelta(seconds=n)).isoformat(),
        )
        for n in range(1, 101)
    ]
    rows.append(("bad", "event", "ok", "not a time", base.isoformat()))
    data = durations.duration_data(rows)
    assert data == {
        "invocation_id": "i100",
        "kind": "schedule",
        "status": "ok",
        "duration_s": 100.0,
        "ended_at": (base + timedelta(seconds=100)).isoformat(),
        "count": 100,
        "mean_s": 50.5,
        "p95_s": 95.0,
    }
    assert durations.duration_data([]) is None
    assert durations.kind_of("wake:chat+schedule") == "chat+schedule"


async def test_the_snapshot_holds_the_duration_of_the_last_invocation(
    env: Env,
) -> None:
    """AC1, AC2: after an invocation ends, the snapshot holds its duration
    object. A pipeline agent has no ``last_turn``."""
    agent = await env.agent(name="Heating")
    ws = await env.connect()
    [hello] = (await receive_type(ws, "hello"))["agents"]
    assert hello["last_invocation"] is None
    assert "last_turn" not in hello
    resp = await command(ws, 1, "invoke", agent_id=agent.id, text="ok")
    inv_id = resp["data"]["invocation_id"]
    snap = (await receive_type(ws, "agent"))["agent"]
    while snap["last_invocation"] is None:
        snap = (await receive_type(ws, "agent"))["agent"]
    last = snap["last_invocation"]
    assert (last["invocation_id"], last["kind"], last["status"]) == (
        inv_id,
        "invoke",
        "ok",
    )
    assert last["count"] == 1
    assert last["duration_s"] >= 0
    assert last["mean_s"] == last["p95_s"] == last["duration_s"]
    assert datetime.fromisoformat(last["ended_at"]) <= datetime.now(UTC)


async def test_a_code_agent_reports_turns_apart_from_handler_runs(env: Env) -> None:
    """AC3: the turn rows of a code agent go to ``last_turn``. Chat
    invocations (answered, refused or cancelled) and forks are not handler
    runs."""
    agent = await env.agent(name="Coder", kind="code")

    def write(conn: Any) -> None:
        with conn:
            _insert_run(
                conn,
                agent.id,
                "h1",
                source="schedule",
                path="code",
                start=0,
                seconds=0.5,
            )
            _insert_run(
                conn, agent.id, "h2", source="event", path="code", start=10, seconds=1.5
            )
            _insert_run(
                conn,
                agent.id,
                "c1",
                source="chat",
                path="conversation",
                start=20,
                seconds=30,
            )
            _insert_run(
                conn, agent.id, "f1", source="fork", path="code", start=21, seconds=30
            )
            # A refused chat and a chat that an operator cancelled while it
            # waited: no turn answered them, but they are not handler runs.
            _insert_run(
                conn,
                agent.id,
                "c2",
                source="chat",
                path=None,
                start=22,
                seconds=0,
                status="error",
            )
            _insert_run(
                conn,
                agent.id,
                "c3",
                source="chat",
                path=None,
                start=23,
                seconds=180,
                status="cancelled",
            )
            _insert_run(
                conn,
                agent.id,
                f"code-{agent.id}-1",
                source="wake:schedule",
                path="conversation",
                start=1,
                seconds=2,
            )
            _insert_run(
                conn,
                agent.id,
                f"code-{agent.id}-2",
                source="wake:chat+schedule",
                path="conversation",
                start=20,
                seconds=4,
                status="error",
            )

    await env.ctx.db.run(write)
    ws = await env.connect()
    [hello] = (await receive_type(ws, "hello"))["agents"]
    handler = hello["last_invocation"]
    assert (handler["invocation_id"], handler["kind"], handler["count"]) == (
        "h2",
        "event",
        2,
    )
    assert (handler["duration_s"], handler["mean_s"], handler["p95_s"]) == (
        1.5,
        1.0,
        1.5,
    )
    turn = hello["last_turn"]
    assert (turn["invocation_id"], turn["kind"], turn["status"]) == (
        f"code-{agent.id}-2",
        "chat+schedule",
        "error",
    )
    assert (turn["duration_s"], turn["count"], turn["mean_s"]) == (4.0, 2, 3.0)
    assert turn["ended_at"] == "2026-12-04T10:00:24+00:00"


async def test_the_duration_queries_read_only_the_newest_rows(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both queries read at most ``SCAN_ROWS`` rows of the agent, so their
    cost does not grow with the age of the agent."""
    agent = await env.agent(name="Coder")
    monkeypatch.setattr(durations, "SCAN_ROWS", 2)

    def check(conn: Any) -> None:
        with conn:
            for n in range(3):
                _insert_run(
                    conn,
                    agent.id,
                    f"t{n}",
                    source="wake:schedule",
                    path="conversation",
                    start=n,
                    seconds=1,
                )
                _insert_run(
                    conn,
                    agent.id,
                    f"h{n}",
                    source="schedule",
                    path="code",
                    start=n,
                    seconds=1,
                )
        turn = durations.last_turn(conn, agent.id)
        run = durations.last_invocation(conn, agent.id, code=True)
        assert turn is not None
        assert run is not None
        assert turn["count"] + run["count"] == 2

    await env.ctx.db.run(check)


async def test_run_marks_send_at_most_one_snapshot_per_interval(env: Env) -> None:
    """AC4: the app reads the duration fields at most once in each
    ``agent_update_seconds``. A status change inside the interval still
    sends the snapshot at once, with the cached durations. One deferred
    snapshot at the end of the interval holds the fresh durations."""
    interval = 3.0
    env.link._config = LinkConfig(agent_update_seconds=interval)
    loop = asyncio.get_running_loop()
    agent = await env.agent(name="Heating")
    ws = await env.connect()
    [hello] = (await receive_type(ws, "hello"))["agents"]
    read = loop.time()
    assert hello["last_invocation"] is None
    env.turns.gated = True
    await command(ws, 1, "invoke", agent_id=agent.id, text="ok", wait=False)
    # The start of the run sends at once.
    first = (await receive_type(ws, "agent"))["agent"]
    assert (first["status"], first["last_invocation"]) == ("running", None)
    env.turns.gated = False
    env.turns.release.set()
    result = (await receive_type(ws, "result"))["result"]
    # The end of the run sends at once: the new status and last result,
    # and the cached durations.
    snap = (await receive_type(ws, "agent"))["agent"]
    assert loop.time() - read < interval
    assert snap["status"] == "idle"
    assert snap["last_result"]["invocation_id"] == result["invocation_id"]
    assert snap["last_invocation"] is None
    assert agent.id in env.link._deferred
    # The end of the run can send one more snapshot at once (activity and
    # result). The deferred snapshot at the end of the interval holds the
    # fresh durations.
    while (snap := (await receive_type(ws, "agent"))["agent"])[
        "last_invocation"
    ] is None:
        assert loop.time() - read < interval
    assert loop.time() - read >= interval * 0.9
    assert snap["last_invocation"]["invocation_id"] == result["invocation_id"]
    assert agent.id not in env.link._deferred


async def test_no_snapshot_has_durations_older_than_its_last_result(
    env: Env,
) -> None:
    """The snapshot reads ``last_invocation`` from the database after the
    router wrote the end of the run, so it never names an older run than
    ``last_result``. It can name a newer run: the run can end while the
    app builds the snapshot. The next snapshot then holds both."""
    agent = await env.agent(name="Heating")
    ws = await env.connect()
    await receive_type(ws, "hello")
    order: list[str | None] = [None]
    for n in (1, 2):
        resp = await command(ws, n, "invoke", agent_id=agent.id, text="ok")
        order.append(resp["data"]["invocation_id"])
        while True:
            snap = (await receive_type(ws, "agent"))["agent"]
            result = (snap["last_result"] or {}).get("invocation_id")
            run = (snap["last_invocation"] or {}).get("invocation_id")
            assert order.index(run) >= order.index(result)
            if result == order[-1]:
                break
        assert run == order[-1]
    assert snap["last_invocation"]["count"] == 2


# ------------------------------------------------- radio tap (TASK-254.1)


async def test_hello_has_the_radio_tap_off_by_default(env: Env) -> None:
    ws = await env.connect()
    hello = await receive_type(ws, "hello")
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert hello["radio"] == fixture["hello"]["radio"]
    assert hello["radio"]["bluetooth"]["enabled"] is False


async def test_radio_records_reach_the_sink(env: Env, tmp_path: Path) -> None:
    """The example ``radio_records`` command of the shared fixture: the app
    answers ``{}`` and the radio store (TASK-254.2) keeps the records."""
    from hagent_app.radio import RadioConfig  # noqa: PLC0415
    from hagent_app.radio.store import RadioStore  # noqa: PLC0415

    # No sink: the link takes the records and has no counts.
    assert env.link.radio_stats()["counts"] is None
    # The fixture records are from 2026-01-01: a long window keeps them.
    store = RadioStore(
        RadioConfig(flush_seconds=0.05, long_window_days=3650),
        tmp_path / "radio.sqlite",
    )
    await store.open()
    env.link.radio_sink = store
    try:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        ws = await env.connect()
        await receive_type(ws, "hello")
        body = {
            k: v for k, v in fixture["radio_records"].items() if k not in {"id", "type"}
        }
        resp = await command(ws, 1, "radio_records", **body)
        assert resp == {**fixture["radio_records_response"], "id": 1}
        stats = env.link.radio_stats()
        assert stats["settings"] == fixture["hello"]["radio"]
        counts = stats["counts"]
        assert (counts["messages"], counts["records"], counts["invalid"]) == (1, 2, 0)
        page: dict[str, Any] = {"records": []}
        for _ in range(100):
            page = await store.records_after(after_seq=0)
            if len(page["records"]) == 2:
                break
            await asyncio.sleep(0.02)
        sent = body["scanners"][0]
        assert [r["address"] for r in page["records"]] == [
            r["address"] for r in sent["records"]
        ]
        assert [s["source"] for s in await store.scanners()] == [sent["source"]]

        # A bad record is dropped and counted; a bad message is refused.
        bad = {"source": "bluetooth", "scanners": [{"source": "AA", "records": [{}]}]}
        resp = await command(ws, 2, "radio_records", **bad)
        assert resp["success"] is True
        assert env.link.radio_stats()["counts"]["invalid"] == 1
        resp = await command(ws, 3, "radio_records", source="zigbee", scanners=[])
        assert resp["success"] is False
        assert resp["error"]["code"] == "invalid_message"

        # The link goes down after records came: the store opens a gap row
        # (TASK-254.2 fix round, I-4).
        await ws.close()
        down: list[dict[str, Any]] = []
        for _ in range(100):
            down = [g for g in await store.gaps() if g["reason"] == "link_down"]
            if down:
                break
            await asyncio.sleep(0.02)
        assert len(down) == 1
        assert down[0]["to"] is None
    finally:
        await store.stop()


async def test_set_radio_sends_the_settings(env: Env) -> None:
    from hagent_app.radio import RadioConfig  # noqa: PLC0415

    ws = await env.connect()
    await receive_type(ws, "hello")
    env.link.set_radio(RadioConfig(bluetooth=True, interval_seconds=2.0))
    message = await receive_type(ws, "radio")
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert set(message) == set(fixture["radio"])
    assert set(message["radio"]["bluetooth"]) == set(
        fixture["radio"]["radio"]["bluetooth"]
    )
    assert message["radio"]["bluetooth"]["enabled"] is True
    assert message["radio"]["bluetooth"]["interval_seconds"] == 2.0
