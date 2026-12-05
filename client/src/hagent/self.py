"""The ``self`` tools of the client library.

The app generates this file from its tool registry. Do not edit it.
"""

from typing import Any

from hagent import _models
from hagent._call import UNSET, Unset, call

__all__ = [
    "list_pins",
    "pin",
    "unpin",
]


def list_pins() -> Any:
    """List your open pins: the pin_id, the message_id, the title, the pinned message
    and the replies of the operator.
    """
    return call("self.list_pins", _models.SelfListPins, locals())


def pin(
    *,
    title: str,
    text: str | Unset | None = UNSET,
    message_id: str | Unset | None = UNSET,
) -> Any:
    """Pin a chat message that needs a response from the operator: a fact or a decision
    that only the operator has. Give 'text' to post a new chat message and pin it in one
    call, or 'message_id' to pin one of your earlier chat messages (post-<id> from an
    earlier self.pin, or turn-<turn ID> for the final text of an earlier turn). 'title'
    is a short title, at most 120 characters; the operator gets a notice with it. It
    does not wait: you get the pin_id at once. Keep working. The reply arrives later as
    a chat message that names the pin. Unpin it with self.unpin if you resolve it
    another way. Do not pin the same matter again while its pin is open.
    """
    return call("self.pin", _models.SelfPin, locals())


def unpin(
    *,
    pin_id: str,
) -> Any:
    """Unpin one of your pins, when you resolved the matter without a reply of the
    operator. An unpinned pin stays unpinned.
    """
    return call("self.unpin", _models.SelfUnpin, locals())
