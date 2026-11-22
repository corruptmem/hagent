"""The chat screen API (task-23).

Each test runs real chat turns: the router, the turn runner, the tool
executor, the approval service and FakeHA, with a scripted model. No test
needs a live HA or a provider API.
"""

from __future__ import annotations

import asyncio
import json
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
from hagent_app.providers.meter import current_purpose
from hagent_app.router import (
    NoRules,
    RouterComponent,
    RouterConfig,
    RuleOutcome,
    RuleRequest,
)
from hagent_app.router.models import InvocationRequest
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

    async def new(self, agent: Agent) -> str:
        status, body = await self.post(self.url(agent.id, "/conversations"))
        assert status == 201, body
        return str(body["id"])

    async def send(self, agent: Agent, conversation: str, message: str) -> str:
        status, body = await self.post(
            self.url(agent.id, f"/conversations/{conversation}/messages"),
            {"text": message},
        )
        assert status == 202, body
        return str(body["invocation_id"])

    async def messages(self, agent: Agent, conversation: str) -> list[Any]:
        status, body = await self.get(
            self.url(agent.id, f"/conversations/{conversation}")
        )
        assert status == 200, body
        return list(body["messages"])

    async def wait_status(
        self, agent: Agent, conversation: str, check: Callable[[str], bool]
    ) -> dict[str, Any]:
        found: dict[str, Any] = {}

        async def ready() -> bool:
            messages = await self.messages(agent, conversation)
            if messages and check(messages[-1]["status"]):
                found.update(messages[-1])
                return True
            return False

        for _ in range(300):
            if await ready():
                return found
            await asyncio.sleep(0.02)
        messages = await self.messages(agent, conversation)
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
            resp = await client.get(f"/api/agents/{'a' * 32}/chat/conversations")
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


async def test_chat_message_runs_a_real_turn_in_the_conversation_lane(
    env: Env,
) -> None:
    agent = await env.agent()
    env.model.replies = [
        tool("ha.get_state", {"entity_id": "light.kitchen"}, "c1"),
        text("The kitchen light is off."),
    ]
    conversation = await env.new(agent)
    invocation_id = await env.send(agent, conversation, "Is the kitchen light on?")
    message = await env.wait_status(agent, conversation, lambda s: s == "ok")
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
    assert row["conversation_id"] == conversation
    assert row["queue_key"] == f"{agent.id}/chat:{conversation}"
    request = row["request"]
    assert request["caller"] == {"chat": True}
    # The turn goes into the one agent history with its conversation.
    turn = await env.a.h.db.run(
        lambda c: c.execute(
            "SELECT kind, source, conversation_id FROM history_entries"
            " WHERE turn_id = ?",
            (message["turn_id"],),
        ).fetchone()
    )
    assert tuple(turn) == ("turn", "chat", conversation)


async def test_conversations_list_and_reopen(env: Env) -> None:
    agent = await env.agent()
    first = await env.new(agent)
    await env.send(agent, first, "first   question\nwith lines")
    await env.wait_status(agent, first, lambda s: s == "ok")
    second = await env.new(agent)
    await env.send(agent, second, "x" * 120)
    await env.wait_status(agent, second, lambda s: s == "ok")
    await env.send(agent, first, "follow-up")
    await env.wait_status(agent, first, lambda s: s == "ok")
    status, body = await env.get(env.url(agent.id, "/conversations"))
    assert status == 200
    ids = [c["id"] for c in body["conversations"]]
    assert ids == [first, second]
    assert body["conversations"][0]["title"] == "first question with lines"
    assert body["conversations"][0]["messages"] == 2
    assert body["conversations"][1]["title"] == "x" * 80 + "…"
    # A reopened conversation gives every message in order.
    messages = await env.messages(agent, first)
    assert [m["text"] for m in messages] == [
        "first   question\nwith lines",
        "follow-up",
    ]
    # The second turn of the conversation sees the first in the history.
    prompt = "\n".join(str(m) for m in env.model.calls[-1].messages)
    assert "first   question" in prompt


