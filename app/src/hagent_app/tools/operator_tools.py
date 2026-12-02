"""The ``operator`` tools: asynchronous requests to the operator (TASK-86).

A code agent asks the operator a question, or asks for an approved tool
call, and goes on. Nothing waits for the answer. The decision reaches the
agent later: a turn gets a ``request_decision`` wake reason, and the
handler code gets an invocation with the source ``operator``.

The tools:

- ``operator.ask`` asks one question: free text, or 2 to 6 options with an
  optional free-text answer. A second call with the same question while
  the first one is open gets the same request.
- ``operator.request_call`` (handler code only) runs one tool call of the
  code tool set. A call that needs approval does not fail with
  ``approval_required``: the approval gate files an asynchronous request,
  and the result has ``approval_pending`` with the request ID. A call that
  needs no approval runs at once. The inner call takes each step of the
  tool executor: the scope check, the approval rules, shadow mode and the
  audit log.

Scope: the agent is the invocation agent, never a model argument. The tools
never reach HA or a store themselves: ``operator.ask`` files a row of the
approval service, and the inner call of ``operator.request_call`` goes
through the executor. Only code agents have them. A dry run (test
invocation) files nothing.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field, JsonValue
from pydantic_ai_harness.ask_user import QuestionOption

from hagent_app.agents.definition import AgentDefinition
from hagent_app.approvals.questions import (
    MAX_OPTIONS,
    MAX_QUESTION_CHARS,
    OperatorQuestion,
)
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


class Ask(_OperatorTool):
    """Ask the operator a question."""

    name = ASK
    description = (
        "Ask the operator a short question, when you need a decision or a "
        "fact that only the operator has. Give no options for a free-text "
        "answer, or 2 to 6 options (a short label each, and an optional "
        "description); the operator can add a short text to a choice unless "
        "allow_text is false. It does not wait: you get the request_id at "
        "once. The answer arrives later as a request_decision wake reason "
        "(kind operator_question). Go on with the work that does not need "
        "the answer. Do not ask again while the question is open, and do not "
        "repeat it in each final text: the operator sees it in the Requests "
        "tab."
    )
    args_model = AskArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: AskArgs
    ) -> Prepared:
        try:
            question = OperatorQuestion(
                question=args.question,
                options=tuple(args.options),
                multi_select=args.multi_select,
                allow_text=args.allow_text,
            )
        except ValueError as err:
            raise ScopeDeniedError("invalid_arguments", str(err)) from None
        data = question.data()
        request = {
            "question_chars": len(question.question),
            "options": [o["label"] for o in data["options"]],
        }
        return Prepared(request, data)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await _access(env).ask(ctx, dict(prepared.payload))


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
