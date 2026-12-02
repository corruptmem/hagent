"""The file and shell tools of a code turn (design-code-first 7.2 point 2,
9.5, 9.6, 11.4 and 19).

The conversation of a code agent gets the harness ``FileSystem`` and
``Shell`` capabilities on the workspace of ``code/repo_workspace.py``. This
module puts the tool executor in front of each of their calls:

- ``GatedToolset`` wraps the toolset of each capability. Each call goes to
  ``ToolExecutor.execute`` with the executor tool of the harness tool
  (``tools/tree_tools.py``): the scope check, the approval check, the
  audit log and the shadow step. The harness tool runs only in the ``run``
  step of the executor. The call counts as a tool call of the turn, and the
  turn reads the current mode before it (``ConversationTools``).
- ``FileSystem`` sees the tree without commands (``RepoWorkspace.
  files_workspace``). So its searches walk the files, and no file tool
  starts a sandbox process.
- ``FileSystem`` marks the protected paths read-only, on top of its default
  patterns (``READ_ONLY_PATTERNS``). Its read results stay under the size
  limit of ``ToolOutputLimits``, so that limit never cuts a read in the
  middle of a line.
- ``RemoveTool`` gives ``remove_path``: the harness has no tool that
  removes a file or a folder, and the conversation needs one to bring a
  full tree back under its limits. It is a function tool behind the same
  gate, with three layers as the harness tools: the read-only patterns
  here, the executor tool ``tree.remove_path`` and ``RepoFiles.remove``.
- ``Shell`` offers ``run_command`` only. Each command is a new sandbox
  process in place on the tree (``code/test_runs.py``, TASK-87). Each of
  its processes ends with it, so background commands have no meaning
  here. Its output stays under the same limit, so the limit never cuts the
  tail that ``Shell`` keeps.

A call that the executor refuses returns the refusal as text to the model.
A ``ModelRetry`` of the harness tool goes back to the model as a retry.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic_ai import Tool as FunctionTool
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.exceptions import ModelRetry
from pydantic_ai.toolsets import FunctionToolset, WrapperToolset
from pydantic_ai_harness.file_system import FileSystem

# The pattern match of the harness ``FileSystem``. It is not exported; the
# remove tool must refuse the same paths as the harness write tools.
from pydantic_ai_harness.file_system._access import first_matching_pattern
from pydantic_ai_harness.shell import Shell

from hagent_app.code.guard import GOAL_PATH, clean_path
from hagent_app.code.repo_workspace import PROTECTED_TOPS, RepoFiles
from hagent_app.code.tree_workspace import tree_path
from hagent_app.repos.brain import APP_OWNED_PATTERNS
from hagent_app.tools.tree_tools import (
    CURRENT,
    FILE_TOOL_NAMES,
    SHELL_TOOL_NAMES,
    HarnessCall,
)

if TYPE_CHECKING:
    from pydantic_ai import RunContext
    from pydantic_ai.toolsets import AbstractToolset, ToolsetTool
    from pydantic_ai.workspaces import Workspace

    from hagent_app.tools.base import ToolResult

# The default read-only patterns of the harness, and the protected paths.
_HARNESS_READ_ONLY: tuple[str, ...] = tuple(FileSystem.read_only_patterns)
READ_ONLY_PATTERNS: tuple[str, ...] = (
    *_HARNESS_READ_ONLY,
    *sorted(PROTECTED_TOPS),
    *(f"{top}/**" for top in sorted(PROTECTED_TOPS)),
    *APP_OWNED_PATTERNS,
)
# The most characters of one file read and of one command output. They stay
# under the band of ``ToolOutputLimits`` in ``code/conversation.py``.
MAX_READ_CHARS = 7_500
MAX_OUTPUT_CHARS = 7_000

# Runs one executor tool for a turn: the name, the arguments.
type GateRun = Callable[[str, Mapping[str, Any]], Awaitable[ToolResult]]
# Writes the goal file for a judged file tool call: the tool name, the
# arguments. Returns the tool result.
type GoalWriter = Callable[[str, Mapping[str, Any]], Awaitable[str]]
GOAL_TOOLS = frozenset({"write_file", "edit_file"})


def refusal_text(result: ToolResult) -> str:
    """The text of a refused or failed call for the model."""
    return f"Error ({result.error_code}): {result.error}"


@dataclass(slots=True)
class Gate:
    """Sends the harness calls of one turn through the tool executor.

    ``execute`` runs one executor tool for the turn (``ConversationTools.
    run_on``). ``tree`` and ``agent_id`` name the working tree of the turn.
    ``runs_left`` gives the sandbox runs that the turn can still make.
    ``quota`` holds the quota in bytes and the most entries of the tree, or
    ``None`` for no room check.
    """

    execute: GateRun
    tree: Path
    agent_id: str
    runs_left: Callable[[], int] = lambda: 0
    quota: tuple[int, int] | None = None

    async def call(
        self,
        name: str,
        arguments: Mapping[str, Any],
        handler: Callable[[], Awaitable[Any]],
    ) -> Any:
        """Run the executor tool ``name``. Its ``run`` step runs
        ``handler``. Return the result of the harness tool, or the text of a
        refusal."""
        call = HarnessCall(
            handler, self.tree, self.agent_id, self.runs_left, quota=self.quota
        )
        token = CURRENT.set(call)
        try:
            result = await self.execute(name, arguments)
        finally:
            CURRENT.reset(token)
        if call.retry is not None:
            raise call.retry
        if result.ok and call.ran:
            return call.value
        return refusal_text(result)


@dataclass
class GatedToolset(WrapperToolset[None]):
    """A harness toolset whose calls go through the tool executor.

    ``names`` maps each harness tool to its executor tool. A harness tool
    without an executor tool fails with ``unknown_tool``. ``workspace``
    replaces the workspace of the run for the wrapped tools, if set.
    """

    gate: Gate | None = None
    names: Mapping[str, str] = field(default_factory=dict)
    workspace: Workspace | None = None
    goal: GoalWriter | None = None

    def _ctx(self, ctx: RunContext[None]) -> RunContext[None]:
        if self.workspace is None:
            return ctx
        return dataclasses.replace(ctx, workspace=self.workspace)

    async def get_tools(self, ctx: RunContext[None]) -> dict[str, ToolsetTool[None]]:
        tools = await self.wrapped.get_tools(self._ctx(ctx))
        return {name: tool for name, tool in tools.items() if name in self.names}

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: RunContext[None],
        tool: ToolsetTool[None],
    ) -> Any:
        gate = self.gate
        if gate is None:
            return f"Error (unavailable): the tool {name} is not available"
        if self.goal is not None and name in GOAL_TOOLS:
            path = tool_args.get("path")
            if isinstance(path, str) and clean_path(path) == GOAL_PATH:
                # The judges of the turn let the call run (TASK-109): the
                # app writes the goal file, never the tool.
                return await self.goal(name, tool_args)
        inner = self._ctx(ctx)
        executor_name = self.names.get(name, f"tree.{name}")

        async def handler() -> Any:
            return await self.wrapped.call_tool(name, tool_args, inner, tool)

        return await gate.call(executor_name, tool_args, handler)


@dataclass
class GatedFileSystem(FileSystem[None]):
    """The harness ``FileSystem`` behind the tool executor, on the tree
    without commands."""

    gate: Gate | None = field(default=None, kw_only=True)
    files: Workspace | None = field(default=None, kw_only=True)
    goal: GoalWriter | None = field(default=None, kw_only=True)

    def get_toolset(self) -> AbstractToolset[None]:  # type: ignore[override]
        return GatedToolset(
            super().get_toolset(),
            gate=self.gate,
            names=FILE_TOOL_NAMES,
            workspace=self.files,
            goal=self.goal,
        )


@dataclass
class GatedShell(Shell[None]):
    """The harness ``Shell`` (``run_command`` only) behind the tool
    executor."""

    gate: Gate | None = field(default=None, kw_only=True)

    def get_toolset(self) -> AbstractToolset[None]:  # type: ignore[override]
        return GatedToolset(
            super().get_toolset(), gate=self.gate, names=SHELL_TOOL_NAMES
        )


REMOVE_TOOL = "remove_path"


async def _remove(files: RepoFiles, path: str) -> str:
    parts = tree_path(path)
    if parts is not None and parts:
        name = "/".join(parts)
        matched = first_matching_pattern(name, READ_ONLY_PATTERNS)
        if matched is not None:
            msg = f"Path {name!r} is protected (matches {matched!r})."
            raise ModelRetry(msg)
    try:
        await files.remove(path)
    except (PermissionError, FileNotFoundError) as err:
        raise ModelRetry(str(err)) from err
    return f"Removed {path}."


@dataclass
class RemoveTool(AbstractCapability[None]):
    """The tool ``remove_path`` behind the tool executor. It removes a file
    or a folder with all its entries from the working tree."""

    gate: Gate | None = None
    files: RepoFiles | None = None

    def get_toolset(self) -> AbstractToolset[None]:
        files = self.files

        async def remove_path(path: str) -> str:
            """Remove a file, or a folder with all its entries, from the
            working tree. Protected paths cannot be removed.

            Args:
                path: The path of the file or the folder, below /repo.
            """
            if files is None:
                msg = "the working tree is not available"
                raise ModelRetry(msg)
            return await _remove(files, path)

        toolset = FunctionToolset[None](
            [FunctionTool(remove_path, takes_ctx=False, name=REMOVE_TOOL)]
        )
        return GatedToolset(
            toolset, gate=self.gate, names={REMOVE_TOOL: "tree.remove_path"}
        )


def remove_tool(gate: Gate, files: RepoFiles) -> RemoveTool:
    """The remove tool of a turn."""
    return RemoveTool(gate=gate, files=files)


def file_system(
    gate: Gate, files: Workspace, goal: GoalWriter | None = None
) -> GatedFileSystem:
    """The file tools of a turn. ``goal`` writes the goal file for a
    judged ``write_file`` or ``edit_file`` call on it (TASK-109)."""
    return GatedFileSystem(
        read_only_patterns=READ_ONLY_PATTERNS,
        max_read_chars=MAX_READ_CHARS,
        gate=gate,
        files=files,
        goal=goal,
    )


def shell(gate: Gate, wall_seconds: float) -> GatedShell:
    """The command tool of a turn: ``run_command`` with the wall time of
    the definition as its default and highest timeout."""
    return GatedShell(
        tools=["run_command"],
        default_timeout=wall_seconds,
        max_output_chars=MAX_OUTPUT_CHARS,
        persist_cwd=False,
        gate=gate,
    )
