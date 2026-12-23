"""The retired ``knowledge`` tools (TASK-255.5).

The app had knowledge stores: files and documents that an agent attached. No
machine agent has them, so TASK-255.5 removed the stores. A machine agent
keeps its notes in files of its machine.

The tools stay in the registry, so the client library keeps its functions
and signatures. Each call fails with ``tool_removed``. The names, the
argument models and the descriptions are in the generated client library: a
change of them changes the library.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import (
    AfterValidator,
    Field,
    StringConstraints,
)

from hagent_app.agents.definition import AgentDefinition
from hagent_app.harness.descriptor import Feature, has
from hagent_app.tools.base import (
    Args,
    Prepared,
    Tool,
    ToolContext,
    ToolEnv,
)
from hagent_app.tools.ha_tools import OutputFile
from hagent_app.tools.scope import ScopeDeniedError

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


REMOVED = (
    "the knowledge tools were removed: the app has no knowledge stores. Keep "
    "notes in a file of the agent"
)


class _Retired(Tool):
    group = "knowledge"

    def available(self, definition: AgentDefinition) -> bool:
        return has(definition, Feature.CLIENT_LIBRARY)

    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: Args) -> Prepared:
        raise ScopeDeniedError("tool_removed", REMOVED)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        raise ScopeDeniedError("tool_removed", REMOVED)


class KnowledgeListArgs(Args):
    """The old arguments of ``knowledge.list``."""

    store_id: StoreIdArg | None = None
    output_file: OutputFile = None


class KnowledgeList(_Retired):
    """Retired (TASK-255.5): each call fails with ``tool_removed``."""

    name = "knowledge.list"
    description = (
        "Without store_id: list your attached knowledge stores. With "
        "store_id: list the files and documents in that store. Give "
        "output_file to write the list to a workspace file."
    )
    args_model = KnowledgeListArgs


class KnowledgeReadArgs(Args):
    """The old arguments of ``knowledge.read``."""

    store_id: StoreIdArg
    path: PathArg
    section: Annotated[str, StringConstraints(max_length=255)] | None = None
    output_file: OutputFile = None


class KnowledgeRead(_Retired):
    """Retired (TASK-255.5): each call fails with ``tool_removed``."""

    name = "knowledge.read"
    description = (
        "Read a file or document, or one section of it. Give output_file to "
        "copy the full content to a workspace file as it is (for example an "
        "uploaded CSV file) and get only a summary."
    )
    args_model = KnowledgeReadArgs


class KnowledgeSearchArgs(Args):
    """The old arguments of ``knowledge.search``."""

    query: Query
    store_ids: Annotated[list[StoreIdArg], Field(max_length=100)] | None = None
    limit: Annotated[int, Field(ge=1, le=50)] = 10


class KnowledgeSearch(_Retired):
    """Retired (TASK-255.5): each call fails with ``tool_removed``."""

    name = "knowledge.search"
    description = "Search all attached stores, or the stores that you name."
    args_model = KnowledgeSearchArgs


class KnowledgeWriteArgs(Args):
    """The old arguments of ``knowledge.write``."""

    store_id: StoreIdArg
    path: PathArg
    mode: Literal["create", "append", "replace"]
    content: Text
    old_text: Text | None = None
    base_version: Annotated[int, Field(ge=0)] | None = None


class KnowledgeWrite(_Retired):
    """Retired (TASK-255.5): each call fails with ``tool_removed``."""

    name = "knowledge.write"
    description = (
        "Create a file, append to a file, or replace one exact passage "
        "(old_text). Give base_version, the version that you read."
    )
    args_model = KnowledgeWriteArgs
    writes = True


class KnowledgeDeleteArgs(Args):
    """The old arguments of ``knowledge.delete``."""

    store_id: StoreIdArg
    path: PathArg
    base_version: Annotated[int, Field(ge=0)] | None = None


class KnowledgeDelete(_Retired):
    """Retired (TASK-255.5): each call fails with ``tool_removed``."""

    name = "knowledge.delete"
    description = "Delete a file. Documents cannot be deleted."
    args_model = KnowledgeDeleteArgs
    writes = True


KNOWLEDGE_TOOLS: tuple[Tool, ...] = (
    KnowledgeList(),
    KnowledgeRead(),
    KnowledgeSearch(),
    KnowledgeWrite(),
    KnowledgeDelete(),
)
