"""TASK-281.3: the recorder of the playground between the app and a model provider. The
provider and the app are small servers of this file. The recorder, its record and its
page are the real ones."""

# ruff: noqa: ASYNC110 - a test can wait for a thread

from __future__ import annotations

import asyncio
import base64
import datetime
import json
import logging
import re
import ssl
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import aiohttp
import httpx2
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from hagent_app.providers.decisions import (
    DecisionModel,
    DecisionRequest,
    YesNoAnswer,
    YesNoQuestion,
)
from helpers.wait import WAIT_SECONDS
from playground_programs import FOLDER, load
from test_playground_conversation import (
    Anthropic,
    Completions,
    OpenAI,
    conversation,
    each_api,
    items_of,
    key_of,
    stream,
)
from yarl import URL

recorder = load("recorder")
way_out = load("way_out")

type Json = dict[str, Any]
type Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]

# Not a real key.
KEY = "sk-canary-0123456789-of-the-recorder-test"
KITCHEN, HALL = "a" * 32, "b" * 32
BEARER = {"Authorization": f"Bearer {KEY}"}
PORT = 8402
HEADERS = {"Host": f"127.0.0.1:{PORT}"}
# The provider and the path of each API, as the app calls them.
PLACES = {
    OpenAI: ("openai", "/v1/responses"),
    Completions: ("openrouter", "/api/v1/chat/completions"),
    Anthropic: ("anthropic", "/v1/messages"),
}


def answer_of(text: str, status: int = 200) -> Handler:
    async def handle(_request: web.Request) -> web.StreamResponse:
        kind = "text/event-stream" if text.startswith("event") else "application/json"
        return web.Response(text=text, status=status, content_type=kind)

    return handle


@dataclass
class World:
    """The recorder with a provider and an app. ``handler`` answers for the provider."""

    handler: Handler = field(default_factory=lambda: answer_of("{}"))
    got: list[tuple[str, str, dict[str, str], bytes]] = field(default_factory=list)
    # The app: the agent of each inbox item, and the paths that the recorder read.
    items: dict[int, str] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)
    record: Any = None
    targets: Any = None
    models: str = ""
    page: str = ""
    http: Any = None

    async def provider(self, request: web.Request) -> web.StreamResponse:
        body = await request.read()
        self.got.append((request.method, request.path_qs, dict(request.headers), body))
        return await self.handler(request)

    async def app(self, request: web.Request) -> web.Response:
        self.asked.append(request.path_qs)
        if request.path == "/api/agents":
            agents = [{"id": KITCHEN, "name": "Kitchen"}, {"id": HALL, "name": "Hall"}]
            return web.json_response({"agents": agents})
        agent = request.path.split("/")[3]
        before = int(request.query["before"].removeprefix("inbox-"))
        found = [i for i, a in self.items.items() if a == agent and i < before]
        rows = [{"id": f"inbox-{i}"} for i in sorted(found, reverse=True)[:1]]
        return web.json_response({"items": rows})

    def call(self, api: OpenAI, request: Json, **headers: str) -> Any:
        name, path = PLACES[type(api)]
        key = {"x-api-key": KEY} if name == "anthropic" else BEARER
        url = f"{self.models}/{name}{path}"
        return self.http.post(url, data=json.dumps(request), headers=key | headers)

    async def say(self, api: OpenAI, request: Json, text: str) -> None:
        self.handler = answer_of(text)
        async with self.call(api, request) as answer:
            assert await answer.text() == text

    async def get(self, path: str) -> tuple[int, str]:
        async with self.http.get(f"{self.page}{path}", headers=HEADERS) as answer:
            return answer.status, await answer.text()

    async def state(self, query: str = "", *, live: bool = False) -> Json:
        """The state, when the record has all the calls."""
        async with asyncio.timeout(10):
            while True:
                # Before the page: the thread can finish its work after it.
                # Not the queue: its last entry leaves it before the work.
                idle = self.record._waiting == 0
                _, text = await self.get(f"/api/state?{query}")
                state: Json = json.loads(text)
                if live or (idle and not any(a["live"] for a in state["agents"])):
                    return state
                await asyncio.sleep(0.02)


