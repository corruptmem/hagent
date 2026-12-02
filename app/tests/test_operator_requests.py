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
import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents import Agent
from hagent_app.approvals.delivery import RequestDelivery
from hagent_app.approvals.questions import (
    AnswerError,
    OperatorQuestion,
    check_answer,
)
from hagent_app.approvals.service import ApprovalRecord, Filed
from hagent_app.tools import ToolContext, ToolResult
from helpers.wait import wait_until
from pydantic import ValidationError
from test_approvals import (
    APPROVER,
    CALL,
    OTHER,
    Env,
    actions,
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


def bind(env: Env) -> tuple[RequestDelivery, Turns]:
    """A delivery over the harness executor, bound to the service."""
    turns = Turns(env.h.db)
    service = env.approvals.service()

    async def run_call(record: ApprovalRecord) -> Mapping[str, Any]:
        agent = await env.h.agents.get(record.agent_id)
        assert agent is not None
        ctx = ToolContext(
            agent,
            invocation_id=record.invocation_id,
            source="operator",
            approved_request=record.id,
        )
        result = await env.h.executor.execute(
            ctx, record.tool, dict(record.arguments or {})
        )
        return result.to_data()

    delivery = RequestDelivery(env.h.db, service, run_call=run_call, to_turn=turns)
    service.on_decided = delivery.deliver
    return delivery, turns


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


async def test_shadow_and_code_calls_keep_their_refusal(tmp_path: Path) -> None:
    async with approval_env(tmp_path) as env:
        agent = await env.agent()
        code = ToolContext(agent, origin="code", deferred=True)
        result = await env.h.executor.execute(code, "ha.call_service", CALL)
        assert result.error_code == "approval_required"
        assert await env.approvals.service().list_requests() == []


# ------------------------------------------------------------- questions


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
