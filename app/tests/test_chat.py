"""The chat screen API (task-23, task-33: one chat for each agent).

Each test runs real chat turns: the router, the turn runner, the tool
executor, the approval service and FakeHA, with a scripted model. No test
needs a live HA or a provider API.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer
from hagent_app.agents import Agent
from hagent_app.app import App, default_components
from hagent_app.chat import ChatComponent
from hagent_app.chat import queries as chat_queries
from hagent_app.config import Config, ConfigError
from hagent_app.http import HttpServer
from hagent_app.link.protocol import LinkError, parse_invoke
from hagent_app.providers.errors import BudgetExceededError
from hagent_app.providers.meter import OperatorTurn, current_operator, current_purpose
from hagent_app.router import (
    NoRules,
    RouterComponent,
    RouterConfig,
    RuleOutcome,
    RuleRequest,
)
from hagent_app.router.component import _router_config as router_config
from hagent_app.router.models import InvocationRequest
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source, discover
from hagent_app.tools import StateView
from hagent_app.turns import TurnHistory, TurnInput, TurnResult, TurnRunner
from hagent_app.turns.epochs import EpochChange
from helpers.fake_ha import FakeHA
from helpers.wait import wait_until
from pydantic_ai.messages import ModelResponse
from test_approvals import APPROVE, APPROVER, CALL, approval_env, light_calls
from test_approvals import Env as ApprovalEnv
from test_turns import TWO_MODELS, Call, Models, Script, text, tool

SECRET = "sk-test-secret-value-0123456789"
# The migration that drops chat_conversations (task-33).
CHAT_SINGLE = 404


class RealTurns:
    """The parts of ``TurnsComponent`` that the router and the chat use."""

    def __init__(self, runner: TurnRunner, history: TurnHistory) -> None:
        self.runner = runner
        self.history = history

    async def run_turn(
        self, agent: Agent, turn: TurnInput, *, states: StateView | None = None
    ) -> TurnResult:
        return await self.runner.run_turn(agent, turn, states=states)

    async def start_epoch(self, agent: Agent) -> EpochChange:
        return await self.runner.start_epoch(agent)


class MeteredModels(Models):
    """Models that record the agent ID of each model and the call purpose.

    The app model factory meters each call against the budget of this
    agent (``ProvidersComponent.chat_model``); the meter records the purpose.
    """

    def __init__(self, chat: Script, summary: Script) -> None:
        super().__init__(chat, summary)
        self.agents: list[tuple[str, str]] = []
        self.purposes: list[str | None] = []
        inner = summary.default

        def reply(call: Call) -> ModelResponse:
            self.purposes.append(current_purpose.get())
            assert summary_reply[0] is not None
            return summary_reply[0](call)

        summary_reply = [inner]
        self.summary_reply = summary_reply
        summary.default = reply

    def __call__(
        self, ref: Any, agent_id: str, /, *, cache_lifetime: str | None = None
    ) -> Any:
        self.agents.append((ref.model, agent_id))
        return super().__call__(ref, agent_id, cache_lifetime=cache_lifetime)


class CountingRules:
    """A rule stage that would answer everything. Chat must never ask it."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    async def try_rules(self, request: RuleRequest) -> RuleOutcome:
        self.asked.append(request.request.source)
        return RuleOutcome(answered=True, result="from a rule", rule_id="r1")


@dataclass
class Env:
    a: ApprovalEnv
    model: Script
    summary: Script
    models: MeteredModels
    router: RouterComponent
    rules: CountingRules
    client: TestClient[Any, Any]

    async def agent(self, **changes: Any) -> Agent:
        changes.setdefault("models", TWO_MODELS)
        agent = await self.a.h.agent(**{**APPROVE, **changes})
        self.a.h.reset()
        return agent

    def url(self, agent_id: str, path: str = "") -> str:
        return f"/api/agents/{agent_id}/chat{path}"

    async def get(self, path: str, **headers: str) -> tuple[int, Any]:
        resp = await self.client.get(path, headers=headers)
        return resp.status, await resp.json()

    async def post(
        self, path: str, body: Any = None, **headers: str
    ) -> tuple[int, Any]:
        resp = await self.client.post(path, json=body, headers=headers)
        return resp.status, await resp.json()

    async def send(self, agent: Agent, message: str) -> str:
        status, body = await self.post(
            self.url(agent.id, "/messages"), {"text": message}
        )
        assert status == 202, body
        return str(body["invocation_id"])

    async def page(self, agent: Agent, query: str = "") -> dict[str, Any]:
        status, body = await self.get(self.url(agent.id, f"/timeline{query}"))
        assert status == 200, body
        return dict(body)

    async def messages(self, agent: Agent) -> list[Any]:
        """The chat items of the newest timeline page, oldest first."""
        entries = (await self.page(agent, "?limit=100"))["entries"]
        found = [e for e in entries if e["type"] == "turn" and e["source"] == "chat"]
        return found[::-1]

    async def wait_status(
        self, agent: Agent, check: Callable[[str], bool]
    ) -> dict[str, Any]:
        found: dict[str, Any] = {}

        async def ready() -> bool:
            messages = await self.messages(agent)
            if messages and check(messages[-1]["status"]):
                found.update(messages[-1])
                return True
            return False

        for _ in range(300):
            if await ready():
                return found
            await asyncio.sleep(0.02)
        messages = await self.messages(agent)
        msg = f"no message reached the status: {messages}"
        raise AssertionError(msg)


