"""Asynchronous operator requests (TASK-86): approvals and questions that do
not hold a call.

Every test uses FakeHA and the approvals component of ``test_approvals``.
The held call is ``light.turn_on`` on ``light.kitchen``. A deferred context
(``ToolContext.deferred``, the context of a code turn) files the request and
returns at once. The delivery runs the accepted call again through the tool
executor and gives the decision to a fake wake service.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import Agent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.approvals import service as approval_service
from hagent_app.approvals.delivery import RequestDelivery, replay_context, retry_loop
from hagent_app.approvals.desk import OperatorDesk
from hagent_app.approvals.questions import (
    AnswerError,
    OperatorQuestion,
    check_answer,
)
from hagent_app.approvals.service import ApprovalRecord, Filed
from hagent_app.code.calls import CodeCalls
from hagent_app.tools import ToolContext, ToolResult
from hagent_app.tools.base import Prepared
from hagent_app.tools.shadow import ShadowLog, ShadowQuery
from helpers.legacy import with_legacy_private_store
from helpers.wait import wait_until
from pydantic import ValidationError
from test_approvals import (
    APPROVE,
    APPROVER,
    CALL,
    OTHER,
    Env,
    actions,
    api_env,
    approval_env,
    light_calls,
    notify_calls,
)

QUESTION = {
    "question": "Which room first?",
    "options": [
        {"label": "Kitchen", "description": None},
        {"label": "Hall", "description": None},
    ],
    "multi_select": False,
    "allow_text": True,
}


class Turns:
    """A fake wake service: it records each decision and runs the mark."""

    def __init__(self, db: Any) -> None:
        self.db = db
        self.decisions: list[tuple[str, dict[str, Any]]] = []
        self.take = True

    async def __call__(
        self,
        agent_id: str,
        decision: Mapping[str, Any],
        mark: Callable[[sqlite3.Connection], object],
    ) -> bool:
        if not self.take:
            return False
        await self.db.run(mark)
        self.decisions.append((agent_id, dict(decision)))
        return True


def deferred(agent: Agent, call_id: str = "call-1") -> ToolContext:
    return ToolContext(
        agent, invocation_id="inv-1", deferred=True, tool_call_id=call_id
    )


class Handler:
    """A fake router: it records each invocation of the handler code."""

    def __init__(self) -> None:
        self.invocations: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, agent_id: str, decision: Mapping[str, Any]) -> bool:
        self.invocations.append((agent_id, dict(decision)))
        return True


def bind(env: Env, handler: Handler | None = None) -> tuple[RequestDelivery, Turns]:
    """A delivery over the harness executor, bound to the service. The
    operator tools use the real desk."""
    env.h.operator.desk = OperatorDesk(env.approvals, lambda: env.h.executor)
    turns = Turns(env.h.db)
    service = env.approvals.service()

    async def run_call(record: ApprovalRecord) -> Mapping[str, Any]:
        agent = await env.h.agents.get(record.agent_id)
        assert agent is not None
        result = await env.h.executor.execute(
            replay_context(agent, record), record.tool, dict(record.arguments or {})
        )
        return result.to_data()

    delivery = RequestDelivery(
        env.h.db, service, run_call=run_call, to_turn=turns, to_handler=handler
    )
    service.on_decided = delivery.deliver
    return delivery, turns


async def deferred_call(
    env: Env, agent: Agent, arguments: Mapping[str, Any]
) -> ToolResult:
    return await env.h.executor.execute(
        deferred(agent, "call-x"), "ha.call_service", dict(arguments)
    )


async def call_deferred(env: Env, agent: Agent, call_id: str = "call-1") -> ToolResult:
    return await env.h.executor.execute(
        deferred(agent, call_id), "ha.call_service", CALL
    )


# ------------------------------------------------------------- approvals


async def test_held_call_returns_at_once_and_runs_after_accept(tmp_path: Path) -> None:
    async with approval_env(tmp_path, timeout_seconds=0.2) as env:
        _, turns = bind(env)
        agent = await env.agent()
        result = await asyncio.wait_for(call_deferred(env, agent), 2)
        assert result.error_code == "approval_pending"
        record = await env.record()
        assert record.id in (result.error or "")
        assert (record.mode, record.kind, record.origin) == ("async", "call", "turn")
        assert record.tool_call_id == "call-1"
        assert light_calls(env.ha) == []
        # The time limit of the settings does not apply.
        await asyncio.sleep(0.3)
        assert (await env.record(record.id)).status == "pending"

        accept, _ = actions(await env.sent())
        await env.tap(accept, APPROVER)
        await wait_until(lambda: len(turns.decisions) == 1)
        assert len(light_calls(env.ha)) == 1
        agent_id, decision = turns.decisions[0]
        assert agent_id == agent.id
        assert decision["kind"] == "operator_approval"
        assert decision["status"] == "accepted"
        assert decision["result"]["ok"] is True
        record = await env.record(record.id)
        assert record.delivered_at is not None
        assert record.result["ok"] is True
        assert len(notify_calls(env.ha, clear=True)) == 1


async def test_rejected_call_never_reaches_ha(tmp_path: Path) -> None:
    async with approval_env(tmp_path) as env:
        _, turns = bind(env)
        agent = await env.agent()
        await call_deferred(env, agent)
        _, reject = actions(await env.sent())
        await env.tap(reject, APPROVER)
        await wait_until(lambda: len(turns.decisions) == 1)
        assert turns.decisions[0][1]["status"] == "rejected"
        assert "result" not in turns.decisions[0][1]
        assert light_calls(env.ha) == []


async def test_answer_of_another_user_has_no_effect(tmp_path: Path) -> None:
    async with approval_env(tmp_path) as env:
        _, turns = bind(env)
        await call_deferred(env, await env.agent())
        accept, _ = actions(await env.sent())
        await env.tap(accept, OTHER)
        answers = await env.answers(1)
        assert answers[0]["outcome"] == "not_approver"
        assert (await env.record()).status == "pending"
        assert turns.decisions == []
        assert light_calls(env.ha) == []


async def test_same_call_again_gets_the_same_request(tmp_path: Path) -> None:
    async with approval_env(tmp_path) as env:
        bind(env)
        agent = await env.agent()
        first = await call_deferred(env, agent, "call-1")
        second = await call_deferred(env, agent, "call-2")
        assert second.error_code == "approval_pending"
        assert "already pending" in (second.error or "")
        rows = await env.approvals.service().list_requests()
        assert len(rows) == 1
        assert rows[0].id in (first.error or "")
        await env.sent()
        assert len(notify_calls(env.ha, clear=False)) == 1


async def test_request_outlives_a_restart_and_is_delivered_once(tmp_path: Path) -> None:
    async with approval_env(tmp_path) as env:
        agent = await env.agent()
        await call_deferred(env, agent)
        accept, _ = actions(await env.sent())
        record = await env.record()
        # The app stops and starts again: the request stays pending.
        await env.approvals.stop()
        await env.approvals.start(env.ctx)
        await wait_until(lambda: env.approvals._app_user is not None)
        assert (await env.record(record.id)).status == "pending"

        _, turns = bind(env)
        await env.tap(accept, APPROVER)
        await wait_until(lambda: len(turns.decisions) == 1)
        assert len(light_calls(env.ha)) == 1

        # A second delivery and a recovery change nothing.
        delivery, _ = bind(env)
        assert await delivery.deliver(record.id) is False
        assert await delivery.recover() == 0
        assert len(light_calls(env.ha)) == 1


async def test_recover_delivers_a_decision_from_before(tmp_path: Path) -> None:
    async with approval_env(tmp_path) as env:
        agent = await env.agent()
        _, turns = bind(env)
        turns.take = False
        await call_deferred(env, agent)
        _, reject = actions(await env.sent())
        await env.tap(reject, APPROVER)
        record = await env.record()
        await asyncio.sleep(0.05)
        assert (await env.record(record.id)).delivered_at is None

        delivery, turns = bind(env)
        assert await delivery.recover() == 1
        assert [d["request_id"] for _, d in turns.decisions] == [record.id]


async def test_call_interrupted_by_a_stop_never_runs_twice(tmp_path: Path) -> None:
    async with approval_env(tmp_path) as env:
        agent = await env.agent()
        service = env.approvals.service()
        await call_deferred(env, agent)
        accept, _ = actions(await env.sent())
        await env.tap(accept, APPROVER)
        record = await env.record()
        await asyncio.sleep(0.05)
        # The run started before a stop and left no result.
        assert await service.claim_run(record.id)

        delivery, turns = bind(env)
        assert await delivery.recover() == 1
        decision = turns.decisions[0][1]
        assert decision["result"]["error"]["code"] == "approval_interrupted"
        assert light_calls(env.ha) == []


async def test_three_deliveries_run_the_call_once_with_its_result(
    tmp_path: Path,
) -> None:
    """Review D1: concurrent deliveries of one request share one lock. The
    call runs once, and its result is never replaced by
    ``approval_interrupted``."""
    async with approval_env(tmp_path) as env:
        agent = await env.agent()
        await call_deferred(env, agent)
        accept, _ = actions(await env.sent())
        await env.tap(accept, APPROVER)
        record = await env.record()
        await asyncio.sleep(0.05)
        delivery, turns = bind(env)
        results = await asyncio.gather(*(delivery.deliver(record.id) for _ in range(3)))
        assert results.count(True) == 1
        assert len(turns.decisions) == 1
        assert turns.decisions[0][1]["result"]["ok"] is True
        assert len(light_calls(env.ha)) == 1
        stored = await env.record(record.id)
        assert stored.result["ok"] is True
        assert delivery._locks == {}
        # A late result does not replace the result of the run.
        await env.approvals.service().set_result(record.id, {"ok": False})
        assert (await env.record(record.id)).result["ok"] is True


async def test_a_refused_turn_decision_is_delivered_again(tmp_path: Path) -> None:
    """Review D2: the wake service refuses a decision (no waker yet). The
    retry loop delivers it later, without an app restart."""
    async with approval_env(tmp_path) as env:
        delivery, turns = bind(env)
        turns.take = False
        agent = await env.agent()
        await call_deferred(env, agent)
        _, reject = actions(await env.sent())
        await env.tap(reject, APPROVER)
        record = await env.record()
        await asyncio.sleep(0.05)
        assert turns.decisions == []
        assert (await env.record(record.id)).delivered_at is None
        loop = asyncio.create_task(
            retry_loop(delivery, env.approvals.service(), interval=0.01)
        )
        try:
            await asyncio.sleep(0.05)
            turns.take = True
            await wait_until(lambda: len(turns.decisions) == 1)
        finally:
            loop.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await loop
        assert turns.decisions[0][1]["status"] == "rejected"
        assert (await env.record(record.id)).delivered_at is not None


async def test_changed_call_after_accept_is_stale(tmp_path: Path) -> None:
    async with approval_env(tmp_path) as env:
        agent = await env.agent()
        await call_deferred(env, agent)
        accept, _ = actions(await env.sent())
        await env.tap(accept, APPROVER)
        record = await env.record()
        await asyncio.sleep(0.05)
        other = {**CALL, "data": {"brightness": 10}}
        ctx = ToolContext(agent, invocation_id="inv-1", approved_request=record.id)
        result = await env.h.executor.execute(ctx, "ha.call_service", other)
        assert result.error_code == "approval_stale"
        assert light_calls(env.ha) == []


async def test_a_plain_code_call_keeps_its_refusal(tmp_path: Path) -> None:
    """Only a deferred context (a code turn, or operator.request_call) files
    a request. A plain call from code fails as before, and files nothing."""
    async with approval_env(tmp_path) as env:
        agent = await env.agent()
        code = ToolContext(agent, origin="code")
        result = await env.h.executor.execute(code, "ha.call_service", CALL)
        assert result.error_code == "approval_required"
        coded = await env.h.executor.for_code().execute(
            ToolContext(agent, origin="code", deferred=True), "ha.call_service", CALL
        )
        # The code executor has no gate: the call cannot file a request.
        assert coded.error_code == "approval_unavailable"
        assert await env.approvals.service().list_requests() == []
        assert light_calls(env.ha) == []


async def _shadow_agent(env: Env) -> Agent:
    """A code agent in shadow mode with the approval rule of ``APPROVE``."""
    env.h.agents._code_agents = lambda: True
    agent = await env.h.agent(kind="code", mode="shadow", **APPROVE)
    env.h.reset()
    return agent


async def _shadow_rows(env: Env, agent: Agent) -> list[dict[str, Any]]:
    return await ShadowLog(env.h.db).list(ShadowQuery(agent.id))


async def test_a_shadow_call_files_a_recorded_request(tmp_path: Path) -> None:
    """TASK-147 AC4: a call of a shadow agent that needs approval files a
    request as in live mode. The approver sees that the write is recorded
    only; the agent gets the result of a live call. After the accept, the
    app records the write and HA gets nothing."""
    async with approval_env(tmp_path) as env:
        _, turns = bind(env)
        live = await env.agent()
        live_result = await call_deferred(env, live)
        await env.sent(1)
        shadow = await _shadow_agent(env)
        result = await call_deferred(env, shadow)
        assert result.error_code == live_result.error_code == "approval_pending"
        records = {r.agent_id: r for r in await env.approvals.service().list_requests()}
        record = records[shadow.id]
        # The agent sees the same text, but for the request ID.
        assert (result.error or "").replace(record.id, "ID") == (
            live_result.error or ""
        ).replace(records[live.id].id, "ID")
        assert record.request == records[live.id].request
        assert record.recorded is True
        assert approval_service.RECORDED_ONLY_LINE in record.summary
        assert record.to_json()["recorded"] is True
        # The harness reset of the shadow agent cleared the first send.
        message = await env.sent()
        assert approval_service.RECORDED_ONLY_LINE in message["message"]
        assert light_calls(env.ha) == []

        accept, _ = actions(message)
        await env.tap(accept, APPROVER)
        await wait_until(lambda: len(turns.decisions) == 1)
        agent_id, decision = turns.decisions[0]
        assert agent_id == shadow.id
        assert decision["status"] == "accepted"
        assert decision["result"]["ok"] is True
        assert "recorded" not in decision
        assert "shadow" not in str(decision).lower()
        assert light_calls(env.ha) == []
        [row] = await _shadow_rows(env, shadow)
        assert row["target"] == "light.turn_on"


async def test_a_live_request_has_no_recorded_line(tmp_path: Path) -> None:
    async with approval_env(tmp_path) as env:
        bind(env)
        await call_deferred(env, await env.agent())
        record = await env.record()
        assert record.recorded is False
        assert approval_service.RECORDED_ONLY_LINE not in record.summary


async def test_a_recorded_request_stays_recorded_after_a_switch_to_live(
    tmp_path: Path,
) -> None:
    """The approver accepted a recorded write: the run after a switch to
    live mode records it too, and HA gets nothing (fail closed)."""
    async with approval_env(tmp_path) as env:
        _, turns = bind(env)
        shadow = await _shadow_agent(env)
        await call_deferred(env, shadow)
        record = await env.record()
        assert record.recorded is True
        data = shadow.definition.to_data()
        data["mode"] = "live"
        await env.h.agents.update(
            shadow.id, AgentDefinition.from_json(json.dumps(data))
        )
        accept, _ = actions(await env.sent())
        await env.tap(accept, APPROVER)
        await wait_until(lambda: len(turns.decisions) == 1)
        assert turns.decisions[0][1]["result"]["ok"] is True
        assert light_calls(env.ha) == []
        assert len(await _shadow_rows(env, shadow)) == 1


async def test_a_live_call_does_not_join_a_recorded_request(
    tmp_path: Path,
) -> None:
    """After a switch to live, the same call files a new request: the
    pending recorded request would only record it."""
    async with approval_env(tmp_path) as env:
        bind(env)
        shadow = await _shadow_agent(env)
        first = await call_deferred(env, shadow, "call-1")
        data = shadow.definition.to_data()
        data["mode"] = "live"
        live = await env.h.agents.update(
            shadow.id, AgentDefinition.from_json(json.dumps(data))
        )
        second = await call_deferred(env, live, "call-2")
        assert first.error_code == second.error_code == "approval_pending"
        assert "already pending" not in (second.error or "")
        records = await env.approvals.service().list_requests()
        assert sorted(r.recorded for r in records) == [False, True]


async def test_a_recorded_approval_does_not_fit_a_live_run(tmp_path: Path) -> None:
    """The gate refuses the run of an accepted recorded request when the
    call would not be recorded (fail closed)."""
    async with approval_env(tmp_path) as env:
        bind(env)
        shadow = await _shadow_agent(env)
        await call_deferred(env, shadow)
        record = await env.record()
        service = env.approvals.service()
        assert await service.answer(record.id, "accept", APPROVER, "api") == "applied"
        ctx = ToolContext(shadow, invocation_id="inv-1", approved_request=record.id)
        request = Prepared(request=record.request)
        live_run = await service.approved(ctx, "ha.call_service", request)
        assert (live_run.accepted, live_run.code) == (False, "approval_stale")
        recorded_run = await service.approved(
            ctx, "ha.call_service", replace(request, recorded_only=True)
        )
        assert recorded_run.accepted


async def test_a_shadow_call_that_waits_tells_the_approver(tmp_path: Path) -> None:
    """A call that waits for the approver (no deferred context): the
    request of a shadow agent says that the write is recorded only."""
    async with approval_env(tmp_path) as env:
        shadow = await _shadow_agent(env)
        task = asyncio.create_task(
            env.h.executor.execute(
                ToolContext(shadow, invocation_id="inv-1"), "ha.call_service", CALL
            )
        )
        message = await env.sent()
        assert approval_service.RECORDED_ONLY_LINE in message["message"]
        accept, _ = actions(message)
        await env.tap(accept, APPROVER)
        result = await asyncio.wait_for(task, 5)
        assert result.ok, result.error
        assert result.recorded is not None
        assert light_calls(env.ha) == []
        assert len(await _shadow_rows(env, shadow)) == 1


# ------------------------------------------------------------- handler code


async def code_agent(env: Env) -> Agent:
    env.h.agents._code_agents = lambda: True
    agent = await env.h.agent(kind="code", **APPROVE)
    env.h.reset()
    return agent


def handler_calls(env: Env, agent: Agent, source: str = "event") -> CodeCalls:
    return CodeCalls(env.h.executor.for_code(), agent, "inv-code", source)


async def test_handler_code_files_a_call_and_gets_the_decision_later(
    tmp_path: Path,
) -> None:
    """AC #5: operator.request_call files an asynchronous request and
    returns at once. After the accept, the app runs the call once and the
    decision starts an invocation of the handler."""
    async with approval_env(tmp_path) as env:
        handler = Handler()
        _, turns = bind(env, handler)
        agent = await code_agent(env)
        calls = handler_calls(env, agent)
        held = {"tool": "ha.call_service", "arguments": CALL}
        result = await asyncio.wait_for(calls.run("operator.request_call", held), 2)
        assert result.error_code == "approval_pending"
        record = await env.record()
        assert (record.mode, record.origin, record.invocation_id) == (
            "async",
            "code",
            "inv-code",
        )
        assert light_calls(env.ha) == []
        # A plain call from code keeps its refusal and files nothing.
        plain = await calls.run("ha.call_service", CALL)
        assert plain.error_code == "approval_required"
        assert len(await env.approvals.service().list_requests()) == 1

        accept, _ = actions(await env.sent())
        await env.tap(accept, APPROVER)
        await wait_until(lambda: len(handler.invocations) == 1)
        assert turns.decisions == []
        assert len(light_calls(env.ha)) == 1
        agent_id, decision = handler.invocations[0]
        assert agent_id == agent.id
        assert decision["kind"] == "operator_approval"
        assert decision["status"] == "accepted"
        assert decision["result"]["ok"] is True
        assert (await env.record(record.id)).delivered_at is not None
        # The audit log has the approved run of the call.
        entries = await env.h.audit.entries(agent.id, limit=100)
        runs = [e for e in entries if e.tool == "ha.call_service"]
        assert "allowed" in {e.decision for e in runs}, runs


async def test_an_accepted_handler_knowledge_write_has_its_audit_row(
    tmp_path: Path,
) -> None:
    """Review B1: knowledge.write does not change HA and is not audited by
    itself. Its run after an accept is a call from code, with the audit
    row and the origin of a call from code."""
    async with approval_env(tmp_path) as env:
        handler = Handler()
        bind(env, handler)
        env.h.agents._code_agents = lambda: True
        agent = await env.h.agent(
            kind="code", tools__self=True, approval__tools=["knowledge.write"]
        )
        agent = await with_legacy_private_store(env.h.db, agent)
        assert agent.private_store is not None
        env.h.reset()
        write = {
            "store_id": agent.private_store.id,
            "path": "a.md",
            "mode": "create",
            "content": "x",
        }
        held = {"tool": "knowledge.write", "arguments": write}
        result = await handler_calls(env, agent).run("operator.request_call", held)
        assert result.error_code == "approval_pending", result.error
        accept, _ = actions(await env.sent())
        await env.tap(accept, APPROVER)
        await wait_until(lambda: len(handler.invocations) == 1)
        decision = handler.invocations[0][1]
        assert decision["result"]["ok"] is True, decision["result"]
        entries = await env.h.audit.entries(agent.id, limit=100)
        runs = [
            e
            for e in entries
            if e.tool == "knowledge.write" and e.decision == "allowed"
        ]
        assert len(runs) == 1, [(e.tool, e.decision, e.status) for e in entries]
        assert runs[0].status == "ok"


async def test_handler_request_without_a_router_waits_for_recover(
    tmp_path: Path,
) -> None:
    async with approval_env(tmp_path) as env:
        bind(env)
        agent = await code_agent(env)
        await handler_calls(env, agent).run(
            "operator.request_call", {"tool": "ha.call_service", "arguments": CALL}
        )
        _, reject = actions(await env.sent())
        await env.tap(reject, APPROVER)
        record = await env.record()
        await asyncio.sleep(0.05)
        assert (await env.record(record.id)).delivered_at is None
        handler = Handler()
        delivery, _ = bind(env, handler)
        assert await delivery.recover() == 1
        assert handler.invocations[0][1]["status"] == "rejected"
        assert light_calls(env.ha) == []


# ------------------------------------------------------------- questions


async def test_a_question_of_a_turn_returns_at_once(tmp_path: Path) -> None:
    """AC #3: operator.ask files a multiple-choice question and returns at
    once. The same open question gets the same request. The answer becomes
    a wake reason of the agent."""
    async with approval_env(tmp_path) as env:
        _, turns = bind(env)
        agent = await code_agent(env)
        calls = handler_calls(env, agent, source="code_turn")
        asked = await asyncio.wait_for(calls.run("operator.ask", QUESTION), 2)
        assert asked.ok, asked.error
        again = await calls.run("operator.ask", QUESTION)
        assert again.data["request_id"] == asked.data["request_id"]
        record = await env.record()
        assert (record.kind, record.origin) == ("question", "turn")
        assert len(await env.approvals.service().list_requests()) == 1
        service = env.approvals.service()
        answer = check_answer(record.question, ["Kitchen"], None)
        assert await service.answer_question(record.id, answer, APPROVER, "api") == (
            "applied"
        )
        await wait_until(lambda: len(turns.decisions) == 1)
        assert turns.decisions[0][1]["answer"] == {
            "selected": ["Kitchen"],
            "text": None,
        }


async def test_open_requests_have_a_runaway_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S1: past the limit of open requests, a new question or held
    call fails with ``request_limit``. The app files no row and sends no
    notification. A pending request with the same key still merges."""
    monkeypatch.setattr(approval_service, "MAX_OPEN_PER_AGENT", 2)
    async with approval_env(tmp_path) as env:
        bind(env)
        agent = await code_agent(env)
        calls = handler_calls(env, agent, source="code_turn")
        first = await calls.run("operator.ask", {"question": "One?"})
        assert first.ok, first.error
        held = await handler_calls(env, agent).run(
            "operator.request_call", {"tool": "ha.call_service", "arguments": CALL}
        )
        assert held.error_code == "approval_pending", held.error
        await env.sent(2)
        asked = await calls.run("operator.ask", {"question": "Three?"})
        assert asked.error_code == "request_limit", asked.error
        assert "2 open requests" in (asked.error or "")
        other = await deferred_call(env, agent, {**CALL, "data": {"brightness": 9}})
        assert other.error_code == "request_limit", other.error
        again = await calls.run("operator.ask", {"question": "One?"})
        assert again.data["request_id"] == first.data["request_id"]
        assert len(await env.approvals.service().list_requests()) == 2
        await asyncio.sleep(0.05)
        assert len(notify_calls(env.ha, clear=False)) == 2
        assert light_calls(env.ha) == []


