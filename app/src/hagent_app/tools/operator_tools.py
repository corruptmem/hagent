"""The retired ``operator`` tools (TASK-86, TASK-158, TASK-159).

TASK-86 gave code agents asynchronous requests to the operator: a question
(``operator.ask``) and a held tool call (``operator.request_call``). Both
are gone:

- ``operator.ask`` (TASK-158): the agent posts the question in the chat
  and pins it with ``self.pin``.
- ``operator.request_call`` (TASK-159): the app has no approvals. The code
  calls the tool directly.

Each call fails with ``tool_removed`` and names what to use instead. The
tools stay in the registry, so the client library keeps the functions and
old handler code gets the clear error, not an unknown name. A turn does not
get them. They never reach HA, a store or the operator.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field, JsonValue

from hagent_app.agents.definition import AgentDefinition
from hagent_app.harness.descriptor import Feature, has
from hagent_app.tools.base import Args, Prepared, Tool, ToolContext, ToolEnv
from hagent_app.tools.scope import ScopeDeniedError

ASK = "operator.ask"
REQUEST_CALL = "operator.request_call"
ASK_REMOVED = (
    "operator.ask was removed. Post the question in the chat and pin it with "
    "self.pin (text and title; in a turn: self__pin). Keep working: the reply "
    "of the operator arrives as a chat message that names the pin"
)
REQUEST_CALL_REMOVED = (
    "operator.request_call was removed: the app has no approvals. Call the "
    "tool directly (for example ha.call_service); the scope of the agent "
    "decides each call"
)


class AskArgs(Args):
    """The old arguments of ``operator.ask``. The client library keeps the
    old function signature, so old handler code gets ``tool_removed`` and
    not a ``TypeError``. The app reads no field."""

    question: str
    options: list[JsonValue] = Field(default_factory=list)
    multi_select: bool = False
    allow_text: bool = True


class RequestCallArgs(Args):
    """The old arguments of ``operator.request_call``, for the same reason
    as ``AskArgs``. The app never runs the inner call."""

    tool: str
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


class _Retired(Tool):
    group = "operator"
    message = ""

    def available(self, definition: AgentDefinition) -> bool:
        return has(definition, Feature.CLIENT_LIBRARY)

    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: Args) -> Prepared:
        raise ScopeDeniedError("tool_removed", self.message)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        raise ScopeDeniedError("tool_removed", self.message)


class Ask(_Retired):
    """Retired (TASK-158): each call fails and names ``self.pin``."""

    name = ASK
    args_model = AskArgs
    description = (
        "Removed. Do not call it: each call fails. To ask the operator, post "
        "the question in the chat and pin it with self.pin."
    )
    message = ASK_REMOVED


class RequestCall(_Retired):
    """Retired (TASK-159): each call fails and says to call the tool."""

    name = REQUEST_CALL
    args_model = RequestCallArgs
    description = (
        "Removed. Do not call it: each call fails. Call the tool directly: "
        "the app has no approvals."
    )
    message = REQUEST_CALL_REMOVED


OPERATOR_TOOLS: tuple[Tool, ...] = (Ask(), RequestCall())
