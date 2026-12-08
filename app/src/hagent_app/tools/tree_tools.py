"""The executor tools of the file and shell tools of a code turn
(design-code-first 7.2 point 2, 9.5, 9.6, 11.4 and 16).

The conversation of a code agent uses the harness tools ``FileSystem``
(``read_file``, ``write_file``, ``edit_file`` and the others) and ``Shell``
(``run_command``). The harness runs them. Each call also goes through the
tool executor (``code/repo_tools.py``), with one executor tool for each
harness tool here: ``tree.<name>`` and ``shell.run_command``. So each call
gets the scope check, the audit log and the shadow
step, as each other tool call of the conversation.

- **Scope.** ``authorize`` checks the path: it must stay in the working
  tree ``/repo`` of the agent of the turn. The tree comes from the turn,
  never from the arguments. A write, an edit and a new folder must not
  touch a path with a protected part (``protected_file``). A write or an
  edit of a file that exists under ``state/`` must pass ``expected_hash``
  (design-code-first 9.6), so a write fails when the code changed the file
  after the read. ``run_command`` must have a sandbox run left in the turn
  (``runs_per_turn``).
- **Run.** ``run`` calls the harness handler of the call
  (``HarnessCall``). A ``ModelRetry`` of the harness goes back to the model
  as a retry, and the audit row records the error.
- **Room.** A write, an edit and a new folder must fit in the tree quota
  and the most entries of the tree (``workspace_quota``,
  ``workspace_entries``): the limits that the start of the worker applies.
  A path has at most ``MAX_PATH_PARTS`` parts (``path_too_deep``).
- **Remove.** ``tree.remove_path`` removes a file or a folder of the tree
  (``RepoFiles.remove``), so the conversation can bring a full tree back
  under its limits. The harness has no remove tool. The protected paths
  and the read-only patterns of ``FileSystem`` apply to it too.
- **Outline.** ``tree.file_outline`` gives the classes, functions and
  methods of a file with line ranges (TASK-171). The harness has no such
  tool. It reads the tree with the same rules as ``tree.read_file``.
- **Audit.** Each write, edit, new folder, removal and command has an
  audit row. The row holds the path, the size and the SHA-256 of new
  content, not the content (``audit_request``). This is also true for a
  denied call. A read has no row. A denied call has a row.
- **Shadow mode.** The tree is the own repository of the agent, and a
  command has no channel to the app, so each tool runs for real in shadow
  mode (``shadow_action`` ``run``, design-code-first 16).

Only code agents have these tools (``available``). They are not in
``ALL_TOOLS`` and not in ``CODE_TOOL_NAMES``: a pipeline agent never sees
them, and the code of a code agent cannot call them through the client
library. A call outside a turn has no harness handler and fails with
``unavailable``.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import ConfigDict, Field
from pydantic_ai.exceptions import ModelRetry

from hagent_app.code.repo_workspace import (
    BRAIN_REFUSAL,
    MAX_PATH_PARTS,
    protected_part,
    room_error,
)
from hagent_app.code.test_runs import TestRunError
from hagent_app.code.tree_workspace import ROOT, check_file, tree_path
from hagent_app.harness.descriptor import Feature, has
from hagent_app.repos.brain import refuses_agent_write_parts
from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.tools.base import ShadowAction

TREE_GROUP = "tree"
SHELL_GROUP = "shell"
# The folder whose files need ``expected_hash`` (design-code-first 9.6).
STATE_FOLDER = "state"
# The most characters of a command in the audit row.
MAX_AUDIT_COMMAND = 4000
# The most characters of a path, a pattern or a hash in the audit row.
MAX_AUDIT_TEXT = 4096
RETRY = "retry"


@dataclass(slots=True)
class HarnessCall:
    """One harness tool call that waits for the executor.

    ``handler`` runs the harness tool. ``tree`` and ``agent_id`` name the
    working tree of the turn. ``runs_left`` gives the sandbox runs that the
    turn can still make. ``quota`` holds the quota in bytes and the most
    entries of the tree, or ``None`` for no room check. ``value`` is the
    result of the harness tool, and ``retry`` its ``ModelRetry``.
    """

    handler: Callable[[], Awaitable[Any]]
    tree: Path
    agent_id: str
    runs_left: Callable[[], int] = lambda: 0
    quota: tuple[int, int] | None = None
    value: Any = None
    retry: ModelRetry | None = None
    ran: bool = field(default=False)


# The harness call of the current executor call. ``code/repo_tools.py`` sets
# it around ``ToolExecutor.execute``.
CURRENT: ContextVar[HarnessCall | None] = ContextVar(
    "hagent_harness_call", default=None
)


def _current() -> HarnessCall:
    call = CURRENT.get()
    if call is None:
        msg = "only the conversation of a code agent can call this tool"
        raise ToolUnavailableError(msg)
    return call


def _encoded(text: str) -> bytes:
    return text.encode("utf-8", "surrogatepass")


def _sha256(text: str) -> str:
    return hashlib.sha256(_encoded(text)).hexdigest()


def _short(value: Any) -> Any:
    """A text value cut to ``MAX_AUDIT_TEXT`` characters. ``None``, a bool,
    an int and a finite float stay the same. Each other value becomes its
    type name, or its text for an inf or NaN float."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:MAX_AUDIT_TEXT]
    return type(value).__name__


