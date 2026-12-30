"""The OTLP/HTTP wire forms of the trace endpoint (design-machine section
5.11.1). OTLP is the OpenTelemetry transport protocol.

``opentelemetry-proto`` and ``protobuf`` hold the message types and parse
each span. This module adds the points that a bound on an untrusted request
needs:

- It walks the outer levels of a protobuf request (resource, scope, span)
  itself and parses one span at a time. So a request with millions of empty
  spans makes no message for each of them, and the spans past the limit of
  one request are counted and not parsed.
- ``MAX_FIELDS`` limits the fields of one request. The walk counts the
  nested fields of each resource, scope and span before ``protobuf`` makes a
  message of them. So a small request with millions of empty values needs
  little memory.
- The JSON encoding has the same limit for its values
  (``json_text.loads_bounded``), and ``trace_routes`` limits its size.

The JSON encoding of OTLP gives ``traceId`` and ``spanId`` as hex text. The
JSON mapping of protobuf expects base64 there, and hex text is also valid
base64. So ``_span_json`` converts the IDs first.

``json_format`` also looks for lone surrogates with one search of each full
text. The search holds the interpreter lock: 210 ms for 8 MiB. So ``_message``
takes the long texts out before the parse and sets them after it.
"""

from __future__ import annotations

import base64
import re
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache
from typing import Any, Literal, cast

from google.protobuf import json_format
from google.protobuf.descriptor import Descriptor, FieldDescriptor
from google.protobuf.message import DecodeError, Message
from google.rpc.status_pb2 import Status
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceResponse,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceResponse,
)
from opentelemetry.proto.common.v1.common_pb2 import InstrumentationScope
from opentelemetry.proto.resource.v1.resource_pb2 import Resource
from opentelemetry.proto.trace.v1.trace_pb2 import Span

from hagent_app import json_text

type Encoding = Literal["protobuf", "json"]
type Signal = Literal["traces", "metrics", "logs"]
type OnSpan = Callable[[Resource, InstrumentationScope, Span], None]

PROTOBUF_TYPE = "application/x-protobuf"
JSON_TYPE = "application/json"
# The fields of one request, with the nested ones. The default batch of the
# OTel SDK has 512 spans with about 100 fields each.
MAX_FIELDS = 1_000_000
# The depth at which ``protobuf`` refuses a message too.
MAX_DEPTH = 100
INVALID_ARGUMENT = 3  # google.rpc.Code
_HEX = re.compile(r"[0-9a-fA-F]*")
# A text above this many characters does not go through ``json_format``. Its
# search needs about 2 ms for a text of this size.
_LONG_TEXT = 64 * 1024
# The start of each token of ``_take_out``. An agent cannot guess it.
_TOKEN = secrets.token_hex(16)

# The wire types of protobuf.
_VARINT, _FIXED64, _BYTES, _FIXED32 = 0, 1, 2, 5
_MAX_VARINT_BYTES = 10
# The field numbers of the data points of each metric type: gauge, sum,
# histogram, exponential histogram and summary.
_POINTS_PB = frozenset({5, 7, 9, 10, 11})
_POINTS_JSON = ("gauge", "sum", "histogram", "exponentialHistogram", "summary")


class MalformedError(ValueError):
    """The body is not an OTLP request."""


@dataclass(slots=True)
class _Fields:
    """The fields that the walk may still read."""

    left: int


def encoding_of(content_type: str | None) -> Encoding | None:
    """The encoding of a ``Content-Type``, or ``None`` for another type."""
    kind = (content_type or "").partition(";")[0].strip().lower()
    if kind == PROTOBUF_TYPE:
        return "protobuf"
    return "json" if kind == JSON_TYPE else None


# ------------------------------------------------------------ the wire


def _varint(data: memoryview, at: int) -> tuple[int, int]:
    value = 0
    for n in range(_MAX_VARINT_BYTES):
        if at >= len(data):
            break
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << (7 * n)
        if byte < 0x80:  # noqa: PLR2004 - the continuation bit
            return value, at
    msg = "a varint does not end"
    raise MalformedError(msg)