@asynccontextmanager
async def chat_env(tmp_path: Path, **options: Any) -> AsyncIterator[Env]:
    options.setdefault("dev_trust_user_header", True)
    async with approval_env(tmp_path, **options) as a:
        h = a.h
        model = Script(default=text("default reply"))
        summary = Script(default=text("SUMMARY"))
        history = TurnHistory(h.db)
        models = MeteredModels(model, summary)
        runner = TurnRunner(lambda: h.executor, history, models)
        turns = RealTurns(runner, history)
        rules = CountingRules()
        router = RouterComponent(turns, rules=rules)
        chat = ChatComponent(router, turns, secrets=lambda: [SECRET])  # type: ignore[arg-type]
        http = HttpServer(host="127.0.0.1", port=0)
        http.add_routes(router.routes())
        http.add_routes(chat.routes())
        http.add_routes(a.approvals.routes())
        async with TestClient(TestServer(http.make_app())) as client:
            # Before start, the routes answer 503 not_ready.
            resp = await client.get(f"/api/agents/{'a' * 32}/chat/timeline")
            assert resp.status == 503
            await router.start(a.ctx)
            await chat.start(a.ctx)
            try:
                yield Env(a, model, summary, models, router, rules, client)
            finally:
                await chat.stop()
                await router.stop()
                await runner.close()


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    async with chat_env(tmp_path) as value:
        yield value


def raises(error: Exception) -> Callable[[Call], ModelResponse]:
    def reply(_call: Call) -> ModelResponse:
        raise error

    return reply


# ------------------------------------------------------------ messages


async def test_chat_message_runs_a_real_turn_in_the_chat_queue(
    env: Env,
) -> None:
    agent = await env.agent()
    env.model.replies = [
        tool("ha.get_state", {"entity_id": "light.kitchen"}, "c1"),
        text("The kitchen light is off."),
    ]
    invocation_id = await env.send(agent, "Is the kitchen light on?")
    message = await env.wait_status(agent, lambda s: s == "ok")
    assert message["invocation_id"] == invocation_id
    assert message["text"] == "Is the kitchen light on?"
    assert message["reply"] == "The kitchen light is off."
    assert message["path"] == "agent_turn"
    assert message["turn_id"]
    [call] = message["tool_calls"]
    assert call["tool"] == "ha.get_state"
    assert call["ok"] is True
    assert call["arguments"] == {"entity_id": "light.kitchen"}
    assert isinstance(message["cost_usd"], float)
    # Rules never answer chat messages.
    assert env.rules.asked == []
    row = await env.router.get(invocation_id)
    assert row is not None
    assert row["source"] == "chat"
    assert row["conversation_id"] == "chat"
    assert row["queue_key"] == f"{agent.id}/chat:chat"
    request = row["request"]
    assert request["caller"] == {"chat": True}
    # The turn goes into the one agent history, in the one chat.
    turn = await env.a.h.db.run(
        lambda c: c.execute(
            "SELECT kind, source, conversation_id FROM history_entries"
            " WHERE turn_id = ?",
            (message["turn_id"],),
        ).fetchone()
    )
    assert tuple(turn) == ("turn", "chat", "chat")


async def test_timeline_shows_every_message_in_order(env: Env) -> None:
    agent = await env.agent()
    await env.send(agent, "first   question\nwith lines")
    await env.wait_status(agent, lambda s: s == "ok")
    await env.send(agent, "follow-up")
    await env.wait_status(agent, lambda s: s == "ok")
    page = await env.page(agent)
    assert page["agent_id"] == agent.id
    assert page["agent_enabled"] is True
    assert page["next_cursor"] is None
    messages = await env.messages(agent)
    assert [m["text"] for m in messages] == [
        "first   question\nwith lines",
        "follow-up",
    ]
    # The second turn sees the first in the history.
    prompt = "\n".join(str(m) for m in env.model.calls[-1].messages)
    assert "first   question" in prompt


