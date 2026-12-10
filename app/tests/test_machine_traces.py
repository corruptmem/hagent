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
import gzip
import json
import sqlite3
import types
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, cast

import aiohttp
import httpx2
import pytest
from aiohttp.test_utils import TestClient, TestServer
from google.protobuf import json_format
from google.rpc.status_pb2 import Status
from hagent_app.harness.kinds import CODE, MACHINE
from hagent_app.http.errors import ApiError
from hagent_app.http.server import HttpServer
from hagent_app.machine import channel as channel_module
from hagent_app.machine import otlp, trace_routes, trace_view, traces
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.chat_api import chat_entries
from hagent_app.machine.client_dir import ENV
from hagent_app.machine.ha_api import HAGateway, HAServices
from hagent_app.machine.inbox import Inbox, Item
from hagent_app.machine.messages import Messages
from hagent_app.machine.trace_api import MachineTraceApi
from hagent_app.machine.traces import Traces, address_of
from hagent_app.pipeline.retention import prune_machine_batch
from hagent_app.settings.model import DEFAULT_TRACE_LIMITS
from helpers.fake_incus import short_dir
from helpers.providers_env import ProvidersEnv
from helpers.tools import harness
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
from opentelemetry.proto.common.v1.common_pb2 import AnyValue, KeyValue
from opentelemetry.proto.trace.v1.trace_pb2 import Span
from opentelemetry.proto.trace.v1.trace_pb2 import Status as SpanStatus
from test_machine_models import StartEnv, Upstream, _agent_row, _chat_reply, _json

A = "a" * 32
B = "b" * 32
PB = "application/x-protobuf"
JSON = "application/json"
TRACE = "1" * 32
MODEL = "openai/gpt-4o-mini"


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


class _Chat:
    """The two methods of ``ChatComponent`` that the routes use."""

    def __init__(self, db: Any) -> None:
        self._db = db
        self.kinds = {A: MACHINE.kind, B: MACHINE.kind, "c" * 32: CODE.kind}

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
    providers = await providers_env(http_client=client)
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
    async with short_dir() as folder:
        server = ChannelServer(
            facts,
            ChannelServices(
                relay=providers.component.relay,
                traces=store,
                inbox=inbox,
                messages=messages,
            ),
        )
        for agent in (A, B):
            await server.open(agent, folder / f"{agent[:1]}.sock", None)
        await api.start_server()
        try:
            yield Env(providers, upstream, folder, store, inbox, api, clock, limits)
        finally:
            await api.close()
            await server.close_all()


# ------------------------------------------------------- AC 1: tree, links


async def test_the_spans_come_back_as_a_tree_under_the_item(env: Env) -> None:
    item = await env.item()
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
    assert run["resource"] == {"service.name": "bot"}
    assert run["scope"]["name"] == "lib"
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


async def test_an_agent_span_never_takes_the_place_of_the_item_span(env: Env) -> None:
    item = await env.item()
    fake = span(int(item.span_id, 16), trace=item.trace_id, name="fake")
    found = await env.send(fake)
    assert found.partial_success.rejected_spans == 1
    (root,) = (await env.trace(item.trace_id))["spans"]
    assert root["reported"] is False


async def test_the_fallback_attribute_links_only_an_own_item(env: Env) -> None:
    mine, other = await env.item(A), await env.item(B)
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
            rows = await h.db.run(
                lambda c: c.execute(
                    "SELECT decision, trace_id, span_id FROM tool_audit ORDER BY id"
                ).fetchall()
            )
            body = await h.db.run(lambda c: trace_view.get_trace(c, agent.id, TRACE))
        finally:
            await server.close_all()
    linked = (TRACE, f"{7:016x}")
    assert [(r["decision"], (r["trace_id"], r["span_id"])) for r in rows] == [
        ("allowed", linked),
        ("denied", linked),
        ("allowed", linked),
        ("allowed", (None, None)),
    ]
    assert body is not None
    assert [r["decision"] for r in body["records"]] == ["allowed", "denied", "allowed"]
    assert body["turn"]["ha_calls"] == 3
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
    assert await env.one("SELECT COUNT(*) FROM machine_model_messages") == 4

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
    assert await env.one("SELECT COUNT(*) FROM machine_model_messages") == 1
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
    env.limits["agent_mib"] = size // 1000 + 1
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
    bomb = gzip.compress(b"\x00" * (channel_module.MAX_BODY_BYTES + 1))
    assert await post(bomb, **packed) == 413
    monkeypatch.setattr(trace_routes, "MAX_COMPRESSED_BYTES", 10)
    assert await post(gzip.compress(export(span(1))), **packed) == 413


async def test_a_flood_of_empty_fields_is_refused(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(otlp, "MAX_FIELDS", 1000)
    monkeypatch.setattr(otlp._Fields.__init__, "__defaults__", (1000,))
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
        "pipeline/retention.py",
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
    assert await env.one("SELECT COUNT(*) FROM machine_model_messages") == 2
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
    assert (await env.send(span(1))).partial_success.rejected_spans == 1
    for table in ("spans", "traces", "span_counts"):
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
    cursor = page["next_cursor"].replace("+", "%2B")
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


async def test_a_large_request_leaves_the_loop_free(env: Env) -> None:
    """The decode runs in a worker thread and the writes in batches."""
    body = export(*(span(n, text="x" * 3000) for n in range(1, 3001)))
    longest, last, done = 0.0, 0.0, False
    loop = asyncio.get_running_loop()

    async def watch() -> None:
        nonlocal longest, last
        last = loop.time()
        while not done:
            await asyncio.sleep(0.005)
            now = loop.time()
            longest, last = max(longest, now - last), now

    task = asyncio.create_task(watch())
    await env.traces.ingest(A, body, "protobuf")
    done = True
    await task
    assert await env.one("SELECT COUNT(*) FROM machine_spans") == 3000
    assert longest < 1


def test_the_default_limits_are_the_limits_of_the_spec() -> None:
    assert DEFAULT_TRACE_LIMITS == {
        "retention_days": 7,
        "spans_per_request": 5000,
        "spans_per_hour": 50_000,
        "spans_per_day": 200_000,
        "agent_mib": 256,
        "install_mib": 2048,
    }
