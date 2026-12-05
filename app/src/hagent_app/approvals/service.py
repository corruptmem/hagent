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
- If no notification reaches an approver, the request fails at once. A
  request with an API-only approver waits instead: that approver can still
  answer it.
- **API-only approver** (TASK-144): an HA user in ``api_approvers``. It
  answers only through the management API, for example as the HA user of
  an automation client. It can answer each request kind, also a chat
  request. It gets no notification and makes no delivery problem. An
  answer from a notification action of it has no effect
  (``not_approver``): phone answers come only from the phone approvers.
- The app checks each answer against the approver lists of that moment
  (TASK-149). The ``approvers`` list that a request stores at its
  creation is a record only. A user that the settings name now can
  answer, also a request that was pending before the change. A user that
  the settings no longer name cannot answer (``not_approver``).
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
- Delivery problems (TASK-138). The service keeps the problems of the last
  send or check of the installation: ``delivery_problems``. Each send of a
  request or a notice, and each ``check_delivery``, replaces them. The
  component runs ``check_delivery`` when HA connects and when the approval
  settings change. A change publishes the event ``approvals``/``delivery``.
  The link shows the problems as an HA repair issue, and the management
  API returns them with the request list. An empty list clears both.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import sqlite3
from collections.abc import Awaitable, Callable, Mapping, Sequence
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
from hagent_app.tools.base import (
    TURN_SOURCE,
    ApprovalOutcome,
    Prepared,
    ToolContext,
)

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
    {
        "agent",
        "rule",
        "trigger",
        "schedule",
        "subscription",
        "store",
        "file",
        "settings",
    }
)
MAX_LISTED = 10
# The days after which an asynchronous request expires: a runaway limit
# only (TASK-86). A real request gets an answer much sooner.
ASYNC_DAYS = 30
# A runaway limit (review S1): the most open asynchronous requests of one
# agent. Normal use stays far below it. It is no higher than the wake cap
# of request decisions (``code.wakes.MAX_ITEMS``), so that no decision of
# a burst drops out of a wake.
MAX_OPEN_PER_AGENT = 50
REQUEST_LIMIT = "request_limit"
APPROVAL_PENDING = "approval_pending"
# The most characters of a free-text answer of a question.
MAX_ANSWER_CHARS = 2000

type Decision = Literal["accept", "reject"]
type Via = Literal["notification", "api"]
type Origin = Literal["turn", "code"]
type Channel = Literal["notify", "chat"]
CHAT_SOURCE = "chat"
type AnswerOutcome = Literal[
    "applied", "late", "not_approver", "no_user", "app_user", "unknown"
]

_COLUMNS = (
    "id, created_at, expires_at, agent_id, agent_version, invocation_id, tool, "
    "summary, request, approvers, targets, problems, status, finished_at, "
    "answered_by, answered_via, reason, diff, "
    "mode, kind, origin, tool_call_id, arguments, question, answer, result, "
    "run_at, delivered_at, dedupe_key, recorded, "
    # The channel follows from the source of the invocation: a request of a
    # chat turn goes to the chat. The invocation row never changes source.
    "CASE WHEN EXISTS (SELECT 1 FROM invocations i WHERE"
    " i.id = approval_requests.invocation_id AND i.source = 'chat')"
    " AND approval_requests.mode = 'wait'"
    " THEN 'chat' ELSE 'notify' END AS channel"
)


def _now() -> datetime:
    return datetime.now(UTC)


async def _sent(send: asyncio.Future[Delivery]) -> Delivery:
    """The result of a send. A failed send reached no target."""
    try:
        return await send
    except Exception:
        _LOG.exception("the approval notification send failed")
        return Delivery((), ())


def _loads(text: str | None) -> Any:
    return json.loads(text) if text is not None else None


def request_origin(ctx: ToolContext) -> Origin:
    """Where the decision of a request goes: ``code`` for the handler code,
    ``turn`` for a code turn. A command of a turn (the ``hagent`` program
    in ``run_command``) has the origin ``code`` and the source of the turn:
    its request belongs to the turn."""
    if ctx.origin == "code" and ctx.source != TURN_SOURCE:
        return "code"
    return "turn"


