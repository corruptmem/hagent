"""The ``knowledge`` tools of the client library.

The app generates this file from its tool registry. Do not edit it.
"""

import builtins
from typing import Any

from hagent import _models
from hagent._call import UNSET, Unset, call

__all__ = [
    "delete",
    "list",
    "read",
    "search",
    "write",
]


def delete(
    *,
    store_id: str,
    path: str,
    base_version: int | Unset | None = UNSET,
) -> Any:
    """Delete a file. Documents cannot be deleted."""
    return call("knowledge.delete", _models.KnowledgeDelete, locals())


def list(
    *,
    store_id: str | Unset | None = UNSET,
    output_file: str | Unset | None = UNSET,
) -> Any:
    """Without store_id: list your attached knowledge stores. With store_id: list the
    files and documents in that store. Give output_file to write the list to a workspace
    file.
    """
    return call("knowledge.list", _models.KnowledgeList, locals())


def read(
    *,
    store_id: str,
    path: str,
    section: str | Unset | None = UNSET,
    output_file: str | Unset | None = UNSET,
) -> Any:
    """Read a file or document, or one section of it. Give output_file to copy the full
    content to a workspace file as it is (for example an uploaded CSV file) and get only
    a summary.
    """
    return call("knowledge.read", _models.KnowledgeRead, locals())


def search(
    *,
    query: str,
    store_ids: builtins.list[Any] | Unset | None = UNSET,
    limit: int | Unset = UNSET,
) -> Any:
    """Search all attached stores, or the stores that you name."""
    return call("knowledge.search", _models.KnowledgeSearch, locals())


def write(  # noqa: PLR0913 - the arguments of the tool
    *,
    store_id: str,
    path: str,
    mode: str,
    content: str,
    old_text: str | Unset | None = UNSET,
    base_version: int | Unset | None = UNSET,
) -> Any:
    """Create a file, append to a file, or replace one exact passage (old_text). Give
    base_version, the version that you read.
    """
    return call("knowledge.write", _models.KnowledgeWrite, locals())
