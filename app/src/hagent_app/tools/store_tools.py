"""The ``knowledge`` tool group (design section 8).

Scope rules of ``knowledge``: the scope is the set of attached stores,
with the access of each attachment. A read needs an attachment. A write or
a delete needs ``read_write`` access. A search passes the attached store
IDs only.

TASK-255.3 removed the ``memory`` and ``self`` state tools with the
pipeline harness. The trigger specs of ``agent.toml`` are in
``scheduler/specs.py`` (TASK-254.3).
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    Field,
    StringConstraints,
)

from hagent_app.agents.definition import KnowledgeAttachment
from hagent_app.tools.base import (
    Args,
    Prepared,
    ShadowAction,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.ha_tools import OutputFile
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import (
    KnowledgeStore,
)
from hagent_app.workspace.output import (
    Encoded,
    Format,
    check_output,
    describe_text,
    encode_rows,
    output_format,
    records,
    write_output,
)

StoreIdArg = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
_PATH_CHARS = re.compile(r"[A-Za-z0-9_\-./ ]{1,255}")


def _safe_path(value: str) -> str:
    """Reject a path that can leave its store: ``.``, ``..`` or empty parts."""
    if not _PATH_CHARS.fullmatch(value):
        msg = "a path uses letters, digits, '_', '-', '.', ' ' and '/' only"
        raise ValueError(msg)
    parts = value.split("/")
    if any(part.strip() in {"", ".", ".."} for part in parts):
        msg = "a path must not have empty, '.' or '..' parts"
        raise ValueError(msg)
    return value


PathArg = Annotated[str, AfterValidator(_safe_path)]
ItemId = Annotated[str, StringConstraints(min_length=1, max_length=128)]
Text = Annotated[str, StringConstraints(max_length=200_000)]
Query = Annotated[str, StringConstraints(min_length=1, max_length=1000)]


async def _output(
    ctx: ToolContext, env: ToolEnv, output_file: str | None, formats: tuple[Format, ...]
) -> None:
    """Check the output file in ``authorize``, after the scope check."""
    await check_output(ctx, env, output_file, formats)


async def _rows_output(  # noqa: PLR0913
    ctx: ToolContext,
    env: ToolEnv,
    output_file: str,
    rows: list[dict[str, Any]],
    *,
    first: tuple[str, ...] = (),
    time_keys: tuple[str, ...] = (),
) -> dict[str, Any]:
    fmt = output_format(output_file, ("csv", "json"))
    encoded = encode_rows(rows, fmt, first=first, time_keys=time_keys)
    return await write_output(ctx, env, output_file, encoded)


def knowledge_of(ctx: ToolContext, env: ToolEnv) -> KnowledgeStore:
    """The stores of the type of the calling agent."""
    if env.knowledge is None:
        msg = "knowledge stores are not available yet"
        raise ToolUnavailableError(msg)
    return env.knowledge.for_kind(ctx.agent.definition.kind)


# --------------------------------------------------------------- knowledge


def _attachment(
    ctx: ToolContext, store_id: str, *, write: bool = False
) -> KnowledgeAttachment:
    for attachment in ctx.definition.knowledge:
        if attachment.store_id == store_id:
            if write and attachment.access != "read_write":
                raise ScopeDeniedError(
                    "read_only", "the agent has read access only to this store"
                )
            return attachment
    raise ScopeDeniedError("store_not_attached", "the store is not attached")


async def _shadow_store_action(
    ctx: ToolContext, env: ToolEnv, store_id: str
) -> ShadowAction:
    """A shadow write runs on a private store of the agent itself only.

    Design-code-first 16: the agent keeps its own model in shadow mode. A
    shared store with write access is read-only, so that a shadow agent
    cannot change what other agents read.
    """
    owner = await knowledge_of(ctx, env).private_owner(store_id)
    if owner != ctx.agent.id:
        return "refuse"
    # The default call of a command of the conversation (a dry run) records
    # its own writes too.
    return "record" if ctx.record_own else "run"


class KnowledgeListArgs(Args):
    """Arguments of ``knowledge.list``."""

    store_id: StoreIdArg | None = None
    output_file: OutputFile = None


class KnowledgeList(Tool):
    """List the attached stores, or the content of one attached store."""

    name = "knowledge.list"
    group = "knowledge"
    description = (
        "Without store_id: list your attached knowledge stores. With "
        "store_id: list the files and documents in that store. Give "
        "output_file to write the list to a workspace file."
    )
    args_model = KnowledgeListArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: KnowledgeListArgs
    ) -> Prepared:
        if args.store_id is not None:
            _attachment(ctx, args.store_id)
            await _output(ctx, env, args.output_file, ("csv", "json"))
            return Prepared(
                args.model_dump(), ("items", args.store_id, args.output_file)
            )
        await _output(ctx, env, args.output_file, ("csv", "json"))
        ids = tuple(a.store_id for a in ctx.definition.knowledge)
        return Prepared(args.model_dump(), ("stores", ids, args.output_file))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        kind, value, output_file = prepared.payload
        store = knowledge_of(ctx, env)
        if kind == "items":
            result = await store.list_items(value)
        else:
            access = {a.store_id: a.access for a in ctx.definition.knowledge}
            stores = await store.describe(value)
            result = [
                {**s, "access": access.get(str(s.get("id")))}
                for s in stores
                if s.get("id") in access
            ]
        if output_file is None:
            return result
        return await _rows_output(
            ctx, env, output_file, records(result), first=("path", "id", "name")
        )


class KnowledgeReadArgs(Args):
    """Arguments of ``knowledge.read``."""

    store_id: StoreIdArg
    path: PathArg
    section: Annotated[str, StringConstraints(max_length=255)] | None = None
    output_file: OutputFile = None


class KnowledgeRead(Tool):
    """Read a file or a document in an attached store.

    With ``output_file``, the tool copies the full content (all parts) to
    the workspace as it is. An uploaded CSV file stays a CSV file.
    """

    name = "knowledge.read"
    group = "knowledge"
    description = (
        "Read a file or document, or one section of it. Give output_file to "
        "copy the full content to a workspace file as it is (for example an "
        "uploaded CSV file) and get only a summary."
    )
    args_model = KnowledgeReadArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: KnowledgeReadArgs
    ) -> Prepared:
        _attachment(ctx, args.store_id)
        await _output(ctx, env, args.output_file, ())
        if args.output_file is not None and args.section is not None:
            raise ScopeDeniedError(
                "invalid_arguments", "output_file copies the whole item; omit section"
            )
        return Prepared(args.model_dump(), args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: KnowledgeReadArgs = prepared.payload
        if args.output_file is None:
            return await knowledge_of(ctx, env).read(
                args.store_id, args.path, args.section
            )
        item = await knowledge_of(ctx, env).read(
            args.store_id, args.path, None, full=True
        )
        text = str(item.get("content") or "")
        summary = describe_text(args.output_file, text)
        result = await write_output(
            ctx, env, args.output_file, Encoded(text.encode(), summary)
        )
        result["source"] = {
            "store_id": args.store_id,
            "path": args.path,
            "version": item.get("version"),
        }
        return result


class KnowledgeSearchArgs(Args):
    """Arguments of ``knowledge.search``."""

    query: Query
    store_ids: Annotated[list[StoreIdArg], Field(max_length=100)] | None = None
    limit: Annotated[int, Field(ge=1, le=50)] = 10


class KnowledgeSearch(Tool):
    """Search the attached stores."""

    name = "knowledge.search"
    group = "knowledge"
    description = "Search all attached stores, or the stores that you name."
    args_model = KnowledgeSearchArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: KnowledgeSearchArgs
    ) -> Prepared:
        attached = [a.store_id for a in ctx.definition.knowledge]
        if args.store_ids is None:
            ids = tuple(attached)
        else:
            for store_id in args.store_ids:
                _attachment(ctx, store_id)
            ids = tuple(dict.fromkeys(args.store_ids))
        if not ids:
            raise ScopeDeniedError("store_not_attached", "no store is attached")
        return Prepared(args.model_dump(), (ids, args.query, args.limit))

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        ids, query, limit = prepared.payload
        return await knowledge_of(ctx, env).search(
            ids, query, limit, agent_id=ctx.agent.id
        )


class KnowledgeWriteArgs(Args):
    """Arguments of ``knowledge.write``."""

    store_id: StoreIdArg
    path: PathArg
    mode: Literal["create", "append", "replace"]
    content: Text
    old_text: Text | None = None
    base_version: Annotated[int, Field(ge=0)] | None = None


class KnowledgeWrite(Tool):
    """Create, append to or change a file in a ``read_write`` store."""

    name = "knowledge.write"
    group = "knowledge"
    description = (
        "Create a file, append to a file, or replace one exact passage "
        "(old_text). Give base_version, the version that you read."
    )
    args_model = KnowledgeWriteArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: KnowledgeWriteArgs
    ) -> Prepared:
        _attachment(ctx, args.store_id, write=True)
        if args.mode == "replace" and not args.old_text:
            raise ScopeDeniedError("invalid_arguments", "replace needs old_text")
        request = args.model_dump(exclude={"content", "old_text"})
        request["content_length"] = len(args.content)
        return Prepared(request, args)

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        args: KnowledgeWriteArgs = prepared.payload
        return await _shadow_store_action(ctx, env, args.store_id)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: KnowledgeWriteArgs = prepared.payload
        return await knowledge_of(ctx, env).write(
            args.store_id,
            args.path,
            args.mode,
            args.content,
            old_text=args.old_text,
            base_version=args.base_version,
            actor_agent_id=ctx.agent.id,
        )


class KnowledgeDeleteArgs(Args):
    """Arguments of ``knowledge.delete``."""

    store_id: StoreIdArg
    path: PathArg
    base_version: Annotated[int, Field(ge=0)] | None = None


class KnowledgeDelete(Tool):
    """Delete a file in a ``read_write`` store."""

    name = "knowledge.delete"
    group = "knowledge"
    description = "Delete a file. Documents cannot be deleted."
    args_model = KnowledgeDeleteArgs
    writes = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: KnowledgeDeleteArgs
    ) -> Prepared:
        _attachment(ctx, args.store_id, write=True)
        return Prepared(args.model_dump(), args)

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        args: KnowledgeDeleteArgs = prepared.payload
        return await _shadow_store_action(ctx, env, args.store_id)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: KnowledgeDeleteArgs = prepared.payload
        await knowledge_of(ctx, env).delete_file(
            args.store_id,
            args.path,
            base_version=args.base_version,
            actor_agent_id=ctx.agent.id,
        )
        return {"deleted": args.path}


STORE_TOOLS: tuple[Tool, ...] = (
    KnowledgeList(),
    KnowledgeRead(),
    KnowledgeSearch(),
    KnowledgeWrite(),
    KnowledgeDelete(),
)