def _walk(data: memoryview, fields: _Fields) -> Iterator[tuple[int, memoryview]]:
    """The length-delimited fields of one protobuf message, in order."""
    at = 0
    while at < len(data):
        fields.left -= 1
        if fields.left < 0:
            msg = f"the request has more than {MAX_FIELDS} fields"
            raise MalformedError(msg)
        tag, at = _varint(data, at)
        wire = tag & 7
        if wire == _VARINT:
            _, at = _varint(data, at)
            continue
        size = {_FIXED64: 8, _FIXED32: 4}.get(wire)
        if size is None:
            if wire != _BYTES:
                msg = f"unknown wire type {wire}"
                raise MalformedError(msg)
            size, at = _varint(data, at)
        if size > len(data) - at:
            msg = "a field is longer than its message"
            raise MalformedError(msg)
        if wire == _BYTES:
            yield tag >> 3, data[at : at + size]
        at += size


@cache
def _messages(kind: Descriptor) -> dict[int, Descriptor]:
    """The fields of a message type that hold a message."""
    return {f.number: f.message_type for f in kind.fields if f.message_type}


def _count_nested(data: memoryview, kind: Descriptor, fields: _Fields) -> None:
    """Count each field of a message, at any depth. It holds one open walk
    for each level, not one object for each field."""
    stack = [(_walk(data, fields), _messages(kind))]
    while stack:
        walk, inner = stack[-1]
        for number, value in walk:
            found = inner.get(number)
            if found is None or not len(value):
                continue
            if len(stack) >= MAX_DEPTH:
                msg = f"a message is more than {MAX_DEPTH} levels deep"
                raise MalformedError(msg)
            stack.append((_walk(value, fields), _messages(found)))
            break
        else:
            stack.pop()


def _parse[M: Message](kind: type[M], data: memoryview, fields: _Fields) -> M:
    """A message, after the count of its fields."""
    _count_nested(data, cast("Descriptor", kind.DESCRIPTOR), fields)
    return kind.FromString(bytes(data))


def _last(data: memoryview, number: int, fields: _Fields) -> memoryview:
    """The last field ``number`` of a message (the rule for one value)."""
    found = memoryview(b"")
    for field, value in _walk(data, fields):
        if field == number:
            found = value
    return found


def _spans_pb(body: json_text.Raw, limit: int, on_span: OnSpan) -> int:
    fields = _Fields(MAX_FIELDS)
    count = 0
    # ResourceSpans = 1; its resource = 1 and scope_spans = 2; the scope = 1
    # and the spans = 2 of a ScopeSpans (trace.proto).
    for number, group in _walk(memoryview(body), fields):
        if number != 1:
            continue
        resource = _parse(Resource, _last(group, 1, fields), fields)
        for inner, scoped in _walk(group, fields):
            if inner != 2:  # noqa: PLR2004 - scope_spans
                continue
            scope = _parse(InstrumentationScope, _last(scoped, 1, fields), fields)
            for field, raw in _walk(scoped, fields):
                if field != 2:  # noqa: PLR2004 - spans
                    continue
                count += 1
                if count > limit:
                    continue
                on_span(resource, scope, _parse(Span, raw, fields))
    return count


# ------------------------------------------------------------ JSON


def _list(value: Any, name: str) -> list[Any]:
    found = value.get(name) if isinstance(value, dict) else None
    if found is None:
        return []
    if not isinstance(found, list):
        msg = f"{name} is not a list"
        raise MalformedError(msg)
    return found


def _object(value: Any, name: str) -> dict[str, Any]:
    found = value.get(name) if isinstance(value, dict) else None
    if found is None:
        return {}
    if not isinstance(found, dict):
        msg = f"{name} is not an object"
        raise MalformedError(msg)
    return found