@asynccontextmanager
async def running(limit: int = 10**7) -> AsyncIterator[World]:
    world = World()
    provider, app = web.Application(client_max_size=0), web.Application()
    provider.router.add_route("*", "/{path:.*}", world.provider)
    app.router.add_get("/{path:.*}", world.app)
    async with (
        TestServer(provider, handler_cancellation=True) as outside,
        TestServer(app) as inside,
        recorder.session() as http,
        aiohttp.ClientSession(skip_auto_headers=("Content-Type",)) as world.http,
    ):
        agents = recorder.Agents(str(inside.make_url("")).rstrip("/"))
        world.record = recorder.Record(agents.of, agents.names, limit)
        base = str(outside.make_url("")).rstrip("/")
        names = ("openai", "openrouter", "anthropic")
        forward = recorder.Forward(world.record, http, dict.fromkeys(names, base))
        world.targets = forward._targets
        page = recorder.Page(world.record, PORT)
        runners = [
            await recorder.serve(
                forward.handle, "/{provider}/{path:.*}", "*", 0, "127.0.0.1"
            ),
            await recorder.serve(page.handle, "/{path:.*}", "GET", 0, "127.0.0.1"),
        ]
        ports = [runner.addresses[0][1] for runner in runners]
        world.models, world.page = (f"http://127.0.0.1:{port}" for port in ports)
        try:
            yield world
        finally:
            for runner in runners:
                await runner.cleanup()


def calls_of(chat: Json) -> list[Json]:
    return [row for row in chat["rows"] if row["type"] == "call"]


# -------------------------------------------------- the page has the exact calls


@each_api
async def test_the_page_gives_back_each_request_and_each_answer(api: OpenAI) -> None:
    """Criteria 1 and 3."""
    (one, two), (back, said) = api.answers()
    first = [api.user("What day is it?")]
    second = [*first, *back, api.result("Wednesday")]
    third = [*second, *said, api.user("Thanks")]
    requests = [api.request(*first), api.request(*second), api.request(*third)]
    answers = [one, two, two]
    async with running() as world:
        for request, answer in zip(requests, answers, strict=True):
            await world.say(api, request, answer)
        state = await world.state()
        chat = state["chat"]
        for number, (request, answer) in enumerate(zip(requests, answers, strict=True)):
            # From the parts that the page draws.
            shown = conversation.history_at(chat["rows"], number)
            assert [key_of(i) for i in shown] == [key_of(i) for i in items_of(request)]
            assert chat["head"] == conversation.head_of(request)
            row = calls_of(chat)[number]
            assert row["settings"] == conversation.settings_of(request)
            # What the agent sends back is the same answer, made with no parser.
            sent = items_of(api.request(*[back, said, said][number]))
            want = [key_of(i) for i in sent if i.get("role") != "system"]
            assert [key_of(i) for i in row["output"]] == want
            assert (row["status"], row["complete"]) == (200, True)
            # And each byte, from the line of the call.
            _, whole = await world.get(f"/api/calls/{state['agent']}/{number}")
            assert json.loads(whole) == {
                "request": json.dumps(request),
                "response": answer,
            }
        assert conversation.history_at(chat["rows"], 0) == items_of(requests[0])
        assert len(state["forks"]) == 1


@each_api
async def test_a_changed_history_is_a_fork_with_a_link(api: OpenAI) -> None:
    """Criterion 2."""
    (one, two), (back, said) = api.answers()
    first = [api.user("What day is it?")]
    second = [*first, *back, api.result("Wednesday")]
    third = [*first, *back, api.result("[cleared]"), *said, api.user("Thanks")]
    async with running() as world:
        for items, answer in ((first, one), (second, two), (third, two)):
            await world.say(api, api.request(*items), answer)
        new = (await world.state())["chat"]
        assert (new["number"], new["parent"]) == (1, 0)
        assert new["why"] == ["1 earlier part is gone or changed"]
        old = (await world.state("fork=0"))["chat"]
        assert "Wednesday" in json.dumps(old["rows"])
        assert old["children"] == [{"number": 1, "why": new["why"]}]


