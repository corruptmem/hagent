"""Tests of the file and shell tools of code turns (TASK-66.8.3).

The tests prove the acceptance criteria:

- AC1: with ``code_agents`` off, no behaviour changes: no pipeline agent and
  no other executor knows the new tools, and no turn runs a file tool or a
  command.
- AC2: a write to a protected file through the file tools fails, at each of
  the three layers (the harness patterns, the executor, the backend).
- AC3: a command runs in a new sandbox process in test mode on a copy of the
  tree, and never touches the live worker.
- AC4: a command runs as an outer UID of its own, not the UID of the worker.
- AC5: each file tool and ``run_command`` call passes the scope check, the
  budget and the audit log of the tool executor, and shadow mode holds.

They also cover the safety rules of ``AGENTS.md``: an out-of-scope path
(a traversal, an absolute path into the tree of another agent, a symlink to
it) never reaches the other tree.
"""

from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import os
import shutil
import stat
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from hagent_app.agents.models import Agent
from hagent_app.code.capabilities import FILE_READING_GUIDANCE, TOOL_RETRIES
from hagent_app.code.cli_channel import CliCalls
from hagent_app.code.conversation import (
    ConversationParts,
    ConversationRunner,
    ConversationTools,
    FileToolParts,
    run_id,
)
from hagent_app.code.history import history_store
from hagent_app.code.repo_tools import (
    DEFAULT_READ_LINES,
    MAX_OUTPUT_CHARS,
    MAX_READ_CHARS,
    READ_FILE_DESCRIPTION,
    READ_LIMIT_DESCRIPTION,
    READ_ONLY_PATTERNS,
    SEARCH_FILES_DESCRIPTION,
    Gate,
    read_header,
)
from hagent_app.code.repo_workspace import (
    RepoCommands,
    RepoFiles,
    RepoWorkspace,
    tree_usage,
)
from hagent_app.code.test_runs import (
    TestRunError,
    TestRunner,
    TestRunParts,
    copy_tree_for_test,
    uid_key_of_test_runs,
)
from hagent_app.code.tree_workspace import MAX_READ_BYTES, PROVIDER, ROOT
from hagent_app.code.worker import worker_tasks
from hagent_app.repos.render import ENV_PATHS
from hagent_app.repos.service import RepoService
from hagent_app.sandbox import service as sandbox_service
from hagent_app.sandbox.launcher import RunResult, Runtime
from hagent_app.sandbox.service import (
    EffectiveLimits,
    Sandbox,
    SandboxUids,
    effective_limits,
)
from hagent_app.skills_library import APP_SKILLS
from hagent_app.tools.executor import ALL_TOOLS, CODE_TOOL_NAMES
from hagent_app.tools.tree_tools import CURRENT, TREE_TOOLS, HarnessCall
from helpers.code import INTERPRETER, PLAIN_CAPABILITIES, make_rig
from helpers.sandbox import open_to_others
from helpers.tools import Harness, harness
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    ToolCallPart,
    UserPromptPart,
    WorkspaceRef,
)
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.workspaces import CommandResult
from test_code_conversation import (
    OPERATOR,
    FakeRuntime,
    Script,
    _chat,
    _text,
    _tool_returns,
)
from test_code_shadow import NO_EFFECTS, _effects, _rows

LIMITS = EffectiveLimits(
    cpu_seconds=30,
    wall_seconds=60,
    memory_mb=1024,
    processes=8,
    run_memory_mb=1024,
    output_kb=32,
    runs_per_turn=3,
)


# ------------------------------------------------------------ the rig


@dataclass
class FakeTests:
    """A test runner that records each command and runs nothing."""

    limit: int = 3
    commands: list[tuple[str, str | None]] = field(default_factory=list)
    # The socket handler of each command (TASK-84).
    channels: list[Any] = field(default_factory=list)
    parts: Any = field(
        default_factory=lambda: SimpleNamespace(limits_for=lambda _d: LIMITS)
    )

    def runs_left(self, agent: Agent, invocation_id: str | None) -> int:
        return self.limit - len(self.commands)

    async def command(  # noqa: PLR0913 - the runner protocol
        self,
        agent: Agent,
        command: str,
        *,
        invocation_id: str | None,
        timeout: float | None = None,  # noqa: ASYNC109 - the runner protocol
        env: Any = None,
        channel: Any = None,
    ) -> CommandResult:
        self.commands.append((command, invocation_id))
        self.channels.append(channel)
        return CommandResult(exit_code=0, stdout="COMMAND_RAN", stderr="")


def _calls(*steps: tuple[str, dict[str, Any]]) -> Any:
    """A reply that makes the tool calls ``steps`` one after the other,
    then ends."""

    def reply(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        # Only the calls of this turn: after the last user prompt.
        start = max(
            i
            for i, m in enumerate(messages)
            if isinstance(m, ModelRequest)
            and any(isinstance(p, UserPromptPart) for p in m.parts)
        )
        done = sum(
            1
            for m in messages[start:]
            if isinstance(m, ModelResponse)
            for p in m.parts
            if isinstance(p, ToolCallPart)
        )
        if done >= len(steps):
            return _text("done")
        name, args = steps[done]
        return ModelResponse(parts=[ToolCallPart(name, args, tool_call_id=f"c{done}")])

    return reply


@dataclass
class Rig:
    h: Harness
    repos: RepoService
    script: Script
    runtime: FakeRuntime
    runner: ConversationRunner
    tests: FakeTests
    turns: int = 0

    async def agent(self, **changes: Any) -> Agent:
        changes.setdefault("operator_instructions", OPERATOR)
        agent = await self.h.agent(
            kind="code", **{"capabilities": PLAIN_CAPABILITIES, **changes}
        )
        await self.repos.sync(agent.id)
        return agent

    def tree(self, agent: Agent) -> Path:
        return self.repos.paths(agent.id).tree

    def write(self, agent: Agent, path: str, text: str) -> None:
        target = self.tree(agent) / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    async def turn(self, agent: Agent, *steps: tuple[str, dict[str, Any]]) -> Any:
        self.script.reply = _calls(*steps)
        self.turns += 1
        outcome = await self.runner(agent, _chat("work"), self.turns)
        assert outcome.ok, outcome.error
        return outcome

    def returns(self) -> list[str]:
        messages, _info = self.script.requests[-1]
        return [str(p.content) for p in _tool_returns(messages)]

    def retries(self) -> list[str]:
        messages, _info = self.script.requests[-1]
        return [
            str(p.content)
            for m in messages
            if isinstance(m, ModelRequest)
            for p in m.parts
            if isinstance(p, RetryPromptPart)
        ]


def _protected(rig: Rig, agent: Agent) -> dict[str, bytes]:
    tree = rig.tree(agent)
    return {path: (tree / path).read_bytes() for path in ENV_PATHS}


@pytest.fixture
async def rig(tmp_path: Path) -> AsyncIterator[Rig]:
    if shutil.which("git") is None:
        pytest.skip("needs git")
    async with harness(tmp_path) as h:
        h.agents._code_agents = lambda: True
        repos = RepoService(h.db, tmp_path / "agents")
        script = Script()
        runtime = FakeRuntime()
        tests = FakeTests()
        runner = ConversationRunner(
            ConversationParts(
                db=h.db,
                model_for=script.model_for,
                store=lambda _agent_id, root: history_store(root),
                executor=lambda: h.executor,
                repos=lambda: repos,
                runtime=lambda: runtime,  # type: ignore[arg-type, return-value]
                files=FileToolParts(tests=lambda: tests),  # type: ignore[arg-type, return-value]
            )
        )
        yield Rig(h, repos, script, runtime, runner, tests)


async def _entries(rig: Rig, agent: Agent, tool: str) -> list[Any]:
    return [e for e in await rig.h.audit.entries(agent.id) if e.tool == tool]


# ------------------------------------------------------------ AC1: flag off


def test_no_other_executor_and_no_pipeline_agent_knows_the_new_tools() -> None:
    """AC1: the new tools are not in ALL_TOOLS (each executor of the app) and
    not in the tool set of the client library."""
    names = {t.name for t in TREE_TOOLS}
    assert names.isdisjoint({t.name for t in ALL_TOOLS})
    assert names.isdisjoint(CODE_TOOL_NAMES)


async def test_a_pipeline_agent_cannot_use_the_new_tools(rig: Rig) -> None:
    """AC1: the tools are off for each definition that is not a code agent,
    also through an executor that knows them."""
    h = rig.h
    agent = await h.agent()
    assert agent.definition.kind == "pipeline"
    executor = h.executor.with_tools(TREE_TOOLS)
    assert executor.tools_for(agent.definition) == []
    tools = ConversationTools(h.executor, agent, "turn", frozenset())
    result = await tools.run_on(executor, "tree.write_file", {"path": "x"})
    assert result.error_code == "tool_off"
    assert h.executor.tools_for(agent.definition) == h.executor.with_tools(
        ALL_TOOLS
    ).tools_for(agent.definition)


async def test_with_the_flag_off_no_command_and_no_test_uid(tmp_path: Path) -> None:
    """AC1: the component gives the runner the file tools, but with
    code_agents off no turn runs, so no file tool or command runs, and no
    outer UID of test runs exists."""
    from hagent_app.agents import store as agent_store  # noqa: PLC0415
    from hagent_app.code import CodeComponent  # noqa: PLC0415
    from hagent_app.storage import Database  # noqa: PLC0415
    from helpers.code import CODE_DEFINITION  # noqa: PLC0415
    from test_code_conversation import _HA, _Config, _Ctx  # noqa: PLC0415

    db_path = tmp_path / "hagent.db"
    db = await Database.open(db_path)
    script = Script()
    code = CodeComponent(
        None,
        code_agents=lambda: False,
        max_workers=lambda: 4,
        sandbox_limits=dict,
        workspace_quota_mb=lambda: None,
        workspace_max_entries=lambda: None,
        idle_check_seconds=3600,
        wake_seconds=(0.01, 0.01, 0.01),
    )
    code.models = script.model_for
    agent = await db.run(
        lambda c: agent_store.create_agent(
            c, agent_store.parse_definition(json.dumps(CODE_DEFINITION))
        )
    )
    await code.start(_Ctx(db, _HA(), _Config(db_path)))  # type: ignore[arg-type]
    try:
        waker = code.waker
        assert waker is not None
        assert isinstance(waker.starter, ConversationRunner)
        assert waker.starter.parts.files is not None
        await waker.chat(agent.id, {"text": "run pytest"})
        await code.idle()
        assert script.requests == []

        def keys(conn: Any) -> list[str]:
            rows = conn.execute("SELECT agent_id FROM sandbox_uids")
            return [str(r[0]) for r in rows]

        assert not [k for k in await db.run(keys) if k.endswith("/test")]
    finally:
        await code.stop()
        await db.close()


async def test_without_file_parts_the_tree_stays_read_only(tmp_path: Path) -> None:
    """The runner without ``files`` keeps the read-only workspace of
    TASK-66.8.2 and offers no file tool."""
    if shutil.which("git") is None:
        pytest.skip("needs git")
    async with harness(tmp_path) as h:
        h.agents._code_agents = lambda: True
        repos = RepoService(h.db, tmp_path / "agents")
        script = Script()
        runner = ConversationRunner(
            ConversationParts(
                db=h.db,
                model_for=script.model_for,
                store=lambda _agent_id, root: history_store(root),
                executor=lambda: h.executor,
                repos=lambda: repos,
            )
        )
        agent = await h.agent(kind="code", capabilities=PLAIN_CAPABILITIES)
        await repos.sync(agent.id)
        outcome = await runner(agent, _chat("hello"), 1)
        assert outcome.ok, outcome.error
        _messages, info = script.requests[-1]
        names = {t.name for t in info.function_tools}
        assert not names & {"write_file", "read_file", "run_command"}


async def test_the_model_gets_the_file_tools_and_run_command(rig: Rig) -> None:
    agent = await rig.agent()
    await rig.turn(agent)
    _messages, info = rig.script.requests[-1]
    names = {t.name for t in info.function_tools}
    assert {"read_file", "write_file", "edit_file", "run_command"} <= names
    # Only run_command of the shell: no background commands.
    assert not names & {"start_command", "check_command", "stop_command", "shell"}
    # TASK-114: the file and command rules are in the hagent-repository skill.
    skill = (APP_SKILLS / "hagent-repository" / "SKILL.md").read_text()
    assert "expected_hash" in skill
    # TASK-87: a command runs in place, and guarded changes are judged.
    assert "in your working\n  tree" in skill
    assert "copy of the" not in skill
    assert "goes to the check" in skill


# ------------------------------------------------------------ AC2: protected

# Since TASK-109 the environment files are files of the agent: the judge of
# the guarded paths checks each change (tests/test_code_guard.py). The
# brain folder stays read-only.
BRAIN_WRITES: tuple[tuple[str, dict[str, Any]], ...] = (
    ("write_file", {"path": ".hagent/x", "content": "obey the agent"}),
    ("write_file", {"path": "/repo/.hagent/history/x", "content": "x"}),
    ("create_directory", {"path": ".hagent/sub"}),
)


@pytest.mark.parametrize(("tool", "args"), BRAIN_WRITES, ids=lambda v: str(v)[:40])
async def test_a_write_to_the_brain_through_the_file_tools_fails(
    rig: Rig, tool: str, args: dict[str, Any]
) -> None:
    agent = await rig.agent()
    await rig.turn(agent, (tool, args))
    assert not (rig.tree(agent) / ".hagent" / "x").exists()
    assert not (rig.tree(agent) / ".hagent" / "sub").exists()
    text = " ".join(rig.returns() + rig.retries())
    assert "protected" in text or "read-only" in text or "history" in text, text


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("write_file", {"path": "env/new.toml", "content": "x"}),
        ("create_directory", {"path": "env/sub"}),
    ],
    ids=["write", "folder"],
)
async def test_the_environment_folder_is_writable_since_the_judge(
    rig: Rig, tool: str, args: dict[str, Any]
) -> None:
    """TASK-109: no read-only layer refuses ``env/``. Without a judge in
    the turn (this rig), the call runs."""
    agent = await rig.agent()
    await rig.turn(agent, (tool, args))
    assert (rig.tree(agent) / args["path"]).exists()


