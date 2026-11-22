"""The built-in items component: the reference store and the admin agent.

On each start the component:

1. writes the reference store from the packaged documents
   (``builtin/reference.py``);
2. creates the admin agent if the installation never had one, also on the
   first start of an existing installation;
3. stores the built-in definition of the current app version for a live
   admin agent, so that "Reset to default" uses the new default.

If the person deletes the admin agent, the next start does not create it
again. ``POST api/agents/builtin/admin`` creates it again from the default.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

from hagent_app.agents import store
from hagent_app.agents.models import AgentError, BuiltinExistsError
from hagent_app.builtin.admin import ADMIN_KEY, ADMIN_NAME, admin_definition
from hagent_app.builtin.reference import (
    DOCS_DIR,
    REFERENCE_STORE_DESCRIPTION,
    REFERENCE_STORE_ID,
    REFERENCE_STORE_NAME,
    ReferenceSourceError,
    reference_documents,
)
from hagent_app.http.errors import ApiError
from hagent_app.knowledge.text import ExtractError
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.agents.component import AgentsComponent
    from hagent_app.app import AppContext
    from hagent_app.knowledge.component import KnowledgeComponent
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# The names that the app tries for a new admin agent, in order. A person's
# agent can already use the first name.
ADMIN_NAMES = (ADMIN_NAME, *(f"{ADMIN_NAME} {n}" for n in range(2, 10)))


class BuiltinComponent:
    """Writes the reference store and creates the admin agent."""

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

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        return [web.post("/api/agents/builtin/admin", self.create_admin)]

    async def start(self, ctx: AppContext) -> None:
        """Write the reference store, then make sure of the admin agent."""
        self._db = ctx.db
        try:
            await self.sync_reference()
        except StoreError, ExtractError:
            # A start must not fail because of the reference text.
            _LOG.exception("cannot write the reference store")
        try:
            await self.ensure_admin()
        except AgentError:
            # A start must not fail because of the admin agent.
            _LOG.exception("cannot create the admin agent")

    async def stop(self) -> None:
        """Release the database."""
        self._db = None

    async def sync_reference(self) -> dict[str, list[str]]:
        """Write the reference store from the packaged documents."""
        try:
            documents = reference_documents(self._docs_dir)
        except ReferenceSourceError:
            # The store must exist, because the admin definition attaches it.
            _LOG.exception("the reference documents are missing")
            documents = {
                "README.md": (
                    "# hagent reference\n\nThe app could not read its "
                    "reference documents. See the app log.\n"
                )
            }
        result = await self._knowledge.service().sync_builtin_store(
            REFERENCE_STORE_ID,
            REFERENCE_STORE_NAME,
            REFERENCE_STORE_DESCRIPTION,
            documents,
        )
        if any(result.values()):
            _LOG.info("reference store: %s", result)
        return result

    def _require_db(self) -> Database:
        if self._db is None:
            raise ApiError(503, "not_ready", "the app is not running")
        return self._db

    async def ensure_admin(self) -> str | None:
        """Create the admin agent once, or refresh its built-in definition.

        Return the ID of the live admin agent, or ``None`` when the person
        deleted it.
        """
        db = self._require_db()
        created, live = await db.run(lambda c: store.builtin_agent(c, ADMIN_KEY))
        if not created:
            agent = await self._agents.service().create_builtin(
                admin_definition(), ADMIN_KEY, ADMIN_NAMES
            )
            _LOG.info("created the admin agent %s", agent.id)
            return agent.id
        if live is not None:
            agent_id = live
            current = await db.run(lambda c: store.builtin_definition(c, agent_id))
            default = admin_definition()
            if current is not None:
                default = default.model_copy(update={"name": current.name})
            if current is None or current.to_json() != default.to_json():
                await db.run(
                    lambda c: store.set_builtin_definition(c, agent_id, default)
                )
        return live

    async def create_admin(self, _request: web.Request) -> web.Response:
        """POST /api/agents/builtin/admin: create the admin agent again."""
        try:
            agent = await self._agents.service().create_builtin(
                admin_definition(), ADMIN_KEY, ADMIN_NAMES
            )
        except BuiltinExistsError as err:
            raise ApiError(409, err.code, err.message) from err
        except AgentError as err:
            status = 409 if err.code == "name_conflict" else 400
            raise ApiError(status, err.code, err.message, err.details) from err
        return web.json_response(self._agents.agent_json(agent), status=201)