async def test_question_answer_reaches_the_agent(tmp_path: Path) -> None:
    async with approval_env(tmp_path) as env:
        _, turns = bind(env)
        agent = await env.agent()
        service = env.approvals.service()
        filed = await service.ask(
            agent_id=agent.id,
            agent_version=agent.version,
            agent_name=agent.name,
            invocation_id="inv-1",
            origin="turn",
            tool_call_id="call-9",
            question=QUESTION,
        )
        assert isinstance(filed, Filed) and filed.new
        record = await env.record()
        assert record.kind == "question"
        sent = await env.sent()
        # The notification holds no text of the model, and no buttons.
        assert "Which room" not in sent["message"]
        assert "actions" not in sent.get("data", {})

        answer = check_answer(record.question, ["Hall"], "after lunch")
        assert await service.answer_question(record.id, answer, OTHER, "api") == (
            "not_approver"
        )
        assert await service.answer_question(record.id, answer, APPROVER, "api") == (
            "applied"
        )
        await wait_until(lambda: len(turns.decisions) == 1)
        decision = turns.decisions[0][1]
        assert decision["kind"] == "operator_question"
        assert decision["status"] == "answered"
        assert decision["answer"] == {"selected": ["Hall"], "text": "after lunch"}
        assert decision["question"]["question"] == "Which room first?"
        assert await service.answer_question(record.id, answer, APPROVER, "api") == (
            "late"
        )