def _ids_json(value: dict[str, Any], *names: str) -> dict[str, Any]:
    """``value`` with each hex ID as base64. An ID that is not hex text
    becomes empty: the app then drops the span."""
    out = dict(value)
    for name in names:
        raw = out.get(name)
        if raw is None:
            continue
        ok = isinstance(raw, str) and _HEX.fullmatch(raw) and len(raw) % 2 == 0
        out[name] = base64.b64encode(bytes.fromhex(raw) if ok else b"").decode()
    return out


@cache
def _json_fields(kind: Descriptor) -> dict[str, FieldDescriptor]:
    """The fields of a message type with a text or a message, by each name that
    ``json_format`` accepts."""
    kinds = (FieldDescriptor.TYPE_MESSAGE, FieldDescriptor.TYPE_STRING)
    fields = [f for f in kind.fields if f.type in kinds]
    return {f.name: f for f in fields} | {f.json_name: f for f in fields}


def _take_out(value: Any, kind: Descriptor, texts: dict[str, str]) -> None:
    """Put a token in the place of each long text of a JSON message. ``texts``
    gets the texts. Only the text fields change: a token is no base64 and no
    number. A copy of ``value`` would start more garbage collections."""
    if not isinstance(value, dict):
        return
    fields = _json_fields(kind)
    for name, found in value.items():
        field = fields.get(name)
        if field is None:
            continue
        many = isinstance(found, list)
        for n, item in enumerate(found if many else (found,)):
            if field.message_type:
                _take_out(item, field.message_type, texts)
            elif isinstance(item, str) and len(item) > _LONG_TEXT:
                token = _take_text(item, texts)
                if many:
                    found[n] = token
                else:
                    value[name] = token


def _take_text(text: str, texts: dict[str, str]) -> str:
    try:
        text.encode()
    except UnicodeEncodeError:
        msg = "Unpaired surrogate"
        raise json_format.ParseError(msg) from None
    token = f"{_TOKEN}{len(texts)}"
    texts[token] = text
    return token


def _put_back(message: Message, texts: dict[str, str]) -> None:
    """Set each text of ``_take_out`` in the place of its token."""
    for field, value in message.ListFields():
        if field.message_type:
            for inner in value if field.is_repeated else (value,):
                _put_back(inner, texts)
        elif field.type != FieldDescriptor.TYPE_STRING:
            continue
        elif field.is_repeated:
            for n, text in enumerate(value):
                if text in texts:
                    value[n] = texts[text]
        elif value in texts:
            setattr(message, field.name, texts[value])


def _message[M: Message](kind: type[M], value: dict[str, Any]) -> M:
    """``json_format.ParseDict`` with no search of a long text. It changes
    ``value``."""
    texts: dict[str, str] = {}
    found = kind()
    _take_out(value, cast("Descriptor", kind.DESCRIPTOR), texts)
    json_format.ParseDict(value, found, ignore_unknown_fields=True)
    if texts:
        _put_back(found, texts)
    return found


def _span_json(value: Any) -> Span:
    if not isinstance(value, dict):
        msg = "a span is not an object"
        raise MalformedError(msg)
    data = _ids_json(value, "traceId", "spanId", "parentSpanId")
    links = _list(value, "links")
    if links:
        data["links"] = [
            _ids_json(x, "traceId", "spanId") if isinstance(x, dict) else x
            for x in links
        ]
    return _message(Span, data)


def _spans_json(body: Any, limit: int, on_span: OnSpan) -> int:
    count = 0
    for group in _list(body, "resourceSpans"):
        resource = _message(Resource, _object(group, "resource"))
        for scoped in _list(group, "scopeSpans"):
            scope = _message(InstrumentationScope, _object(scoped, "scope"))
            for raw in _list(scoped, "spans"):
                count += 1
                if count <= limit:
                    on_span(resource, scope, _span_json(raw))
    return count