async def test_timelines_of_other_agents_stay_apart(env: Env) -> None:
    agent = await env.agent(name="One")
    other = await env.agent(name="Two")
    await env.send(agent, "hello")
    await env.wait_status(agent, lambda s: s == "ok")
    page = await env.page(other)
    # The other agent has only the start of its first epoch, if any.
    assert [e for e in page["entries"] if e["type"] == "turn"] == []


async def test_timeline_shows_other_sources_and_old_chat_rows(env: Env) -> None:
    agent = await env.agent(assist={"enabled": True})
    # An Assist conversation with the ID "chat" is not the chat.
    handle = await env.router.submit(
        InvocationRequest(agent.id, "assist", text="hi", conversation_id="chat")
    )
    await handle.result()
    invoke = await (
        await env.router.submit(InvocationRequest(agent.id, "invoke"))
    ).result()
    # A chat message from before task-33, with a conversation ID of its own.
    old = await env.router.submit(
        InvocationRequest(
            agent.id, "chat", text="old message", conversation_id="b" * 32
        )
    )
    await old.result()
    await env.send(agent, "new message")
    await env.wait_status(agent, lambda s: s == "ok")
    turns = [e for e in (await env.page(agent))["entries"] if e["type"] == "turn"]
    assert [(e["source"], e["text"]) for e in turns] == [
        ("chat", "new message"),
        ("chat", "old message"),
        ("invoke", None),
        ("assist", "hi"),
    ]
    assert turns[2]["invocation_id"] == invoke.invocation_id
    assert turns[2]["status"] == "ok"
    rows = await env.a.h.db.run(
        lambda c: c.execute(
            "SELECT source, queue_key FROM invocations WHERE agent_id = ?"
            " AND source IN ('assist', 'chat') ORDER BY rowid",
            (agent.id,),
        ).fetchall()
    )
    assert [tuple(r) for r in rows] == [
        ("assist", f"{agent.id}/assist:chat"),
        ("chat", f"{agent.id}/chat:{'b' * 32}"),
        ("chat", f"{agent.id}/chat:chat"),
    ]


async def test_timeline_leaves_out_refused_invocations(env: Env) -> None:
    agent = await env.agent(concurrency={"mode": "single"})
    env.router.rules = NoRules()
    env.model.replies = [tool("ha.call_service", CALL, "c1"), text("done")]
    busy = await env.router.submit(InvocationRequest(agent.id, "invoke"))
    await wait_until(lambda: bool(env.a.approvals.service()._waiters))
    refused = await (
        await env.router.submit(InvocationRequest(agent.id, "invoke"))
    ).result()
    assert refused.error_code == "busy"
    ids = [e.get("invocation_id") for e in (await env.page(agent))["entries"]]
    assert busy.invocation_id in ids
    assert refused.invocation_id not in ids
    await env.router.cancel(busy.invocation_id)


# ------------------------------------------------------------ statuses


async def test_turn_that_waits_for_approval_shows_a_chat_card(env: Env) -> None:
    agent = await env.agent()
    env.model.replies = [tool("ha.call_service", CALL, "c1"), text("Done.")]
    await env.send(agent, "Turn on the kitchen light")
    message = await env.wait_status(agent, lambda s: s == "waiting_approval")
    [card] = message["approvals"]
    assert card["status"] == "pending"
    assert card["channel"] == "chat"
    assert "light.turn_on" in card["summary"]
    assert light_calls(env.a.ha) == []
    # A reopened chat (a new read) shows the open request again.
    again = await env.messages(agent)
    assert again[-1]["approvals"][0]["id"] == card["id"]
    # The approver accepts in the chat. The header names the approver.
    status, body = await env.post(
        f"/api/approvals/{card['id']}/answer",
        {"decision": "accept"},
        **{"X-Remote-User-Id": APPROVER},
    )
    assert status == 200, body
    message = await env.wait_status(agent, lambda s: s == "ok")
    assert message["reply"] == "Done."
    assert len(light_calls(env.a.ha)) == 1
    assert message["approvals"][0]["status"] == "accepted"
    assert message["approvals"][0]["answered_by"] == APPROVER
    # No phone got the request.
    notify = [
        c for c in env.a.ha.commands_of("call_service") if c.get("domain") == "notify"
    ]
    assert notify == []


