"""TASK-206: ``smart_search`` of a code turn on the production stack.

The harness ``SmartSearch`` lists files with ``rg`` through the workspace of
the turn (``RepoWorkspace``). Each ``rg`` command runs in a new sandbox
process (``TestRunner.command``). The harness reads the exit status of
``rg`` from the last line of the stderr. The workspace must give the raw
stderr: a ``hagent_data`` frame or an app note after that line makes each
search fail with ``ripgrep failed: ... __harness_rg_status=0``.

The turn tests run a real sandbox (bwrap) and skip where bwrap cannot run.
The runner tests one layer down need no sandbox.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import shutil
import subprocess
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from hagent_app.agents.models import Agent
from hagent_app.code import test_runs
from hagent_app.code.conversation import (
    ConversationParts,
    ConversationRunner,
    FileToolParts,
)
from hagent_app.code.history import history_store
from hagent_app.code.repo_workspace import RepoCommands
from hagent_app.code.test_runs import RAW_OUTPUT_KB, TestRunner, TestRunParts
from hagent_app.repos.service import RepoService
from hagent_app.sandbox.service import (
    Sandbox,
    SandboxUnavailableError,
    effective_limits,
)
from hagent_app.workspace.files import WorkspaceError as FilesError
from helpers.code import PLAIN_CAPABILITIES, worker_runtime
from helpers.sandbox import open_to_others
from helpers.tools import Harness, harness
from pydantic_ai.exceptions import ModelRetry
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo
from pydantic_ai.workspaces import CommandResult, Workspace, WorkspaceError
from pydantic_ai_harness.smart_search._chunks import list_files
from test_code_conversation import OPERATOR, FakeRuntime, Script, _chat, _text

# The marker of the snippets that the judge finds relevant.
MARKER = "comfort band lower bound"

COMFORT = f'''\
def below_band(predicted: float, lower: float) -> bool:
    """True if the predicted temperature is below the {MARKER}."""
    return predicted < lower
'''

OTHER = "def unrelated() -> int:\n    return 1\n"

QUERY = "compare the predicted temperature to the comfort band lower bound"


def _judge_or_turn(steps: list[tuple[str, dict[str, Any]]]) -> Any:
    """A reply for the chat model and for the judge of ``smart_search``.

    A judge request has an output tool: the judge scores a snippet 1 if it
    holds ``MARKER``, else 0. A chat request makes the calls ``steps`` one
    after the other, then ends."""

    def reply(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if info.output_tools:
            text = "".join(
                str(p.content)
                for m in messages
                if isinstance(m, ModelRequest)
                for p in m.parts
                if isinstance(p, UserPromptPart)
            )
            score = 1.0 if MARKER in text else 0.0
            args = {"entity": score, "operation": score}
            return ModelResponse(
                parts=[ToolCallPart(info.output_tools[0].name, args, tool_call_id="j")]
            )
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
class SearchRig:
    h: Harness
    repos: RepoService
    script: Script
    runner: ConversationRunner
    tests: TestRunner
    sandbox: Sandbox
    turns: int = 0
    reply: str | None = None
    seen: list[str] = field(default_factory=list)

    async def agent(self) -> Agent:
        capabilities = {**PLAIN_CAPABILITIES, "smart_search": True}
        agent = await self.h.agent(
            kind="code", operator_instructions=OPERATOR, capabilities=capabilities
        )
        await self.repos.sync(agent.id)
        return agent

    def write(self, agent: Agent, path: str, text: str) -> None:
        target = self.repos.paths(agent.id).tree / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    async def search(self, agent: Agent, **args: Any) -> str:
        """The result of one ``smart_search`` call in a new turn: the tool
        return or the retry prompt."""
        self.script.reply = _judge_or_turn([("smart_search", args)])
        self.turns += 1
        outcome = await self.runner(agent, _chat("search"), self.turns)
        assert outcome.ok, outcome.error
        self.reply = outcome.reply
        chat = [
            messages for messages, info in self.script.requests if not info.output_tools
        ]
        for m in chat[-1]:
            if not isinstance(m, ModelRequest):
                continue
            for p in m.parts:
                if isinstance(p, ToolReturnPart) and p.tool_name == "smart_search":
                    content = p.content
                    return (
                        content
                        if isinstance(content, str)
                        else json.dumps(p.model_response_object())
                    )
                if isinstance(p, RetryPromptPart) and p.tool_name == "smart_search":
                    return p.model_response()
        msg = "no smart_search result in the turn"
        raise AssertionError(msg)


async def _sandbox(base: Path) -> Sandbox:
    open_to_others(base)
    sandbox = Sandbox(
        None, base / "data", worker_runtime(base / "sbx"), allow_same_uid=True
    )
    status = await sandbox.probe()
    if not status.available:
        pytest.skip(f"bwrap cannot run on this host: {status.reason}")
    return sandbox


@asynccontextmanager
async def _search_rig(
    tmp_path: Path, runs_per_turn: int | None = None
) -> AsyncIterator[SearchRig]:
    """A conversation runner with the real ``TestRunner`` on a real
    sandbox: the production path of a ``smart_search`` command."""
    if shutil.which("git") is None:
        pytest.skip("needs git")
    sandbox = await _sandbox(tmp_path)
    async with harness(tmp_path) as h:
        h.agents._code_agents = lambda: True
        repos = RepoService(h.db, tmp_path / "agents")
        build = tmp_path / "build"
        build.mkdir()
        open_to_others(build)

        def limits_for(definition: Any) -> Any:
            limits = effective_limits(definition, {})
            if runs_per_turn is None:
                return limits
            return dataclasses.replace(limits, runs_per_turn=runs_per_turn)

        tests = TestRunner(
            TestRunParts(
                sandbox=lambda: sandbox,
                repos=lambda: repos,
                build=lambda _a: build,
                limits_for=limits_for,
                quota=lambda _d: (16 * 1024 * 1024, 2000),
            )
        )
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
                files=FileToolParts(tests=lambda: tests),
            )
        )
        yield SearchRig(h, repos, script, runner, tests, sandbox)


@pytest.fixture
async def search_rig(tmp_path: Path) -> AsyncIterator[SearchRig]:
    async with _search_rig(tmp_path) as rig:
        yield rig


# ------------------------------------------------------------ the turn


async def test_smart_search_finds_code_in_the_tree(search_rig: SearchRig) -> None:
    """AC1: a natural-language query gives the ranked snippet."""
    agent = await search_rig.agent()
    search_rig.write(agent, "src/agent/comfort.py", COMFORT)
    result = await search_rig.search(agent, query=QUERY, directory="src", limit=6)
    assert "ripgrep failed" not in result
    assert "src/agent/comfort.py" in result
    assert "below_band" in result


async def test_smart_search_with_no_match_gives_an_empty_result(
    search_rig: SearchRig,
) -> None:
    """AC2: no relevant snippet is an empty result, not a failure. The
    judge sees the snippets of a file and finds none relevant."""
    agent = await search_rig.agent()
    search_rig.write(
        agent, "src/agent/other.py", "def unrelated() -> int:\n    return 1\n"
    )
    result = await search_rig.search(agent, query=QUERY, directory="src")
    assert "ripgrep failed" not in result
    assert '"matches": []' in result or '"matches":[]' in result
    judged = [info for _m, info in search_rig.script.requests if info.output_tools]
    assert judged, "the judge saw no snippet"


async def test_smart_search_of_a_bad_directory_says_so(search_rig: SearchRig) -> None:
    """AC2: a directory that does not exist gives a clear message. The
    harness checks the directory before ``rg`` runs, so this case passed
    before TASK-206 too."""
    agent = await search_rig.agent()
    result = await search_rig.search(agent, query=QUERY, directory="no-such-dir")
    assert "__harness_rg_status" not in result
    assert "no-such-dir" in result


async def test_smart_search_with_a_bad_glob_gives_the_rg_error(
    search_rig: SearchRig,
) -> None:
    """AC2: a real ``rg`` error (a glob that does not parse) gives the error
    of ``rg``, without the status line of the harness."""
    agent = await search_rig.agent()
    search_rig.write(agent, "src/agent/comfort.py", COMFORT)
    result = await search_rig.search(agent, query=QUERY, directory="src", glob="a{b")
    assert "ripgrep failed" in result
    assert "glob" in result
    assert "__harness_rg_status" not in result
    assert "hagent_data" not in result


async def test_smart_search_past_the_run_limit_is_a_failed_call(
    tmp_path: Path,
) -> None:
    """A search past ``runs_per_turn`` fails the call with the code of the
    limit. The turn goes on. A search with a glob makes two runs."""
    async with _search_rig(tmp_path, runs_per_turn=1) as rig:
        agent = await rig.agent()
        rig.write(agent, "src/agent/comfort.py", COMFORT)
        result = await rig.search(agent, query=QUERY, directory="src", glob="*.py")
        assert "sandbox_run_limit" in result
        # The model got the failed call and ended the turn with its text.
        assert rig.reply == "done"


async def test_smart_search_at_the_output_limit_tells_the_model_to_narrow(
    search_rig: SearchRig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A search run that stops at the output limit fails the call. The
    message names the limit and tells the model to narrow ``directory``.
    The harness does not read the cut listing as a full one. The turn goes
    on. The search run has the raw output limit, not ``output_kb``."""
    agent = await search_rig.agent()
    search_rig.write(agent, "src/agent/comfort.py", COMFORT)
    real = search_rig.sandbox.run_in_tree
    seen: list[Any] = []

    async def at_limit(
        agent_id: str, tree: Path, limits: Any, script: str, **kw: Any
    ) -> dict[str, Any]:
        seen.append(limits)
        data = await real(agent_id, tree, limits, script, **kw)
        return {**data, "limit": "output"}

    monkeypatch.setattr(search_rig.sandbox, "run_in_tree", at_limit)
    result = await search_rig.search(agent, query=QUERY, directory="src")
    assert "sandbox limit output" in result
    assert "`directory`" in result
    assert "comfort.py" not in result
    assert [limits.output_kb for limits in seen] == [RAW_OUTPUT_KB]
    assert search_rig.reply == "done"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (FilesError("workspace_quota", "the tree is over quota"), "workspace_quota"),
        (SandboxUnavailableError("bwrap is missing"), "unavailable"),
    ],
)
async def test_smart_search_that_cannot_start_names_the_code(
    search_rig: SearchRig,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    code: str,
) -> None:
    """A sandbox error that is not a ``TestRunError`` (the tree quota, a
    missing sandbox) fails the call with its code. The turn goes on."""
    agent = await search_rig.agent()
    search_rig.write(agent, "src/agent/comfort.py", COMFORT)

    async def refuse(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise error

    monkeypatch.setattr(search_rig.sandbox, "run_in_tree", refuse)
    result = await search_rig.search(agent, query=QUERY, directory="src")
    assert f"could not start ({code})" in result
    assert search_rig.reply == "done"


# ------------------------------------------------------------ one layer down
#
# The workspace backend of a turn (``RepoCommands``) with the real
# ``TestRunner``, on a sandbox stand-in that runs the command with bash on
# the host. No bwrap and no root.


@dataclass
class HostSandbox:
    """A sandbox stand-in: it runs the bash command in the tree on the host
    and reports one created file, so that the runner has a note to add."""

    runs: int = 0
    limit: str | None = None
    notes: list[str] = field(default_factory=list)
    limits: list[Any] = field(default_factory=list)

    def require_available(self) -> None:
        return None

    def runs_in(self, _invocation_id: str | None) -> int:
        return self.runs

    def count_run(self, _invocation_id: str | None) -> None:
        self.runs += 1

    async def run_in_tree(
        self, _agent_id: str, tree: Path, limits: Any, script: str, **_kw: Any
    ) -> dict[str, Any]:
        self.limits.append(limits)
        done = await asyncio.to_thread(
            subprocess.run,
            ["bash", "-c", script],
            cwd=tree,
            capture_output=True,
            text=True,
            check=False,
        )
        return {
            "exit_code": done.returncode,
            "stdout": done.stdout,
            "stderr": done.stderr,
            "limit": self.limit,
            "notes": list(self.notes),
            "changed": {"created": [{"path": "made.txt", "kind": "file"}]},
        }


@asynccontextmanager
async def _host_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[TestRunner, Agent, Path, HostSandbox]]:
    if shutil.which("git") is None:
        pytest.skip("needs git")
    if shutil.which("rg") is None:
        pytest.skip("needs rg")
    # The command as it is: the stand-in has no /repo and no /env.
    monkeypatch.setattr(test_runs, "script_of_test_run", lambda c, _i: c)
    async with harness(tmp_path) as h:
        h.agents._code_agents = lambda: True
        repos = RepoService(h.db, tmp_path / "agents")
        agent = await h.agent(
            kind="code", operator_instructions=OPERATOR, capabilities=PLAIN_CAPABILITIES
        )
        await repos.sync(agent.id)
        build = tmp_path / "build"
        build.mkdir()
        sandbox = HostSandbox()
        runner = TestRunner(
            TestRunParts(
                sandbox=lambda: sandbox,  # type: ignore[arg-type, return-value]
                repos=lambda: repos,
                build=lambda _a: build,
                limits_for=lambda d: effective_limits(d, {}),
                quota=lambda _d: (16 * 1024 * 1024, 2000),
            )
        )
        tree = repos.paths(agent.id).tree
        (tree / "src/agent/comfort.py").write_text(COMFORT)
        yield runner, agent, tree, sandbox


