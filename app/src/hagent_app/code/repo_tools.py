"""The file and shell tools of a code turn (design-code-first 7.2 point 2,
9.5, 9.6, 11.4 and 19).

The conversation of a code agent gets the harness ``FileSystem`` and
``Shell`` capabilities on the workspace of ``code/repo_workspace.py``. This
module puts the tool executor in front of each of their calls:

- ``GatedToolset`` wraps the toolset of each capability. Each call goes to
  ``ToolExecutor.execute`` with the executor tool of the harness tool
  (``tools/tree_tools.py``): the scope check, the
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
- ``FileReads`` (TASK-171) gives ``read_file`` a default of
  ``DEFAULT_READ_LINES`` lines. An explicit ``limit`` keeps the cap of the
  harness. The header of a read names the lines shown and the total, and
  the descriptions of ``read_file`` and ``search_files`` say when to use
  each one.
- ``OutlineTool`` gives ``file_outline`` (``code/outline.py``): the
  classes, functions and methods of a file with line ranges. It is a
  function tool behind the same gate (``tree.file_outline``), and it reads
  the tree with the read rules of ``RepoFiles``.
- ``Shell`` offers ``run_command`` only. Each command is a new sandbox
  process in place on the tree (``code/test_runs.py``, TASK-87). Each of
  its processes ends with it, so background commands have no meaning
  here. Its output stays under the same limit, so the limit never cuts the
  tail that ``Shell`` keeps.

A call that the executor refuses returns the refusal as text to the model.
A ``ModelRetry`` of the harness tool goes back to the model as a retry.
"""

from __future__ import annotations

import asyncio
import dataclasses
import re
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

from hagent_app.code.outline import outline
from hagent_app.code.repo_workspace import RepoFiles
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

# The default read-only patterns of the harness, and the app-owned paths.
_HARNESS_READ_ONLY: tuple[str, ...] = tuple(FileSystem.read_only_patterns)
READ_ONLY_PATTERNS: tuple[str, ...] = (*_HARNESS_READ_ONLY, *APP_OWNED_PATTERNS)
# The most characters of one file read and of one command output. They stay
# under the band of ``ToolOutputLimits`` in ``code/conversation.py``.
MAX_READ_CHARS = 7_500
MAX_OUTPUT_CHARS = 7_000
# TASK-171: the lines of a read that gives no limit. An explicit limit can
# go up to the cap of the harness (``MAX_READ_LINES``). MAX_READ_CHARS
# still cuts each read.
DEFAULT_READ_LINES = 100
MAX_READ_LINES: int = FileSystem.max_read_lines
READ_FILE = "read_file"
SEARCH_FILES = "search_files"
OUTLINE_TOOL = "file_outline"
READ_FILE_DESCRIPTION = (
    "Read a text file with line numbers, or view an image, PDF or video. "
    f"Without `limit`, a read returns at most {DEFAULT_READ_LINES} lines. "
    "The header gives the lines shown, the total line count and the hash "
    "of the file. Read only the part that you need: find it with a search "
    f"first, or with `{OUTLINE_TOOL}` for a large file, then pass `offset` "
    "and `limit`."
)
READ_LIMIT_DESCRIPTION = (
    f"The most lines to return. Default {DEFAULT_READ_LINES}; at most "
    f"{MAX_READ_LINES}. A read also stops at {MAX_READ_CHARS:,} characters."
)
SEARCH_FILES_DESCRIPTION = (
    "Search file contents for exact text or a regular expression. It "
    "returns the matches as file:line_number:text, up to a size limit. "
    "When the result is cut, search again with a narrower `path` or "
    "`include_glob`. Use it for exact text: a rename, all call sites, an "
    "exact name or message. "
    "To find where a behaviour is handled, use `smart_search` when you "
    "have it."
)
# The header of a text read of the harness: ``[path | 812 lines | hash:x]``.
_READ_HEADER = re.compile(r"\A\[(?P<label>.*) \| (?P<total>\d+) lines(?P<rest>.*)\]\n")
_NUMBERED = re.compile(r" *(\d+)\t")
_MORE = re.compile(
    r"\.\.\. \((?P<more>\d+) more lines\. Use offset=(?P<next>\d+) to continue "
    r"reading\.\)\n\Z"
)

