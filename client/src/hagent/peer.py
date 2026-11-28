"""The ``peer`` tools of the client library.

The app generates this file from its tool registry. Do not edit it.
"""

from typing import Any

from hagent import _models
from hagent._call import call

__all__ = [
    "list",
    "send",
]


def list() -> Any:
    """List your peer agents. 'send_to' lists the agents that you may message, each with
    a status: ok, off, not_found, or not_accepted (it does not accept your messages).
    'accept_from' lists the agents whose messages you accept. The user sets both lists
    in your core.
    """
    return call("peer.list", _models.PeerList, locals())


def send(
    *,
    to: str,
    text: str,
) -> Any:
    """Send a short text message to a peer agent (by ID or name, from peer.list). The
    message starts a new invocation of the peer with source 'peer'. It does not wait:
    you get the invocation_id at once, and the peer pays for its own work. The peer can
    answer with a message of its own, which starts a new invocation of you. A message
    that you get has data.peer with the sender (agent_id, agent_name) and the depth of
    the chain. The app refuses a message that passes the depth limit or the hourly limit
    for the pair; do not answer every message with a message.
    """
    return call("peer.send", _models.PeerSend, locals())
