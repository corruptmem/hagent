"""The work log of a code agent and the original tool results (TASK-167).

- The store (``code/work_log.py``) writes the entries of each turn to the
  run folder, continues the sequence numbers across turns, skips a line
  that a crash cut short, and never leaves the history folder of its agent.
- A turn records each tool call with its full result when the tool
  returns. The tools ``search_work_log`` and ``read_work_log`` read the
  log of the agent and never reach HA.
- AC6: the chat transcript shows the original result of a tool call whose
  result the history holds only cleared or pruned.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from hagent_app.code.history import conversation_id
from hagent_app.code.transcript import with_originals
from hagent_app.code.work_log import (
    WORK_LOG_FILE,
    BrainWorkLogStore,
    original_results,
    read_entries,
)
from hagent_app.repos import brain
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo
from pydantic_ai_harness.work_log import WorkLogRecord
from test_code_compaction_steps import _snapshot_only
from test_code_conversation import _chat, _text, _tool_returns, rig
from test_code_transcript import Api, _big_tool, _path, api

__all__ = ["api", "rig"]

LOG = "code:agent-1"
TOOL = "read_big"
PRUNE_NOTE = "the list of the stores"


def _record(key: str, content: str, call: str = "c1") -> WorkLogRecord:
    return WorkLogRecord(
        key=key,
        run_id="r",
        step=1,
        context=0,
        kind="tool",
        tool_name=TOOL,
        tool_call_id=call,
        parent_tool_call_id=None,
        args="{}",
        outcome="success",
        content=content,
        chars=len(content),
        timestamp=datetime.now(UTC).isoformat(),
    )


# ------------------------------------------------------------ the store


async def test_the_store_writes_each_turn_to_its_run_folder(tmp_path: Path) -> None:
    first = BrainWorkLogStore(tmp_path, "run-1")
    assert await first.append(LOG, _record("k1", "one")) == 1
    assert await first.append(LOG, _record("k2", "two", "c2")) == 2
    # The same key again (a replayed hook) writes nothing.
    assert await first.append(LOG, _record("k1", "one")) == 1
    assert len(read_entries(tmp_path / "run-1" / WORK_LOG_FILE)) == 2

    # The next turn continues the numbers and reads the log of both runs.
    second = BrainWorkLogStore(tmp_path, "run-2")
    assert await second.append(LOG, _record("k3", "three", "c3")) == 3
    entries = await second.read(LOG)
    assert [e["seq"] for e in entries] == [1, 2, 3]
    assert [e["content"] for e in await second.read(LOG, 2, 3)] == ["two"]
    assert second.locate(LOG) is None


async def test_the_store_skips_a_line_that_a_crash_cut_short(tmp_path: Path) -> None:
    store = BrainWorkLogStore(tmp_path, "run-1")
    await store.append(LOG, _record("k1", "one"))
    path = tmp_path / "run-1" / WORK_LOG_FILE
    with path.open("ab") as file:
        file.write(b'{"key": "half')
    store = BrainWorkLogStore(tmp_path, "run-1")
    assert await store.append(LOG, _record("k2", "two", "c2")) == 2
    assert [e["content"] for e in read_entries(path)] == ["one", "two"]


async def test_the_store_never_leaves_its_history_folder(tmp_path: Path) -> None:
    """The log ID does not choose the folder: a log ID of another agent
    reads the same log of this agent. A run folder that is a symbolic link
    is refused, and a linked work log file is never read."""
    mine = tmp_path / "mine"
    other = tmp_path / "other"
    mine.mkdir()
    other.mkdir()
    await BrainWorkLogStore(other, "run-1").append(LOG, _record("k1", "secret"))
    store = BrainWorkLogStore(mine, "run-1")
    await store.append(LOG, _record("k2", "mine"))
    found = await store.read(conversation_id("other-agent"))
    assert [e["content"] for e in found] == ["mine"]

    linked = BrainWorkLogStore(mine, "run-2")
    (mine / "run-2").symlink_to(other / "run-1")
    with pytest.raises(OSError, match="not a run folder"):
        await linked.append(LOG, _record("k3", "x"))
    (mine / "run-3").mkdir()
    (mine / "run-3" / WORK_LOG_FILE).symlink_to(other / "run-1" / WORK_LOG_FILE)
    assert [e["content"] for e in await store.read(LOG)] == ["mine"]


def test_the_transcript_shows_the_original_of_a_cleared_result(tmp_path: Path) -> None:
    """A compaction can clear a result in the saved history. The chat shows
    the result that the work log recorded when the tool returned."""
    run = tmp_path / "run-1"
    run.mkdir()
    entry = {**_record("k1", "the full list"), "seq": 1}
    failed = {**_record("k2", "boom", "c2"), "seq": 2, "outcome": "failed"}
    (run / WORK_LOG_FILE).write_text(
        json.dumps(entry) + "\n" + json.dumps(failed) + "\n"
    )
    originals = original_results(run)
    assert originals == {"c1": "the full list"}
    parts: list[dict[str, Any]] = [
        {"kind": "tool_call", "tool_call_id": "c1", "status": "ok"},
        {"kind": "tool_call", "tool_call_id": "c2", "status": "failed"},
        {"kind": "text", "text": "done"},
    ]
    parts[0]["result"] = "[tool result cleared]"
    parts[1]["result"] = "boom: the error"
    shown = with_originals(parts, originals)
    assert shown[0]["result"] == "the full list"
    assert shown[1]["result"] == "boom: the error"
    assert shown[2] == {"kind": "text", "text": "done"}


# ------------------------------------------------------------ a turn


def _call_prune_done(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
    """A tool call, a prune of its result, then the answer."""
    returns = {p.tool_name for p in _tool_returns(messages)}
    if "prune_tool_result" in returns:
        return _text("done")
    if TOOL in returns:
        prune = {"tool_call_id": "c1", "summary": PRUNE_NOTE}
        return ModelResponse(
            parts=[ToolCallPart("prune_tool_result", prune, tool_call_id="p1")]
        )
    read = ToolCallPart(TOOL, {"path": "src/a.py"}, tool_call_id="c1")
    return ModelResponse(parts=[read])


async def test_a_pruned_result_shows_its_original_in_the_chat(api: Api) -> None:
    """AC6: the model prunes a tool result, so the snapshot holds only the
    pruned text. The work log of the run holds the full result, and the
    chat shows it."""
    rig = api.rig
    rig.runner.parts.extras.append(_big_tool)
    rig.script.reply = _call_prune_done
    agent = await rig.agent()
    turn_id = await api.turn(agent, _chat("List the stores"))
    read = await _snapshot_only(api, agent, turn_id)
    [saved] = [p for p in read.parts if p.get("tool_call_id") == "c1"]
    assert saved["result"].startswith("[tool result pruned]")

    run_dir = read.steps.parent
    [entry] = [
        e for e in read_entries(run_dir / WORK_LOG_FILE) if e["tool_call_id"] == "c1"
    ]
    assert entry["content"] and not entry["content"].startswith("[tool result")

    turn = await api.get(_path(agent, f"/turns/{turn_id}"))
    [shown] = [p for p in turn["parts"] if p.get("tool_call_id") == "c1"]
    assert shown["status"] == "ok"
    assert shown["result"] == entry["content"][: len(shown["result"])]
    assert PRUNE_NOTE not in shown["result"]


async def test_the_work_log_tools_read_the_log_and_never_reach_ha(api: Api) -> None:
    """A second turn searches the log and reads the entry of the first
    turn. HA gets no command from the two tools."""
    rig = api.rig
    rig.runner.parts.extras.append(_big_tool)
    rig.script.reply = _call_prune_done
    agent = await rig.agent()
    await api.turn(agent, _chat("List the stores"))
    commands = len(rig.h.ha.commands)

    def reply(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        returns = {p.tool_name for p in _tool_returns(messages)}
        if "read_work_log" in returns:
            return _text("done")
        if "search_work_log" in returns:
            read = ToolCallPart("read_work_log", {"seq": 1}, tool_call_id="w2")
            return ModelResponse(parts=[read])
        search = ToolCallPart("search_work_log", {}, tool_call_id="w1")
        return ModelResponse(parts=[search])

    rig.script.reply = reply
    await api.turn(agent, _chat("What did you list?"))
    returns = {p.tool_name: p for p in _tool_returns(rig.script.requests[-1][0])}
    assert TOOL in str(returns["search_work_log"].content)
    assert TOOL in str(returns["read_work_log"].content)
    assert len(rig.h.ha.commands) == commands
    # Each turn writes its log to its run folder in the brain. The log
    # holds no call of the work log tools.
    root = brain.history_root(rig.tree(agent))
    logs = sorted(root.glob(f"*/{WORK_LOG_FILE}"))
    assert len(logs) == 2
    names = {e["tool_name"] for path in logs for e in read_entries(path)}
    assert "search_work_log" not in names and "read_work_log" not in names
