"""The pin tools of code agents (TASK-158).

A code agent pins a chat message that needs a response from the operator.
The operator replies to the pinned message in the chat and unpins it.
Nothing waits: the agent goes on with its work, and the reply arrives as a
chat message that names the pin.

The tools:

- ``self.pin`` pins one chat message of the agent by its message ID, or
  posts a new chat message (``text``) and pins it in one call. Each pin
  has a short title.
- ``self.unpin`` unpins a pin of the agent, when the agent resolved the
  matter in another way.
- ``self.list_pins`` lists the open pins of the agent with their replies.

Scope: the agent is the invocation agent (``ToolContext.agent``), never a
model argument. Each query of ``PinAccess`` filters by it, so a message ID
or a pin ID of another agent is ``not_found``. Only code agents have the
tools. The handler code can call them through the client library too: a
handler can find a matter that needs the operator. A dry run (a test
invocation) pins nothing. A shadow agent pins for real: a pin is an
interaction with the operator, not a change of HA (design-code-first 16).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any

from pydantic import Field, StringConstraints

from hagent_app.agents.definition import AgentDefinition
from hagent_app.harness.descriptor import Feature, has
from hagent_app.pins.store import MAX_POST_CHARS, MAX_TITLE_CHARS
from hagent_app.tools.base import (
    Args,
    Prepared,
    ShadowAction,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.scope import ScopeDeniedError
from hagent_app.tools.stores import PinAccess

PIN = "self.pin"
UNPIN = "self.unpin"
LIST_PINS = "self.list_pins"

MessageId = Annotated[
    str, StringConstraints(pattern=r"^(post-[0-9a-f]{32}|turn-[0-9]{1,18})$")
]
PinId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]


def _access(env: ToolEnv) -> PinAccess:
    if env.pins is None:
        msg = "pins are not available yet"
        raise ToolUnavailableError(msg)
    return env.pins


class _PinTool(Tool):
    group = "self"
    writes = True
    audited = True

    def available(self, definition: AgentDefinition) -> bool:
        return has(definition, Feature.PINS)

    async def shadow_action(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> ShadowAction:
        # A pin reaches the operator, not HA or a store of another agent.
        return "run"


class PinArgs(Args):
    """Arguments of ``self.pin``."""

    title: str = Field(min_length=1, max_length=MAX_TITLE_CHARS)
    text: str | None = Field(default=None, min_length=1, max_length=MAX_POST_CHARS)
    message_id: MessageId | None = None


class SelfPin(_PinTool):
    """Pin a chat message for the operator."""

    name = PIN
    description = (
        "Pin a chat message that needs a response from the operator: a fact "
        "or a decision that only the operator has. Give 'text' to post a new "
        "chat message and pin it in one call, or 'message_id' to pin one of "
        "your earlier chat messages (post-<id> from an earlier self.pin, or "
        "turn-<turn ID> for the final text of an earlier turn). 'title' is a "
        f"short title, at most {MAX_TITLE_CHARS} characters; the operator "
        "gets a notice with it. It does not wait: you get the pin_id at once. "
        "Keep working. The reply arrives later as a chat message that names "
        "the pin. Unpin it with self.unpin if you resolve it another way. Do "
        "not pin the same matter again while its pin is open."
    )
    args_model = PinArgs

    def audit_request(self, arguments: Mapping[str, Any]) -> dict[str, Any] | None:
        text = arguments.get("text")
        return {
            "title": arguments.get("title"),
            "message_id": arguments.get("message_id"),
            "text_chars": len(text) if isinstance(text, str) else None,
        }

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: PinArgs
    ) -> Prepared:
        if (args.text is None) == (args.message_id is None):
            raise ScopeDeniedError(
                "invalid_arguments", "give either text or message_id, not both"
            )
        if args.text is not None and not args.text.strip():
            raise ScopeDeniedError("invalid_arguments", "the text is blank")
        request = {
            "title": args.title,
            "message_id": args.message_id,
            "text_chars": None if args.text is None else len(args.text),
        }
        return Prepared(request, args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: PinArgs = prepared.payload
        return await _access(env).pin(
            ctx, message_id=args.message_id, text=args.text, title=args.title
        )


class UnpinArgs(Args):
    """Arguments of ``self.unpin``."""

    pin_id: PinId


class SelfUnpin(_PinTool):
    """Unpin a pin of the agent."""

    name = UNPIN
    description = (
        "Unpin one of your pins, when you resolved the matter without a "
        "reply of the operator. An unpinned pin stays unpinned."
    )
    args_model = UnpinArgs

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: UnpinArgs
    ) -> Prepared:
        return Prepared({"pin_id": args.pin_id}, args)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args: UnpinArgs = prepared.payload
        return await _access(env).unpin_own(ctx, args.pin_id)


class ListPinsArgs(Args):
    """Arguments of ``self.list_pins``: none."""


class SelfListPins(_PinTool):
    """List the open pins of the agent."""

    name = LIST_PINS
    description = (
        "List your open pins: the pin_id, the message_id, the title, the "
        "pinned message and the replies of the operator."
    )
    args_model = ListPinsArgs
    writes = False
    audited = False

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: ListPinsArgs
    ) -> Prepared:
        return Prepared({})

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await _access(env).list_own(ctx)


PIN_TOOLS: tuple[Tool, ...] = (SelfPin(), SelfUnpin(), SelfListPins())
