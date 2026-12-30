"""The link rule of a peer message, shared by the peer service and the router.

The peer service runs it before the submit. The router runs it again when a
queued peer message starts (task-55 review L1): the user can remove the
link, delete the sender or turn it off while the message waits. The module
imports nothing of the app, so that the router can use it without a cycle.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from hagent_app.agents.models import Agent


# The kind of a machine agent (``harness.kinds.MACHINE``). The module imports
# nothing of the app.
MACHINE_KIND = "machine"


class LinkRefusedError(Exception):
    """The link does not hold now. ``code`` is stable. With ``no_link``, the
    lists of the agents do not permit the link. The message then says something
    about the receiver, and an ``/apis`` caller must not learn it."""

    def __init__(self, code: str, message: str, *, no_link: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.no_link = no_link


async def live_link(
    read: Callable[[str], Awaitable[Agent | None]], sender_id: str, receiver_id: str
) -> tuple[Agent, Agent]:
    """The sender and the receiver as they are now, when the link holds. Raise
    ``LinkRefusedError``. A2A and ``/apis`` call it at the start of a call, and
    again after each wait: the body of the request, or the start of the machine
    (TASK-292.32)."""
    sender = await read(sender_id)
    refusal = sender_refusal(sender)
    if refusal is not None or sender is None:
        raise LinkRefusedError(*(refusal or ("peer_not_found", "no sender")))
    # Before the read of the receiver, so that the time tells nothing about an
    # agent with no link.
    if receiver_id not in sender.definition.peers.send_to:
        msg = f"the agent {receiver_id!r} is not in peers.send_to of {sender.name!r}"
        raise LinkRefusedError("peer_not_allowed", msg, no_link=True)
    receiver = await read(receiver_id)
    if receiver is None:
        msg = f"the agent {receiver_id!r} no longer exists"
        raise LinkRefusedError("peer_not_found", msg, no_link=True)
    refusal = link_refusal(sender, receiver)
    if refusal is not None:
        no_link = (
            receiver.parent_agent_id is not None
            or list_refusal(sender, receiver) is not None
        )
        raise LinkRefusedError(*refusal, no_link=no_link)
    return sender, receiver


def sender_refusal(sender: Agent | None) -> tuple[str, str] | None:
    """The code and message if the sender cannot send now, else ``None``.

    The sender must be a live top-level agent that is on, and its current
    core must turn on the ``peer`` tool group (not for a machine agent).
    """
    if sender is None:
        return "peer_not_found", "the sending agent no longer exists"
    if sender.parent_agent_id is not None:
        return (
            "peer_sub_agent",
            "a sub-agent does not talk to peer agents; use your parent",
        )
    if not sender.enabled:
        return "peer_off", f"the sending agent {sender.name!r} is turned off"
    # A machine agent has no tool groups: its peer calls go through A2A on the
    # channel, and only the lists of both agents limit them (TASK-210.6).
    if sender.definition.kind != MACHINE_KIND and not sender.definition.tools.peer:
        return (
            "tool_off",
            f"the core of {sender.name!r} no longer turns on the peer tool group",
        )
    return None


def link_refusal(sender: Agent, receiver: Agent) -> tuple[str, str] | None:
    """The code and message if the link from sender to receiver does not
    hold now, else ``None``. Both current cores must allow it, and the
    receiver must be a top-level agent that is on."""
    refusal = list_refusal(sender, receiver)
    if refusal is not None and refusal[0] == "peer_not_allowed":
        return refusal
    if receiver.parent_agent_id is not None:
        return "peer_not_found", f"{receiver.name!r} is a sub-agent, not a peer"
    if not receiver.enabled:
        return "peer_off", f"the agent {receiver.name!r} is turned off"
    return refusal


def list_refusal(sender: Agent, receiver: Agent) -> tuple[str, str] | None:
    """The code and message if a list of the two agents does not permit the
    link from sender to receiver, else ``None``. It does not look at the state
    of the agents."""
    if receiver.id not in sender.definition.peers.send_to:
        return (
            "peer_not_allowed",
            f"{receiver.name!r} is not in peers.send_to of {sender.name!r}",
        )
    if sender.id not in receiver.definition.peers.accept_from:
        return (
            "peer_not_accepted",
            f"the agent {receiver.name!r} does not accept messages from "
            f"{sender.name!r} (its peers.accept_from does not list it)",
        )
    return None