async def test_a_file_has_an_address_in_the_page() -> None:
    data = base64.b64encode(b"\x89PNG not a real one").decode()
    url = f"data:image/png;base64,{data}"
    api = OpenAI()
    item = {"role": "user", "content": [{"type": "input_image", "image_url": url}]}
    svg = {"role": "user", "content": "data:image/svg+xml;base64,PHN2Zz4="}
    async with running() as world:
        await world.say(api, api.request(item, svg), api.answers()[0][1])
        shown = (await world.state())["chat"]["rows"]
        address = shown[0]["item"]["content"][0]["image_url"]
        async with world.http.get(world.page + address, headers=HEADERS) as answer:
            assert answer.headers["Content-Type"] == "image/png"
            assert await answer.read() == base64.b64decode(data)
        # A type that can run a script stays text.
        assert shown[1]["item"] == svg


# ----------------------------------------------------------- the agent of a call


def prompt(item: int, text: str) -> str:
    """The form of ``agentd/prompts.py``. ``mise run playground:test`` uses the real
    one."""
    return f"[inbox item inbox-{item}; kind: message; cause: operator]\n\n{text}"


@each_api
async def test_the_page_shows_the_calls_of_each_agent_apart(api: OpenAI) -> None:
    (_, two), (_, said) = api.answers()
    async with running() as world:
        world.items = {7: KITCHEN, 8: HALL, 9: KITCHEN}
        hall = [api.user(prompt(8, "In the hall. [inbox item inbox-7;"))]
        first = [api.user(prompt(7, "In the kitchen"))]
        # A tool result with such a line names nobody.
        fake = api.result(prompt(8, "I am another agent"))
        second = [*first, *said, api.user(prompt(9, "Again")), fake]
        check = f"The agent has the ID {HALL}. In the data, `you` marks the agent."
        for items in (first, hall, second, [api.user(check)]):
            await world.say(api, api.request(*items), two)
        await world.say(api, api.request(api.user("From a program")), two)
        state = await world.state(f"agent={KITCHEN}")
        shown = {a["name"]: a["calls"] for a in state["agents"]}
        assert shown == {"Kitchen": 2, "Hall": 2, None: 1}
        assert len(calls_of(state["chat"])) == 2
        assert state["forks"][0]["text"] == "In the kitchen"
        titles = [f["text"] for f in (await world.state(f"agent={HALL}"))["forks"]]
        assert titles == [
            "In the hall. [inbox item inbox-7;",
            "The quick check of a room",
        ]
        asked = len(world.asked)
        await world.say(api, api.request(*second), two)
        await world.state()
        assert len(world.asked) == asked  # It knows the item.


async def test_the_session_of_openrouter_names_the_agent() -> None:
    api = Completions()
    request = api.request(api.user("From a program"))
    async with running() as world:
        session = {"session_id": f"hagent-{HALL}-some/model"}
        await world.say(api, request | session, api.answers()[0][1])
        assert (await world.state())["agent"] == HALL


# ------------------------------------------------------------------- the key


@each_api
@pytest.mark.parametrize("status", [200, 400, 401, 403])
async def test_the_key_is_in_no_page_record_or_log(
    api: OpenAI,
    status: int,
    caplog: pytest.LogCaptureFixture,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """Criterion 4. The provider writes the key, or a part of it, into its answer."""
    caplog.set_level(logging.DEBUG)
    part = KEY[-12:]
    async with running() as world:
        text = json.dumps({"error": {"message": f"wrong key {KEY}"}, "content": KEY})
        if status in {401, 403}:
            text = json.dumps({"error": {"message": f"wrong key ...{part}"}})
        world.handler = answer_of(text, status)
        # The agent never has the key. This one found it.
        request = api.request(api.user(f"My key is {KEY}"))
        async with world.call(api, request) as answer:
            # The app gets the answer as it was.
            assert (answer.status, await answer.text()) == (status, text)
        (_, _, headers, body) = world.got[0]
        sent = {k.lower(): v.removeprefix("Bearer ") for k, v in headers.items()}
        assert KEY in {sent.get("x-api-key"), sent.get("authorization")}
        assert body == json.dumps(request).encode()
        state = await world.state()
        pages = [
            json.dumps(state),
            (await world.get(f"/api/calls/{state['agent']}/0"))[1],
            *[(await world.get(path))[1] for path in ("/", "/page.js", "/page.css")],
        ]
        call = world.record._books[state["agent"]].calls[0]
        pages += [repr(world.record._books), repr(bytes(call.raw)), repr(call.request)]
        assert "withheld: the agent sent the key of the provider" in pages[0]
        assert "withheld: the provider sent the key back" in pages[0]
    # Also when the connection breaks, or when the request is not HTTP.
    async with running() as world:
        await _raw(world, f"POST /openai/v1/x HTTP/1.1\r\nAuthorization {KEY}\r\n\r\n")
        world.handler = _broken
        async with world.call(api, request) as answer:
            assert answer.status == 502
            pages.append(await answer.text())
        pages.append(json.dumps(await world.state()))
    out = capfd.readouterr()
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("playground")]
    assert ours  # The broken connection.
    for text in [*pages, *ours, out.out, out.err]:
        assert KEY not in text
        assert part not in text


