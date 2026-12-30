"""TASK-210.18: the OpenTelemetry traces of a machine agent.

The test plays the agent: it sends OTLP requests over the UNIX socket of its
channel. The terms are those of design-machine section 5.11.

- AC 1: the spans come back as a tree, linked to the inbox item, the
  messages, the model calls and the HA calls of the trace.
- AC 2: a span past a limit is dropped and counted. The answer is a 200, and
  no answer of the trace paths makes an exporter send again.
- AC 3: no cost, budget or audit value comes from a span.
- Isolation: an agent never reads or writes the traces of another agent.
"""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import json
import os
import re
import sqlite3
import threading
import tracemalloc
import types
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode

import aiohttp
import httpx2
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from google.protobuf import json_format
from google.protobuf.message import Message
from google.rpc.status_pb2 import Status
from hagent_app import json_text
from hagent_app.agents.retention import prune_machine_batch
from hagent_app.common.traces import current_trace
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError
from hagent_app.http.server import HttpServer
from hagent_app.machine import bodies, otlp, trace_api, trace_routes, trace_view, traces
from hagent_app.machine import channel as channel_module
from hagent_app.machine.bodies import BODIES, Bodies, Total
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.chat_api import chat_entries
from hagent_app.machine.client_dir import ENV
from hagent_app.machine.ha_api import HAGateway, HAServices
from hagent_app.machine.inbox import Inbox, Item
from hagent_app.machine.messages import Messages
from hagent_app.machine.trace_api import MachineTraceApi
from hagent_app.machine.traces import Traces, address_of
from hagent_app.settings.model import DEFAULT_TRACE_LIMITS
from hagent_app.tools import audit
from helpers.fake_incus import short_dir
from helpers.providers_env import ProvidersEnv
from helpers.tools import harness
from helpers.wait import HANG_SECONDS, WAIT_SECONDS, wait_until
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import (
    ExportLogsServiceRequest,
    ExportLogsServiceResponse,
)
from opentelemetry.proto.collector.metrics.v1.metrics_service_pb2 import (
    ExportMetricsServiceRequest,
    ExportMetricsServiceResponse,
)
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.common.v1.common_pb2 import (
    AnyValue,
    InstrumentationScope,
    KeyValue,
)
from opentelemetry.proto.resource.v1.resource_pb2 import Resource
from opentelemetry.proto.trace.v1.trace_pb2 import Span
from opentelemetry.proto.trace.v1.trace_pb2 import Status as SpanStatus
from test_machine_models import StartEnv, Upstream, _agent_row, _chat_reply, _json

A = "a" * 32
B = "b" * 32
PB = "application/x-protobuf"
JSON = "application/json"
TRACE = "1" * 32
# The curl settings that pass the trace context of a shell on.
CURLRC = """variable = "%TRACEPARENT="
expand-header = "traceparent: {{TRACEPARENT}}"
"""
MODEL = "openai/gpt-4o-mini"
# The model messages, without the resources and the scopes.
MESSAGES = "SELECT COUNT(*) FROM machine_model_messages WHERE address LIKE 'sha256:%'"


def _any(value: Any) -> AnyValue:
    if isinstance(value, bool):
        return AnyValue(bool_value=value)
    if isinstance(value, int):
        return AnyValue(int_value=value)
    if isinstance(value, float):
        return AnyValue(double_value=value)
    if isinstance(value, str):
        return AnyValue(string_value=value)
    out = AnyValue()
    if isinstance(value, list):
        out.array_value.values.extend(_any(v) for v in value)
        out.array_value.SetInParent()
    else:
        out.kvlist_value.values.extend(
            KeyValue(key=k, value=_any(v)) for k, v in value.items()
        )
        out.kvlist_value.SetInParent()
    return out


def ns(moment: datetime) -> int:
    return int(moment.timestamp() * 1_000_000) * 1000


def span(  # noqa: PLR0913 - one value for each field
    span_id: int,
    *,
    trace: str = TRACE,
    parent: str | int | None = None,
    name: str = "step",
    start: datetime | None = None,
    error: bool = False,
    **attributes: Any,
) -> Span:
    """A span. ``__`` in an attribute name becomes ``.``."""
    begin = start or datetime.now(UTC)
    if isinstance(parent, int):
        parent = f"{parent:016x}"
    return Span(
        trace_id=bytes.fromhex(trace),
        span_id=span_id.to_bytes(8),
        parent_span_id=bytes.fromhex(parent or ""),
        name=name,
        kind=Span.SPAN_KIND_INTERNAL,
        start_time_unix_nano=ns(begin),
        end_time_unix_nano=ns(begin + timedelta(seconds=1)),
        attributes=[
            KeyValue(key=k.replace("__", "."), value=_any(v))
            for k, v in attributes.items()
        ],
        status=SpanStatus(
            code=SpanStatus.STATUS_CODE_ERROR if error else SpanStatus.STATUS_CODE_UNSET
        ),
    )


def export(*spans: Span) -> bytes:
    request = ExportTraceServiceRequest()
    group = request.resource_spans.add()
    group.resource.attributes.append(KeyValue(key="service.name", value=_any("bot")))
    scoped = group.scope_spans.add()
    scoped.scope.name = "lib"
    scoped.spans.extend(spans)
    return request.SerializeToString()


@dataclass
class Clock:
    shift: timedelta = timedelta()

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.shift


@dataclass
class Env:
    providers: ProvidersEnv
    upstream: Upstream
    folder: Path
    traces: Traces
    inbox: Inbox
    api: TestClient[Any, Any]
    clock: Clock
    limits: dict[str, int] = field(default_factory=dict)
    total: Total = field(default_factory=Total)

    async def call(  # noqa: PLR0913 - one HTTP call
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        agent: str = A,
        raw: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes, Any]:
        connector = aiohttp.UnixConnector(path=str(self.folder / f"{agent[:1]}.sock"))
        data = raw if raw is not None else (None if body is None else json.dumps(body))
        async with (
            aiohttp.ClientSession(connector=connector) as session,
            session.request(
                method,
                f"http://127.0.0.1:3180{path}",
                data=data,
                headers=headers or {},
            ) as response,
        ):
            return response.status, await response.read(), response.headers

    async def send(self, *spans: Span, agent: str = A) -> ExportTraceServiceResponse:
        status, body, headers = await self.call(
            "POST",
            "/otel/v1/traces",
            raw=export(*spans),
            agent=agent,
            headers={"Content-Type": PB},
        )
        assert status == 200, body
        assert headers["Content-Type"] == PB
        return ExportTraceServiceResponse.FromString(body)

    async def item(
        self, agent: str = A, kind: str = "message", cause: str = "operator"
    ) -> Item:
        put = await self.inbox.put(
            agent, kind, cause, "Operator message", {"text": "Hi"}
        )
        assert put.item is not None
        return put.item

    async def get(self, path: str) -> tuple[int, Any]:
        response = await self.api.get(path)
        return response.status, await response.json()

    async def trace(self, trace: str = TRACE, agent: str = A) -> Any:
        status, body = await self.get(f"/api/inspect/traces/{trace}?agent_id={agent}")
        assert status == 200, body
        return body

    async def raw_trace(self) -> tuple[int, bytes, Any]:
        path = f"/api/inspect/traces/{TRACE}?agent_id={A}"
        response = await self.api.get(path)
        return response.status, await response.read(), response.headers

    async def turns(self, query: str = "", agent: str = A) -> list[Any]:
        status, body = await self.get(f"/api/agents/{agent}/machine/turns?{query}")
        assert status == 200, body
        return cast("list[Any]", body["turns"])

    async def rows(self, sql: str, *args: Any) -> list[sqlite3.Row]:
        return await self.providers.db.run(lambda c: c.execute(sql, args).fetchall())

    async def one(self, sql: str, *args: Any) -> Any:
        return (await self.rows(sql, *args))[0][0]

    async def count(self, table: str) -> int:
        return int(await self.one(f"SELECT COUNT(*) FROM machine_{table}"))  # noqa: S608

    async def model_call(self, traceparent: str | None, agent: str = A) -> int:
        self.upstream.reply = lambda _r: _json(200, _chat_reply())
        status, _, _ = await self.call(
            "POST",
            "/llm/openai/v1/chat/completions",
            {"model": MODEL, "messages": [{"role": "user", "content": "Hi"}]},
            agent=agent,
            headers={} if traceparent is None else {"traceparent": traceparent},
        )
        return status


def _trace_json(conn: sqlite3.Connection, agent_id: str) -> Any:
    found = trace_view.read_trace(conn, agent_id, TRACE)
    assert found is not None
    return json.loads(b"".join(trace_view.trace_pieces(found)))


def _any_attribute(key: str, value: Any) -> KeyValue:
    return KeyValue(key=key, value=_any(value))


class _Chat:
    """The two methods of ``ChatComponent`` that the routes use."""

    def __init__(self, db: Any) -> None:
        self._db = db
        self.kinds = {A: MACHINE.kind, B: MACHINE.kind, "c" * 32: "fake"}

    def db(self) -> Any:
        return self._db

    async def agent(self, agent_id: str) -> Any:
        if agent_id not in self.kinds:
            raise ApiError(404, "agent_not_found", "no agent")
        kind = self.kinds[agent_id]
        return types.SimpleNamespace(definition=types.SimpleNamespace(kind=kind))


@pytest.fixture
async def env(providers_env: StartEnv) -> AsyncIterator[Env]:
    upstream = Upstream()
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(upstream.handle))
    providers = await providers_env(
        http_client=client, anthropic_api_key="sk-ant-test-traces"
    )
    db = providers.db
    for agent in (A, B):
        await db.run(partial(_agent_row, agent_id=agent, kind="machine"))
    clock, limits = Clock(), dict[str, int]()
    store = Traces(db, lambda: limits)
    inbox = Inbox(db)
    messages = Messages(db, inbox)
    store.now = inbox.now = messages.now = clock

    async def facts(_agent_id: str) -> dict[str, Any] | None:
        return {}

    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(MachineTraceApi(cast("Any", _Chat(db))).routes())
    api = TestClient(TestServer(http.make_app()))
    total = Total()
    async with short_dir() as folder:
        server = ChannelServer(
            facts,
            ChannelServices(
                relay=providers.component.relay,
                traces=store,
                inbox=inbox,
                messages=messages,
            ),
            total,
        )
        for agent in (A, B):
            await server.open(agent, folder / f"{agent[:1]}.sock", None)
        await api.start_server()
        try:
            yield Env(
                providers, upstream, folder, store, inbox, api, clock, limits, total
            )
        finally:
            await api.close()
            await server.close_all()


# ------------------------------------------------------- AC 1: tree, links


