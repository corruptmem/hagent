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
    """Ask the operator a short question, when you need a decision or a fact that only
    the operator has. Give no options for a free-text answer, or 2 to 6 options (a short
    label each, and an optional description); the operator can add a short text to a
    choice unless allow_text is false. It does not wait: you get the request_id at once.
    The answer arrives later as a request_decision wake reason (kind operator_question).
    Go on with the work that does not need the answer. Do not ask again while the
    question is open, and do not repeat it in each final text: the operator sees it in
    the Requests tab.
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
