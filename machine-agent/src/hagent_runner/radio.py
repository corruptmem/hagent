"""A client of the live radio streams of the channel (design-machine
section 5.13, TASK-254.4).

``RadioStream`` reads ``GET /radio/stream`` or ``GET /radio/events``. Both
are server-sent events (SSE): text events in one HTTP response. The client
uses the standard library only, because a child runs in the Python
environment of a repository.

- Each event comes out as a dict: ``event`` (``record``, ``dropped``,
  ``missed``, ``live``, ``present`` or ``radio``), ``data``, and ``seq`` for
  a record.
- When the connection fails or goes quiet for longer than ``quiet`` (three
  heartbeats of the channel), the client connects again. A record stream
  then sends ``Last-Event-ID`` with the last seq, so the channel resumes from
  the store with no hole. The event stream has no resume: it sends
  ``present`` again after each connect.
- The wait before a new connect doubles from ``first_wait`` up to
  ``max_wait``.
- A refusal (``scope_denied``, ``bad_request`` and each other code of a
  status below 500, also as ``event: error`` in the stream) raises
  ``ChannelError``, unless ``keep_on_refusal`` is set. Then the client waits
  ``max_wait`` and tries again: a long-lived reader such as a trigger feed
  outlives a scope that the operator turns off for a time.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import logging
import threading
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

from hagent_runner.channel import ChannelError, _Connection, error_of, socket_path

_LOG = logging.getLogger(__name__)

RECORDS = "/radio/stream"
EVENTS = "/radio/events"
# The channel sends a heartbeat each 15 s. Three missed heartbeats end a
# connection.
QUIET = 45.0
FIRST_WAIT = 1.0
MAX_WAIT = 60.0
# The longest line of one event (the channel joins no lines).
MAX_LINE = 4 * 1024 * 1024
_CLIENT_ERROR = 400
# The codes of a fault that can pass: the client connects again soon. Each
# other code is a refusal.
RETRY_CODES = frozenset(
    {"no_channel", "rate_limited", "radio_unavailable", "upstream_error"}
)
_SERVER_ERROR = 500


def query_of(filters: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The query of a stream: a list value as repeated keys, a flag as
    ``true`` or ``false``, and no ``None``."""
    out: list[tuple[str, str]] = []
    for key, value in filters.items():
        if value is None:
            continue
        values = value if isinstance(value, (list, tuple, set, frozenset)) else [value]
        for item in values:
            if isinstance(item, bool):
                out.append((key, "true" if item else "false"))
            elif hasattr(item, "isoformat"):
                out.append((key, item.isoformat()))
            else:
                out.append((key, str(item)))
    return out


def parse_events(lines: Iterator[bytes]) -> Iterator[dict[str, Any]]:
    """The SSE events of ``lines``: ``event``, ``id`` (or ``None``) and
    ``data`` (the JSON value). A comment gives ``{"event": "heartbeat"}``,
    so that a reader can see that the stream lives."""
    name = "message"
    ident: str | None = None
    data: list[str] = []
    for raw in lines:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line:
            if data:
                yield {"event": name, "id": ident, "data": json.loads("\n".join(data))}
            name, ident, data = "message", None, []
            continue
        if line.startswith(":"):
            yield {"event": "heartbeat", "id": None, "data": None}
            continue
        key, _, value = line.partition(":")
        value = value.removeprefix(" ")
        if key == "event":
            name = value
        elif key == "id":
            ident = value
        elif key == "data":
            data.append(value)


def _raise_error(event: Mapping[str, Any]) -> None:
    """Raise the ``error`` event of a stream as ``ChannelError``."""
    if event["event"] != "error":
        return
    data = event.get("data")
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        error = {}
    code = str(error.get("code") or "upstream_error")
    raise ChannelError(code, str(error.get("message", "")), 0)