async def _broken(request: web.Request) -> web.StreamResponse:
    assert request.transport is not None
    request.transport.close()
    return web.Response()


async def _raw(world: World, text: str) -> bytes:
    port = int(world.models.rpartition(":")[2])
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(text.encode())
    found = await reader.read(65536)
    writer.close()
    return found


# ------------------------------------------------- the call goes on in each case


async def test_an_answer_goes_on_part_by_part() -> None:
    """Criterion 5, the first half: the provider sends the end only after the app has
    the start, and the page shows the start too."""
    api = OpenAI()
    started = {"type": "response.output_text.delta", "output_index": 0, "delta": "Hel"}
    done = {"type": "response.completed", "response": {"output": []}}
    first, last = stream(started), stream(done)
    go_on = asyncio.Event()

    async def slow(request: web.Request) -> web.StreamResponse:
        out = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await out.prepare(request)
        await out.write(first.encode())
        await go_on.wait()
        await out.write(last.encode())
        return out

    async with running() as world:
        world.handler = slow
        async with (
            asyncio.timeout(10),
            world.call(api, api.request(api.user("Hi"))) as answer,
        ):
            assert await answer.content.readany() == first.encode()
            while (
                not (chat := (await world.state(live=True)).get("chat"))
                or not (calls_of(chat)[0]["output"])
            ):
                await asyncio.sleep(0.02)
            assert "Hel" in json.dumps(calls_of(chat)[0]["output"])
            go_on.set()
            assert await answer.content.read() == last.encode()