async def test_the_spans_come_back_as_a_tree_under_the_item(env: Env) -> None:
    item = await env.item()
    await env.inbox.read(A, wait=0, limit=1, lease=60)
    found = await env.send(
        span(1, trace=item.trace_id, parent=item.span_id, name="invoke_agent bot"),
        span(
            2,
            trace=item.trace_id,
            parent=1,
            name="chat gpt",
            gen_ai__operation__name="chat",
        ),
        span(3, trace=item.trace_id, parent=1, name="execute_tool x", error=True),
        span(4, trace=item.trace_id, parent=99, name="lost parent"),
    )
    assert not found.HasField("partial_success")

    # The records of the app: a model call and a step of the span 2.
    parent = f"00-{item.trace_id}-{2:016x}-01"
    assert await env.model_call(parent) == 200
    status, raw, _ = await env.call(
        "POST",
        "/messages",
        {"kind": "step", "text": "Look"},
        headers={"traceparent": parent},
    )
    assert status == 201
    assert json.loads(raw)["started_by"] == item.id
    await env.inbox.ack(A, [item.id])

    body = await env.trace(item.trace_id)
    root, lost = body["spans"]
    assert root["name"] == f"hagent.inbox_item {item.id}"
    assert root["reported"] is False
    assert root["status"]["code"] == "ok"
    assert lost["name"] == "lost parent"
    (run,) = root["children"]
    assert run["reported"] is True
    sources = body["sources"]
    assert sources[run["resource"]] == {"attributes": {"service.name": "bot"}}
    assert sources[run["scope"]] == {"attributes": {}, "name": "lib", "version": ""}
    assert (root["resource"], root["scope"]) == (None, None)
    assert [(c["name"], c["type"]) for c in run["children"]] == [
        ("chat gpt", "chat"),
        ("execute_tool x", "span"),
    ]
    assert [(r["type"], r["span_id"]) for r in body["records"]] == [
        ("model_call", f"{2:016x}"),
        ("message", f"{2:016x}"),
    ]
    turn = body["turn"]
    assert turn["item_id"] == item.id
    assert turn["model_calls"] == 1
    assert turn["cost_usd"] == pytest.approx(body["records"][0]["cost_usd"])
    assert turn["cost_usd"] > 0
    assert turn["ended_at"] is not None

    # The chat shows the same turn.
    page = await env.providers.db.run(lambda c: chat_entries(c, A, None, 10))
    step = page["entries"][0]
    assert step["turn"]["trace_id"] == item.trace_id
    assert step["turn"]["cost_usd"] == turn["cost_usd"]
    assert step["turn"]["model_calls"] == 1


