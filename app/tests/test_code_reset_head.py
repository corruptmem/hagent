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
tests (``_checked``) proves that each history after a reset keeps the
pairing.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from hagent_app.code.compaction_steps import clean_head
from hagent_app.code.conversation import run_id
from hagent_app.code.history import repair_head
from helpers.reset_check import OK, reset_pairing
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

__all__ = ["reset_pairing", "rig"]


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


# ------------------------------------------------------------ the repair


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


def test_the_repair_removes_the_orphan_parts_of_the_head_only() -> None:
    """The repair removes the tool returns with no call from the head, and
    keeps each other part and message."""
    broken = _live_shape()
    assert not is_provider_valid(broken)
    repaired, cause = repair_head(broken)
    assert is_provider_valid(repaired)
    assert cause is not None
    assert "message 0 (ModelRequest, run None" in cause
    assert "a (logs__errors) with no open call" in cause
    assert [type(p).__name__ for p in repaired[0].parts] == ["InstructionDeltaPart"]
    assert repaired[1:] == broken[1:]
    # A good history stays the same object list.
    assert repair_head(repaired) == (repaired, None)


def test_the_repair_leaves_a_break_after_the_head() -> None:
    """A break after the notice has another cause: no repair."""
    broken = [*_live_shape(), ModelRequest(parts=[_orphans().parts[0]])]
    assert repair_head(broken) == (broken, None)


def test_the_clean_head_removes_a_call_with_no_return() -> None:
    """A call in the head with no return goes, and its response with it
    when nothing else is left."""
    call = ModelResponse(parts=[ToolCallPart("read_file", {}, tool_call_id="x")])
    messages: list[ModelMessage] = [call, _notice(), _text("done")]
    assert clean_head(messages, 1) == messages[1:]


async def test_a_turn_repairs_a_stored_head_and_saves_snapshots_again(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """Task item 3: a stored snapshot with the live head. The next turn
    removes the orphan returns, logs it once, saves a complete snapshot,
    and keeps the rest of the history.

    ``StepPersistence`` saves a complete snapshot only of a history that
    keeps the tool pairing, so the live store holds no such snapshot: the
    live break came from the reset in each turn. The test writes the
    snapshot directly to prove the guard."""
    agent = await rig.agent()
    assert (await rig.turn(agent, _chat("first"))).ok
    store = rig.runner.store(agent.id)
    first = run_id(agent.id, 1)
    snapshot = await store.latest_snapshot(run_id=first)
    assert snapshot is not None
    broken = [_orphans(), _notice(first), *snapshot.messages]
    await store.save_snapshot(
        replace(
            snapshot,
            messages=broken,
            step_index=snapshot.step_index + 1,
            idempotency_key=None,
        )
    )
    loaded = await rig.runner.history(agent.id)
    assert loaded.repaired is not None
    assert "returns the tool call a (logs__errors) with no open call" in (
        loaded.repaired
    )
    with caplog.at_level(logging.WARNING):
        outcome = await rig.turn(agent, _chat("MESSAGE_2"))
    assert outcome.ok, outcome.error
    logged = [r for r in caplog.records if "no pair from the head" in r.message]
    assert len(logged) == 1
    assert await _saved(rig, agent, 2)
    history = await rig.runner.history(agent.id)
    assert history.repaired is None
    assert is_provider_valid(history.messages)
    text = str(history.messages)
    assert "MESSAGE_2" in text
    assert "an instruction change" in text
    assert "logs__errors" not in text
