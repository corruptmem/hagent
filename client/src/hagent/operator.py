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
    """Removed. Do not call it: each call fails. Call the tool directly: the app has no
    approvals.
    """
    return call("operator.request_call", _models.OperatorRequestCall, locals())