async def test_rejected_approval_in_the_chat(env: Env) -> None:
    agent = await env.agent()
    env.model.replies = [tool("ha.call_service", CALL, "c1"), text("Not done.")]
    await env.send(agent, "Turn on the kitchen light")
    message = await env.wait_status(agent, lambda s: s == "waiting_approval")
    status, _ = await env.post(
        f"/api/approvals/{message['approvals'][0]['id']}/answer",
        {"decision": "reject", "user_id": APPROVER},
    )
    # No header: the body never names the approver.
    assert status == 403
    status, _ = await env.post(
        f"/api/approvals/{message['approvals'][0]['id']}/answer",
        {"decision": "reject"},
        **{"X-Remote-User-Id": APPROVER},
    )
    assert status == 200
    message = await env.wait_status(agent, lambda s: s == "ok")
    [call] = message["tool_calls"]
    assert call["ok"] is False
    assert call["error_code"] == "approval_rejected"
    assert light_calls(env.a.ha) == []


async def test_failed_turn_has_status_failed(env: Env) -> None:
    agent = await env.agent(on_failure={"mode": "error"})
    env.model.replies = [raises(RuntimeError("model broke"))]
    await env.send(agent, "hello")
    message = await env.wait_status(agent, lambda s: s != "running")
    assert message["status"] == "failed"
    assert message["fallback_reason"] == "turn_failed"
    assert message["error"]["code"] == "fallback_error"


async def test_budget_blocked_turn_has_status_budget(env: Env) -> None:
    agent = await env.agent(on_failure={"mode": "error"})
    env.model.replies = [raises(BudgetExceededError("the budget is spent", "agent"))]
    await env.send(agent, "hello")
    message = await env.wait_status(agent, lambda s: s != "running")
    assert message["status"] == "budget"
    assert message["fallback_reason"] == "budget"
    assert message["stop_reason"] == "budget"


async def test_responses_never_show_a_secret(env: Env) -> None:
    agent = await env.agent()
    env.model.replies = [text(f"the key is {SECRET}")]
    await env.send(agent, "hello")
    message = await env.wait_status(agent, lambda s: s == "ok")
    assert message["reply"] == "the key is [redacted]"


# ------------------------------------------------------------ refusals


async def test_off_agent_refuses_chat_review_and_compaction(env: Env) -> None:
    agent = await env.agent()
    await env.a.h.agents.set_enabled(agent.id, False)
    for path, body in (
        ("/messages", {"text": "hello"}),
        ("/review", None),
        ("/compact", None),
    ):
        status, data = await env.post(env.url(agent.id, path), body)
        assert status == 409, path
        assert data["error"]["code"] == "agent_off"
        assert data["error"]["message"] == "the agent is turned off"
    # Nothing ran: no model call, no invocation, no epoch.
    assert env.model.calls == []
    assert env.summary.calls == []
    rows = await env.a.h.db.run(
        lambda c: c.execute("SELECT COUNT(*) FROM invocations").fetchone()[0]
    )
    assert rows == 0
    # The timeline of an off agent stays readable.
    assert (await env.page(agent))["agent_enabled"] is False


async def test_unknown_agent_and_bad_requests(env: Env) -> None:
    missing = "0" * 32
    status, body = await env.get(env.url(missing, "/timeline"))
    assert status == 404
    assert body["error"]["code"] == "agent_not_found"
    for path in ("/messages", "/review", "/compact"):
        status, _ = await env.post(env.url(missing, path), {"text": "hello"})
        assert status == 404
    agent = await env.agent()
    url = env.url(agent.id, "/messages")
    for body in (
        {},
        {"text": ""},
        {"text": "   "},
        {"text": 3},
        [],
        {"text": "x" * 8001},
    ):
        status, data = await env.post(url, body)
        assert status == 400, body
        assert data["error"]["code"] == "invalid_body"
    for query in (
        "limit=0",
        "limit=101",
        "limit=x",
        "limit=-1",
        "before=x",
        "before=-1",
        "before=" + "9" * 19,
        # A cursor that names no invocation of this agent.
        "before=999999",
    ):
        status, data = await env.get(env.url(agent.id, f"/timeline?{query}"))
        assert status == 400, query
        assert data["error"]["code"] == "invalid_query"
    # The conversation routes of task-23 are gone.
    for method, path in (
        ("GET", "/conversations"),
        ("POST", "/conversations"),
        ("GET", f"/conversations/{'1' * 32}"),
        ("POST", f"/conversations/{'1' * 32}/messages"),
    ):
        resp = await env.client.request(
            method, env.url(agent.id, path), json={"text": "x"}
        )
        assert resp.status in {404, 405}, path
    assert env.model.calls == []


def test_link_refuses_the_chat_source() -> None:
    with pytest.raises(LinkError, match="not allowed"):
        parse_invoke({"agent_id": "a" * 32, "source": "chat", "conversation_id": "c1"})


def test_chat_invocation_needs_a_conversation() -> None:
    with pytest.raises(ValueError, match="conversation ID"):
        InvocationRequest("a" * 32, "chat", text="hi")


# ------------------------------------------------------------ review


