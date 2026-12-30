"""The trace store of machine agents (design-machine section 5.11).

The agent sends OpenTelemetry spans to its channel. This module stores them
with limits. A **span** is one timed step of a trace. The **message store**
holds each model message of an agent once, under its **address**: the
SHA-256 of its canonical JSON. A span refers to its messages by address.
A **source** is a resource or a scope of OpenTelemetry: the program or the
library that made the spans. Many spans have the same one, so the message
store holds each source once too, under an address that starts with
``source:``.

The spans are not trusted. They are data for the trace view. No cost,
budget, audit or security value comes from them, and no module of the meter
or the scope check reads these tables.

Rules:

- The agent comes from the host endpoint, never from a span. Each statement
  filters by it.
- A span past a limit is dropped and counted, and the call still succeeds.
  A dropped span leaves one hourly count and no other row, so an agent
  cannot fill the database with refused spans.
- The size of an agent is the sum of its spans and of its message store.
  The triggers of ``machine_trace_usage`` keep it.
- Each prune deletes the spans in batches. A batch also deletes the model
  messages that lost their last reference, in the same transaction.
- One request of the install is decoded and stored at a time. The work and
  the memory of one request follow its size, never a product of two parts of
  it: a source is converted once, and the conversion of a value stops at
  ``MAX_VALUE_BYTES``. ``otlp`` limits the fields.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import math
import sqlite3
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

from opentelemetry.proto.common.v1.common_pb2 import (
    AnyValue,
    InstrumentationScope,
    KeyValue,
)
from opentelemetry.proto.resource.v1.resource_pb2 import Resource
from opentelemetry.proto.trace.v1.trace_pb2 import Span, Status

from hagent_app import json_text
from hagent_app.common.traces import utc_text
from hagent_app.machine import inbox as inbox_rows
from hagent_app.machine.otlp import Encoding, read_spans
from hagent_app.settings.model import DEFAULT_TRACE_LIMITS
from hagent_app.storage.database import Database, transaction
from hagent_app.storage.retention import record_run

_LOG = logging.getLogger(__name__)

MIB = 1024 * 1024
MAX_NAME = 256
MAX_KEY = 256
MAX_STATUS_TEXT = 1024
MAX_VALUE_BYTES = 8 * 1024
MAX_ATTRIBUTES = 128
MAX_EVENTS = 32
MAX_LINKS = 16
MAX_SPAN_BYTES = 64 * 1024
# The addresses of one reference array, and of one request together.
MAX_REFS = 10_000
MAX_REQUEST_REFS = 200_000
# The JSON values in the content texts of one request.
MAX_CONTENT_VALUES = json_text.MAX_VALUES
# The size of one model message in its attribute. The canonical JSON can need
# 6 bytes for one byte of it, and Python 4 bytes for each of these.
MAX_MESSAGE_BYTES = 4 * MIB
FUTURE = timedelta(hours=1)
# The size of a row beside its text, so that small rows count too.
SPAN_OVERHEAD = 300
# The row of a trace and its indexes: the first span of a trace pays it.
TRACE_OVERHEAD = 450
REF_OVERHEAD = 40
MESSAGE_OVERHEAD = 200

TRUNCATED = "hagent.truncated"
REFS_PREFIX = "hagent.refs."
ITEM_ATTRIBUTE = "hagent.inbox_item"
TYPE_ATTRIBUTE = "gen_ai.operation.name"
MESSAGE_PREFIX = "sha256:"
SOURCE_PREFIX = "source:"
# The attributes with model content, and the reference array of each one.
CONTENT = {
    "gen_ai.input.messages": f"{REFS_PREFIX}input_messages",
    "gen_ai.output.messages": f"{REFS_PREFIX}output_messages",
    "gen_ai.system_instructions": f"{REFS_PREFIX}system_instructions",
}
KINDS = {
    Span.SPAN_KIND_INTERNAL: "internal",
    Span.SPAN_KIND_SERVER: "server",
    Span.SPAN_KIND_CLIENT: "client",
    Span.SPAN_KIND_PRODUCER: "producer",
    Span.SPAN_KIND_CONSUMER: "consumer",
}
STATUSES = {Status.STATUS_CODE_OK: "ok", Status.STATUS_CODE_ERROR: "error"}

# The reasons of a count. ``STORED`` counts the spans that the app took.
STORED = "stored"
REASONS = {
    "request_limit": "past the limit of one request",
    "hourly_limit": "past the hourly limit",
    "daily_limit": "past the daily limit",
    "hourly_bytes": "past the hourly size limit",
    "time": "outside the time window",
    "invalid": "with no valid IDs",
}

# The reason that counts requests, not spans: the channel did not read them.
REFUSED = "open_requests"

# One transaction of a write or a prune holds at most this many spans and
# references, so the database thread stays free for other work.
BATCH_SPANS = 200
BATCH_REFS = 20_000
BATCH_ROWS = 500
PRUNE_PAUSE = 0.05


def _clip(text: str, limit: int) -> str:
    """``text`` as valid UTF-8 of at most ``limit`` bytes."""
    raw = text[: limit + 1].encode("utf-8", "replace")
    return raw[:limit].decode("utf-8", "ignore")


def _dumps(value: Any) -> str:
    return json_text.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _size(text: str) -> int:
    return len(text.encode("utf-8", "replace"))


def address_of(message: Any) -> tuple[str, bytes]:
    """The content address of a model message and its canonical JSON, as
    UTF-8: a Python string needs up to 4 times as much."""
    text = json_text.dumps(
        message, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    # A lone surrogate is not UTF-8: it becomes "?".
    raw = text.encode("utf-8", "replace")
    return f"{MESSAGE_PREFIX}{hashlib.sha256(raw).hexdigest()}", raw


def _value(value: AnyValue) -> Any:  # noqa: PLR0911 - one return for each type
    """The JSON value of an ``AnyValue``."""
    kind = value.WhichOneof("value")
    if kind == "string_value":
        return value.string_value
    if kind == "bool_value":
        return value.bool_value
    if kind == "int_value":
        return value.int_value
    if kind == "double_value":
        number = value.double_value
        return number if math.isfinite(number) else str(number)
    if kind == "array_value":
        return [_value(v) for v in value.array_value.values]
    if kind == "kvlist_value":
        return {kv.key: _value(kv.value) for kv in value.kvlist_value.values}
    if kind == "bytes_value":
        return base64.b64encode(value.bytes_value).decode()
    return None


def _cut(value: Any, limit: int) -> tuple[Any, bool]:
    """``value`` with at most ``limit`` bytes, and true when it was cut. A
    list or a map past the limit becomes its JSON text, cut."""
    if isinstance(value, str):
        if len(value) <= limit and _size(value) <= limit:
            return _clip(value, limit), False
        return _clip(value, limit), True
    if isinstance(value, (list, dict)):
        text = _dumps(value)
        if _size(text) > limit:
            return _clip(text, limit), True
        # A lone surrogate in the value would fail in the database.
        return json.loads(_clip(text, limit)), False
    return value, False


class _FullError(Exception):
    """The text reached its limit."""


class _Text:
    """The JSON text of an ``AnyValue``. It stops at ``limit`` bytes, so a
    large value costs no more than a small one."""

    def __init__(self, limit: int) -> None:
        self.parts: list[str] = []
        self._left = limit

    def _put(self, text: str) -> None:
        self.parts.append(text)
        self._left -= _size(text)
        if self._left < 0:
            raise _FullError

    def _string(self, text: str) -> None:
        # A cut text stays past the limit: the cut of a character of 4
        # bytes can drop 3 bytes.
        self._put(_dumps(_clip(text, max(self._left, 0) + 4)))

    def add(self, value: AnyValue) -> None:
        kind = value.WhichOneof("value")
        if kind == "string_value":
            self._string(value.string_value)
        elif kind == "array_value":
            self._put("[")
            for n, item in enumerate(value.array_value.values):
                if n:
                    self._put(",")
                self.add(item)
            self._put("]")
        elif kind == "kvlist_value":
            self._put("{")
            for n, pair in enumerate(value.kvlist_value.values):
                if n:
                    self._put(",")
                self._string(pair.key)
                self._put(":")
                self.add(pair.value)
            self._put("}")
        elif kind == "bytes_value":
            self._string(_base64(value.bytes_value, self._left))
        else:
            self._put(_dumps(_value(value)))


def _base64(raw: bytes, limit: int) -> str:
    """The base64 text of ``raw``. Of a long ``raw``, only a start that is
    longer than ``limit`` characters."""
    return base64.b64encode(raw[: max(limit, 0) + 4]).decode()


def _bounded(value: AnyValue, limit: int) -> tuple[Any, bool]:
    """The JSON value of an ``AnyValue`` with at most ``limit`` bytes, and
    true when it was cut (see ``_cut``)."""
    kind = value.WhichOneof("value")
    if kind == "bytes_value":
        return _cut(_base64(value.bytes_value, limit), limit)
    if kind not in {"array_value", "kvlist_value"}:
        return _cut(_value(value), limit)
    text = _Text(limit)
    try:
        text.add(value)
    except _FullError:
        return _clip("".join(text.parts), limit), True
    return json.loads("".join(text.parts)), False


def _model_messages(value: AnyValue, out: Decoded) -> list[Any] | None:
    """The elements of a content attribute, or ``None`` for another form or
    for content past a limit. The GenAI conventions permit the array and its
    JSON text. An element of the array stays an ``AnyValue``, so that the
    caller converts one at a time."""
    kind = value.WhichOneof("value")
    if kind == "array_value":
        # ``otlp.MAX_FIELDS`` limits the elements.
        items = value.array_value.values
        if any(
            x.WhichOneof("value") != "kvlist_value" or x.ByteSize() > MAX_MESSAGE_BYTES
            for x in items
        ):
            return None
        return list(items)
    return _text_messages(value.string_value, out)


def _text_messages(text: str, out: Decoded) -> list[Any] | None:
    """The elements of a content attribute that is JSON text (see
    ``_model_messages``)."""
    if out.values >= MAX_CONTENT_VALUES or not text.lstrip().startswith("["):
        return None
    raw = text.encode("utf-8", "replace")
    try:
        out.values += json_text.count_values(raw, MAX_CONTENT_VALUES - out.values)
        if (
            len(raw) > MAX_MESSAGE_BYTES
            and json_text.longest_item(raw) > MAX_MESSAGE_BYTES
        ):
            return None
        # Not ``raw``: ``json.loads`` can read bytes as UTF-16, and the count
        # does not.
        found = json.loads(text, parse_constant=json_text.refuse_constant)
    except json_text.JsonLimitError:
        # The count stopped at the limit. The next text must not cost a new
        # full count.
        out.values = MAX_CONTENT_VALUES
        return None
    except ValueError:
        return None
    if not isinstance(found, list) or not all(isinstance(x, dict) for x in found):
        return None
    return found


def _attributes(
    pairs: Iterable[KeyValue], out_of: Decoded | None = None
) -> tuple[dict[str, Any], dict[str, list[Any]], bool]:
    """The attributes, the model content by its reference name, and true
    when a limit cut something. Only a span has model content: it gives its
    request as ``out_of``."""
    out: dict[str, Any] = {}
    messages: dict[str, list[Any]] = {}
    cut = False
    for seen, pair in enumerate(pairs):
        if seen >= MAX_ATTRIBUTES:
            return out, messages, True
        key = _clip(pair.key, MAX_KEY)
        if key.startswith(REFS_PREFIX) or key == TRUNCATED:
            # Only the app writes these names.
            continue
        if out_of is not None and key in CONTENT:
            found = _model_messages(pair.value, out_of)
            if found is not None:
                messages[CONTENT[key]] = found
                continue
        out[key], short = _bounded(pair.value, MAX_VALUE_BYTES)
        cut = cut or short
    return out, messages, cut


@dataclass(slots=True)
class SpanRow:
    """One span, ready for the database. ``data`` is the JSON text of the
    attributes, the events and the links, in the form of the trace route.
    ``resource`` and ``scope`` are addresses. ``addresses`` holds each
    address of the span, with these two."""

    trace_id: str
    span_id: str
    parent: str | None
    name: str
    type: str
    kind: str
    status: str
    status_message: str
    start_ns: int
    end_ns: int | None
    data: str
    resource: str | None
    scope: str | None
    addresses: list[str]
    item: str | None

    @property
    def bytes(self) -> int:
        return (
            _size(self.data)
            + _size(self.name)
            + _size(self.type)
            + _size(self.status_message)
            + SPAN_OVERHEAD
            + REF_OVERHEAD * len(self.addresses)
        )


@dataclass(slots=True)
class Decoded:
    """The spans of one request. ``messages`` holds the canonical JSON of
    each model message and each source by address, as UTF-8. ``refs`` counts the
    references and ``values`` the JSON values of the content texts."""

    rows: list[SpanRow] = field(default_factory=list)
    messages: dict[str, bytes] = field(default_factory=dict)
    dropped: Counter[str] = field(default_factory=Counter)
    refs: int = 0
    values: int = 0


def _ns(moment: datetime) -> int:
    return int(moment.timestamp()) * 1_000_000_000


def time_text(ns: int | None) -> str | None:
    """A time of OpenTelemetry (nanoseconds) as UTC text."""
    if ns is None:
        return None
    seconds, rest = divmod(ns, 1_000_000_000)
    moment = datetime.fromtimestamp(seconds, UTC).replace(microsecond=rest // 1000)
    return utc_text(moment)


def _shrink(data: dict[str, Any]) -> tuple[str, bool]:
    """The JSON of a span or a source without its references, at most
    ``MAX_SPAN_BYTES``. It cuts the largest values first: each step lowers
    the limit of one value. Then it drops whole parts."""
    text = _dumps(data)
    if _size(text) <= MAX_SPAN_BYTES:
        return text, False
    holders = [data["attributes"]]
    holders += [x["attributes"] for x in data.get("events", ())]
    holders += [x["attributes"] for x in data.get("links", ())]
    for limit in (4096, 2048, 1024, 256, 64):
        for holder in holders:
            for key, value in holder.items():
                holder[key], _ = _cut(value, limit)
        text = _dumps(data)
        if _size(text) <= MAX_SPAN_BYTES:
            return text, True
    for part in ("events", "links"):
        if part in data:
            data[part] = []
    text = _dumps(data)
    if _size(text) <= MAX_SPAN_BYTES:
        return text, True
    data["attributes"] = dict(list(data["attributes"].items())[:32])
    return _dumps(data), True


def _source(source: Resource | InstrumentationScope, out: Decoded) -> str | None:
    """The address of a source, or ``None`` for an empty one. ``out`` gets
    its text."""
    attributes, _, cut = _attributes(source.attributes)
    data: dict[str, Any] = {"attributes": attributes}
    if isinstance(source, InstrumentationScope):
        data["name"] = _clip(source.name, MAX_NAME)
        data["version"] = _clip(source.version, MAX_NAME)
    if not any(data.values()):
        return None
    text, shrunk = _shrink(data)
    data = json.loads(text)
    if cut or shrunk:
        data["attributes"][TRUNCATED] = True
    address, canonical = address_of(data)
    # An own prefix: a model message with the same JSON is another row.
    address = SOURCE_PREFIX + address.removeprefix(MESSAGE_PREFIX)
    out.messages[address] = canonical
    return address


def _marks(
    marks: Iterable[Span.Event] | Iterable[Span.Link], latest: int
) -> tuple[list[dict[str, Any]], bool]:
    """The events or the links of a span, and true when a limit cut one."""
    found = []
    cut = False
    for mark in marks:
        attributes, _, short = _attributes(mark.attributes)
        cut = cut or short
        found.append(
            {
                "name": _clip(mark.name, MAX_NAME),
                "at": time_text(min(mark.time_unix_nano, latest)),
                "attributes": attributes,
            }
            if isinstance(mark, Span.Event)
            else {
                "trace_id": mark.trace_id[:16].hex(),
                "span_id": mark.span_id[:8].hex(),
                "attributes": attributes,
            }
        )
    return found, cut


def _row(
    sources: tuple[str | None, str | None],
    span: Span,
    out: Decoded,
    now: datetime,
    oldest: datetime,
) -> SpanRow | str:
    """The row of a span, or the reason of its drop. ``sources`` holds the
    addresses of its resource and its scope."""
    if (
        len(span.trace_id) != 16  # noqa: PLR2004 - W3C trace context
        or len(span.span_id) != 8  # noqa: PLR2004 - W3C trace context
        or not any(span.trace_id)
        or not any(span.span_id)
    ):
        return "invalid"
    start, latest = span.start_time_unix_nano, _ns(now + FUTURE)
    if not _ns(oldest) <= start <= latest:
        return "time"
    end = span.end_time_unix_nano
    attributes, content, cut = _attributes(span.attributes, out)
    events, short_events = _marks(span.events[:MAX_EVENTS], latest)
    links, short_links = _marks(span.links[:MAX_LINKS], latest)
    data: dict[str, Any] = {"attributes": attributes, "events": events, "links": links}
    item, kind = attributes.get(ITEM_ATTRIBUTE), attributes.get(TYPE_ATTRIBUTE)
    text, shrunk = _shrink(data)
    cut = (
        cut
        or shrunk
        or short_events
        or short_links
        or len(span.events) > MAX_EVENTS
        or len(span.links) > MAX_LINKS
    )
    # The references come after the size rules: they do not count in the
    # 64 KiB of the span, but they count in the size of the agent.
    refs: dict[str, list[str]] = {}
    for name, messages in content.items():
        room = min(MAX_REFS, MAX_REQUEST_REFS - out.refs)
        kept = messages[:room]
        cut = cut or len(kept) < len(messages)
        out.refs += len(kept)
        refs[name] = []
        for message in kept:
            address, canonical = address_of(
                _value(message) if isinstance(message, AnyValue) else message
            )
            out.messages.setdefault(address, canonical)
            refs[name].append(address)
    if refs or cut:
        data = json.loads(text)
        data["attributes"].update(refs)
        if cut:
            data["attributes"][TRUNCATED] = True
        text = _dumps(data)
    parent = span.parent_span_id
    resource, scope = sources
    found = [*(a for a in sources if a), *(a for x in refs.values() for a in x)]
    return SpanRow(
        trace_id=span.trace_id.hex(),
        span_id=span.span_id.hex(),
        parent=parent.hex() if len(parent) == 8 and any(parent) else None,  # noqa: PLR2004
        name=_clip(span.name, MAX_NAME),
        type=_clip(kind, MAX_NAME) if isinstance(kind, str) and kind else "span",
        kind=KINDS.get(span.kind, "unspecified"),
        status=STATUSES.get(span.status.code, "unset"),
        status_message=_clip(span.status.message, MAX_STATUS_TEXT),
        start_ns=start,
        # An open span, or an end that cannot be true.
        end_ns=end if start <= end <= latest else None,
        data=text,
        resource=resource,
        scope=scope,
        addresses=list(dict.fromkeys(found)),
        item=item if isinstance(item, str) else None,
    )


def decode(
    body: json_text.Raw, encoding: Encoding, limit: int, now: datetime, oldest: datetime
) -> Decoded:
    """The rows of one request. It runs in a worker thread. Raise
    ``otlp.MalformedError``."""
    out = Decoded()
    # The last resource and the last scope with their addresses. The spans of
    # one group get the same objects, so each one is converted once.
    last_resource: tuple[Resource | None, str | None] = (None, None)
    last_scope: tuple[InstrumentationScope | None, str | None] = (None, None)

    def on_span(resource: Resource, scope: InstrumentationScope, span: Span) -> None:
        nonlocal last_resource, last_scope
        if last_resource[0] is not resource:
            last_resource = (resource, _source(resource, out))
        if last_scope[0] is not scope:
            last_scope = (scope, _source(scope, out))
        found = _row((last_resource[1], last_scope[1]), span, out, now, oldest)
        if isinstance(found, str):
            out.dropped[found] += 1
        else:
            out.rows.append(found)

    total = read_spans(body, encoding, limit, on_span)
    if total > limit:
        out.dropped["request_limit"] += total - limit
    return out


# ------------------------------------------------------------ the rows


def _hour(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H")


def _live(conn: sqlite3.Connection, agent_id: str) -> bool:
    """False for a deleted agent: a late request of it must not leave rows."""
    return (
        conn.execute(
            "SELECT 1 FROM agents WHERE id = ? AND deleted_at IS NULL", (agent_id,)
        ).fetchone()
        is not None
    )


def _count(
    conn: sqlite3.Connection,
    agent_id: str,
    hour: str,
    counts: Mapping[str, int],
    written: int = 0,
) -> None:
    """Add to the counts of the hour. ``written`` is the size of the stored
    spans."""
    conn.executemany(
        "INSERT INTO machine_span_counts (agent_id, hour, reason, count, bytes)"
        " VALUES (?, ?, ?, ?, ?) ON CONFLICT (agent_id, hour, reason)"
        " DO UPDATE SET count = count + excluded.count,"
        " bytes = bytes + excluded.bytes",
        [
            (agent_id, hour, reason, n, written if reason == STORED else 0)
            for reason, n in counts.items()
            if n
        ],
    )


def count_dropped(
    conn: sqlite3.Connection, agent_id: str, hour: str, counts: Mapping[str, int]
) -> None:
    """Count what the app dropped before the store."""
    with transaction(conn):
        if _live(conn, agent_id):
            _count(conn, agent_id, hour, counts)


def _stored_since(
    conn: sqlite3.Connection, agent_id: str, hour: str
) -> tuple[int, int]:
    """The stored spans and their written bytes since ``hour``."""
    row = conn.execute(
        "SELECT COALESCE(SUM(count), 0), COALESCE(SUM(bytes), 0)"
        " FROM machine_span_counts"
        " WHERE agent_id = ? AND hour >= ? AND reason = ?",
        (agent_id, hour, STORED),
    ).fetchone()
    return int(row[0]), int(row[1])


def delete_spans(conn: sqlite3.Connection, ids: list[int]) -> None:
    """Delete the spans ``ids`` with their references, the model messages
    that lost their last reference, and the traces that hold nothing more.
    Run it in a transaction."""
    marks = ",".join("?" * len(ids))
    messages = conn.execute(
        f"SELECT DISTINCT message FROM machine_span_refs WHERE span IN ({marks})",  # noqa: S608 - marks
        ids,
    ).fetchall()
    traces = conn.execute(
        f"SELECT DISTINCT trace FROM machine_spans WHERE id IN ({marks})",  # noqa: S608 - marks
        ids,
    ).fetchall()
    conn.execute(f"DELETE FROM machine_spans WHERE id IN ({marks})", ids)  # noqa: S608 - marks
    collect(conn, [int(m[0]) for m in messages])
    conn.executemany(
        "DELETE FROM machine_traces WHERE id = ? AND spans <= 0 AND app_records = 0",
        [(t[0],) for t in traces],
    )


def collect(conn: sqlite3.Connection, messages: list[int]) -> None:
    """Delete each of ``messages`` that no span refers to."""
    conn.executemany(
        "DELETE FROM machine_model_messages WHERE id = ? AND NOT EXISTS"
        " (SELECT 1 FROM machine_span_refs WHERE message = machine_model_messages.id)",
        [(m,) for m in messages],
    )


def _batch(rows: Iterable[sqlite3.Row]) -> list[int]:
    """The span IDs of one delete: at least one, at most ``BATCH_REFS``
    references."""
    ids: list[int] = []
    refs = 0
    for row in rows:
        refs += int(row["refs"])
        if ids and refs > BATCH_REFS:
            break
        ids.append(int(row["id"]))
    return ids


@dataclass(frozen=True, slots=True)
class Limits:
    """The harness setting ``trace_limits``."""

    retention_days: int
    spans_per_request: int
    spans_per_hour: int
    spans_per_day: int
    mib_per_hour: int
    agent_mib: int
    install_mib: int


def _insert(
    conn: sqlite3.Connection,
    agent_id: str,
    row: SpanRow,
    messages: Mapping[str, bytes],
    now: str,
) -> int:
    """Store one span with its messages. Return the written bytes."""
    trace = conn.execute(
        "INSERT INTO machine_traces (agent_id, trace_id, item_id, first_at, last_at)"
        " VALUES (:agent, :trace, (SELECT id FROM machine_inbox"
        " WHERE agent_id = :agent AND trace_id = :trace), :at, :at)"
        " ON CONFLICT (agent_id, trace_id) DO UPDATE SET"
        " last_at = MAX(last_at, excluded.last_at) RETURNING id, item_id, spans",
        {"agent": agent_id, "trace": row.trace_id, "at": now},
    ).fetchone()
    if row.item is not None and row.parent is None and trace["item_id"] is None:
        # The fallback link of section 5.11.4. A trace of an item has its
        # item already, so the trace context wins.
        item = inbox_rows.item_for_agent(conn, agent_id, row.item)
        if item is not None:
            conn.execute(
                "UPDATE machine_traces SET item_id = ? WHERE id = ?",
                (item.row_id, trace["id"]),
            )
    old = conn.execute(
        "SELECT id FROM machine_spans WHERE trace = ? AND span_id = ?",
        (trace["id"], row.span_id),
    ).fetchone()
    lost: list[int] = []
    if old is not None:
        lost = [
            int(r[0])
            for r in conn.execute(
                "SELECT message FROM machine_span_refs WHERE span = ?", (old["id"],)
            )
        ]
        conn.execute("DELETE FROM machine_spans WHERE id = ?", (old["id"],))
    size = row.bytes
    if int(trace["spans"]) <= int(old is not None):
        size += TRACE_OVERHEAD
    span = conn.execute(
        "INSERT INTO machine_spans (trace, agent_id, span_id, parent_span_id, name,"
        " type, kind, status, status_message, start_ns, end_ns, data, resource,"
        " scope, refs, bytes)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            trace["id"],
            agent_id,
            row.span_id,
            row.parent,
            row.name,
            row.type,
            row.kind,
            row.status,
            row.status_message,
            row.start_ns,
            row.end_ns,
            row.data,
            row.resource,
            row.scope,
            len(row.addresses),
            size,
        ),
    ).lastrowid
    for address in row.addresses:
        content = messages[address]
        held = len(content) + MESSAGE_OVERHEAD
        added = conn.execute(
            "INSERT INTO machine_model_messages (agent_id, address, content, bytes)"
            " VALUES (?, ?, CAST(? AS TEXT), ?)"
            " ON CONFLICT (agent_id, address) DO NOTHING",
            (agent_id, address, content, held),
        ).rowcount
        size += held * added
    conn.executemany(
        "INSERT INTO machine_span_refs (span, message) SELECT ?, id"
        " FROM machine_model_messages WHERE agent_id = ? AND address = ?",
        [(span, agent_id, a) for a in row.addresses],
    )
    collect(conn, lost)
    return size


def store_batch(  # noqa: PLR0913, PLR0917 - one batch and its limits
    conn: sqlite3.Connection,
    agent_id: str,
    rows: list[SpanRow],
    messages: Mapping[str, bytes],
    limits: Limits,
    now: datetime,
) -> Counter[str]:
    """Store ``rows`` up to the limits of one hour and one day. Return the
    dropped spans by reason."""
    dropped: Counter[str] = Counter()
    hour, stamp = _hour(now), utc_text(now)
    with transaction(conn):
        if not _live(conn, agent_id):
            return Counter(invalid=len(rows))
        spans, size = _stored_since(conn, agent_id, hour)
        in_hour = limits.spans_per_hour - spans
        room = limits.mib_per_hour * MIB - size
        day = _hour(now - timedelta(hours=23))
        in_day = limits.spans_per_day - _stored_since(conn, agent_id, day)[0]
        stored = written = 0
        for row in rows:
            reason = None
            if stored >= in_hour:
                reason = "hourly_limit"
            elif stored >= in_day:
                reason = "daily_limit"
            elif written >= room:
                # The last span before the limit can pass it.
                reason = "hourly_bytes"
            elif conn.execute(
                "SELECT 1 FROM machine_inbox WHERE agent_id = ? AND trace_id = ?"
                " AND span_id = ?",
                (agent_id, row.trace_id, row.span_id),
            ).fetchone():
                # The span of an inbox item belongs to the app.
                reason = "invalid"
            if reason is None:
                written += _insert(conn, agent_id, row, messages, stamp)
                stored += 1
                continue
            dropped[reason] += 1
            conn.execute(
                "UPDATE machine_traces SET dropped = dropped + 1"
                " WHERE agent_id = ? AND trace_id = ?",
                (agent_id, row.trace_id),
            )
        _count(conn, agent_id, hour, {STORED: stored, **dropped}, written)
    return dropped


def _over(conn: sqlite3.Connection, agent_id: str | None, limit: int) -> bool:
    row = conn.execute(
        "SELECT COALESCE(SUM(bytes), 0) FROM machine_trace_usage"
        " WHERE ? IS NULL OR agent_id = ?",
        (agent_id, agent_id),
    ).fetchone()
    return int(row[0]) > limit


def evict_batch(
    conn: sqlite3.Connection, agent_id: str | None, limit: int, current: int | None
) -> tuple[int | None, int]:
    """One step of a size limit: delete spans of the oldest trace of the
    agent, or of the install (``agent_id`` is ``None``). Return the trace
    and the number of deleted spans, or zero when the job is done.

    ``current`` is the trace that the step before began: the app deletes it
    whole. Only the last trace goes in part, oldest spans first."""
    where = "spans > 0" if agent_id is None else "spans > 0 AND agent_id = ?"
    args = () if agent_id is None else (agent_id,)
    with transaction(conn):
        oldest = conn.execute(
            f"SELECT id FROM machine_traces WHERE {where}"  # noqa: S608 - fixed text
            " ORDER BY first_at, id LIMIT 2",
            args,
        ).fetchall()
        if not oldest:
            return None, 0
        trace = int(oldest[0]["id"])
        whole = trace == current and len(oldest) > 1
        if not whole and not _over(conn, agent_id, limit):
            return None, 0
        rows = conn.execute(
            "SELECT id, refs FROM machine_spans WHERE trace = ?"
            " ORDER BY start_ns, id LIMIT ?",
            (trace, BATCH_SPANS),
        ).fetchall()
        if not rows:
            return None, 0
        ids = _batch(rows)
        delete_spans(conn, ids)
    return trace, len(ids)


def expire_batch(conn: sqlite3.Connection, before: datetime) -> dict[str, int]:
    """Delete the next spans that started before ``before``, or else the next
    rows of old traces and counts. Return the deleted rows."""
    with transaction(conn):
        rows = conn.execute(
            "SELECT id, refs FROM machine_spans WHERE start_ns < ?"
            " ORDER BY start_ns LIMIT ?",
            (_ns(before), BATCH_SPANS),
        ).fetchall()
        if rows:
            ids = _batch(rows)
            delete_spans(conn, ids)
            return {"machine_spans": len(ids)}
        traces = conn.execute(
            "DELETE FROM machine_traces WHERE id IN (SELECT id FROM machine_traces"
            " WHERE last_at < ? AND spans <= 0 LIMIT ?)",
            (utc_text(before), BATCH_ROWS),
        ).rowcount
        counts = conn.execute(
            "DELETE FROM machine_span_counts WHERE rowid IN (SELECT rowid"
            " FROM machine_span_counts WHERE hour < ? LIMIT ?)",
            (_hour(before - timedelta(days=1)), BATCH_ROWS),
        ).rowcount
    return {"machine_traces": traces, "machine_span_counts": counts}


# ------------------------------------------------------------ the service


class Traces:
    """The trace service. ``limits`` returns the values of the harness
    setting ``trace_limits``; the service reads it at each request and each
    prune."""

    def __init__(
        self,
        db: Database,
        limits: Callable[[], Mapping[str, int]] | None = None,
        publish: Callable[[str, str], None] | None = None,
    ) -> None:
        self._db = db
        self._limits = limits
        self._publish = publish
        self.now: Callable[[], datetime] = lambda: datetime.now(UTC)
        # Module docstring: one request of the install at a time.
        self._lock = asyncio.Lock()
        self._warned: dict[str, str] = {}
        # The requests that the channel refused since the last store.
        self._refused: Counter[str] = Counter()

    def limits(self) -> Limits:
        values = dict(DEFAULT_TRACE_LIMITS)
        if self._limits is not None:
            values.update(self._limits())
        return Limits(**values)

    def refuse(self, agent_id: str) -> None:
        """Count a request that the channel did not read. The next request
        that the app takes writes the count, so a flood writes no rows."""
        self._refused[agent_id] += 1

    async def ingest(
        self, agent_id: str, body: json_text.Raw, encoding: Encoding
    ) -> Counter[str]:
        """Store the spans of one request. Return the dropped spans by
        reason. Raise ``otlp.MalformedError``: then the app stores
        nothing."""
        async with self._lock:
            limits, now = self.limits(), self.now()
            oldest = now - timedelta(days=limits.retention_days)
            found = await asyncio.to_thread(
                decode, body, encoding, limits.spans_per_request, now, oldest
            )
            dropped = found.dropped
            before = {**dropped, REFUSED: self._refused.pop(agent_id, 0)}
            if any(before.values()):
                await self._db.run(
                    lambda c: count_dropped(c, agent_id, _hour(now), before)
                )
            batch: list[SpanRow] = []
            refs = 0
            for index, row in enumerate(found.rows):
                batch.append(row)
                refs += len(row.addresses)
                last = index == len(found.rows) - 1
                if last or len(batch) >= BATCH_SPANS or refs >= BATCH_REFS:
                    dropped += await self._db.run(
                        partial(
                            store_batch,
                            agent_id=agent_id,
                            rows=batch,
                            messages=found.messages,
                            limits=limits,
                            now=now,
                        )
                    )
                    batch, refs = [], 0
            if found.rows:
                await self._evict(agent_id, limits.agent_mib * MIB)
                await self._evict(None, limits.install_mib * MIB)
        if dropped:
            self._warn(agent_id, dropped, _hour(now))
        if found.rows and self._publish is not None:
            self._publish(agent_id, "traced")
        return dropped

    def _warn(self, agent_id: str, dropped: Counter[str], hour: str) -> None:
        """One log line for each agent and hour."""
        if self._warned.get(agent_id) != hour:
            self._warned[agent_id] = hour
            _LOG.warning("%s of agent %s", drop_text(dropped), agent_id)

    async def _evict(self, agent_id: str | None, limit: int) -> int:
        current: int | None = None
        total = 0
        while True:
            current, removed = await self._db.run(
                partial(evict_batch, agent_id=agent_id, limit=limit, current=current)
            )
            if not removed:
                return total
            total += removed

    async def prune(self, pause: float = PRUNE_PAUSE) -> int:
        """Delete the spans past the retention in paced batches, then apply
        the size limits: a setting can have a lower value now. Return the
        deleted rows."""
        limits = self.limits()
        before = self.now() - timedelta(days=limits.retention_days)
        deleted: Counter[str] = Counter()
        while True:
            started = time.perf_counter()
            gone = await self._db.run(partial(expire_batch, before=before))
            if not any(gone.values()):
                break
            deleted.update(gone)
            await asyncio.sleep(max(pause, time.perf_counter() - started))
        agents = await self._db.run(
            lambda c: [
                str(r[0])
                for r in c.execute(
                    "SELECT agent_id FROM machine_trace_usage WHERE bytes > ?",
                    (limits.agent_mib * MIB,),
                )
            ]
        )
        for agent_id in agents:
            deleted["machine_spans"] += await self._evict(
                agent_id, limits.agent_mib * MIB
            )
        deleted["machine_spans"] += await self._evict(None, limits.install_mib * MIB)
        await record_run(self._db, "traces", deleted)
        return deleted.total()


def drop_text(dropped: Mapping[str, int]) -> str:
    """The text of a partial success, for example "hagent: 12 spans past the
    hourly limit"."""
    parts = [
        f"{n} span{'' if n == 1 else 's'} {REASONS[reason]}"
        for reason, n in dropped.items()
        if n
    ]
    return f"hagent: dropped {', '.join(parts)}" if parts else ""
