"""The pipeline component: the pipeline routes and the service of the tools.

``docs/api.md`` describes the routes. The user reads the pipeline, its
history and diffs, and rolls it back. The agent changes its own pipeline
through the ``self`` tools (``tools/pipeline_tools.py``).
"""

from __future__ import annotations

import json
import logging
import sqlite3
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.store import find_agent
from hagent_app.http.errors import ApiError, read_json
from hagent_app.pipeline.handover import hand_over_reviews
from hagent_app.pipeline.service import PipelineService
from hagent_app.pipeline.store import MAX_REASON, PipelineError
from hagent_app.storage import transaction

if TYPE_CHECKING:
    from hagent_app.agents.prompts import PromptSettings
    from hagent_app.app import AppContext
    from hagent_app.http.events import ChangeEvents

_LOG = logging.getLogger(__name__)

_ID = "{agent_id:[a-f0-9]{32}}"
_VERSION = "{version:[0-9]{1,9}}"
_BASE = f"/api/agents/{_ID}/pipeline"

_STATUS = {
    "unknown_version": 404,
    "missing_rule": 409,
    "agent_not_found": 404,
    "not_allowed": 422,
    "change_limit": 429,
    "invalid_settings": 422,
    "unavailable": 503,
}


NOTICE_KEY = "migration_1300_unused_review_models"


def take_review_model_notice(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Read and delete the review-model notice of migration 1300."""
    with transaction(conn):
        row = conn.execute(
            "SELECT value FROM app_info WHERE key = ?", (NOTICE_KEY,)
        ).fetchone()
        if row is None:
            return []
        conn.execute("DELETE FROM app_info WHERE key = ?", (NOTICE_KEY,))
    data = json.loads(row[0])
    return [e for e in data if isinstance(e, dict)] if isinstance(data, list) else []


class PipelineComponent:
    """Serves the pipeline routes and binds the pipeline service."""

    name = "pipeline"

    def __init__(self, events: ChangeEvents | None = None) -> None:
        self._events = events
        self._ctx: AppContext | None = None
        self.service = PipelineService()
        self.service.on_change = self._publish
        # The stored prompt texts of the settings, for the wake-up note of
        # the review handover (``pipeline/handover.py``).
        self.prompt_settings: PromptSettings | None = None

    async def start(self, ctx: AppContext) -> None:
        """Bind the service, hand old review models over, log the notice.

        The handover (task-51.3) gives each old review model a model-call
        handler on its migrated review schedule, before the notice goes.
        """
        self._ctx = ctx
        self.service.bind(ctx.db)
        try:
            made = await hand_over_reviews(ctx.db, self.prompt_settings)
        except Exception:
            # Keep the notice: the next start tries the handover again.
            _LOG.exception("the handover of the old review models failed")
            return
        handed = {m["agent_id"]: m for m in made}
        for item in made:
            _LOG.warning(
                "agent %s: the old review model %s answers its review schedule "
                "%s through the model-call handler %s",
                item["agent_id"],
                item["model"],
                item["schedule_id"],
                item["handler_id"],
            )
        for entry in await ctx.db.run(take_review_model_notice):
            if entry.get("agent_id") in handed:
                continue
            _LOG.warning(
                "agent %s (%s): the review model %s is no longer used; review "
                "turns use the fallback model (models.chat) until a scheduled "
                "model-call handler (task-51.3) takes them over",
                entry.get("name"),
                entry.get("agent_id"),
                entry.get("model"),
            )

    async def stop(self) -> None:
        """Unbind the service."""
        self.service.bind(None)
        self._ctx = None

    def _publish(self, agent_id: str, version: int) -> None:
        if self._events is not None:
            self._events.publish("pipeline", "updated", agent_id, {"version": version})
            # The rule handlers changed too: the rule screens reload.
            self._events.publish("rules", "updated", agent_id, {"agent_id": agent_id})

    def routes(self) -> list[web.RouteDef]:
        """The route table. ``HttpServer.add_routes`` takes it."""
        return [
            web.get(_BASE, self.get),
            web.get(f"{_BASE}/stats", self.stats),
            web.get(f"{_BASE}/versions", self.versions),
            web.get(f"{_BASE}/versions/{_VERSION}", self.version),
            web.get(f"{_BASE}/diff", self.diff),
            web.post(f"{_BASE}/versions/{_VERSION}/rollback", self.rollback),
        ]

    async def _agent_id(self, request: web.Request) -> str:
        if self._ctx is None:
            raise ApiError(503, "not_ready", "the pipeline is not available yet")
        agent_id = request.match_info["agent_id"]
        agent = await self._ctx.db.run(lambda c: find_agent(c, agent_id))
        if agent is None:
            raise ApiError(404, "agent_not_found", f"no agent with ID {agent_id!r}")
        return agent_id

    async def _call(self, coro: Any) -> Any:
        try:
            return await coro
        except PipelineError as err:
            raise ApiError(_STATUS.get(err.code, 400), err.code, err.message) from err

    async def get(self, request: web.Request) -> web.Response:
        """The current pipeline version and the live scheduler state."""
        agent_id = await self._agent_id(request)
        return web.json_response(await self._call(self.service.get(agent_id)))

    async def stats(self, request: web.Request) -> web.Response:
        """The statistics of the current version of each live handler."""
        agent_id = await self._agent_id(request)
        handlers = await self._call(self.service.stats(agent_id))
        return web.json_response({"handlers": handlers})

    async def versions(self, request: web.Request) -> web.Response:
        """The versions, newest first."""
        agent_id = await self._agent_id(request)
        text = request.query.get("limit", "100")
        if not text.isdigit() or not 1 <= int(text) <= 1000:  # noqa: PLR2004
            raise ApiError(400, "invalid_query", "limit must be 1 to 1000")
        history = await self._call(self.service.history(agent_id, int(text)))
        return web.json_response({"versions": history})

    async def version(self, request: web.Request) -> web.Response:
        """One version with its configuration."""
        agent_id = await self._agent_id(request)
        version = int(request.match_info["version"])
        return web.json_response(
            await self._call(self.service.version(agent_id, version))
        )

    async def diff(self, request: web.Request) -> web.Response:
        """The difference between two versions (``from``, optional ``to``)."""
        agent_id = await self._agent_id(request)
        old = request.query.get("from", "")
        new = request.query.get("to")
        if not old.isdigit() or (new is not None and not new.isdigit()):
            raise ApiError(400, "invalid_query", "from and to are version numbers")
        result = await self._call(
            self.service.diff(agent_id, int(old), None if new is None else int(new))
        )
        return web.json_response(result)

    async def rollback(self, request: web.Request) -> web.Response:
        """Make an older version current again, as a new version."""
        agent_id = await self._agent_id(request)
        version = int(request.match_info["version"])
        body = await read_json(request) if request.can_read_body else {}
        if not isinstance(body, dict):
            raise ApiError(400, "invalid_body", "the body must be a JSON object")
        reason = body.get("reason", "")
        if not isinstance(reason, str) or len(reason) > MAX_REASON:
            raise ApiError(
                400, "invalid_body", f"reason is a text of at most {MAX_REASON}"
            )
        result = await self._call(
            self.service.rollback(agent_id, version, reason=reason, author="user")
        )
        return web.json_response(result)
