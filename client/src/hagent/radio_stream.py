"""The live radio streams (design-machine section 5.13, TASK-254.4).

This module is written by hand: the app does not generate it, because a
stream is not one tool call. It works in a machine, under the code-agent
runner, and only while an invocation runs. Elsewhere it raises
``ToolError`` with ``no_channel``.

``records`` yields each new raw record of the radio store that passes the
filters, in store seq order. ``events`` yields the derived events. Each item
is a dict with ``event`` and ``data``:

- ``record``: one record (``seq``, ``scanner``, ``address``, ``rssi``,
  ``time``, the payload fields and ``identity``). The item also has ``seq``.
- ``dropped``: the reader was slow, and the channel dropped ``count``
  records.
- ``missed``: the resume point is older than the oldest stored record.
- ``live``: a resume read the stored records up to ``seq``.
- ``present`` (events only, first): the present devices and identities.
- ``radio`` (events only): one event (``kind``, ``at``, ``address``,
  ``identity_id``, ``identity_name``, ``first``, ``reason``, ``last_seen``).

The runner connects again after a failure, with the last seq, so a record
stream has no hole and no repeat. A resume by ``since`` can repeat the
records of up to a few seconds before that time: drop them by ``seq``, not
by ``time`` (the advert time does not follow the seq order). A refusal (for
example ``scope_denied``) raises ``ToolError``. A stream works only in the
invocation that opened it: at its next item in a later invocation it
raises ``ToolError`` with ``no_invocation``. Stop the loop to end the
stream::

    from hagent import radio_stream

    for item in radio_stream.records(identity=["irk-1"], min_interval=5):
        if item["event"] == "record":
            ...
"""

import sys
from collections.abc import Generator, Iterator, Sequence
from typing import Any

from hagent._call import CHANNEL_MODULE, ToolError

__all__ = ["events", "records"]

RECORDS = "/radio/stream"
EVENTS = "/radio/events"


def _open(path: str, filters: dict[str, Any], after: int | None) -> Generator[Any]:
    """Check the channel at once, then return the lazy stream."""
    channel = sys.modules.get(CHANNEL_MODULE)
    stream = getattr(channel, "stream", None)
    if stream is None:
        msg = "a radio stream works only under the runner of a machine"
        raise ToolError("no_channel", msg)
    return _items(stream(path, filters, after))


def _items(source: Iterator[Any]) -> Generator[Any]:
    try:
        yield from source
    except ToolError:
        raise
    except Exception as err:
        code = getattr(err, "code", None)
        if isinstance(code, str):
            raise ToolError(code, str(getattr(err, "message", err))) from None
        raise


def records(  # noqa: PLR0913 - the filters of the stream
    *,
    address: Sequence[str] | str | None = None,
    identity: Sequence[str] | str | None = None,
    scanner: Sequence[str] | str | None = None,
    area: Sequence[str] | str | None = None,
    min_interval: float | None = None,
    after: int | None = None,
    since: str | None = None,
) -> Generator[dict[str, Any]]:
    """The new raw records of the radio store. Each filter takes one value
    or a list; a record passes when it matches one value of each filter that
    is set. ``address`` and ``scanner`` take any case. ``min_interval``
    (seconds, at most 3600) sends at most one record of each scanner and
    device in that time. ``after`` (a seq) or ``since`` (ISO 8601) reads
    the stored records first, inside the raw window. A resume by
    ``since`` can repeat records: drop them by ``seq``."""
    filters = {
        "address": address,
        "identity": identity,
        "scanner": scanner,
        "area": area,
        "min_interval": min_interval,
        "since": since,
    }
    return _open(RECORDS, filters, after)


def events(
    *,
    kind: Sequence[str] | str | None = None,
    identity: Sequence[str] | str | None = None,
    address: Sequence[str] | str | None = None,
    first: bool | None = None,
    reason: Sequence[str] | str | None = None,
) -> Generator[dict[str, Any]]:
    """The derived events of the radio store: ``kind`` is ``device_new``,
    ``device_gone``, ``identity_seen`` or ``identity_gone``. ``first`` keeps
    the ``device_new`` events of addresses that the store never had (true)
    or of known addresses (false); the other kinds pass. ``reason``
    filters the gone events only: ``silent``, ``cap`` or ``restart``. No
    resume: the stream sends
    ``present`` after each connect."""
    filters = {
        "kind": kind,
        "identity": identity,
        "address": address,
        "first": first,
        "reason": reason,
    }
    return _open(EVENTS, filters, None)
