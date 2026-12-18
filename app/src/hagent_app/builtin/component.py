"""The built-in items component: the reference store.

On each start the component writes the reference store from the packaged
documents (``builtin/reference.py``).

TASK-255.3 removed the removal of the old built-in agent ``admin``
(TASK-69): that agent was a pipeline agent, and the app no longer loads
pipeline agents.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from hagent_app.builtin.reference import (
    DOCS_DIR,
    REFERENCE_STORE_DESCRIPTION,
    REFERENCE_STORE_IDS,
    REFERENCE_STORE_NAME,
    ReferenceSourceError,
    reference_documents,
)
from hagent_app.knowledge.text import ExtractError
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.knowledge.component import KnowledgeComponent
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)


class BuiltinComponent:
    """Writes the reference store."""

    name = "builtin"

    def __init__(
        self,
        knowledge: KnowledgeComponent,
        *,
        docs_dir: Path = DOCS_DIR,
    ) -> None:
        self._knowledge = knowledge
        self._docs_dir = docs_dir
        self._db: Database | None = None

    async def start(self, ctx: AppContext) -> None:
        """Write the reference store."""
        self._db = ctx.db
        try:
            await self.sync_reference()
        except StoreError, ExtractError:
            # A start must not fail because of the reference text.
            _LOG.exception("cannot write the reference store")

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