@dataclass
class RadioStream:
    """One stream that connects again on each failure. See the module
    text. ``stop`` ends ``events()`` at the next event or wait."""

    path: str
    filters: Mapping[str, Any] = field(default_factory=dict)
    after: int | None = None
    keep_on_refusal: bool = False
    socket: str | None = None
    quiet: float = QUIET
    first_wait: float = FIRST_WAIT
    max_wait: float = MAX_WAIT
    stop: threading.Event = field(default_factory=threading.Event)
    sleep: Callable[[float], bool] | None = None
    # Called with each refusal that a kept reader waits out.
    on_refusal: Callable[[ChannelError], None] | None = None
    # The number of connects, for the tests and the logs.
    connects: int = 0
    _conn: _Connection | None = None

    def _wait(self, seconds: float) -> bool:
        """Wait; ``True`` when ``stop`` is set."""
        if self.sleep is not None:
            return self.sleep(seconds)
        return self.stop.wait(seconds)

    def close(self) -> None:
        """End the stream from another thread."""
        self.stop.set()
        conn = self._conn
        if conn is not None and conn.sock is not None:
            with contextlib.suppress(OSError):
                conn.sock.shutdown(2)

    def _open(self) -> Iterator[bytes]:
        query = query_of(self.filters)
        target = self.path + ("?" + urlencode(query) if query else "")
        headers = {"Accept": "text/event-stream"}
        if self.after is not None and self.path == RECORDS:
            headers["Last-Event-ID"] = str(self.after)
        conn = _Connection(self.socket or socket_path(), self.quiet)
        self._conn = conn
        try:
            conn.request("GET", target, headers=headers)
            response = conn.getresponse()
            if self.stop.is_set():
                # ``close`` came before the socket existed, so it could not
                # shut the socket down: end here, not after ``quiet``.
                return
            if response.status >= _CLIENT_ERROR:
                raw = response.read()
                text = raw.decode("utf-8", "replace")
                try:
                    body = json.loads(text) if raw else None
                except ValueError:
                    body = None
                raise error_of(response.status, body, text)
            self.connects += 1
            while not self.stop.is_set():
                line = response.readline(MAX_LINE)
                if not line:
                    return
                yield line
        finally:
            self._conn = None
            conn.close()

    def events(self) -> Iterator[dict[str, Any]]:
        """Each event, across connects, until ``stop``."""
        wait = self.first_wait
        while not self.stop.is_set():
            try:
                for event in parse_events(self._open()):
                    _raise_error(event)
                    if event["event"] == "heartbeat":
                        continue
                    wait = self.first_wait
                    if event["id"] is not None and event["event"] == "record":
                        self.after = int(event["id"])
                        event["seq"] = self.after
                    yield event
            except ChannelError as err:
                refused = err.code not in RETRY_CODES and err.status < _SERVER_ERROR
                if refused and not self.keep_on_refusal:
                    raise
                _LOG.warning("radio stream %s: %s", self.path, err)
                if refused:
                    wait = self.max_wait
                    if self.on_refusal is not None:
                        self.on_refusal(err)
            except (
                OSError,
                TimeoutError,
                ValueError,
                http.client.HTTPException,
            ) as err:
                # A failed or quiet connection, or a broken event. A cut
                # chunked answer (the app restarts or cancels the handler)
                # raises ``IncompleteRead``, an ``HTTPException``.
                _LOG.info("radio stream %s ended: %s", self.path, err)
            if self.stop.is_set() or self._wait(wait):
                return
            wait = min(wait * 2, self.max_wait)


def stream(
    path: str,
    filters: Mapping[str, Any],
    *,
    after: int | None = None,
    socket: str | None = None,
) -> Iterator[dict[str, Any]]:
    """The events of one stream for the client library
    (``hagent.radio_stream``). It ends when the caller stops the loop."""
    reader = RadioStream(path, dict(filters), after=after, socket=socket)
    try:
        yield from reader.events()
    finally:
        reader.close()


__all__ = [
    "EVENTS",
    "RECORDS",
    "RadioStream",
    "parse_events",
    "query_of",
    "stream",
]