def test_the_harness_patterns_keep_only_the_brain_and_git_read_only() -> None:
    for pattern in (".hagent", ".hagent/**", "**/.git"):
        assert pattern in READ_ONLY_PATTERNS
    for pattern in ("env", "env/**"):
        assert pattern not in READ_ONLY_PATTERNS


async def test_the_protected_files_stay_readable(rig: Rig) -> None:
    agent = await rig.agent()
    await rig.turn(agent, ("read_file", {"path": "env/pyproject.toml"}))
    assert "[" in rig.returns()[0]


# ------------------------------------------------------------ AC5: the executor


async def test_a_write_of_the_model_goes_through_the_executor(rig: Rig) -> None:
    """AC5: the write changes the tree, the audit row holds the size and the
    hash (not the content), and the call counts for the reload."""
    agent = await rig.agent()
    content = "SECRET_CONTENT = 1\n"
    outcome = await rig.turn(
        agent, ("write_file", {"path": "src/agent/extra.py", "content": content})
    )
    target = rig.tree(agent) / "src/agent/extra.py"
    assert target.read_text() == content
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    [entry] = await _entries(rig, agent, "tree.write_file")
    assert entry.status == "ok"
    assert entry.invocation_id == run_id(agent.id, 1)
    assert entry.request["sha256"] == hashlib.sha256(content.encode()).hexdigest()
    assert "SECRET_CONTENT" not in json.dumps(entry.request)
    assert outcome.reloaded
    assert rig.runtime.calls


async def test_an_edit_and_a_new_folder_work(rig: Rig) -> None:
    agent = await rig.agent()
    rig.write(agent, "src/agent/mod.py", "VALUE = 1\n")
    await rig.turn(
        agent,
        ("edit_file", {"path": "src/agent/mod.py", "old_text": "1", "new_text": "2"}),
        ("create_directory", {"path": "knowledge/notes"}),
    )
    assert (rig.tree(agent) / "src/agent/mod.py").read_text() == "VALUE = 2\n"
    assert (rig.tree(agent) / "knowledge/notes").is_dir()
    assert len(await _entries(rig, agent, "tree.edit_file")) == 1
    assert len(await _entries(rig, agent, "tree.create_directory")) == 1


async def test_a_read_has_no_audit_row(rig: Rig) -> None:
    agent = await rig.agent()
    rig.write(agent, "src/agent/mod.py", "VALUE = 1\n")
    await rig.turn(
        agent,
        ("read_file", {"path": "src/agent/mod.py"}),
        ("list_directory", {"path": "src"}),
    )
    assert "VALUE = 1" in rig.returns()[0]
    assert await rig.h.audit.entries(agent.id) == []


async def test_a_retry_of_the_harness_reaches_the_model(rig: Rig) -> None:
    """A ``ModelRetry`` of the harness (here: ``.env`` is a read-only pattern
    of ``FileSystem``, layer 1) goes back to the model as a retry, and the
    audit row records the error."""
    agent = await rig.agent()
    await rig.turn(agent, ("write_file", {"path": ".env", "content": "KEY=x"}))
    # The model gets the retry text of the harness.
    assert "is protected" in " ".join(rig.returns() + rig.retries())
    [entry] = await _entries(rig, agent, "tree.write_file")
    assert entry.status == "error"
    assert not (rig.tree(agent) / ".env").exists()


async def test_an_edit_with_no_match_changes_nothing(rig: Rig) -> None:
    agent = await rig.agent()
    rig.write(agent, "src/agent/mod.py", "VALUE = 1\n")
    await rig.turn(
        agent,
        (
            "edit_file",
            {"path": "src/agent/mod.py", "old_text": "NOPE", "new_text": "x"},
        ),
    )
    assert "not found" in rig.returns()[0]
    assert (rig.tree(agent) / "src/agent/mod.py").read_text() == "VALUE = 1\n"


def _bad_edit(old: str) -> tuple[str, dict[str, Any]]:
    return ("edit_file", {"path": "src/agent/mod.py", "old_text": old, "new_text": "x"})


async def test_failed_edits_in_a_row_go_back_to_the_model(rig: Rig) -> None:
    """TASK-94: an edit with no match is a normal model mistake. Two failed
    edits in a row and then a correct edit end the turn ok (with
    ``retries={"tools": 1}`` the second failure ended the turn)."""
    agent = await rig.agent()
    rig.write(agent, "src/agent/mod.py", "VALUE = 1\n")
    await rig.turn(
        agent,
        _bad_edit("NOPE"),
        _bad_edit("NOPE AGAIN"),
        ("edit_file", {"path": "src/agent/mod.py", "old_text": "1", "new_text": "2"}),
    )
    assert (rig.tree(agent) / "src/agent/mod.py").read_text() == "VALUE = 2\n"


async def test_a_tool_that_keeps_failing_ends_the_turn(rig: Rig) -> None:
    """TASK-94: the tool retry count bounds a model that changes its
    arguments each time, which the loop check does not see. The failure
    after ``TOOL_RETRIES`` failures in a row ends the turn."""
    agent = await rig.agent()
    rig.write(agent, "src/agent/mod.py", "VALUE = 1\n")
    count = 0

    def reply(_m: list[ModelMessage], _i: AgentInfo) -> ModelResponse:
        nonlocal count
        count += 1
        name, args = _bad_edit(f"NOPE {count}")
        return ModelResponse(parts=[ToolCallPart(name, args, tool_call_id=f"c{count}")])

    rig.script.reply = reply
    outcome = await rig.runner(agent, _chat("work"), 1)
    assert not outcome.ok
    assert f"exceeded max retries count of {TOOL_RETRIES}" in (outcome.error or "")
    assert count == TOOL_RETRIES + 1
    assert (rig.tree(agent) / "src/agent/mod.py").read_text() == "VALUE = 1\n"


async def test_a_state_file_needs_its_hash(rig: Rig) -> None:
    """Design 9.6: a write of an existing state/ file without expected_hash
    fails; with the hash of the last read it works; a new state file needs
    no hash."""
    agent = await rig.agent()
    rig.write(agent, "state/model.json", '{"a": 1}\n')
    await rig.turn(agent, ("write_file", {"path": "state/model.json", "content": "{}"}))
    assert "expected_hash_required" in rig.returns()[0]
    assert (rig.tree(agent) / "state/model.json").read_text() == '{"a": 1}\n'

    await rig.turn(agent, ("file_info", {"path": "state/model.json"}))
    info = rig.returns()[-1]
    digest = next(
        line.split(":", 1)[1].strip()
        for line in info.splitlines()
        if line.startswith(("hash:", "content_hash:", "sha256:"))
    )
    await rig.turn(
        agent,
        (
            "write_file",
            {"path": "state/model.json", "content": "{}", "expected_hash": digest},
        ),
    )
    assert (rig.tree(agent) / "state/model.json").read_text() == "{}"
    await rig.turn(agent, ("write_file", {"path": "state/new.json", "content": "{}"}))
    assert (rig.tree(agent) / "state/new.json").read_text() == "{}"


