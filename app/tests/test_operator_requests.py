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

import aiohttp
import pytest
from hagent_app.agents import Agent
from hagent_app.approvals.delivery import RequestDelivery
from hagent_app.approvals.desk import OperatorDesk
from hagent_app.approvals.questions import (
    AnswerError,
    OperatorQuestion,
    check_answer,
)
from hagent_app.approvals.service import ApprovalRecord, Filed
from hagent_app.code.calls import CodeCalls
from hagent_app.tools import ToolContext, ToolResult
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
        ctx = ToolContext(
            agent,
            invocation_id=record.invocation_id,
            source="operator",
            approved_request=record.id,
            force_shadow=record.shadow,
        )
        result = await env.h.executor.execute(
            ctx, record.tool, dict(record.arguments or {})
        )
        return result.to_data()

    delivery = RequestDelivery(
        env.h.db, service, run_call=run_call, to_turn=turns, to_handler=handler
    )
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


async def test_a_held_call_of_a_shadow_agent_runs_in_shadow(tmp_path: Path) -> None:
    """AC #6 and the lead decision: a shadow agent files its held call as a
    live agent does. After an accept the call takes the shadow step: it is
    recorded and never reaches HA. The request keeps the shadow mark, so
    the run stays in shadow also when the agent is live by then. A shadow
    call that waits for an answer keeps its refusal."""
    async with approval_env(tmp_path) as env:
        _, turns = bind(env)
        agent = await env.agent()
        waiting = ToolContext(agent, invocation_id="inv-1", force_shadow=True)
        refused = await env.h.executor.execute(waiting, "ha.call_service", CALL)
        assert refused.error_code == "approval_required"
        assert await env.approvals.service().list_requests() == []

        held = ToolContext(
            agent,
            invocation_id="inv-1",
            deferred=True,
            tool_call_id="call-1",
            force_shadow=True,
        )
        filed = await env.h.executor.execute(held, "ha.call_service", CALL)
        assert filed.error_code == "approval_pending"
        record = await env.record()
        assert record.shadow is True
        assert record.to_json()["shadow"] is True
        accept, _ = actions(await env.sent())
        # The agent itself is live (no force_shadow in the delivery): the
        # mark of the request keeps the run in shadow.
        assert agent.definition.mode != "shadow"
        await env.tap(accept, APPROVER)
        await wait_until(lambda: len(turns.decisions) == 1)
        decision = turns.decisions[0][1]
        assert decision["status"] == "accepted"
        assert decision["result"]["ok"] is True, decision["result"]
        assert light_calls(env.ha) == []
        entries = await env.h.audit.entries(agent.id, limit=100)
        # The run is a shadow record (audit status dry_run), after the
        # filed call and the refused call.
        assert decision["result"]["data"]["shadow"] is True
        assert [(e.decision, e.status, e.reason_code) for e in entries] == [
            ("allowed", "dry_run", None),
            ("denied", "denied", "approval_pending"),
            ("denied", "denied", "approval_required"),
        ]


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