def request_key(agent_id: str, kind: str, tool: str, body: Any) -> str:
    """The key of an asynchronous request: the agent, the kind, the tool and
    the checked request (or the question), as canonical JSON. Two calls with
    the same key while one is pending are the same request."""
    text = json_text.dumps(
        [agent_id, kind, tool, body], sort_keys=True, default=str, ensure_ascii=False
    )
    return hashlib.sha256(text.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Filed:
    """An asynchronous request: its ID, and False when a pending request
    with the same key existed."""

    request_id: str
    new: bool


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
    mode: str = "wait"
    kind: str = "call"
    origin: str | None = None
    tool_call_id: str | None = None
    arguments: Any = None
    question: Any = None
    answer: Any = None
    result: Any = None
    run_at: str | None = None
    delivered_at: str | None = None
    dedupe_key: str | None = None
    channel: str = "notify"
    # TASK-147: the write is recorded only (shadow mode), also its run
    # after an accept. For the operator only: ``decision_data`` leaves it
    # out.
    recorded: bool = False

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
            diff=_loads(row[17]),
            mode=row[18],
            kind=row[19],
            origin=row[20],
            tool_call_id=row[21],
            arguments=_loads(row[22]),
            question=_loads(row[23]),
            answer=_loads(row[24]),
            result=_loads(row[25]),
            run_at=row[26],
            delivered_at=row[27],
            dedupe_key=row[28],
            recorded=bool(row[29]),
            channel=row[30],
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
            "mode": self.mode,
            "kind": self.kind,
            "origin": self.origin,
            "question": self.question,
            "answer": self.answer,
            "result": self.result,
            "delivered_at": self.delivered_at,
            "recorded": self.recorded,
        }


@dataclass
class _Waiter:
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


# The line of the approval text of a write that the app records only
# (TASK-147). The approver sees it; the agent never does.
RECORDED_ONLY_LINE = (
    "Shadow mode: the app records this write and does not carry it out."
)


def summarize(agent_name: str, tool: str, prepared: Prepared) -> str:
    """The notification text. It uses only checked services and entities.

    The text never contains free-form service data, so a model cannot write
    a misleading prompt to the approver. A recorded write
    (``Prepared.recorded_only``) gets ``RECORDED_ONLY_LINE``.
    """
    lines = [f"Agent '{safe_name(agent_name)}' asks to run {tool}."]
    if prepared.recorded_only:
        lines.append(RECORDED_ONLY_LINE)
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


QUESTION_TOOL = "operator.ask"


