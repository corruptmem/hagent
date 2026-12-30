"""The chat component: chat with an agent from the management UI (task-23).

Terms:

- **Chat**: the chat messages to one agent. Each agent has one chat. Each
  message is one invocation with the source ``chat`` and the fixed
  conversation ID ``chat``. The router runs the messages of an agent one at
  a time in one chat queue, outside the concurrency mode of the agent
  (design section 9.6).

A chat message goes to the harness of the agent: the inbox of a machine
agent.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol

from aiohttp import web

from hagent_app.agents import Agent, AgentReader
from hagent_app.chat import queries
from hagent_app.chat.api import ChatApi
from hagent_app.common.inboxes import ANSWERS
from hagent_app.common.people import Person, person_fields
from hagent_app.harness.descriptor import Feature, has
from hagent_app.http.errors import ApiError
from hagent_app.router.errors import AlreadySentError, RouterNotRunningError
from hagent_app.router.models import AGENT_OFF, PERSON_KEY, InvocationRequest

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.router import RouterComponent
    from hagent_app.router.component import Claim
    from hagent_app.storage import Database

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

    async def answer_inbox(self, agent_id: str, message_id: str | None) -> str:
        """The inbox of the message: the one of the question ``message_id``
        that it answers, else ``default``."""
        ...

    async def chat_item(
        self, invocation_id: str, done: Callable[[], bool]
    ) -> str | None:
        """The ID of the inbox item of the invocation, once the harness put
        it, or ``None`` when the invocation ended first."""
        ...

    async def sent_message(
        self, agent_id: str, client_id: str
    ) -> dict[str, Any] | None:
        """The answer of the send that made a message with this client ID, or
        ``None``. An ID whose delivery ended with no item is free again."""
        ...

    def claim_send(
        self, agent_id: str, client_id: str, options: dict[str, Any]
    ) -> Claim:
        """The claim of the client ID, for ``RouterComponent.submit``."""
        ...


def _answered(caller: Mapping[str, Any]) -> str | None:
    """The question that a chat message closes: by a choice (``answer``) or by
    a text (``reply_to``), or ``None``."""
    for key, field in (("answer", "message_id"), (queries.REPLY_TO, ANSWERS)):
        block = caller.get(key)
        if isinstance(block, Mapping) and isinstance(block.get(field), str):
            return str(block[field])
    return None


class ChatComponent:
    """Owns the chat routes. List it after ``router`` in ``default_components``."""

    name = "chat"

    def __init__(
        self,
        router: RouterComponent,
        *,
        secrets: Callable[[], Iterable[str]] | None = None,
    ) -> None:
        self._router = router
        self._secrets = secrets
        self._ctx: AppContext | None = None
        self._reader: AgentReader | None = None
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
        person: Person | None,
        reply_to: dict[str, Any] | None = None,
        machine: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Submit one chat message. Return the invocation ID at once.

        ``reply_to`` marks a reply of the operator to a pin (TASK-158,
        ``pins/component.py``): the pin, its title and the quoted message.

        ``machine`` holds the fields of a message to a machine agent
        (TASK-210.16): ``in_reply_to``, ``options``, ``attachments`` and
        ``answer``. The response then holds the ID of the inbox item.

        ``person`` is the person of the session (TASK-267.2), or ``None``
        when the login is off. It never comes from a body.
        """
        agent = await self.enabled_agent(agent_id)
        if has(agent.definition, Feature.INBOX):
            return await self._send_machine(agent, text, person, reply_to, machine)
        caller: dict[str, Any] = {"chat": True, PERSON_KEY: person_fields(person)}
        if reply_to is not None:
            caller[queries.REPLY_TO] = reply_to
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
        return {"invocation_id": str(handle.invocation_id)}

    def _hooks(self) -> MachineChatHooks:
        if self.machine is None:
            raise ApiError(503, "not_ready", "the machine harness does not run")
        return self.machine

    async def _send_machine(
        self,
        agent: Agent,
        text: str,
        person: Person | None,
        reply_to: dict[str, Any] | None,
        fields: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """One message to a machine agent: an inbox item (section 7.1). A send
        with the client ID of a message of the agent makes no second one
        (``machine/chat_sends.py``)."""
        machine = self._hooks()
        fields = fields or {}
        put = partial(self._put_machine, agent, text, person, reply_to, fields)
        client_id = fields.get("client_id")
        if client_id is None:
            return await put()
        while True:
            sent = await machine.sent_message(agent.id, client_id)
            if sent is not None:
                return sent
            try:
                return await put()
            except AlreadySentError:
                continue  # A send at the same time took the ID.

    async def _put_machine(
        self,
        agent: Agent,
        text: str,
        person: Person | None,
        reply_to: dict[str, Any] | None,
        fields: Mapping[str, Any],
    ) -> dict[str, Any]:
        machine = self._hooks()
        caller: dict[str, Any] = {"chat": True, PERSON_KEY: person_fields(person)}
        caller.update(
            await machine.chat_caller(
                agent.id,
                reply_to=reply_to,
                in_reply_to=fields.get("in_reply_to"),
                options=fields.get("options"),
                attachments=fields.get("attachments"),
            )
        )
        if fields.get("client_id") is not None:
            caller["client_id"] = fields["client_id"]
        if reply_to is not None:
            caller[queries.REPLY_TO] = reply_to
        if fields.get("answer") is not None:
            caller["answer"] = fields["answer"]
        request = InvocationRequest(
            agent.id,
            queries.CHAT_SOURCE,
            text=text,
            conversation_id=queries.CHAT_CONVERSATION,
            caller=caller,
            operator=True,
            inbox=await machine.answer_inbox(agent.id, _answered(caller)),
        )
        claim = (
            None
            if fields.get("client_id") is None
            else machine.claim_send(
                agent.id, fields["client_id"], caller.get("options", {})
            )
        )
        handle = await self._submit(lambda: self._router.submit(request, claim=claim))
        ident = str(handle.invocation_id)
        item = await machine.chat_item(ident, handle.done)
        await self._raise_refusal(handle)
        return {
            "invocation_id": ident,
            "item_id": item,
            "options": caller.get("options", {}),
        }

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