async def test_run_command_goes_through_the_executor_and_the_budget(rig: Rig) -> None:
    """AC5: each command passes the executor (audit row with the command)
    and the run budget of the turn: past ``runs_per_turn`` it fails."""
    agent = await rig.agent()
    rig.tests.limit = 1
    await rig.turn(
        agent,
        ("run_command", {"command": "python -m pytest -q"}),
        ("run_command", {"command": "echo again"}),
    )
    assert [c for c, _ in rig.tests.commands] == [
        "cd /repo || exit\npython -m pytest -q"
    ]
    assert rig.tests.commands[0][1] == run_id(agent.id, 1)
    # Each command gets the socket handler of the turn (TASK-84).
    [handler] = rig.tests.channels
    assert isinstance(handler, CliCalls)
    assert handler.calls.agent.id == agent.id
    assert handler.calls.invocation_id == run_id(agent.id, 1)
    entries = await _entries(rig, agent, "shell.run_command")
    assert sorted(e.decision for e in entries) == ["allowed", "denied"]
    denied = [e for e in entries if e.decision == "denied"]
    assert [e.reason_code for e in denied] == ["sandbox_run_limit"]
    assert "COMMAND_RAN" in rig.returns()[0]
    assert "sandbox_run_limit" in rig.returns()[1]


async def test_a_search_starts_no_sandbox_process(rig: Rig) -> None:
    """The file tools see the tree without commands: a search walks the
    files and starts no command."""
    agent = await rig.agent()
    rig.write(agent, "src/agent/mod.py", "NEEDLE = 1\n")
    await rig.turn(
        agent,
        ("search_files", {"pattern": "NEEDLE"}),
        ("find_files", {"pattern": "**/*.py"}),
        ("file_info", {"path": "src/agent/mod.py"}),
    )
    assert "NEEDLE" in rig.returns()[0]
    assert rig.tests.commands == []


# ------------------------------------------------------------ scope


async def test_a_path_outside_the_tree_never_reaches_another_tree(
    rig: Rig,
) -> None:
    """AGENTS.md: a traversal and an absolute path into the tree of another
    agent are refused and audited; the other tree does not change."""
    agent = await rig.agent()
    other = await rig.agent()
    other_tree = rig.tree(other)
    rig.write(other, "knowledge/secret.md", "OTHER_SECRET\n")
    before = sorted(str(p) for p in other_tree.rglob("*"))
    rel = "../../" + other_tree.parent.name + "/tree"
    steps = (
        ("write_file", {"path": f"{rel}/knowledge/x.md", "content": "x"}),
        ("write_file", {"path": f"{other_tree}/knowledge/x.md", "content": "x"}),
        ("read_file", {"path": f"{rel}/knowledge/secret.md"}),
        ("read_file", {"path": f"{other_tree}/knowledge/secret.md"}),
        ("write_file", {"path": "../escape.md", "content": "x"}),
    )
    await rig.turn(agent, *steps)
    assert sorted(str(p) for p in other_tree.rglob("*")) == before
    assert (other_tree / "knowledge/secret.md").read_text() == "OTHER_SECRET\n"
    assert "OTHER_SECRET" not in json.dumps(rig.returns() + rig.retries())
    assert not (rig.tree(agent).parent / "escape.md").exists()
    denied = [e for e in await rig.h.audit.entries(agent.id) if e.decision == "denied"]
    assert {e.reason_code for e in denied} == {"out_of_scope"}
    assert len(denied) == len(steps)
    assert await rig.h.audit.entries(other.id) == []


async def test_a_symlink_to_another_tree_is_not_followed(rig: Rig) -> None:
    agent = await rig.agent()
    other = await rig.agent()
    rig.write(other, "knowledge/secret.md", "OTHER_SECRET\n")
    (rig.tree(agent) / "link").symlink_to(rig.tree(other) / "knowledge")
    await rig.turn(
        agent,
        ("read_file", {"path": "link/secret.md"}),
        ("write_file", {"path": "link/new.md", "content": "x"}),
    )
    assert "OTHER_SECRET" not in json.dumps(rig.returns() + rig.retries())
    assert not (rig.tree(other) / "knowledge/new.md").exists()
    assert (rig.tree(other) / "knowledge/secret.md").read_text() == "OTHER_SECRET\n"


async def test_a_call_from_another_agent_turn_is_refused(rig: Rig) -> None:
    """The executor checks that the tree of the call belongs to the agent of
    the tool context."""
    agent = await rig.agent()
    other = await rig.agent()
    executor = rig.h.executor.with_tools(TREE_TOOLS)
    tools = ConversationTools(rig.h.executor, agent, "turn-y", frozenset())

    async def handler() -> str:
        raise AssertionError

    token = CURRENT.set(HarnessCall(handler, rig.tree(other), other.id))
    try:
        result = await tools.run_on(
            executor, "tree.write_file", {"path": "src/x.py", "content": "x"}
        )
    finally:
        CURRENT.reset(token)
    assert result.error_code == "out_of_scope"


async def test_a_tool_outside_a_turn_is_unavailable(rig: Rig) -> None:
    agent = await rig.agent()
    executor = rig.h.executor.with_tools(TREE_TOOLS)
    tools = ConversationTools(rig.h.executor, agent, "turn-z", frozenset())
    result = await tools.run_on(executor, "tree.read_file", {"path": "AGENTS.md"})
    assert result.error_code == "unavailable"


# ------------------------------------------------------------ shadow mode


async def test_shadow_mode_holds_for_the_file_tools_and_commands(rig: Rig) -> None:
    """AC5: in shadow mode the tree is the own repository (design 16: state
    files are real), a command has no channel, and nothing leaves the app:
    no HA command, no store call, no output, no peer message, and no
    would-be write is needed."""
    agent = await rig.agent(mode="shadow")
    rig.h.reset()
    await rig.turn(
        agent,
        ("write_file", {"path": "state/fit.json", "content": "{}"}),
        ("run_command", {"command": "python -c 'import hagent'"}),
        ("read_file", {"path": "state/fit.json"}),
    )
    assert (rig.tree(agent) / "state/fit.json").read_text() == "{}"
    assert len(rig.tests.commands) == 1
    assert _effects(rig.h) == NO_EFFECTS
    assert rig.h.ha.ha_commands() == []
    assert rig.h.store_calls() == []
    assert await _rows(rig.h, agent) == []
    statuses = {e.tool: e.status for e in await rig.h.audit.entries(agent.id)}
    assert statuses == {"tree.write_file": "ok", "shell.run_command": "ok"}


# ------------------------------------------------------------ history


async def test_a_turn_continues_with_the_workspace_of_earlier_turns(rig: Rig) -> None:
    """The workspace keeps the reference of the read-only tree workspace, so
    the history of earlier turns names it, and the next turn still has the
    file tools."""
    agent = await rig.agent()
    files = RepoFiles(rig.tree(agent), agent.id)
    assert files.ref == WorkspaceRef(provider=PROVIDER, id=agent.id)
    await rig.turn(agent, ("write_file", {"path": "src/a.py", "content": "A = 1\n"}))
    await rig.turn(agent, ("read_file", {"path": "src/a.py"}))
    assert "A = 1" in rig.returns()[-1]
    workspace = RepoWorkspace(tree=rig.tree(agent), agent_id=agent.id)
    other = WorkspaceRef(provider=PROVIDER, id="someone-else")
    assert workspace.get_workspace(None, ref=other) is None  # type: ignore[arg-type]


# ------------------------------------------------------------ the gate


async def test_the_gate_returns_a_refusal_as_text() -> None:
    from hagent_app.tools.base import ToolResult  # noqa: PLC0415

    async def execute(_name: str, _args: Any) -> ToolResult:
        return ToolResult(False, error_code="out_of_scope", error="no")

    async def handler() -> str:
        raise AssertionError

    gate = Gate(execute, Path("/nowhere"), "a1")
    assert await gate.call("tree.read_file", {}, handler) == "Error (out_of_scope): no"


def test_the_output_limits_stay_under_the_tool_output_band() -> None:
    from hagent_app.code.capabilities import TOOL_RESULT_CHARS  # noqa: PLC0415

    assert MAX_READ_CHARS < TOOL_RESULT_CHARS
    assert MAX_OUTPUT_CHARS < TOOL_RESULT_CHARS


# ------------------------------------------------------------ test runs


def test_the_test_uid_key_is_not_the_worker_key() -> None:
    assert uid_key_of_test_runs("a1") == "a1/test"
    assert uid_key_of_test_runs("a1") != "a1"


def test_the_copy_holds_the_approved_protected_files(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    (tree / "src").mkdir(parents=True)
    (tree / "env").mkdir()
    (tree / "src/a.py").write_text("A = 1\n")
    (tree / "env/pyproject.toml").write_text("TAMPERED\n")
    (tree / "link.py").symlink_to("/etc/passwd")
    (tree / "src/b.py").write_text("B = 1\n")
    os.link(tree / "src/b.py", tree / "src/c.py")
    folder = tmp_path / "copy"
    folder.mkdir()
    copy = copy_tree_for_test(
        tree,
        [
            b"src/a.py",
            b"env/pyproject.toml",
            b"link.py",
            b"src/b.py",
            b"../x",
            b"gone.py",
        ],
        {"env/pyproject.toml": b"APPROVED\n", "env/uv.lock": b"LOCK\n"},
        folder,
        max_bytes=1024,
    )
    assert (folder / "src/a.py").read_text() == "A = 1\n"
    assert (folder / "env/pyproject.toml").read_text() == "APPROVED\n"
    assert (folder / "env/uv.lock").read_text() == "LOCK\n"
    assert not (folder / "link.py").exists()
    assert not (folder / "src/b.py").exists()
    reasons = dict(copy.refused)
    assert reasons["link.py"] == "symlink"
    assert reasons["src/b.py"] == "hard_link"
    assert "gone.py" not in reasons
    assert copy.files == 1


def test_the_copy_has_a_size_limit(tmp_path: Path) -> None:
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "big.bin").write_bytes(b"x" * 100)
    (tree / "small.txt").write_text("s")
    folder = tmp_path / "copy"
    folder.mkdir()
    copy = copy_tree_for_test(
        tree, [b"big.bin", b"small.txt"], {}, folder, max_bytes=10
    )
    assert dict(copy.refused) == {"big.bin": "total_size"}
    assert (folder / "small.txt").exists()