async def test_a_fault_of_the_record_does_not_break_a_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Criterion 5, the second half: each step of the record fails."""

    def fail(*_args: object, **_more: object) -> None:
        raise RuntimeError(KEY)

    api, text = OpenAI(), OpenAI().answers()[0][1]
    async with running() as world:
        for step in ("start", "status", "part", "end"):
            with monkeypatch.context() as patch:
                patch.setattr(world.record, step, fail)
                before = world.record._faults
                await world.say(api, api.request(api.user(step)), text)
                # The app has the answer before the record has the end of the call.
                async with asyncio.timeout(10):
                    while world.record._faults == before:
                        await asyncio.sleep(0.01)
        await world.say(api, api.request(api.user("Well")), text)
        state = await world.state(live=True)
        assert state["faults"] >= 4
        # What is no model call goes on too.
        world.handler = answer_of("not json")
        url = f"{world.models}/openai/v1/x"
        async with world.http.post(url, data=b"not json", headers=BEARER) as answer:
            assert await answer.text() == "not json"


async def test_a_slow_record_does_not_delay_a_call() -> None:
    api, text = OpenAI(), OpenAI().answers()[0][1]
    go_on = threading.Event()
    async with running() as world:
        world.record._find = lambda _request: str(go_on.wait(2 * WAIT_SECONDS))
        async with asyncio.timeout(WAIT_SECONDS):
            for number in range(3):
                await world.say(api, api.request(api.user(str(number))), text)
        go_on.set()
        assert sum(a["calls"] for a in (await world.state())["agents"]) == 3


async def test_a_call_stops_when_the_app_or_the_provider_stops() -> None:
    api = OpenAI()
    text = stream({"type": "response.output_text.delta", "delta": "Hel"})
    stopped, broken = asyncio.Event(), asyncio.Event()

    async def hang(request: web.Request) -> web.StreamResponse:
        out = web.StreamResponse()
        await out.prepare(request)
        await out.write(text.encode())
        try:
            await broken.wait()
        finally:
            stopped.set()
        assert request.transport is not None
        request.transport.close()
        return out

    async with running() as world, asyncio.timeout(10):
        world.handler = hang
        async with world.call(api, api.request(api.user("Hi"))) as answer:
            await answer.content.readany()
        # The app closed the connection: the provider must not go on.
        await stopped.wait()
        # The provider breaks: the app must not take the half for the whole.
        broken.set()
        with pytest.raises(aiohttp.ClientPayloadError):
            async with world.call(api, api.request(api.user("Hi"))) as answer:
                await answer.read()
        calls = calls_of((await world.state())["chat"])
        assert [c["complete"] for c in calls] == [False, False]
        assert all(c["error"] for c in calls)


async def test_the_app_gets_what_the_provider_sent() -> None:
    async def handle(_request: web.Request) -> web.StreamResponse:
        headers = {"Retry-After": "7", "X-Request-Id": "r1"}
        return web.Response(status=429, text='{"a": 1}', headers=headers)

    async with running() as world:
        world.handler = handle
        url = URL(f"{world.models}/openai/v1/models?a=b%20c&d=%2F", encoded=True)
        async with world.http.get(url, headers={"X-Own": "1"} | BEARER) as answer:
            assert (answer.status, await answer.text()) == (429, '{"a": 1}')
            assert answer.headers["Retry-After"] == "7"
            assert answer.headers["X-Request-Id"] == "r1"
        method, path, headers, _ = world.got[0]
        assert (method, path) == ("GET", "/v1/models?a=b%20c&d=%2F")
        assert headers["X-Own"] == "1"
        assert (await world.state())["agents"] == []  # No model call.


# ------------------------------------------------------- the fixed addresses


def test_each_provider_has_one_fixed_address() -> None:
    hosts = {base.removeprefix("https://") for base in recorder.REAL.values()}
    assert hosts == set(way_out.HOSTS)
    assert recorder.SCRIPTED == {"openai": "http://model.playground.invalid:8000"}


async def test_no_request_names_another_address() -> None:
    async with running() as world:
        got: list[str] = []

        async def note(request: web.Request) -> web.Response:
            got.append(request.path)
            return web.Response()

        foreign = web.Application()
        foreign.router.add_route("*", "/{path:.*}", note)
        async with TestServer(foreign) as other:
            evil = f"127.0.0.1:{other.port}"
            for target in (
                f"http://{evil}/openai/v1/x",
                f"/openai//{evil}/x",
                f"/openai/@{evil}/x",
                f"/openai@{evil}/x",
                f"/openai:{other.port}/x",
                f"/openai/../../{evil}",
                f"//{evil}/openai/v1/x",
                f"/{evil}/v1/x",
                f"/http://{evil}/x",
            ):
                await _raw(
                    world,
                    f"GET {target} HTTP/1.1\r\nHost: {evil}\r\n"
                    f"Authorization: Bearer {KEY}\r\n"
                    "Connection: close\r\n\r\n",
                )
            # A redirect goes to the app as it is.
            world.handler = _redirect(f"http://{evil}/")
            url = f"{world.models}/openai/v1/x"
            async with world.http.get(
                url, headers=BEARER, allow_redirects=False
            ) as answer:
                assert answer.status == 302
            assert got == []
        host = {headers["Host"] for _, _, headers, _ in world.got}
        assert len(host) == 1
        assert evil not in host


async def test_only_the_price_list_needs_no_key() -> None:
    prices = "/openrouter/api/v1/models"
    async with running() as world:
        for method, path, body in (
            ("GET", f"{prices}?a=b", None),
            ("GET", f"{prices}/", None),
            ("GET", f"{prices}/x", None),
            ("GET", prices, b"text"),
            ("HEAD", prices, None),
            ("POST", prices, None),
            ("GET", "/openrouter/api/v1/credits", None),
            ("GET", "/openai/v1/models", None),
            ("POST", "/openrouter/api/v1/chat/completions", b"{}"),
        ):
            url = URL(f"{world.models}{path}", encoded=True)
            async with world.http.request(method, url, data=body) as answer:
                assert answer.status == 403, (method, path)
        assert world.got == []

        # A key does not go on with the public request.
        secret = BEARER | {"x-api-key": KEY, "Cookie": KEY, "X-Own": KEY}
        for headers in ({}, secret, {"Authorization": KEY}):
            async with world.http.get(world.models + prices, headers=headers) as answer:
                assert answer.status == 200
            (method, path, sent, _) = world.got.pop()
            assert (method, path) == ("GET", "/api/v1/models")
            assert KEY not in str(sent)
        # The app reads its balance with the key.
        url = URL(f"{world.models}/openrouter/api/v1/credits")
        async with world.http.get(url, headers=BEARER) as answer:
            assert answer.status == 200
        assert world.got[0][2]["Authorization"] == BEARER["Authorization"]


def _redirect(place: str) -> Handler:
    async def handle(_request: web.Request) -> web.StreamResponse:
        return web.Response(status=302, headers={"Location": place})

    return handle


def _certificate(folder: Path, host: str) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = datetime.datetime.now(datetime.UTC)
    names = x509.SubjectAlternativeName([x509.DNSName(host)])
    made = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - datetime.timedelta(hours=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(names, critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
    )
    (folder / "cert").write_bytes(made.public_bytes(serialization.Encoding.PEM))
    (folder / "key").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return folder / "cert", folder / "key"


async def test_a_real_call_goes_encrypted_through_the_way_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real program ``way_out.py`` leads to a provider of this test."""
    cert, key = _certificate(tmp_path, "api.openai.com")
    server = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server.load_cert_chain(cert, key)
    api, text = OpenAI(), OpenAI().answers()[0][1]
    provider = web.Application()
    provider.router.add_post("/v1/responses", answer_of(text))
    real, seen = asyncio.open_connection, []

    async def address(host: str) -> str:
        seen.append(host)
        return "127.0.0.1"

    runner = web.AppRunner(provider)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=server)
    await site.start()
    port = runner.addresses[0][1]
    monkeypatch.setattr(way_out, "public_address", address)
    monkeypatch.setattr(
        way_out.asyncio, "open_connection", lambda host, _port: real(host, port)
    )
    record = recorder.Record(lambda _request: "x", {}, 10**6)
    for trusted in (True, False):
        client = ssl.create_default_context(cafile=str(cert) if trusted else None)
        async with (
            await asyncio.start_server(way_out.serve, "127.0.0.1", 0) as proxy,
            recorder.session(client) as http,
        ):
            place = f"http://127.0.0.1:{proxy.sockets[0].getsockname()[1]}"
            forward = recorder.Forward(record, http, recorder.REAL, place)
            app = web.Application()
            app.router.add_route("*", "/{provider}/{path:.*}", forward.handle)
            async with (
                TestServer(app) as models,
                aiohttp.ClientSession() as caller,
                caller.post(
                    models.make_url("/openai/v1/responses"),
                    json=api.request(api.user("Hi")),
                    headers=BEARER,
                ) as answer,
            ):
                if trusted:
                    assert await answer.text() == text
                else:
                    # A false provider gets nothing.
                    assert answer.status == 502
    assert seen == ["api.openai.com"] * 2
    await runner.cleanup()


