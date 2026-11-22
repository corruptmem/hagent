"""The ``workspace`` tool group (design section 13.5).

The scope is the agent's own workspace. The workspace comes from the
invocation agent, never from the arguments. Each path passes
``check_path`` in the argument model, so an absolute path or a ``..`` part
fails before ``authorize``. The file operations in ``workspace/files.py``
refuse a symlink anywhere on the path.

``workspace.save_to_store`` writes to a knowledge store. It needs a
``read_write`` attachment, like ``knowledge.write``, and the knowledge
tool group. Approval rules for ``knowledge`` and ``knowledge.write`` also
apply to it (``approval_refs``).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import Field

from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.store_tools import PathArg, StoreIdArg, _attachment
from hagent_app.workspace.files import (
    DEFAULT_READ_BYTES,
    MAX_READ_BYTES,
    WorkspaceError,
)
from hagent_app.workspace.output import WorkspacePath, check_target, workspace_of

# The most characters that one store write takes (``knowledge.write``).
MAX_STORE_CHARS = 200_000


class _WorkspaceTool(Tool):
    group = "workspace"


class WorkspaceListArgs(Args):
    """Arguments of ``workspace.list``."""


class WorkspaceList(_WorkspaceTool):
    """List the files in the agent's workspace."""

    name = "workspace.list"
    description = (
        "List the files in your workspace with their size and time, the "
        "used bytes and the quota."
    )
    args_model = WorkspaceListArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: WorkspaceListArgs
    ) -> Prepared:
        return Prepared({}, None)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await workspace_of(ctx, env).listing()


class WorkspaceReadArgs(Args):
    """Arguments of ``workspace.read``."""

    path: WorkspacePath
    offset: Annotated[int, Field(ge=0)] = 0
    max_bytes: Annotated[int, Field(ge=1, le=MAX_READ_BYTES)] = DEFAULT_READ_BYTES


class WorkspaceRead(_WorkspaceTool):
    """Read part of a workspace file."""

    name = "workspace.read"
    description = (
        f"Read a workspace file from 'offset', at most 'max_bytes' bytes "
        f"(default {DEFAULT_READ_BYTES}). A clipped read ends at a line break "
        "and gives next_offset for the next part."
    )
    args_model = WorkspaceReadArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: WorkspaceReadArgs
    ) -> Prepared:
        await check_target(ctx, env, args.path, must_exist=True)
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: WorkspaceReadArgs = prepared.payload
        return await workspace_of(ctx, env).read(args.path, args.offset, args.max_bytes)


class WorkspaceDeleteArgs(Args):
    """Arguments of ``workspace.delete``."""

    path: WorkspacePath


class WorkspaceDelete(_WorkspaceTool):
    """Delete a file or a folder in the workspace."""

    name = "workspace.delete"
    description = "Delete a file, or a folder with its content, in your workspace."
    args_model = WorkspaceDeleteArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: WorkspaceDeleteArgs
    ) -> Prepared:
        await check_target(ctx, env, args.path, must_exist=True)
        return Prepared(args.model_dump(), args.path)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await workspace_of(ctx, env).delete(prepared.payload)


class WorkspaceCopyArgs(Args):
    """Arguments of ``workspace.copy``."""

    source: WorkspacePath
    destination: WorkspacePath


class WorkspaceCopy(_WorkspaceTool):
    """Copy a file inside the workspace."""

    name = "workspace.copy"
    description = (
        "Copy a file to another path in your workspace. It replaces a file "
        "at the destination. The quota applies."
    )
    args_model = WorkspaceCopyArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: WorkspaceCopyArgs
    ) -> Prepared:
        if args.source == args.destination:
            raise ScopeDeniedError(
                "invalid_arguments", "the source and the destination are the same"
            )
        await check_target(ctx, env, args.source, must_exist=True)
        await check_target(ctx, env, args.destination)
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: WorkspaceCopyArgs = prepared.payload
        return await workspace_of(ctx, env).copy(args.source, args.destination)


class SaveToStoreArgs(Args):
    """Arguments of ``workspace.save_to_store``."""

    path: WorkspacePath
    store_id: StoreIdArg
    store_path: PathArg
    mode: Literal["create", "append"] = "create"
    base_version: Annotated[int, Field(ge=0)] | None = None


class WorkspaceSaveToStore(_WorkspaceTool):
    """Save a workspace text file to a ``read_write`` knowledge store."""

    name = "workspace.save_to_store"
    description = (
        "Save a workspace text file (UTF-8, at most 200000 characters) as a "
        "file in a knowledge store that you can write: create a new file, or "
        "append to a file. Needs the knowledge tool group."
    )
    args_model = SaveToStoreArgs
    writes = True
    approval_refs = ("knowledge", "knowledge.write")

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SaveToStoreArgs
    ) -> Prepared:
        if not ctx.definition.tools.knowledge:
            raise ScopeDeniedError(
                "tool_off", "the definition does not turn on the knowledge tool group"
            )
        _attachment(ctx, args.store_id, write=True)
        await check_target(ctx, env, args.path, must_exist=True)
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: SaveToStoreArgs = prepared.payload
        if env.knowledge is None:
            msg = "knowledge stores are not available yet"
            raise ToolUnavailableError(msg)
        data = await workspace_of(ctx, env).read_all(args.path, MAX_STORE_CHARS * 4)
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as err:
            raise WorkspaceError(
                "not_text", "the file is not UTF-8 text; a store holds text files"
            ) from err
        if len(text) > MAX_STORE_CHARS:
            raise WorkspaceError(
                "too_large",
                f"the file has {len(text)} characters; a store write takes at "
                f"most {MAX_STORE_CHARS}",
            )
        result = await env.knowledge.write(
            args.store_id,
            args.store_path,
            args.mode,
            text,
            old_text=None,
            base_version=args.base_version,
            actor_agent_id=ctx.agent.id,
        )
        return {"saved": args.path, "store_id": args.store_id, **result}


WORKSPACE_TOOLS: tuple[Tool, ...] = (
    WorkspaceList(),
    WorkspaceRead(),
    WorkspaceDelete(),
    WorkspaceCopy(),
    WorkspaceSaveToStore(),
)
