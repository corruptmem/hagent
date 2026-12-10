"""The chat component: chat with an agent from the management UI (task-23).

Terms:

- **Chat**: the chat messages to one agent. Each agent has one chat. Each
  message is one invocation with the source ``chat`` and the fixed
  conversation ID ``chat``. The router runs the messages of an agent one at
  a time in one chat queue, outside the concurrency mode of the agent
  (design section 9.6).
A chat turn is a real turn: the same tools, scopes, budget,
history and knowledge stores as an Assist conversation. Rules do not answer
it. The component also starts a review on request, and a new history epoch
(manual compaction, design section 13.1).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterable, Mapping
from typing import TYPE_CHECKING, Any, Protocol

from aiohttp import web

from hagent_app.agents import Agent, AgentReader
from hagent_app.chat import queries
from hagent_app.chat.api import ChatApi
from hagent_app.chat.model_choice import Choice, ModelChoiceCheck
from hagent_app.code.message_model import MODEL_KEY
from hagent_app.common.errors import TurnsUnavailableError
from hagent_app.common.reviews import SYSTEM_SOURCE, FollowUp
from hagent_app.harness.descriptor import Feature, has
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError
from hagent_app.providers.errors import BudgetExceededError
from hagent_app.providers.meter import BudgetWait, OperatorTurn, current_operator
from hagent_app.router.errors import RouterNotRunningError
from hagent_app.router.models import AGENT_OFF, InvocationRequest

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.pipeline.turns import TurnsComponent
    from hagent_app.router import RouterComponent
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)
# How long a chat message of a code agent waits for the state of its turn
# before the response (TASK-68).
CODE_WAIT_SECONDS = 2.0
CODE_POLL_SECONDS = 0.05

# Router error codes of a refused chat message -> HTTP status.
_REFUSALS = {
    "agent_not_found": 404,
    AGENT_OFF: 409,
    "busy": 409,
    "queue_full": 429,
    "not_running": 503,
    # A machine agent (TASK-210.16).
    "bad_request": 400,
    "inbox_full": 409,
}


class MachineChatHooks(Protocol):
    """The machine part of a chat message (TASK-210.16, ``MachineComponent``).
    A message to a machine agent becomes a ``message`` item of its inbox."""

    async def chat_caller(
        self,
        agent_id: str,
        *,
        reply_to: Mapping[str, Any] | None,
        in_reply_to: str | None,
        options: Any,
        attachments: Any,
    ) -> dict[str, Any]:
        """The caller data of the message: the checked options with their
        declaration version, the attachments and the quoted message. Raise
        ``ApiError`` 400."""
        ...

    async def chat_item(
        self, invocation_id: str, done: Callable[[], bool]
    ) -> str | None:
        """The ID of the inbox item of the invocation, once the harness put
        it, or ``None`` when the invocation ended first."""
        ...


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
        # The state of a chat message of a code agent that waits for its
        # conversation turn (TASK-68, ``CodeComponent.chat_state``).
        self.code_state: Callable[[str], dict[str, Any] | None] | None = None
        # The operator flag of a waiting chat message of a code agent
        # (``CodeComponent.chat_operator``) and the spent budget that blocks
        # it (``budget_wait``, TASK-199). The app binds them. The flag
        # comes from the in-memory ticket of the waker, not from the stored
        # wake that the transcript reads. Both agree, because a message
        # with no ticket is never ``pending`` here.
        self.code_operator: Callable[[str], bool] = lambda _ident: False
        self.budget_wait: BudgetWait | None = None
        self.code_wait_seconds = CODE_WAIT_SECONDS
        # The checks of the model choice of a message (TASK-161).
        self.model_check = ModelChoiceCheck()
        # The inbox path of machine agents (TASK-210.16). The app binds it.
        self.machine: MachineChatHooks | None = None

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

    async def send(
        self,
        agent_id: str,
        text: str,
        *,
        reply_to: dict[str, Any] | None = None,
        choice: Choice | None = None,
        machine: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Submit one chat message. Return the invocation ID at once, and
        for a code agent the state of its turn (``turn``).

        ``reply_to`` marks a reply of the operator to a pin of a code agent
        (TASK-158, ``pins/component.py``): the pin, its title and the quoted
        message. The caller data keeps it, so the turn input names the pin.

        ``choice`` is the model choice of the operator for the message
        (TASK-161, ``model_choice.py``). ``model_check`` checks it; the
        caller data keeps it as ``model``.

        ``machine`` holds the fields of a message to a machine agent
        (TASK-210.16): ``in_reply_to``, ``options``, ``attachments``,
        ``user_id`` and ``answer``. A machine agent takes no model choice:
        its message options replace it. The response then holds the ID of
        the inbox item.
        """
        agent = await self.enabled_agent(agent_id)
        if MACHINE.owns(agent.definition):
            return await self._send_machine(agent, text, reply_to, choice, machine)
        caller: dict[str, Any] = {"chat": True}
        if reply_to is not None:
            caller[queries.REPLY_TO] = reply_to
        if choice is not None:
            chat = agent.effective.models.chat
            stored = self.model_check(
                choice,
                (chat.provider, chat.model),
                code=has(agent.definition, Feature.CONVERSATION),
                kind=agent.definition.kind,
            )
            if stored is not None:
                caller[MODEL_KEY] = stored
        request = InvocationRequest(
            agent_id,
            queries.CHAT_SOURCE,
            text=text,
            conversation_id=queries.CHAT_CONVERSATION,
            caller=caller,
            # A person sent the message (TASK-142): the turn runs while the
            # daily budget of the agent is spent.
            operator=True,
        )
        handle = await self._submit(lambda: self._router.submit(request))
        await self._raise_refusal(handle)
        body: dict[str, Any] = {"invocation_id": str(handle.invocation_id)}
        if has(agent.definition, Feature.CONVERSATION):
            body["turn"] = await self._code_turn(handle)
        return body

    async def _send_machine(
        self,
        agent: Agent,
        text: str,
        reply_to: dict[str, Any] | None,
        choice: Choice | None,
        fields: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """One message to a machine agent: an inbox item (section 7.1)."""
        if self.machine is None:
            raise ApiError(503, "not_ready", "the machine harness does not run")
        # The routes parse a choice from each body; an empty one chose
        # nothing (``model_choice.parse``).
        if choice is not None and not choice.empty:
            raise ApiError(
                400,
                "bad_request",
                "a machine agent takes no model or reasoning_effort: use options",
            )
        fields = fields or {}
        caller: dict[str, Any] = {"chat": True}
        caller.update(
            await self.machine.chat_caller(
                agent.id,
                reply_to=reply_to,
                in_reply_to=fields.get("in_reply_to"),
                options=fields.get("options"),
                attachments=fields.get("attachments"),
            )
        )
        if reply_to is not None:
            caller[queries.REPLY_TO] = reply_to
        for key in ("user_id", "answer"):
            if fields.get(key) is not None:
                caller[key] = fields[key]
        request = InvocationRequest(
            agent.id,
            queries.CHAT_SOURCE,
            text=text,
            conversation_id=queries.CHAT_CONVERSATION,
            caller=caller,
            operator=True,
        )
        handle = await self._submit(lambda: self._router.submit(request))
        ident = str(handle.invocation_id)
        item = await self.machine.chat_item(ident, handle.done)
        await self._raise_refusal(handle)
        return {
            "invocation_id": ident,
            "item_id": item,
            "options": caller.get("options", {}),
        }

    async def _code_turn(self, handle: Any) -> dict[str, Any]:
        """The state of the turn of a chat message of a code agent: the
        router hands the message to the conversation in a moment. Until
        then the message is ``queued`` (an earlier message of the chat
        runs). The ticket of a waiting message exists a moment before its
        reason, so a ticket with no reason gets a new look too."""
        ident = str(handle.invocation_id)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.code_wait_seconds
        while True:
            found = None if self.code_state is None else self.code_state(ident)
            late = loop.time() >= deadline
            if found is not None and (
                late or found["reason"] or found["state"] != "pending"
            ):
                return found
            if handle.done():
                # A refusal of the code runtime (for example code_agents
                # off) shows in the timeline, as for each chat message.
                return {"state": "ended", "reason": None, "turn_id": None}
            if late:
                return {
                    "state": "queued",
                    "reason": "an earlier message of the chat runs",
                    "turn_id": None,
                }
            await asyncio.sleep(CODE_POLL_SECONDS)

    def pending(self, invocation_id: str) -> dict[str, Any] | None:
        """The turn state of a chat message of a code agent, or ``None``."""
        return None if self.code_state is None else self.code_state(invocation_id)

    async def blocking_budget(
        self,
        agent_id: str,
        invocation_id: str,
        cache: dict[bool, dict[str, Any] | None] | None = None,
    ) -> dict[str, Any] | None:
        """The spent budget that blocks a waiting chat message of a code
        agent, or ``None`` (TASK-199). The answer depends only on the agent
        and the operator flag of the message. ``cache`` keeps the answer of
        each flag for one agent, so that one read of a timeline reads the
        budgets at most once for each flag."""
        if self.budget_wait is None:
            return None
        operator = self.code_operator(invocation_id)
        if cache is None:
            return await self.budget_wait(agent_id, operator)
        if operator not in cache:
            cache[operator] = await self.budget_wait(agent_id, operator)
        return cache[operator]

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
            SYSTEM_SOURCE,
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

        The summary model compacts the current epoch. A person starts it, so
        it is an operator turn (TASK-142): its provider call counts toward
        the spend of the agent, but a spent daily budget of the agent does
        not refuse it. A spent installation budget refuses it.
        """
        agent = await self.enabled_agent(agent_id)
        token = current_operator.set(OperatorTurn(agent.id))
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
        finally:
            current_operator.reset(token)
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