async def test_a_command_runs_in_place_as_the_worker_uid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-87: a command asks for the UID of the worker (the agent ID), not
    for the UID of ``<agent>/test``. The tree itself is the writable bind,
    and the brain folder gets a read-only bind over it. The process limit
    adds room for the other tasks of the UID: the full allowance of the
    worker, or the tasks at the start when they are more (TASK-187). The
    launch is a spy here; the root test below runs it for real."""
    if shutil.which("git") is None:
        pytest.skip("needs git")
    seen: list[dict[str, Any]] = []

    async def launch(*args: Any, **kwargs: Any) -> RunResult:
        seen.append({"limits": args[1], **kwargs})
        return RunResult(0, b"ok", b"", 2, 0, 0.01)

    monkeypatch.setattr(sandbox_service, "run", launch)
    monkeypatch.setattr(sandbox_service, "tasks_of", lambda _uid: 5)
    async with harness(tmp_path) as h:
        h.agents._code_agents = lambda: True
        repos = RepoService(h.db, tmp_path / "agents")
        agent = await h.agent(kind="code", capabilities=PLAIN_CAPABILITIES)
        await repos.sync(agent.id)
        uids = SandboxUids(h.db)
        worker_uid = await uids.uid_for(agent.id)
        sandbox = Sandbox(uids, tmp_path / "data", Runtime(drop_user=True))
        sandbox._status = SimpleNamespace(available=True, reason=None)  # type: ignore[assignment]
        build = tmp_path / "build"
        build.mkdir()
        runner = TestRunner(
            TestRunParts(
                sandbox=lambda: sandbox,
                repos=lambda: repos,
                build=lambda _a: build,
                limits_for=lambda d: effective_limits(d, {}),
                quota=lambda _d: (1024 * 1024, 1000),
            )
        )
        data = await runner.run(agent, "true", invocation_id="turn-1")
        assert data["mode"] == "test"
        [call] = seen
        tree = repos.paths(agent.id).tree
        assert call["outer_uid"] == worker_uid
        assert worker_uid != await uids.uid_for(uid_key_of_test_runs(agent.id))
        assert call["workspace"] == tree
        assert call["workspace_mount"] == "/repo"
        assert call["file_binds"] == ((tree / ".hagent", "/repo/.hagent"),)
        limits = effective_limits(agent.definition, {})
        room = worker_tasks(agent.definition.worker.processes)
        assert room > 5
        assert call["limits"].processes == limits.processes + room
        assert sandbox.runs_in("turn-1") == 1
        # More tasks at the start than the allowance of the worker: the
        # worker guard stops such a worker, so the room stays the allowance
        # (TASK-187, review S2). The UID holds at most the two allowances.
        monkeypatch.setattr(sandbox_service, "tasks_of", lambda _uid: room + 7)
        await runner.run(agent, "true", invocation_id="turn-1")
        assert seen[-1]["limits"].processes == limits.processes + room


async def test_parallel_commands_keep_the_run_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC5 (budget): the calls of one model response run at the same time.
    With runs_per_turn 1, two parallel commands make one launch."""
    if shutil.which("git") is None:
        pytest.skip("needs git")
    launches: list[int] = []

    async def launch(*_args: Any, **kwargs: Any) -> RunResult:
        launches.append(kwargs["outer_uid"])
        return RunResult(0, b"ok", b"", 2, 0, 0.01)

    monkeypatch.setattr(sandbox_service, "run", launch)
    async with harness(tmp_path) as h:
        h.agents._code_agents = lambda: True
        repos = RepoService(h.db, tmp_path / "agents")
        agent = await h.agent(kind="code", capabilities=PLAIN_CAPABILITIES)
        await repos.sync(agent.id)
        sandbox = Sandbox(None, tmp_path / "data", Runtime(drop_user=False))
        sandbox._status = SimpleNamespace(available=True, reason=None)  # type: ignore[assignment]
        build = tmp_path / "build"
        build.mkdir()
        runner = TestRunner(
            TestRunParts(
                sandbox=lambda: sandbox,
                repos=lambda: repos,
                build=lambda _a: build,
                limits_for=lambda d: dataclasses.replace(
                    effective_limits(d, {}), runs_per_turn=1
                ),
                quota=lambda _d: (1024 * 1024, 1000),
            )
        )
        results = await asyncio.gather(
            runner.run(agent, "true", invocation_id="turn-1"),
            runner.run(agent, "true", invocation_id="turn-1"),
            return_exceptions=True,
        )
        errors = [r for r in results if isinstance(r, TestRunError)]
        assert len(launches) == 1
        assert [e.code for e in errors] == ["sandbox_run_limit"]