def _text_bytes(value: Any) -> int:
    return len(_encoded(value)) if isinstance(value, str) else 0


class TreeArgs(Args):
    """The arguments of a file tool. The executor checks only the fields of
    the scope check; the harness validates the rest."""

    model_config = ConfigDict(extra="allow", frozen=True)

    path: str | None = None
    expected_hash: str | None = None


class CommandArgs(Args):
    """The arguments of ``run_command``."""

    model_config = ConfigDict(extra="allow", frozen=True)

    command: str
    # inf and NaN are refused here, before the run counts (review 66.8.3 N7).
    timeout_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)


def _extra(args: Args, name: str) -> Any:
    extra = args.model_extra or {}
    return extra.get(name)


class _HarnessTool(Tool):
    """The parts of each tool of this module."""

    harness_name: ClassVar[str]

    def available(self, definition: AgentDefinition) -> bool:
        return has(definition, Feature.REPOSITORY)

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        # The own tree of the agent, and commands without a channel.
        return "run"

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        call = _current()
        call.ran = True
        try:
            call.value = await call.handler()
        except ModelRetry as err:
            call.retry = err
            raise StoreError(RETRY, err.message) from err
        except TestRunError as err:
            # A command that could not start: the stable code reaches the
            # model and the audit row.
            raise StoreError(err.code, err.message) from err
        return {"done": True}


class _TreeTool(_HarnessTool):
    group = TREE_GROUP
    args_model = TreeArgs
    # The path of the call when the model gives none.
    default_path: ClassVar[str | None] = "."
    # True: a write of an existing state/ file needs ``expected_hash``.
    needs_hash: ClassVar[bool] = False

    def _parts(self, args: TreeArgs) -> tuple[str, list[str]]:
        path = args.path if args.path is not None else self.default_path
        if path is None:
            raise ScopeDeniedError("invalid_path", "the call names no path")
        parts = tree_path(path)
        if parts is None:
            raise ScopeDeniedError(
                "out_of_scope",
                f"the path {_short(path)!r} is outside the working tree {ROOT}",
            )
        if len(parts) > MAX_PATH_PARTS:
            raise ScopeDeniedError(
                "path_too_deep",
                f"the path has {len(parts)} parts; the most is {MAX_PATH_PARTS}",
            )
        return path, parts

    def audit_request(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        """The audit form of the call: the path and the hash, never the
        content (review 66.8.3 S1)."""
        return {
            "path": _short(arguments.get("path", self.default_path)),
            "expected_hash": _short(arguments.get("expected_hash")),
        }

    def new_bytes(self, args: TreeArgs) -> int:
        """The most bytes that the change adds to the tree."""
        return 0

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: TreeArgs
    ) -> Prepared:
        call = _current()
        if call.agent_id != ctx.agent.id:
            raise ScopeDeniedError(
                "out_of_scope", "the working tree belongs to another agent"
            )
        path, parts = self._parts(args)
        if self.writes:
            self._check_write(call, path, parts, args)
            if self.adds:
                await self._check_room(call, parts, self.new_bytes(args))
        return Prepared(self.audit_request({**args.model_dump(), "path": path}))

    # True: the change can add bytes and entries to the tree.
    adds: ClassVar[bool] = True

    async def _check_room(
        self, call: HarnessCall, parts: list[str], data_bytes: int
    ) -> None:
        if call.quota is None:
            return
        error = await asyncio.to_thread(
            room_error, call.tree, parts, data_bytes, call.quota
        )
        if error is not None:
            raise ScopeDeniedError(*error)

    def _check_write(
        self, call: HarnessCall, path: str, parts: list[str], args: TreeArgs
    ) -> None:
        if parts and refuses_agent_write_parts(parts):
            raise ScopeDeniedError("protected_file", BRAIN_REFUSAL.format(path=path))
        if not parts or protected_part(parts):
            raise ScopeDeniedError(
                "protected_file",
                f"{path} is a protected file of the operator. Only the "
                "operator changes it.",
            )
        if (
            self.needs_hash
            and parts[0] == STATE_FOLDER
            and len(parts) > 1
            and args.expected_hash is None
            and check_file(call.tree, "/".join(parts)).reason != "it does not exist"
        ):
            raise ScopeDeniedError(
                "expected_hash_required",
                f"{path} is a state file that the code of the agent can change. "
                "Read it first, and pass its hash as expected_hash.",
            )


class ReadFile(_TreeTool):
    name = "tree.read_file"
    harness_name = "read_file"
    description = "Read a file of the working tree (harness read_file)."
    default_path = None


