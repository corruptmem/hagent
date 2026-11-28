"""The executor tools of the file and shell tools of a code turn
(design-code-first 7.2 point 2, 9.5, 9.6, 11.4 and 16).

The conversation of a code agent uses the harness tools ``FileSystem``
(``read_file``, ``write_file``, ``edit_file`` and the others) and ``Shell``
(``run_command``). The harness runs them. Each call also goes through the
tool executor (``code/repo_tools.py``), with one executor tool for each
harness tool here: ``tree.<name>`` and ``shell.run_command``. So each call
gets the scope check, the approval check, the audit log and the shadow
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
- **Audit.** Each write, edit, new folder and command has an audit row.
  The row holds the path, the size and the SHA-256 of new content, not the
  content. A read has no row. A denied call has a row.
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

import hashlib
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import ConfigDict
from pydantic_ai.exceptions import ModelRetry

from hagent_app.code.repo_workspace import protected_part
from hagent_app.code.test_runs import TestRunError
from hagent_app.code.tree_workspace import ROOT, check_file, tree_path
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
RETRY = "retry"


@dataclass(slots=True)
class HarnessCall:
    """One harness tool call that waits for the executor.

    ``handler`` runs the harness tool. ``tree`` and ``agent_id`` name the
    working tree of the turn. ``runs_left`` gives the sandbox runs that the
    turn can still make. ``value`` is the result of the harness tool, and
    ``retry`` its ``ModelRetry``.
    """

    handler: Callable[[], Awaitable[Any]]
    tree: Path
    agent_id: str
    runs_left: Callable[[], int] = lambda: 0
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


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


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
    timeout_seconds: float | None = None


def _extra(args: Args, name: str) -> Any:
    extra = args.model_extra or {}
    return extra.get(name)


class _HarnessTool(Tool):
    """The parts of each tool of this module."""

    harness_name: ClassVar[str]

    def available(self, definition: AgentDefinition) -> bool:
        return definition.kind == "code"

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
                f"the path {path!r} is outside the working tree {ROOT}",
            )
        return path, parts

    def request(self, path: str, args: TreeArgs) -> dict[str, Any]:
        """The audit form of the call."""
        return {"path": path}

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
        return Prepared(self.request(path, args))

    def _check_write(
        self, call: HarnessCall, path: str, parts: list[str], args: TreeArgs
    ) -> None:
        if not parts or protected_part(parts):
            raise ScopeDeniedError(
                "protected_file",
                f"{path} is a protected file of the operator. Write a change "
                "request in requests/ to ask for a change.",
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


class ListDirectory(_TreeTool):
    name = "tree.list_directory"
    harness_name = "list_directory"
    description = "List a folder of the working tree (harness list_directory)."


class SearchFiles(_TreeTool):
    name = "tree.search_files"
    harness_name = "search_files"
    description = "Search the file contents of the working tree (harness search_files)."

    def request(self, path: str, args: TreeArgs) -> dict[str, Any]:
        return {"path": path, "pattern": _extra(args, "pattern")}


class FindFiles(_TreeTool):
    name = "tree.find_files"
    harness_name = "find_files"
    description = "Find files of the working tree by name (harness find_files)."

    def request(self, path: str, args: TreeArgs) -> dict[str, Any]:
        return {"path": path, "pattern": _extra(args, "pattern")}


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

    def request(self, path: str, args: TreeArgs) -> dict[str, Any]:
        content = _extra(args, "content")
        text = content if isinstance(content, str) else ""
        return {
            "path": path,
            "chars": len(text),
            "sha256": _sha256(text),
            "expected_hash": args.expected_hash,
        }


class EditFile(_TreeTool):
    name = "tree.edit_file"
    harness_name = "edit_file"
    description = "Edit a file of the working tree (harness edit_file)."
    default_path = None
    writes = True
    audited = True
    needs_hash = True

    def request(self, path: str, args: TreeArgs) -> dict[str, Any]:
        replacements = _extra(args, "replacements")
        count = len(replacements) if isinstance(replacements, list) else 1
        new_text = _extra(args, "new_text")
        data: dict[str, Any] = {
            "path": path,
            "replacements": count,
            "expected_hash": args.expected_hash,
        }
        if isinstance(new_text, str):
            data["new_text_sha256"] = _sha256(new_text)
        return data


class CreateDirectory(_TreeTool):
    name = "tree.create_directory"
    harness_name = "create_directory"
    description = "Make a folder in the working tree (harness create_directory)."
    default_path = None
    writes = True
    audited = True


class RunCommand(_HarnessTool):
    name = "shell.run_command"
    group = SHELL_GROUP
    harness_name = "run_command"
    description = (
        "Run a command in a new sandbox process on a copy of the working "
        "tree, in test mode (harness run_command)."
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
        return Prepared(
            {
                "command": args.command[:MAX_AUDIT_COMMAND],
                "timeout_seconds": args.timeout_seconds,
            }
        )


FILE_TOOLS: tuple[_TreeTool, ...] = (
    ReadFile(),
    WriteFile(),
    EditFile(),
    ListDirectory(),
    SearchFiles(),
    FindFiles(),
    CreateDirectory(),
    FileInfo(),
)
SHELL_TOOLS: tuple[_HarnessTool, ...] = (RunCommand(),)
TREE_TOOLS: tuple[Tool, ...] = FILE_TOOLS + SHELL_TOOLS
# The executor tool of each harness tool.
FILE_TOOL_NAMES: dict[str, str] = {t.harness_name: t.name for t in FILE_TOOLS}
SHELL_TOOL_NAMES: dict[str, str] = {t.harness_name: t.name for t in SHELL_TOOLS}