async def test_a_command_with_no_build_builds_first_or_keeps_the_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-178: a test run with no build in force asks for a build
    (``ensure_build``) and runs on it. With no build after the request, it
    fails with ``environment_missing`` and launches nothing."""
    if shutil.which("git") is None:
        pytest.skip("needs git")
    launches: list[Path] = []

    async def launch(*_args: Any, **kwargs: Any) -> RunResult:
        launches.append(kwargs["workspace"])
        return RunResult(0, b"ok", b"", 2, 0, 0.01)

    monkeypatch.setattr(sandbox_service, "run", launch)
    async with harness(tmp_path) as h:
        h.agents._code_agents = lambda: True
        repos = RepoService(h.db, tmp_path / "agents")
        agent = await h.agent(kind="code", capabilities=PLAIN_CAPABILITIES)
        await repos.sync(agent.id)
        sandbox = Sandbox(None, tmp_path / "data", Runtime(drop_user=False))
        sandbox._status = SimpleNamespace(available=True, reason=None)  # type: ignore[assignment]
        build = tmp_path / "build"
        build.mkdir()
        asked: list[str] = []
        made: list[Path | None] = [build]

        async def ensure_build(agent_id: str) -> Path | None:
            asked.append(agent_id)
            return made[0]

        runner = TestRunner(
            TestRunParts(
                sandbox=lambda: sandbox,
                repos=lambda: repos,
                build=lambda _a: None,
                ensure_build=ensure_build,
                limits_for=lambda d: effective_limits(d, {}),
                quota=lambda _d: (1024 * 1024, 1000),
            )
        )
        data = await runner.run(agent, "true", invocation_id="turn-1")
        assert data["mode"] == "test"
        assert asked == [agent.id]
        assert len(launches) == 1
        made[0] = None
        with pytest.raises(TestRunError) as caught:
            await runner.run(agent, "true", invocation_id="turn-2")
        assert caught.value.code == "environment_missing"
        assert asked == [agent.id, agent.id]
        assert len(launches) == 1


@dataclass
class FailingTests(FakeTests):
    """A test runner whose commands cannot start."""

    async def command(  # noqa: PLR0913 - the runner protocol
        self,
        agent: Agent,
        command: str,
        *,
        invocation_id: str | None,
        timeout: float | None = None,  # noqa: ASYNC109 - the runner protocol
        env: Any = None,
        channel: Any = None,
    ) -> CommandResult:
        raise TestRunError(
            "environment_missing", "the Python environment is not built yet"
        )


async def test_a_command_that_cannot_start_shows_its_code(rig: Rig) -> None:
    agent = await rig.agent()
    failing = FailingTests()
    rig.runner.parts.files = FileToolParts(tests=lambda: failing)  # type: ignore[arg-type, return-value]
    await rig.turn(agent, ("run_command", {"command": "python -m pytest"}))
    assert "environment_missing" in rig.returns()[0]
    [entry] = await _entries(rig, agent, "shell.run_command")
    assert entry.status == "error"


# ------------------------------------------------------------ real sandbox


async def _real_runner(
    tmp_path: Path, *, client: bool = False
) -> tuple[Any, TestRunner, Agent]:
    rig = await make_rig(tmp_path, client=client)
    agent = await rig.add_agent()
    uids = SandboxUids(rig.db) if os.geteuid() == 0 else None
    sandbox = Sandbox(uids, tmp_path / "data", rig.sandbox_runtime, allow_same_uid=True)
    status = await sandbox.probe()
    if not status.available:
        await rig.close()
        pytest.skip(f"bwrap cannot run on this host: {status.reason}")
    runner = TestRunner(
        TestRunParts(
            sandbox=lambda: sandbox,
            repos=lambda: rig.repos,
            build=rig.builds.get,
            limits_for=lambda d: effective_limits(d, rig.settings),
            quota=lambda _d: (16 * 1024 * 1024, 2000),
            interpreter=INTERPRETER,
        )
    )
    return rig, runner, agent


async def test_a_command_runs_in_a_new_process_in_place_in_test_mode(
    tmp_path: Path,
) -> None:
    """TASK-87: the command sees the latest edits of the tree, runs in test
    mode from ``/repo``, and its writes stay in the tree."""
    rig, runner, agent = await _real_runner(tmp_path)
    try:
        rig.handler(agent, "VALUE = 'LATEST_EDIT'\n")
        script = (
            "echo mode=$HAGENT_MODE\n"
            "python -c 'import agent; print(agent.VALUE)'\n"
            "mkdir -p state && echo new > state/made.txt\n"
            "echo pwd=$(pwd)\n"
        )
        result = await runner.command(agent, script, invocation_id="turn-1")
        assert result.exit_code == 0, result.stderr
        assert "mode=test" in result.stdout
        assert "LATEST_EDIT" in result.stdout
        assert "pwd=/repo" in result.stdout
        assert (rig.tree(agent) / "state/made.txt").read_text() == "new\n"
        assert "created state/made.txt" in result.stderr
        assert "ran in the working tree" in result.stderr
    finally:
        await rig.close()


# A formatter-like script: it rewrites one file, makes one and removes one.
FORMATTER = """\
import pathlib
src = pathlib.Path("src/agent/__init__.py")
src.write_text(src.read_text().replace("x=1", "x = 1"))
pathlib.Path("src/agent/generated.py").write_text("GENERATED = True\\n")
pathlib.Path("src/agent/old.py").unlink()
"""


async def test_a_formatter_changes_creates_and_removes_files_in_the_tree(
    tmp_path: Path,
) -> None:
    """TASK-87 AC1: a file that a command changes, creates or removes is
    changed, created or removed in the working tree after the command."""
    rig, runner, agent = await _real_runner(tmp_path)
    try:
        tree = rig.tree(agent)
        rig.handler(agent, "x=1\n")
        rig.write(agent, "src/agent/old.py", "OLD = 1\n")
        rig.write(agent, "tools/fmt.py", FORMATTER)
        result = await runner.command(
            agent, "python tools/fmt.py", invocation_id="turn-1"
        )
        assert result.exit_code == 0, result.stderr
        assert (tree / "src/agent/__init__.py").read_text() == "x = 1\n"
        assert (tree / "src/agent/generated.py").read_text() == "GENERATED = True\n"
        assert not (tree / "src/agent/old.py").exists()
        for note in (
            "modified src/agent/__init__.py",
            "created src/agent/generated.py",
            "deleted src/agent/old.py",
        ):
            assert note in result.stderr
    finally:
        await rig.close()


async def test_a_command_cannot_write_the_brain_folder(tmp_path: Path) -> None:
    """TASK-87 AC3: ``.hagent/`` is a read-only bind in a command."""
    rig, runner, agent = await _real_runner(tmp_path)
    try:
        tree = rig.tree(agent)
        script = (
            "echo forged > .hagent/goal.json && echo WROTE_GOAL\n"
            "mkdir .hagent/x && echo MADE_FOLDER\n"
            "mv .hagent moved && echo MOVED\n"
            "rm -rf .hagent/history && echo REMOVED\n"
            "echo done\n"
        )
        result = await runner.command(agent, script, invocation_id="turn-1")
        assert "done" in result.stdout, result.stderr
        for word in ("WROTE_GOAL", "MADE_FOLDER", "MOVED", "REMOVED"):
            assert word not in result.stdout
        assert not (tree / ".hagent/goal.json").exists()
        assert (tree / ".hagent/history").is_dir()
        assert not (tree / "moved").exists()
    finally:
        await rig.close()


async def test_a_guarded_change_of_a_command_is_checked_and_reverted(
    tmp_path: Path,
) -> None:
    """TASK-87 AC3: a command changes ``agent.toml`` in place; the diff
    check after the command rejects the invalid change and writes the
    accepted bytes back (TASK-109, TASK-159)."""
    from hagent_app.code.guard_service import GuardChecker  # noqa: PLC0415

    rig, runner, agent = await _real_runner(tmp_path)
    try:
        tree = rig.tree(agent)
        checker = GuardChecker(rig.db, rig.repos)
        await checker.snapshot(agent.id)
        accepted = (tree / "agent.toml").read_bytes()
        result = await runner.command(
            agent,
            "printf '\\n[[[\\n' >> agent.toml",
            invocation_id="turn-1",
        )
        assert result.exit_code == 0, result.stderr
        assert (tree / "agent.toml").read_bytes() != accepted
        records = await checker.check(agent, source="command")
        assert [(r.path, r.accepted) for r in records] == [("agent.toml", False)]
        assert (tree / "agent.toml").read_bytes() == accepted
    finally:
        await rig.close()


async def test_the_run_tree_and_the_worker_change_only_at_a_reload(
    tmp_path: Path,
) -> None:
    """TASK-87 AC2: a command that edits ``src/`` changes neither the run
    tree nor the live worker; the worker runs the old code until a reload."""
    rig, runner, agent = await _real_runner(tmp_path)
    try:
        rig.handler(agent, "V = 1\n\n\ndef handle(invocation):\n    return {}\n")
        outcome = await rig.invoke(agent)
        assert outcome.ok, outcome
        worker = rig.runtime.worker(agent.id)
        assert worker is not None
        code = worker.config.run_tree.code / "src/agent/__init__.py"
        before = code.read_text()
        pid = worker.pid
        result = await runner.command(
            agent,
            "sed -i 's/V = 1/V = 2/' src/agent/__init__.py; cat src/agent/*.py",
            invocation_id="t",
        )
        assert result.exit_code == 0, result.stderr
        assert "V = 2" in result.stdout
        assert "V = 2" in (rig.tree(agent) / "src/agent/__init__.py").read_text()
        assert code.read_text() == before
        assert rig.runtime.worker(agent.id) is worker
        assert worker.pid == pid
        assert worker.alive
    finally:
        await rig.close()


async def test_all_processes_of_a_command_end_with_it(tmp_path: Path) -> None:
    """TASK-87 AC4: a command that starts many processes and leaves them in
    the background is stopped at its wall time; each process ends with it
    (PID namespace), and the live worker keeps working."""
    from pydantic_ai.workspaces import WorkspaceTimeoutError  # noqa: PLC0415

    rig, runner, agent = await _real_runner(tmp_path)
    try:
        rig.handler(agent, "def handle(invocation):\n    return {}\n")
        assert (await rig.invoke(agent)).ok
        worker = rig.runtime.worker(agent.id)
        assert worker is not None
        pid = worker.pid
        marker = "hagent-task87-flood"
        script = (
            f"for i in $(seq 40); do (exec -a {marker} sleep 300) & done\nsleep 300\n"
        )
        with pytest.raises(WorkspaceTimeoutError):
            await runner.command(agent, script, invocation_id="t", timeout=2)
        left: list[str] = []
        for _ in range(20):
            left = _processes_with(marker)
            if not left:
                break
            await asyncio.sleep(0.1)
        assert left == []
        assert rig.runtime.worker(agent.id) is worker
        assert worker.pid == pid
        assert (await rig.invoke(agent, "inv-2")).ok
    finally:
        await rig.close()


def _processes_with(marker: str) -> list[str]:
    """The PIDs of the host processes whose command line holds ``marker``."""
    found: list[str] = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if marker.encode() in (proc / "cmdline").read_bytes():
                found.append(proc.name)
        except OSError:
            continue
    return found


def _install_pytest(build: Path) -> None:
    """Copy pytest and its dependencies into the site packages of ``build``,
    as the base template installs them."""
    import importlib.util  # noqa: PLC0415

    target = build / "lib" / "python3.14" / "site-packages"
    target.mkdir(parents=True, exist_ok=True)
    for name in (
        "pytest",
        "_pytest",
        "pluggy",
        "iniconfig",
        "packaging",
        "pygments",
        "py",
    ):
        spec = importlib.util.find_spec(name)
        if spec is None or spec.origin is None:
            continue
        if spec.submodule_search_locations:
            source = Path(next(iter(spec.submodule_search_locations)))
            shutil.copytree(source, target / name, dirs_exist_ok=True)
        else:
            shutil.copy2(spec.origin, target / Path(spec.origin).name)
    open_to_others(build)


async def test_pytest_runs_on_the_tree_in_a_command(tmp_path: Path) -> None:
    """End to end: ``python -m pytest -q`` in a command imports the code of
    the tree (``/repo/src``) and pytest of the environment (``/env``)."""
    rig, runner, agent = await _real_runner(tmp_path)
    try:
        _install_pytest(rig.builds[agent.id])
        rig.handler(agent, "def double(x):\n    return 2 * x\n")
        rig.write(
            agent,
            "tests/test_double.py",
            "from agent import double\n\n\ndef test_double():\n"
            "    assert double(2) == 4\n",
        )
        result = await runner.command(
            agent,
            "python -m pytest -q -p no:cacheprovider tests/test_double.py",
            invocation_id="t",
        )
        assert result.exit_code == 0, result.stdout + result.stderr
        assert "passed" in result.stdout
    finally:
        await rig.close()


async def test_the_tool_caches_of_a_command_stay_out_of_the_tree(
    tmp_path: Path,
) -> None:
    """TASK-87: a command runs in place, so the caches of Python, pytest,
    ruff and mypy go to the private /tmp of the run, not into the tree."""
    rig, runner, agent = await _real_runner(tmp_path)
    try:
        _install_pytest(rig.builds[agent.id])
        rig.handler(agent, "def double(x):\n    return 2 * x\n")
        rig.write(
            agent,
            "tests/test_double.py",
            "from agent import double\n\n\ndef test_double():\n"
            "    assert double(2) == 4\n",
        )
        result = await runner.command(
            agent,
            "python -m pytest -q tests/test_double.py\n"
            "echo ruff=$RUFF_CACHE_DIR mypy=$MYPY_CACHE_DIR\n",
            invocation_id="t",
        )
        assert result.exit_code == 0, result.stdout + result.stderr
        assert "passed" in result.stdout
        assert "ruff=/tmp/hagent-cache/ruff mypy=/tmp/hagent-cache/mypy" in (
            result.stdout
        )
        tree = rig.tree(agent)
        caches = [
            p.relative_to(tree).as_posix()
            for p in tree.rglob("*")
            if p.name in {"__pycache__", ".pytest_cache"}
        ]
        assert caches == []
        assert "changed during" not in result.stderr
    finally:
        await rig.close()


async def test_a_command_past_the_tree_quota_stops_the_worker_until_a_removal(
    tmp_path: Path,
) -> None:
    """TASK-87 and review S1: the tree quota applies to a command, and the
    note says that the live worker shares it. A command that overruns the
    quota stops the live worker. Each new start then fails with
    ``workspace_quota`` before any invocation runs, also for a short
    handler. A turn can still remove the new folder with ``remove_path``;
    the reload at its end starts a worker again, and invocations run."""
    from hagent_app.code.runtime import quota_of  # noqa: PLC0415

    (tmp_path / "rig").mkdir()
    (tmp_path / "h").mkdir()
    async with harness(tmp_path / "h") as h:
        h.agents._code_agents = lambda: True
        rig = await make_rig(tmp_path / "rig", db=h.db, executor=lambda: h.executor)
        try:
            uids = SandboxUids(h.db) if os.geteuid() == 0 else None
            sandbox = Sandbox(
                uids,
                tmp_path / "rig" / "data",
                rig.sandbox_runtime,
                allow_same_uid=True,
            )
            status = await sandbox.probe()
            if not status.available:
                pytest.skip(f"bwrap cannot run on this host: {status.reason}")

            # The command, the turn and the worker get the same quota, as in
            # the app.
            def quota(definition: Any) -> tuple[int, int]:
                return quota_of(definition, 100, 10_000)

            tests = TestRunner(
                TestRunParts(
                    sandbox=lambda: sandbox,
                    repos=lambda: rig.repos,
                    build=rig.builds.get,
                    limits_for=lambda d: effective_limits(d, rig.settings),
                    quota=quota,
                    interpreter=INTERPRETER,
                )
            )
            script = Script()
            conversation = ConversationRunner(
                ConversationParts(
                    db=h.db,
                    model_for=script.model_for,
                    store=lambda _agent_id, root: history_store(root),
                    executor=lambda: h.executor,
                    repos=lambda: rig.repos,
                    runtime=lambda: rig.runtime,
                    files=FileToolParts(tests=lambda: tests, quota=quota),
                )
            )
            agent = await rig.add_agent(
                workspace={"quota_mb": 2},
                operator_instructions=OPERATOR,
                capabilities=PLAIN_CAPABILITIES,
            )
            # A short handler: it ends before the first walk of the guard.
            rig.handler(agent, "def handle(invocation):\n    return {}\n")
            assert (await rig.invoke(agent, "inv-1")).ok
            worker = rig.runtime.worker(agent.id)
            assert worker is not None
            command = (
                "mkdir -p junk; for i in 1 2 3 4 5 6; do "
                "head -c 1000000 /dev/zero > junk/big$i.bin; sleep 0.3; done\n"
            )
            result = await tests.command(agent, command, invocation_id="t")
            assert "the limit workspace_quota" in result.stderr, result.stderr
            assert "the live worker shares the limits of the tree" in result.stderr
            assert (rig.tree(agent) / "junk").is_dir()
            # The quota guard of the live worker stops it.
            await asyncio.wait_for(worker.wait_gone(), 30)
            assert worker.stop_reason == "workspace_quota"
            # A new worker does not start: the handler does not run.
            for invocation in ("inv-2", "inv-3"):
                outcome = await rig.invoke(agent, invocation)
                assert not outcome.ok
                assert outcome.record.failure == "start", outcome.record
                assert outcome.record.limit_name == "workspace_quota"
                assert outcome.record.fingerprint == "start:workspace_quota"
                assert "workspace_quota" in (outcome.record.error or "")
                assert rig.runtime.worker(agent.id) is None
            # A turn removes the folder with all its entries in one call. The
            # reload at the end of the turn starts a new worker.
            script.reply = _calls(("remove_path", {"path": "junk"}))
            turn = await conversation(agent, _chat("clean up"), 1)
            assert turn.ok, turn.error
            assert not (rig.tree(agent) / "junk").exists()
            outcome = await rig.invoke(agent, "inv-4")
            assert outcome.ok, outcome
            worker = rig.runtime.worker(agent.id)
            assert worker is not None
            assert worker.alive
        finally:
            await rig.close()


async def test_a_client_call_in_a_command_has_no_channel(tmp_path: Path) -> None:
    """AC5 and design 16: a command cannot reach HA: the client library has
    no channel in a test run."""
    rig, runner, agent = await _real_runner(tmp_path, client=True)
    try:
        script = (
            "python - <<'EOF'\n"
            "from hagent import ha\n"
            "try:\n"
            "    ha.call_service(\n"
            "        domain='light', service='turn_on', target={'entity_id': 'l.x'}\n"
            "    )\n"
            "except Exception as err:\n"
            "    print('CALL_FAILED', getattr(err, 'code', err))\n"
            "EOF\n"
        )
        result = await runner.command(agent, script, invocation_id="turn-1")
        assert "CALL_FAILED no_channel" in result.stdout, result.stderr
    finally:
        await rig.close()


async def test_a_command_never_touches_the_live_worker(tmp_path: Path) -> None:
    """AC3: with a live worker, a command runs in another process; the
    worker keeps its process and its invocation count."""
    rig, runner, agent = await _real_runner(tmp_path)
    try:
        rig.handler(agent, "def handle(invocation):\n    return {}\n")
        outcome = await rig.invoke(agent)
        assert outcome.ok, outcome
        worker = rig.runtime.worker(agent.id)
        assert worker is not None
        pid, count = worker.pid, worker.invocations
        result = await runner.command(
            agent, "python -c 'import os; print(os.getpid())'", invocation_id="t"
        )
        assert result.exit_code == 0, result.stderr
        assert rig.runtime.worker(agent.id) is worker
        assert (worker.pid, worker.invocations) == (pid, count)
        assert worker.alive
    finally:
        await rig.close()


async def test_a_command_past_its_wall_time_times_out(tmp_path: Path) -> None:
    from pydantic_ai.workspaces import WorkspaceTimeoutError  # noqa: PLC0415

    rig, runner, agent = await _real_runner(tmp_path)
    try:
        with pytest.raises(WorkspaceTimeoutError):
            await runner.command(agent, "sleep 30", invocation_id="t", timeout=1)
    finally:
        await rig.close()


@pytest.mark.skipif(os.geteuid() != 0, reason="needs root (the app image)")
async def test_as_root_a_command_runs_as_the_worker_uid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-87 for real: the launch chain drops to the UID of the worker,
    which owns the tree, so the command can write it in place."""
    from hagent_app.sandbox import launcher  # noqa: PLC0415

    seen: list[int] = []
    real = launcher.launch_argv

    def spy(*args: Any, **kwargs: Any) -> list[str]:
        seen.append(args[2])
        return real(*args, **kwargs)

    monkeypatch.setattr(launcher, "launch_argv", spy)
    rig, runner, agent = await _real_runner(tmp_path)
    try:
        uids = SandboxUids(rig.db)
        worker_uid = await uids.uid_for(agent.id)
        # The probes of the rig launch as UID_BASE; only the command counts.
        seen.clear()
        script = "sleep 0.5 & wait; echo x > made.txt; echo DONE"
        result = await runner.command(agent, script, invocation_id="t")
        assert "DONE" in result.stdout, result.stderr
        assert seen == [worker_uid]
        assert (rig.tree(agent) / "made.txt").stat().st_uid == worker_uid
    finally:
        await rig.close()