# Runs one executor tool for a turn: the name, the arguments.
type GateRun = Callable[[str, Mapping[str, Any]], Awaitable[ToolResult]]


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
        inner = self._ctx(ctx)
        executor_name = self.names.get(name, f"tree.{name}")

        async def handler() -> Any:
            return await self.wrapped.call_tool(name, tool_args, inner, tool)

        return await gate.call(executor_name, tool_args, handler)


def read_header(text: str) -> str:
    """The text of a ``read_file`` result with a header that names the
    lines shown: ``[path | lines 1-200 of 812 | hash:x]``, and a
    continuation note that names ``offset`` and ``limit``. A result of
    another form (no lines shown, a binary file, an error) stays the
    same."""
    head = _READ_HEADER.match(text)
    if head is None:
        return text
    # Split on "\n" only, as the harness numbers the lines.
    body = text[head.end() :].split("\n")
    body = [line + "\n" for line in body[:-1]] + ([body[-1]] if body[-1] else [])
    more = _MORE.match(body[-1]) if body else None
    numbered = [_NUMBERED.match(line) for line in (body[:-1] if more else body)]
    if not numbered or numbered[0] is None or numbered[-1] is None:
        return text
    first, last = numbered[0].group(1), numbered[-1].group(1)
    out = f"[{head['label']} | lines {first}-{last} of {head['total']}{head['rest']}]\n"
    if more:
        body[-1] = (
            f"... ({more['more']} more lines. Read on with offset={more['next']}, "
            f"or read the part that you need with offset and limit (a read "
            f"stops at {MAX_READ_CHARS:,} characters).)\n"
        )
    return out + "".join(body)


def _described(
    tool: ToolsetTool[None], description: str, limit: str | None = None
) -> ToolsetTool[None]:
    tool_def = tool.tool_def
    schema = tool_def.parameters_json_schema
    if limit is not None and "limit" in schema.get("properties", {}):
        properties = dict(schema["properties"])
        properties["limit"] = {**properties["limit"], "description": limit}
        schema = {**schema, "properties": properties}
    return dataclasses.replace(
        tool,
        tool_def=dataclasses.replace(
            tool_def, description=description, parameters_json_schema=schema
        ),
    )


@dataclass
class FileReads(WrapperToolset[None]):
    """The read rules of TASK-171 on the harness file tools: a default
    limit of ``read_file``, its header with the lines shown, and the
    descriptions of ``read_file`` and ``search_files``."""

    async def get_tools(self, ctx: RunContext[None]) -> dict[str, ToolsetTool[None]]:
        tools = dict(await self.wrapped.get_tools(ctx))
        if READ_FILE in tools:
            tools[READ_FILE] = _described(
                tools[READ_FILE], READ_FILE_DESCRIPTION, READ_LIMIT_DESCRIPTION
            )
        if SEARCH_FILES in tools:
            tools[SEARCH_FILES] = _described(
                tools[SEARCH_FILES], SEARCH_FILES_DESCRIPTION
            )
        return tools

    async def call_tool(
        self,
        name: str,
        tool_args: dict[str, Any],
        ctx: RunContext[None],
        tool: ToolsetTool[None],
    ) -> Any:
        if name != READ_FILE:
            return await self.wrapped.call_tool(name, tool_args, ctx, tool)
        if tool_args.get("limit") is None:
            tool_args = {**tool_args, "limit": DEFAULT_READ_LINES}
        result = await self.wrapped.call_tool(name, tool_args, ctx, tool)
        return read_header(result) if isinstance(result, str) else result