async def _finished(env: Env, invocation_id: str) -> dict[str, Any]:
    for _ in range(200):
        row = await env.router.get(invocation_id)
        if row is not None and row["status"] not in {"queued", "running"}:
            return row
        await asyncio.sleep(0.02)
    raise AssertionError


async def test_run_review_now_queues_a_review_invocation(env: Env) -> None:
    """A manual review is a convention (task-59): the handlers see it."""
    agent = await env.agent()
    status, body = await env.post(env.url(agent.id, "/review"))
    assert status == 202, body
    row = await _finished(env, body["invocation_id"])
    assert row["source"] == "system"
    assert row["status"] == "ok"
    assert row["path"] == "rule"
    request = row["request"]
    assert request["data"]["review"]["reason"] == "manual"
    assert request["caller"]["chat"] is True
    # The review went through the handler chain, and a handler answered.
    assert env.rules.asked == ["system"]
    assert env.model.calls == []
    # The timeline names the review reason (task-59 L4).
    status, timeline = await env.get(env.url(agent.id, "/timeline"))
    assert status == 200
    [item] = [i for i in timeline["entries"] if i.get("source") == "system"]
    assert item["review"] == "manual"


async def test_a_manual_review_that_no_handler_answers_reaches_the_fallback(
    env: Env,
) -> None:
    agent = await env.agent()
    env.router.rules = NoRules()
    status, body = await env.post(env.url(agent.id, "/review"))
    assert status == 202, body
    row = await _finished(env, body["invocation_id"])
    assert row["source"] == "system"
    assert row["path"] == "agent_turn"
    # The fallback gets the wake-up note as the request text.
    prompt = str(env.model.calls[-1])
    assert "This is a wake-up turn" in prompt


async def test_review_now_waits_for_a_busy_single_agent(env: Env) -> None:
    agent = await env.agent(concurrency={"mode": "single"})
    handle = await env.router.submit(InvocationRequest(agent.id, "invoke"))
    # The lane is busy: mode single refuses a second plain invocation.
    busy = await (
        await env.router.submit(InvocationRequest(agent.id, "invoke"))
    ).result()
    assert busy.error_code == "busy"
    status, body = await env.post(env.url(agent.id, "/review"))
    # The review is not refused: it waits as a follow-up.
    assert status == 202, body
    await handle.result()
    row = None
    for _ in range(200):
        row = await env.router.get(body["invocation_id"])
        if row is not None and row["status"] == "ok":
            break
        await asyncio.sleep(0.02)
    assert row is not None
    assert row["status"] == "ok"


# ------------------------------------------------------------ compaction


async def test_compact_now_starts_an_epoch_and_traces_the_summary(env: Env) -> None:
    agent = await env.agent()
    await env.send(agent, "remember the blue lamp")
    await env.wait_status(agent, lambda s: s == "ok")
    env.models.summary_reply[0] = text("The person asked about the blue lamp.")
    status, change = await env.post(env.url(agent.id, "/compact"))
    assert status == 200, change
    assert change["epoch"] == 2
    assert change["previous_epoch"] == 1
    assert change["reasons"] == ["manual"]
    assert change["summary"] == "The person asked about the blue lamp."
    assert change["model"] == "openai/summary-model"
    # The summary call is metered for this agent with the purpose "summary".
    assert ("summary-model", agent.id) in env.models.agents
    assert env.models.purposes == ["summary"]
    # No turn shows the epoch yet.
    status, epoch = await env.get(env.url(agent.id, "/epochs/2"))
    assert status == 200
    assert epoch["trace_invocation_id"] is None
    assert epoch["summary"] == change["summary"]
    # The first turn of the epoch records it in its trace.
    invocation_id = await env.send(agent, "and now?")
    message = await env.wait_status(agent, lambda s: s == "ok")
    status, epoch = await env.get(env.url(agent.id, "/epochs/2"))
    assert epoch["trace_invocation_id"] == invocation_id
    assert epoch["trace_turn_id"] == message["turn_id"]
    record = await env.a.h.db.run(
        lambda c: c.execute(
            "SELECT kind, summary, detail FROM turn_compactions WHERE turn_id = ?",
            (message["turn_id"],),
        ).fetchall()
    )
    [(kind, summary, detail)] = [tuple(r) for r in record]
    assert kind == "epoch"
    assert summary == "The person asked about the blue lamp."
    assert json.loads(detail)["reasons"] == ["manual"]
    # A later turn does not record it again.
    await env.send(agent, "third")
    third = await env.wait_status(agent, lambda s: s == "ok")
    assert third["turn_id"] != message["turn_id"]
    count = await env.a.h.db.run(
        lambda c: c.execute(
            "SELECT COUNT(*) FROM turn_compactions WHERE kind = 'epoch'"
        ).fetchone()[0]
    )
    assert count == 1
    # The new epoch keeps the latest conversation messages in full.
    entries = await env.a.h.db.run(
        lambda c: c.execute(
            "SELECT kind, text FROM history_entries WHERE agent_id = ?"
            " AND epoch = 2 ORDER BY seq",
            (agent.id,),
        ).fetchall()
    )
    kinds = [r[0] for r in entries]
    assert kinds[0] == "summary"
    assert "message" in kinds
    assert any("remember the blue lamp" in r[1] for r in entries if r[0] == "message")
    # The timeline shows the start of epoch 2 between the messages, once,
    # with its summary and the trace of its first turn. The carried copies
    # of the messages do not show again.
    entries = (await env.page(agent))["entries"]
    order = [
        (e["type"], e.get("text") if e["type"] == "turn" else e["epoch"])
        for e in entries
    ]
    assert order == [
        ("turn", "third"),
        ("turn", "and now?"),
        ("epoch", 2),
        ("turn", "remember the blue lamp"),
        ("epoch", 1),
    ]
    # Epoch 1 starts in the first turn, so its anchor is the invocation.
    assert entries[4]["anchor"] == entries[3]["created_at"]
    assert entries[4]["created_at"] > entries[3]["created_at"]
    marker = entries[2]
    assert marker["reasons"] == ["manual"]
    assert marker["summary"] == "The person asked about the blue lamp."
    assert marker["model"] == "openai/summary-model"
    assert marker["trace_invocation_id"] == invocation_id