def test_question_shapes() -> None:
    free = OperatorQuestion(question="What is the target?").data()
    assert free["options"] == [] and free["allow_text"] is True
    with pytest.raises(ValidationError):
        OperatorQuestion(question="x", options=({"label": "only"},))
    with pytest.raises(ValidationError):
        OperatorQuestion(question="bad\x1b[2J")
    with pytest.raises(ValidationError):
        OperatorQuestion(question="x", options=({"label": "A"}, {"label": "a"}))


def test_answer_must_fit_the_question() -> None:
    with pytest.raises(AnswerError):
        check_answer(QUESTION, ["Garage"], None)
    with pytest.raises(AnswerError):
        check_answer(QUESTION, ["Kitchen", "Hall"], None)
    with pytest.raises(AnswerError):
        check_answer(QUESTION, [], " ")
    with pytest.raises(AnswerError):
        check_answer({**QUESTION, "allow_text": False}, ["Hall"], "and more")
    with pytest.raises(AnswerError):
        check_answer({"question": "q", "options": []}, [], "x" * 2001)
    assert check_answer({"question": "q", "options": []}, [], " 21 C ") == {
        "selected": [],
        "text": "21 C",
    }
    assert check_answer({**QUESTION, "multi_select": True}, ["Kitchen", "Hall"], "")[
        "selected"
    ] == ["Kitchen", "Hall"]


