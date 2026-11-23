"""The ``workspace`` tool group (design section 13.5).

The scope is the agent's own workspace. The workspace comes from the
invocation agent, never from the arguments. Each path passes
``check_path`` in the argument model, so an absolute path or a ``..`` part
fails before ``authorize``. The file operations in ``workspace/files.py``
refuse a symlink anywhere on the path.

``workspace.save_to_store`` writes to a knowledge store. It needs a
``read_write`` attachment, like ``knowledge.write``, and the knowledge
tool group. Approval rules for ``knowledge`` and ``knowledge.write`` also
apply to it (``approval_refs``). ``authorize`` reads the file, and ``run``
writes that text, so the store receives the content that the approver
accepted. The approval request holds the SHA-256 and the size of the
content. If the file changes during the approval, the call fails with
``approval_stale``.
"""

from __future__ import annotations

import hashlib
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
    MAX_QUOTA_BYTES,
    MAX_READ_BYTES,
    AgentWorkspace,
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
    offset: Annotated[int, Field(ge=0, le=MAX_QUOTA_BYTES)] = 0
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
        await check_target(ctx, env, args.path, must_exist=True, readable=True)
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


class WorkspaceClearArgs(Args):
    """Arguments of ``workspace.clear``."""


class WorkspaceClear(_WorkspaceTool):
    """Delete every entry of the workspace.

    An agent uses it after a sandbox run passed the quota or the entry
    limit, when one ``workspace.delete`` for each path is too slow
    (review-36 L2). Approval rules for ``workspace`` apply.
    """

    name = "workspace.clear"
    description = (
        "Delete every file and folder in your workspace. Use it when the "
        "workspace is over its quota or entry limit and you do not need the "
        "files."
    )
    args_model = WorkspaceClearArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: WorkspaceClearArgs
    ) -> Prepared:
        return Prepared({}, None)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        count = await workspace_of(ctx, env).clear()
        return {"cleared": True, "entries": count}


class WorkspaceCopyArgs(Args):
    """Arguments of ``workspace.copy``."""

    source: WorkspacePath
    destination: WorkspacePath


class WorkspaceCopy(_WorkspaceTool):
    """Copy a file inside the workspace."""

    name = "workspace.copy"
    description = (
        "Copy a file to another path in your workspace. It replaces a file "
        "at the destination. The quota applies: if the copy does not fit, "
        "the least recently used unpinned files are evicted, and the result "
        "lists them."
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
        await check_target(ctx, env, args.source, must_exist=True, readable=True)
        await check_target(ctx, env, args.destination)
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: WorkspaceCopyArgs = prepared.payload
        return await workspace_of(ctx, env).copy(args.source, args.destination)


class WorkspacePinArgs(Args):
    """Arguments of ``workspace.pin`` and ``workspace.unpin``."""

    path: WorkspacePath


class WorkspacePin(_WorkspaceTool):
    """Pin a workspace file or folder, so that eviction never removes it."""

    name = "workspace.pin"
    description = (
        "Pin a file or a folder in your workspace. When the workspace is "
        "full, a write removes the least recently used files; it never "
        "removes a pinned path or anything under keep/. At most 100 pins."
    )
    args_model = WorkspacePinArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: WorkspacePinArgs
    ) -> Prepared:
        await check_target(ctx, env, args.path, must_exist=True)
        return Prepared(args.model_dump(), args.path)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await workspace_of(ctx, env).pin(prepared.payload)


class WorkspaceUnpin(_WorkspaceTool):
    """Remove a path from the pin list of the workspace."""

    name = "workspace.unpin"
    description = (
        "Unpin a file or a folder in your workspace, so that eviction can "
        "remove it again. Files under keep/ stay pinned."
    )
    args_model = WorkspacePinArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: WorkspacePinArgs
    ) -> Prepared:
        await check_target(ctx, env, args.path)
        return Prepared(args.model_dump(), args.path)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await workspace_of(ctx, env).unpin(prepared.payload)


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
        await check_target(ctx, env, args.path, must_exist=True, readable=True)
        workspace = workspace_of(ctx, env)
        text = await _read_text(workspace, args.path)
        digest = _digest(text)

        async def recheck() -> str | None:
            try:
                now = await _read_text(workspace, args.path)
            except WorkspaceError as err:
                return f"the file can no longer be read: {err.message}"
            if _digest(now) != digest:
                return "the file changed after the approval request"
            return None

        request = {
            **args.model_dump(),
            "content_sha256": digest,
            "content_chars": len(text),
        }
        return Prepared(request, (args, text), recheck=recheck)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args, text = prepared.payload
        if env.knowledge is None:
            msg = "knowledge stores are not available yet"
            raise ToolUnavailableError(msg)
        # The text from authorize: the content that the approver accepted.
        result = await env.knowledge.write(
            args.store_id,
            args.store_path,
            args.mode,
            text,
            old_text=None,
            base_version=args.base_version,
            actor_agent_id=ctx.agent.id,
        )
        return {
            "saved": args.path,
            "store_id": args.store_id,
            "content_sha256": _digest(text),
            **result,
        }


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


async def _read_text(workspace: AgentWorkspace, path: str) -> str:
    """The file as UTF-8 text of at most ``MAX_STORE_CHARS`` characters."""
    data = await workspace.read_all(path, MAX_STORE_CHARS * 4)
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
    return text


WORKSPACE_TOOLS: tuple[Tool, ...] = (
    WorkspaceList(),
    WorkspaceRead(),
    WorkspaceDelete(),
    WorkspaceClear(),
    WorkspaceCopy(),
    WorkspacePin(),
    WorkspaceUnpin(),
    WorkspaceSaveToStore(),
)
