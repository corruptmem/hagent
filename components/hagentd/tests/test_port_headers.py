"""The header rule of each forward to a port of a machine (TASK-292.14).

One function of ``port_proxy`` builds the headers of the webhook, A2A, ``/apis``
and page forwards. The tests send the same hostile answer through each of them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import aiohttp
import pytest
from aiohttp.test_utils import TestClient
from hagent_app.agents import Agent
from test_machine_a2a import _peers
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
