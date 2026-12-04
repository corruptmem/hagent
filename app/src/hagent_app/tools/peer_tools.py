"""The ``peer`` tools: messages to peer agents (task-55, ADR 2026-11-24).

A **peer** is another top-level agent that the core of this agent lists in
``peers.send_to``. A message is a short text. It starts an invocation of
the receiver with the source ``peer``. Nothing waits for an answer: the
receiver answers, if it wants to, with a message of its own.

The tools:

- ``peer.list`` lists the peers of the core and whether a message can
  reach each one now.
- ``peer.send`` sends one message.

Scope: the sender is the invocation agent, never a model argument.
``authorize`` runs every check of the peer service (``PeerService.check``):
both cores allow the pair, the receiver is a live top-level agent and is
on, the depth limit and the rate limit. It submits nothing. Only ``run``
reaches ``PeerService.send``, which runs the checks again under its lock
before the submit.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import StringConstraints

from hagent_app.tools.base import (
    Args,
    Prepared,
    ShadowEntry,
    Tool,
    ToolContext,
    ToolEnv,
    ToolUnavailableError,
)
from hagent_app.tools.stores import PeerAccess

# The longest text of one message. A message is short: a fact or a question.
MAX_TEXT_CHARS = 4000

Ref = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)
]
Text = Annotated[str, StringConstraints(min_length=1, max_length=MAX_TEXT_CHARS)]


def _access(env: ToolEnv) -> PeerAccess:
    if env.peers is None:
        msg = "peer messages are not available yet"
        raise ToolUnavailableError(msg)
    return env.peers


class NoArgs(Args):
    """No arguments."""


@dataclass(frozen=True, slots=True)
class _Send:
    """The payload of a checked ``peer.send``: the arguments, and the name
    of the receiver for the result of a recorded message (TASK-146)."""

    args: SendArgs
    receiver_name: str


class PeerList(Tool):
    """List the peers of the agent."""

    name = "peer.list"
    group = "peer"
    description = (
        "List your peer agents. 'send_to' lists the agents that you may "
        "message, each with a status: ok, off, not_found, or not_accepted "
        "(it does not accept your messages). 'accept_from' lists the agents "
        "whose messages you accept. The user sets both lists in your core."
    )
    args_model = NoArgs

    async def authorize(self, ctx: ToolContext, env: ToolEnv, args: NoArgs) -> Prepared:
        _access(env)
        return Prepared({}, None)

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        return await _access(env).list_peers(ctx.agent)


class SendArgs(Args):
    """Arguments of ``peer.send``."""

    to: Ref
    text: Text


class PeerSend(Tool):
    """Send a message to a peer agent."""

    name = "peer.send"
    group = "peer"
    description = (
        "Send a short text message to a peer agent (by ID or name, from "
        "peer.list). The message starts a new invocation of the peer with "
        "source 'peer'. It does not wait: you get the invocation_id at once, "
        "and the peer pays for its own work. The peer can answer with a "
        "message of its own, which starts a new invocation of you. A message "
        "that you get has data.peer with the sender (agent_id, agent_name) "
        "and the depth of the chain. The app refuses a message that passes "
        "the depth limit or the hourly limit for the pair; do not answer "
        "every message with a message."
    )
    args_model = SendArgs
    writes = True
    audited = True

    async def authorize(
        self, ctx: ToolContext, env: ToolEnv, args: SendArgs
    ) -> Prepared:
        delivery = await _access(env).check(ctx.agent, args.to, ctx.invocation_id)
        request = {
            "to": delivery.receiver.id,
            "text_chars": len(args.text),
            "depth": delivery.depth,
        }
        return Prepared(request, _Send(args, delivery.receiver.name))

    def shadow_entries(self, prepared: Prepared) -> list[ShadowEntry]:
        # The audit request has the length of the text only. A shadow
        # message keeps the text, so that it can be compared.
        args = prepared.payload.args
        request = dict(prepared.request)
        return [
            ShadowEntry(
                kind="peer_message",
                target=str(request["to"]),
                arguments={**request, "text": args.text},
            )
        ]

    async def recorded_result(
        self, ctx: ToolContext, env: ToolEnv, prepared: Prepared
    ) -> Any:
        """The result of a live message that the router queued (TASK-146).
        The invocation ID is new and starts no invocation."""
        send: _Send = prepared.payload
        request = prepared.request
        return {
            "invocation_id": uuid.uuid4().hex,
            "to": {"id": request["to"], "name": send.receiver_name},
            "depth": request["depth"],
            "status": "queued",
        }

    async def run(self, ctx: ToolContext, env: ToolEnv, prepared: Prepared) -> Any:
        args = prepared.payload.args
        return await _access(env).send(ctx.agent, args.to, args.text, ctx.invocation_id)


PEER_TOOLS: tuple[Tool, ...] = (PeerList(), PeerSend())