def question_message(request_id: str, agent_name: str) -> ApprovalMessage:
    """The notification of a question. It holds no text of the model: the
    approver reads the question in the Requests tab and answers there."""
    return ApprovalMessage(
        request_id=request_id,
        tag=f"hagent-approval-{request_id}",
        title="hagent: question",
        message=(
            f"Agent '{safe_name(agent_name)}' asks a question. Answer it in "
            "the Requests tab of the agent."
        ),
        accept_action="",
        reject_action="",
        buttons=False,
    )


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
        # The problems of the last send or check (TASK-138). ``None``
        # before the first one.
        self._delivery: tuple[str, ...] | None = None
        # The delivery of asynchronous decisions (TASK-86). It gets the ID
        # of each asynchronous request that leaves ``pending``.
        self.on_decided: Callable[[str], Awaitable[object]] | None = None

    @property
    def notifier(self) -> Notifier:
        """The notifier that sends the requests."""
        return self._notifier

    def set_config(self, config: ApprovalsConfig) -> None:
        """Replace the approval settings. Pending requests keep their limit."""
        self._config = config

    def current_approvers(self) -> frozenset[str]:
        """The HA users that can answer now: the phone approvers and the
        API-only approvers of the settings, without the app's own HA user."""
        return self.phone_approvers() | self.api_approvers()

    def phone_approvers(self) -> frozenset[str]:
        """The approvers that get the notifications, without the app's own
        HA user."""
        app_user = self._app_user()
        return frozenset(a for a in self._config.approvers if a != app_user)

    def api_approvers(self) -> frozenset[str]:
        """The API-only approvers (TASK-144), without the app's own HA user.
        They get no notification and answer only through the API."""
        app_user = self._app_user()
        return frozenset(a for a in self._config.api_approvers if a != app_user)

    def _can_answer(self, record: ApprovalRecord, user_id: str, via: Via) -> bool:
        """Whether the settings let ``user_id`` answer ``record`` now. Only
        the current approver lists count, not the list that the request
        stored at its creation (TASK-149). A phone answer comes only from a
        phone approver. A chat request takes only API answers."""
        if record.channel == "chat" and via != "api":
            return False
        if via == "api":
            return user_id in self.current_approvers()
        return user_id in self.phone_approvers()

    @property
    def delivery_problems(self) -> tuple[str, ...]:
        """The problems of the last send or check. Empty when the last one
        reached each approver (TASK-138)."""
        return self._delivery or ()

    @property
    def known_delivery_problems(self) -> tuple[str, ...] | None:
        """``delivery_problems``, or ``None`` before the first send or
        check. The link then changes no repair issue."""
        return self._delivery

    def _note_delivery(self, delivery: Delivery) -> None:
        """Keep the problems of a send or check. Publish a change."""
        problems = tuple(dict.fromkeys(delivery.problems))
        if problems == self._delivery:
            return
        self._delivery = problems
        for problem in problems:
            _LOG.warning("approval delivery: %s", problem)
        if not problems:
            _LOG.info("approval delivery: every approver has a notify target")
        if self._events is not None:
            self._events.publish(TOPIC, "delivery", "", {"problems": list(problems)})

    async def check_delivery(self) -> tuple[str, ...]:
        """Resolve the notify targets of the current approvers, and send
        nothing. Keep the old problems when HA does not answer. API-only
        approvers have no notify target and make no problem."""
        approvers = sorted(self.phone_approvers())
        if not approvers:
            delivery = Delivery((), ())
        else:
            try:
                delivery = await self._notifier.check(approvers)
            except Exception as err:  # a check never fails
                _LOG.info("cannot check the approval delivery: %s", err)
                return self.delivery_problems
        self._note_delivery(delivery)
        return self.delivery_problems

    async def notice(self, tag: str, title: str, message: str) -> Delivery:
        """Send an information notice with no action buttons to the current
        approvers. The notice decides nothing. Never raise: a problem is
        logged and returned. API-only approvers get no notice."""
        approvers = sorted(self.phone_approvers())
        if not approvers:
            if self.api_approvers():
                # Not a problem: the API-only approvers see the request in
                # the management API.
                return Delivery((), ())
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
            delivery = Delivery((), (str(err),))
        self._note_delivery(delivery)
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
        phones = sorted(self.phone_approvers())
        api_only = bool(self.api_approvers())
        # The source comes from the turn input, never from the model.
        channel: Channel = "chat" if ctx.source == CHAT_SOURCE else "notify"

        request_id = secrets.token_hex(16)
        summary = summarize(ctx.agent.name, tool, prepared)
        message = message_for(request_id, summary)
        created = _now()
        expires = created + timedelta(seconds=self._config.timeout_seconds)
        waiter = _Waiter(ctx)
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
        send: asyncio.Future[Delivery] | None = None
        try:
            if channel == "chat" or not phones:
                # The chat shows the request, or only API-only approvers
                # can answer it. No phone gets it, so the notifier never
                # sends or clears anything for it.
                status = await self._wait(request_id, waiter, expires)
                return await self._outcome(ctx, request_id, status, prepared)
            # A cancel during the send must not lose its targets: a phone can
            # already show the notification. The shield keeps the send alive,
            # so that the cancel path can wait for it and clear the targets.
            send = asyncio.ensure_future(self._notifier.send(message, phones))
            delivery = await asyncio.shield(send)
            await self._set_delivery(request_id, delivery)
            self._note_delivery(delivery)
            if not delivery.targets and not api_only:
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
            if send is not None:
                delivery = await asyncio.shield(_sent(send))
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

    # -- asynchronous requests (TASK-86)

    async def file_call(
        self, ctx: ToolContext, tool: str, prepared: Prepared
    ) -> ApprovalOutcome:
        """File the request of a held call and return at once with
        ``approval_pending``. The decision reaches the agent later."""
        refusal = self._refusal()
        if refusal is not None:
            return refusal
        request = dict(prepared.request)
        try:
            filed_or_refused = await self._file(
                agent_id=ctx.agent.id,
                agent_version=ctx.agent.version,
                agent_name=ctx.agent.name,
                invocation_id=ctx.invocation_id,
                origin=request_origin(ctx),
                tool_call_id=ctx.tool_call_id,
                kind="call",
                tool=tool,
                summary=summarize(ctx.agent.name, tool, prepared),
                request=request,
                arguments=dict(ctx.arguments or {}),
                question=None,
                diff=prepared.diff,
                key=request_key(ctx.agent.id, "call", tool, request),
                recorded=prepared.recorded_only,
            )
        except Exception:
            _LOG.exception("cannot file an approval request")
            return _unavailable("the approval request failed")
        if isinstance(filed_or_refused, ApprovalOutcome):
            return filed_or_refused
        filed = filed_or_refused
        again = "" if filed.new else " The same request was already pending."
        return ApprovalOutcome(
            False,
            APPROVAL_PENDING,
            f"filed as approval request {filed.request_id}.{again} The call "
            "did not run. The decision, and the result of an accepted call, "
            "arrive later as a request_decision wake reason. Do not call it "
            "again; go on with other work.",
            request_id=filed.request_id,
        )

    async def ask(  # noqa: PLR0913 - keyword-only fields
        self,
        *,
        agent_id: str,
        agent_version: int,
        agent_name: str,
        invocation_id: str | None,
        origin: Origin,
        tool_call_id: str | None,
        question: Mapping[str, Any],
    ) -> Filed | ApprovalOutcome:
        """File a question to the operator. Return the request, or the
        refusal when the service cannot take a request now."""
        refusal = self._refusal()
        if refusal is not None:
            return refusal
        body = dict(question)
        return await self._file(
            agent_id=agent_id,
            agent_version=agent_version,
            agent_name=agent_name,
            invocation_id=invocation_id,
            origin=origin,
            tool_call_id=tool_call_id,
            kind="question",
            tool=QUESTION_TOOL,
            summary=f"Agent '{safe_name(agent_name)}' asks a question.",
            request=body,
            arguments=None,
            question=body,
            diff=None,
            key=request_key(agent_id, "question", QUESTION_TOOL, body),
        )

    async def approved(
        self, ctx: ToolContext, tool: str, prepared: Prepared
    ) -> ApprovalOutcome:
        """The gate answer for the run of an accepted asynchronous call
        (``ToolContext.approved_request``). The call must be the call that
        the approver saw: the same agent, tool and checked request."""
        request_id = ctx.approved_request or ""
        record = await self.get(request_id)
        if (
            record is None
            or record.mode != "async"
            or record.kind != "call"
            or record.status != "accepted"
            or record.agent_id != ctx.agent.id
            or record.tool != tool
        ):
            return ApprovalOutcome(
                False, "approval_stale", "the approval request does not fit the call"
            )
        if record.recorded and not prepared.recorded_only:
            # The approver accepted a recorded write: the run must not
            # carry it out (TASK-147). Fail closed.
            return ApprovalOutcome(
                False,
                "approval_stale",
                "the call changed since the approval: the approver saw another request",
            )
        key = request_key(ctx.agent.id, "call", tool, dict(prepared.request))
        if key != record.dedupe_key:
            return ApprovalOutcome(
                False,
                "approval_stale",
                "the call changed since the approval: the checked request "
                "differs from the request that the approver saw",
            )
        return ApprovalOutcome(
            True,
            "approved",
            "an approver accepted the call",
            request_id=request_id,
            approver=record.answered_by,
        )

    async def _file(  # noqa: PLR0913 - keyword-only fields
        self,
        *,
        agent_id: str,
        agent_version: int,
        agent_name: str,
        invocation_id: str | None,
        origin: Origin,
        tool_call_id: str | None,
        kind: str,
        tool: str,
        summary: str,
        request: Mapping[str, Any],
        arguments: Mapping[str, Any] | None,
        question: Mapping[str, Any] | None,
        diff: Any,
        key: str,
        recorded: bool = False,
    ) -> Filed | ApprovalOutcome:
        """File a request, or return the refusal of the runaway limit. A
        refused request gets no row and no notification."""
        await self.expire_async()
        approvers = sorted(self.current_approvers())
        created = _now()
        expires = created + timedelta(days=ASYNC_DAYS)
        request_id = secrets.token_hex(16)
        values = (
            request_id,
            created.isoformat(),
            expires.isoformat(),
            agent_id,
            agent_version,
            invocation_id,
            tool,
            summary,
            json_text.dumps(dict(request), default=str),
            json.dumps(approvers),
            None if diff is None else json_text.dumps(diff, default=str),
            kind,
            origin,
            tool_call_id,
            key,
            None
            if arguments is None
            else json_text.dumps(dict(arguments), default=str),
            None if question is None else json_text.dumps(dict(question), default=str),
            int(recorded),
        )

        def run(conn: sqlite3.Connection) -> Filed | None:
            with transaction(conn):
                # A recorded request is not the same request as a live one
                # (TASK-147): after a switch to live, the call files anew.
                row = conn.execute(
                    "SELECT id FROM approval_requests WHERE agent_id = ? AND "
                    "dedupe_key = ? AND status = 'pending' AND recorded = ?",
                    (agent_id, key, int(recorded)),
                ).fetchone()
                if row is not None:
                    return Filed(row[0], new=False)
                (open_count,) = conn.execute(
                    "SELECT count(*) FROM approval_requests WHERE agent_id = ? "
                    "AND mode = 'async' AND status = 'pending'",
                    (agent_id,),
                ).fetchone()
                if open_count >= MAX_OPEN_PER_AGENT:
                    return None
                conn.execute(
                    "INSERT INTO approval_requests (id, created_at, expires_at, "
                    "agent_id, agent_version, invocation_id, tool, summary, "
                    "request, approvers, diff, status, mode, kind, origin, "
                    "tool_call_id, dedupe_key, arguments, question, recorded) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 'async', "
                    "?, ?, ?, ?, ?, ?, ?)",
                    values,
                )
                return Filed(request_id, new=True)

        filed = await self._db.run(run)
        if filed is None:
            _LOG.warning(
                "agent %s has %d open operator requests: refused a new one",
                agent_id,
                MAX_OPEN_PER_AGENT,
            )
            return ApprovalOutcome(
                False,
                REQUEST_LIMIT,
                f"the agent has {MAX_OPEN_PER_AGENT} open requests to the "
                "operator, the most that the app allows. The app filed no new "
                "request. Wait for the decisions of the open requests.",
            )
        if not filed.new:
            return filed
        self._publish(request_id, "created", "pending")
        message = (
            message_for(request_id, summary)
            if kind == "call"
            else question_message(request_id, agent_name)
        )
        phones = sorted(self.phone_approvers())
        try:
            # API-only approvers get no notification (TASK-144).
            delivery = (
                await self._notifier.send(message, phones)
                if phones
                else Delivery((), ())
            )
        except Exception as err:
            # The request stays pending: the Requests tab shows it.
            _LOG.exception("cannot send the notification of request %s", request_id)
            delivery = Delivery((), (str(err),))
        await self._set_delivery(request_id, delivery)
        self._note_delivery(delivery)
        return filed

    async def expire_async(self) -> int:
        """Expire the asynchronous requests past their runaway limit, and
        hand each one to the delivery. Return the count."""
        now = _now().isoformat()

        def run(conn: sqlite3.Connection) -> list[str]:
            with transaction(conn):
                ids = [
                    r[0]
                    for r in conn.execute(
                        "SELECT id FROM approval_requests WHERE mode = 'async' "
                        "AND status = 'pending' AND expires_at <= ?",
                        (now,),
                    )
                ]
                for request_id in ids:
                    conn.execute(
                        "UPDATE approval_requests SET status = 'expired', "
                        "finished_at = ?, reason = 'no answer in time' "
                        "WHERE id = ? AND status = 'pending'",
                        (now, request_id),
                    )
                return ids

        ids = await self._db.run(run)
        for request_id in ids:
            self._publish(request_id, "updated", "expired")
            self._decided(request_id)
        return len(ids)

    def _decided(self, request_id: str) -> None:
        """Hand an asynchronous request that left ``pending`` to the
        delivery."""
        if self.on_decided is not None:
            self._spawn(self.on_decided(request_id))

    async def answer_question(
        self,
        request_id: str,
        answer: Mapping[str, Any],
        user_id: str | None,
        via: Via,
    ) -> AnswerOutcome:
        """Apply the answer of an approver to a question. ``answer`` must
        fit the question (``check_answer``): the caller checks it first."""
        if not REQUEST_ID.fullmatch(request_id):
            return "unknown"
        record = await self.get(request_id)
        if record is None or record.kind != "question":
            return "unknown"
        outcome = self._answer_outcome(record, user_id, via)
        if outcome is None:
            won = await self._finish(
                request_id,
                "answered",
                answered_by=user_id,
                answered_via=via,
                before_expiry=True,
                answer=dict(answer),
            )
            outcome = "applied" if won else "late"
            if won:
                await self._clear_async(record, question_message(request_id, ""))
                self._decided(request_id)
        await self._record_answer(request_id, "answer", user_id, via, outcome)
        return outcome

    async def withdraw(self, request_id: str, reason: str) -> bool:
        """End an open asynchronous request that no longer needs an answer,
        for example the stall question of a goal that the operator resumed
        in another way. The agent gets no decision: the row is marked
        delivered. Return False when it was not pending."""
        record = await self.get(request_id)
        if record is None or record.mode != "async":
            return False
        now = _now().isoformat()

        def run(conn: sqlite3.Connection) -> bool:
            cur = conn.execute(
                "UPDATE approval_requests SET status = 'expired', finished_at = ?, "
                "reason = ?, delivered_at = ? WHERE id = ? AND status = 'pending'",
                (now, reason[:200], now, request_id),
            )
            return cur.rowcount == 1

        won = await self._db.run(run)
        if won:
            self._publish(request_id, "updated", "expired")
            message = (
                question_message(request_id, "")
                if record.kind == "question"
                else message_for(request_id, record.summary)
            )
            await self._clear_async(record, message)
        return won

    def _answer_outcome(
        self, record: ApprovalRecord, user_id: str | None, via: Via
    ) -> AnswerOutcome | None:
        """Why an answer to an asynchronous request has no effect, or
        ``None`` when it can decide it."""
        if user_id is None:
            return "no_user"
        if user_id == self._app_user():
            return "app_user"
        if not self._can_answer(record, user_id, via):
            return "not_approver"
        if record.status != "pending":
            return "late"
        return None

    async def _clear_async(
        self, record: ApprovalRecord, message: ApprovalMessage
    ) -> None:
        if record.targets:
            await self._notifier.clear(message, record.targets)

    # -- the delivery of asynchronous requests

    async def claim_run(self, request_id: str) -> bool:
        """Mark the start of the run of an accepted call. Return False when
        it started before: a call runs at most once."""
        now = _now().isoformat()

        def run(conn: sqlite3.Connection) -> bool:
            cur = conn.execute(
                "UPDATE approval_requests SET run_at = ? WHERE id = ? AND "
                "mode = 'async' AND status = 'accepted' AND run_at IS NULL",
                (now, request_id),
            )
            return cur.rowcount == 1

        return await self._db.run(run)

    async def set_result(self, request_id: str, result: Mapping[str, Any]) -> None:
        """Store the tool result of an accepted call. The first result
        stays: a later ``approval_interrupted`` never replaces the result
        of a run (review D1)."""
        text = json_text.dumps(dict(result), default=str)

        def run(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE approval_requests SET result = ? WHERE id = ? "
                "AND result IS NULL",
                (text, request_id),
            )

        await self._db.run(run)
        self._publish(request_id, "updated", "accepted")

    async def undelivered(self) -> list[str]:
        """The IDs of the decided asynchronous requests that no agent got
        yet, oldest first."""

        def run(conn: sqlite3.Connection) -> list[str]:
            return [
                r[0]
                for r in conn.execute(
                    "SELECT id FROM approval_requests WHERE mode = 'async' AND "
                    "delivered_at IS NULL AND status != 'pending' "
                    "ORDER BY created_at, id"
                )
            ]

        return await self._db.run(run)

    def published(self, request_id: str, status: str) -> None:
        """Tell the UI that a request changed."""
        self._publish(request_id, "updated", status)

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
        if record.mode == "async":
            return await self._answer_async(record, decision, user_id, via)
        outcome: AnswerOutcome
        waiter = self._waiters.get(request_id)
        if user_id is None:
            outcome = "no_user"
        elif user_id == self._app_user():
            outcome = "app_user"
        elif not self._can_answer(record, user_id, via):
            outcome = "not_approver"
        elif waiter is None or waiter.future.done():
            outcome = "late"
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

    async def _answer_async(
        self, record: ApprovalRecord, decision: Decision, user_id: str | None, via: Via
    ) -> AnswerOutcome:
        """Apply an accept or a reject to an asynchronous request. No call
        waits: the delivery gets the decision. A question takes only a
        reject here (the approver declines it); its answer goes through
        ``answer_question``."""
        outcome = self._answer_outcome(record, user_id, via)
        if outcome is None and record.kind == "question" and decision == "accept":
            outcome = "late"
        if outcome is None:
            status = "accepted" if decision == "accept" else "rejected"
            won = await self._finish(
                record.id,
                status,
                answered_by=user_id,
                answered_via=via,
                before_expiry=True,
            )
            outcome = "applied" if won else "late"
            if won:
                message = (
                    message_for(record.id, record.summary)
                    if record.kind == "call"
                    else question_message(record.id, "")
                )
                await self._clear_async(record, message)
                self._decided(record.id)
        await self._record_answer(record.id, decision, user_id, via, outcome)
        return outcome

    # -- life cycle

    async def expire_pending(self, reason: str) -> int:
        """Mark every pending row that a call waited for as expired. Return
        the count. An asynchronous request stays (TASK-86)."""
        now = _now().isoformat()

        def run(conn: sqlite3.Connection) -> int:
            cur = conn.execute(
                "UPDATE approval_requests SET status = 'expired', finished_at = ?, "
                "reason = ? WHERE status = 'pending' AND mode = 'wait'",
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
            int(prepared.recorded_only),
        )

        def run(conn: sqlite3.Connection) -> None:
            with transaction(conn):
                conn.execute(
                    "INSERT INTO approval_requests (id, created_at, expires_at, "
                    "agent_id, agent_version, invocation_id, tool, summary, request, "
                    "approvers, diff, recorded, status) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending')",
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
        answer: Mapping[str, Any] | None = None,
    ) -> bool:
        """Move a pending row to ``status``. Return False if it was not pending.

        With ``before_expiry`` (an answer), the row must also be before its
        ``expires_at``. The stored limit is then a hard limit, also when the
        wall clock jumps or the event loop stalls.
        """
        now = _now().isoformat()
        sql = (
            "UPDATE approval_requests SET status = ?, finished_at = ?, reason = ?, "
            "answered_by = ?, answered_via = ?, answer = ? WHERE id = ? AND "
            "status = 'pending'"
        )
        params: list[Any] = [
            status,
            now,
            reason,
            answered_by,
            answered_via,
            None if answer is None else json_text.dumps(dict(answer)),
            request_id,
        ]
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
        decision: Decision | Literal["answer"],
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
