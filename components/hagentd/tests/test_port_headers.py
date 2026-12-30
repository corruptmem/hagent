"""The header rule of each forward to a port of a machine (TASK-292.14).

One function of ``port_proxy`` builds the headers of the webhook, A2A, ``/apis``
and page forwards. The tests send the same hostile answer through each of them.
"""

from __future__ import annotations

import ast
import asyncio
import gzip
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import TestClient
from hagent_app.agents import Agent
from hagent_app.machine import port_proxy
from multidict import CIMultiDict
from test_machine_a2a import _peers, _send
from test_machine_apis import Machine, _answer
from test_machine_apis import machine as machine  # noqa: PLC0414 - the fixture
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture
from test_machine_ports import _opt_in
from test_machine_ports import main as main  # noqa: PLC0414 - the fixture

KINDS = ("webhook", "a2a", "apis", "page")
# Each header acts on more than the answer: on the host name, on other pages, on
# a proxy in front of the app, or on the next request of the client.
NEVER = {
    "Strict-Transport-Security": "max-age=31536000",
    "Set-Cookie": "a=b",
    "Clear-Site-Data": '"*"',
    "Service-Worker-Allowed": "/",
    "Alt-Svc": 'h3=":443"',
    "Refresh": "0; url=/x",
    "Accept-CH": "Sec-CH-UA",
    "Speculation-Rules": '"/rules.json"',
    "SourceMap": "/x.map",
    "X-DNS-Prefetch-Control": "on",
    "X-Accel-Redirect": "/internal/x",
    "X-Sendfile": "/etc/passwd",
    "X-Hagent-Role": "operator",
    "Hagent-Sender": "forged",
}


@asynccontextmanager
async def _through(
    env: Env,
    main: TestClient[Any, Any],
    machine: Machine,
    kind: str,
    headers: dict[str, str] | None = None,
) -> AsyncIterator[aiohttp.ClientResponse]:
    """One request through the forward of ``kind``."""
    receiver = await env.machine_agent(name="Receiver")
    port = {"port": machine.port}
    if kind == "webhook":
        body = {**port, "mode": "webhook", "methods": ["POST"], "path": "/v1"}
        _, seen = await env.call(receiver.id, "PUT", "/ports/hook", body)
        assert (await _opt_in(main, receiver, seen))[0] == 200
        async with main.post(
            f"/hooks/{receiver.id}/hook/v1/x",
            data=b"x",
            headers=headers,
            allow_redirects=False,
            auto_decompress=False,
        ) as response:
            yield response
        return
    if kind == "page":
        await env.call(receiver.id, "PUT", "/ports/p", {**port, "mode": "ui"})
        assert env.machine.origins is not None
        base = f"http://127.0.0.1:{env.machine.origins.ports()[receiver.id]}/p"
        connector: aiohttp.BaseConnector = aiohttp.TCPConnector()
        path = "/v1/x"
    else:
        sender = await _sender(env, receiver)
        mode = {"mode": "a2a"} if kind == "a2a" else {"mode": "api", "peers": True}
        status, found = await env.call(
            receiver.id, "PUT", "/ports/data", {**port, **mode}
        )
        assert status == 201, found
        connector = aiohttp.UnixConnector(path=str(env.sock(sender.id)))
        base = f"http://127.0.0.1:3180/{kind}/{receiver.id}"
        path = "/tasks/t1" if kind == "a2a" else "/data/v1/x"
    async with (
        aiohttp.ClientSession(connector=connector, auto_decompress=False) as session,
        session.get(base + path, headers=headers, allow_redirects=False) as response,
    ):
        yield response


async def _sender(env: Env, receiver: Agent) -> Agent:
    sender = await env.machine_agent(name="Sender", peers={"send_to": [receiver.id]})
    await _peers(env, receiver, accept_from=[sender.id])
    return sender


@pytest.mark.parametrize("kind", KINDS)
async def test_no_answer_of_a_machine_acts_on_the_host(
    env: Env, main: TestClient[Any, Any], machine: Machine, kind: str
) -> None:
    lines = [f"{name}: {value}" for name, value in NEVER.items()]
    machine.answer = _answer(b"ok", 'ETag: "v1"', "Content-Type: text/x", *lines)
    async with _through(env, main, machine, kind) as response:
        assert response.status == 200
        assert response.headers["ETag"] == '"v1"'
        assert response.headers["Content-Type"] == "text/x"
        assert [n for n in NEVER if n in response.headers] == []


@pytest.mark.parametrize("kind", KINDS)
async def test_each_forward_asks_for_a_plain_answer(
    env: Env, main: TestClient[Any, Any], machine: Machine, kind: str
) -> None:
    """Also when the caller can unpack one: a limit then counts what it shows."""
    asked = {"Accept-Encoding": "gzip, br"}
    async with _through(env, main, machine, kind, asked) as response:
        assert response.status == 200
    found = [
        line
        for line in machine.heads[-1].split("\r\n")
        if line.lower().startswith("accept-encoding")
    ]
    assert found == ["Accept-Encoding: identity"]


