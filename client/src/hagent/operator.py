"""The ``operator`` tools of the client library.

The app generates this file from its tool registry. Do not edit it.
"""

import builtins
from typing import Any

from hagent import _models
from hagent._call import UNSET, Unset, call

__all__ = [
    "ask",
    "request_call",
]


def ask(
    *,
    question: str,
    options: builtins.list[Any] | Unset = UNSET,
    multi_select: bool | Unset = UNSET,
    allow_text: bool | Unset = UNSET,
) -> Any:
    """Removed. Do not call it: each call fails. To ask the operator, post the question
    in the chat and pin it with self.pin.
    """
    return call("operator.ask", _models.OperatorAsk, locals())


def request_call(
    *,
    tool: str,
    arguments: builtins.dict[str, Any] | Unset = UNSET,
) -> Any:
    """Run one call of another hagent tool (for example ha.call_service) that may need
    the approval of the operator. A call that needs no approval runs at once and you get
    its result. A call that needs approval does not run now: the result has the error
    approval_pending with the request_id. After the decision, the app runs the call (if
    the operator accepted it) and starts a new invocation of the handler with source
    'operator' and data.operator: the request_id, the status and the result. Do not file
    the same call again while it is pending.
    """
    return call("operator.request_call", _models.OperatorRequestCall, locals())