async def test_compact_now_refused_by_the_budget(env: Env) -> None:
    agent = await env.agent()
    await env.send(agent, "hello")
    await env.wait_status(agent, lambda s: s == "ok")
    env.models.summary_reply[0] = raises(
        BudgetExceededError("the budget is spent", "agent")
    )
    status, body = await env.post(env.url(agent.id, "/compact"))
    assert status == 409
    assert body["error"]["code"] == "budget_exceeded"
    assert "budget" in body["error"]["message"]
    # The history did not change.
    status, _ = await env.get(env.url(agent.id, "/epochs/2"))
    assert status == 404


def _seen_operator(
    seen: list[OperatorTurn | None], value: str
) -> Callable[[Call], ModelResponse]:
    """A model reply that records the operator turn of its call (TASK-142)."""

    def reply(call: Call) -> ModelResponse:
        seen.append(current_operator.get())
        return text(value)(call)

    return reply


async def test_a_chat_turn_runs_as_an_operator_turn(env: Env) -> None:
    """TASK-142: the chat route marks the invocation as started by a
    person, so the calls of its turn skip the budget of the agent."""
    agent = await env.agent()
    seen: list[OperatorTurn | None] = []
    env.model.replies = [_seen_operator(seen, "hi")]
    await env.send(agent, "hello")
    await env.wait_status(agent, lambda s: s == "ok")
    assert seen == [OperatorTurn(agent.id)]
    row = await env.a.h.db.run(
        lambda c: c.execute(
            "SELECT request FROM invocations WHERE agent_id = ? AND source = 'chat'",
            (agent.id,),
        ).fetchone()
    )
    assert json.loads(row[0])["operator"] is True


async def test_a_router_job_never_inherits_the_operator_value(env: Env) -> None:
    """TASK-142: a job that a task of an operator turn submits (a follow-up,
    a sub-agent message) runs with the value of its own request."""
    agent = await env.agent()
    seen: list[OperatorTurn | None] = []
    env.model.replies = [_seen_operator(seen, "done")]
    token = current_operator.set(OperatorTurn(agent.id))
    try:
        # A chat source skips the rules, so the turn calls the model. The
        # request has no operator flag: the job must not take the value of
        # the task that submits it.
        handle = await env.router.submit(
            InvocationRequest(
                agent.id, "chat", text="check the lights", conversation_id="x"
            )
        )
    finally:
        current_operator.reset(token)
    result = await asyncio.wait_for(handle.result(), 10)
    assert result.status == "ok", result
    assert seen == [None]


async def test_compact_now_runs_as_an_operator_turn(env: Env) -> None:
    """TASK-142: a manual compaction is an operator turn."""
    agent = await env.agent()
    await env.send(agent, "hello")
    await env.wait_status(agent, lambda s: s == "ok")
    seen: list[OperatorTurn | None] = []
    env.models.summary_reply[0] = _seen_operator(seen, "A summary.")
    status, _ = await env.post(env.url(agent.id, "/compact"))
    assert status == 200
    assert seen == [OperatorTurn(agent.id)]


