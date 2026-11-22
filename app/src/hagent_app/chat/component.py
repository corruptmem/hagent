"""The chat component: chat with an agent from the management UI (task-23).

Terms:

- **Chat conversation**: a series of chat messages to one agent. Each
  message is one invocation with the source ``chat`` and the conversation
  ID. The router runs it in the lane of the conversation, as for Assist
  (design section 9.6). The server makes the conversation ID.
- **Chat approval**: an approval request of a chat turn. It has the
  channel ``chat``: it waits in the chat and never goes to a phone. The
  chat answers it through ``POST api/approvals/{id}/answer``, which takes
  the approver only from the Ingress user header.

A chat turn is a real turn: the same tools, scopes, approvals, budget,
history and knowledge stores as an Assist conversation. Rules do not answer
it. The component also starts a review on request, and a new history epoch
(manual compaction, design section 13.1).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents import Agent, AgentReader
from hagent_app.chat import queries
from hagent_app.chat.api import ChatApi
from hagent_app.http.errors import ApiError
from hagent_app.providers.errors import BudgetExceededError
from hagent_app.router.errors import RouterNotRunningError
from hagent_app.router.models import AGENT_OFF, InvocationRequest
from hagent_app.turns.component import TurnsUnavailableError
from hagent_app.turns.models import FollowUp

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.router import RouterComponent
    from hagent_app.storage import Database
    from hagent_app.turns import TurnsComponent

_LOG = logging.getLogger(__name__)

# Router error codes of a refused chat message -> HTTP status.
_REFUSALS = {
    "agent_not_found": 404,
    AGENT_OFF: 409,
    "busy": 409,
    "queue_full": 429,
    "not_running": 503,
}


class ChatComponent:
    """Owns the chat routes. List it after ``router`` in ``default_components``."""

    name = "chat"

    def __init__(
        self,
        router: RouterComponent,
        turns: TurnsComponent,
        *,
        secrets: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        self._router = router
        self._turns = turns
        self._secrets = secrets
        self._ctx: AppContext | None = None
        self._reader: AgentReader | None = None

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        return ChatApi(self).routes()

    async def start(self, ctx: AppContext) -> None:
        """Bind the database."""
        self._ctx = ctx
        self._reader = AgentReader(ctx.db)

    async def stop(self) -> None:
        """Release the database."""
        self._ctx = None
        self._reader = None

    # ------------------------------------------------------------ helpers

    def db(self) -> Database:
        """The database. Raise ``ApiError`` 503 before start."""
        if self._ctx is None:
            raise ApiError(503, "not_ready", "the chat is not running")
        return self._ctx.db

    def secrets(self) -> list[str]:
        """The values that a response must never show (API keys, link secret)."""
        if self._secrets is None:
            return []
        return [s for s in self._secrets() if len(s) >= 8]  # noqa: PLR2004

    async def agent(self, agent_id: str) -> Agent:
        """The live agent. Raise ``ApiError`` 404 if it does not exist."""
        if self._reader is None:
            raise ApiError(503, "not_ready", "the chat is not running")
        agent = await self._reader.get(agent_id)
        if agent is None:
            raise ApiError(404, "agent_not_found", "no agent with this ID")
        return agent

    async def enabled_agent(self, agent_id: str) -> Agent:
        """The live agent. Raise ``ApiError`` 409 if it is turned off."""
        agent = await self.agent(agent_id)
        if not agent.enabled:
            raise ApiError(409, AGENT_OFF, "the agent is turned off")
        return agent

    # ------------------------------------------------------------ actions

    async def new_conversation(self, agent_id: str) -> str:
        """Make and record the ID of a new conversation. The agent must be on."""
        await self.enabled_agent(agent_id)
        conversation_id = uuid.uuid4().hex
        created = datetime.now(UTC).isoformat()
        await self.db().run(
            lambda c: queries.create_conversation(c, agent_id, conversation_id, created)
        )
        return conversation_id

    async def send(self, agent_id: str, conversation_id: str, text: str) -> str:
        """Submit one chat message. Return the invocation ID at once."""
        await self.enabled_agent(agent_id)
        known = await self.db().run(
            lambda c: queries.conversation_known(c, agent_id, conversation_id)
        )
        if not known:
            # Only IDs that ``new_conversation`` made open a conversation
            # queue (security review 2, L1).
            raise ApiError(
                404,
                "conversation_not_found",
                "start a conversation first; the app did not make this ID",
            )
        foreign = await self.db().run(
            lambda c: queries.foreign_conversation(c, agent_id, conversation_id)
        )
        if foreign:
            raise ApiError(
                409,
                "conversation_not_chat",
                "this conversation ID belongs to another agent or source",
            )
        request = InvocationRequest(
            agent_id,
            queries.CHAT_SOURCE,
            text=text,
            conversation_id=conversation_id,
            caller={"chat": True},
        )
        handle = await self._submit(lambda: self._router.submit(request))
        await self._raise_refusal(handle)
        return str(handle.invocation_id)

    async def review(self, agent_id: str) -> str:
        """Submit a review invocation now. Return the invocation ID.

        The review waits as a follow-up: it never cancels running work, and
        a busy agent never refuses it (design section 13.1). While a manual
        review is queued or running, a new request returns its ID.
        """
        await self.enabled_agent(agent_id)
        # The data is the same for each request. The router keeps one
        # queued or running copy, so repeated clicks queue one review.
        follow_up = FollowUp(
            "review",
            {"review": {"reason": "manual"}},
            {"review": "manual", "chat": True},
        )
        handle = await self._submit(
            lambda: self._router.submit_follow_up(agent_id, follow_up)
        )
        await self._raise_refusal(handle)
        return str(handle.invocation_id)

    async def compact(self, agent_id: str) -> dict[str, Any]:
        """Start a new history epoch now (manual compaction).

        The summary model compacts the current epoch. Its provider call
        counts against the budget of the agent, so a spent budget refuses
        the compaction.
        """
        agent = await self.enabled_agent(agent_id)
        try:
            change = await self._turns.start_epoch(agent)
        except TurnsUnavailableError as err:
            raise ApiError(503, "not_ready", str(err)) from err
        except BudgetExceededError as err:
            raise ApiError(
                409, "budget_exceeded", f"the budget blocks the compaction: {err}"
            ) from err
        except Exception as err:
            _LOG.exception("manual compaction of %s failed", agent_id)
            raise ApiError(
                502,
                "compaction_failed",
                f"the summary model failed: {type(err).__name__}: {err}",
            ) from err
        return {
            "epoch": change.epoch,
            "previous_epoch": change.previous_epoch,
            "reasons": list(change.reasons),
            "summary": change.summary,
            "model": change.summary_model,
            "summary_error": change.summary_error,
            "review_queued": bool(change.follow_ups),
        }

    async def epoch(self, agent_id: str, epoch: int) -> dict[str, Any]:
        """One epoch of the agent, with the invocation of its trace."""
        await self.agent(agent_id)
        try:
            found = await self._turns.history.epoch_trace(agent_id, epoch)
        except RuntimeError as err:
            raise ApiError(503, "not_ready", str(err)) from err
        if found is None:
            raise ApiError(404, "epoch_not_found", "no epoch with this number")
        return found

    async def _submit(self, call: Callable[[], Any]) -> Any:
        try:
            return await call()
        except RouterNotRunningError as err:
            raise ApiError(503, "not_ready", str(err)) from err

    async def _raise_refusal(self, handle: Any) -> None:
        """Raise ``ApiError`` if the router refused the invocation at once."""
        if not handle.done():
            return
        result = await handle.result()
        if result.status == "error" and result.path is None:
            code = result.error_code or "refused"
            raise ApiError(_REFUSALS.get(code, 409), code, result.error or "refused")