class FileOutline(_TreeTool):
    name = "tree.file_outline"
    harness_name = "file_outline"
    description = (
        "The classes, functions and methods of a file of the working tree, "
        "with line ranges (TASK-171)."
    )
    default_path = None


class ListDirectory(_TreeTool):
    name = "tree.list_directory"
    harness_name = "list_directory"
    description = "List a folder of the working tree (harness list_directory)."


class SearchFiles(_TreeTool):
    name = "tree.search_files"
    harness_name = "search_files"
    description = "Search the file contents of the working tree (harness search_files)."

    def audit_request(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        return {
            **super().audit_request(arguments),
            "pattern": _short(arguments.get("pattern")),
        }


class FindFiles(_TreeTool):
    name = "tree.find_files"
    harness_name = "find_files"
    description = "Find files of the working tree by name (harness find_files)."

    def audit_request(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        return {
            **super().audit_request(arguments),
            "pattern": _short(arguments.get("pattern")),
        }


class FileInfo(_TreeTool):
    name = "tree.file_info"
    harness_name = "file_info"
    description = "Metadata of a file of the working tree (harness file_info)."
    default_path = None


class WriteFile(_TreeTool):
    name = "tree.write_file"
    harness_name = "write_file"
    description = "Write a file of the working tree (harness write_file)."
    default_path = None
    writes = True
    audited = True
    needs_hash = True

    def audit_request(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        content = arguments.get("content")
        text = content if isinstance(content, str) else ""
        return {
            **super().audit_request(arguments),
            "chars": len(text),
            "sha256": _sha256(text),
        }

    def new_bytes(self, args: TreeArgs) -> int:
        return _text_bytes(_extra(args, "content"))


class EditFile(_TreeTool):
    name = "tree.edit_file"
    harness_name = "edit_file"
    description = "Edit a file of the working tree (harness edit_file)."
    default_path = None
    writes = True
    audited = True
    needs_hash = True

    def audit_request(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        replacements = arguments.get("replacements")
        count = len(replacements) if isinstance(replacements, list) else 1
        new_text = arguments.get("new_text")
        data: dict[str, Any] = {
            **super().audit_request(arguments),
            "replacements": count,
        }
        if isinstance(new_text, str):
            data["new_text_sha256"] = _sha256(new_text)
        return data

    def new_bytes(self, args: TreeArgs) -> int:
        total = _text_bytes(_extra(args, "new_text"))
        replacements = _extra(args, "replacements")
        if isinstance(replacements, list):
            for item in replacements:
                if isinstance(item, Mapping):
                    total += _text_bytes(item.get("new_text"))
        return total


class CreateDirectory(_TreeTool):
    name = "tree.create_directory"
    harness_name = "create_directory"
    description = "Make a folder in the working tree (harness create_directory)."
    default_path = None
    writes = True
    audited = True


class RemovePath(_TreeTool):
    name = "tree.remove_path"
    harness_name = "remove_path"
    description = (
        "Remove a file or a folder (with all its entries) of the working "
        "tree. Protected paths cannot be removed."
    )
    default_path = None
    writes = True
    audited = True
    adds = False


class RunCommand(_HarnessTool):
    name = "shell.run_command"
    group = SHELL_GROUP
    harness_name = "run_command"
    description = (
        "Run a command in a new sandbox process in the working tree, in "
        "test mode (harness run_command)."
    )
    args_model = CommandArgs
    writes = True
    audited = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: CommandArgs
    ) -> Prepared:
        call = _current()
        if call.agent_id != ctx.agent.id:
            raise ScopeDeniedError(
                "out_of_scope", "the working tree belongs to another agent"
            )
        if call.runs_left() <= 0:
            raise ScopeDeniedError(
                "sandbox_run_limit", "this turn has used its sandbox runs"
            )
        return Prepared(self.audit_request(args.model_dump()))

    def audit_request(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        command = arguments.get("command")
        return {
            "command": command[:MAX_AUDIT_COMMAND]
            if isinstance(command, str)
            else _short(command),
            "timeout_seconds": _short(arguments.get("timeout_seconds")),
        }


FILE_TOOLS: tuple[_TreeTool, ...] = (
    ReadFile(),
    WriteFile(),
    EditFile(),
    ListDirectory(),
    SearchFiles(),
    FindFiles(),
    CreateDirectory(),
    FileInfo(),
    RemovePath(),
    FileOutline(),
)
SHELL_TOOLS: tuple[_HarnessTool, ...] = (RunCommand(),)
TREE_TOOLS: tuple[Tool, ...] = FILE_TOOLS + SHELL_TOOLS
# The executor tool of each harness tool.
FILE_TOOL_NAMES: dict[str, str] = {t.harness_name: t.name for t in FILE_TOOLS}
SHELL_TOOL_NAMES: dict[str, str] = {t.harness_name: t.name for t in SHELL_TOOLS}