async def test_compact_now_reports_a_failed_summary(env: Env) -> None:
    agent = await env.agent()
    await env.send(agent, "hello")
    await env.wait_status(agent, lambda s: s == "ok")
    env.models.summary_reply[0] = raises(RuntimeError("summary model down"))
    status, body = await env.post(env.url(agent.id, "/compact"))
    assert status == 502
    assert body["error"]["code"] == "compaction_failed"


async def test_default_app_guards_every_chat_route(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """The Ingress guard refuses each chat route from a peer it does not allow."""
    components = default_components()
    config = Config(
        ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path, port=0
    )
    app = App(config, components)
    await app.start()
    try:
        http = components[-1]
        assert isinstance(http, HttpServer)
        base = f"http://127.0.0.1:{http.port}/api/agents/{'a' * 32}/chat"
        routes = [
            ("GET", "/timeline"),
            ("POST", "/messages"),
            ("POST", "/review"),
            ("POST", "/compact"),
            ("GET", "/epochs/1"),
        ]
        async with aiohttp.ClientSession() as session:
            for method, path in routes:
                async with session.request(
                    method, base + path, json={"text": "hello"}
                ) as resp:
                    assert resp.status == 403, path
                    assert (await resp.json())["error"]["code"] == "forbidden"
    finally:
        await app.stop()


async def test_timeline_pages_backwards_with_a_cursor(env: Env) -> None:
    agent = await env.agent()
    texts = ["one", "two", "three", "four", "five"]
    for text_ in texts:
        await env.send(agent, text_)
        await env.wait_status(agent, lambda s: s == "ok")
    env.models.summary_reply[0] = text("S")
    status, _ = await env.post(env.url(agent.id, "/compact"))
    assert status == 200
    await env.send(agent, "six")
    await env.wait_status(agent, lambda s: s == "ok")
    seen: list[Any] = []
    query = "?limit=2"
    pages = 0
    while True:
        page = await env.page(agent, query)
        pages += 1
        assert len([e for e in page["entries"] if e["type"] == "turn"]) <= 2
        seen += page["entries"]
        if page["next_cursor"] is None:
            break
        query = f"?limit=2&before={page['next_cursor']}"
    assert pages == 3
    # Each message and each epoch shows once, newest first.
    assert [e.get("text") for e in seen if e["type"] == "turn"] == [
        "six",
        *texts[::-1],
    ]
    assert [e["epoch"] for e in seen if e["type"] == "epoch"] == [2, 1]
    stamps = [e["created_at"] if e["type"] == "turn" else e["anchor"] for e in seen]
    assert stamps == sorted(stamps, reverse=True)
    # A cursor of one agent is not valid for another agent.
    other = await env.agent(name="Other")
    cursor = (await env.page(agent, "?limit=2"))["next_cursor"]
    status, body = await env.get(env.url(other.id, f"/timeline?before={cursor}"))
    assert status == 400
    assert body["error"]["code"] == "invalid_query"


async def test_repeated_review_requests_queue_one_review(env: Env) -> None:
    agent = await env.agent()
    # An invocation that waits for approval keeps the agent queue busy, so
    # the review waits behind it. No rule answers that invocation.
    env.router.rules = NoRules()
    env.model.replies = [tool("ha.call_service", CALL, "c1"), text("done")]
    busy = await env.router.submit(InvocationRequest(agent.id, "invoke"))
    await wait_until(lambda: bool(env.a.approvals.service()._waiters))
    status, first = await env.post(env.url(agent.id, "/review"))
    assert status == 202
    status, second = await env.post(env.url(agent.id, "/review"))
    assert status == 202
    assert second["invocation_id"] == first["invocation_id"]
    await env.router.cancel(busy.invocation_id)
    count = await env.a.h.db.run(
        lambda c: c.execute(
            "SELECT COUNT(*) FROM invocations WHERE source = 'system'"
        ).fetchone()[0]
    )
    assert count == 1


# ------------------------------------------------- security review 2, L1


async def test_send_ignores_a_conversation_id_in_the_body(env: Env) -> None:
    """The client cannot pick a queue or join an Assist conversation."""
    agent = await env.agent(assist={"enabled": True})
    for made_up in (uuid.uuid4().hex, "chat", None):
        status, body = await env.post(
            env.url(agent.id, "/messages"),
            {"text": "hello", "conversation_id": made_up},
        )
        assert status == 202, body
        await env.wait_status(agent, lambda s: s == "ok")
    rows = await env.a.h.db.run(
        lambda c: c.execute(
            "SELECT DISTINCT source, conversation_id, queue_key FROM invocations"
        ).fetchall()
    )
    assert [tuple(r) for r in rows] == [("chat", "chat", f"{agent.id}/chat:chat")]


# ------------------------------------------------------------ the chat queue


async def test_chat_messages_run_one_at_a_time_outside_the_agent_mode(
    env: Env,
) -> None:
    agent = await env.agent(concurrency={"mode": "single"})
    env.router.rules = NoRules()
    # Each turn calls a tool that needs approval, so each turn waits.
    env.model.default = tool("ha.call_service", CALL, "c1")
    service = env.a.approvals.service()
    # An automation keeps the queue of the agent busy (mode single).
    busy = await env.router.submit(InvocationRequest(agent.id, "invoke"))
    await wait_until(lambda: len(service._waiters) == 1)
    # The chat message does not wait for it: it runs in the chat queue.
    first = await env.send(agent, "first")
    await wait_until(lambda: len(service._waiters) == 2)
    # A second chat message waits for the first: one at a time.
    second = await env.send(agent, "second")
    messages = await env.messages(agent)
    assert [(m["text"], m["status"]) for m in messages] == [
        ("first", "waiting_approval"),
        ("second", "queued"),
    ]
    # The chat queue has no lane limit: many messages only queue.
    for n in range(3):
        await env.send(agent, f"more {n}")
    assert len(service._waiters) == 2
    # When the first message ends, the second starts.
    env.model.default = text("done")
    card = messages[0]["approvals"][0]["id"]
    await service.answer(card, "reject", APPROVER, "api")
    await env.wait_status(agent, lambda s: s == "ok")
    rows = await env.a.h.db.run(
        lambda c: c.execute(
            "SELECT id, started_at, finished_at FROM invocations WHERE id IN (?, ?)",
            (first, second),
        ).fetchall()
    )
    times = {r["id"]: r for r in rows}
    assert times[second]["started_at"] >= times[first]["finished_at"]
    # The automation still waits: the chat never touched its queue.
    row = await env.router.get(busy.invocation_id)
    assert row is not None
    assert row["status"] == "running"
    await env.router.cancel(busy.invocation_id)


def test_removed_router_option_is_ignored(tmp_path: Path) -> None:
    """An old options.json with router.chat_max_lanes still starts."""
    assert not hasattr(RouterConfig(), "chat_max_lanes")
    config = Config(
        ha_url="ws://unused",
        ha_token="t",  # noqa: S106
        data_dir=tmp_path,
        options={"router": {"chat_max_lanes": 3, "assist_queue_size": 4}},
    )
    assert router_config(config) == RouterConfig(assist_queue_size=4)
    # Other unknown keys still fail.
    bad = Config(
        ha_url="ws://unused",
        ha_token="t",  # noqa: S106
        data_dir=tmp_path,
        options={"router": {"no_such_key": 1}},
    )
    with pytest.raises(ConfigError):
        router_config(bad)


def test_upgrade_drops_chat_conversations_and_keeps_chat_rows(
    tmp_path: Path,
) -> None:
    """Apply every migration but 0404, add chat rows, then upgrade."""
    old = tmp_path / "old"
    old.mkdir()
    for migration in discover(default_source()):
        if migration.version != CHAT_SINGLE:
            name = f"{migration.version:04d}_{migration.name}.sql"
            (old / name).write_text(migration.sql, encoding="utf-8")
    conn = connect(tmp_path / "db.sqlite")
    applied = migrate(conn, old)
    assert CHAT_SINGLE not in applied
    assert max(applied) > CHAT_SINGLE
    agent_id = "a" * 32
    conversation = "c" * 32
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute(
        "INSERT INTO chat_conversations (id, agent_id, created_at)"
        " VALUES (?, ?, '2026-01-01T00:00:00+00:00')",
        (conversation, agent_id),
    )
    conn.execute(
        "INSERT INTO invocations (id, agent_id, queue_key, source, source_key,"
        " conversation_id, dry_run, request, created_at, status, path, result)"
        " VALUES ('i1', ?, ?, 'chat', ?, ?, 0, ?,"
        " '2026-01-01T00:00:01+00:00', 'ok', 'agent_turn', '\"hi there\"')",
        (
            agent_id,
            f"{agent_id}/chat:{conversation}",
            f"chat:{conversation}",
            conversation,
            json.dumps({"text": "hello"}),
        ),
    )
    conn.execute("PRAGMA foreign_keys = ON")
    # The real runner applies the missing lower version.
    assert migrate(conn) == [CHAT_SINGLE]
    tables = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert "chat_conversations" not in tables
    # The old chat row still shows in the timeline as a chat turn.
    conn.row_factory = sqlite3.Row
    page = chat_queries.timeline(conn, agent_id, None, 10)
    [entry] = page["entries"]
    assert entry["source"] == "chat"
    assert entry["text"] == "hello"
    assert entry["reply"] == "hi there"
    conn.close()