def _workspace(runner: TestRunner, agent: Agent, tree: Path, *, raw: bool) -> Workspace:
    async def commands(
        script: str,
        timeout: float | None,  # noqa: ASYNC109 - the harness protocol
        env: Mapping[str, str] | None,
    ) -> CommandResult:
        async def handler(*_a: Any) -> Any:
            return None

        return await runner.command(
            agent,
            script,
            invocation_id="turn-1",
            timeout=timeout,
            env=env,
            channel=None if raw else handler,
            raw=raw,
        )

    return Workspace(RepoCommands(tree, agent.id, commands=commands))


async def test_a_raw_command_keeps_the_rg_status_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The raw runner gives the stderr as ``rg`` and the harness wrote it:
    the status line is the last line, with no frame and no note. The file
    listing of ``smart_search`` works on it."""
    async with _host_runner(tmp_path, monkeypatch) as (runner, agent, tree, _sandbox):
        result = await runner.command(
            agent,
            "echo out; echo __harness_rg_status=0 >&2",
            invocation_id="turn-1",
            raw=True,
        )
        assert result.stdout == "out\n"
        assert result.stderr == "__harness_rg_status=0\n"
        workspace = _workspace(runner, agent, tree, raw=True)
        paths, unreadable = await list_files(workspace, str(tree / "src"), None)
        assert "agent/comfort.py" in paths
        assert unreadable == []


async def test_the_shell_runner_frames_its_output_for_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The framed runner of ``Shell`` keeps its frames and notes. The
    harness cannot read ``rg`` through it: this is the live failure of
    TASK-206, so a harness tool must never get this runner."""
    async with _host_runner(tmp_path, monkeypatch) as (runner, agent, tree, _sandbox):
        workspace = _workspace(runner, agent, tree, raw=False)
        result = await workspace.run(["sh", "-c", "echo out; echo err >&2"])
        assert result.stdout.startswith("<hagent_data")
        assert "created made.txt" in result.stderr
        with pytest.raises(ModelRetry, match="__harness_rg_status=0"):
            await list_files(workspace, str(tree / "src"), None)


