"""The approval flow: hold a tool call until an approver answers.

Terms:

- **Approval request**: one held tool call. It has a random 128-bit ID.
- **Answer**: accept or reject, from an action button of the notification or
  from the management API.
- **Action event**: the ``mobile_app_notification_action`` event. The HA
  Companion app fires it when a person taps an action button. Its
  ``context.user_id`` is the HA user of the registration that fired it.

Rules (design section 8, task-4 findings):

- Only the HA users in the approver list can answer. An answer from another
  user, from no user, or from the HA user of the app itself has no effect.
  The app records it in ``approval_answers``.
- The app listens only to the action event, never to the legacy
  ``ios.*`` events, so that one tap never counts twice.
- A tap on the notification body is no answer. The request stays pending.
- One conditional ``UPDATE ... WHERE status = 'pending'`` decides each
  request. The first valid answer wins. A timeout, a cancel and the app
  stop use the same statement.
- A timeout counts as a rejection (``approval_timeout``).
- If no notification reaches an approver, the request fails at once.
- After the end of a request, the app clears the notification on every
  target, with the tag.
- When the app starts, it expires every pending request. The agent turn
  that waited for it no longer exists.
- A request of a turn that started in the chat screen (source ``chat``)
  has the channel ``chat``. The app sends no notification for it. It
  waits in the chat, and an approver answers there through the management
  API. The same approver list, time limit, re-check after accept and
  records apply. An answer from a notification action has no effect on a
  chat request (``not_approver``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from hagent_app import json_text
from hagent_app.agents import AgentReader
from hagent_app.approvals.config import ApprovalsConfig
from hagent_app.approvals.notifier import ApprovalMessage, Delivery, Notifier
from hagent_app.http.events import ChangeEvents
from hagent_app.storage import Database, transaction
from hagent_app.tools.admin import CHANGE_COMMANDS, HELPER_DOMAINS
from hagent_app.tools.base import ApprovalOutcome, Prepared, ToolContext

_LOG = logging.getLogger(__name__)

ACTION_EVENT = "mobile_app_notification_action"
ACTION_ID = re.compile(r"HAGENT_(ACCEPT|REJECT)_([0-9a-f]{32})")
REQUEST_ID = re.compile(r"[0-9a-f]{32}")
ADMIN_CHANGE = "ha.admin_change"
ID_VALUE = re.compile(r"[a-z0-9_.-]{1,100}")
ADMIN_ID_KEYS = (
    "entity_id",
    "device_id",
    "area_id",
    "floor_id",
    "label_id",
    "dashboard_id",
    "url_path",
    *(f"{domain}_id" for domain in HELPER_DOMAINS),
)
TOPIC = "approvals"
NAME_CHARS = re.compile(r"[^A-Za-z0-9 _-]")
MAX_NAME_CHARS = 40
DIFF_TARGET_KINDS = frozenset(
    {"agent", "rule", "schedule", "subscription", "store", "file", "settings"}
)
MAX_LISTED = 10

type Decision = Literal["accept", "reject"]
type Via = Literal["notification", "api"]
type Channel = Literal["notify", "chat"]
CHAT_SOURCE = "chat"
type AnswerOutcome = Literal[
    "applied", "late", "not_approver", "no_user", "app_user", "unknown"
]

_COLUMNS = (
    "id, created_at, expires_at, agent_id, agent_version, invocation_id, tool, "
    "summary, request, approvers, targets, problems, status, finished_at, "
    "answered_by, answered_via, reason, diff, "
    # The channel follows from the source of the invocation: a request of a
    # chat turn goes to the chat. The invocation row never changes source.
    "CASE WHEN EXISTS (SELECT 1 FROM invocations i WHERE"
    " i.id = approval_requests.invocation_id AND i.source = 'chat')"
    " THEN 'chat' ELSE 'notify' END AS channel"
)


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ApprovalRecord:
    """One row of ``approval_requests``."""

    id: str
    created_at: str
    expires_at: str
    agent_id: str
    agent_version: int
    invocation_id: str | None
    tool: str
    summary: str
    request: Any
    approvers: list[str]
    targets: list[str]
    problems: list[str]
    status: str
    finished_at: str | None
    answered_by: str | None
    answered_via: str | None
    reason: str | None
    diff: Any = None
    channel: str = "notify"

    @classmethod
    def from_row(cls, row: Sequence[Any]) -> ApprovalRecord:
        """Build a record from a row in ``_COLUMNS`` order."""
        return cls(
            id=row[0],
            created_at=row[1],
            expires_at=row[2],
            agent_id=row[3],
            agent_version=row[4],
            invocation_id=row[5],
            tool=row[6],
            summary=row[7],
            request=json.loads(row[8]),
            approvers=json.loads(row[9]),
            targets=json.loads(row[10]),
            problems=json.loads(row[11]),
            status=row[12],
            finished_at=row[13],
            answered_by=row[14],
            answered_via=row[15],
            reason=row[16],
            diff=json.loads(row[17]) if row[17] is not None else None,
            channel=row[18],
        )

    def to_json(self) -> dict[str, Any]:
        """The JSON form for the management API."""
        return {
            "id": self.id,
            "status": self.status,
            "agent_id": self.agent_id,
            "agent_version": self.agent_version,
            "invocation_id": self.invocation_id,
            "tool": self.tool,
            "summary": self.summary,
            "request": self.request,
            "approvers": self.approvers,
            "targets": self.targets,
            "problems": self.problems,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "finished_at": self.finished_at,
            "answered_by": self.answered_by,
            "answered_via": self.answered_via,
            "reason": self.reason,
            "diff": self.diff,
            "channel": self.channel,
        }


@dataclass
class _Waiter:
    approvers: frozenset[str]
    ctx: ToolContext
    future: asyncio.Future[str] = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )


def safe_name(agent_name: str) -> str:
    """The agent name with only letters, digits, spaces, ``_`` and ``-``.

    A ``manage`` change tool can set any agent name (task-31.2 review N2).
    The filter keeps quotes, brackets and other punctuation out of the
    notification, so that a name cannot read as part of the app text.
    """
    cleaned = " ".join(NAME_CHARS.sub("", agent_name).split())[:MAX_NAME_CHARS]
    return cleaned or "(unnamed)"


def summarize(agent_name: str, tool: str, prepared: Prepared) -> str:
    """The notification text. It uses only checked services and entities.

    The text never contains free-form service data, so a model cannot write
    a misleading prompt to the approver.
    """
    lines = [f"Agent '{safe_name(agent_name)}' asks to run {tool}."]
    if tool == ADMIN_CHANGE:
        lines.extend(_admin_lines(prepared.request))
    if prepared.diff is not None:
        lines.extend(_diff_lines(prepared.diff))
    for label, values in (
        ("Services", prepared.services),
        ("Entities", prepared.entities),
    ):
        if values:
            names = sorted(values)
            more = len(names) - MAX_LISTED
            text = ", ".join(names[:MAX_LISTED])
            if more > 0:
                text += f" and {more} more"
            lines.append(f"{label}: {text}")
    return "\n".join(lines)


def _admin_lines(command: Mapping[str, Any]) -> list[str]:
    """The command type and its ID fields, if they are plain IDs.

    The type must be in the allowlist of change commands. Only fixed ID keys
    whose values match ``ID_VALUE`` go into the text, so a model cannot put
    free text in the notification.
    """
    kind = command.get("type")
    if not isinstance(kind, str) or kind not in CHANGE_COMMANDS:
        return ["Command: (not shown)"]
    lines = [f"Command: {kind}"]
    for key in ADMIN_ID_KEYS:
        value = command.get(key)
        if isinstance(value, str) and ID_VALUE.fullmatch(value):
            lines.append(f"{key}: {value}")
    return lines


def _diff_lines(diff: Any) -> list[str]:
    """The target of a manage change, if its kind and ID are plain values.

    The diff itself holds free text (a definition, a file). It stays out of
    the notification. The approval screens show it.
    """
    lines = []
    target = diff.get("target") if isinstance(diff, Mapping) else None
    if isinstance(target, Mapping):
        kind = target.get("kind")
        if isinstance(kind, str) and kind in DIFF_TARGET_KINDS:
            line = f"Target: {kind}"
            for key in ("agent_id", "id"):
                value = target.get(key)
                if isinstance(value, str) and REQUEST_ID.fullmatch(value):
                    line += f" {key}={value}"
            lines.append(line)
    lines.append("The approval screen shows the change.")
    return lines


def message_for(request_id: str, summary: str) -> ApprovalMessage:
    """The notification of one request."""
    return ApprovalMessage(
        request_id=request_id,
        tag=f"hagent-approval-{request_id}",
        title="hagent: approval needed",
        message=summary,
        accept_action=f"HAGENT_ACCEPT_{request_id}",
        reject_action=f"HAGENT_REJECT_{request_id}",
    )


class ApprovalService:
    """Approval requests, answers and their records.

    ``approvers`` returns the current approver list. ``app_user`` returns
    the HA user ID of the app's own token, or ``None`` if it is not known
    yet. The service refuses to send a request while it is ``None``.
    """

    def __init__(  # noqa: PLR0913 - keyword-only services
        self,
        db: Database,
        notifier: Notifier,
        config: ApprovalsConfig,
        *,
        app_user: Callable[[], Any],
        agents: AgentReader,
        events: ChangeEvents | None = None,
    ) -> None:
        self._db = db
        self._notifier = notifier
        self._config = config
        self._app_user = app_user
        self._agents = agents
        self._events = events
        self._waiters: dict[str, _Waiter] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._closed = False

    @property
    def notifier(self) -> Notifier:
        """The notifier that sends the requests."""
        return self._notifier

    def set_config(self, config: ApprovalsConfig) -> None:
        """Replace the approval settings. Pending requests keep their limit."""
        self._config = config

    def current_approvers(self) -> frozenset[str]:
        """The approvers of the settings, without the app's own HA user."""
        app_user = self._app_user()
        return frozenset(a for a in self._config.approvers if a != app_user)

    async def notice(self, tag: str, title: str, message: str) -> Delivery:
        """Send an information notice with no action buttons to the current
        approvers. The notice decides nothing. Never raise: a problem is
        logged and returned."""
        approvers = sorted(self.current_approvers())
        if not approvers:
            _LOG.info("no approver gets the notice %s: the list is empty", tag)
            return Delivery((), ("no approvers",))
        notice = ApprovalMessage(
            request_id=tag,
            tag=f"hagent-notice-{tag}",
            title=title,
            message=message,
            accept_action="",
            reject_action="",
            buttons=False,
        )
        try:
            delivery = await self._notifier.send(notice, approvers)
        except Exception as err:
            _LOG.exception("cannot send the notice %s", tag)
            return Delivery((), (str(err),))
        for problem in delivery.problems:
            _LOG.warning("notice %s: %s", tag, problem)
        return delivery

    # -- the gate

    async def request(
        self, ctx: ToolContext, tool: str, prepared: Prepared
    ) -> ApprovalOutcome:
        """Hold the call until an approver answers or the time runs out."""
        refusal = self._refusal()
        if refusal is not None:
            return refusal
        approvers = self.current_approvers()
        # The source comes from the turn input, never from the model.
        channel: Channel = "chat" if ctx.source == CHAT_SOURCE else "notify"

        request_id = secrets.token_hex(16)
        summary = summarize(ctx.agent.name, tool, prepared)
        message = message_for(request_id, summary)
        created = _now()
        expires = created + timedelta(seconds=self._config.timeout_seconds)
        waiter = _Waiter(approvers, ctx)
        await self._insert(
            ctx=ctx,
            request_id=request_id,
            tool=tool,
            summary=summary,
            prepared=prepared,
            approvers=approvers,
            created=created,
            expires=expires,
        )
        # Register the waiter before the send, so that a fast answer finds it.
        self._waiters[request_id] = waiter
        self._publish(request_id, "created", "pending")
        delivery = Delivery((), ())
        try:
            if channel == "chat":
                # The chat shows the request. No phone gets it, so the
                # notifier never sends or clears anything for it.
                status = await self._wait(request_id, waiter, expires)
                return await self._outcome(ctx, request_id, status, prepared)
            delivery = await self._notifier.send(message, sorted(approvers))
            await self._set_delivery(request_id, delivery)
            if not delivery.targets:
                if await self._finish(
                    request_id, "failed", reason="no notification was sent"
                ):
                    return _unavailable("no approval notification reached an approver")
                # An approver answered through the API during the send.
                status = await self._status(request_id)
            else:
                status = await self._wait(request_id, waiter, expires)
        except asyncio.CancelledError:
            await asyncio.shield(
                self._finish(request_id, "cancelled", reason="the agent turn stopped")
            )
            if channel != "chat":
                await asyncio.shield(self._notifier.clear(message, delivery.targets))
            raise
        except Exception:
            # Fail closed, also if an answer already decided the row.
            _LOG.exception("approval request %s failed", request_id)
            await self._finish(request_id, "failed", reason="internal error")
            if channel != "chat":
                await self._notifier.clear(message, delivery.targets)
            return _unavailable("the approval request failed")
        finally:
            self._waiters.pop(request_id, None)
        await self._notifier.clear(message, delivery.targets)
        return await self._outcome(ctx, request_id, status, prepared)

    def _refusal(self) -> ApprovalOutcome | None:
        """Why the service cannot send a request now, or ``None``."""
        if self._closed:
            return _unavailable("the approval service is not running")
        if self._app_user() is None:
            return _unavailable("the HA user of the app is not known yet")
        if not self.current_approvers():
            return _unavailable("no approvers are set")
        return None

    async def _outcome(
        self, ctx: ToolContext, request_id: str, status: str, prepared: Prepared
    ) -> ApprovalOutcome:
        """The gate answer for a final status.

        An accept needs a fresh agent, and a target that did not change
        (``Prepared.recheck``, task-31.2). The accepted outcome names the
        request and the approver.
        """
        if status == "accepted":
            stale = await self._stale_reason(ctx)
            if stale is None and prepared.recheck is not None:
                try:
                    stale = await prepared.recheck()
                except Exception:
                    _LOG.exception("cannot check the target after an approval")
                    stale = "the target could not be read after the approval"
            if stale is not None:
                await self._note(request_id, f"accepted, but not run: {stale}")
                return ApprovalOutcome(False, "approval_stale", stale)
            record = await self.get(request_id)
            return ApprovalOutcome(
                True,
                "approved",
                "an approver accepted the call",
                request_id=request_id,
                approver=record.answered_by if record else None,
            )
        return _OUTCOMES.get(status) or _unavailable(
            f"the approval request ended: {status}"
        )

    async def _wait(self, request_id: str, waiter: _Waiter, expires: datetime) -> str:
        # The time limit counts from the creation of the request, so a slow
        # send does not make the agent turn wait longer.
        remaining = max(0.0, (expires - _now()).total_seconds())
        try:
            async with asyncio.timeout(remaining):
                return await asyncio.shield(waiter.future)
        except TimeoutError:
            pass
        if await self._finish(request_id, "timeout", reason="no answer in time"):
            return "timeout"
        # An answer won the race with the timeout. The row holds it.
        return await self._status(request_id)

    async def _status(self, request_id: str) -> str:
        record = await self.get(request_id)
        return record.status if record else "failed"

    async def _stale_reason(self, ctx: ToolContext) -> str | None:
        """Why the definition of the call no longer holds, or ``None``.

        The scope check ran before the wait. The call may run only with the
        same live, enabled definition version.
        """
        try:
            current = await self._agents.get(ctx.agent.id)
        except Exception:
            _LOG.exception("cannot read the agent after an approval")
            return "the agent could not be read after the approval"
        if current is None:
            return "the agent was deleted during the approval"
        if not current.enabled:
            return "the agent was turned off during the approval"
        if current.version != ctx.agent.version:
            return "the agent definition changed during the approval"
        return None

    def on_agent_change(self, agent_id: str) -> None:
        """End the pending requests of an agent that changed. It must be fast."""
        if any(w.ctx.agent.id == agent_id for w in self._waiters.values()):
            self._spawn(self._cancel_stale(agent_id))

    async def _cancel_stale(self, agent_id: str) -> None:
        for request_id, waiter in list(self._waiters.items()):
            if waiter.ctx.agent.id != agent_id or waiter.future.done():
                continue
            stale = await self._stale_reason(waiter.ctx)
            if stale is None:
                continue
            won = await self._finish(request_id, "cancelled", reason=stale)
            if won and not waiter.future.done():
                waiter.future.set_result("cancelled")

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- answers

    def on_event(self, event: Mapping[str, Any]) -> None:
        """The handler of the action event. It must be fast."""
        if event.get("event_type") != ACTION_EVENT:
            return
        data = event.get("data")
        action = data.get("action") if isinstance(data, Mapping) else None
        if not isinstance(action, str):
            return
        match = ACTION_ID.fullmatch(action)
        if match is None:
            return
        decision: Decision = "accept" if match.group(1) == "ACCEPT" else "reject"
        context = event.get("context")
        user_id = context.get("user_id") if isinstance(context, Mapping) else None
        self._spawn(
            self.answer(
                match.group(2),
                decision,
                user_id if isinstance(user_id, str) else None,
                "notification",
            )
        )

    async def answer(
        self, request_id: str, decision: Decision, user_id: str | None, via: Via
    ) -> AnswerOutcome:
        """Apply one answer. Return what happened to it."""
        if not REQUEST_ID.fullmatch(request_id):
            return "unknown"
        record = await self.get(request_id)
        if record is None:
            _LOG.debug("answer for an unknown approval request")
            return "unknown"
        outcome: AnswerOutcome
        waiter = self._waiters.get(request_id)
        if user_id is None:
            outcome = "no_user"
        elif user_id == self._app_user():
            outcome = "app_user"
        elif user_id not in record.approvers or user_id not in self.current_approvers():
            outcome = "not_approver"
        elif record.channel == "chat" and via != "api":
            # A chat request is answered only in the chat (management API).
            outcome = "not_approver"
        elif waiter is None or waiter.future.done():
            outcome = "late"
        elif user_id not in waiter.approvers:
            outcome = "not_approver"
        else:
            status = "accepted" if decision == "accept" else "rejected"
            won = await self._finish(
                request_id,
                status,
                answered_by=user_id,
                answered_via=via,
                before_expiry=True,
            )
            outcome = "applied" if won else "late"
            if won and not waiter.future.done():
                waiter.future.set_result(status)
        await self._record_answer(request_id, decision, user_id, via, outcome)
        if outcome == "applied":
            _LOG.info("approval request %s: %s by an approver", request_id, decision)
        else:
            _LOG.warning(
                "approval request %s: %s answer via %s had no effect (%s)",
                request_id,
                decision,
                via,
                outcome,
            )
        return outcome

    # -- life cycle

    async def expire_pending(self, reason: str) -> int:
        """Mark every pending row as expired. Return the count."""
        now = _now().isoformat()

        def run(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "UPDATE approval_requests SET status = 'expired', finished_at = ?, "
                "reason = ? WHERE status = 'pending'",
                (now, reason),
            )
            return cur.rowcount

        return await self._db.run(run)

    async def close(self) -> None:
        """Stop: expire pending rows and wake every waiter."""
        self._closed = True
        for request_id in list(self._waiters):
            await self._finish(request_id, "expired", reason="the app stopped")
        for waiter in self._waiters.values():
            if not waiter.future.done():
                waiter.future.set_result("expired")
        for task in list(self._tasks):
            task.cancel()

    # -- reads

    async def get(self, request_id: str) -> ApprovalRecord | None:
        """One request, or ``None``."""

        def run(conn: sqlite3.Connection) -> ApprovalRecord | None:
            row = conn.execute(
                f"SELECT {_COLUMNS} FROM approval_requests WHERE id = ?",  # noqa: S608
                (request_id,),
            ).fetchone()
            return ApprovalRecord.from_row(row) if row else None

        return await self._db.run(run)

    async def list_requests(
        self,
        *,
        status: str | None = None,
        agent_id: str | None = None,
        limit: int = 100,
    ) -> list[ApprovalRecord]:
        """The newest requests first, optionally of one status and one agent."""

        def run(conn: sqlite3.Connection) -> list[ApprovalRecord]:
            sql = f"SELECT {_COLUMNS} FROM approval_requests"  # noqa: S608
            where: list[str] = []
            params: list[Any] = []
            if status is not None:
                where.append("status = ?")
                params.append(status)
            if agent_id is not None:
                where.append("agent_id = ?")
                params.append(agent_id)
            if where:
                sql += " WHERE " + " AND ".join(where)
            sql += " ORDER BY created_at DESC, id LIMIT ?"
            params.append(limit)
            return [ApprovalRecord.from_row(r) for r in conn.execute(sql, params)]

        return await self._db.run(run)

    async def answers(self, request_id: str) -> list[dict[str, Any]]:
        """Every recorded answer of one request, oldest first."""

        def run(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            rows = conn.execute(
                "SELECT received_at, decision, user_id, via, outcome "
                "FROM approval_answers WHERE request_id = ? ORDER BY id",
                (request_id,),
            )
            keys = ("received_at", "decision", "user_id", "via", "outcome")
            return [dict(zip(keys, r, strict=True)) for r in rows]

        return await self._db.run(run)

    # -- writes

    async def _insert(  # noqa: PLR0913
        self,
        *,
        ctx: ToolContext,
        request_id: str,
        tool: str,
        summary: str,
        prepared: Prepared,
        approvers: frozenset[str],
        created: datetime,
        expires: datetime,
    ) -> None:
        values = (
            request_id,
            created.isoformat(),
            expires.isoformat(),
            ctx.agent.id,
            ctx.agent.version,
            ctx.invocation_id,
            tool,
            summary,
            json_text.dumps(dict(prepared.request), default=str),
            json.dumps(sorted(approvers)),
            None
            if prepared.diff is None
            else json_text.dumps(prepared.diff, default=str),
        )

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                conn.execute(
                    "INSERT INTO approval_requests (id, created_at, expires_at, "
                    "agent_id, agent_version, invocation_id, tool, summary, request, "
                    "approvers, diff, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')",
                    values,
                )

        await self._db.run(run)

    async def _set_delivery(self, request_id: str, delivery: Delivery) -> None:
        targets = json.dumps(list(delivery.targets))
        problems = json.dumps(list(delivery.problems))

        def run(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE approval_requests SET targets = ?, problems = ? WHERE id = ?",
                (targets, problems, request_id),
            )

        await self._db.run(run)

    async def _finish(  # noqa: PLR0913 - keyword-only fields
        self,
        request_id: str,
        status: str,
        *,
        reason: str | None = None,
        answered_by: str | None = None,
        answered_via: str | None = None,
        before_expiry: bool = False,
    ) -> bool:
        """Move a pending row to ``status``. Return False if it was not pending.

        With ``before_expiry`` (an answer), the row must also be before its
        ``expires_at``. The stored limit is then a hard limit, also when the
        wall clock jumps or the event loop stalls.
        """
        now = _now().isoformat()
        sql = (
            "UPDATE approval_requests SET status = ?, finished_at = ?, reason = ?, "
            "answered_by = ?, answered_via = ? WHERE id = ? AND status = 'pending'"
        )
        params: list[Any] = [status, now, reason, answered_by, answered_via, request_id]
        if before_expiry:
            sql += " AND expires_at > ?"
            params.append(now)

        def run(conn: sqlite3.Connection) -> bool:
            cur = conn.execute(sql, params)
            return cur.rowcount == 1

        won = await self._db.run(run)
        if won:
            self._publish(request_id, "updated", status)
        return won

    async def _record_answer(
        self,
        request_id: str,
        decision: Decision,
        user_id: str | None,
        via: Via,
        outcome: AnswerOutcome,
    ) -> None:
        now = _now().isoformat()

        def run(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO approval_answers (request_id, received_at, decision, "
                "user_id, via, outcome) VALUES (?, ?, ?, ?, ?, ?)",
                (request_id, now, decision, user_id, via, outcome),
            )

        try:
            await self._db.run(run)
        except sqlite3.Error:
            _LOG.exception("cannot record an approval answer")

    async def _note(self, request_id: str, reason: str) -> None:
        def run(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE approval_requests SET reason = ? WHERE id = ?",
                (reason, request_id),
            )

        await self._db.run(run)

    def _publish(self, request_id: str, action: str, status: str) -> None:
        if self._events is not None:
            self._events.publish(TOPIC, action, request_id, {"status": status})


_OUTCOMES = {
    "rejected": ApprovalOutcome(
        False, "approval_rejected", "the approver rejected the call"
    ),
    "cancelled": ApprovalOutcome(
        False, "approval_stale", "the agent changed during the approval"
    ),
    "timeout": ApprovalOutcome(
        False, "approval_timeout", "no approver answered in time"
    ),
}


def _unavailable(message: str) -> ApprovalOutcome:
    return ApprovalOutcome(False, "approval_unavailable", message)