# ------------------------------------------------------------- the API


async def test_api_answers_a_question(tmp_path: Path) -> None:
    """The answer route takes an answer of a question: one tap on an
    option, an optional short text. A bad answer or a wrong decision fails
    and changes nothing."""
    async with (
        api_env(tmp_path) as (env, base),
        aiohttp.ClientSession() as session,
    ):
        _, turns = bind(env)
        agent = await env.agent()
        service = env.approvals.service()
        await service.ask(
            agent_id=agent.id,
            agent_version=agent.version,
            agent_name=agent.name,
            invocation_id="inv-1",
            origin="turn",
            tool_call_id=None,
            question=QUESTION,
        )
        record = await env.record()
        headers = {"X-Remote-User-Id": APPROVER}
        async with session.get(f"{base}?status=pending", headers=headers) as resp:
            [item] = (await resp.json())["approvals"]
        assert (item["kind"], item["mode"]) == ("question", "async")
        assert item["question"]["options"][1]["label"] == "Hall"
        url = f"{base}/{record.id}/answer"
        for body, code in (
            ({"decision": "accept"}, "invalid_body"),
            ({"decision": "answer", "selected": ["Garage"]}, "invalid_answer"),
            ({"decision": "answer", "selected": "Hall"}, "invalid_body"),
        ):
            async with session.post(url, json=body, headers=headers) as resp:
                assert resp.status == 400
                assert (await resp.json())["error"]["code"] == code
        assert (await env.record(record.id)).status == "pending"
        async with session.post(
            url,
            json={"decision": "answer", "selected": ["Hall"], "text": "today"},
            headers={"X-Remote-User-Id": OTHER},
        ) as resp:
            assert resp.status == 403
        async with session.post(
            url,
            json={"decision": "answer", "selected": ["Hall"], "text": "today"},
            headers=headers,
        ) as resp:
            assert resp.status == 200
            body = await resp.json()
        assert body["status"] == "answered"
        assert body["answer"] == {"selected": ["Hall"], "text": "today"}
        await wait_until(lambda: len(turns.decisions) == 1)
        async with session.post(
            url, json={"decision": "reject"}, headers=headers
        ) as resp:
            assert resp.status == 409


async def test_api_rejects_a_question(tmp_path: Path) -> None:
    async with (
        api_env(tmp_path) as (env, base),
        aiohttp.ClientSession() as session,
    ):
        _, turns = bind(env)
        agent = await env.agent()
        await env.approvals.service().ask(
            agent_id=agent.id,
            agent_version=agent.version,
            agent_name=agent.name,
            invocation_id="inv-1",
            origin="turn",
            tool_call_id=None,
            question={"question": "Target?", "options": []},
        )
        record = await env.record()
        async with session.post(
            f"{base}/{record.id}/answer",
            json={"decision": "reject"},
            headers={"X-Remote-User-Id": APPROVER},
        ) as resp:
            assert resp.status == 200
        await wait_until(lambda: len(turns.decisions) == 1)
        decision = turns.decisions[0][1]
        assert (decision["kind"], decision["status"]) == (
            "operator_question",
            "rejected",
        )
