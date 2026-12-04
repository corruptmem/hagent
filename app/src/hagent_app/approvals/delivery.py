"""The delivery of asynchronous operator requests (TASK-86).

An asynchronous request (``ApprovalService``, mode ``async``) holds no call.
When it leaves ``pending``, ``deliver`` gives the decision to the agent:

1. An accepted call runs again through ``ToolExecutor.execute``, with the
   stored arguments and ``ToolContext.approved_request``. So the scope
   check, the approval rules, shadow mode and the audit log apply as for
   each other call. The gate accepts only the call that the approver saw.
   ``run_at`` marks the start first: a call runs at most once. The result
   goes into the row.
2. The decision goes to the agent. A request of a code turn (origin
   ``turn``) becomes a ``request_decision`` wake reason. The wake service
   puts it into the running turn before its next model request, or the
   reason starts the next turn. The same transaction sets
   ``delivered_at``, so the reason arrives once. A request of the handler
   code (origin ``code``) starts an invocation with the source ``operator``.
   ``delivered_at`` is set first, and cleared again when the submit to the
   router fails. The router records the invocation; when it refuses the
   job later (for example the agent is off), the invocation record holds
   the refusal, and the request row keeps the decision.

At start, and then each ``RETRY_SECONDS``, ``recover`` delivers each
decided request that no agent got yet.
An accepted call whose run started before an app stop and has no result
gets the result ``approval_interrupted``: it does not run a second time.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from hagent_app.agents.service import AgentReader
from hagent_app.approvals.service import ApprovalRecord, ApprovalService
from hagent_app.router.models import InvocationRequest
from hagent_app.tools.base import ToolContext
from hagent_app.tools.executor import CODE_ORIGIN

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent
    from hagent_app.app import AppContext
    from hagent_app.approvals.component import ApprovalsComponent
    from hagent_app.code.component import CodeComponent
    from hagent_app.router import RouterComponent
    from hagent_app.storage import Database
    from hagent_app.tools.component import ToolsComponent

_LOG = logging.getLogger(__name__)


def failed(code: str, message: str) -> dict[str, Any]:
    """A failed tool result in the JSON form of ``ToolResult.to_data``."""
    return {"ok": False, "error": {"code": code, "message": message}}


INTERRUPTED = failed(
    "approval_interrupted",
    "the app stopped while the accepted call ran; check the state before you ask again",
)
# The source of the invocation of the handler code with a decision.
OPERATOR_SOURCE = "operator"
DECISION_KINDS = {"call": "operator_approval", "question": "operator_question"}

# The run of an accepted call: the record, then the tool result as JSON.
type RunCall = Callable[[ApprovalRecord], Awaitable[Mapping[str, Any]]]
# The wake reason of a turn request: the agent, the decision and the mark
# of the delivery, which runs in the transaction of the wake. False: no wake
# service takes it now.
type ToTurn = Callable[
    [str, Mapping[str, Any], Callable[[sqlite3.Connection], object]],
    Awaitable[bool],
]
# The invocation of the handler code: the agent and the decision. False:
# the router refused it.
type ToHandler = Callable[[str, Mapping[str, Any]], Awaitable[bool]]


def _now() -> str:
    return datetime.now(UTC).isoformat()


def decision_data(record: ApprovalRecord) -> dict[str, Any]:
    """The decision as the agent gets it."""
    data: dict[str, Any] = {
        "kind": DECISION_KINDS.get(record.kind, "operator_approval"),
        "request_id": record.id,
        "status": record.status,
        "asked_at": record.created_at,
        "decided_at": record.finished_at,
    }
    if record.kind == "question":
        data["question"] = record.question
        data["answer"] = record.answer
    else:
        data["tool"] = record.tool
        data["request"] = record.request
        if record.result is not None:
            data["result"] = record.result
    if record.reason:
        data["reason"] = record.reason
    return data


class RequestDelivery:
    """See the module text."""

    def __init__(
        self,
        db: Database,
        service: ApprovalService,
        *,
        run_call: RunCall,
        to_turn: ToTurn,
        to_handler: ToHandler | None = None,
    ) -> None:
        self._db = db
        self._service = service
        self._run_call = run_call
        self._to_turn = to_turn
        self._to_handler = to_handler
        # One delivery of a request at a time.
        self._locks: dict[str, tuple[asyncio.Lock, int]] = {}

    async def recover(self) -> int:
        """Deliver each decided request that no agent got yet. Return the
        count of delivered requests."""
        count = 0
        for request_id in await self._service.undelivered():
            if await self.deliver(request_id):
                count += 1
        return count

    async def deliver(self, request_id: str) -> bool:
        """Deliver one decided request. Return True when the agent got it.
        Never raise."""
        # The lock stays while a caller holds it or waits for it: a third
        # caller must not get a new lock (review D1).
        lock, users = self._locks.get(request_id, (asyncio.Lock(), 0))
        self._locks[request_id] = (lock, users + 1)
        try:
            async with lock:
                return await self._deliver(request_id)
        except Exception:
            _LOG.exception("cannot deliver operator request %s", request_id)
            return False
        finally:
            _, left = self._locks[request_id]
            if left <= 1:
                del self._locks[request_id]
            else:
                self._locks[request_id] = (lock, left - 1)

    async def _deliver(self, request_id: str) -> bool:
        record = await self._service.get(request_id)
        if (
            record is None
            or record.mode != "async"
            or record.status == "pending"
            or record.delivered_at is not None
        ):
            return False
        if record.kind == "call" and record.status == "accepted":
            record = await self._run(record)
        data = decision_data(record)
        if record.origin == "code":
            return await self._handler(record, data)
        delivered = await self._to_turn(
            record.agent_id, data, lambda conn: mark_delivered(conn, request_id)
        )
        if delivered:
            self._service.published(request_id, record.status)
        return delivered

    async def _run(self, record: ApprovalRecord) -> ApprovalRecord:
        """Run an accepted call once, and store its result."""
        if record.result is not None:
            return record
        if await self._service.claim_run(record.id):
            try:
                result = dict(await self._run_call(record))
            except Exception as err:
                _LOG.exception("the accepted call of request %s failed", record.id)
                result = failed("tool_error", str(err))
        else:
            # The run started before an app stop and left no result.
            result = dict(INTERRUPTED)
        await self._service.set_result(record.id, result)
        found = await self._service.get(record.id)
        return found if found is not None else record

    async def _handler(self, record: ApprovalRecord, data: Mapping[str, Any]) -> bool:
        if self._to_handler is None:
            return False
        claimed = await self._db.run(lambda c: mark_delivered(c, record.id))
        if not claimed:
            return False
        try:
            sent = await self._to_handler(record.agent_id, data)
        except Exception:
            _LOG.exception("cannot invoke the handler for request %s", record.id)
            sent = False
        if not sent:
            await self._db.run(lambda c: _unmark(c, record.id))
            return False
        self._service.published(record.id, record.status)
        return True


def handler_request(agent_id: str, decision: Mapping[str, Any]) -> InvocationRequest:
    """The invocation of the handler code with a decision: the source and
    the invocation kind ``operator``, and ``data.operator``."""
    return InvocationRequest(
        agent_id,
        OPERATOR_SOURCE,
        data={OPERATOR_SOURCE: dict(decision)},
        caller={"request_id": decision.get("request_id")},
    )


def mark_delivered(conn: sqlite3.Connection, request_id: str) -> bool:
    """Set ``delivered_at`` of a request once. False: it was set before."""
    cur = conn.execute(
        "UPDATE approval_requests SET delivered_at = ? WHERE id = ? AND "
        "delivered_at IS NULL",
        (_now(), request_id),
    )
    return cur.rowcount == 1


def _unmark(conn: sqlite3.Connection, request_id: str) -> None:
    conn.execute(
        "UPDATE approval_requests SET delivered_at = NULL WHERE id = ?",
        (request_id,),
    )


def replay_context(agent: Agent, record: ApprovalRecord) -> ToolContext:
    """The tool context of the run of an accepted call. A request of the
    handler code runs as a call from code: the same origin and audit row
    as the call it replaces (review B1). The run of a recorded write stays
    a shadow call, also after a switch to live (TASK-147): the approver
    accepted a write that the app records only."""
    return ToolContext(
        agent,
        invocation_id=record.invocation_id,
        source=OPERATOR_SOURCE,
        origin=CODE_ORIGIN if record.origin == "code" else None,
        approved_request=record.id,
        force_shadow=record.recorded,
    )


# How often the app delivers again each decided request that no agent got
# yet: a decision that the wake service or the router refused, and an
# expiry (review D2).
RETRY_SECONDS = 300.0


async def retry_loop(
    delivery: RequestDelivery,
    service: ApprovalService,
    interval: float = RETRY_SECONDS,
) -> None:
    """Deliver what waits from before the start, and then again each
    ``interval`` seconds. Run until cancelled."""
    while True:
        try:
            await service.expire_async()
            count = await delivery.recover()
        except Exception:
            _LOG.exception("cannot deliver the waiting operator requests")
        else:
            if count:
                _LOG.info("delivered %d waiting operator decisions", count)
        await asyncio.sleep(interval)


class DeliveryComponent:
    """Binds the delivery to the approval service, the tool executor, the
    wake service of code agents and the router. It starts after the router,
    so that ``recover`` finds the tools and the wake service running."""

    name = "operator_requests"

    def __init__(
        self,
        approvals: ApprovalsComponent,
        code: CodeComponent,
        tools: ToolsComponent,
    ) -> None:
        self._approvals = approvals
        self._code = code
        self._tools = tools
        # The router: the invocations of the handler code. The app binds it.
        self.router: RouterComponent | None = None
        self._delivery: RequestDelivery | None = None
        self._task: asyncio.Task[Any] | None = None

    @property
    def delivery(self) -> RequestDelivery | None:
        """The running delivery, or ``None``."""
        return self._delivery

    async def start(self, ctx: AppContext) -> None:
        """Bind the delivery, then deliver what waits from before."""
        service = self._approvals.service_or_none()
        if service is None:
            return
        reader = AgentReader(ctx.db)
        tools = self._tools
        code = self._code

        async def run_call(record: ApprovalRecord) -> Mapping[str, Any]:
            agent = await reader.get(record.agent_id)
            if agent is None or not agent.enabled:
                return failed("approval_stale", "the agent was deleted or turned off")
            result = await tools.executor().execute(
                replay_context(agent, record), record.tool, dict(record.arguments or {})
            )
            return result.to_data()

        async def to_turn(
            agent_id: str,
            decision: Mapping[str, Any],
            mark: Callable[[sqlite3.Connection], object],
        ) -> bool:
            waker = code.waker
            if waker is None:
                return False
            return await waker.operator_decision(agent_id, decision, mark)

        async def to_handler(agent_id: str, decision: Mapping[str, Any]) -> bool:
            router = self.router
            if router is None:
                return False
            await router.submit(handler_request(agent_id, decision))
            return True

        delivery = RequestDelivery(
            ctx.db, service, run_call=run_call, to_turn=to_turn, to_handler=to_handler
        )
        self._delivery = delivery
        service.on_decided = delivery.deliver
        self._task = asyncio.create_task(retry_loop(delivery, service))

    async def stop(self) -> None:
        """Unbind the delivery."""
        service = self._approvals.service_or_none()
        if service is not None:
            service.on_decided = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._delivery = None
