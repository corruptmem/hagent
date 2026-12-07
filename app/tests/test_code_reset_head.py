"""The head of the history after a reset keeps the tool pairing (TASK-207).

Live, a code agent saved no snapshot in each turn after one turn. Each
turn started from the same old snapshot, reset the history before its
first request (``ColdCacheReset``, TASK-194), and then held a history that
broke the tool pairing (``is_provider_valid`` false). ``StepPersistence``
saves a complete snapshot only of a history that keeps the pairing.

The shape comes from three turns:

1. A turn fails at a model request after a tool step. Its newest complete
   snapshot ends with the request of the tool returns.
2. The next turn continues from it. Pydantic AI merges the turn prompt into
   that request. The cold reset keeps it after the notice.
3. The cold reset of the next turn finds no user prompt before the notice.
   The harness ``ResetCompaction`` keeps the first request with a user
   prompt as the head, with its tool returns. ``_with_run_head`` removes
   the prompt and leaves the returns, with no call, before the notice.

The tests run these turns on the production runner and step store, and
prove that each turn saves a snapshot again. A check on each reset of the
tests (``reset_pairing``) proves that each history after a reset keeps the
pairing.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from hagent_app.code.compaction_steps import clean_head
from hagent_app.code.conversation import run_id
from helpers.reset_check import OK
from pydantic_ai.messages import (
    InstructionDeltaPart,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    OperatorSource,
    OperatorText,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo
from pydantic_ai_harness.compaction import ResetNoticePart
from pydantic_ai_harness.step_persistence import is_provider_valid
from test_code_cache_compaction import _install
from test_code_cold_reset import _after, _chat, _notices, _on
from test_code_conversation import Rig, _text, rig

__all__ = ["rig"]


def _two_calls_then_fail(
    messages: list[ModelMessage], _info: AgentInfo
) -> ModelResponse:
    """Two tool calls in one response, then a failed model request."""
    last = messages[-1]
    if isinstance(last, ModelRequest) and any(
        isinstance(p, ToolReturnPart) for p in last.parts
    ):
        msg = "the provider failed"
        raise RuntimeError(msg)
    return ModelResponse(
        parts=[
            ToolCallPart("search_work_log", {}, tool_call_id="a"),
            ToolCallPart("search_work_log", {}, tool_call_id="b"),
        ]
    )


async def _saved(rig: Rig, agent: Any, turn: int) -> bool:
    found = await rig.runner.store(agent.id).latest_snapshot(
        run_id=run_id(agent.id, turn)
    )
    return found is not None


async def test_turns_after_a_failed_tool_step_save_snapshots(
    rig: Rig,
    monkeypatch: pytest.MonkeyPatch,
    reset_pairing: list[str],
) -> None:
    """AC1, AC2: the live sequence. Turn 1 fails after a tool step (the
    provider fails at the next model request). Turn 2
    continues from its tool returns, and turns 3 and 4 reset the history
    before their first request. Each later turn saves a complete snapshot
    and continues from the turn before it."""
    _install(rig, monkeypatch)
    agent = await rig.agent(capabilities=_on())
    rig.script.reply = _two_calls_then_fail
    first = await rig.turn(agent, _chat("first"))
    assert not first.ok
    rig.script.reply = lambda _m, _i: _text("done")
    for turn in (2, 3, 4):
        await _after(rig, agent, timedelta(hours=2))
        outcome = await rig.turn(agent, _chat(f"MESSAGE_{turn}"))
        assert outcome.ok, outcome.error
        assert await _saved(rig, agent, turn), turn
        history = await rig.runner.history(agent.id)
        assert is_provider_valid(history.messages)
        assert f"MESSAGE_{turn}" in str(history.messages)
        assert len(_notices(history.messages)) == 1
    # Turns 3 and 4 reset with the merged request of turn 2 in the history.
    assert reset_pairing == [OK, OK, OK]


# ------------------------------------------------------------ the clean head


def _notice(run: str | None = "r1") -> ModelRequest:
    part = ResetNoticePart(
        content=OperatorText("The conversation before this point was cleared."),
        source=OperatorSource(),
        scope="conversation",
        number=1,
        work_log=None,
        kept_responses=1,
    )
    return ModelRequest(parts=[part], run_id=run)


def _orphans() -> ModelRequest:
    """The head of the live snapshot: two tool returns with no call, and
    an instruction change, with no run ID."""
    return ModelRequest(
        parts=[
            ToolReturnPart("logs__errors", "[]", tool_call_id="a"),
            ToolReturnPart("logs__invocations", "[]", tool_call_id="b"),
            InstructionDeltaPart(id=None, content="an instruction change"),
        ]
    )


def _live_shape() -> list[ModelMessage]:
    return [
        _orphans(),
        _notice(),
        ModelRequest(parts=[UserPromptPart("MESSAGE_2")], run_id="r1"),
        ModelResponse(
            parts=[ToolCallPart("read_file", {}, tool_call_id="c")], run_id="r1"
        ),
        ModelRequest(
            parts=[ToolReturnPart("read_file", "text", tool_call_id="c")],
            run_id="r1",
        ),
        _text("done"),
    ]


def test_the_clean_head_removes_the_orphan_returns_of_the_live_head() -> None:
    """``clean_head`` removes the tool returns with no call from the head of
    the live shape. It keeps each other part and message."""
    broken = _live_shape()
    assert not is_provider_valid(broken)
    cleaned = clean_head(broken, 1)
    assert is_provider_valid(cleaned)
    assert [type(p).__name__ for p in cleaned[0].parts] == ["InstructionDeltaPart"]
    assert cleaned[1:] == broken[1:]


def test_the_clean_head_removes_a_call_with_no_return() -> None:
    """A call in the head with no return goes, and its response with it
    when nothing else is left."""
    call = ModelResponse(parts=[ToolCallPart("read_file", {}, tool_call_id="x")])
    messages: list[ModelMessage] = [call, _notice(), _text("done")]
    assert clean_head(messages, 1) == messages[1:]
