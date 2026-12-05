"""The path of each call from the library to the app.

The bootstrap of the worker puts the module ``_hagent_channel`` in
``sys.modules``. Its function ``call(tool, args)`` sends one ``call`` frame
and returns the reply of the app. The frame holds the tool name and the
arguments only: the app takes the agent and the invocation from the channel.

Outside a worker, in a command of a code turn (``run_command``), the library
uses the channel of the command (``hagent._socket``). There a write
is a dry run unless the process sets ``HAGENT_LIVE=1``.
"""

import enum
import sys
from typing import Any

from pydantic import BaseModel, ValidationError

from hagent import _socket

CHANNEL_MODULE = "_hagent_channel"


class ToolError(Exception):
    """The app refused a call, or the call failed. ``code`` is stable.

    Codes include ``no_invocation``, ``tool_removed`` (a retired tool),
    ``tool_call_limit``, ``model_call_limit``, ``invalid_arguments``,
    ``unknown_tool``, ``tool_off``, ``result_too_large``, ``call_failed``
    (a failure in the app), the scope codes of the tool, and ``no_channel``
    outside the worker of a code agent.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class Unset(enum.Enum):
    """The type of ``UNSET``: an argument that the caller did not give."""

    UNSET = enum.auto()


UNSET = Unset.UNSET


def call(tool: str, model: type[BaseModel], arguments: dict[str, Any]) -> Any:
    """Validate the arguments, send the call and return the data of the
    result. Raise ``ToolError``. An argument with the value ``UNSET`` is not
    sent, so the default of the app applies."""
    args = {name: value for name, value in arguments.items() if value is not UNSET}
    try:
        model.model_validate(args)
    except ValidationError as err:
        raise ToolError("invalid_arguments", str(err)) from None
    return send(tool, args)


def send(tool: str, args: dict[str, Any], *, live: bool | None = None) -> Any:
    """Send checked arguments and return the data of the result. Raise
    ``ToolError``. ``live`` applies to the channel of a command only:
    ``None`` reads ``HAGENT_LIVE``."""
    channel = sys.modules.get(CHANNEL_MODULE)
    try:
        if channel is not None:
            reply = channel.call(tool, args)
        elif _socket.channel_fd() is not None:
            if live is None:
                live = _socket.live_from_env()
            reply = _socket.request(tool, args, live=live)
        else:
            msg = (
                "the client library works only in the worker of a code agent "
                "or in a command of its conversation"
            )
            raise ToolError("no_channel", msg)
    except ValueError as err:
        msg = f"the arguments are not valid JSON: {err}"
        raise ToolError("invalid_arguments", msg) from None
    if not isinstance(reply, dict):
        raise ToolError("protocol", "the app sent a reply that is not an object")
    if reply.get("ok") is True:
        return reply.get("data")
    error = reply.get("error")
    if not isinstance(error, dict):
        error = {}
    raise ToolError(str(error.get("code")), str(error.get("message")))