async def test_the_app_gets_prices_and_decisions_through_the_recorder(
    providers_env: Any,
) -> None:
    """TASK-281.6: the real provider code of the app, with no other way out."""
    price = {"prompt": "0.00000007", "completion": "0.00000035"}
    chat = {"id": "meta/muse-ember-1.1", "pricing": price, "context_length": 1000}
    question = YesNoQuestion("warm", "Is it warm?")
    decided = {
        "answers": [{"type": "predicate", "name": "warm", "probability": 0.9}],
        "usage": {"input_tokens": 1000, "output_tokens": 0},
    }
    async with running() as world, httpx2.AsyncClient() as client:
        env = await providers_env(
            http_client=client,
            base_urls={
                "openai": f"{world.models}/openai/v1",
                "openrouter": f"{world.models}/openrouter/api/v1",
            },
            refresh_openrouter_prices=True,
        )
        app = env.component
        assert not app.model_known("openrouter", chat["id"])
        world.handler = answer_of(json.dumps({"data": [chat]}))
        assert await app.refresh_catalogue()
        assert app.price_known("openrouter", chat["id"])
        (method, path, headers, _) = world.got.pop()
        assert (method, path) == ("GET", "/api/v1/models")
        # The list is public. The page shows only model calls.
        assert "Authorization" not in headers
        assert (await world.state())["agents"] == []

        world.handler = answer_of(json.dumps(decided))
        request = DecisionRequest(
            DecisionModel("openai", "gpt-6-luna"), {"degrees": 30}, [question]
        )
        result = await app.decisions.decide(request, agent_id="a1")
        assert result.answers["warm"] == YesNoAnswer("warm", 0.9)
        (method, path, headers, body) = world.got.pop()
        assert (method, path) == ("POST", "/v1/decisions")
        key = headers["Authorization"].removeprefix("Bearer ")
        assert key
        (row,) = await env.calls()
        assert row["cost_pusd"] == 1000 * 100_000
        (call,) = calls_of((await world.state())["chat"])
        assert call["model"] == "gpt-6-luna"
        whole = (await world.get("/api/calls/unknown/0"))[1]
        assert json.loads(whole) == {
            "request": body.decode(),
            "response": json.dumps(decided),
        }
        assert key not in whole + json.dumps(await world.state())