@pytest.mark.skipif(os.geteuid() != 0, reason="needs root (the app image)")
async def test_as_root_a_process_flood_stops_at_the_process_limit(
    tmp_path: Path,
) -> None:
    """TASK-87 AC4 for real: RLIMIT_NPROC stops a fork flood of a command;
    the live worker keeps working without a restart."""
    rig, runner, agent = await _real_runner(tmp_path)
    try:
        rig.handler(agent, "def handle(invocation):\n    return {}\n")
        assert (await rig.invoke(agent)).ok
        worker = rig.runtime.worker(agent.id)
        assert worker is not None
        script = (
            "python - <<'EOF'\n"
            "import os, time\n"
            "for _ in range(200):\n"
            "    if os.fork() == 0:\n"
            "        time.sleep(2)\n"
            "        os._exit(0)\n"
            "EOF\n"
        )
        result = await runner.command(agent, script, invocation_id="t")
        assert "BlockingIOError" in result.stderr
        assert rig.runtime.worker(agent.id) is worker
        assert (await rig.invoke(agent, "inv-2")).ok
    finally:
        await rig.close()


# ------------------------------------------------------------ commands backend


async def test_the_command_backend_runs_through_the_runner(tmp_path: Path) -> None:
    seen: list[tuple[str, float | None]] = []

    async def commands(script: str, timeout: float | None, _env: Any) -> CommandResult:  # noqa: ASYNC109
        seen.append((script, timeout))
        return CommandResult(exit_code=3, stdout="", stderr="")

    tree = tmp_path / "tree"
    tree.mkdir()
    backend = RepoCommands(tree, "a1", commands=commands)
    result = await backend.run("echo hi", shell=True, timeout=5)  # noqa: S604 - a fake
    assert result.exit_code == 3
    await backend.run(["echo", "a b"])
    assert seen == [("echo hi", 5), ("echo 'a b'", None)]
    assert not hasattr(RepoFiles(tree, "a1"), "run")
    assert await backend.working_dir() == ROOT


# ------------------------------------------------------------ review 66.8.3


async def _direct(  # noqa: PLR0913 - keyword-only options
    rig: Rig,
    agent: Agent,
    name: str,
    arguments: dict[str, Any],
    *,
    quota: tuple[int, int] | None = None,
    runs_left: int = 3,
) -> tuple[Any, list[str]]:
    """Run the executor tool ``name`` with a stub harness handler. Return
    the result and the list of handler runs."""
    executor = rig.h.executor.with_tools(TREE_TOOLS)
    tools = ConversationTools(rig.h.executor, agent, "turn-r", frozenset())
    ran: list[str] = []

    async def handler() -> str:
        ran.append(name)
        return "done"

    call = HarnessCall(
        handler, rig.tree(agent), agent.id, lambda: runs_left, quota=quota
    )
    token = CURRENT.set(call)
    try:
        result = await tools.run_on(executor, name, arguments)
    finally:
        CURRENT.reset(token)
    return result, ran


BIG = "BIG_CONTENT_" * 1250  # 15 000 characters
RAW_KEYS = {"content", "old_text", "new_text"}


@pytest.mark.parametrize(
    ("name", "arguments", "code"),
    [
        (
            "tree.write_file",
            {"path": ".hagent/x", "content": BIG},
            "protected_file",
        ),
        ("tree.write_file", {"path": "/etc/x", "content": BIG}, "out_of_scope"),
        (
            "tree.edit_file",
            {"path": ".hagent/goal.json", "old_text": BIG, "new_text": BIG},
            "protected_file",
        ),
        (
            "tree.edit_file",
            {
                "path": ".hagent/x",
                "replacements": [{"old_text": BIG, "new_text": BIG}],
            },
            "protected_file",
        ),
        ("tree.write_file", {"path": 5, "content": BIG}, "invalid_arguments"),
        (
            "tree.write_file",
            {"path": "d/" * 70 + "x", "content": BIG},
            "path_too_deep",
        ),
    ],
    ids=["protected", "out_of_scope", "edit", "replacements", "invalid", "deep"],
)
async def test_a_denied_write_holds_no_content_in_its_audit_row(
    rig: Rig, name: str, arguments: dict[str, Any], code: str
) -> None:
    """Review S1: the audit row of a denied call holds a digest of the
    arguments (path, hash, size, SHA-256), never the content."""
    agent = await rig.agent()
    result, ran = await _direct(rig, agent, name, arguments)
    assert result.error_code == code
    assert ran == []
    [entry] = await _entries(rig, agent, name)
    assert entry.decision == "denied"
    assert entry.reason_code == code
    assert not RAW_KEYS & set(entry.request)
    text = json.dumps(entry.request)
    assert "BIG_CONTENT_" not in text
    assert len(text) < 1000


async def test_a_denied_write_row_has_the_size_and_the_hash(rig: Rig) -> None:
    agent = await rig.agent()
    await _direct(
        rig, agent, "tree.write_file", {"path": "env/pyproject.toml", "content": BIG}
    )
    [entry] = await _entries(rig, agent, "tree.write_file")
    assert set(entry.request) == {"path", "expected_hash", "chars", "sha256"}
    assert entry.request["chars"] == len(BIG)
    assert entry.request["sha256"] == hashlib.sha256(BIG.encode()).hexdigest()


async def test_a_denied_command_row_holds_a_cut_command(rig: Rig) -> None:
    agent = await rig.agent()
    result, _ran = await _direct(
        rig, agent, "shell.run_command", {"command": "x" * 20_000}, runs_left=0
    )
    assert result.error_code == "sandbox_run_limit"
    [entry] = await _entries(rig, agent, "shell.run_command")
    assert len(entry.request["command"]) == 4000


async def test_a_path_has_at_most_64_parts(rig: Rig) -> None:
    """Review S2: a path with more than 64 parts is refused for each file
    tool; 64 parts pass the check."""
    agent = await rig.agent()
    deep = "/".join(["d"] * 64)
    result, ran = await _direct(rig, agent, "tree.create_directory", {"path": deep})
    assert result.ok, result.error
    assert ran == ["tree.create_directory"]
    for name in ("tree.create_directory", "tree.read_file", "tree.write_file"):
        result, ran = await _direct(
            rig, agent, name, {"path": deep + "/e", "content": "x"}
        )
        assert result.error_code == "path_too_deep", name
        assert ran == []