async def test_a_raw_run_has_the_raw_output_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A raw run gets ``RAW_OUTPUT_KB``, so the file listing of a large
    tree fits. A framed run keeps ``output_kb`` of the definition."""
    async with _host_runner(tmp_path, monkeypatch) as (runner, agent, tree, sandbox):
        for raw in (True, False):
            workspace = _workspace(runner, agent, tree, raw=raw)
            await workspace.run(["true"])
        default = effective_limits(agent.definition, {}).output_kb
        assert default < RAW_OUTPUT_KB
        assert [limits.output_kb for limits in sandbox.limits] == [
            RAW_OUTPUT_KB,
            default,
        ]


@pytest.mark.parametrize(
    ("limit", "notes", "expected"),
    [
        ("output", [], "Set `directory` to a smaller folder"),
        (
            "memory",
            ["limit memory: the processes of the run used more than 512 MiB"],
            "limit memory (limit memory: the processes",
        ),
        ("workspace_quota", ["the tree is over its quota"], "limit workspace_quota"),
    ],
)
async def test_a_raw_run_at_a_limit_fails_the_search_with_the_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
    notes: list[str],
    expected: str,
) -> None:
    """A raw run that stops at a sandbox limit other than the wall time is
    a ``WorkspaceError`` that names the limit. The listing of the search is
    not read: it can be cut, with the status line still in it."""
    async with _host_runner(tmp_path, monkeypatch) as (runner, agent, tree, sandbox):
        sandbox.limit = limit
        sandbox.notes = notes
        workspace = _workspace(runner, agent, tree, raw=True)
        with pytest.raises(WorkspaceError) as caught:
            await list_files(workspace, str(tree / "src"), None)
        message = str(caught.value)
        assert f"the command stopped at the sandbox limit {limit}" in message
        assert expected in message
        assert "comfort.py" not in message