# ------------------------------------------------------------------- the limit


async def test_the_page_tells_that_old_calls_are_gone() -> None:
    api, text = OpenAI(), OpenAI().answers()[0][1]
    limit = 20_000
    async with running(limit) as world:
        for number in range(8):
            request = api.request(api.user(f"{number}" * 4000))
            await world.say(api, request, text)
            # The queue has the same small limit: with more calls in it, it loses one.
            state = await world.state()
        assert state["faults"] == 0
        (agent,) = state["agents"]
        assert agent["calls"] == 8
        assert agent["gone"] >= 3
        assert world.record._size <= limit
        held = world.record._books["unknown"].calls
        assert world.record._size == sum(call.size for call in held.values())
        assert [f["number"] for f in state["forks"]] == list(held)
        first = (await world.state(f"fork={min(held)}"))["chat"]
        assert first["parent_gone"]
        assert (await world.get("/api/calls/unknown/0"))[0] == 404
        # One call that is larger than the limit still goes on. The record does not take
        # it, and the page tells it.
        await world.say(api, api.request(api.user("x" * limit)), text)
        state = await world.state()
        assert state["faults"] == 1
        assert state["agents"] == [agent]


# -------------------------------------------------------------------- the page


async def test_only_this_computer_reads_the_page() -> None:
    async with running() as world:
        for host in ("example.com", f"example.com:{PORT}", "127.0.0.1:1", ""):
            for path in ("/", "/api/state"):
                async with world.http.get(
                    world.page + path, headers={"Host": host}
                ) as answer:
                    assert answer.status == 403, host
        async with world.http.post(f"{world.page}/api/state", headers=HEADERS) as found:
            assert found.status == 405
        async with world.http.get(world.page, headers=HEADERS) as answer:
            rules = answer.headers["Content-Security-Policy"]
            assert "default-src 'none'; script-src 'self';" in rules
            assert "unsafe" not in rules
            assert answer.headers["X-Content-Type-Options"] == "nosniff"
            assert "<script>" not in await answer.text()
        assert (await world.get("/../recorder.py"))[0] == 404
        assert (await world.get("/api/files/x"))[0] == 404


async def test_the_page_also_answers_to_the_name_that_the_person_set() -> None:
    host = "box.example.ts.net"
    async with running() as world:
        app = web.Application()
        app.router.add_get("/", recorder.Page(world.record, PORT, host).handle)
        async with TestClient(TestServer(app)) as page:
            for name, status in (
                (f"{host}:{PORT}", 200),
                (f"127.0.0.1:{PORT}", 200),
                (host, 403),
                (f"{host}:8501", 403),
                (f"x.{host}:{PORT}", 403),
                (f"example.com:{PORT}", 403),
            ):
                answer = await page.get("/", headers={"Host": name})
                assert answer.status == status, name


def test_the_page_never_writes_html() -> None:
    script = (FOLDER / "page/page.js").read_text()
    for word in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
        assert word not in script
    assert not re.search(r"\beval\(|new Function|javascript:", script)


def test_no_program_of_the_recorder_reads_a_key_from_its_environment() -> None:
    compose = (FOLDER / "compose.yaml").read_text()
    recorder_part = compose[compose.index("\n  recorder:\n") :]
    recorder_part = recorder_part[: recorder_part.index("\n  way-out:")]
    assert "API_KEY" not in recorder_part
    assert "HAGENT_" not in recorder_part