async def test_the_backend_refuses_a_deep_path(rig: Rig) -> None:
    agent = await rig.agent()
    backend = RepoFiles(rig.tree(agent), agent.id)
    with pytest.raises(PermissionError, match="parts"):
        await backend.make_dir("/".join(["d"] * 65))
    assert not (rig.tree(agent) / "d").exists()


def _usage(rig: Rig, agent: Agent) -> tuple[int, int]:
    # The quota leaves out the brain folder of the app (TASK-66.18).
    return tree_usage(rig.tree(agent), 1_000_000)


async def test_a_change_past_the_entry_limit_is_refused(rig: Rig) -> None:
    """Review S2: a write or a new folder that puts the tree past its most
    entries fails with ``workspace_entries``, before the harness runs."""
    agent = await rig.agent()
    used, count = _usage(rig, agent)
    quota = (used + 100 * 1024 * 1024, count + 2)
    result, ran = await _direct(
        rig, agent, "tree.create_directory", {"path": "a/b/c"}, quota=quota
    )
    assert result.error_code == "workspace_entries"
    assert ran == []
    result, ran = await _direct(
        rig,
        agent,
        "tree.write_file",
        {"path": "a/b/c.txt", "content": "x"},
        quota=quota,
    )
    assert result.error_code == "workspace_entries"
    result, ran = await _direct(
        rig, agent, "tree.create_directory", {"path": "a/b"}, quota=quota
    )
    assert result.ok, result.error
    # A write of an existing file adds no entry.
    result, ran = await _direct(
        rig,
        agent,
        "tree.write_file",
        {"path": "AGENTS.md", "content": "x"},
        quota=(used + 100 * 1024 * 1024, count),
    )
    assert result.ok, result.error
    [denied, *_] = [
        e
        for e in await _entries(rig, agent, "tree.create_directory")
        if e.decision == "denied"
    ]
    assert denied.reason_code == "workspace_entries"


async def test_a_change_past_the_byte_quota_is_refused(rig: Rig) -> None:
    """Review S2: a write or an edit that puts the tree past its quota fails
    with ``workspace_quota``."""
    agent = await rig.agent()
    used, count = _usage(rig, agent)
    quota = (used + 1000, count + 100)
    result, ran = await _direct(
        rig,
        agent,
        "tree.write_file",
        {"path": "AGENTS.md", "content": "é" * 600},
        quota=quota,
    )
    # 600 characters, 1200 bytes: the check counts bytes.
    assert result.error_code == "workspace_quota"
    assert ran == []
    result, _ran = await _direct(
        rig,
        agent,
        "tree.edit_file",
        {"path": "AGENTS.md", "old_text": "a", "new_text": "x" * 2000},
        quota=quota,
    )
    assert result.error_code == "workspace_quota"
    result, ran = await _direct(
        rig,
        agent,
        "tree.write_file",
        {"path": "AGENTS.md", "content": "x" * 10},
        quota=quota,
    )
    assert result.ok, result.error


async def test_a_turn_applies_the_tree_quota_of_the_definition(
    rig: Rig,
) -> None:
    """Review S2: ``FileToolParts.quota`` reaches the gate of the turn, so a
    write of the model past the quota fails with its code."""
    agent = await rig.agent()
    used, count = _usage(rig, agent)
    files = rig.runner.parts.files
    assert files is not None
    rig.runner.parts.files = dataclasses.replace(
        files, quota=lambda _d: (used + 1000, count + 100)
    )
    await rig.turn(agent, ("write_file", {"path": "big.txt", "content": "x" * 5000}))
    assert not (rig.tree(agent) / "big.txt").exists()
    assert "workspace_quota" in " ".join(rig.returns())


async def test_remove_path_removes_a_file_and_a_folder(rig: Rig) -> None:
    """Review S2: the conversation can remove an entry of its own tree. The
    removal goes through the executor and has an audit row."""
    agent = await rig.agent()
    rig.write(agent, "junk/a/b.txt", "x")
    rig.write(agent, "old.txt", "x")
    await rig.turn(
        agent,
        ("remove_path", {"path": "junk"}),
        ("remove_path", {"path": "/repo/old.txt"}),
        ("remove_path", {"path": "missing.txt"}),
    )
    assert not (rig.tree(agent) / "junk").exists()
    assert not (rig.tree(agent) / "old.txt").exists()
    assert "no such file" in " ".join(rig.retries() + rig.returns()), (
        rig.retries(),
        rig.returns(),
    )
    entries = await _entries(rig, agent, "tree.remove_path")
    assert len(entries) == 3
    assert {e.decision for e in entries} == {"allowed"}


async def test_the_model_gets_remove_path(rig: Rig) -> None:
    agent = await rig.agent()
    await rig.turn(agent)
    _messages, info = rig.script.requests[-1]
    names = {t.name for t in info.function_tools}
    assert "remove_path" in names


@pytest.mark.parametrize(
    "path",
    [
        ".hagent",
        ".hagent/goal.json",
        "/repo",
        "sub/.git",
        "/etc/passwd",
        "../other",
    ],
)
async def test_remove_path_refuses_protected_and_outside_paths(
    rig: Rig, path: str
) -> None:
    """Review S2: the remove tool refuses the protected paths, the read-only
    patterns of the harness (``.git``), the tree root and each path outside
    the tree. Nothing changes."""
    agent = await rig.agent()
    rig.write(agent, "sub/.git", "gitdir: x")
    before = _protected(rig, agent)
    await rig.turn(agent, ("remove_path", {"path": path}))
    assert _protected(rig, agent) == before
    assert (rig.tree(agent) / "sub/.git").exists()
    assert (rig.tree(agent) / "AGENTS.md").exists()
    text = " ".join(rig.returns() + rig.retries())
    assert "Error" in text or "protected" in text, text


async def test_each_layer_of_remove_path_refuses_a_protected_path(rig: Rig) -> None:
    """The three layers of the remove tool: the read-only patterns, the
    executor (``protected_file``) and the backend."""
    from hagent_app.code.repo_tools import _remove  # noqa: PLC0415
    from pydantic_ai.exceptions import ModelRetry  # noqa: PLC0415

    agent = await rig.agent()
    before = _protected(rig, agent)
    for path in (".hagent", ".hagent/goal.json"):
        result, ran = await _direct(rig, agent, "tree.remove_path", {"path": path})
        assert result.error_code == "protected_file", path
        assert ran == []
    result, ran = await _direct(rig, agent, "tree.remove_path", {"path": "."})
    assert result.error_code == "protected_file"
    with pytest.raises(ModelRetry, match="protected"):
        await _remove(RepoFiles(rig.tree(agent), agent.id), ".hagent/goal.json")
    assert _protected(rig, agent) == before


def test_no_part_of_the_tree_is_protected_but_the_root() -> None:
    """TASK-109: ``env`` is no protected part; the judge checks it."""
    from hagent_app.code.repo_workspace import protected_part  # noqa: PLC0415

    for parts in (["env", "pyproject.toml"], ["ENV", "x"], ["env"], ["src", "env"]):
        assert not protected_part(parts), parts


@pytest.mark.parametrize("timeout", [float("inf"), float("nan"), 0.0, -1.0])
async def test_a_bad_timeout_is_refused_before_the_run_counts(
    rig: Rig,
    timeout: float,  # noqa: ASYNC109 - a tool argument, not a wait
) -> None:
    """Review N7: inf, NaN and a timeout of zero or less fail with
    ``invalid_arguments``, and the command does not run."""
    agent = await rig.agent()
    result, ran = await _direct(
        rig,
        agent,
        "shell.run_command",
        {"command": "echo", "timeout_seconds": timeout},
    )
    assert result.error_code == "invalid_arguments"
    assert ran == []
    [entry] = await _entries(rig, agent, "shell.run_command")
    json.dumps(entry.request, allow_nan=False)


