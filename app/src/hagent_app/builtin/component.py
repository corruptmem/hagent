"""The built-in items component: the reference store.

On each start the component:

1. writes the reference store from the packaged documents
   (``builtin/reference.py``);
2. removes the agent that earlier app versions created with the built-in
   key ``admin`` (TASK-69), if it is still live.

The removal uses the normal agent delete: the private store goes, and the
link tells the integration that the agent is gone, so that the integration
removes its HA device and entities. The removal also deletes the history
entries of the agent. The invocation records, which hold the chat requests
and responses, stay for the audit trail, as for each deleted agent. The
deleted agent row keeps its key, so
the next start finds no live agent and does nothing.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from hagent_app.agents.models import StoreInUseError
from hagent_app.builtin.reference import (
    DOCS_DIR,
    REFERENCE_STORE_DESCRIPTION,
    REFERENCE_STORE_IDS,
    REFERENCE_STORE_NAME,
    ReferenceSourceError,
    reference_documents,
)
from hagent_app.knowledge.text import ExtractError
from hagent_app.storage import transaction
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    import sqlite3

    from hagent_app.agents.component import AgentsComponent
    from hagent_app.app import AppContext
    from hagent_app.knowledge.component import KnowledgeComponent
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# The built-in key of the agent that app versions before TASK-69 created.
REMOVED_KEY = "admin"


class BuiltinComponent:
    """Writes the reference store and removes the old built-in agent."""

    name = "builtin"

    def __init__(
        self,
        agents: AgentsComponent,
        knowledge: KnowledgeComponent,
        *,
        docs_dir: Path = DOCS_DIR,
    ) -> None:
        self._agents = agents
        self._knowledge = knowledge
        self._docs_dir = docs_dir
        self._db: Database | None = None

    async def start(self, ctx: AppContext) -> None:
        """Write the reference store, then remove the old built-in agent."""
        self._db = ctx.db
        try:
            await self.sync_reference()
        except StoreError, ExtractError:
            # A start must not fail because of the reference text.
            _LOG.exception("cannot write the reference store")
        try:
            await self.remove_old_builtin()
        except Exception:
            # A start must not fail because of the removal. Any error
            # (an agent error, a database error) is logged, and the next
            # start tries again.
            _LOG.exception("cannot remove the built-in agent %r", REMOVED_KEY)

    async def stop(self) -> None:
        """Release the database."""
        self._db = None

    async def sync_reference(self) -> dict[str, list[str]]:
        """Write the reference store of each agent type from the packaged
        documents. Return the changes of all of them."""
        try:
            documents = reference_documents(self._docs_dir)
        except ReferenceSourceError:
            # Agents can attach the store, so it must exist.
            _LOG.exception("the reference documents are missing")
            documents = {
                "README.md": (
                    "# hagent reference\n\nThe app could not read its "
                    "reference documents. See the app log.\n"
                )
            }
        total: dict[str, list[str]] = {"added": [], "replaced": [], "deleted": []}
        for kind, store_id in REFERENCE_STORE_IDS.items():
            result = await self._knowledge.service().sync_builtin_store(
                store_id,
                REFERENCE_STORE_NAME,
                REFERENCE_STORE_DESCRIPTION,
                documents,
                kind=kind,
            )
            if any(result.values()):
                _LOG.info("reference store of %s agents: %s", kind, result)
            for key, paths in result.items():
                total[key] += paths
        return total

    async def remove_old_builtin(self) -> str | None:
        """Delete the live agent with the built-in key ``admin``, if any.

        Return the ID of the deleted agent, or ``None``.
        """
        if self._db is None:
            return None
        db = self._db

        def live(conn: sqlite3.Connection) -> str | None:
            row = conn.execute(
                "SELECT id FROM agents WHERE builtin_key = ? AND deleted_at IS NULL",
                (REMOVED_KEY,),
            ).fetchone()
            return None if row is None else str(row["id"])

        agent_id = await db.run(live)
        if agent_id is None:
            return None
        service = self._agents.service()
        try:
            deleted = await service.delete(agent_id, "delete")
            kept = False
        except StoreInUseError:
            # Another agent attaches the private store: keep the store.
            deleted = await service.delete(agent_id, "keep")
            kept = True

        def forget(conn: sqlite3.Connection) -> None:
            # The agent and each of its sub-agents.
            with transaction(conn):
                conn.executemany(
                    "DELETE FROM history_entries WHERE agent_id = ?",
                    [(one,) for one in deleted],
                )

        await db.run(forget)
        _LOG.warning(
            "removed the built-in agent %r (%s): %s its private store and "
            "deleted its history",
            REMOVED_KEY,
            agent_id,
            "kept" if kept else "deleted",
        )
        return agent_id
