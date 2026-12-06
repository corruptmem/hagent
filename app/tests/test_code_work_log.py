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
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from hagent_app.code import work_log
from hagent_app.code.history import conversation_id
from hagent_app.code.transcript import with_originals
from hagent_app.code.work_log import (
    CUT_MARK,
    MAX_ENTRY_CHARS,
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
    assert originals == {("c1", TOOL): "the full list"}
    parts: list[dict[str, Any]] = [
        {"kind": "tool_call", "tool_call_id": "c1", "tool": TOOL, "status": "ok"},
        {"kind": "tool_call", "tool_call_id": "c2", "tool": TOOL, "status": "failed"},
        {"kind": "text", "text": "done"},
    ]
    parts[0]["result"] = "[tool result cleared]"
    parts[1]["result"] = "boom: the error"
    shown = with_originals(parts, originals)
    assert shown[0]["result"] == "the full list"
    assert shown[1]["result"] == "boom: the error"
    assert shown[2] == {"kind": "text", "text": "done"}


def _call(call: str, result: str | None, tool: str = TOOL) -> dict[str, Any]:
    return {
        "kind": "tool_call",
        "tool_call_id": call,
        "tool": tool,
        "status": "ok",
        "result": result,
    }


def _write(run: Path, *entries: Mapping[str, Any]) -> None:
    run.mkdir(exist_ok=True)
    lines = [json.dumps({**e, "seq": n}) for n, e in enumerate(entries, 1)]
    (run / WORK_LOG_FILE).write_text("\n".join(lines) + "\n")


def test_a_reused_tool_call_id_keeps_the_snapshot_result(tmp_path: Path) -> None:
    """Review S3: some models use one tool call ID again in a later step.
    Two calls of one run share the ID ``x``: the work log cannot tell which
    entry belongs to which call, so both keep their snapshot results. A
    call of another tool with the same ID (a bridged call) has its own
    key."""
    run = tmp_path / "run-1"
    other = {**_record("k3", "the bridged result", "x"), "tool_name": "inner"}
    _write(
        run,
        _record("k1", "first full", "x"),
        _record("k2", "second full", "x"),
        other,
    )
    originals = original_results(run)
    assert originals == {("x", "inner"): "the bridged result"}
    cleared = "[tool result cleared]"
    parts = [_call("x", cleared), _call("x", cleared), _call("x", cleared, "inner")]
    shown = with_originals(parts, originals)
    assert [p["result"] for p in shown] == [cleared, cleared, "the bridged result"]
    # Two parts with one key and one entry: still not clear.
    single = original_results(run) | {("y", TOOL): "only"}
    shown = with_originals([_call("y", cleared), _call("y", cleared)], single)
    assert [p["result"] for p in shown] == [cleared, cleared]


def test_only_a_cleared_or_cut_result_shows_the_original(tmp_path: Path) -> None:
    """Review N1: a full snapshot result keeps its form. The work log holds
    a placeholder for an image and another form of a structured result. A
    cleared, pruned or cut result, or no result, shows the original."""
    run = tmp_path / "run-1"
    _write(
        run,
        _record("k1", "[image/png content not logged]", "img"),
        _record("k2", '{\n  "a": 1\n}', "json"),
        *(_record(f"k{n}", f"full {n}", f"c{n}") for n in range(3, 8)),
    )
    parts = [
        _call("img", "a camera picture"),
        _call("json", '{"a":1}'),
        _call("c3", "[tool result cleared]"),
        _call("c4", "[tool result pruned] the list"),
        _call("c5", "head\n\n[truncated: showing first 10 of 20 chars]"),
        _call("c6", "head\n[clamped: removed 5 of 10 characters]\ntail"),
        _call("c7", None),
    ]
    shown = with_originals(parts, original_results(run))
    assert [p["result"] for p in shown] == [
        "a camera picture",
        '{"a":1}',
        "full 3",
        "full 4",
        "full 5",
        "full 6",
        "full 7",
    ]


async def test_the_store_cuts_a_large_entry(tmp_path: Path) -> None:
    """Review S4: a command can print megabytes. The store keeps
    ``MAX_ENTRY_CHARS`` of the content and of the arguments, with a cut
    mark; ``chars`` keeps the real length. Git keeps the work log, so the
    cut bounds what one call adds to git."""
    store = BrainWorkLogStore(tmp_path, "run-1")
    big = "x" * (MAX_ENTRY_CHARS * 3)
    record = {**_record("k1", big), "args": json.dumps({"text": big})}
    await store.append(LOG, WorkLogRecord(**record))  # type: ignore[typeddict-item]
    [entry] = await store.read(LOG)
    assert entry["chars"] == len(big)
    assert len(entry["content"]) < MAX_ENTRY_CHARS + 100
    assert entry["content"].endswith(CUT_MARK.format(chars=len(big)))
    assert entry["args"] is not None
    assert len(entry["args"]) < MAX_ENTRY_CHARS + 100
    size = (tmp_path / "run-1" / WORK_LOG_FILE).stat().st_size
    assert size < 3 * MAX_ENTRY_CHARS


async def test_a_read_of_one_entry_opens_one_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review S4: ``read_work_log(seq)`` reads only the file whose
    sequence range holds ``seq``. The parsed entries of a file stay in a
    cache until the file changes."""
    for n in range(1, 4):
        await BrainWorkLogStore(tmp_path, f"run-{n}").append(
            LOG, _record(f"k{n}", f"entry {n}", f"c{n}")
        )
    store = BrainWorkLogStore(tmp_path, "run-3")
    opened: list[str] = []
    real = work_log.read_entries

    def spy(path: Path) -> list[Any]:
        opened.append(path.parent.name)
        return real(path)

    monkeypatch.setattr(work_log, "read_entries", spy)
    assert [e["content"] for e in await store.read(LOG, 2, 3)] == ["entry 2"]
    assert opened == ["run-2"]
    opened.clear()
    assert len(await store.read(LOG)) == 3
    assert opened == ["run-1", "run-2", "run-3"]

    path = tmp_path / "run-2" / WORK_LOG_FILE
    assert real(path) is real(path)
    await BrainWorkLogStore(tmp_path, "run-2").append(LOG, _record("k9", "new", "c9"))
    assert [e["content"] for e in real(path)] == ["entry 2", "new"]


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
