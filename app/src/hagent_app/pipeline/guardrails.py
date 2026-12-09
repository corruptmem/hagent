"""The guardrails component: the automatic rollback at runtime (task-51.4).

- It listens to each final invocation result of the router. After the
  result of an agent, it checks the watched pipeline changes of that agent
  in a background task (``rollback.evaluate``).
- It gives the pipeline harness the pending rollback notices for the next fallback
  turn (``FallbackNotices``), under the turn data key
  ``_pipeline.rollbacks``.
- It serves ``GET /api/agents/{id}/pipeline/rollbacks``: the audit records
  (``docs/api.md``).

The checks of each model call do not need a component: the router and the
meter use ``guardrails/runtime.py`` directly.
"""

from __future__ import annotations

import asyncio
import builtins
import logging
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.store import find_agent
from hagent_app.harness.kinds import PIPELINE
from hagent_app.http.errors import ApiError, json_response
from hagent_app.pipeline import rollback
from hagent_app.pipeline.harness import PipelineHarness

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.pipeline.service import PipelineService
    from hagent_app.router.component import RouterComponent
    from hagent_app.router.models import InvocationResult

_LOG = logging.getLogger(__name__)
_ID = "{agent_id:[a-f0-9]{32}}"
# The fields of a notice that the fallback sees.
_NOTICE_FIELDS = (
    "id",
    "outcome",
    "reason",
    "watched_version",
    "target_version",
    "new_version",
    "metrics",
    "created_at",
)


class GuardrailsComponent:
    """Runs the automatic rollback and serves its audit records."""

    name = "guardrails"
    key = "rollbacks"

    def __init__(
        self,
        router: RouterComponent | None = None,
        pipeline: PipelineService | None = None,
    ) -> None:
        self._router = router
        self._pipeline = pipeline
        self._ctx: AppContext | None = None
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        if router is not None:
            router.add_result_listener(self._result)
            # The pipeline harness of the router gives the notices to the
            # next fallback turn (TASK-208.5).
            harness = router.harnesses.kinds().get(PIPELINE.kind)
            if isinstance(harness, PipelineHarness):
                harness.fallback_notices = self

    async def start(self, ctx: AppContext) -> None:
        """Accept results."""
        self._ctx = ctx

    async def stop(self) -> None:
        """Stop the running checks."""
        self._ctx = None
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    # ------------------------------------------------------------ detection

    def _result(self, result: InvocationResult) -> None:
        if self._ctx is None or result.dry_run:
            return
        agent_id = result.agent_id
        running = self._tasks.get(agent_id)
        if running is not None and not running.done():
            # The running check reads the new result too, or the next
            # result starts a new check.
            return
        task = asyncio.get_running_loop().create_task(self.check(agent_id))
        self._tasks[agent_id] = task
        task.add_done_callback(lambda t: self._forget(agent_id, t))

    def _forget(self, agent_id: str, task: asyncio.Task[Any]) -> None:
        if self._tasks.get(agent_id) is task:
            del self._tasks[agent_id]

    async def check(self, agent_id: str) -> dict[str, Any] | None:
        """Check the watched changes of the agent now. Return a new record."""
        if self._ctx is None:
            return None
        try:
            record = await self._ctx.db.run(lambda c: rollback.evaluate(c, agent_id))
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOG.exception("cannot check the pipeline of agent %s", agent_id)
            return None
        if record is None:
            return None
        _LOG.warning("pipeline of agent %s: %s", agent_id, record["reason"])
        version = record["new_version"]
        if version is not None and self._pipeline is not None:
            on_change = self._pipeline.on_change
            if on_change is not None:
                on_change(agent_id, int(version))
        return record

    # ------------------------------------------------------- fallback notice

    # The method `list` of this class shadows the builtin in the annotations
    # of the class body, so they name `builtins.list`.
    async def pending(self, agent_id: str) -> builtins.list[dict[str, Any]]:
        """The rollback notices that wait for the fallback of the agent."""
        if self._ctx is None:
            return []
        rows = await self._ctx.db.run(lambda c: rollback.pending(c, agent_id))
        return [{k: row[k] for k in _NOTICE_FIELDS} for row in rows]

    async def delivered(
        self, agent_id: str, notices: builtins.list[dict[str, Any]], invocation_id: str
    ) -> None:
        """Record that a fallback turn got the notices."""
        if self._ctx is None:
            return
        ids = [int(n["id"]) for n in notices]
        await self._ctx.db.run(
            lambda c: rollback.mark_notified(c, agent_id, ids, invocation_id)
        )

    # ---------------------------------------------------------------- route

    def routes(self) -> builtins.list[web.RouteDef]:
        """The route table. ``HttpServer.add_routes`` takes it."""
        return [web.get(f"/api/agents/{_ID}/pipeline/rollbacks", self.list)]

    async def list(self, request: web.Request) -> web.Response:
        """The automatic rollbacks of an agent, newest first."""
        if self._ctx is None:
            raise ApiError(503, "not_ready", "the guardrails are not available yet")
        db = self._ctx.db
        agent_id = request.match_info["agent_id"]
        agent = await db.run(lambda c: find_agent(c, agent_id))
        if agent is None:
            raise ApiError(404, "agent_not_found", f"no agent with ID {agent_id!r}")
        text = request.query.get("limit", "100")
        if not text.isdigit() or not 1 <= int(text) <= 1000:  # noqa: PLR2004
            raise ApiError(400, "invalid_query", "limit must be 1 to 1000")
        rows = await db.run(lambda c: rollback.list_rollbacks(c, agent_id, int(text)))
        return json_response({"rollbacks": rows})
