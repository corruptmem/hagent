"""The spill of large tool results and the code mode guidance (TASK-173).

- AC1: a result above the band spills to the store of the turn: one
  folder for each agent and turn in the app data area, outside the tree,
  removed at the end of the turn and pruned after ``RETENTION``.
- AC2: ``read_tool_result`` and ``grep_tool_result`` are visible when a
  band can spill, and they read only the store of their own agent.
- AC3: ``read_file`` truncates and the work log tools pass through.
- AC4: the guidance of ``run_code`` (instructions and tool description),
  and ``run_code`` is eager.
- AC5: the size of the result that reaches the model, before and after.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from hagent_app.code import spill_store
from hagent_app.code.capabilities import (
    CODE_MODE_GUIDANCE,
    CODE_MODE_TOOL_NOTE,
    EAGER_TOOLS,
    SPILL_PREVIEW_CHARS,
    TOOL_RESULT_CHARS,
    CodeModeHints,
    DirectCodeMode,
    HagentOutputLimits,
    _deferred,
    output_limits,
)
from hagent_app.sandbox.launcher import Limits, Runtime, bwrap_argv
from pydantic_ai import Agent, RunContext, Tool
from pydantic_ai.capabilities import ToolSearch
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai_harness.tool_output_limits import (
    GREP_TOOL_NAME,
    READ_TOOL_NAME,
    LocalFileOverflowStore,
    Passthrough,
    Spill,
    Truncate,
)
from test_code_conversation import _write_goal
from test_code_conversation import rig as conversation_rig

__all__ = ["conversation_rig"]

AGENT_A = "a" * 32
AGENT_B = "b" * 32
RID_A = f"code-{AGENT_A}-1"
RID_B = f"code-{AGENT_B}-1"
HISTORY = "ha__get_history"
# Rows of a synthetic history: generic names, no home data.
ROWS = 400


def _history_rows() -> list[dict[str, Any]]:
    return [
        {
            "entity_id": f"sensor.probe_{i % 8}",
            "state": f"{18 + (i % 50) / 10:.1f}",
            "last_changed": f"2026-12-01T{i // 60 % 24:02d}:{i % 60:02d}:00+00:00",
        }
        for i in range(ROWS)
    ]


def _history_text() -> str:
    """The result as the core tools give it: JSON text on one line
    (``ConversationTools._model_tool``)."""
    return json.dumps({"ok": True, "history": _history_rows()})


async def _get_history(ctx: RunContext[None], entity_id: str = "") -> str:
    return _history_text()


def _tools() -> list[Tool[None]]:
    return [Tool(_get_history, name=HISTORY, takes_ctx=True)]


def _text(text: str) -> ModelResponse:
    return ModelResponse(parts=[TextPart(text)])


def _returns(messages: list[ModelMessage]) -> list[ToolReturnPart]:
    return [
        p
        for m in messages
        if isinstance(m, ModelRequest)
        for p in m.parts
        if isinstance(p, ToolReturnPart)
    ]


Reply = Callable[[list[ModelMessage], AgentInfo], ModelResponse]


def _calls(*calls: tuple[str, dict[str, Any]]) -> tuple[Reply, list[AgentInfo]]:
    """A reply that makes each call in turn, then answers ``done``."""
    seen: list[AgentInfo] = []

    def reply(_messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(info)
        if len(seen) <= len(calls):
            name, args = calls[len(seen) - 1]
            return ModelResponse(
                parts=[ToolCallPart(name, args, tool_call_id=f"c{len(seen)}")]
            )
        return _text("done")

    return reply, seen


def _run(
    reply: Reply, capabilities: list[Any], tools: list[Tool[None]] | None = None
) -> list[ModelMessage]:
    agent = Agent(
        FunctionModel(reply),
        tools=_tools() if tools is None else tools,
        capabilities=capabilities,
    )
    return agent.run_sync("go").all_messages()


def _code_mode() -> list[Any]:
    return [DirectCodeMode(sandboxed=_tools()), CodeModeHints()]


# ------------------------------------------------------------ AC1: the store


def test_a_large_result_spills_to_the_store_of_the_turn(tmp_path: Path) -> None:
    store = spill_store.turn_store(tmp_path, AGENT_A, RID_A)
    reply, _seen = _calls((HISTORY, {}))
    messages = _run(reply, output_limits(store=store))
    (result,) = _returns(messages)
    text = str(result.content)
    assert text.startswith("[Tool output too large")
    assert len(text) < SPILL_PREVIEW_CHARS + 600
    folder = spill_store.turn_folder(tmp_path, AGENT_A, RID_A)
    (spilled,) = [p for p in folder.rglob("*") if p.is_file()]
    stored = spilled.read_text()
    # The serializer stores one field or record on each line, so a read
    # or a search pages by line.
    assert stored.count("\n") > ROWS
    assert json.loads(stored) == json.loads(_history_text())


def test_a_small_result_passes_through_and_leaves_no_folder(tmp_path: Path) -> None:
    store = spill_store.turn_store(tmp_path, AGENT_A, RID_A)

    async def small(ctx: RunContext[None]) -> str:
        return json.dumps({"ok": True, "state": "on"})

    reply, _seen = _calls(("small", {}))
    messages = _run(
        reply, output_limits(store=store), [Tool(small, name="small", takes_ctx=True)]
    )
    (result,) = _returns(messages)
    assert result.content == json.dumps({"ok": True, "state": "on"})
    assert not (tmp_path / AGENT_A).exists()


def test_a_result_below_the_band_keeps_its_text_whatever_the_layout(
    tmp_path: Path,
) -> None:
    """The band measures the original text: the indented layout of the
    serializer does not move a result into the band."""
    store = spill_store.turn_store(tmp_path, AGENT_A, RID_A)
    data = {"values": list(range(1200))}
    text = json.dumps(data)
    assert len(text) < TOOL_RESULT_CHARS < len(json.dumps(data, indent=2))

    async def medium(ctx: RunContext[None]) -> str:
        return text

    reply, _seen = _calls(("medium", {}))
    messages = _run(
        reply, output_limits(store=store), [Tool(medium, name="medium", takes_ctx=True)]
    )
    (result,) = _returns(messages)
    assert result.content == text


def test_clear_removes_the_folder_of_the_turn_only(tmp_path: Path) -> None:
    for rid in (RID_A, f"{RID_A}0"):
        folder = spill_store.turn_folder(tmp_path, AGENT_A, rid)
        (folder / "run").mkdir(parents=True)
        (folder / "run" / "c1.0").write_text("x")
    spill_store.clear(tmp_path, AGENT_A, RID_A)
    assert not spill_store.turn_folder(tmp_path, AGENT_A, RID_A).exists()
    assert spill_store.turn_folder(tmp_path, AGENT_A, f"{RID_A}0").exists()
    # A second clear, and a clear of a turn with no spill, do nothing.
    spill_store.clear(tmp_path, AGENT_A, RID_A)
    spill_store.clear(tmp_path, AGENT_B, RID_B)


def test_clear_removes_a_symlink_and_never_follows_it(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    (tmp_path / "root" / AGENT_A).mkdir(parents=True)
    (tmp_path / "root" / AGENT_A / RID_A).symlink_to(outside)
    spill_store.clear(tmp_path / "root", AGENT_A, RID_A)
    assert (outside / "keep").exists()
    assert not (tmp_path / "root" / AGENT_A / RID_A).exists()


def test_prune_removes_old_turn_folders_and_keeps_the_current_turn(
    tmp_path: Path,
) -> None:
    old = time.time() - spill_store.RETENTION.total_seconds() - 60
    for rid in ("code-x-1", "code-x-2", RID_A):
        folder = spill_store.turn_folder(tmp_path, AGENT_A, rid)
        folder.mkdir(parents=True)
        os.utime(folder, (old, old))
    fresh = spill_store.turn_folder(tmp_path, AGENT_A, "code-x-3")
    fresh.mkdir()
    removed = spill_store.prune(tmp_path, AGENT_A, keep=RID_A)
    assert removed == 2
    left = {p.name for p in (tmp_path / AGENT_A).iterdir()}
    assert left == {RID_A, "code-x-3"}
    assert spill_store.prune(tmp_path, AGENT_B) == 0


@pytest.mark.parametrize("bad", ["", ".", "..", "../x", "a/b", "/abs", ".hidden"])
def test_an_unsafe_id_is_refused(tmp_path: Path, bad: str) -> None:
    with pytest.raises(spill_store.SpillPathError):
        spill_store.turn_folder(tmp_path, bad, RID_A)
    with pytest.raises(spill_store.SpillPathError):
        spill_store.turn_folder(tmp_path, AGENT_A, bad)


def test_the_sandbox_binds_no_part_of_the_app_data_area(tmp_path: Path) -> None:
    """The agent shell cannot write the store: a command binds the tree,
    the root file system and the protected files, never the folder of the
    store or a folder above it."""
    data = tmp_path / "data"
    root = data / spill_store.SPILL_FOLDER
    tree = data / "agents" / AGENT_A / "tree"
    (tree / ".hagent").mkdir(parents=True)
    rootfs = tmp_path / "rootfs"
    rootfs.mkdir()
    argv = bwrap_argv(
        Runtime(rootfs=rootfs),
        Limits(),
        ["true"],
        workspace=tree,
        code_fd=3,
        code_name="main.py",
        seccomp_fd=None,
        file_binds=((tree / ".hagent", "/repo/.hagent"),),
    )
    sources = [
        Path(argv[i + 1])
        for i, arg in enumerate(argv)
        if arg in {"--bind", "--ro-bind", "--dev-bind"}
    ]
    assert tree in sources
    for source in sources:
        assert not source.is_relative_to(root), source
        assert not root.is_relative_to(source), source


# ------------------------------------------------------------ AC2: the scope


def test_each_spill_tool_reads_only_its_own_agent(tmp_path: Path) -> None:
    """A spill of agent A. The store of agent B gets the handle of A, a
    path out of its root and the absolute file of A: each read and each
    search answers "no stored tool result"."""
    store_a = spill_store.turn_store(tmp_path, AGENT_A, RID_A)
    reply, _seen = _calls((HISTORY, {}))
    _run(reply, output_limits(store=store_a))
    folder_a = spill_store.turn_folder(tmp_path, AGENT_A, RID_A)
    (spilled,) = [p for p in folder_a.rglob("*") if p.is_file()]
    handle = spilled.relative_to(folder_a).as_posix()
    store_b = spill_store.turn_store(tmp_path, AGENT_B, RID_B)
    tries = [
        handle,
        f"../../{AGENT_A}/{RID_A}/{handle}",
        str(spilled),
    ]
    calls: list[tuple[str, dict[str, Any]]] = []
    for value in tries:
        calls.append((READ_TOOL_NAME, {"handle": value}))
        calls.append((GREP_TOOL_NAME, {"handle": value, "pattern": "probe"}))
    reply_b, _seen_b = _calls(*calls)
    results = _returns(_run(reply_b, output_limits(store=store_b)))
    assert len(results) == len(calls)
    for result in results:
        assert str(result.content).startswith("[No stored tool result"), result
        assert "probe" not in str(result.content)
    # The store of A reads its own handle.
    reply_a, _seen_a = _calls(
        (GREP_TOOL_NAME, {"handle": handle, "pattern": "probe_3"})
    )
    (own,) = _returns(_run(reply_a, output_limits(store=store_a)))
    assert "probe_3" in str(own.content)


def test_the_spill_tools_are_visible_when_a_band_spills(tmp_path: Path) -> None:
    store = spill_store.turn_store(tmp_path, AGENT_A, RID_A)
    reply, seen = _calls()
    _run(reply, [*output_limits(store=store), ToolSearch(tools=_deferred)])
    names = {t.name for t in seen[0].function_tools}
    assert {READ_TOOL_NAME, GREP_TOOL_NAME} <= names
    # Without a store, they stay hidden.
    reply, seen = _calls()
    _run(reply, [*output_limits(), ToolSearch(tools=_deferred)])
    assert not {READ_TOOL_NAME, GREP_TOOL_NAME} & {
        t.name for t in seen[0].function_tools
    }


def test_the_instructions_say_how_to_read_a_spill(tmp_path: Path) -> None:
    store = spill_store.turn_store(tmp_path, AGENT_A, RID_A)
    reply, _seen = _calls()
    agent = Agent(FunctionModel(reply), capabilities=output_limits(store=store))
    run = agent.run_sync("go")
    request = run.all_messages()[0]
    assert isinstance(request, ModelRequest)
    text = request.instructions or ""
    assert "read_tool_result" in text
    assert "grep_tool_result" in text
    assert "search_work_log" in text
    assert f"{TOOL_RESULT_CHARS:,}" in text


# ------------------------------------------------------------ AC3: per_tool


def test_read_file_truncates_and_the_work_log_tools_pass_through(
    tmp_path: Path,
) -> None:
    store = spill_store.turn_store(tmp_path, AGENT_A, RID_A)
    (limits, _guidance) = output_limits(store=store)
    assert isinstance(limits, HagentOutputLimits)
    (band,) = limits.bands
    assert isinstance(band.action, Spill)
    assert isinstance(band.action.then, Truncate)
    (read,) = limits.per_tool["read_file"]
    assert isinstance(read.action, Truncate)
    for name in ("search_work_log", "read_work_log"):
        (rule,) = limits.per_tool[name]
        assert isinstance(rule.action, Passthrough)


def test_a_large_read_file_result_is_truncated_not_spilled(tmp_path: Path) -> None:
    store = spill_store.turn_store(tmp_path, AGENT_A, RID_A)

    async def read_file(ctx: RunContext[None], path: str) -> str:
        return json.dumps(_history_rows())

    reply, _seen = _calls(("read_file", {"path": "data.json"}))
    messages = _run(
        reply,
        output_limits(store=store),
        [Tool(read_file, name="read_file", takes_ctx=True)],
    )
    (result,) = _returns(messages)
    text = str(result.content)
    assert len(text) <= TOOL_RESULT_CHARS
    assert "[truncated" in text
    assert not (tmp_path / AGENT_A).exists()


# ------------------------------------------------------------ AC4: guidance


def test_code_mode_guidance_reaches_the_instructions_and_the_tool() -> None:
    reply, seen = _calls()
    agent = Agent(FunctionModel(reply), capabilities=_code_mode())
    run = agent.run_sync("go")
    request = run.all_messages()[0]
    assert isinstance(request, ModelRequest)
    assert CODE_MODE_GUIDANCE in (request.instructions or "")
    (run_code,) = [t for t in seen[0].function_tools if t.name == "run_code"]
    assert (run_code.description or "").endswith(CODE_MODE_TOOL_NOTE)


def test_the_guidance_is_general_and_names_the_cost() -> None:
    for text in (CODE_MODE_GUIDANCE, CODE_MODE_TOOL_NOTE):
        assert "return only" in text
        assert "again" in text
        assert "costs less" in text
    assert "history" in CODE_MODE_GUIDANCE
    assert "logs" in CODE_MODE_GUIDANCE


def test_run_code_is_eager() -> None:
    assert "run_code" in EAGER_TOOLS


# ------------------------------------------------------------ AC5: measured

# The code of a turn that asks for one aggregate of the history.
COUNT_CODE = (
    "import json\n"
    "rows = json.loads(await ha__get_history(entity_id='sensor.probe_1'))"
    "['history']\n"
    "hot = [r for r in rows if float(r['state']) > 20]\n"
    "{'rows': len(rows), 'above_20': len(hot)}"
)


def _measure(capabilities: list[Any], call: tuple[str, dict[str, Any]]) -> str:
    reply, _seen = _calls(call)
    (result,) = _returns(_run(reply, capabilities))
    return str(result.content)


def test_measured_context_size_before_and_after(tmp_path: Path) -> None:
    """The characters of the tool result that the model gets for one
    history of ``ROWS`` rows. Before: the Truncate band. After: the spill
    preview, and the computed answer of ``run_code``."""
    full = len(_history_text())
    before = _measure(output_limits(), (HISTORY, {}))
    store = spill_store.turn_store(tmp_path, AGENT_A, RID_A)
    spill = _measure(output_limits(store=store), (HISTORY, {}))
    code = _measure(
        [*output_limits(store=store), *_code_mode()],
        ("run_code", {"code": COUNT_CODE}),
    )
    sizes = {
        "full": full,
        "before": len(before),
        "spill": len(spill),
        "code": len(code),
    }
    print(f"TASK-173 sizes: {sizes}")
    assert full > 4 * TOOL_RESULT_CHARS
    assert len(before) == TOOL_RESULT_CHARS
    assert len(spill) < TOOL_RESULT_CHARS / 3
    assert len(code) < 200
    expected = sum(1 for r in _history_rows() if float(r["state"]) > 20)
    assert json.loads(code.replace("'", '"')) == {"rows": ROWS, "above_20": expected}


def test_a_call_in_run_code_gets_the_full_result(tmp_path: Path) -> None:
    """The code of ``run_code`` gets the full result of a nested call, not a
    spill marker or a cut text; only the result of ``run_code`` itself is
    reduced."""
    store = spill_store.turn_store(tmp_path, AGENT_A, RID_A)
    code = "len(await ha__get_history())"
    result = _measure(
        [*output_limits(store=store), *_code_mode()], ("run_code", {"code": code})
    )
    assert result == str(len(_history_text()))
    big = "await ha__get_history()"
    result = _measure(
        [*output_limits(store=store), *_code_mode()], ("run_code", {"code": big})
    )
    assert result.startswith("[Tool output too large")


def test_a_call_in_run_code_gets_the_full_result_without_a_store() -> None:
    code = "len(await ha__get_history())"
    result = _measure([*output_limits(), *_code_mode()], ("run_code", {"code": code}))
    assert result == str(len(_history_text()))


# ------------------------------------------------------------ the turn


async def test_a_turn_reads_its_store_and_clears_it_at_the_end(
    conversation_rig: Any, tmp_path: Path
) -> None:
    """The runner gives the turn the store of its own folder below
    ``spill_root``, and removes the folder when the turn ends."""
    rig = conversation_rig
    root = tmp_path / "spill"
    rig.runner.parts.spill_root = root
    agent = await rig.agent(capabilities=dict.fromkeys(["tool_search"], True))
    _write_goal(rig, agent, status="done")
    seen: list[AgentInfo] = []
    found: list[str] = []

    def reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(info)
        returns = _returns(messages[-1:])
        if returns:
            found.append(str(returns[0].content))
            return _text("done")
        # A spill of this turn, as the harness writes it.
        folders = list(root.glob(f"{agent.id}/*"))
        assert folders == [], folders
        rid = f"code-{agent.id}-{rig.turns}"
        folder = spill_store.turn_folder(root, agent.id, rid) / "run"
        folder.mkdir(parents=True)
        (folder / "c1.0").write_text("line one\nline two\n")
        return ModelResponse(
            parts=[
                ToolCallPart(READ_TOOL_NAME, {"handle": "run/c1.0"}, tool_call_id="r1")
            ]
        )

    rig.script.reply = reply
    outcome = await rig.turn(agent)
    assert outcome.ok, outcome.error
    assert found, "the model made no read"
    assert "line two" in found[0], found[0]
    assert {READ_TOOL_NAME, GREP_TOOL_NAME} <= {t.name for t in seen[0].function_tools}
    assert list((root / agent.id).iterdir()) == []


def test_a_handle_is_relative_to_the_turn_folder(tmp_path: Path) -> None:
    store = spill_store.turn_store(tmp_path, AGENT_A, RID_A)
    assert isinstance(store, LocalFileOverflowStore)
    assert store.base_dir == tmp_path / AGENT_A / RID_A


# ------------------------------------------------------------ review fixes


def test_the_run_code_mark_stays_in_its_own_run(tmp_path: Path) -> None:
    """B1: a task that a tool in ``run_code`` starts copies the context (as
    ``peer.send`` starts the turn of a peer). The run of that task is
    another run, so its large result is still reduced. The two runs use
    different call IDs, so only the run ID can tell them apart."""
    sizes: list[int] = []

    async def child(ctx: RunContext[None]) -> str:
        def inner_reply(
            messages: list[ModelMessage], _info: AgentInfo
        ) -> ModelResponse:
            if _returns(messages):
                return _text("done")
            return ModelResponse(
                parts=[ToolCallPart(HISTORY, {}, tool_call_id="inner1")]
            )

        async def inner() -> None:
            agent = Agent(
                FunctionModel(inner_reply), tools=_tools(), capabilities=output_limits()
            )
            result = await agent.run("go")
            sizes.extend(len(str(p.content)) for p in _returns(result.all_messages()))

        await asyncio.create_task(inner())
        return "ok"

    tools: list[Tool[None]] = [*_tools(), Tool(child, name="child", takes_ctx=True)]
    store = spill_store.turn_store(tmp_path, AGENT_A, RID_A)
    caps = [
        *output_limits(store=store),
        DirectCodeMode(sandboxed=tools),
        CodeModeHints(),
    ]
    reply, _seen = _calls(("run_code", {"code": "await child()"}))
    _run(reply, caps, tools)
    assert sizes == [TOOL_RESULT_CHARS]


def test_indented_json_above_the_band_is_reduced(tmp_path: Path) -> None:
    """S1: the serializer makes the data shorter than the band, but the
    original text reaches it, so the bands act on the original text."""
    rows = [{"a": i, "b": "x"} for i in range(300)]
    pretty = json.dumps(rows, indent=2)
    compact = sum(len(json.dumps(r)) + 1 for r in rows)
    assert compact < TOOL_RESULT_CHARS < len(pretty)

    async def indented(ctx: RunContext[None]) -> str:
        return pretty

    store = spill_store.turn_store(tmp_path, AGENT_A, RID_A)
    reply, _seen = _calls(("indented", {}))
    messages = _run(
        reply,
        output_limits(store=store),
        [Tool(indented, name="indented", takes_ctx=True)],
    )
    (result,) = _returns(messages)
    text = str(result.content)
    assert text.startswith("[Tool output too large"), text[:80]
    assert len(text) < TOOL_RESULT_CHARS


def _stored(tmp_path: Path, text: str) -> LocalFileOverflowStore:
    store = spill_store.turn_store(tmp_path, AGENT_A, RID_A)
    folder = spill_store.turn_folder(tmp_path, AGENT_A, RID_A) / "run"
    folder.mkdir(parents=True)
    (folder / "c1.0").write_text(text)
    return store


def _read(store: LocalFileOverflowStore, name: str, args: dict[str, Any]) -> str:
    reply, _seen = _calls((name, {"handle": "run/c1.0", **args}))
    (result,) = _returns(_run(reply, output_limits(store=store)))
    return str(result.content)


LONG_LINES = "".join(f"line {i:03d} " + "x" * 90 + "\n" for i in range(400))


def test_a_spill_read_stays_below_the_band(tmp_path: Path) -> None:
    """S2: the harness allows a spill read of 50,000 characters. hagent cuts
    each page to whole lines below the band, and the note names the next
    offset of a forward line read."""
    store = _stored(tmp_path, LONG_LINES)
    first = _read(store, READ_TOOL_NAME, {})
    assert len(first) <= TOOL_RESULT_CHARS
    body = first.split("\n")[1:-1]
    shown = len(body)
    assert 0 < shown < 200
    assert body[-1].startswith(f"line {shown - 1:03d} ")
    assert f"Read on with offset={shown}," in first
    nxt = _read(store, READ_TOOL_NAME, {"offset": shown})
    assert nxt.split("\n")[1].startswith(f"line {shown:03d} ")
    raw = _read(store, READ_TOOL_NAME, {"unit": "bytes", "limit": 50_000})
    assert len(raw) <= TOOL_RESULT_CHARS
    grep = _read(store, GREP_TOOL_NAME, {"pattern": "line", "max_matches": 200})
    assert len(grep) <= TOOL_RESULT_CHARS
    assert "narrower pattern" in grep
    back = _read(store, READ_TOOL_NAME, {"from_end": True})
    assert len(back) <= TOOL_RESULT_CHARS
    assert "offset=" not in back.split("\n")[-1]


def test_a_spill_read_of_one_long_line_is_cut(tmp_path: Path) -> None:
    store = _stored(tmp_path, "y" * 30_000 + "\n")
    text = _read(store, READ_TOOL_NAME, {})
    assert len(text) <= TOOL_RESULT_CHARS
    assert 'unit="bytes"' in text.split("\n")[-1]


def test_a_small_spill_read_is_unchanged(tmp_path: Path) -> None:
    store = _stored(tmp_path, "one\ntwo\n")
    text = _read(store, READ_TOOL_NAME, {})
    assert "hagent:" not in text
    assert text.endswith("one\ntwo")


def test_clear_all_removes_the_spill_folders_of_all_agents(tmp_path: Path) -> None:
    for agent in (AGENT_A, AGENT_B):
        (spill_store.turn_folder(tmp_path / "s", agent, RID_A) / "run").mkdir(
            parents=True
        )
    spill_store.clear_all(tmp_path / "s")
    assert not (tmp_path / "s").exists()
    spill_store.clear_all(tmp_path / "s")