async def test_conversations_of_other_agents_stay_apart(env: Env) -> None:
    agent = await env.agent(name="One")
    other = await env.agent(name="Two")
    conversation = await env.new(agent)
    await env.send(agent, conversation, "hello")
    await env.wait_status(agent, conversation, lambda s: s == "ok")
    assert await env.messages(other, conversation) == []
    status, body = await env.get(env.url(other.id, "/conversations"))
    assert body["conversations"] == []
    # The other agent cannot add a message to this conversation.
    status, body = await env.post(
        env.url(other.id, f"/conversations/{conversation}/messages"),
        {"text": "hijack"},
    )
    assert status == 404
    assert body["error"]["code"] == "conversation_not_found"


async def test_chat_never_writes_into_an_assist_conversation(env: Env) -> None:
    agent = await env.agent(assist={"enabled": True})
    conversation = uuid.uuid4().hex
    handle = await env.router.submit(
        InvocationRequest(agent.id, "assist", text="hi", conversation_id=conversation)
    )
    await handle.result()
    # Even an ID in the chat table never joins an Assist conversation.
    await env.a.h.db.run(
        lambda c: chat_queries.create_conversation(c, agent.id, conversation, "t")
    )
    status, body = await env.post(
        env.url(agent.id, f"/conversations/{conversation}/messages"), {"text": "x"}
    )
    assert status == 409
    assert body["error"]["code"] == "conversation_not_chat"


# ------------------------------------------------------------ statuses


async def test_turn_that_waits_for_approval_shows_a_chat_card(env: Env) -> None:
    agent = await env.agent()
    env.model.replies = [tool("ha.call_service", CALL, "c1"), text("Done.")]
    conversation = await env.new(agent)
    await env.send(agent, conversation, "Turn on the kitchen light")
    message = await env.wait_status(
        agent, conversation, lambda s: s == "waiting_approval"
    )
    [card] = message["approvals"]
    assert card["status"] == "pending"
    assert card["channel"] == "chat"
    assert "light.turn_on" in card["summary"]
    assert light_calls(env.a.ha) == []
    # A reopened chat (a new read) shows the open request again.
    again = await env.messages(agent, conversation)
    assert again[-1]["approvals"][0]["id"] == card["id"]
    # The approver accepts in the chat. The header names the approver.
    status, body = await env.post(
        f"/api/approvals/{card['id']}/answer",
        {"decision": "accept"},
        **{"X-Remote-User-Id": APPROVER},
    )
    assert status == 200, body
    message = await env.wait_status(agent, conversation, lambda s: s == "ok")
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
    conversation = await env.new(agent)
    await env.send(agent, conversation, "Turn on the kitchen light")
    message = await env.wait_status(
        agent, conversation, lambda s: s == "waiting_approval"
    )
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
    message = await env.wait_status(agent, conversation, lambda s: s == "ok")
    [call] = message["tool_calls"]
    assert call["ok"] is False
    assert call["error_code"] == "approval_rejected"
    assert light_calls(env.a.ha) == []


async def test_failed_turn_has_status_failed(env: Env) -> None:
    agent = await env.agent(fallback={"mode": "error"})
    env.model.replies = [raises(RuntimeError("model broke"))]
    conversation = await env.new(agent)
    await env.send(agent, conversation, "hello")
    message = await env.wait_status(agent, conversation, lambda s: s != "running")
    assert message["status"] == "failed"
    assert message["fallback_reason"] == "turn_failed"
    assert message["error"]["code"] == "fallback_error"


async def test_budget_blocked_turn_has_status_budget(env: Env) -> None:
    agent = await env.agent(fallback={"mode": "error"})
    env.model.replies = [raises(BudgetExceededError("the budget is spent", "agent"))]
    conversation = await env.new(agent)
    await env.send(agent, conversation, "hello")
    message = await env.wait_status(agent, conversation, lambda s: s != "running")
    assert message["status"] == "budget"
    assert message["fallback_reason"] == "budget"
    assert message["stop_reason"] == "budget"


