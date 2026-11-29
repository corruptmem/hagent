"""The memory notebook of a code turn (TASK-66.19).

The harness ``Memory`` capability keeps its files in ``knowledge/memory/``
of the tree (``code/memory_store.py``). Each change goes through the tool
executor: the scope check, the protected paths, the audit log and the tool
call count. A path outside the memory folder never reaches the tree.
"""

from __future__ import annotations

from typing import Any

import pytest
from hagent_app.code.capabilities import BACKGROUND_TOOLS, DEFERRED_PREFIXES
from hagent_app.code.conversation import model_tool_name
from hagent_app.code.memory_store import MEMORY_FOLDER, TreeMemoryStore
from hagent_app.code.repo_tools import Gate
from hagent_app.code.repo_workspace import RepoFiles
from hagent_app.tools.base import ToolContext
from hagent_app.tools.conversation_tools import TURN_TOOLS
from hagent_app.tools.tree_tools import TREE_TOOLS
from helpers.code import PLAIN_CAPABILITIES
from pydantic_ai_harness.memory import MemoryConflictError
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
    before = (rig.tree(agent) / "core.toml").read_bytes()
    for path in ("../../core.toml", "/etc/passwd", "../x.md"):
        with pytest.raises(ValueError, match="memory path"):
            await store.write(path, "x", expected_version=None)
    assert (rig.tree(agent) / "core.toml").read_bytes() == before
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


async def test_a_turn_with_the_file_tools_and_every_capability_runs(
    files_rig: Rig,
) -> None:
    """The production shape: the file tools and the shell, with each
    capability on (the default definition)."""
    rig = files_rig
    agent = await rig.agent(capabilities={})
    assert all(agent.definition.capabilities.model_dump().values())
    await rig.turn(
        agent,
        ("write_file", {"path": "src/note.py", "content": "VALUE = 1\n"}),
        ("read_file", {"path": "src/note.py"}),
    )
    assert (rig.tree(agent) / "src" / "note.py").read_text() == "VALUE = 1\n"
    _messages, info = rig.script.requests[0]
    names = {t.name for t in info.function_tools}
    assert {"write_memory", "smart_search", "run_command", "run_code"} <= names


async def test_the_background_and_deferred_names_are_real_tools(
    files_rig: Rig,
) -> None:
    """Each name in ``BACKGROUND_TOOLS`` and each prefix in
    ``DEFERRED_PREFIXES`` names a tool of a code turn, so a rename does not
    turn the capability off without notice."""
    rig = files_rig
    agent = await rig.agent(capabilities={})
    await rig.turn(agent)
    _messages, info = rig.script.requests[0]
    offered = {t.name for t in info.function_tools}
    turn_tools = {model_tool_name(t.name) for t in TURN_TOOLS}
    for name in BACKGROUND_TOOLS:
        assert name in offered | turn_tools, name
    for prefix in DEFERRED_PREFIXES:
        assert any(n.startswith(prefix) for n in turn_tools), prefix
        # The tool search hides them until the model searches.
        assert not any(n.startswith(prefix) for n in offered), prefix
