"""The channel library of a hagent machine (TASK-210.19).

Code in the machine uses it to talk to the operator and to the outer
shell. ``docs/design-machine.md`` section 3.5 gives the functions, and
``GET /self`` lists the routes behind them.

    import hagent_machine as hagent

    hagent.post("The tank is full.", title="Tank", notify="normal")

Each call uses the channel socket of the machine, so it needs no key. Each
call carries the current trace context (``trace.py``). A refusal raises
``ChannelError`` with the hagent code.
"""

from __future__ import annotations

import functools
from collections.abc import Iterator, Sequence

from hagent_machine.channel import (
    Channel,
    ChannelError,
    ChannelUnavailableError,
    Choice,
    Draft,
    Item,
    Message,
    Notify,
    Request,
)
from hagent_machine.trace import (
    NewTurn,
    new_turn,
    trace_context,
    trace_headers,
    traceparent,
)

__all__ = [
    "Channel",
    "ChannelError",
    "ChannelUnavailableError",
    "Draft",
    "Item",
    "Message",
    "NewTurn",
    "Request",
    "ask",
    "channel",
    "draft",
    "inbox",
    "new_turn",
    "post",
    "request_ha_scope",
    "step",
    "trace_context",
    "trace_headers",
    "traceparent",
]


@functools.cache
def channel() -> Channel:
    """The channel of this machine. ``channel().http`` is an HTTP client for
    each other route, for example ``channel().http.get("/ha/api/states")``."""
    return Channel()


def post(  # noqa: PLR0913 - the fields of a message
    text: str,
    *,
    in_reply_to: str | None = None,
    started_by: str | None = None,
    pin: bool = False,
    title: str | None = None,
    notify: Notify | None = None,
) -> Message:
    """Post a message to the operator chat. ``raw["notice"]`` says what
    happened with the notice: ``sent``, ``limited``, ``downgraded``,
    ``no_target`` (the operator set no target for notices, so none went out) or
    ``none``."""
    return channel().post(
        text,
        in_reply_to=in_reply_to,
        started_by=started_by,
        pin=pin,
        title=title,
        notify=notify,
    )


def draft(*, in_reply_to: str | None = None, started_by: str | None = None) -> Draft:
    """Post an empty draft. Add text with ``append``, then call ``finish``."""
    return channel().draft(in_reply_to=in_reply_to, started_by=started_by)


def step(summary: str, *, started_by: str | None = None) -> Message:
    """Post one line that tells the operator what the code does now."""
    return channel().step(summary, started_by=started_by)


def ask(  # noqa: PLR0913 - the fields of a question
    text: str,
    choices: Sequence[Choice],
    *,
    title: str | None = None,
    expires_at: str | None = None,
    notify: Notify | None = None,
    started_by: str | None = None,
) -> Message:
    """Ask the operator a question with 2 to 6 choices. The answer is an
    ``answer`` item of the inbox."""
    return channel().ask(
        text,
        choices,
        title=title,
        expires_at=expires_at,
        notify=notify,
        started_by=started_by,
    )


def inbox(wait: int = 60) -> Iterator[Item]:
    """The items of the inbox, for ever. Only one program of the machine
    must read the inbox: each item goes to one reader."""
    return channel().inbox(wait)


def request_ha_scope(
    reason: str,
    *,
    read: Sequence[str] = (),
    control: Sequence[str] = (),
    services: Sequence[str] = (),
    any_service: bool = False,
) -> Request:
    """Ask the operator for more Home Assistant access. The decision is a
    ``request_decision`` item of the inbox. ``any_service`` asks for each
    service that is not indirect, on the control targets."""
    return channel().request_ha_scope(
        reason,
        read=read,
        control=control,
        services=services,
        any_service=any_service,
    )
