"""The memory notebook of a code turn (TASK-66.19).

The harness ``Memory`` capability keeps its files in ``knowledge/memory/``
of the tree (``code/memory_store.py``). Each change goes through the tool
executor: the scope check, the protected paths, the audit log and the tool
call count. A path outside the memory folder never reaches the tree.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from hagent_app.code.capabilities import BACKGROUND_TOOLS
from hagent_app.code.conversation import model_tool_name
from hagent_app.code.fixed import capabilities_of
from hagent_app.code.goal import GoalFile, operator_sha
from hagent_app.code.memory_store import MEMORY_FOLDER, TreeMemoryStore
from hagent_app.code.repo_tools import Gate
from hagent_app.code.repo_workspace import RepoFiles
from hagent_app.repos import brain
from hagent_app.tools.base import ToolContext
from hagent_app.tools.conversation_tools import TURN_TOOLS
from hagent_app.tools.tree_tools import TREE_TOOLS
from helpers.code import PLAIN_CAPABILITIES
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo
from pydantic_ai_harness.memory import MemoryConflictError
from test_code_conversation import _chat, _text, _tool_returns, _write_goal
from test_code_files import Rig, _entries
from test_code_files import rig as files_rig

__all__ = ["files_rig"]

MEMORY_ON = {**PLAIN_CAPABILITIES, "memory": True}


async def test_a_memory_write_lands_in_knowledge_and_has_an_audit_row(
    files_rig: Rig,
) -> None:
    rig = files_rig
    agent = await rig.agent(capabilities=MEMORY_ON)
    await rig.turn(agent, ("write_memory", {"content": "The boiler is slow."}))
    path = rig.tree(agent) / MEMORY_FOLDER / "main" / "MEMORY.md"
    assert "The boiler is slow." in path.read_text()
    rows = await _entries(rig, agent, "tree.write_file")
    assert rows
    assert MEMORY_FOLDER in str(rows[-1].request)


async def test_the_memory_of_a_turn_is_in_the_next_prompt(files_rig: Rig) -> None:
    rig = files_rig
    agent = await rig.agent(capabilities=MEMORY_ON)
    rig.write(agent, f"{MEMORY_FOLDER}/main/MEMORY.md", "MEMO: check the valve.\n")
    await rig.turn(agent)
    messages, _info = rig.script.requests[-1]
    assert "MEMO: check the valve." in str(messages)


def _store(rig: Rig, agent: Any, agent_id: str | None = None) -> TreeMemoryStore:
    tree = rig.tree(agent)
    executor = rig.h.executor.with_tools(TREE_TOOLS)

    async def execute(name: str, arguments: Any) -> Any:
        ctx = ToolContext(agent, invocation_id="code-test", source="code_turn")
        return await executor.execute(ctx, name, arguments)

    gate = Gate(execute, tree, agent_id or agent.id)
    return TreeMemoryStore(gate, RepoFiles(tree, agent.id))


async def test_a_path_out_of_the_memory_folder_never_reaches_the_tree(
    files_rig: Rig,
) -> None:
    rig = files_rig
    agent = await rig.agent(capabilities=MEMORY_ON)
    store = _store(rig, agent)
    before = (rig.tree(agent) / "agent.toml").read_bytes()
    for path in ("../../agent.toml", "/etc/passwd", "../x.md"):
        with pytest.raises(ValueError, match="memory path"):
            await store.write(path, "x", expected_version=None)
    assert (rig.tree(agent) / "agent.toml").read_bytes() == before
    assert await _entries(rig, agent, "tree.write_file") == []


async def test_the_memory_of_another_tree_is_out_of_scope(files_rig: Rig) -> None:
    rig = files_rig
    agent = await rig.agent(capabilities=MEMORY_ON)
    store = _store(rig, agent, agent_id="another-agent")
    with pytest.raises(RuntimeError, match="out_of_scope"):
        await store.write("main/MEMORY.md", "x", expected_version=None)
    assert not (rig.tree(agent) / MEMORY_FOLDER).exists()


async def test_a_stale_version_does_not_overwrite(files_rig: Rig) -> None:
    rig = files_rig
    agent = await rig.agent(capabilities=MEMORY_ON)
    store = _store(rig, agent)
    first = await store.write("main/notes.md", "one", expected_version=None)
    with pytest.raises(MemoryConflictError):
        await store.write("main/notes.md", "two", expected_version=None)
    await store.write("main/notes.md", "two", expected_version=first.version)
    found = await store.read("main/notes.md", max_chars=100)
    assert found is not None
    assert found.content == "two"
    assert await store.list_paths("main/", limit=10) == ["main/notes.md"]


def _done_goal(tree: Path, operator: str | None) -> None:
    goal = GoalFile(text="Warm", operator_sha=operator_sha(operator), status="done")
    (tree / ".hagent").mkdir(exist_ok=True)
    brain.write_goal(tree, goal.model_dump(mode="json"))


async def test_a_turn_with_the_file_tools_and_every_capability_runs(
    files_rig: Rig,
) -> None:
    """The production shape: the file tools and the shell, with each
    capability on (the default definition)."""
    rig = files_rig
    # Each capability on: refine_output is off by default (TASK-114).
    agent = await rig.agent(capabilities={"refine_output": True})
    assert all(capabilities_of(agent.id).model_dump().values())
    # A goal that the verifier accepted: the goal tests cover the rest.
    _done_goal(rig.tree(agent), agent.definition.operator_instructions)
    await rig.turn(
        agent,
        ("write_file", {"path": "src/note.py", "content": "VALUE = 1\n"}),
        ("read_file", {"path": "src/note.py"}),
    )
    assert (rig.tree(agent) / "src" / "note.py").read_text() == "VALUE = 1\n"
    _messages, info = rig.script.requests[0]
    names = {t.name for t in info.function_tools}
    assert {"read_file", "smart_search", "run_command", "run_code"} <= names
    # The tool search defers the memory tools (TASK-124).
    assert "write_memory" not in names


async def test_the_background_names_are_real_tools(
    files_rig: Rig,
) -> None:
    """Each name in ``BACKGROUND_TOOLS`` names a tool of a code turn, so a
    rename does not turn the capability off without notice. The test of
    ``EAGER_TOOLS`` is in ``test_code_capabilities``."""
    rig = files_rig
    agent = await rig.agent(capabilities={})
    _write_goal(rig, agent, status="done")
    await rig.turn(agent)
    _messages, info = rig.script.requests[0]
    offered = {t.name for t in info.function_tools}
    turn_tools = {model_tool_name(t.name) for t in TURN_TOOLS}
    for name in BACKGROUND_TOOLS:
        assert name in offered | turn_tools, name


# One step of a long turn with each capability on: the plan, the memory,
# the search tools, the file tools and code mode.
STEP: tuple[tuple[str, dict[str, Any]], ...] = (
    ("read_plan", {}),
    ("search_memory", {"query": "boiler"}),
    ("write_memory", {"content": "The boiler is slow."}),
    ("search_files", {"pattern": "VALUE"}),
    ("search_conversation_history", {"query": "boiler"}),
    ("write_file", {"path": "src/note.py", "content": "VALUE = 1\n"}),
    ("read_file", {"path": "src/note.py"}),
    ("run_code", {"code": "1 + 1"}),
)
# The searches of the long turn: the tool search defers the memory tools,
# the helper and the advisor (TASK-124), so the turn finds them first.
SEARCHES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("search_tools", {"queries": ["search_memory write_memory"]}),
    ("search_tools", {"queries": ["delegate_task advisor"]}),
)
# The step store of a turn costs more for each step (each step reads the
# earlier ones), so a longer turn here costs seconds: 40 steps took 44 s.
STEPS = 6
# The tool calls of each helper run (forward_usage: they count too).
HELPER_CALLS = 3


# The advisor and helper uses of the long turn (TASK-117: the caps are far higher).
ADVISOR_USES = 3
HELPER_USES = 5


def _long_turn() -> tuple[Any, list[str]]:
    """A reply for a turn of ``STEPS`` steps, the advisor and the helper up
    to their caps, and a helper that makes ``HELPER_CALLS`` tool calls."""
    # Fixed counts: the caps are runaway detectors only (TASK-117), far above
    # a real turn. Each call asks something new, as a real model does.
    extra = [
        ("advisor", {"prompt": f"Is step {n} of the plan sound?"}) for n in range(3)
    ]
    extra += [
        (
            "delegate_task",
            {"agent_name": "helper", "task": f"Check part {n} of the tree."},
        )
        for n in range(HELPER_USES)
    ]
    calls = [*SEARCHES, *(step for _ in range(STEPS) for step in STEP), *extra]
    made: list[str] = []

    def reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        names = {t.name for t in info.function_tools}
        if info.output_tools:
            # The trajectory judge: the run is on track.
            good = next(t for t in info.output_tools if "AllGood" in t.name)
            return ModelResponse(parts=[ToolCallPart(good.name, {})])
        # Only the turn has run_code: the helper and the advisor have none.
        if "run_code" not in names and "git__status" in names:
            # The helper agent: a few tool calls, then a report.
            if len(_tool_returns(messages)) >= HELPER_CALLS:
                return _text("a short report")
            return ModelResponse(parts=[ToolCallPart("git__status", {})])
        if "run_code" not in names:
            return _text("advice")
        if len(made) >= len(calls):
            return _text("done")
        name, args = calls[len(made)]
        made.append(name)
        return ModelResponse(parts=[ToolCallPart(name, args)])

    return reply, made


def _names(info: AgentInfo) -> set[str]:
    return {t.name for t in info.function_tools}


async def test_a_long_turn_fits_in_the_default_tool_call_limit(
    files_rig: Rig,
) -> None:
    """S1 of the review: the production shape (the file tools, each
    capability on, no tool call limit). A turn makes 48 calls of the plan,
    the memory, the search and the file tools and code mode, the advisor 3
    times and the helper 5 times with 3 tool calls each (63 calls in all,
    3 times the old limit of 20), and ends ok."""
    rig = files_rig
    agent = await rig.agent(capabilities={})
    _write_goal(rig, agent, status="done")
    rig.script.reply, made = _long_turn()
    outcome = await rig.runner(agent, _chat("work"), 1)
    assert outcome.ok, outcome.error
    assert len(made) == (len(SEARCHES) + STEPS * len(STEP) + ADVISOR_USES + HELPER_USES)
    helper_calls = [
        p
        for messages, info in rig.script.requests
        if "run_code" not in {t.name for t in info.function_tools}
        for p in _tool_returns(messages[-1:])
        if p.tool_name == "git__status"
    ]
    assert len(helper_calls) == HELPER_USES * HELPER_CALLS
    # The searched tools ran: a call of a tool that the search did not
    # reveal would be a retry, not a tool return.
    main = [m for m, info in rig.script.requests if "run_code" in _names(info)]
    returned = {p.tool_name for p in _tool_returns(main[-1])}
    assert {"search_memory", "write_memory", "advisor", "delegate_task"} <= returned
