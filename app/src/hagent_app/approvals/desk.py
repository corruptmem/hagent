"""The operator desk: the service behind the operator tools (TASK-86).

``OperatorDesk`` implements ``OperatorAccess`` (``tools/stores.py``) over
the approval service and the tool executor. The tools call it only in
``run``, after the scope check of the executor.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from hagent_app.approvals.service import REQUEST_LIMIT, request_origin
from hagent_app.tools.base import ApprovalOutcome, ToolContext, ToolUnavailableError
from hagent_app.tools.stores import StoreError

if TYPE_CHECKING:
    from hagent_app.approvals.component import ApprovalsComponent
    from hagent_app.tools.executor import ToolExecutor

ASKED = (
    "The operator gets the question. The answer arrives later as a "
    "request_decision wake reason (or, for the handler code, as an "
    "invocation with source 'operator'). Go on with other work; do not ask "
    "again."
)
OPEN = "The same question is already open. Do not ask again."


class OperatorDesk:
    """See the module text."""

    def __init__(
        self, approvals: ApprovalsComponent, executor: Callable[[], ToolExecutor]
    ) -> None:
        self._approvals = approvals
        self._executor = executor

    async def ask(self, ctx: ToolContext, question: dict[str, Any]) -> dict[str, Any]:
        """File a question of the context agent."""
        service = self._approvals.service_or_none()
        if service is None:
            msg = "the approvals component is not running"
            raise ToolUnavailableError(msg)
        filed = await service.ask(
            agent_id=ctx.agent.id,
            agent_version=ctx.agent.version,
            agent_name=ctx.agent.name,
            invocation_id=ctx.invocation_id,
            origin=request_origin(ctx),
            tool_call_id=ctx.tool_call_id,
            question=question,
        )
        if isinstance(filed, ApprovalOutcome):
            if filed.code == REQUEST_LIMIT:
                raise StoreError(REQUEST_LIMIT, filed.message)
            raise ToolUnavailableError(filed.message)
        return {
            "request_id": filed.request_id,
            "status": "pending",
            "note": ASKED if filed.new else OPEN,
        }

    async def request_call(
        self, ctx: ToolContext, tool: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        """Run one call of the code tool set. A call that needs approval
        files an asynchronous request (``deferred``)."""
        return await run_deferred(self._executor(), ctx, tool, arguments)


async def run_deferred(
    executor: ToolExecutor, ctx: ToolContext, tool: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """Run one call of the code tool set with a ``deferred`` context: a call
    that needs approval files an asynchronous request. Return the data of a
    good call. A failed call (also ``approval_pending``) raises its code, so
    that ``operator.request_call`` fails with it."""
    code_executor = executor.for_code(deferred_approvals=True)
    result = await code_executor.execute(replace(ctx, deferred=True), tool, arguments)
    if not result.ok:
        raise StoreError(result.error_code or "tool_error", result.error or "")
    return {"result": result.data}