def _load(body: json_text.Raw) -> dict[str, Any]:
    found = json_text.loads_counted(body)[0]
    if not isinstance(found, dict):
        msg = "the body is not an object"
        raise MalformedError(msg)
    return found


# ------------------------------------------------------------ the requests


def read_spans(
    body: json_text.Raw, encoding: Encoding, limit: int, on_span: OnSpan
) -> int:
    """Give each span of an ``ExportTraceServiceRequest`` to ``on_span``, at
    most ``limit``. Return the count of all spans of the request. Raise
    ``MalformedError`` for a body that does not parse."""
    try:
        if encoding == "protobuf":
            return _spans_pb(body, limit, on_span)
        return _spans_json(_load(body), limit, on_span)
    except MalformedError:
        raise
    except json_text.JsonLimitError as err:
        raise MalformedError(str(err)) from err
    except (DecodeError, json_format.ParseError, ValueError, RecursionError) as err:
        msg = f"the body does not parse: {type(err).__name__}"
        raise MalformedError(msg) from err


def _count_pb(
    data: memoryview, path: tuple[int | frozenset[int], ...], fields: _Fields
) -> int:
    if not path:
        return 1
    head, rest = path[0], path[1:]
    return sum(
        _count_pb(value, rest, fields)
        for number, value in _walk(data, fields)
        if (number in head if isinstance(head, frozenset) else number == head)
    )


def count_items(body: json_text.Raw, encoding: Encoding, signal: Signal) -> int:
    """The data points of a metrics request, or the records of a logs
    request: the channel rejects each one."""
    try:
        if encoding == "protobuf":
            path: tuple[int | frozenset[int], ...] = (
                (1, 2, 2, _POINTS_PB, 1) if signal == "metrics" else (1, 2, 2)
            )
            return _count_pb(memoryview(body), path, _Fields(MAX_FIELDS))
        data = _load(body)
        if signal == "logs":
            return sum(
                len(_list(scoped, "logRecords"))
                for group in _list(data, "resourceLogs")
                for scoped in _list(group, "scopeLogs")
            )
        return sum(
            len(_list(_object(metric, kind), "dataPoints"))
            for group in _list(data, "resourceMetrics")
            for scoped in _list(group, "scopeMetrics")
            for metric in _list(scoped, "metrics")
            for kind in _POINTS_JSON
        )
    except MalformedError:
        raise
    except json_text.JsonLimitError as err:
        raise MalformedError(str(err)) from err
    except (ValueError, RecursionError) as err:
        msg = f"the body does not parse: {type(err).__name__}"
        raise MalformedError(msg) from err


# ------------------------------------------------------------ the answers


def _encode(message: Message, encoding: Encoding) -> tuple[bytes, str]:
    if encoding == "protobuf":
        return message.SerializeToString(), PROTOBUF_TYPE
    return json_format.MessageToJson(message, indent=None).encode(), JSON_TYPE


def answer(
    signal: Signal, encoding: Encoding, rejected: int, text: str
) -> tuple[bytes, str]:
    """The export response: the body and its content type. With no rejected
    item and no text, it has no ``partialSuccess``."""
    found: (
        ExportTraceServiceResponse
        | ExportMetricsServiceResponse
        | ExportLogsServiceResponse
    )
    if signal == "traces":
        found = ExportTraceServiceResponse()
        if rejected or text:
            found.partial_success.rejected_spans = rejected
            found.partial_success.error_message = text
    elif signal == "metrics":
        found = ExportMetricsServiceResponse()
        if rejected or text:
            found.partial_success.rejected_data_points = rejected
            found.partial_success.error_message = text
    else:
        found = ExportLogsServiceResponse()
        if rejected or text:
            found.partial_success.rejected_log_records = rejected
            found.partial_success.error_message = text
    return _encode(found, encoding)


def error(encoding: Encoding, code: int, text: str) -> tuple[bytes, str]:
    """A ``google.rpc.Status`` body."""
    return _encode(Status(code=code, message=text), encoding)
