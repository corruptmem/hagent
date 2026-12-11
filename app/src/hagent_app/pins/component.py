"""The pins component: pinned chat messages of code agents (TASK-158).

A code agent pins a chat message that needs a response from the operator
(``self.pin``). The operator replies to the pinned message in the chat, and
unpins it. Nothing waits: the agent goes on with its work. A reply is a
chat message with a ``reply_to`` reference. It starts or joins a turn as
each chat message does, and the turn input names the pin and quotes the
message.

The component serves three parts of the app:

- the ``self`` pin tools (``tools/pin_tools.py``), through ``PinAccess``
  (``tools/stores.py``). Each method takes the agent from the tool
  context, never from the model arguments;
- the routes of the management API (``pins/api.py``);
- the link: ``link_pins`` gives the open pins of an agent for its HA
  sensor. Each change publishes the change event ``pins`` with the agent
  ID, so the link sends the snapshot again;
- the messages of machine agents (TASK-210.16): ``machine_notice`` sends
  the notice of a pinned or ``notify`` message, also as a critical notice,
  and ``pins_changed`` publishes their pin changes. ``machine_unpin``
  (bound by the app) unpins a pin of a machine agent, so that its open
  question becomes ``withdrawn``.

See ``pins/store.py`` for the terms.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents import Agent, AgentReader
from hagent_app.code import turn_rows
from hagent_app.harness.descriptor import Feature, has
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError
from hagent_app.pins import store
from hagent_app.pins.notify import HaPinNotifier, PinNotice, PinNotifier, PinTargets
from hagent_app.pins.phones import MobileAppPhones, Phones
from hagent_app.storage.database import transaction
from hagent_app.tools.base import TURN_SOURCE, ToolContext, ToolUnavailableError
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.app import AppContext
    from hagent_app.chat.component import ChatComponent
    from hagent_app.chat.model_choice import Choice
    from hagent_app.http.events import ChangeEvents
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)
TOPIC = "pins"
OPERATOR = "operator"
PINNED = (
    "The message is pinned. The operator gets a notice. Go on with the work "
    "that does not need the answer. The reply arrives later as a chat "
    "message that names this pin. Unpin it with self.unpin if you resolve it "
    "another way."
)
ALREADY = "The message was already pinned. The open pin stays, with its title."
# The runaway guard of the pin notices: at most MAX_NOTICES notices for each
# agent in NOTICE_WINDOW seconds. Above that, the app logs the pin and sends
# no notice. The pin itself works. The limit is far above normal use: it
# only stops a loop of pins.
MAX_NOTICES = 10
NOTICE_WINDOW = 3600.0
REDACTED = "[redacted]"


def _now() -> str:
    return datetime.now(UTC).isoformat()


def turn_of(agent_id: str, invocation_id: str | None) -> int | None:
    """The turn ID of the invocation ID of a turn, or ``None``."""
    prefix = turn_rows.invocation_id(agent_id, 0)[:-1]
    if invocation_id is None or not invocation_id.startswith(prefix):
        return None
    tail = invocation_id.removeprefix(prefix)
    return int(tail) if tail.isdigit() else None


class PinsComponent:
    """See the module text. List it after ``chat`` in the components."""

    name = "pins"

    def __init__(
        self,
        chat: ChatComponent,
        events: ChangeEvents | None = None,
        *,
        trust_any_peer: Callable[[], bool] = lambda: False,
    ) -> None:
        self._chat = chat
        self._events = events
        self.trust_any_peer = trust_any_peer
        # The notice of a new pin. ``start`` builds ``HaPinNotifier`` from
        # ``targets`` (the setting ``pin_notify``) and ``phones`` (the phone
        # path, by default ``MobileAppPhones``) when no test set a notifier.
        self.notifier: PinNotifier | None = None
        self.targets: Callable[[], PinTargets] | None = None
        self.phones: Phones | None = None
        self._db: Database | None = None
        self._reader: AgentReader | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        # The guard of the notices: the send times of each agent.
        self.clock: Callable[[], float] = time.monotonic
        self._sent: dict[str, deque[float]] = {}
        # The unpin of a machine agent (``Messages.unpin``): (agent ID, pin
        # ID, by) -> changed. The app binds it.
        self.machine_unpin: Callable[[str, str, str], Awaitable[bool]] | None = None

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        from hagent_app.pins.api import PinsApi  # noqa: PLC0415 - cycle

        return PinsApi(self).routes()

    async def start(self, ctx: AppContext) -> None:
        """Bind the database and build the notifier."""
        self.bind(ctx.db)
        if self.notifier is None and self.targets is not None:
            phones = self.phones or MobileAppPhones(ctx.ha, ctx.states)
            self.notifier = HaPinNotifier(ctx.ha, self.targets, lambda: phones)

    def bind(self, db: Database) -> None:
        """Bind the database (``start``, and tests without an app)."""
        self._db = db
        self._reader = AgentReader(db)

    async def stop(self) -> None:
        """Wait for the notices that run, then release the database."""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._db = None
        self._reader = None

    # ------------------------------------------------------------ helpers

    def db(self) -> Database:
        """The database. Raise ``ToolUnavailableError`` before start."""
        if self._db is None:
            msg = "the pins do not run yet"
            raise ToolUnavailableError(msg)
        return self._db

    def secrets(self) -> list[str]:
        """The values that a response must never show (as in the chat)."""
        return self._chat.secrets()

    def _publish(self, agent_id: str, action: str) -> None:
        if self._events is not None:
            self._events.publish(TOPIC, action, agent_id, {})

    def redact(self, text: str) -> str:
        """``text`` with each secret value replaced (for the notice and the
        HA sensor, which do not go through the JSON redaction)."""
        for secret in self.secrets():
            if secret:
                text = text.replace(secret, REDACTED)
        return text

    def _may_notify(self, agent_id: str) -> bool:
        """Count one notice of the agent. ``False`` above the guard."""
        now = self.clock()
        sent = self._sent.setdefault(agent_id, deque())
        while sent and now - sent[0] >= NOTICE_WINDOW:
            sent.popleft()
        if len(sent) >= MAX_NOTICES:
            return False
        sent.append(now)
        return True

    def _notify(self, agent: Agent, pin_id: str, title: str) -> None:
        notifier = self.notifier
        if notifier is None:
            return
        if not self._may_notify(agent.id):
            _LOG.warning(
                "pin %s of agent %s: no notice, the agent sent %d pin notices "
                "in the last hour (the limit)",
                pin_id,
                agent.id,
                MAX_NOTICES,
            )
            return
        notice = PinNotice(agent.id, agent.name, pin_id, self.redact(title))
        task = asyncio.create_task(notifier.pin_added(notice))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------ machine

    def pins_changed(self, agent_id: str, action: str) -> None:
        """A pin of a machine message changed (``Messages``)."""
        self._publish(agent_id, action)

    async def machine_notice(
        self,
        agent_id: str,
        *,
        pin_id: str | None,
        message_id: str,
        title: str,
        level: str,
    ) -> str:
        """The notice of a machine message (design-machine section 5.7.5).
        Return the notice state: ``none`` (no notifier), ``no_target`` (the
        setting ``pin_notify`` names nobody, so nothing goes out),
        ``limited`` (the runaway guard held it back), ``downgraded``
        (``critical`` went out as ``normal``: the agent has no
        ``machine.notify_critical``) or ``sent`` (it goes to the targets; a
        later send problem is only in the log). Critical notices count
        against the same guard. A notice with no target does not count."""
        if self.notifier is None or self._reader is None:
            return "none"
        agent = await self._reader.get(agent_id)
        if agent is None:
            return "none"
        if self.targets is not None:
            targets = self.targets()
            if not targets.users and not targets.services:
                return "no_target"
        if not self._may_notify(agent_id):
            _LOG.warning(
                "message %s of agent %s: no notice, the agent sent %d notices "
                "in the last hour (the limit)",
                message_id,
                agent_id,
                MAX_NOTICES,
            )
            return "limited"
        allowed = agent.definition.machine.notify_critical
        critical = level == "critical" and allowed
        notice = PinNotice(
            agent.id,
            agent.name,
            pin_id or "",
            self.redact(title),
            message_id=message_id.removeprefix(store.POST_PREFIX),
            critical=critical,
        )
        task = asyncio.create_task(self.notifier.pin_added(notice))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        if level == "critical" and not allowed:
            return "downgraded"
        return "sent"

    async def code_agent(self, agent_id: str) -> Agent:
        """The live code agent. Raise ``ApiError`` 404 when there is none."""
        if self._reader is None:
            raise ApiError(503, "not_ready", "the pins do not run yet")
        agent = await self._reader.get(agent_id)
        if agent is None or not has(agent.definition, Feature.PINS):
            raise ApiError(404, "agent_not_found", "no code agent with this ID")
        return agent

    # ------------------------------------------------------------ tools

    async def pin(
        self,
        ctx: ToolContext,
        *,
        message_id: str | None,
        text: str | None,
        title: str,
        app: bool = False,
    ) -> dict[str, Any]:
        """Pin a chat message of the context agent, or post ``text`` and pin
        it. Raise ``StoreError``. ``app``: a pin of the app (the stall pin),
        which may go over the pin limit and may use the stall title."""
        agent = ctx.agent
        clean = _checked(store.clean_title, title)
        if not app and clean == store.STALL_TITLE:
            msg = "the app keeps this title for its stall pin: use another title"
            raise StoreError("invalid_arguments", msg)
        now = _now()
        turn_id = turn_of(agent.id, ctx.invocation_id)
        origin = "turn" if ctx.source == TURN_SOURCE else "code"

        def run(conn: Any) -> tuple[str, str, bool]:
            with transaction(conn):
                target = message_id
                if text is not None:
                    full = store.open_count(conn, agent.id) >= store.MAX_OPEN_PINS
                    if full and not app:
                        # Post nothing when the pin cannot follow.
                        raise store.PinError("pin_limit", _limit_text())
                    target = store.add_post(
                        conn,
                        agent.id,
                        text,
                        origin=origin,
                        turn_id=turn_id,
                        invocation_id=ctx.invocation_id,
                        at=now,
                    )
                assert target is not None  # noqa: S101 - the tool checks it
                pin_id, new = store.pin(
                    conn, agent.id, target, clean, now, limit=not app
                )
                return pin_id, target, new

        try:
            pin_id, target, new = await self.db().run(run)
        except store.PinError as err:
            raise StoreError(err.code, err.message) from None
        if new:
            self._publish(agent.id, "pinned")
            self._notify(agent, pin_id, clean)
        return {
            "pin_id": pin_id,
            "message_id": target,
            "new": new,
            "note": PINNED if new else ALREADY,
        }

    async def unpin_own(self, ctx: ToolContext, pin_id: str) -> dict[str, Any]:
        """Unpin a pin of the context agent. Raise ``StoreError``. The agent
        cannot unpin the stall pin: the operator unpins it, replies to it or
        resumes the goal (TASK-159 review N3)."""
        agent_id = ctx.agent.id
        now = _now()

        def run(conn: Any) -> bool:
            with transaction(conn):
                found = conn.execute(
                    "SELECT title FROM code_pins WHERE id = ? AND agent_id = ?",
                    (pin_id, agent_id),
                ).fetchone()
                if found is not None and found[0] == store.STALL_TITLE:
                    raise store.PinError(
                        "stall_pin",
                        "the stall pin waits for the operator: only the operator "
                        "unpins it, replies to it or resumes the goal",
                    )
                return store.unpin(conn, agent_id, pin_id, store.AGENT_UNPIN, now)

        try:
            changed = await self.db().run(run)
        except store.PinError as err:
            raise StoreError(err.code, err.message) from None
        if changed:
            self._publish(agent_id, "unpinned")
        return {"pin_id": pin_id, "open": False, "changed": changed}

    async def list_own(self, ctx: ToolContext) -> dict[str, Any]:
        """The open pins of the context agent with their replies."""
        agent_id = ctx.agent.id
        pins = await self.db().run(
            lambda c: store.list_pins(c, agent_id, open_only=True)
        )
        return {
            "pins": [_for_agent(p) for p in pins],
            "limit": store.MAX_OPEN_PINS,
        }

    # ------------------------------------------------------------ goal

    async def ask(
        self, agent: Agent, invocation_id: str | None, text: str, title: str
    ) -> str:
        """Post ``text`` of the app in the chat of ``agent`` and pin it: the
        stall question of a goal (TASK-159). Return the pin ID. The pin may
        go over the pin limit. Raise ``StoreError``."""
        ctx = ToolContext(agent, invocation_id=invocation_id, source=TURN_SOURCE)
        pinned = await self.pin(ctx, message_id=None, text=text, title=title, app=True)
        return str(pinned["pin_id"])

    async def withdraw(self, agent_id: str, pin_id: str) -> None:
        """Unpin a stall pin for the agent. An unknown ID changes nothing."""
        now = _now()

        def run(conn: Any) -> bool:
            try:
                return store.unpin(conn, agent_id, pin_id, store.AGENT_UNPIN, now)
            except store.PinError:
                return False

        if await self.db().run(run):
            self._publish(agent_id, "unpinned")

    async def answered(self, agent_id: str, pin_id: str) -> bool:
        """True if the operator replied to the pin or unpinned it. An
        unknown ID gives False."""
        found = await self.db().run(lambda c: store.get(c, agent_id, pin_id))
        if found is None:
            return False
        if found["reply_count"] > 0:
            return True
        return not found["open"] and found["unpinned_by"] != store.AGENT_UNPIN

    # ------------------------------------------------------------ link

    async def link_pins(self, agent_id: str) -> dict[str, Any]:
        """The open pins of an agent for its HA sensor: the count and the
        titles, oldest first."""
        titles = await self.db().run(lambda c: store.open_titles(c, agent_id))
        return {"open": len(titles), "titles": [self.redact(t) for t in titles]}

    # ------------------------------------------------------------ prompt

    async def open_for_prompt(self, agent_id: str) -> list[dict[str, Any]]:
        """The open pins of an agent for the turn prompt: ID, message ID,
        title, time and reply count."""
        pins = await self.db().run(
            lambda c: store.list_pins(c, agent_id, open_only=True)
        )
        return [
            {
                "pin_id": p["id"],
                "message_id": p["message_id"],
                "title": p["title"],
                "pinned_at": p["pinned_at"],
                "replies": p["reply_count"],
            }
            for p in reversed(pins)
        ]

    # ------------------------------------------------------------ API

    async def agent_pins(
        self, agent_id: str, *, open_only: bool, limit: int
    ) -> list[dict[str, Any]]:
        """The pins of one code agent, newest first."""
        await self.code_agent(agent_id)
        return await self.db().run(
            lambda c: store.list_pins(c, agent_id, open_only=open_only, limit=limit)
        )

    async def open_pins(self) -> list[dict[str, Any]]:
        """The open pins of all agents, newest first."""
        return await self.db().run(store.open_pins_all)

    async def _pin_of(self, agent_id: str, pin_id: str) -> dict[str, Any]:
        found = await self.db().run(lambda c: store.get(c, agent_id, pin_id))
        if found is None:
            raise ApiError(404, "pin_not_found", "the agent has no pin with this ID")
        return found

    async def reply(  # noqa: PLR0913 - keyword-only options
        self,
        agent_id: str,
        pin_id: str,
        text: str,
        *,
        unpin: bool,
        user: str | None,
        choice: Choice | None = None,
    ) -> dict[str, Any]:
        """Send a reply of the operator to a pin as a chat message. Store
        the reply only after the chat accepted the message."""
        agent = await self.code_agent(agent_id)
        found = await self._pin_of(agent_id, pin_id)
        message = found["message"] or {}
        quote = str(message.get("text") or "")
        reply_to = {
            "pin_id": pin_id,
            "message_id": found["message_id"],
            "title": found["title"],
            "quote": quote[: store.QUOTE_CHARS],
            "quote_cut": len(quote) > store.QUOTE_CHARS,
            "unpinned": unpin or not found["open"],
            # The time of the pinned message, for the reply line (TASK-161).
            "at": message.get("at"),
        }
        if unpin and found["kind"] == "question" and found["state"] == "open":
            # The reply closes this question of a machine agent, so the
            # operator cannot remove it from the inbox (TASK-210.26).
            reply_to["answers_question"] = found["message_id"]
        # ``choice``: the model choice of the reply (TASK-161).
        sent = await self._chat.send(agent_id, text, reply_to=reply_to, choice=choice)
        now = _now()
        by = user or OPERATOR
        # A machine agent unpins through its messages, so that an open
        # question of the pin becomes ``withdrawn`` (TASK-210.16).
        machine = self.machine_unpin is not None and MACHINE.owns(agent.definition)

        def run(conn: Any) -> bool:
            with transaction(conn):
                store.add_reply(
                    conn,
                    agent_id,
                    pin_id,
                    invocation_id=sent["invocation_id"],
                    user_id=user,
                    text=text,
                    at=now,
                )
                return (
                    unpin
                    and not machine
                    and store.unpin(conn, agent_id, pin_id, by, now)
                )

        unpinned = await self.db().run(run)
        if unpin and machine and self.machine_unpin is not None:
            unpinned = await self.machine_unpin(agent_id, pin_id, by)
        self._publish(agent_id, "unpinned" if unpinned else "replied")
        return {**sent, "pin": await self._pin_of(agent_id, pin_id)}

    async def unpin_by_operator(
        self, agent_id: str, pin_id: str, user: str | None
    ) -> dict[str, Any]:
        """Unpin a pin of an agent. An unpinned pin stays unpinned."""
        agent = await self.code_agent(agent_id)
        await self._pin_of(agent_id, pin_id)
        now = _now()
        if self.machine_unpin is not None and MACHINE.owns(agent.definition):
            # A machine agent: an open question of the pin is withdrawn.
            await self.machine_unpin(agent_id, pin_id, user or OPERATOR)
            return await self._pin_of(agent_id, pin_id)
        changed = await self.db().run(
            lambda c: store.unpin(c, agent_id, pin_id, user or OPERATOR, now)
        )
        if changed:
            self._publish(agent_id, "unpinned")
        return await self._pin_of(agent_id, pin_id)


def _limit_text() -> str:
    return (
        f"you have {store.MAX_OPEN_PINS} open pins, the limit. Unpin a "
        "resolved pin with self.unpin first"
    )


def _checked(check: Callable[[str], str], value: str) -> str:
    try:
        return check(value)
    except store.PinError as err:
        raise StoreError(err.code, err.message) from None


def _for_agent(pin: dict[str, Any]) -> dict[str, Any]:
    """The tool form of one pin: no HA user IDs."""
    return {
        "pin_id": pin["id"],
        "message_id": pin["message_id"],
        "title": pin["title"],
        "pinned_at": pin["pinned_at"],
        "message": (pin["message"] or {}).get("text"),
        "reply_count": pin["reply_count"],
        "replies": [{"text": r["text"], "at": r["at"]} for r in pin["replies"]],
    }