@dataclass
class GatedFileSystem(FileSystem[None]):
    """The harness ``FileSystem`` behind the tool executor, on the tree
    without commands, with the read rules of ``FileReads``."""

    gate: Gate | None = field(default=None, kw_only=True)
    files: Workspace | None = field(default=None, kw_only=True)

    # ty: the gate wraps the upstream toolset, so the return type is wider.
    def get_toolset(self) -> AbstractToolset[None]:  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        return GatedToolset(
            FileReads(super().get_toolset()),
            gate=self.gate,
            names=FILE_TOOL_NAMES,
            workspace=self.files,
        )


@dataclass
class GatedShell(Shell[None]):
    """The harness ``Shell`` (``run_command`` only) behind the tool
    executor. ``commands``, if set, replaces the workspace of the run: the
    workspace whose runner frames the output for the model (TASK-206)."""

    gate: Gate | None = field(default=None, kw_only=True)
    commands: Workspace | None = field(default=None, kw_only=True)

    # ty: the gate wraps the upstream toolset, so the return type is wider.
    def get_toolset(self) -> AbstractToolset[None]:  # type: ignore[override]  # ty: ignore[incompatible-method-override]
        return GatedToolset(
            super().get_toolset(),
            gate=self.gate,
            names=SHELL_TOOL_NAMES,
            workspace=self.commands,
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


async def _outline(files: RepoFiles, path: str) -> str:
    try:
        data = await files.read_bytes(path)
    except FileNotFoundError, IsADirectoryError, NotADirectoryError:
        reason = (await files.check(path)).reason
        if reason is None or reason == "it does not exist":
            return f"Path not found: {path}"
        return f"Cannot outline {path}: {reason}."
    except PermissionError as err:
        raise ModelRetry(str(err)) from err
    # ast.parse of a large file takes up to a second: keep it off the loop.
    return await asyncio.to_thread(outline, path, data, MAX_READ_CHARS)


@dataclass
class OutlineTool(AbstractCapability[None]):
    """The tool ``file_outline`` behind the tool executor (TASK-171)."""

    gate: Gate | None = None
    files: RepoFiles | None = None

    def get_toolset(self) -> AbstractToolset[None]:
        files = self.files

        async def file_outline(path: str) -> str:
            """The outline of a file: the classes, functions and methods of a
            Python file, each with its line range. Another file gives its
            line count and its first lines. Call it before you read a large
            file, then read only the part that you need with read_file
            offset and limit.

            Args:
                path: The path of the file, below /repo.
            """
            if files is None:
                msg = "the working tree is not available"
                raise ModelRetry(msg)
            return await _outline(files, path)

        toolset = FunctionToolset[None](
            [FunctionTool(file_outline, takes_ctx=False, name=OUTLINE_TOOL)]
        )
        return GatedToolset(
            toolset, gate=self.gate, names={OUTLINE_TOOL: "tree.file_outline"}
        )


def outline_tool(gate: Gate, files: RepoFiles) -> OutlineTool:
    """The outline tool of a turn."""
    return OutlineTool(gate=gate, files=files)


def remove_tool(gate: Gate, files: RepoFiles) -> RemoveTool:
    """The remove tool of a turn."""
    return RemoveTool(gate=gate, files=files)


def file_system(gate: Gate, files: Workspace) -> GatedFileSystem:
    """The file tools of a turn."""
    return GatedFileSystem(
        read_only_patterns=READ_ONLY_PATTERNS,
        max_read_chars=MAX_READ_CHARS,
        gate=gate,
        files=files,
    )


def shell(
    gate: Gate, wall_seconds: float, commands: Workspace | None = None
) -> GatedShell:
    """The command tool of a turn: ``run_command`` with the wall time of
    the definition as its default and highest timeout. ``commands`` is the
    workspace of its commands (``GatedShell``)."""
    return GatedShell(
        tools=["run_command"],
        default_timeout=wall_seconds,
        max_output_chars=MAX_OUTPUT_CHARS,
        persist_cwd=False,
        gate=gate,
        commands=commands,
    )