async def test_responses_never_show_a_secret(env: Env) -> None:
    agent = await env.agent()
    env.model.replies = [text(f"the key is {SECRET}")]
    conversation = await env.new(agent)
    await env.send(agent, conversation, "hello")
    message = await env.wait_status(agent, conversation, lambda s: s == "ok")
    assert message["reply"] == "the key is [redacted]"


# ------------------------------------------------------------ refusals


async def test_off_agent_refuses_chat_review_and_compaction(env: Env) -> None:
    agent = await env.agent()
    conversation = await env.new(agent)
    await env.a.h.agents.set_enabled(agent.id, False)
    for path, body in (
        ("/conversations", None),
        (f"/conversations/{conversation}/messages", {"text": "hello"}),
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
    # The messages of an off agent stay readable.
    status, body = await env.get(env.url(agent.id, f"/conversations/{conversation}"))
    assert status == 200
    assert body["agent_enabled"] is False


async def test_unknown_agent_and_bad_requests(env: Env) -> None:
    missing = "0" * 32
    for status_path in ("/conversations", f"/conversations/{'1' * 32}"):
        status, body = await env.get(env.url(missing, status_path))
        assert status == 404
        assert body["error"]["code"] == "agent_not_found"
    for path in ("/conversations", "/review", "/compact"):
        status, _ = await env.post(env.url(missing, path))
        assert status == 404
    agent = await env.agent()
    conversation = await env.new(agent)
    url = env.url(agent.id, f"/conversations/{conversation}/messages")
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
    for limit in ("0", "101", "x", "-1"):
        status, _ = await env.get(env.url(agent.id, f"/conversations?limit={limit}"))
        assert status == 400
    # A conversation ID that is not 32 hex characters matches no route.
    resp = await env.client.get(env.url(agent.id, "/conversations/NOT-AN-ID"))
    assert resp.status == 404


def test_link_refuses_the_chat_source() -> None:
    with pytest.raises(LinkError, match="not allowed"):
        parse_invoke({"agent_id": "a" * 32, "source": "chat", "conversation_id": "c1"})


def test_chat_invocation_needs_a_conversation() -> None:
    with pytest.raises(ValueError, match="conversation ID"):
        InvocationRequest("a" * 32, "chat", text="hi")


# ------------------------------------------------------------ review


async def test_run_review_now_queues_a_review_invocation(env: Env) -> None:
    agent = await env.agent()
    status, body = await env.post(env.url(agent.id, "/review"))
    assert status == 202, body
    invocation_id = body["invocation_id"]
    await wait_until(lambda: env.model.calls != [])

    async def finished() -> dict[str, Any]:
        for _ in range(200):
            row = await env.router.get(invocation_id)
            if row is not None and row["status"] not in {"queued", "running"}:
                return row
            await asyncio.sleep(0.02)
        raise AssertionError

    row = await finished()
    assert row["source"] == "review"
    assert row["status"] == "ok"
    assert row["path"] == "agent_turn"
    request = row["request"]
    assert request["data"]["review"]["reason"] == "manual"
    assert request["caller"]["chat"] is True
    # A review never goes through the rules.
    assert env.rules.asked == []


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
    conversation = await env.new(agent)
    await env.send(agent, conversation, "remember the blue lamp")
    await env.wait_status(agent, conversation, lambda s: s == "ok")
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
    invocation_id = await env.send(agent, conversation, "and now?")
    message = await env.wait_status(agent, conversation, lambda s: s == "ok")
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
    await env.send(agent, conversation, "third")
    third = await env.wait_status(agent, conversation, lambda s: s == "ok")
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


async def test_compact_now_refused_by_the_budget(env: Env) -> None:
    agent = await env.agent()
    conversation = await env.new(agent)
    await env.send(agent, conversation, "hello")
    await env.wait_status(agent, conversation, lambda s: s == "ok")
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


async def test_compact_now_reports_a_failed_summary(env: Env) -> None:
    agent = await env.agent()
    conversation = await env.new(agent)
    await env.send(agent, conversation, "hello")
    await env.wait_status(agent, conversation, lambda s: s == "ok")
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
        conversation = "c" * 32
        routes = [
            ("GET", "/conversations"),
            ("POST", "/conversations"),
            ("GET", f"/conversations/{conversation}"),
            ("POST", f"/conversations/{conversation}/messages"),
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


async def test_long_conversation_shows_the_newest_messages(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_queries, "MAX_MESSAGES", 2)
    agent = await env.agent()
    conversation = await env.new(agent)
    for text_ in ("one", "two", "three"):
        await env.send(agent, conversation, text_)
        await env.wait_status(agent, conversation, lambda s: s == "ok")
    messages = await env.messages(agent, conversation)
    assert [m["text"] for m in messages] == ["two", "three"]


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
            "SELECT COUNT(*) FROM invocations WHERE source = 'review'"
        ).fetchone()[0]
    )
    assert count == 1


