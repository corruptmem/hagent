"""Asynchronous approvals in a code turn (TASK-86 AC #2 and #6).

A call of the turn that needs approval does not hold the turn: the gate
files the request and the call returns ``approval_pending``. The model makes
another request before the decision. The decision joins the running turn as
a wake reason before a later request. The open requests of the agent are in
the turn prompt, so the agent does not ask again.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from hagent_app.code.conversation import (
    INBOX_HEAD,
    OPEN_REQUESTS_HEAD,
    ConversationParts,
    ConversationRunner,
    open_requests,
)
from hagent_app.code.history import history_store
from hagent_app.code.wakes import Wake
from hagent_app.repos.service import RepoService
from hagent_app.tools import ApprovalOutcome, Prepared, ToolContext
from helpers.code import PLAIN_CAPABILITIES
from helpers.tools import harness
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo
from test_code_conversation import (
    AGENTS_MARK,
    OPERATOR,
    FakeRuntime,
    Script,
    _chat,
    _prompt_text,
    _text,
    _tool_returns,
)

CALL = {
    "domain": "light",
    "service": "turn_on",
    "target": {"entity_id": "light.kitchen"},
}
HELD = {
    "tools__ha": {"level": "control", "scope": {"areas": ["kitchen"]}},
    "approval__services": ["light.turn_on"],
}


class PendingGate:
    """A gate that files each call and never waits, as the approval
    service does for a deferred context."""

    def __init__(self) -> None:
        self.contexts: list[ToolContext] = []

    async def request(
        self, ctx: ToolContext, tool: str, prepared: Prepared
    ) -> ApprovalOutcome:
        self.contexts.append(ctx)
        return ApprovalOutcome(
            False,
            "approval_pending",
            "filed as approval request r1. The call did not run.",
            request_id="r1",
        )


class Rig:
    def __init__(self, h: Any, repos: RepoService, script: Script, runner: Any):
        self.h = h
        self.repos = repos
        self.script = script
        self.runner = runner
        self.gate: PendingGate = h.executor._approval

    async def agent(self) -> Any:
        agent = await self.h.agent(
            kind="code",
            operator_instructions=OPERATOR,
            capabilities=PLAIN_CAPABILITIES,
            **HELD,
        )
        await self.repos.sync(agent.id)
        tree = self.repos.paths(agent.id).tree
        (tree / "AGENTS.md").write_text(f"# Agent\n\n{AGENTS_MARK}\n")
        return agent


@pytest.fixture
async def rig(tmp_path: Path) -> AsyncIterator[Rig]:
    if shutil.which("git") is None:
        pytest.skip("needs git")
    gate = PendingGate()
    async with harness(tmp_path, approval=gate) as h:
        h.agents._code_agents = lambda: True
        repos = RepoService(h.db, tmp_path / "agents")
        script = Script()
        runtime = FakeRuntime()
        runner = ConversationRunner(
            ConversationParts(
                db=h.db,
                model_for=script.model_for,
                store=lambda _agent_id, root: history_store(root),
                executor=lambda: h.executor,
                repos=lambda: repos,
                runtime=lambda: runtime,  # type: ignore[arg-type, return-value]
            )
        )
        yield Rig(h, repos, script, runner)


def _decision() -> Wake:
    wake = Wake()
    wake.add_request_decision(
        {
            "kind": "operator_approval",
            "request_id": "r1",
            "status": "accepted",
            "tool": "ha.call_service",
            "result": {"ok": True, "data": {"DECISION_MARK": True}},
        }
    )
    return wake


async def test_a_held_call_does_not_hold_the_turn(rig: Rig) -> None:
    """AC #2: the model makes another request before the decision, and the
    decision arrives later in the same turn."""
    agent = await rig.agent()
    inbox_calls: list[int] = []

    async def inbox(_agent_id: str, _turn_id: int) -> Wake | None:
        inbox_calls.append(len(rig.script.requests))
        # Before the third request: after the model went on.
        return _decision() if len(inbox_calls) == 3 else None

    rig.runner.parts.inbox = inbox
    made: list[str] = []

    def reply(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        if not made:
            made.append("call")
            return ModelResponse(
                parts=[ToolCallPart("ha__call_service", CALL, tool_call_id="held-1")]
            )
        if len(made) == 1:
            made.append("other")
            return ModelResponse(
                parts=[ToolCallPart("ha__get_state", {"entity_id": "light.kitchen"})]
            )
        return _text("done")

    rig.script.reply = reply
    outcome = await rig.runner(agent, _chat("turn the light on"), 1)
    assert outcome.ok, outcome.error

    # The gate got a deferred context with the call ID of the model.
    [ctx] = rig.gate.contexts
    assert ctx.deferred is True
    assert ctx.tool_call_id == "held-1"
    assert ctx.arguments == CALL
    # No call reached HA.
    assert [
        c for c in rig.h.ha.commands_of("call_service") if c.get("domain") == "light"
    ] == []
    requests = rig.script.requests
    assert len(requests) == 3
    # Request 2 saw the pending result, and no decision yet.
    second = requests[1][0]
    pending = json.loads(str(_tool_returns(second)[-1].content))
    assert pending["error"]["code"] == "approval_pending"
    assert "DECISION_MARK" not in _prompt_text(second)
    # Request 3 has the decision in the same turn.
    third = _prompt_text(requests[2][0])
    assert INBOX_HEAD in third
    assert "DECISION_MARK" in third


async def test_the_turn_prompt_lists_the_open_requests(rig: Rig) -> None:
    agent = await rig.agent()
    await rig.h.db.run(
        lambda c: c.execute(
            "INSERT INTO approval_requests (id, created_at, expires_at, agent_id, "
            "agent_version, tool, summary, request, approvers, status, mode, "
            "kind, origin, question) VALUES ('q1', '2026-12-02T10:00:00+00:00', "
            "'9999', ?, ?, 'operator.ask', 's', '{}', '[]', 'pending', 'async', "
            "'question', 'turn', ?)",
            (agent.id, agent.version, json.dumps({"question": "OPEN_MARK?"})),
        )
    )
    found = await rig.h.db.run(lambda c: open_requests(c, agent.id))
    assert [item["request_id"] for item in found] == ["q1"]
    rig.script.reply = lambda _m, _i: _text("done")
    outcome = await rig.runner(agent, _chat("hello"), 1)
    assert outcome.ok, outcome.error
    prompt = _prompt_text(rig.script.requests[0][0])
    assert OPEN_REQUESTS_HEAD in prompt
    assert "OPEN_MARK?" in prompt