async def test_the_app_itself_asks_an_a2a_port_for_a_plain_answer(
    env: Env, main: TestClient[Any, Any], machine: Machine
) -> None:
    """The read of the card, and the question if the port is there."""
    receiver = await env.machine_agent(name="Receiver")
    sender = await _sender(env, receiver)
    await env.call(
        receiver.id, "PUT", "/ports/data", {"port": machine.port, "mode": "a2a"}
    )
    machine.answer = _answer(b"{}")
    base = f"/a2a/{receiver.id}"
    await env.call(sender.id, "GET", f"{base}/.well-known/agent-card.json")
    await env.call(sender.id, "POST", f"{base}/message:send", _send())
    assert len(machine.heads) == 3
    for index in range(3):
        assert machine.headers(index)["accept-encoding"] == "identity"


@pytest.mark.parametrize(
    "value",
    [
        "https://example.com/x",
        "//example.com/x",
        "/tasks/t2",
        "/ha/api/services/lock/unlock",
        "t2",
    ],
)
async def test_an_a2a_answer_has_no_redirect_address(
    env: Env, main: TestClient[Any, Any], machine: Machine, value: str
) -> None:
    """No A2A operation has a redirect. The caller can follow one with the same
    body, in its own channel or outside it."""
    machine.answer = _answer(b"", f"Location: {value}", status=307)
    async with _through(env, main, machine, "a2a") as response:
        assert response.status == 307
        assert "Location" not in response.headers


async def test_a_page_can_still_redirect(
    env: Env, main: TestClient[Any, Any], machine: Machine
) -> None:
    machine.answer = _answer(b"", "Location: /p/login", status=302)
    async with _through(env, main, machine, "page") as response:
        assert (response.status, response.headers["Location"]) == (302, "/p/login")


# What a program and a page really use. An empty value: the app sets its own.
KEPT = {
    "Content-Disposition": "attachment",
    "Content-Range": "bytes 0-1/2",
    "Accept-Ranges": "bytes",
    "Vary": "Accept",
    "Last-Modified": "Wed, 30 Dec 2026 00:00:00 GMT",
    "Retry-After": "3",
    "WWW-Authenticate": "Basic",
    "X-Total-Count": "7",
    "X-Accel-Buffering": "no",
    "HX-Trigger": "saved",
    "A2A-Version": "1.0",
    "A2A-Extensions": "https://example.com/ext",
    "X-A2A-Extensions": "https://example.com/ext",
    "RateLimit-Remaining": "4",
}


@pytest.mark.parametrize("kind", ["a2a", "apis", "page"])
async def test_the_answer_headers_of_a_program_stay(
    env: Env, main: TestClient[Any, Any], machine: Machine, kind: str
) -> None:
    lines = [f"{name}: {value}" for name, value in KEPT.items()]
    machine.answer = _answer(b"ok", *lines)
    async with _through(env, main, machine, kind) as response:
        assert {n: response.headers.get(n) for n in KEPT} == KEPT


async def test_an_api_answer_keeps_the_link_to_the_next_page(
    env: Env, main: TestClient[Any, Any], machine: Machine
) -> None:
    machine.answer = _answer(b"ok", 'Link: </v1/x?page=2>; rel="next"')
    async with _through(env, main, machine, "apis") as response:
        assert response.headers["Link"] == '</v1/x?page=2>; rel="next"'


@pytest.mark.parametrize("kind", KINDS)
async def test_the_request_headers_of_a_partner_stay(
    env: Env, main: TestClient[Any, Any], machine: Machine, kind: str
) -> None:
    """A service names its own headers, so the app cannot list them."""
    sent = {
        "Authorization": "Bearer own",
        "X-GitHub-Event": "push",
        "X-Hub-Signature-256": "sha256=00",
        "Stripe-Signature": "t=1,v1=00",
        "A2A-Version": "1.0",
        "User-Agent": "partner/1",
    }
    async with _through(env, main, machine, kind, sent) as response:
        assert response.status == 200
    got = machine.headers()
    assert {n: got.get(n.lower()) for n in sent} == sent


def test_a_header_with_an_unknown_name_does_not_pass() -> None:
    """The rule is an allow list: a header that a later browser knows is not
    in it."""
    answer = CIMultiDict({"Content-Type": "a/b", "Next-Browser-Feature": "on"})
    for rule in (
        port_proxy.WEBHOOK,
        port_proxy.A2A,
        port_proxy.API,
        port_proxy.PAGE,
    ):
        found = port_proxy.answer_headers(rule, answer)
        assert dict(found) == {"Content-Type": "a/b"}


def test_only_the_forward_builds_headers() -> None:
    """No caller makes its own header rule."""
    folder = Path(port_proxy.__file__).parent
    names = {"request_headers", "answer_headers"}
    users = {
        path.name
        for path in folder.glob("*.py")
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Attribute | ast.Name)
        and (node.attr if isinstance(node, ast.Attribute) else node.id) in names
    }
    assert users == {"port_proxy.py"}