# ------------------------------------------------- security review 2, L1


async def test_send_refuses_a_conversation_id_that_create_did_not_make(
    env: Env,
) -> None:
    agent = await env.agent()
    for made_up in (uuid.uuid4().hex, "f" * 32):
        status, body = await env.post(
            env.url(agent.id, f"/conversations/{made_up}/messages"),
            {"text": "hello"},
        )
        assert status == 404
        assert body["error"]["code"] == "conversation_not_found"
    # Nothing ran and no queue opened.
    assert env.model.calls == []
    rows = await env.a.h.db.run(
        lambda c: c.execute("SELECT COUNT(*) FROM invocations").fetchone()[0]
    )
    assert rows == 0
    # An ID from create works.
    conversation = await env.new(agent)
    await env.send(agent, conversation, "hello")
    await env.wait_status(agent, conversation, lambda s: s == "ok")


async def test_busy_chat_conversations_of_an_agent_are_capped(env: Env) -> None:
    agent = await env.agent(concurrency={"mode": "single"})
    # Each turn calls a tool that needs approval, so each lane stays busy.
    env.model.default = tool("ha.call_service", CALL, "c1")
    service = env.a.approvals.service()
    conversations = [await env.new(agent) for _ in range(4)]
    for conversation in conversations[:3]:
        await env.send(agent, conversation, "turn on")
    await wait_until(lambda: len(service._waiters) == 3)
    # A fourth busy conversation is refused (default limit 3).
    status, body = await env.post(
        env.url(agent.id, f"/conversations/{conversations[3]}/messages"),
        {"text": "turn on"},
    )
    assert status == 429
    assert body["error"]["code"] == "queue_full"
    # A busy conversation still takes a message: it only queues.
    status, _ = await env.post(
        env.url(agent.id, f"/conversations/{conversations[0]}/messages"),
        {"text": "and again"},
    )
    assert status == 202
    # Another agent has its own limit.
    other = await env.agent(name="Other")
    free = await env.new(other)
    env.model.default = text("ok")
    await env.send(other, free, "hello")
    await env.wait_status(other, free, lambda s: s == "ok")
    # When a lane frees, a new conversation is accepted again.
    for waiter_id in list(service._waiters):
        await service.answer(waiter_id, "reject", APPROVER, "api")
    env.model.default = text("done")
    await wait_until(lambda: not service._waiters)
    for _ in range(200):
        status, body = await env.post(
            env.url(agent.id, f"/conversations/{conversations[3]}/messages"),
            {"text": "turn on"},
        )
        if status == 202:
            break
        await asyncio.sleep(0.02)
    assert status == 202


def test_chat_lane_limit_option_is_checked() -> None:
    assert RouterConfig().chat_max_lanes == 3
    assert RouterConfig(chat_max_lanes=1).chat_max_lanes == 1
    for bad in (0, -1, True, "3"):
        with pytest.raises(ConfigError):
            RouterConfig(chat_max_lanes=bad)  # type: ignore[arg-type]
