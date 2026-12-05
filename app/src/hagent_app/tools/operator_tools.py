"""The ``operator`` tools: asynchronous requests to the operator (TASK-86).

A code agent asks the operator a question, or asks for an approved tool
call, and goes on. Nothing waits for the answer. The decision reaches the
agent later: a turn gets a ``request_decision`` wake reason, and the
handler code gets an invocation with the source ``operator``.

The tools:

- ``operator.ask`` is retired (TASK-158). Each call fails with
  ``tool_removed``, and the error names ``self.pin``: the agent posts the
  question in the chat and pins it. The tool stays in the registry, so the
  client library keeps the function and old handler code gets the clear
  error, not an unknown name. A turn does not get the tool.
- ``operator.request_call`` (handler code only) runs one tool call of the
  code tool set. A call that needs approval does not fail with
  ``approval_required``: the approval gate files an asynchronous request,
  and the result has ``approval_pending`` with the request ID. A call that
  needs no approval runs at once. The inner call takes each step of the
  tool executor: the scope check, the approval rules, shadow mode and the
  audit log.

Scope: the agent is the invocation agent, never a model argument. The tools
never reach HA or a store themselves: the inner call of
``operator.request_call`` goes through the executor. Only code agents have
them. A dry run (test invocation) files nothing.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field, JsonValue
from pydantic_ai_harness.ask_user import QuestionOption

from hagent_app.agents.definition import AgentDefinition
from hagent_app.approvals.questions import MAX_OPTIONS, MAX_QUESTION_CHARS
from hagent_app.tools.base import (
    TURN_SOURCE,
    Args,
    Prepared,
    ShadowAction,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import OperatorAccess

ASK = "operator.ask"
REQUEST_CALL = "operator.request_call"


def _access(env: ToolEnv) -> OperatorAccess:
    if env.operator is None:
        msg = "requests to the operator are not available yet"
        raise ToolUnavailableError(msg)
    return env.operator


class _OperatorTool(Tool):
    group = "operator"
    writes = True
    audited = True

    def available(self, definition: AgentDefinition) -> bool:
        return definition.kind == "code"

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        # A question reaches the operator, not HA or a store. The inner call
        # of request_call takes the shadow step of its own tool.
        return "run"


class AskArgs(Args):
    """Arguments of ``operator.ask``."""

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    options: list[QuestionOption] = Field(default_factory=list, max_length=MAX_OPTIONS)
    multi_select: bool = False
    allow_text: bool = True


ASK_REMOVED = (
    "operator.ask was removed. Post the question in the chat and pin it with "
    "self.pin (text and title; in a turn: self__pin). Keep working: the reply "
    "of the operator arrives as a chat message that names the pin"
)


class Ask(_OperatorTool):
    """Retired (TASK-158): each call fails and names ``self.pin``."""

    name = ASK
    description = (
        "Removed. Do not call it: each call fails. To ask the operator, post "
        "the question in the chat and pin it with self.pin."
    )
    args_model = AskArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: AskArgs
    ) -> Prepared:
        raise ScopeDeniedError("tool_removed", ASK_REMOVED)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        raise ScopeDeniedError("tool_removed", ASK_REMOVED)


class RequestCallArgs(Args):
    """Arguments of ``operator.request_call``."""

    tool: str = Field(min_length=1, max_length=64)
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


class RequestCall(_OperatorTool):
    """Run a tool call that may need approval, without a wait."""

    name = REQUEST_CALL
    description = (
        "Run one call of another hagent tool (for example ha.call_service) "
        "that may need the approval of the operator. A call that needs no "
        "approval runs at once and you get its result. A call that needs "
        "approval does not run now: the result has the error approval_pending "
        "with the request_id. After the decision, the app runs the call (if "
        "the operator accepted it) and starts a new invocation of the handler "
        "with source 'operator' and data.operator: the request_id, the status "
        "and the result. Do not file the same call again while it is pending."
    )
    args_model = RequestCallArgs

    def available(self, definition: AgentDefinition) -> bool:
        return definition.kind == "code"

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: RequestCallArgs
    ) -> Prepared:
        if ctx.origin != "code" or ctx.source == TURN_SOURCE:
            # A turn, also a command of a turn (the hagent program), files
            # its approvals by itself.
            raise ScopeDeniedError(
                "tool_off", "operator.request_call is for the handler code only"
            )
        if args.tool.startswith("operator."):
            raise ScopeDeniedError(
                "invalid_arguments", "the inner call cannot be an operator tool"
            )
        return Prepared({"tool": args.tool}, args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: RequestCallArgs = prepared.payload
        return await _access(env).request_call(ctx, args.tool, dict(args.arguments))


OPERATOR_TOOLS: tuple[Tool, ...] = (Ask(), RequestCall())