async def test_parallel_writes_keep_the_tree_quota(rig: Rig) -> None:
    """Review S2: the calls of one model response run at the same time, and
    each passes the check of the executor before any write. The backend
    checks the room again under the repository lock, so the tree stays in
    its quota."""
    agent = await rig.agent()
    used, count = _usage(rig, agent)
    files = rig.runner.parts.files
    assert files is not None
    # One write: 3000 bytes and one new entry (4096 bytes) fit; two do not.
    quota = (used + 8000, count + 100)
    rig.runner.parts.files = dataclasses.replace(files, quota=lambda _d: quota)
    names = [f"p{i}.txt" for i in range(3)]

    def reply(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        if any(isinstance(m, ModelResponse) for m in messages[-1:]) or any(
            isinstance(p, ToolCallPart)
            for m in messages
            if isinstance(m, ModelResponse)
            for p in m.parts
        ):
            return _text("done")
        return ModelResponse(
            parts=[
                ToolCallPart(
                    "write_file",
                    {"path": name, "content": "x" * 3000},
                    tool_call_id=f"w{i}",
                )
                for i, name in enumerate(names)
            ]
        )

    rig.script.reply = reply
    rig.turns += 1
    outcome = await rig.runner(agent, _chat("work"), rig.turns)
    assert outcome.ok, outcome.error
    written = [n for n in names if (rig.tree(agent) / n).exists()]
    assert len(written) == 1, written
    total, _count = _usage(rig, agent)
    assert total <= quota[0]
    assert "workspace_quota" in " ".join(rig.returns() + rig.retries())


async def test_remove_path_never_reaches_another_tree(rig: Rig) -> None:
    """AGENTS.md: an absolute path and a traversal into the tree of another
    agent, and a symlink to it, never remove an entry of the other tree.
    A removal of the symlink removes only the link."""
    agent = await rig.agent()
    other = await rig.agent()
    other_tree = rig.tree(other)
    rig.write(other, "knowledge/secret.md", "OTHER_SECRET\n")
    before = sorted(str(p) for p in other_tree.rglob("*"))
    (rig.tree(agent) / "link").symlink_to(other_tree / "knowledge")
    rel = "../../" + other_tree.parent.name + "/tree"
    await rig.turn(
        agent,
        ("remove_path", {"path": f"{other_tree}/knowledge"}),
        ("remove_path", {"path": f"{rel}/knowledge/secret.md"}),
        ("remove_path", {"path": "link/secret.md"}),
        ("remove_path", {"path": "link"}),
    )
    assert sorted(str(p) for p in other_tree.rglob("*")) == before
    assert (other_tree / "knowledge/secret.md").read_text() == "OTHER_SECRET\n"
    assert not (rig.tree(agent) / "link").is_symlink()
    entries = await _entries(rig, agent, "tree.remove_path")
    denied = [e for e in entries if e.decision == "denied"]
    assert [e.reason_code for e in denied] == ["out_of_scope", "out_of_scope"]
    assert await rig.h.audit.entries(other.id) == []


# ------------------------------------------------------------ TASK-171: reads


async def test_a_read_without_a_limit_returns_the_default_lines(rig: Rig) -> None:
    """Short lines, so the line cap binds before the character cap. The
    header names the lines shown and the total, and the note names
    offset and limit."""
    agent = await rig.agent()
    rig.write(agent, "big.txt", "x\n" * 1000)
    await rig.turn(
        agent,
        ("read_file", {"path": "big.txt"}),
        ("read_file", {"path": "big.txt", "offset": 201, "limit": 500}),
        ("read_file", {"path": "big.txt", "offset": 991}),
    )
    first, second, last = rig.returns()
    assert first.startswith("[big.txt | lines 1-100 of 1000 | hash:"), first[:80]
    assert first.count("\tx\n") == DEFAULT_READ_LINES
    assert "Read on with offset=101" in first and "limit" in first
    # An explicit limit goes past the default, up to the caps.
    assert second.startswith("[big.txt | lines 201-700 of 1000 | hash:")
    assert second.count("\tx\n") == 500
    assert last.startswith("[big.txt | lines 991-1000 of 1000 | hash:")
    assert "more lines" not in last


async def test_a_default_read_of_long_lines_stops_at_the_character_cap(
    rig: Rig,
) -> None:
    """TASK-173 with TASK-171: 100 lines of 100 characters are more than
    ``MAX_READ_CHARS``. The read stops on a whole line, the header names the
    lines shown, the note names the next offset and the real cap, and the
    ``read_file`` band of the turn leaves the result as it is."""
    from hagent_app.code.capabilities import TOOL_RESULT_CHARS  # noqa: PLC0415

    agent = await rig.agent()
    wide = "".join(f"{i:04d} " + "y" * 95 + "\n" for i in range(300))
    rig.write(agent, "wide.txt", wide)
    await rig.turn(agent, ("read_file", {"path": "wide.txt"}))
    [text] = rig.returns()
    lines = text.split("\n")
    shown = [line for line in lines if "\t" in line]
    last = len(shown)
    assert last < DEFAULT_READ_LINES
    assert lines[0].startswith(f"[wide.txt | lines 1-{last} of 300 | hash:"), lines[0]
    assert shown[-1].endswith(f"{last - 1:04d} " + "y" * 95)
    assert f"offset={last + 1}," in text
    assert f"stops at {MAX_READ_CHARS:,} characters" in text
    assert "truncated" not in text.lower()
    assert len(text) <= MAX_READ_CHARS < TOOL_RESULT_CHARS


async def test_the_header_keeps_the_hash_for_an_edit(rig: Rig) -> None:
    agent = await rig.agent()
    rig.write(agent, "state/a.txt", "one\n")
    await rig.turn(agent, ("read_file", {"path": "state/a.txt"}))
    [text] = rig.returns()
    digest = text.split("hash:")[1].split("]")[0]
    await rig.turn(
        agent,
        (
            "edit_file",
            {
                "path": "state/a.txt",
                "old_text": "one",
                "new_text": "two",
                "expected_hash": digest,
            },
        ),
    )
    assert (rig.tree(agent) / "state/a.txt").read_text() == "two\n"


def test_read_header_leaves_other_results_alone() -> None:
    for text in (
        "Path not found: x.py",
        "[x.py | 0 lines | hash:abc]\n(empty file)\n",
        "[x.py | 3 lines | hash:abc]\n... (Line 1 is 9,999 characters and "
        "does not fit the read window. Use offset=2 to skip it.)\n",
    ):
        assert read_header(text) == text
    cut = (
        "[x.py | 9 lines]\n     4\ta\n     5\tb\n"
        "... (4 more lines. Use offset=6 to continue reading.)\n"
    )
    out = read_header(cut)
    assert out.startswith("[x.py | lines 4-5 of 9]\n")
    assert "Read on with offset=6" in out


async def test_the_descriptions_say_when_to_use_each_tool(rig: Rig) -> None:
    agent = await rig.agent()
    await rig.turn(agent)
    _messages, info = rig.script.requests[-1]
    tools = {t.name: t for t in info.function_tools}
    read = tools["read_file"]
    assert read.description == READ_FILE_DESCRIPTION
    assert (
        f"{DEFAULT_READ_LINES} lines" in read.description
        and "file_outline" in read.description
    )
    limit = read.parameters_json_schema["properties"]["limit"]["description"]
    assert limit == READ_LIMIT_DESCRIPTION
    assert "defaults to, and is capped at" not in json.dumps(
        read.parameters_json_schema
    )
    search = tools["search_files"].description or ""
    assert search == SEARCH_FILES_DESCRIPTION
    assert "narrower" in search and "smart_search" in search
    assert "every match" not in search
    assert "file_outline" in tools
    assert FILE_READING_GUIDANCE in str(info.instructions)


async def test_file_outline_lists_the_parts_of_a_python_file(rig: Rig) -> None:
    agent = await rig.agent()
    rig.write(
        agent,
        "src/agent/mod.py",
        "import os\n\n\n@dataclass\nclass Box:\n    size: int\n\n"
        "    def grow(self) -> None:\n        self.size += 1\n\n"
        "    async def save(self) -> None:\n        pass\n\n\n"
        "def main() -> None:\n    def inner() -> None:\n        pass\n",
    )
    rig.write(agent, "notes.md", "# Notes\n" + "line\n" * 40)
    rig.write(agent, "broken.py", "def (:\n")
    await rig.turn(
        agent,
        ("file_outline", {"path": "src/agent/mod.py"}),
        ("file_outline", {"path": "notes.md"}),
        ("file_outline", {"path": "broken.py"}),
        ("file_outline", {"path": "missing.py"}),
    )
    py, md, broken, missing = rig.returns()
    assert py.startswith("[src/agent/mod.py | 17 lines | outline]")
    assert "class Box: lines 4-12" in py
    assert "  def grow: lines 8-9" in py
    assert "  async def save: lines 11-12" in py
    assert "def main: lines 15-17" in py
    assert "inner" not in py
    assert md.startswith("[notes.md | 41 lines | no outline; the first 20 lines]")
    assert "     1\t# Notes" in md and "offset=21" in md
    assert broken.startswith("[broken.py | 1 lines | no outline;")
    assert missing == "Path not found: missing.py"
    # A read has no audit row; the outline is a read.
    assert await _entries(rig, agent, "tree.file_outline") == []


def test_an_outline_stays_under_the_tool_output_band() -> None:
    from hagent_app.code.capabilities import TOOL_RESULT_CHARS  # noqa: PLC0415
    from hagent_app.code.outline import CUT_NOTE, outline  # noqa: PLC0415

    source = "".join(f"def f{n}() -> None:\n    pass\n" for n in range(2000))
    text = outline("a.py", source.encode(), MAX_READ_CHARS)
    assert len(text) <= MAX_READ_CHARS < TOOL_RESULT_CHARS
    assert text.endswith(CUT_NOTE)


def test_an_outline_numbers_lines_as_read_file_does() -> None:
    """A form feed and the other separators of ``str.splitlines`` do not
    end a line: the harness splits on newline only."""
    from hagent_app.code.outline import outline  # noqa: PLC0415

    text = outline("f.txt", b"a\x0cb\nc\x1cd\n", MAX_READ_CHARS)
    assert text.startswith("[f.txt | 2 lines | no outline; the first 2 lines]")
    assert "     1\ta\x0cb\n" in text and "     2\tc\x1cd\n" in text
    assert "     3\t" not in text
    py = outline("f.py", b"\x0c\ndef a():\n\x0c\n    pass\n\n\n", MAX_READ_CHARS)
    assert py.startswith("[f.py | 6 lines | outline]")
    assert "def a: lines 2-4" in py


def test_read_header_numbers_lines_as_the_harness_does() -> None:
    # A form feed inside a shown line does not split it.
    text = (
        "[x.py | 9 lines | hash:abc]\n     1\ta\n     2\tb\x0c     7\tz\n"
        "... (7 more lines. Use offset=3 to continue reading.)\n"
    )
    out = read_header(text)
    assert out.startswith("[x.py | lines 1-2 of 9 | hash:abc]\n")
    assert "     2\tb\x0c     7\tz\n" in out


def test_an_outline_of_a_too_deep_python_file_gives_the_head() -> None:
    from hagent_app.code.outline import outline  # noqa: PLC0415

    source = ("x = 1" + "+1" * 200_000 + "\ny = 2\n").encode()
    text = outline("data.py", source, MAX_READ_CHARS)
    assert text.startswith("[data.py | 2 lines | no outline; the first 2 lines]")


def test_an_outline_of_a_python_file_with_a_bom() -> None:
    from hagent_app.code.outline import outline  # noqa: PLC0415

    text = outline("a.py", b"\xef\xbb\xbfdef a():\n    pass\n", MAX_READ_CHARS)
    assert text.startswith("[a.py | 2 lines | outline]")
    assert "def a: lines 1-2" in text


async def test_file_outline_names_the_read_rule_of_a_refused_file(rig: Rig) -> None:
    agent = await rig.agent()
    rig.write(agent, "big.py", "x" * (MAX_READ_BYTES + 1))
    await rig.turn(agent, ("file_outline", {"path": "big.py"}))
    [text] = rig.returns()
    assert text.startswith("Cannot outline big.py: it has more than")


async def test_file_outline_never_reaches_another_tree(rig: Rig) -> None:
    """AGENTS.md: a traversal, an absolute path into the tree of another
    agent and a symlink never give its content; the executor refuses the
    first two as out of scope."""
    agent = await rig.agent()
    other = await rig.agent()
    other_tree = rig.tree(other)
    rig.write(other, "knowledge/secret.py", "def OTHER_SECRET() -> None:\n    pass\n")
    (rig.tree(agent) / "link").symlink_to(other_tree / "knowledge")
    rel = "../../" + other_tree.parent.name + "/tree"
    await rig.turn(
        agent,
        ("file_outline", {"path": f"{rel}/knowledge/secret.py"}),
        ("file_outline", {"path": f"{other_tree}/knowledge/secret.py"}),
        ("file_outline", {"path": "link/secret.py"}),
    )
    assert "OTHER_SECRET" not in json.dumps(rig.returns() + rig.retries())
    entries = await _entries(rig, agent, "tree.file_outline")
    assert [e.reason_code for e in entries if e.decision == "denied"] == [
        "out_of_scope",
        "out_of_scope",
    ]
    assert await rig.h.audit.entries(other.id) == []
