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
import os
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
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from google.protobuf import json_format
from google.rpc.status_pb2 import Status
from hagent_app import json_text
from hagent_app.agents.retention import prune_machine_batch
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError
from hagent_app.http.server import HttpServer
from hagent_app.machine import bodies, otlp, trace_routes, trace_view, traces
from hagent_app.machine import channel as channel_module
from hagent_app.machine.bodies import Total
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.chat_api import chat_entries
from hagent_app.machine.ha_api import HAGateway, HAServices
from hagent_app.machine.inbox import Inbox, Item
from hagent_app.machine.messages import Messages
from hagent_app.machine.trace_api import MachineTraceApi
from hagent_app.machine.traces import Traces
from hagent_app.tools import audit
from helpers.fake_incus import short_dir
from helpers.providers_env import ProvidersEnv
from helpers.tools import harness
from helpers.wait import WAIT_SECONDS
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import (
    ExportTraceServiceRequest,
    ExportTraceServiceResponse,
)
from opentelemetry.proto.common.v1.common_pb2 import (
    AnyValue,
    KeyValue,
)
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