async def test_the_json_encoding_keeps_hex_ids(env: Env) -> None:
    one = span(1, name="json", n=2**53, ok=True, x=1.5)
    one.links.add(trace_id=b"\x22" * 16, span_id=b"\x33" * 8)
    data = json_format.MessageToDict(ExportTraceServiceRequest.FromString(export(one)))
    raw = data["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    raw |= {"traceId": TRACE, "spanId": f"{1:016x}", "kind": 3, "newField": 1}
    raw["links"][0] |= {"traceId": "22" * 16, "spanId": "33" * 8}
    status, body, headers = await env.call(
        "POST",
        "/otel/v1/traces",
        data,
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    assert (status, json.loads(body)) == (200, {})
    assert headers["Content-Type"].startswith(JSON)
    (found,) = (await env.trace())["spans"]
    assert found["span_id"] == f"{1:016x}"
    assert found["kind"] == "client"
    assert found["attributes"] == {"n": 2**53, "ok": True, "x": 1.5}
    assert found["links"][0]["trace_id"] == "22" * 16


def _attribute(value: Any, key: Any = "key") -> dict[str, Any]:
    return {"attributes": [{"key": key, "value": value}]}


_NESTED = {
    "kvlistValue": {
        "values": [
            {
                "key": "list",
                "value": {"arrayValue": {"values": [{"stringValue": "a"}]}},
            },
            {"key": "same", "value": {"string_value": "a"}},
            {"key": "bytes", "value": {"bytesValue": "YWJj"}},
            {"key": "number", "value": {"intValue": "12"}},
        ]
    }
}
JSON_SPANS: dict[str, Any] = {
    "each text": {
        "name": "n",
        "traceState": "t",
        "status": {"message": "m", "code": "STATUS_CODE_ERROR"},
        "events": [{"name": "e", **_attribute({"stringValue": "v"})}, {}],
        "links": [{"traceState": "t", **_attribute({"stringValue": "v"})}],
    },
    "string": _attribute({"stringValue": "é\x7f😀\x00"}),
    "empty string": _attribute({"stringValue": ""}),
    "proto name": _attribute({"string_value": "v"}),
    "bool": _attribute({"boolValue": True}),
    "int": _attribute({"intValue": " 5"}),
    "int text": _attribute({"intValue": "0005"}),
    "double text": _attribute({"doubleValue": "1.50"}),
    "infinity": _attribute({"doubleValue": "Infinity"}),
    "bytes": _attribute({"bytesValue": "YWJj"}),
    "url bytes": _attribute({"bytes_value": "_-8"}),
    "bad bytes": _attribute({"bytesValue": "a"}),
    "nested": _attribute(_NESTED),
    "bytes field": {"traceId": "YWJjZA==", "parentSpanId": "YWJj"},
    "number field": {"startTimeUnixNano": "0123", "flags": "7"},
    "enum": {"kind": "SPAN_KIND_CLIENT"},
    "enum number": {"kind": "003"},
    "unknown enum": {"kind": "other"},
    "unknown field": {"other": "text", "name": "n", "[x": "text"},
    "extension": {"[x.y]": "text"},
    "null": {"name": None, "attributes": None, "status": None},
    "null value": _attribute({"stringValue": None, "intValue": 1}),
    "null item": {"attributes": [None]},
    "two kinds": _attribute({"stringValue": "a", "intValue": 1}),
    "two names": {"traceState": "first", "trace_state": "second"},
    "two names, one null": {"traceState": "first", "trace_state": None},
    "surrogate": _attribute({"stringValue": "a\ud800"}),
    "low surrogate": {"name": "\udc00a"},
    "reversed surrogates": {"name": "\udc00\ud800"},
    "surrogate in a key": _attribute({"intValue": 1}, "\ud800"),
    "hidden surrogate": {"traceState": "\ud800", "trace_state": "a"},
    "unknown surrogate": {"other": "\ud800"},
    "text for a list": {"attributes": "text"},
    "text in a list": {"attributes": ["text"]},
    "text for a message": {"status": "text"},
    "list for a text": {"name": ["text"]},
    "number for a text": {"name": 5},
    "object for a text": {"name": {"a": "text"}},
    "object for a list": {"attributes": {"key": "text"}},
}
JSON_RESOURCES: dict[str, Any] = {
    "resource": _attribute({"stringValue": "v"}),
    "entities": {"entityRefs": [{"schemaUrl": "u", "idKeys": ["a", "b", "a"]}]},
    "surrogate in a list": {"entityRefs": [{"idKeys": ["a", "\ud800"]}]},
    "null in a list": {"entityRefs": [{"idKeys": ["a", None]}]},
    "two lists": {"entityRefs": [{"type": "t"}], "entity_refs": []},
}


@pytest.mark.parametrize(
    ("kind", "value"),
    [
        *(pytest.param(Span, value, id=name) for name, value in JSON_SPANS.items()),
        *(pytest.param(Resource, x, id=name) for name, x in JSON_RESOURCES.items()),
        pytest.param(InstrumentationScope, {"name": "n", "version": "1"}, id="scope"),
    ],
)
def test_a_long_text_gives_the_same_as_the_parse_of_protobuf(
    kind: type[Message], value: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Here each text with a character is long."""
    monkeypatch.setattr(otlp, "_LONG_TEXT", 0)

    def parse(call: Callable[[], Message]) -> Message | type[Exception]:
        try:
            return call()
        except Exception as err:
            return type(err)  # the answer to the agent has this name

    # The channel gets the value from JSON text.
    raw = json.dumps(value)
    expected = parse(
        lambda: json_format.ParseDict(
            json.loads(raw), kind(), ignore_unknown_fields=True
        )
    )
    found = parse(lambda: otlp._message(kind, json.loads(raw)))
    assert found == expected
    assert otlp._TOKEN not in str(found)


def test_protobuf_gets_no_long_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """Its search of 8 MiB stops the event loop for 210 ms."""
    text = "a" * (otlp._LONG_TEXT + 1)
    sizes: list[int] = []
    real = json_format.ParseDict

    def spy(value: Any, message: Message, **kwargs: Any) -> Message:
        sizes.append(len(json.dumps(value)))
        return real(value, message, **kwargs)

    monkeypatch.setattr(json_format, "ParseDict", spy)
    one = {"name": text, **_attribute({"stringValue": text}, text)}
    body = {
        "resourceSpans": [
            {
                "resource": _attribute({"stringValue": text}),
                "scopeSpans": [{"scope": {"name": text}, "spans": [one]}],
            }
        ]
    }
    found: list[Any] = []
    raw = json.dumps(body).encode()
    assert otlp.read_spans(raw, "json", 10, lambda *args: found.append(args)) == 1
    assert len(sizes) == 3
    assert max(sizes) < 1000
    ((resource, scope, span_),) = found
    (attribute,) = span_.attributes
    texts = (attribute.key, attribute.value.string_value, span_.name, scope.name)
    assert {*texts, resource.attributes[0].value.string_value} == {text}


async def test_an_agent_span_never_takes_the_place_of_the_item_span(env: Env) -> None:
    item = await env.item()
    fake = span(int(item.span_id, 16), trace=item.trace_id, name="fake")
    found = await env.send(fake)
    assert found.partial_success.rejected_spans == 1
    (root,) = (await env.trace(item.trace_id))["spans"]
    assert root["reported"] is False


async def test_the_fallback_attribute_links_only_an_own_item(env: Env) -> None:
    mine, other = await env.item(A), await env.item(B)
    # An item that the agent did not get does not exist for it.
    await env.send(span(1, trace="3" * 32, hagent__inbox_item=mine.id))
    assert (await env.trace("3" * 32))["turn"]["item_id"] is None
    await env.inbox.read(A, wait=0, limit=1, lease=60)
    await env.send(span(1, hagent__inbox_item=mine.id))
    await env.send(span(1, trace="2" * 32, hagent__inbox_item=other.id))
    # The trace context wins: the trace of ``mine`` keeps its item.
    second = await env.item(A)
    await env.send(span(1, trace=mine.trace_id, hagent__inbox_item=second.id))
    assert (await env.trace())["turn"]["item_id"] == mine.id
    assert (await env.trace("2" * 32))["turn"]["item_id"] is None
    assert (await env.trace(mine.trace_id))["turn"]["item_id"] == mine.id


async def test_a_patch_stores_its_trace_context(env: Env) -> None:
    _, raw, _ = await env.call("POST", "/messages", {"draft": True, "text": "a"})
    ident = json.loads(raw)["id"]
    status, raw, _ = await env.call(
        "PATCH",
        f"/messages/{ident}",
        {"append": "b", "final": True},
        headers={"traceparent": f"00-{TRACE}-{5:016x}-01"},
    )
    assert status == 200
    assert json.loads(raw)["trace"] == {"trace_id": TRACE, "span_id": f"{5:016x}"}
    (record,) = (await env.trace())["records"]
    assert (record["type"], record["id"]) == ("message", ident)


async def test_a_harness_request_links_to_its_span(env: Env) -> None:
    now = datetime.now(UTC).isoformat()

    def post(conn: sqlite3.Connection) -> None:
        with conn:
            Messages.insert_card(
                conn,
                A,
                "4" * 32,
                text="I need the hall light.",
                title="Request",
                traceparent=f"00-{TRACE}-{6:016x}-01",
                now=now,
            )

    await env.providers.db.run(post)
    (record,) = (await env.trace())["records"]
    assert (record["type"], record["request_id"], record["span_id"]) == (
        "request",
        "req-" + "4" * 32,
        f"{6:016x}",
    )
    assert [t["trace_id"] for t in await env.turns()] == [TRACE]


async def test_a_call_without_a_trace_stays_outside_a_turn(env: Env) -> None:
    zeros = f"00-{'0' * 32}-{'0' * 16}-01"
    for header in (None, "junk", zeros):
        assert await env.model_call(header) == 200
    assert await env.one("SELECT COUNT(*) FROM provider_calls") == 3
    assert await env.rows("SELECT 1 FROM provider_calls WHERE trace_id NOT NULL") == []
    _, body = await env.get(f"/api/agents/{A}/machine/turns")
    assert body["turns"] == []
    # The calls show for each hour, outside a turn.
    assert sum(h["model_calls"] for h in body["outside"]) == 3
    assert sum(h["cost_usd"] for h in body["outside"]) > 0
    now = datetime.now(UTC)
    hours = {f"{now - timedelta(hours=n):%Y-%m-%dT%H}:00:00Z" for n in (0, 1)}
    assert {h["hour"] for h in body["outside"]} <= hours


async def test_an_ha_call_has_the_trace_of_its_channel_call(tmp_path: Path) -> None:
    kitchen = {"level": "control", "scope": {"entities": ["light.kitchen"]}}
    async with harness(tmp_path) as h, short_dir() as folder:
        agent = await h.agent(tools__ha=kitchen)
        gateway = HAGateway(
            HAServices(
                reader=h.agents.reader,
                ha=h.client,
                states=h.states,
                grounds=h.grounds,
                executor=lambda: h.executor,
                registry=lambda: h.registry,
                audit=lambda: h.audit,
            )
        )

        async def facts(_agent_id: str) -> dict[str, Any] | None:
            return {}

        server = ChannelServer(facts, ChannelServices(ha=gateway, ha_client=h.client))
        sock = folder / "hagent.sock"
        await server.open(agent.id, sock, None)
        header = {"traceparent": f"00-{TRACE}-{7:016x}-01"}
        try:
            # One connection: a call without the header after one with it.
            async with aiohttp.ClientSession(
                connector=aiohttp.UnixConnector(path=str(sock), limit=1)
            ) as session:
                base = "http://127.0.0.1:3180/ha/api"
                for entity in ("light.kitchen", "light.hall"):
                    url = f"{base}/services/light/turn_on"
                    async with session.post(
                        url, json={"entity_id": entity}, headers=header
                    ) as response:
                        await response.read()
                async with session.get(f"{base}/states", headers=header) as response:
                    assert response.status == 200
                async with session.get(f"{base}/states") as response:
                    assert response.status == 200
            # curl in a shell with the trace context (TASK-210.34).
            (tmp_path / ".curlrc").write_text(CURLRC)
            curl = await asyncio.create_subprocess_exec(
                "/bin/bash",
                "-c",
                f"curl -sSf -o /dev/null --unix-socket {sock} {base}/states",
                env={
                    "PATH": os.environ["PATH"],
                    "CURL_HOME": str(tmp_path),
                    "TRACEPARENT": header["traceparent"],
                },
            )
            assert await curl.wait() == 0
            rows = await h.db.run(
                lambda c: c.execute(
                    "SELECT decision, trace_id, span_id FROM tool_audit ORDER BY id"
                ).fetchall()
            )
            body = await h.db.run(lambda c: _trace_json(c, agent.id))
        finally:
            await server.close_all()
    linked = (TRACE, f"{7:016x}")
    assert [(r["decision"], (r["trace_id"], r["span_id"])) for r in rows] == [
        ("allowed", linked),
        ("denied", linked),
        ("allowed", linked),
        ("allowed", (None, None)),
        ("allowed", linked),
    ]
    assert [r["decision"] for r in body["records"]] == [
        "allowed",
        "denied",
        "allowed",
        "allowed",
    ]
    assert body["turn"]["ha_calls"] == 4
    assert body["turn"]["errors"] == 1


# ------------------------------------------------------- model content


async def test_each_model_message_is_stored_once(env: Env) -> None:
    system = [{"type": "text", "content": "Keep warm. " * 2000}]
    history = [{"role": "user", "parts": [{"content": f"é{n}"}]} for n in range(3)]
    # The agent sends the JSON text of the array, or the array itself.
    await env.send(
        span(
            1,
            gen_ai__system_instructions=json.dumps(system),
            gen_ai__input__messages=json.dumps(history[:2]),
            hagent__refs__input_messages=["sha256:forged"],
        ),
        span(2, gen_ai__system_instructions=system, gen_ai__input__messages=history),
    )
    body = await env.trace()
    first, second = (s["attributes"] for s in body["spans"])
    addresses = [address_of(m)[0] for m in history]
    assert first["hagent.refs.input_messages"] == addresses[:2]
    assert second["hagent.refs.input_messages"] == addresses
    assert "gen_ai.input.messages" not in first
    # The full text: no 8 KiB cut.
    (ref,) = second["hagent.refs.system_instructions"]
    assert body["messages"][ref] == system[0]
    assert "hagent.truncated" not in second
    assert await env.one(MESSAGES) == 4

    # A replace drops the references of the old span; a message goes with
    # its last reference.
    await env.send(span(2, gen_ai__input__messages=history[:1]))
    assert set((await env.trace())["messages"]) == {
        ref,
        *addresses[:2],
    }
    assert await env.one("SELECT COUNT(*) FROM machine_spans") == 2


@pytest.mark.parametrize(
    "value", ["not JSON", '["text"]', '{"a": 1}', "[NaN]", "[" * 5000, '[{"a": NaN}]']
)
async def test_another_form_of_content_stays_an_attribute(env: Env, value: str) -> None:
    await env.send(span(1, gen_ai__input__messages=value))
    (found,) = (await env.trace())["spans"]
    assert found["attributes"] == {"gen_ai.input.messages": value}


async def test_a_lone_surrogate_never_fails_the_store(env: Env) -> None:
    await env.send(
        span(1, gen_ai__input__messages='[{"a": "\\ud800"}]', name="é" * 400)
    )
    body = await env.trace()
    assert list(body["messages"].values()) == [{"a": "?"}]
    assert len(body["spans"][0]["name"].encode()) <= traces.MAX_NAME


# ------------------------------------------------------- AC 2: limits


async def test_a_span_keeps_its_size_limits(env: Env) -> None:
    many: dict[str, Any] = {f"k{n}": "x" * 20_000 for n in range(200)}
    big = span(1, **many)
    for n in range(50):
        big.events.add(
            name=f"e{n}", attributes=[KeyValue(key="a", value=_any("y" * 9000))]
        )
        big.links.add(trace_id=b"1" * 16, span_id=b"2" * 8)
    nulls: dict[str, Any] = {"k" * 250 + str(n): "\x00" * 9000 for n in range(128)}
    hostile = span(2, **nulls)
    small = span(3, text="z" * 9000, other=["q" * 9000])
    found = await env.send(big, hostile, small)
    assert not found.HasField("partial_success")
    one, two, three = (await env.trace())["spans"]
    assert len(one["attributes"]) <= traces.MAX_ATTRIBUTES + 1
    assert len(one["events"]) <= traces.MAX_EVENTS
    assert len(one["links"]) <= traces.MAX_LINKS
    assert len(three["attributes"]["text"]) == traces.MAX_VALUE_BYTES
    assert isinstance(three["attributes"]["other"], str)
    for part in (one, two, three):
        assert part["attributes"]["hagent.truncated"] is True
    sizes = await env.rows("SELECT length(CAST(data AS BLOB)) FROM machine_spans")
    assert all(s[0] <= traces.MAX_SPAN_BYTES + 100 for s in sizes)


async def test_spans_past_a_limit_are_dropped_and_counted(env: Env) -> None:
    env.limits.update(spans_per_request=3, spans_per_hour=4, spans_per_day=5)
    found = await env.send(*(span(n) for n in range(1, 6)))
    assert found.partial_success.rejected_spans == 2
    assert "past the limit of one request" in found.partial_success.error_message

    found = await env.send(span(11), span(12))
    assert found.partial_success.rejected_spans == 1
    assert found.partial_success.error_message == (
        "hagent: dropped 1 span past the hourly limit"
    )
    env.clock.shift = timedelta(hours=1)
    found = await env.send(span(21), span(22))
    assert found.partial_success.error_message == (
        "hagent: dropped 1 span past the daily limit"
    )
    env.clock.shift = timedelta(hours=26)
    assert not (await env.send(span(31))).HasField("partial_success")

    assert await env.one("SELECT COUNT(*) FROM machine_spans") == 6
    assert (await env.trace())["dropped"] == 2
    _, body = await env.get(f"/api/agents/{A}/machine/turns")
    counts = {d["reason"]: d["count"] for d in body["dropped_spans"]}
    assert counts == {"request_limit": 2, "hourly_limit": 1, "daily_limit": 1}


async def test_a_resent_span_counts_but_never_doubles(env: Env) -> None:
    env.limits.update(spans_per_hour=3)
    for _ in range(3):
        await env.send(span(1))
    assert (await env.send(span(1))).partial_success.rejected_spans == 1
    assert await env.one("SELECT COUNT(*) FROM machine_spans") == 1


async def test_bad_spans_drop_and_leave_no_trace(env: Env) -> None:
    now = datetime.now(UTC)
    bad_id = span(1)
    bad_id.trace_id = b"short"
    found = await env.send(
        bad_id,
        span(0),
        span(2, start=now - timedelta(days=8)),
        span(3, start=now + timedelta(hours=2)),
    )
    assert found.partial_success.rejected_spans == 4
    assert await env.one("SELECT COUNT(*) FROM machine_traces") == 0
    assert (await env.get(f"/api/inspect/traces/{TRACE}?agent_id={A}"))[0] == 404


async def test_the_retention_deletes_spans_and_their_messages(env: Env) -> None:
    content = json.dumps([{"role": "user", "content": "old"}])
    both = json.dumps([{"role": "user", "content": "kept"}])
    old = datetime.now(UTC) - timedelta(days=6)
    await env.send(
        span(1, start=old, gen_ai__input__messages=content),
        span(2, start=old, gen_ai__input__messages=both),
        span(3, trace="3" * 32, gen_ai__input__messages=both),
    )
    env.clock.shift = timedelta(days=2)
    await env.traces.prune(0)
    assert [r[0] for r in await env.rows("SELECT span_id FROM machine_spans")] == [
        f"{3:016x}"
    ]
    assert await env.one(MESSAGES) == 1
    counts = await env.one("SELECT deleted FROM retention_runs WHERE job='traces'")
    assert json.loads(counts)["machine_spans"] == 2
    assert len(await env.turns()) == 1
    env.clock.shift = timedelta(days=20)
    await env.traces.prune(0)
    for table in ("spans", "model_messages", "span_refs", "traces", "span_counts"):
        assert await env.count(table) == 0, table
    assert await env.one("SELECT SUM(bytes) FROM machine_trace_usage") == 0


async def test_a_size_limit_deletes_the_oldest_trace_first(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(traces, "MIB", 1000)
    monkeypatch.setattr(traces, "BATCH_SPANS", 2)

    def content(n: int) -> str:
        return json.dumps([{"n": n, "text": "x" * 2000}])

    async def fill(trace: str, agent: str) -> None:
        await env.send(
            *(
                span(n, trace=trace, gen_ai__input__messages=content(n))
                for n in range(1, 6)
            ),
            agent=agent,
        )

    async def held() -> list[tuple[str, str, int]]:
        rows = await env.rows(
            "SELECT agent_id, trace_id, spans FROM machine_traces ORDER BY id"
        )
        return [(r[0][0], r[1][0], r[2]) for r in rows]

    async def usage(agent: str) -> int:
        return int(
            await env.one(
                "SELECT bytes FROM machine_trace_usage WHERE agent_id=?", agent
            )
        )

    await fill("1" * 32, A)
    size = await usage(A)
    await fill("2" * 32, A)
    # The second trace shares the messages: they count once.
    assert await usage(A) < 1.5 * size

    # The limit of the agent: the whole oldest trace goes, B keeps its own.
    await fill("3" * 32, B)
    env.limits["agent_mib"] = size // 1000 + 2
    await env.send(span(9, trace="2" * 32))
    assert await held() == [("a", "2", 6), ("b", "3", 5)]
    # The limit of the install: the oldest trace of all agents goes.
    env.limits["install_mib"] = size // 1000 + 1
    await fill("4" * 32, B)
    assert await held() == [("b", "4", 5)]
    assert await usage(A) == 0
    # One trace past the limit loses its oldest spans only.
    env.limits["install_mib"] = 6
    await env.traces.prune(0)
    ((_, trace, left),) = await held()
    assert trace == "4"
    assert 0 < left < 5
    counts = await env.one("SELECT deleted FROM retention_runs WHERE job='traces'")
    assert json.loads(counts)["machine_spans"] == 5 - left


async def test_a_size_limit_keeps_the_turn_with_app_records(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = await env.item()
    await env.send(span(1, trace=item.trace_id))
    monkeypatch.setattr(traces, "MIB", 1)
    env.limits["agent_mib"] = 1
    await env.traces.prune(0)
    (turn,) = await env.turns()
    assert (turn["item_id"], turn["spans"]) == (item.id, 0)


# ------------------------------------------------------- the wire


@pytest.mark.parametrize("kind", [PB, JSON])
async def test_a_bad_body_is_a_400_with_a_status_body(env: Env, kind: str) -> None:
    good = export(span(1))
    for raw in (good[:-3], b"\xff\xff\xff", b"[1]", b"[" * 100_000):
        status, body, headers = await env.call(
            "POST", "/otel/v1/traces", raw=raw, headers={"Content-Type": kind}
        )
        assert status == 400
        assert headers["Content-Type"].startswith(kind)
        found = (
            Status.FromString(body) if kind == PB else json_format.Parse(body, Status())
        )
        assert found.code == 3
        assert found.message.startswith("hagent: ")
    assert await env.one("SELECT COUNT(*) FROM machine_spans") == 0


async def test_gzip_and_the_body_limits(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def post(raw: bytes, **headers: str) -> int:
        status, _, _ = await env.call(
            "POST", "/otel/v1/traces", raw=raw, headers={"Content-Type": PB, **headers}
        )
        return status

    packed = {"Content-Encoding": "gzip"}
    assert await post(gzip.compress(export(span(1))), **packed) == 200
    assert await env.one("SELECT COUNT(*) FROM machine_spans") == 1
    assert await post(b"not gzip", **packed) == 400
    assert await post(export(span(1)), **{"Content-Type": "text/plain"}) == 400
    bomb = gzip.compress(b"\x00" * (bodies.MAX_BODY_BYTES + 1))
    assert await post(bomb, **packed) == 413
    monkeypatch.setattr(trace_routes, "MAX_COMPRESSED_BYTES", 10)
    assert await post(gzip.compress(export(span(1))), **packed) == 413


async def test_a_flood_of_empty_fields_is_refused(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(otlp, "MAX_FIELDS", 1000)
    # A span with 2000 empty attributes (field 9, length 0).
    raw = b"\x4a\x00" * 2000
    for number in (2, 2, 1):
        size = len(raw)
        head = bytes([number << 3 | 2, size & 0x7F | 0x80, size >> 7])
        raw = head + raw
    status, body, _ = await env.call(
        "POST", "/otel/v1/traces", raw=raw, headers={"Content-Type": PB}
    )
    assert status == 400
    assert "fields" in Status.FromString(body).message


def _field(number: int, data: bytes) -> bytes:
    """A length-delimited field of a protobuf message."""
    size, head = len(data), bytearray([number << 3 | 2])
    while size > 0x7F:
        head.append(size & 0x7F | 0x80)
        size >>= 7
    return bytes([*head, size]) + data


def _flood(values: int) -> bytes:
    """One attribute with an array of empty values: 2 bytes for each."""
    return _field(1, b"k") + _field(2, _field(5, b"\x0a\x00" * values))


def _request(resource: bytes, scope: bytes, *spans: bytes) -> bytes:
    scoped = _field(1, scope) + b"".join(_field(2, s) for s in spans)
    return _field(1, _field(1, resource) + _field(2, scoped))


def _decode(body: bytes, encoding: otlp.Encoding = "protobuf") -> traces.Decoded:
    now = datetime.now(UTC)
    return traces.decode(body, encoding, 5000, now, now - timedelta(days=7))


@pytest.mark.parametrize("part", ["resource", "scope", "span", "event"])
def test_nested_fields_count_against_the_limit(
    monkeypatch: pytest.MonkeyPatch, part: str
) -> None:
    monkeypatch.setattr(otlp, "MAX_FIELDS", 1000)

    def body(values: int) -> bytes:
        flood = _flood(values)
        one = span(1).SerializeToString()
        if part == "span":
            one += _field(9, flood)
        if part == "event":
            one += _field(11, _field(3, flood))
        return _request(
            _field(1, flood) if part == "resource" else b"",
            _field(3, flood) if part == "scope" else b"",
            one,
        )

    assert len(_decode(body(900)).rows) == 1
    with pytest.raises(otlp.MalformedError, match="1000 fields"):
        _decode(body(1000))


def test_a_deep_protobuf_value_is_refused() -> None:
    value = b""
    for _ in range(200):
        value = _field(5, _field(1, value))
    attribute = _field(1, _field(1, b"k") + _field(2, value))
    with pytest.raises(otlp.MalformedError, match="levels deep"):
        _decode(_request(attribute, b"", span(1).SerializeToString()))


async def test_a_json_body_past_a_limit_is_refused_before_the_parse(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_: object, **__: object) -> Any:
        pytest.fail("the body was parsed")

    async def post(raw: bytes) -> tuple[int, str]:
        status, body, _ = await env.call(
            "POST",
            "/otel/v1/traces",
            raw=gzip.compress(raw, 1),
            headers={"Content-Type": JSON, "Content-Encoding": "gzip"},
        )
        return status, json.loads(body)["message"]

    with monkeypatch.context() as patch:
        patch.setattr(
            json_text, "json", types.SimpleNamespace(loads=never, dumps=json.dumps)
        )
        for raw, text in (
            (b'{"x":[' + b"[]," * 1_100_000 + b"[]]}", "values"),
            (b'{"x":' + b"[" * 200 + b"]" * 200 + b"}", "levels deep"),
            (b'{"x":' + b"1" * 5000 + b"}", "characters"),
        ):
            status, message = await post(raw)
            assert status == 400
            assert text in message
    # The count reads UTF-8, so the parse must not read UTF-16.
    assert (await post(json.dumps({"x": 1}).encode("utf-16")))[0] == 400
    status, message = await post(b'{"x":"' + b"a" * trace_routes.MAX_JSON_BYTES + b'"}')
    assert (status, message) == (413, "hagent: the JSON body is above 8 MiB")


async def test_the_model_path_refuses_a_json_flood(env: Env) -> None:
    for raw, text in (
        (b'{"messages":[' + b"[]," * 1_100_000 + b"[]]}", "values"),
        (b'{"messages":' + b"[" * 5000 + b"]" * 5000 + b"}", "levels deep"),
        (b"{", "not JSON"),
        (b"[]", "not an object"),
    ):
        status, body, headers = await env.call(
            "POST", "/llm/openai/v1/chat/completions", raw=raw
        )
        assert status == 400
        assert text in json.loads(body)["error"]["message"]
        assert "Hagent-Request" in headers
    assert await env.one("SELECT COUNT(*) FROM provider_calls") == 0


async def test_the_cost_of_a_resource_does_not_grow_with_the_spans(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review sent 4 MiB of values with 50 spans: 36 s. The app converted
    the resource again for each span, so the test counts the conversions."""
    converted: list[type] = []
    source = traces._source

    def counted(value: Any, out: traces.Decoded) -> str | None:
        converted.append(type(value))
        return source(value, out)

    monkeypatch.setattr(traces, "_source", counted)
    raw = [span(n).SerializeToString() for n in range(1, 101)]
    body = _request(_field(1, _flood(200_000)), b"", *raw)
    found = _decode(body)
    assert converted == [Resource, InstrumentationScope]
    assert len(found.rows) == 100
    assert len(found.messages) == 1
    (resource,) = found.messages.values()
    data = json.loads(resource)["attributes"]
    assert len(data["k"]) == traces.MAX_VALUE_BYTES
    assert data["hagent.truncated"] is True


@pytest.mark.parametrize(
    "value",
    [
        ["é" * 3000, {"k": "\x00" * 2000}],
        [[] for _ in range(9000)],
        {str(n): n for n in range(3000)},
        ["x" * 8190, "😀"],
        [b"\xff" * 9000],
    ],
)
def test_a_bounded_value_is_the_start_of_the_full_text(value: Any) -> None:
    def build(item: Any) -> AnyValue:
        if isinstance(item, bytes):
            return AnyValue(bytes_value=item)
        out = _any(item) if not isinstance(item, list) else AnyValue()
        if isinstance(item, list):
            out.array_value.values.extend(build(x) for x in item)
            out.array_value.SetInParent()
        return out

    full = traces._dumps(traces._value(build(value)))
    found, cut = traces._bounded(build(value), 8192)
    assert cut is True
    assert full.startswith(found)
    assert 8189 <= len(found.encode()) <= 8192
    found, cut = traces._bounded(build(value), len(full.encode()))
    assert (traces._dumps(found), cut) == (full, False)


async def test_a_large_resource_is_stored_and_returned_once(env: Env) -> None:
    """The review sent 0.3 MiB and got 307 MiB of rows."""
    big = b"".join(
        _field(1, _any_attribute(f"k{n}", "x" * 8000).SerializeToString())
        for n in range(8)
    )
    raw = [span(n).SerializeToString() for n in range(1, 1001)]
    status, _, _ = await env.call(
        "POST",
        "/otel/v1/traces",
        raw=_request(big, b"", *raw),
        headers={"Content-Type": PB},
    )
    assert status == 200
    assert await env.count("spans") == 1000
    assert await env.one("SELECT bytes FROM machine_trace_usage") < 1_000_000
    _, body, _ = await env.raw_trace()
    assert len(body) < 2_000_000
    answer = json.loads(body)
    (resource,) = {s["resource"] for s in answer["spans"]}
    assert len(answer["sources"][resource]["attributes"]["k7"]) == 8000
    # The resource goes with its last span.
    env.clock.shift = timedelta(days=20)
    await env.traces.prune(0)
    assert await env.count("model_messages") == 0


async def test_the_written_bytes_of_an_hour_have_a_limit(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(traces, "MIB", 1000)
    env.limits.update(mib_per_hour=10, agent_mib=10_000, install_mib=10_000)

    def content(n: int) -> str:
        return json.dumps([{"n": n, "text": "x" * 3000}])

    found = await env.send(
        *(span(n, gen_ai__input__messages=content(n)) for n in range(1, 6))
    )
    assert found.partial_success.error_message == (
        "hagent: dropped 2 spans past the hourly size limit"
    )
    # The deleted spans count too: the limit is about the writes.
    await env.rows("DELETE FROM machine_spans")
    assert (await env.send(span(9))).partial_success.rejected_spans == 1
    assert not (await env.send(span(9), agent=B)).HasField("partial_success")
    env.clock.shift = timedelta(hours=1)
    assert not (await env.send(span(9))).HasField("partial_success")
    _, body = await env.get(f"/api/agents/{A}/machine/turns")
    counts = [(d["reason"], d["count"]) for d in body["dropped_spans"]]
    assert counts == [("hourly_bytes", 3)]


async def test_a_flood_in_a_content_text_is_not_parsed(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(traces, "MAX_CONTENT_VALUES", 1000)
    flood = '[{"a":[' + "[]," * 1000 + "[]]}]"
    deep = '[{"a":' + "[" * 200 + "]" * 200 + "}]"
    # ``json.loads`` of these bytes reads UTF-16.
    wide = '[{"a":1}]'.encode("utf-16-le").decode()
    good = json.dumps([{"a": 1}])
    found = await env.send(
        *(
            span(n, gen_ai__input__messages=text)
            for n, text in enumerate((good, wide, flood, deep), 1)
        )
    )
    assert not found.HasField("partial_success")
    body = await env.trace()
    kept = [s["attributes"] for s in body["spans"]]
    assert [a.get("gen_ai.input.messages") for a in kept] == [None, wide, flood, deep]
    assert list(body["messages"].values()) == [{"a": 1}]
    # The limit counts the values of the request, not of one text.
    half = json.dumps([{"a": [0] * 600}])
    await env.send(*(span(n, gen_ai__input__messages=half) for n in (11, 12)))
    refs = "hagent.refs.input_messages"
    spans = (await env.trace())["spans"]
    assert [refs in s["attributes"] for s in spans[-2:]] == [True, False]


async def test_a_text_past_the_limit_ends_the_count_of_the_request(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The review sent 16 such texts: each one cost a new full count."""
    monkeypatch.setattr(traces, "MAX_CONTENT_VALUES", 1000)
    counted = []
    count = json_text.count_values

    def spy(raw: bytes, *limits: int) -> int:
        counted.append(len(raw))
        return count(raw, *limits)

    monkeypatch.setattr(json_text, "count_values", spy)
    flood = '[{"a":[' + "[]," * 1000 + "[]]}]"
    await env.send(*(span(n, gen_ai__input__messages=flood) for n in range(1, 6)))
    assert counted == [len(flood)]
    spans = (await env.trace())["spans"]
    assert [s["attributes"]["gen_ai.input.messages"] for s in spans] == [flood] * 5


@pytest.mark.parametrize("form", ["array", "text"])
async def test_a_large_model_message_stays_a_cut_attribute(
    env: Env, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    """The review sent control characters and one emoji: the canonical JSON
    needs 6 characters for each one, and Python 4 bytes for each of these."""
    monkeypatch.setattr(traces, "MAX_MESSAGE_BYTES", 40_000)

    def content(size: int) -> Any:
        found = [{"a": 1}, {"a": "\x01" * size + "😀"}]
        return found if form == "array" else json.dumps(found, ensure_ascii=False)

    # The JSON text has 6 characters for a control character already.
    fits = 39_000 if form == "array" else 6_500
    converted = []
    address = traces.address_of

    def spy(message: Any) -> tuple[str, bytes]:
        if "attributes" not in message:  # not a source
            converted.append(message)
        return address(message)

    monkeypatch.setattr(traces, "address_of", spy)
    await env.send(span(1, gen_ai__input__messages=content(fits + 1000)))
    assert converted == []
    (found,) = (await env.trace())["spans"]
    text = found["attributes"]["gen_ai.input.messages"]
    assert text.startswith('[{"a":') and "\\u0001" in text
    assert traces.MAX_VALUE_BYTES - 3 <= len(text.encode()) <= traces.MAX_VALUE_BYTES
    assert found["attributes"]["hagent.truncated"] is True
    assert await env.one(MESSAGES) == 0

    # The limit is for one message, not for the attribute.
    await env.send(span(1, gen_ai__input__messages=content(fits)))
    many = [{"n": n, "a": "x" * 30_000} for n in range(4)]
    await env.send(
        span(2, gen_ai__input__messages=many if form == "array" else json.dumps(many))
    )
    body = await env.trace()
    assert all("hagent.truncated" not in s["attributes"] for s in body["spans"])
    stored = list(body["messages"].values())
    assert {"a": "\x01" * fits + "😀"} in stored
    assert all(m in stored for m in many)


def test_the_memory_of_one_request_of_control_characters() -> None:
    """The review: one message of 8 MiB took 480 MiB. Many messages below the
    limit of one message must not add up to the same."""
    size = traces.MAX_MESSAGE_BYTES // 16

    def body(messages: int) -> bytes:
        items = b"".join(
            _field(
                1,
                _field(
                    6,
                    _field(
                        1,
                        _field(1, b"a")
                        + _field(2, _field(1, b"\x01" * size + f"😀{n}".encode())),
                    ),
                ),
            )
            for n in range(messages)
        )
        attribute = _field(1, b"gen_ai.input.messages") + _field(2, _field(5, items))
        one = span(1).SerializeToString() + _field(9, attribute)
        return _request(b"", b"", one)

    raw = body(16)
    _decode(body(1))
    tracemalloc.start()
    try:
        found = _decode(raw)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(found.messages) == 16
    # The stored text is 6 times the body. As Python strings it was 24 times.
    assert peak < 16 * len(raw)


async def test_waiting_trace_requests_leave_the_other_calls_free(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(channel_module, "MAX_OPEN_REQUESTS", 2)
    monkeypatch.setattr(trace_routes, "MAX_OPEN", 4)
    go, real, started = asyncio.Event(), env.traces.ingest, asyncio.Event()

    async def slow(*args: Any) -> Any:
        started.set()
        await go.wait()
        return await real(*args)

    monkeypatch.setattr(env.traces, "ingest", slow)
    waiting = [asyncio.create_task(env.send(span(n))) for n in range(1, 7)]
    # The requests past the limit get their answer at once.
    async with asyncio.timeout(WAIT_SECONDS):
        await started.wait()
        early = asyncio.as_completed(waiting)
        for _ in range(2):
            await anext(early)
    assert (await env.call("GET", "/self"))[0] == 200
    assert await env.model_call(None) == 200
    go.set()
    answers = await asyncio.gather(*waiting)
    texts = [a.partial_success.error_message for a in answers if a.partial_success]
    refused = [t for t in texts if t]
    assert refused == ["hagent: dropped: too many open trace requests"] * 2
    assert await env.count("spans") == 4
    _, body = await env.get(f"/api/agents/{A}/machine/turns")
    counts = {d["reason"]: d["count"] for d in body["dropped_spans"]}
    assert counts == {"open_requests": 2}


async def test_a_trace_past_the_limit_of_all_agents_is_dropped(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The trace bodies count with all other requests (TASK-210.31). An
    exporter must not get a 429."""
    monkeypatch.setattr(bodies, "SMALL_BYTES", 0)
    total = env.total
    total.limit = 1000
    with Bodies(total.share("o" * 32)).hold() as other:
        other.resize(1000)
        answer = await env.send(span(1))
        assert answer.partial_success.error_message == (
            "hagent: dropped: the app holds too many request bytes"
        )
    assert total.held == 0
    assert not (await env.send(span(2))).partial_success.error_message
    assert await env.count("spans") == 1
    _, body = await env.get(f"/api/agents/{A}/machine/turns")
    counts = {d["reason"]: d["count"] for d in body["dropped_spans"]}
    assert counts == {"open_requests": 1}


async def test_a_cancelled_call_leaves_no_trace_context() -> None:
    async def facts(_agent_id: str) -> dict[str, Any] | None:
        return {}

    async def cancelled(_request: web.Request) -> web.StreamResponse:
        assert current_trace.get() == (TRACE, f"{1:016x}")
        raise asyncio.CancelledError

    app = web.Application()
    app[channel_module.OPEN] = channel_module._Count()
    app[BODIES] = Bodies()
    header = {"traceparent": f"00-{TRACE}-{1:016x}-01"}
    request = make_mocked_request("GET", "/self", headers=header, app=app)
    with pytest.raises(asyncio.CancelledError):
        await ChannelServer(facts)._middleware(request, cancelled)
    assert current_trace.get() is None
    assert app[channel_module.OPEN].value == 0


async def test_the_trace_paths_never_ask_for_a_retry(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(channel_module, "MAX_OPEN_REQUESTS", 0)
    status, _, _ = await env.call("GET", "/self")
    assert status == 429
    await env.send(span(1))

    async def broken(*_: object) -> Any:
        raise sqlite3.OperationalError

    monkeypatch.setattr(env.traces, "ingest", broken)
    status, body, _ = await env.call(
        "POST", "/otel/v1/traces", raw=export(span(1)), headers={"Content-Type": PB}
    )
    assert status == 500
    assert Status.FromString(body).message == "hagent: the channel failed"


@pytest.mark.parametrize("kind", [PB, JSON])
async def test_metrics_and_logs_are_rejected_with_a_200(env: Env, kind: str) -> None:
    metrics = ExportMetricsServiceRequest()
    scoped = metrics.resource_metrics.add().scope_metrics.add()
    for _ in range(2):
        scoped.metrics.add(name="m").sum.data_points.add(as_int=1)
    scoped.metrics.add(name="h").histogram.data_points.add(count=1)
    logs = ExportLogsServiceRequest()
    logs.resource_logs.add().scope_logs.add().log_records.add(severity_text="x")

    async def post(path: str, request: Any, answer: Any) -> Any:
        raw = (
            request.SerializeToString()
            if kind == PB
            else json_format.MessageToJson(request).encode()
        )
        status, body, _ = await env.call(
            "POST", path, raw=raw, headers={"Content-Type": kind}
        )
        assert status == 200
        found = (
            type(answer).FromString(body)
            if kind == PB
            else json_format.Parse(body, answer)
        )
        assert found.partial_success.error_message == "hagent: traces only"
        return found.partial_success

    found = await post("/otel/v1/metrics", metrics, ExportMetricsServiceResponse())
    assert found.rejected_data_points == 3
    found = await post("/otel/v1/logs", logs, ExportLogsServiceResponse())
    assert found.rejected_log_records == 1


def test_the_env_file_points_the_exporter_at_the_channel() -> None:
    values = dict(ENV)
    assert values["OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"] == (
        "http://127.0.0.1:3180/otel/v1/traces"
    )
    assert values["OTEL_EXPORTER_OTLP_PROTOCOL"] == "http/protobuf"
    assert values["OTEL_METRICS_EXPORTER"] == values["OTEL_LOGS_EXPORTER"] == "none"


# ------------------------------------------------------- AC 3: no trust


async def test_no_cost_budget_or_audit_value_comes_from_a_span(env: Env) -> None:
    item = await env.item()
    assert await env.model_call(f"00-{item.trace_id}-{1:016x}-01") == 200
    meter = env.providers.component.meter
    budget = await meter.budget_state(A)
    (turn,) = await env.turns()
    calls = [tuple(r) for r in await env.rows("SELECT * FROM provider_calls")]

    await env.send(
        span(
            1,
            trace=item.trace_id,
            name="chat gpt",
            start=datetime.now(UTC) - timedelta(days=1),
            gen_ai__operation__name="chat",
            gen_ai__usage__input_tokens=10**9,
            gen_ai__usage__output_tokens=10**9,
            gen_ai__usage__cost=1000.0,
            operation__cost=1000.0,
            hagent__cost_usd=1000.0,
        )
    )
    assert await meter.budget_state(A) == budget
    assert [tuple(r) for r in await env.rows("SELECT * FROM provider_calls")] == calls
    assert await env.one("SELECT COUNT(*) FROM tool_audit") == 0
    (after,) = await env.turns()
    assert after == {**turn, "spans": 1}
    # Only the attributes of the span, marked as reported, hold its claim.
    body = await env.trace(item.trace_id)
    (claim,) = [s for s in body["spans"] if s["name"] == "chat gpt"]
    assert claim["reported"] is True
    assert claim["attributes"]["gen_ai.usage.cost"] == 1000.0
    assert body["turn"]["cost_usd"] == turn["cost_usd"]


def test_only_the_trace_modules_read_the_span_tables() -> None:
    """The meter, the budgets, the scope check and the reports have no path
    to a span."""
    source = Path(traces.__file__).parents[1]
    readers = {
        str(p.relative_to(source))
        for p in source.rglob("*.py")
        if "machine_spans" in (text := p.read_text())
        or "machine_model_messages" in text
    }
    assert readers == {
        "machine/traces.py",
        "machine/trace_view.py",
        "agents/retention.py",
    }


# ------------------------------------------------------- isolation


async def test_an_agent_never_reaches_the_traces_of_another(env: Env) -> None:
    item = await env.item(A)
    content = json.dumps([{"role": "user", "content": "secret of A"}])
    await env.send(
        span(1, trace=item.trace_id, name="mine", gen_ai__input__messages=content)
    )
    # B claims the trace, the span and the name of A.
    await env.send(
        span(
            1,
            trace=item.trace_id,
            name="forged",
            agent_id=A,
            hagent__inbox_item=item.id,
        ),
        agent=B,
    )
    assert await env.model_call(f"00-{item.trace_id}-{1:016x}-01", agent=B) == 200

    mine = await env.trace(item.trace_id)
    assert [s["name"] for s in mine["spans"]] == [
        f"hagent.inbox_item {item.id}",
        "mine",
    ]
    assert mine["records"] == []
    assert mine["turn"]["model_calls"] == 0
    other = await env.trace(item.trace_id, agent=B)
    assert [s["name"] for s in other["spans"]] == ["forged"]
    assert other["messages"] == {}
    assert other["turn"]["item_id"] is None
    assert other["turn"]["model_calls"] == 1

    # The same message of B gets its own row; a delete of A leaves it.
    await env.send(span(2, trace="9" * 32, gen_ai__input__messages=content), agent=B)
    assert await env.one(MESSAGES) == 2
    await env.providers.db.run(lambda c: prune_machine_batch(c, A, limit=100))
    assert (
        await env.one("SELECT COUNT(*) FROM machine_spans WHERE agent_id = ?", A) == 0
    )
    assert list((await env.trace("9" * 32, agent=B))["messages"].values()) == [
        {"role": "user", "content": "secret of A"}
    ]
    # No channel path reads a trace.
    status, _, _ = await env.call("GET", "/otel/v1/traces")
    assert status in (404, 405)


async def test_a_deleted_agent_leaves_no_rows(env: Env) -> None:
    await env.providers.db.run(
        lambda c: c.execute("UPDATE agents SET deleted_at = 'x' WHERE id = ?", (A,))
    )
    # The span 0 has no valid ID: the app drops it before the store.
    assert (await env.send(span(1), span(0))).partial_success.rejected_spans == 2
    for table in ("spans", "traces", "span_counts", "model_messages"):
        assert await env.count(table) == 0, table


# ------------------------------------------------------- the routes


async def test_the_turn_list_filters_and_pages(env: Env) -> None:
    operator = await env.item()
    await env.inbox.put(A, "trigger", "schedule", "Schedule 'Morning'", {"trigger": {}})
    await env.inbox.put(A, "trigger", "event", "Event 100%", {"trigger": {}})
    await env.send(span(1, name="Night_job", error=True))

    def causes(found: list[Any]) -> list[str]:
        return [t["cause"] for t in found]

    assert causes(await env.turns()) == ["agent", "event", "schedule", "operator"]
    assert causes(await env.turns("type=message")) == ["operator"]
    assert causes(await env.turns("type=trigger")) == ["event"]
    assert causes(await env.turns("type=schedule")) == ["schedule"]
    (broken,) = await env.turns("type=error")
    assert (broken["errors"], broken["reported_errors"]) == (0, 1)
    assert broken["started_at"] is not None
    assert causes(await env.turns("q=morning")) == ["schedule"]
    assert causes(await env.turns("q=night_")) == ["agent"]
    assert causes(await env.turns("q=%25")) == ["event"]
    assert causes(await env.turns(f"q={operator.trace_id}")) == ["operator"]
    assert (await env.turns("q=hi"))[0]["text"] == "Hi"
    assert await env.turns("since=2100-01-01T00:00:00Z") == []
    assert len(await env.turns("until=2100-01-01T00:00:00%2B02:00")) == 4
    assert await env.turns(agent=B) == []

    _, page = await env.get(f"/api/agents/{A}/machine/turns?limit=3")
    cursor = page["next_cursor"]
    assert re.fullmatch(r"[0-9A-Za-z:.~-]+", cursor)
    _, rest = await env.get(f"/api/agents/{A}/machine/turns?limit=3&before={cursor}")
    assert causes(page["turns"] + rest["turns"]) == causes(await env.turns())
    assert rest["next_cursor"] is None

    for query in (
        "type=x",
        "limit=0",
        "limit=201",
        "before=x",
        "since=2026",
        "q=" + "x" * 201,
    ):
        status, body = await env.get(f"/api/agents/{A}/machine/turns?{query}")
        assert (status, body["error"]["code"]) == (400, "invalid_query"), query


async def test_the_search_reads_the_records_and_the_trigger(env: Env) -> None:
    """The text, the tool, the entity and the error of a turn (TASK-210.27)."""
    item = await env.item()
    at = item.created_at
    await env.inbox.put(
        A, "trigger", "event", "Event", {"data": {"entity_id": "binary_sensor.gate"}}
    )
    await env.rows(
        "INSERT INTO agent_versions (agent_id, version, definition, change,"
        " created_at) VALUES (?, 1, '{}', 'create', ?)",
        A,
        at,
    )
    await env.rows(
        "INSERT INTO tool_audit (created_at, agent_id, agent_version, tool, level,"
        " request, decision, status, error, trace_id) VALUES (?, ?, 1,"
        " 'ha.call_service', 'control', ?, 'allowed', 'error', 'lamp is stuck', ?)",
        at,
        A,
        '{"entity_id": "light.porch"}',
        item.trace_id,
    )
    for query, cause in (
        ("light.porch", "operator"),
        ("CALL_SERVICE", "operator"),
        ("lamp is stuck", "operator"),
        ("binary_sensor.gate", "event"),
    ):
        assert [t["cause"] for t in await env.turns(f"q={query}")] == [cause], query
    assert await env.turns("q=light.attic") == []


async def test_the_search_finds_text_that_json_escapes(env: Env) -> None:
    """N5: the audit log stores its JSON in ASCII, and each JSON text
    escapes a quotation mark."""
    item = await env.item()
    await env.rows(
        "INSERT INTO agent_versions (agent_id, version, definition, change,"
        " created_at) VALUES (?, 1, '{}', 'create', ?)",
        A,
        item.created_at,
    )
    await env.rows(
        "INSERT INTO tool_audit (created_at, agent_id, agent_version, tool, level,"
        " request, decision, status, trace_id) VALUES (?, ?, 1, 'ha.x', 'read', ?,"
        " 'allowed', 'ok', ?)",
        item.created_at,
        A,
        audit._json({"area": "Dachböden", "text": 'say "hi"'}),
        item.trace_id,
    )
    await env.inbox.put(A, "trigger", "event", "Event", {"data": {"x": 'Tür "B"'}})
    for query, cause in (
        ("Dachböden", "operator"),
        ('say "hi"', "operator"),
        ('Tür "B"', "event"),
    ):
        found = await env.turns(urlencode({"q": query}))
        assert [t["cause"] for t in found] == [cause], query


async def test_the_search_refuses_control_characters(env: Env) -> None:
    """N6: SQLite ends a pattern at a NUL, so the search matched each turn."""
    await env.item()
    for query in ("%00", "a%00b", "a%0Ab", "%7F"):
        status, body = await env.get(f"/api/agents/{A}/machine/turns?q={query}")
        assert (status, body["error"]["code"]) == (400, "invalid_query"), query


async def test_a_slow_search_step_makes_the_next_one_smaller(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """N7: turns with large records do not hold the database thread."""
    for _ in range(130):
        await env.item()
    scans = list[int | None]()
    list_turns = trace_view.list_turns

    def counted(conn: sqlite3.Connection, agent_id: str, filters: Any) -> Any:
        scans.append(filters.scan)
        return list_turns(conn, agent_id, filters)

    monkeypatch.setattr(trace_view, "list_turns", counted)
    # Exercise the fast path independently of the host's speed.
    monkeypatch.setattr(trace_api, "SLOW_STEP", float("inf"))
    assert await env.turns("q=zz") == []
    assert scans == [100, 200]
    scans.clear()
    monkeypatch.setattr(trace_api, "SLOW_STEP", 0)
    assert await env.turns("q=zz") == []
    assert scans == [100, 25, 6]


async def test_a_search_stops_when_its_client_is_gone(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S5: a search with few matches reads all turns in steps. Nobody waits
    for the next step of an old request. The server of the app does not cancel
    a handler, but the test server of aiohttp does: so use the real one."""
    for _ in range(12):
        await env.item()
    steps = list[int]()
    go = threading.Event()
    list_turns = trace_view.list_turns

    def slow(*args: Any, **kwargs: Any) -> Any:
        steps.append(1)
        # The first step goes on until the app sees that the client is gone.
        assert go.wait(HANG_SECONDS)
        return list_turns(*args, **kwargs)

    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(MachineTraceApi(cast("Any", _Chat(env.providers.db))).routes())
    await http.start(cast("Any", None))
    url = f"http://127.0.0.1:{http.port}/api/agents/{A}/machine/turns?q=zz"
    async with aiohttp.ClientSession() as session:
        monkeypatch.setattr(trace_view, "SCAN_TURNS", 1)
        monkeypatch.setattr(trace_view, "list_turns", slow)
        request = asyncio.create_task(session.get(url))
        await wait_until(lambda: len(steps) > 0)
        request.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await request
        runner = http._runner
        assert runner is not None
        assert runner.server is not None
        server = runner.server
        await wait_until(lambda: all(c.transport is None for c in server.connections))
        go.set()
        # The server drops the connection when the handler ends.
        await wait_until(lambda: not server.connections)
    await http.stop()
    assert len(steps) == 1, steps


async def test_the_search_reads_the_names_and_the_errors_of_the_spans(
    env: Env,
) -> None:
    item = await env.item()
    await env.send(span(1, name="read the meter", trace=item.trace_id))
    await env.rows(
        "UPDATE machine_spans SET status = 'error', status_message = 'valve stuck'"
    )
    for query, count in (("the meter", 1), ("valve stuck", 1), ("the motor", 0)):
        assert len(await env.turns(f"q={query}")) == count, query


async def test_a_search_finds_a_turn_behind_many_others(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The filters read all turns, not one loaded page. Each database call
    reads few turns, and a search past its time gives the cursor."""
    monkeypatch.setattr(trace_view, "SCAN_TURNS", 5)
    oldest = await env.item()
    for _ in range(23):
        await env.inbox.put(A, "trigger", "event", "Event", {})
    base = f"/api/agents/{A}/machine/turns"
    _, page = await env.get(f"{base}?type=message")
    assert [t["trace_id"] for t in page["turns"]] == [oldest.trace_id]
    assert (page["next_cursor"], page["older"], page["searched_to"]) == (None, 0, None)
    _, page = await env.get(f"{base}?limit=4")
    assert (len(page["turns"]), page["older"]) == (4, 20)

    monkeypatch.setattr(trace_api, "SEARCH_SECONDS", 0)
    found, cursor, calls = list[str](), "", 0
    while True:
        _, page = await env.get(f"{base}?type=message{cursor}")
        found += [t["trace_id"] for t in page["turns"]]
        calls += 1
        if page["next_cursor"] is None:
            break
        assert page["older"] is None
        assert page["searched_to"] is not None
        cursor = f"&before={page['next_cursor']}"
    assert (found, calls) == ([oldest.trace_id], 5)


async def test_only_a_cancel_is_no_error(env: Env) -> None:
    for ended_by in ("cancel", "operator", "limit", None):
        item = await env.item()
        await env.rows(
            "UPDATE machine_inbox SET state = 'expired',"
            " data = json_set(data, '$.ended_by', ?) WHERE trace_id = ?",
            ended_by,
            item.trace_id,
        )
    found = await env.turns("type=error")
    assert [t["errors"] for t in found] == [1, 1]
    assert sorted(t["errors"] for t in await env.turns()) == [0, 0, 1, 1]
    assert [t["removed"] for t in await env.turns()] == [False, False, True, False]


async def test_the_first_span_of_a_trace_pays_its_row(env: Env) -> None:
    await env.send(span(1), span(2), span(1, trace="2" * 32))
    # A replace changes nothing.
    await env.send(span(1, trace="2" * 32))
    rows = await env.rows("SELECT bytes FROM machine_spans ORDER BY id")
    first, second, other = (r[0] for r in rows)
    assert first == other == second + traces.TRACE_OVERHEAD


async def test_one_trace_answer_has_byte_limits(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    contents = [json.dumps([{"n": n, "text": "x" * 2000}]) for n in range(4)]
    await env.send(
        *(
            span(n + 1, text="y" * 3000, gen_ai__input__messages=text)
            for n, text in enumerate(contents)
        )
    )

    def calls(conn: sqlite3.Connection) -> None:
        with conn:
            conn.execute(
                "INSERT INTO agent_versions (agent_id, version, definition, change,"
                " created_at) VALUES (?, 1, '{}', 'create', 'x')",
                (A,),
            )
            conn.executemany(
                "INSERT INTO tool_audit (created_at, agent_id, agent_version, tool,"
                " level, request, decision, status, trace_id) VALUES ('2026-12-10',"
                " ?, 1, 'x', 'read', ?, 'allowed', 'ok', ?)",
                [(A, json.dumps({"n": "z" * size}), TRACE) for size in (10, 5000, 20)],
            )

    await env.providers.db.run(calls)
    full = await env.trace()
    assert (len(full["spans"]), full["spans_omitted"]) == (4, 0)
    assert len(full["messages"]) == 4
    assert [r["request_omitted"] for r in full["records"]] == [False] * 3

    monkeypatch.setattr(trace_view, "MAX_SPAN_BYTES", 12_000)
    monkeypatch.setattr(trace_view, "MAX_MESSAGE_BYTES", 5000)
    monkeypatch.setattr(trace_view, "MAX_REQUEST_BYTES", 1000)
    body = await env.trace()
    assert body["spans"] == full["spans"][:3]
    assert (body["span_count"], body["spans_omitted"]) == (4, 1)
    assert len(body["sources"]) == 2
    # Only the messages of the spans in the answer.
    assert len(body["messages"]) == 2
    assert len(body["messages_omitted"]) == 1
    assert [r["request"] for r in body["records"]] == [
        {"n": "z" * 10},
        None,
        {"n": "z" * 20},
    ]
    assert [r["request_omitted"] for r in body["records"]] == [False, True, False]


async def test_the_memory_of_a_trace_answer_follows_its_text(env: Env) -> None:
    """The review measured 26 bytes of memory for each stored byte: the
    parse of many empty lists."""
    lists: dict[str, Any] = {f"k{n}": [[]] * 2700 for n in range(7)}
    flood = json.dumps([{"a": [[]] * 100_000}])
    await env.send(
        *(span(n, **lists) for n in range(1, 11)),
        span(11, gen_ai__input__messages=flood),
    )
    stored = await env.one("SELECT SUM(bytes) FROM machine_trace_usage")

    def build(conn: sqlite3.Connection) -> tuple[int, int]:
        tracemalloc.start()
        try:
            found = trace_view.read_trace(conn, A, TRACE)
            assert found is not None
            body = b"".join(trace_view.trace_pieces(found))
            return len(body), tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    size, peak = await env.providers.db.run(build)
    assert 800_000 < size < 1.2 * stored
    assert peak < 4 * stored
    assert (await env.trace())["spans"][0]["attributes"]["k0"] == [[]] * 2700


async def test_a_trace_answer_holds_no_secret(env: Env) -> None:
    # The app makes no change for a value that is too short to be a secret.
    secrets = ["plain-key", 'a"é-long-key', "1", "a"]
    item = await env.item()
    await env.send(
        span(1, trace=item.trace_id, name="has plain-key", text='x a"é-long-key y'),
        span(2, gen_ai__input__messages=json.dumps([{"a": 'a"é-long-key'}])),
    )
    chat = cast("Any", _Chat(env.providers.db))
    api = MachineTraceApi(chat, secrets=lambda: secrets)
    for trace in (item.trace_id, TRACE):
        request = make_mocked_request(
            "GET",
            f"/api/inspect/traces/{trace}?agent_id={A}",
            match_info={"trace_id": trace},
        )
        response = await api.trace(request)
        assert isinstance(response.body, bytes)
        text = json.dumps(json.loads(response.body), ensure_ascii=False)
        assert "[redacted]" in text
        assert "plain-key" not in text
        assert 'a\\"é' not in text


async def test_the_routes_refuse_other_agents(env: Env) -> None:
    for agent, code in (("c" * 32, "not_found"), ("d" * 32, "agent_not_found")):
        for path in (
            f"/api/agents/{agent}/machine/turns",
            f"/api/agents/{agent}/machine/turns/{TRACE}",
            f"/api/inspect/traces/{TRACE}?agent_id={agent}",
        ):
            status, body = await env.get(path)
            assert (status, body["error"]["code"]) == (404, code)
    status, body = await env.get(f"/api/agents/{A}/machine/turns/{TRACE}")
    assert (status, body["error"]["code"]) == (404, "trace_not_found")
    status, body = await env.get(f"/api/inspect/traces/{TRACE}")
    assert (status, body["error"]["code"]) == (400, "invalid_query")


async def test_a_turn_outlives_its_trace_row(env: Env) -> None:
    item = await env.item()
    assert await env.model_call(f"00-{item.trace_id}-{1:016x}-01") == 200
    status, before = await env.get(f"/api/agents/{A}/machine/turns/{item.trace_id}")
    assert status == 200
    await env.rows("DELETE FROM machine_traces")
    assert await env.get(f"/api/agents/{A}/machine/turns/{item.trace_id}") == (
        200,
        before,
    )


async def test_hostile_parents_still_make_a_tree(env: Env) -> None:
    # A circle, a span that is its own parent, and a chain of 1000 spans.
    circle = [span(1, parent=2), span(2, parent=1), span(3, parent=3)]
    chain = [span(n, parent=n - 1 if n > 10 else None) for n in range(10, 1010)]
    await env.send(*circle, *chain)
    body = await env.trace()

    def walk(nodes: list[Any], depth: int = 1) -> tuple[int, int]:
        count, deepest = len(nodes), depth if nodes else 0
        for node in nodes:
            more, deep = walk(node["children"], depth + 1)
            count, deepest = count + more, max(deepest, deep)
        return count, deepest

    assert walk(body["spans"]) == (1003, trace_view.MAX_DEPTH)


async def test_a_large_request_leaves_the_loop_free(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The decode runs in a worker thread and the writes in batches. A
    hostile body does not hold the interpreter lock for long.

    The lock is busy for one call of a C parser. So the test looks at the
    bytes of each call and not at a time."""
    body = export(*(span(n, text="x" * 3000) for n in range(1, 3001)))
    flood = b'{"x":[' + b"[]," * 2_600_000 + b"[]]}"
    here = threading.get_ident()
    decoded: list[bool] = []
    parsed: list[int] = []
    batches: list[tuple[bool, int]] = []
    json_parsed: list[int] = []
    decode, parse, store = traces.decode, otlp._parse, traces.store_batch
    loads = json.loads

    def counted_decode(*args: Any) -> traces.Decoded:
        decoded.append(threading.get_ident() != here)
        return decode(*args)

    def counted_parse(kind: Any, data: memoryview, fields: Any) -> Any:
        parsed.append(len(data))
        return parse(kind, data, fields)

    def counted_store(*args: Any, **kwargs: Any) -> Any:
        batches.append((threading.get_ident() != here, len(kwargs["rows"])))
        return store(*args, **kwargs)

    def counted_loads(text: Any, *args: Any, **kwargs: Any) -> Any:
        json_parsed.append(len(text))
        return loads(text, *args, **kwargs)

    monkeypatch.setattr(traces, "decode", counted_decode)
    monkeypatch.setattr(otlp, "_parse", counted_parse)
    monkeypatch.setattr(traces, "store_batch", counted_store)
    monkeypatch.setattr(json, "loads", counted_loads)
    await env.traces.ingest(A, body, "protobuf")
    with pytest.raises(otlp.MalformedError):
        await env.traces.ingest(A, flood, "json")
    # Each decode ran in a thread, and each write on the database thread.
    assert decoded == [True, True]
    assert all(thread for thread, _ in batches)
    assert max(rows for _, rows in batches) <= traces.BATCH_SPANS
    # The app parsed one span at a time, and no JSON text of the flood.
    assert len(parsed) >= 3000
    assert max(parsed) < 10_000
    assert max(json_parsed, default=0) < 100_000
    assert await env.one("SELECT COUNT(*) FROM machine_spans") == 3000


def test_the_default_limits_are_the_limits_of_the_spec() -> None:
    assert DEFAULT_TRACE_LIMITS == {
        "retention_days": 7,
        "spans_per_request": 5000,
        "spans_per_hour": 50_000,
        "spans_per_day": 200_000,
        "mib_per_hour": 256,
        "agent_mib": 256,
        "install_mib": 2048,
    }


# ------------------------------------------- TASK-252: one hour outside a turn


async def _untraced(
    env: Env, agent: str, at: str, rows: list[tuple[str, Any, str]]
) -> None:
    """HA calls without a trace: (tool, request, status) at the time ``at``."""
    await env.rows(
        "INSERT OR IGNORE INTO agent_versions (agent_id, version, definition,"
        " change, created_at) VALUES (?, 1, '{}', 'create', ?)",
        agent,
        at,
    )
    for tool, request, status in rows:
        await env.rows(
            "INSERT INTO tool_audit (created_at, agent_id, agent_version, tool,"
            " level, request, decision, status) VALUES (?, ?, 1, ?, 'read', ?,"
            " ?, ?)",
            at,
            agent,
            tool,
            audit._json(request),
            "denied" if status == "denied" else "allowed",
            status,
        )


async def test_an_hour_outside_a_turn_groups_its_ha_calls(env: Env) -> None:
    now = datetime.now(UTC).replace(microsecond=0)
    hour = f"{now:%Y-%m-%dT%H}:00:00Z"
    # A time with no fraction, at the first second of the hour.
    start = now.replace(minute=0, second=0).isoformat()
    later = now.isoformat()
    get = ("ha.get_state", {"entity_id": "sensor.a"}, "ok")
    history = [
        ("ha.get_history", {"start": f"t{n}", "entity_ids": ["sensor.b"]}, "ok")
        for n in range(3)
    ]
    await _untraced(env, A, start, [get, *history])
    await _untraced(
        env, A, later, [get, get, ("ha.get_state", {"entity_id": "x.y"}, "denied")]
    )
    status, body = await env.get(f"/api/agents/{A}/machine/outside/{hour}/ha_calls")
    assert status == 200, body
    assert body["ha_calls"] == 7
    groups = [(g["tool"], g["target"], g["count"], g["errors"]) for g in body["groups"]]
    # The times of a history request make no group of their own.
    assert groups == [
        ("ha.get_history", '["sensor.b"]', 3, 0),
        ("ha.get_state", "sensor.a", 3, 0),
        ("ha.get_state", "x.y", 1, 1),
    ]
    first = body["groups"][1]
    assert first["first_at"] < first["last_at"]
    assert body["next_offset"] is None
    # Pages of one group.
    status, page = await env.get(
        f"/api/agents/{A}/machine/outside/{hour}/ha_calls?limit=1&offset=1"
    )
    assert [g["target"] for g in page["groups"]] == ["sensor.a"]
    assert page["next_offset"] == 2
    _, body = await env.get(f"/api/agents/{A}/machine/turns")
    assert body["turns"] == []
    assert [(h["hour"], h["ha_calls"]) for h in body["outside"]] == [(hour, 7)]
    # A later page of the turn list does not count the hours again.
    _, body = await env.get(
        f"/api/agents/{A}/machine/turns?before=2026-12-01T00:00:00Z~1"
    )
    assert body["outside"] is None


async def test_an_hour_outside_a_turn_shows_its_model_calls(env: Env) -> None:
    for _ in range(3):
        assert await env.model_call(None) == 200
    assert await env.model_call(f"00-{TRACE}-{1:016x}-01") == 200
    (row,) = await env.rows(
        "SELECT strftime('%Y-%m-%dT%H:00:00Z', started_at) AS hour FROM"
        " provider_calls WHERE trace_id IS NULL GROUP BY hour"
    )
    base = f"/api/agents/{A}/machine/outside/{row['hour']}/model_calls"
    status, body = await env.get(f"{base}?limit=2")
    assert status == 200, body
    assert body["model_calls"] == 3
    assert body["cost_usd"] > 0
    records = body["records"]
    assert [r["type"] for r in records] == ["model_call", "model_call"]
    assert all(r["model"] and r["span_id"] is None for r in records)
    assert records[0]["id"] < records[1]["id"]
    assert body["next_after"] == records[1]["id"]
    _, rest = await env.get(f"{base}?after={body['next_after']}")
    assert len(rest["records"]) == 1
    assert rest["next_after"] is None


async def test_another_agents_untraced_records_never_show(env: Env) -> None:
    now = datetime.now(UTC)
    hour = f"{now:%Y-%m-%dT%H}:00:00Z"
    assert await env.model_call(None, agent=B) == 200
    await _untraced(
        env, B, now.isoformat(), [("ha.get_state", {"entity_id": "lock.b"}, "ok")]
    )
    _, body = await env.get(f"/api/agents/{A}/machine/turns")
    assert body["outside"] == []
    _, ha = await env.get(f"/api/agents/{A}/machine/outside/{hour}/ha_calls")
    assert (ha["ha_calls"], ha["groups"]) == (0, [])
    (row,) = await env.rows(
        "SELECT strftime('%Y-%m-%dT%H:00:00Z', started_at) AS hour FROM provider_calls"
    )
    _, models = await env.get(
        f"/api/agents/{A}/machine/outside/{row['hour']}/model_calls"
    )
    assert (models["model_calls"], models["records"]) == (0, [])
    # The agent B sees its own records.
    _, ha = await env.get(f"/api/agents/{B}/machine/outside/{hour}/ha_calls")
    assert [g["target"] for g in ha["groups"]] == ["lock.b"]


@pytest.mark.parametrize(
    "path",
    [
        f"/api/agents/{A}/machine/outside/2026-12-10T07:30:00Z/ha_calls",
        f"/api/agents/{A}/machine/outside/2026-12-10T25:00:00Z/ha_calls",
        f"/api/agents/{A}/machine/outside/2026-12-10T07:00:00Z/ha_calls?limit=0",
        f"/api/agents/{A}/machine/outside/2026-12-10T07:00:00Z/ha_calls?offset=-1",
        f"/api/agents/{A}/machine/outside/2026-12-10T07:00:00Z/model_calls?after=x",
    ],
)
async def test_an_hour_route_refuses_bad_values(env: Env, path: str) -> None:
    status, body = await env.get(path)
    assert status == 400, body
    assert body["error"]["code"] == "invalid_query"


async def test_an_hour_route_needs_a_machine_agent(env: Env) -> None:
    status, _ = await env.get(
        f"/api/agents/{'c' * 32}/machine/outside/2026-12-10T07:00:00Z/ha_calls"
    )
    assert status == 404
