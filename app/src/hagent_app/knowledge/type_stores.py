"""The knowledge stores that one agent type sees (TASK-231.6).

An **agent type** is the kind of an agent. Each store has one type, and an
agent reaches only the stores of its own type. ``AgentTypeStores`` applies
this rule to each call for an agent, before the call reaches a store. The
rule also protects a run that started with an older definition.

``KnowledgeService.for_kind`` makes the view. The agent tools get only an
object with ``for_kind``, so no tool can read a store without a type. The
management API uses ``KnowledgeService`` itself: the operator reaches each
store.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from hagent_app.agents.store import store_fits
from hagent_app.knowledge.errors import KnowledgeError
from hagent_app.tools.stores import WriteMode

if TYPE_CHECKING:
    from hagent_app.knowledge.service import KnowledgeService, MainFile
    from hagent_app.storage import Database


def _kinds(conn: sqlite3.Connection, ids: Sequence[str]) -> dict[str, str | None]:
    return {
        str(r[0]): r[1]
        for r in conn.execute(
            "SELECT id, agent_kind FROM knowledge_stores "
            "WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(list(ids)),),
        )
    }


class AgentTypeStores:
    """The stores of one agent type. Implements ``KnowledgeStore``."""

    def __init__(self, db: Database, service: KnowledgeService, kind: str) -> None:
        self._db = db
        self._service = service
        self.kind = kind

    async def _own(self, store_ids: Iterable[str]) -> list[str]:
        """The IDs of the stores of this type. A store that does not exist
        is not in the list."""
        ids = list(store_ids)
        kinds = await self._db.run(lambda c: _kinds(c, ids))
        return [i for i in ids if i in kinds and store_fits(kinds[i], self.kind)]

    async def _check(self, *store_ids: str) -> None:
        """Refuse a store of another type, or with no type."""
        kinds = await self._db.run(lambda c: _kinds(c, store_ids))
        for store_id in store_ids:
            if store_id not in kinds:
                raise KnowledgeError(404, "not_found", "the store does not exist")
            if not store_fits(kinds[store_id], self.kind):
                raise KnowledgeError(
                    403,
                    "store_type",
                    f"the store is not a store of {self.kind} agents",
                )

    # ------------------------------------------------- the agent tools

    async def describe(self, store_ids: Sequence[str]) -> list[dict[str, Any]]:
        """Name, description and size of each store of this type."""
        return await self._service.describe(await self._own(store_ids))

    async def private_owner(self, store_id: str) -> str | None:
        """The owner of a private store, else ``None``."""
        await self._check(store_id)
        return await self._service.private_owner(store_id)

    async def list_items(self, store_id: str) -> list[dict[str, Any]]:
        """The files and documents in one store."""
        await self._check(store_id)
        return await self._service.list_items(store_id)

    async def read(
        self, store_id: str, path: str, section: str | None, *, full: bool = False
    ) -> dict[str, Any]:
        """One item, or one section of it."""
        await self._check(store_id)
        return await self._service.read(store_id, path, section, full=full)

    async def search(
        self, store_ids: Sequence[str], query: str, limit: int, *, agent_id: str
    ) -> list[dict[str, Any]]:
        """Hybrid search across the named stores only."""
        await self._check(*store_ids)
        return await self._service.search(
            store_ids, query, limit, agent_id=agent_id, kind=self.kind
        )

    async def write(  # noqa: PLR0913
        self,
        store_id: str,
        path: str,
        mode: WriteMode,
        content: str,
        *,
        old_text: str | None,
        base_version: int | None,
        actor_agent_id: str,
    ) -> dict[str, Any]:
        """Create, append to or change a file."""
        await self._check(store_id)
        return await self._service.write(
            store_id,
            path,
            mode,
            content,
            old_text=old_text,
            base_version=base_version,
            actor_agent_id=actor_agent_id,
        )

    async def delete_file(
        self, store_id: str, path: str, *, base_version: int | None, actor_agent_id: str
    ) -> None:
        """Delete a file."""
        await self._check(store_id)
        await self._service.delete_file(
            store_id, path, base_version=base_version, actor_agent_id=actor_agent_id
        )

    # -------------------------------------------------- the turn context

    async def items_for_index(self, store_ids: Sequence[str]) -> dict[str, list[str]]:
        """The item paths of each store of this type."""
        return await self._service.items_for_index(await self._own(store_ids))

    async def item_versions(
        self, store_ids: Sequence[str]
    ) -> dict[str, dict[str, str]]:
        """The version of each item of each store of this type."""
        return await self._service.item_versions(await self._own(store_ids))

    async def main_files(
        self, store_ids: Sequence[str], max_chars: int
    ) -> dict[str, MainFile]:
        """The ``MAIN.md`` of each store of this type."""
        return await self._service.main_files(await self._own(store_ids), max_chars)

    # -------------------------------------------------- the manage tools

    def check_store_fields(self, name: str | None, size_limit: int | None) -> None:
        """Check a store name and size limit as create and update do."""
        self._service.check_store_fields(name, size_limit)

    async def stores(self) -> list[dict[str, Any]]:
        """Every store of this type, with the agents that attach it."""
        return await self._service.stores(self.kind)

    async def store(self, store_id: str) -> dict[str, Any]:
        """One store, with the agents that attach it."""
        await self._check(store_id)
        return await self._service.store(store_id)

    async def file_state(self, store_id: str, path: str) -> dict[str, Any] | None:
        """The kind, version and full text of one item, or ``None``."""
        await self._check(store_id)
        return await self._service.file_state(store_id, path)

    async def create_store(
        self, name: str, description: str, size_limit: int | None
    ) -> dict[str, Any]:
        """Create a shared store of this type."""
        return await self._service.create_store(
            name, description, size_limit, kind=self.kind
        )

    async def update_store(
        self,
        store_id: str,
        *,
        name: str | None,
        description: str | None,
        size_limit: int | None,
        expected: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """Change the name, description or size limit of a store."""
        await self._check(store_id)
        return await self._service.update_store(
            store_id,
            name=name,
            description=description,
            size_limit=size_limit,
            expected=expected,
        )

    async def put_file(
        self,
        store_id: str,
        path: str,
        content: str,
        base_version: int | None,
        *,
        author: str,
    ) -> dict[str, Any]:
        """Write the whole text of a file, as the agent ``author``."""
        await self._check(store_id)
        return await self._service.put_file(
            store_id, path, content, base_version, author=author
        )