# Only a proxy may say who the client is, how it came and who signed in. The app
# trusts no proxy for that, so a caller could name anybody.
FROM_PROXY = (
    "Forwarded",
    "X-Forwarded-For",
    "X-Forwarded-Host",
    "X-Forwarded-Port",
    "X-Forwarded-Prefix",
    "X-Forwarded-Proto",
    "X-Forwarded-User",
    "X-Forwarded",
    "X-Original-Forwarded-For",
    "X-Real-IP",
    "X-Client-IP",
    "True-Client-IP",
    "CF-Connecting-IP",
    "X-Original-URL",
    "X-Rewrite-URL",
    "X-Remote-User",
    "Remote-User",
    "Tailscale-User-Login",
    "X-Auth-Request-Email",
    "X-Client-Cert",
    "X-Scheme",
    "Via",
)
FROM_PARTNER = {
    "Example-Review-Header": "1",
    "CF-Webhook-Auth": "own",
    "X-Client-Version": "3",
    "X-Request-Id": "r1",
    "X-Amz-Sns-Message-Type": "Notification",
    "X-Goog-Resource-State": "exists",
    "X-Shipment-Zip": "0",
    "X-Original-Filename": "a.pdf",
    "Traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
}


@pytest.mark.parametrize("kind", KINDS)
async def test_no_request_brings_a_header_of_a_proxy(
    env: Env, main: TestClient[Any, Any], machine: Machine, kind: str
) -> None:
    sent = {**dict.fromkeys(FROM_PROXY, "1.2.3.4"), **FROM_PARTNER}
    async with _through(env, main, machine, kind, sent) as response:
        assert response.status == 200
    got = machine.headers()
    assert [n for n in FROM_PROXY if n.lower() in got] == []
    assert {n: got.get(n.lower()) for n in FROM_PARTNER} == FROM_PARTNER


@pytest.mark.parametrize(
    ("encodings", "left"),
    [
        (["snappy"], ["snappy"]),
        (["gzip, snappy"], ["gzip, snappy"]),
        # The last one is the outer one, and only that one is gone.
        (["snappy", "gzip"], ["snappy"]),
    ],
)
async def test_a_body_that_stays_packed_keeps_its_encoding(
    env: Env,
    main: TestClient[Any, Any],
    machine: Machine,
    encodings: list[str],
    left: list[str],
) -> None:
    receiver = await env.machine_agent(name="Receiver")
    body = {"port": machine.port, "mode": "webhook", "methods": ["POST"], "path": "/"}
    _, seen = await env.call(receiver.id, "PUT", "/ports/hook", body)
    assert (await _opt_in(main, receiver, seen))[0] == 200
    inner = b"\x05\x10packed"
    response = await main.post(
        f"/hooks/{receiver.id}/hook/x",
        data=gzip.compress(inner) if encodings[-1] == "gzip" else inner,
        headers=CIMultiDict([("Content-Encoding", e) for e in encodings]),
    )
    assert (response.status, machine.bodies) == (200, [inner])
    lines = [line.partition(": ") for line in machine.heads[-1].split("\r\n")]
    assert [v for n, _, v in lines if n.lower() == "content-encoding"] == left


async def test_the_app_names_no_encoding_for_its_own_body(
    env: Env, main: TestClient[Any, Any], machine: Machine
) -> None:
    """The app writes the A2A message again, so no encoding of the sender is true."""
    receiver = await env.machine_agent(name="Receiver")
    sender = await _sender(env, receiver)
    port = {"port": machine.port, "mode": "a2a"}
    await env.call(receiver.id, "PUT", "/ports/data", port)
    machine.answer = _answer(b"{}")
    status, _ = await env.call(
        sender.id,
        "POST",
        f"/a2a/{receiver.id}/message:send",
        _send(),
        headers={"Content-Encoding": "snappy"},
    )
    assert status == 200
    assert b'"hello"' in machine.bodies[-1]
    assert "content-encoding" not in machine.headers()


async def test_an_unpacked_request_body_loses_its_encoding(
    env: Env, main: TestClient[Any, Any], machine: Machine
) -> None:
    """The app unpacks the body on each forward."""
    receiver = await env.machine_agent(name="Receiver")
    body = {"port": machine.port, "mode": "webhook", "methods": ["POST"], "path": "/"}
    _, seen = await env.call(receiver.id, "PUT", "/ports/hook", body)
    assert (await _opt_in(main, receiver, seen))[0] == 200
    response = await main.post(
        f"/hooks/{receiver.id}/hook/x",
        data=gzip.compress(b"hello"),
        headers={"Content-Encoding": "gzip"},
    )
    await asyncio.sleep(0)
    assert (response.status, machine.bodies) == (200, [b"hello"])
    assert "content-encoding" not in machine.headers()
