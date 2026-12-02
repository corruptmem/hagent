"""Tests of the steps that a compaction removes from a turn (TASK-116).

A turn delegates two tasks (``delegate_task``) or runs a workflow with two
helper calls (``run_workflow``). The provider compaction of the chat model
then replaces the start of the turn. The tests prove:

- AC1, the cause: the snapshot of the turn holds no delegation step and no
  prompt (``start_lost``), but the helper calls ran on the meter purpose
  ``code_sub_agent``.
- AC2: the transcript shows each delegation with its task and its answer,
  and the prompt, from the ``compaction_steps`` event.
- AC3: the purpose ``code_sub_agent`` is right for both paths.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from hagent_app.code import capabilities
from hagent_app.code.capabilities import PURPOSE_SUB_AGENT
from hagent_app.code.compaction_steps import STEPS_FILE
from hagent_app.code.history import history_store
from hagent_app.code.transcript import (
    TranscriptReader,
    build_parts,
    turn_messages,
    turn_row,
    with_steps,
)
from hagent_app.providers.meter import current_purpose
from hagent_app.repos import brain
from helpers.code import PLAIN_CAPABILITIES
from pydantic_ai.messages import (
    CompactionPart,
    ModelMessage,
    ModelResponse,
    ToolCallPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage
from test_code_conversation import _chat, _text, _tool_returns, rig
from test_code_transcript import SECRET, Api, _path, api

__all__ = ["api", "rig"]

DELEGATIONS = ("delegate_task", "run_workflow")
TASKS = ("Find the valve code", "Find the flow code")
# The tool call of the main agent after the delegation.
LATER_TOOL = "knowledge__list"


class _CompactingModel(FunctionModel):
    """A function model whose provider compacts on demand."""


async def _compact(
    _self: Any, _request_context: Any, *, instructions: str | None = None
) -> ModelResponse:
    return ModelResponse(
        parts=[CompactionPart(content="the work so far", provider_name="test")],
        usage=RequestUsage(input_tokens=1000, output_tokens=100),
    )


def _delegated(messages: list[ModelMessage]) -> bool:
    return any(p.tool_name in DELEGATIONS for p in _tool_returns(messages))


def _compacted(messages: list[ModelMessage]) -> bool:
    return any(
        isinstance(p, CompactionPart)
        for m in messages
        if isinstance(m, ModelResponse)
        for p in m.parts
    )


def _looked(messages: list[ModelMessage]) -> bool:
    return any(p.tool_name == LATER_TOOL for p in _tool_returns(messages))


def _tokens(request_context: Any) -> int:
    """The context is above the target once the result of the tool call
    after the delegation is in, until the compaction. The compaction keeps
    the newest exchange, so the delegation must be older, as in the live
    turn."""
    messages = request_context.messages
    return 10**9 if _looked(messages) and not _compacted(messages) else 0


async def _turn(
    api: Api, monkeypatch: pytest.MonkeyPatch, flag: str, call: ToolCallPart | None
) -> tuple[Any, int, list[str | None]]:
    """One turn whose main agent sends ``call`` (or two delegations), and
    whose helper answers each task. Return the agent, the turn ID and the
    meter purpose of each helper request."""
    rig = api.rig
    purposes: list[str | None] = []

    def reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        names = {t.name for t in info.function_tools}
        if not names & set(DELEGATIONS):
            purposes.append(current_purpose.get())
            task = next(
                str(p.content)
                for m in messages
                for p in getattr(m, "parts", [])
                if p.part_kind == "user-prompt"
            )
            return _text(f"The answer to: {task}. {SECRET}")
        if _looked(messages):
            return _text("done")
        if _delegated(messages):
            return ModelResponse(parts=[ToolCallPart(LATER_TOOL, {})])
        if call is not None:
            return ModelResponse(parts=[call])
        return ModelResponse(
            parts=[
                ToolCallPart(
                    "delegate_task",
                    {"agent_name": "helper", "task": task},
                    tool_call_id=f"d{n}",
                )
                for n, task in enumerate(TASKS)
            ]
        )

    script = rig.script
    script.reply = reply

    def model_for(ref: Any, agent_id: str, /, *, cache_lifetime: Any = None) -> Any:
        script.refs.append((ref.model, agent_id))
        return _CompactingModel(
            script._answer,
            stream_function=script._stream,
            profile={"supports_compaction_on_demand": True},
        )

    monkeypatch.setattr(_CompactingModel, "compact_messages", _compact)
    monkeypatch.setattr(capabilities, "_context_tokens", _tokens)
    rig.runner.parts.model_for = model_for
    flags = dict(PLAIN_CAPABILITIES, native_compaction=True, **{flag: True})
    agent = await rig.agent(capabilities=flags)
    turn_id = await api.turn(agent, _chat("Check the heating code"))
    turn = await api.get(_path(agent, f"/turns/{turn_id}"))
    assert turn["status"] == "ok", turn["error"]
    return agent, turn_id, purposes


@dataclass
class _Snapshot:
    """The parts of the snapshot of a turn alone, and its steps file."""

    parts: list[dict[str, Any]]
    start_lost: bool
    steps: Path


async def _snapshot_only(api: Api, agent: Any, turn_id: int) -> _Snapshot:
    rig = api.rig
    root = brain.history_root(rig.tree(agent))
    record = (await TranscriptReader(rig.h.db, root, agent.id).runs())[turn_id]
    snapshot = await history_store(root).latest_snapshot(
        run_id=record.run_id, include_interrupted=True
    )
    assert snapshot is not None
    messages, lost = turn_messages(snapshot.messages, record.started_at)
    return _Snapshot(build_parts(messages), lost, root / record.run_id / STEPS_FILE)


async def test_delegations_before_a_compaction_show_their_task_and_answer(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, turn_id, purposes = await _turn(api, monkeypatch, "sub_agents", None)
    # The two helper runs are on the purpose of a sub-agent.
    assert purposes == [PURPOSE_SUB_AGENT, PURPOSE_SUB_AGENT]

    # AC1, the cause: the compaction removed the start of the turn from
    # the snapshot, with both delegations.
    read = await _snapshot_only(api, agent, turn_id)
    assert read.start_lost is True
    assert read.parts[0]["kind"] == "compaction"
    assert not [p for p in read.parts if p.get("tool") == "delegate_task"]
    # The steps file of the run holds them, once for the one compaction.
    assert len(read.steps.read_bytes().splitlines()) == 1

    # AC2: the transcript shows the prompt and each delegation with its
    # task and its answer, before the compaction marker.
    turn = await api.get(_path(agent, f"/turns/{turn_id}"))
    assert turn["start_lost"] is False
    parts = turn["parts"]
    assert [p["index"] for p in parts] == list(range(len(parts)))
    assert parts[0]["kind"] == "prompt"
    assert "Check the heating code" in parts[0]["text"]
    calls = [p for p in parts if p.get("tool") == "delegate_task"]
    assert len(calls) == len(TASKS)
    for task, part in zip(TASKS, calls, strict=True):
        assert part["category"] == "sub_agent"
        assert part["status"] == "ok"
        assert task in part["arguments"]
        assert f"The answer to: {task}" in part["result"]
        assert SECRET not in part["result"]
    marker = next(p["index"] for p in parts if p["kind"] == "compaction")
    assert all(c["index"] < marker for c in calls)
    assert parts[-1]["kind"] == "text"
    assert parts[-1]["text"] == "done"
    assert parts[-1]["final"] is True
    assert not any(p.get("final") for p in parts[:-1])
    # The part route gives a step in full.
    full = await api.get(_path(agent, f"/turns/{turn_id}/parts/{calls[0]['index']}"))
    assert full["part"]["tool"] == "delegate_task"


async def test_a_workflow_before_a_compaction_shows_its_code_and_answer(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    code = (
        "import asyncio\n"
        f"r = await asyncio.gather(helper(task={TASKS[0]!r}), "
        f"helper(task={TASKS[1]!r}))\n"
        "r"
    )
    call = ToolCallPart("run_workflow", {"code": code}, tool_call_id="w1")
    agent, turn_id, purposes = await _turn(api, monkeypatch, "dynamic_workflow", call)
    assert purposes == [PURPOSE_SUB_AGENT, PURPOSE_SUB_AGENT]
    read = await _snapshot_only(api, agent, turn_id)
    assert read.start_lost is True
    assert not [p for p in read.parts if p.get("tool") == "run_workflow"]

    turn = await api.get(_path(agent, f"/turns/{turn_id}"))
    calls = [p for p in turn["parts"] if p.get("tool") == "run_workflow"]
    assert len(calls) == 1
    assert calls[0]["category"] == "workflow"
    for task in TASKS:
        assert task in calls[0]["arguments"]
        assert f"The answer to: {task}" in calls[0]["result"]


async def test_a_turn_with_no_compaction_stores_no_steps(api: Api) -> None:
    agent = await api.rig.agent()
    turn_id = await api.turn(agent)
    read = await _snapshot_only(api, agent, turn_id)
    assert not read.steps.exists()
    turn = await api.get(_path(agent, f"/turns/{turn_id}"))
    assert [p["kind"] for p in turn["parts"]] == ["prompt", "text"]


async def test_a_bad_or_linked_steps_file_is_never_read(
    api: Api, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    agent, turn_id, _purposes = await _turn(api, monkeypatch, "sub_agents", None)
    steps = (await _snapshot_only(api, agent, turn_id)).steps
    good = steps.read_bytes()
    rig = api.rig
    row = await rig.h.db.run(lambda c: turn_row(c, agent.id, turn_id))
    assert row is not None

    async def tools() -> list[str | None]:
        # A reader with no cache: the API caches an ended turn by the mark
        # of its snapshot, and the steps file is written before it.
        root = brain.history_root(rig.tree(agent))
        turn = await TranscriptReader(rig.h.db, root, agent.id).turn(dict(row))
        return [p.get("tool") for p in turn["parts"]]

    # A line that does not parse is left out; the good line still shows.
    steps.write_bytes(b"not json\n" + good)
    assert (await tools()).count("delegate_task") == len(TASKS)
    # A symbolic link in its place is never read.
    other = tmp_path / "other.jsonl"
    other.write_bytes(good)
    steps.unlink()
    steps.symlink_to(other)
    assert "delegate_task" not in await tools()


def test_the_steps_come_first_and_each_call_and_the_prompt_show_once() -> None:
    def call(ident: str) -> dict[str, Any]:
        return {"kind": "tool_call", "tool_call_id": ident, "index": 9}

    prompt = {"kind": "prompt", "text": "p", "index": 9}
    steps = [prompt, call("a"), call("b"), call("a")]
    snapshot = [{"kind": "compaction", "index": 0}, call("b"), call("c")]
    merged = with_steps(steps, snapshot)
    assert [p.get("tool_call_id", p["kind"]) for p in merged] == [
        "prompt",
        "a",
        "compaction",
        "b",
        "c",
    ]
    assert [p["index"] for p in merged] == list(range(5))
    # A snapshot that kept the prompt: the steps add no second one.
    kept = with_steps(steps, [prompt, call("c")])
    assert [p["kind"] for p in kept].count("prompt") == 1
