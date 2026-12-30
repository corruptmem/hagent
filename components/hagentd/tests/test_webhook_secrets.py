"""TASK-293.17: the operator can give a webhook port a secret. A call without it learns
nothing and never reaches the machine, and the secret shows one time."""

# ruff: noqa: F811 - pytest fixtures of other test files

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient
from hagent_app.agents import Agent
from hagent_app.backup.export import _drop_keys
from hagent_app.machine import hooks as hooks_module
from hagent_app.machine.subscriptions_api import webhooks
from hagent_app.storage import connect, migrate
from helpers.migrations import before
from helpers.wait import wait_until
from test_machine_chat import Env

# These names are fixtures.
from test_machine_ports import (  # noqa: F401
    Upstream,
    _hook,
    _records,
    env,
    main,
    upstream,
)

BODY = b'{"action": "opened"}'
HEADER = {"way": "header", "header": "X-Webhook-Secret"}
HMAC = {"way": "hmac", "header": "X-Hub-Signature-256"}
type Main = TestClient[Any, Any]


async def _decide(
    main: Main, agent: Agent, seen: dict[str, Any], *, on: bool = True, **more: Any
) -> tuple[int, Any]:
    body = {"open": on, **{k: seen[k] for k in ("port", "methods", "path")}, **more}
    response = await main.put(
        f"/api/agents/{agent.id}/machine/ports/hook/opt-in", json=body
    )
    return response.status, await response.json()


async def _port(
    env: Env, upstream: Upstream, main: Main, secret: Any
) -> tuple[Agent, dict[str, Any], str]:
    """An active port with a secret, and the value of the secret."""
    agent = await env.machine_agent()
    seen = await _hook(env, agent, upstream)
    status, found = await _decide(main, agent, seen, secret=secret)
    assert (status, found["state"]) == (200, "active"), found
    value = found["secret"].pop("value")
    assert found["secret"] == secret
    assert len(value) == 64
    return agent, seen, value


async def _post(main: Main, agent: Agent, headers: Any = None, tail: str = "in") -> int:
    response = await main.post(
        f"/hooks/{agent.id}/hook/{tail}", data=BODY, headers=headers
    )
    return response.status


def _sign(value: str, body: bytes = BODY) -> bytes:
    return hmac.digest(value.encode(), body, "sha256")


async def test_a_header_with_the_secret_opens_the_port(
    env: Env, upstream: Upstream, main: Main
) -> None:
    agent, _, value = await _port(env, upstream, main, HEADER)
    name = HEADER["header"]
    for shown in (value, f"Bearer {value}", f"bearer  {value}"):
        headers = {name.lower(): shown, "X-Event": "push"}
        assert await _post(main, agent, headers) == 200
    # The machine gets the call, but not the secret.
    assert len(upstream.requests) == 3
    for _, _, body, sent in upstream.requests:
        assert body == BODY
        assert sent["X-Event"] == "push"
        assert name.lower() not in {k.lower() for k in sent}
        assert value not in str(sent)


async def test_the_authorization_header_can_hold_the_secret(
    env: Env, upstream: Upstream, main: Main
) -> None:
    secret = {"way": "header", "header": "Authorization"}
    agent, _, value = await _port(env, upstream, main, secret)
    assert await _post(main, agent, {"Authorization": f"Bearer {value}"}) == 200
    assert await _post(main, agent, {"Authorization": "Bearer x"}) == 404
    ((_, _, _, sent),) = upstream.requests
    assert "Authorization" not in sent


async def test_a_signature_of_the_body_opens_the_port(
    env: Env, upstream: Upstream, main: Main
) -> None:
    agent, _, value = await _port(env, upstream, main, HMAC)
    found = _sign(value)
    forms = (
        found.hex(),
        found.hex().upper(),
        f"sha256={found.hex()}",
        base64.b64encode(found).decode(),
    )
    for form in forms:
        assert await _post(main, agent, {HMAC["header"]: form}) == 200
    assert [r[2] for r in upstream.requests] == [BODY] * len(forms)
    # The signature is not the secret: it goes on.
    assert upstream.requests[0][3][HMAC["header"]] == found.hex()
    for wrong in (_sign(value, b"{}").hex(), _sign("x").hex(), value, "sha256=", "é"):
        assert await _post(main, agent, {HMAC["header"]: wrong}) == 404
    assert len(upstream.requests) == len(forms)


@pytest.mark.parametrize("secret", [HEADER, HMAC])
async def test_a_call_without_the_secret_learns_nothing(
    env: Env,
    upstream: Upstream,
    main: Main,
    monkeypatch: pytest.MonkeyPatch,
    secret: dict[str, str],
) -> None:
    """The answer is the one of an unknown port, also after the limit of the port, for
    another method and for another path. The good calls keep their count."""
    monkeypatch.setattr(hooks_module, "MAX_CALLS", 3)
    agent, _, value = await _port(env, upstream, main, secret)
    good = _sign(value).hex() if secret is HMAC else value
    unknown = await main.post(f"/hooks/{agent.id}/other/in", data=BODY)
    wanted = (unknown.status, await unknown.text())
    assert wanted[0] == 404
    name = secret["header"]
    calls: list[tuple[str, str, Any]] = [
        ("POST", "in", None),
        ("POST", "in", {name: "0" * 64}),
        ("POST", "in", {name: ""}),
        ("POST", "in", [(name, good), (name, good)]),
        ("GET", "in", None),
        ("POST", "elsewhere", None),
        ("POST", "in", {"Sec-Fetch-Mode": "navigate"}),
    ]
    for method, tail, headers in calls:
        response = await main.request(
            method, f"/hooks/{agent.id}/hook/{tail}", data=BODY, headers=headers
        )
        assert (response.status, await response.text()) == wanted
        assert "Allow" not in response.headers
    assert upstream.requests == []
    # The records have their own limit.
    rows = await _records(env, 3)
    assert {(r["status"], r["code"], r["port"]) for r in rows} == {
        (404, "bad_secret", "hook")
    }
    for _ in range(3):
        assert await _post(main, agent, {name: good}) == 200
    assert await _post(main, agent, {name: good}) == 429
    assert len(await _records(env, 6)) == 6
    now = datetime.now(UTC)
    (hook,) = await env.h.db.run(lambda c: webhooks(c, agent.id, now))
    assert hook["count_24h"] == 3


async def test_a_long_body_with_no_right_signature_stays_out(
    env: Env, upstream: Upstream, main: Main, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, _, value = await _port(env, upstream, main, HMAC)
    monkeypatch.setattr(hooks_module, "MAX_BODY", len(BODY) - 1)
    assert await _post(main, agent, {HMAC["header"]: _sign(value).hex()}) == 404
    monkeypatch.undo()
    # The places for the check are full: the forwards keep their own.
    checks = env.machine.hooks.checks
    checks.limit = 0
    assert await _post(main, agent, {HMAC["header"]: _sign(value).hex()}) == 404
    codes = [r["code"] for r in await _records(env, 2)]
    assert codes == ["too_large", "busy"]
    assert upstream.requests == []


# The app closes the connection after such a body, so each call has its own.
PACKED = {"Content-Encoding": "gzip", "Connection": "close"}


async def test_a_body_that_does_not_unpack(
    env: Env, upstream: Upstream, main: Main
) -> None:
    """A call with no right signature gets the answer of an unknown port. A call that
    may use the port gets a 400."""
    agent, seen, _ = await _port(env, upstream, main, HMAC)

    async def send(name: str, headers: dict[str, str]) -> tuple[int, str]:
        url = f"/hooks/{agent.id}/{name}/in"
        response = await main.post(url, data=b"no gzip", headers=PACKED | headers)
        return response.status, await response.text()

    signed = {HMAC["header"]: "0" * 64}
    unknown = await send("other", signed)
    assert unknown[0] == 404
    assert await send("hook", signed) == unknown
    status, found = await _decide(main, agent, seen, secret=HEADER)
    assert status == 200
    good = {HEADER["header"]: found["secret"]["value"]}
    assert (await send("hook", good))[0] == 400
    rows = await _records(env, 2)
    assert {(r["status"], r["code"]) for r in rows} == {
        (404, "bad_body"),
        (400, "bad_body"),
    }
    assert upstream.requests == []


@pytest.mark.parametrize("secret", [HEADER, HMAC, None])
@pytest.mark.parametrize("change", ["off", "new secret", "other path", "agent off"])
async def test_a_decision_during_the_body_counts(
    env: Env, upstream: Upstream, main: Main, secret: Any, change: str
) -> None:
    """The body can take 60 s. The port must be open, with the same secret, after it."""
    agent = await env.machine_agent()
    seen = await _hook(env, agent, upstream)
    _, found = await _decide(main, agent, seen, secret=secret)
    headers = {}
    if secret is not None:
        value = found["secret"]["value"]
        shown = _sign(value).hex() if secret is HMAC else value
        headers = {secret["header"]: shown}
    started, go = asyncio.Event(), asyncio.Event()

    async def body() -> AsyncIterator[bytes]:
        yield BODY[:5]
        started.set()
        await go.wait()
        yield BODY[5:]

    call = asyncio.create_task(
        main.post(f"/hooks/{agent.id}/hook/in", data=body(), headers=headers)
    )
    await started.wait()
    # The app waits for the rest of the body.
    await _until_open(env, agent.id)
    wanted = (404, "port_closed")
    if change == "off":
        assert (await _decide(main, agent, seen, on=False))[0] == 200
    elif change == "new secret":
        assert (await _decide(main, agent, seen, secret=HEADER))[0] == 200
        wanted = (404, "bad_secret")
    elif change == "other path":
        await _hook(env, agent, upstream, path="/")
    else:
        await env.h.agents.set_enabled(agent.id, enabled=False)
        wanted = (503, "agent_off")
    go.set()
    response = await call
    assert response.status == wanted[0]
    assert upstream.requests == []
    (row,) = await _records(env, 1)
    assert (row["status"], row["code"]) == wanted


async def _until_open(env: Env, agent_id: str) -> None:
    gates = (env.machine.hooks.gate, env.machine.hooks.checks)
    await wait_until(lambda: any((agent_id, "hook") in g._open for g in gates))


async def test_a_port_has_no_secret_by_default(
    env: Env, upstream: Upstream, main: Main
) -> None:
    agent = await env.machine_agent()
    seen = await _hook(env, agent, upstream)
    status, found = await _decide(main, agent, seen)
    assert (status, found["secret"]) == (200, None)
    headers = {HEADER["header"]: "from the service"}
    assert await _post(main, agent, headers) == 200
    # A header of the service goes on, as before.
    assert upstream.requests[0][3][HEADER["header"]] == "from the service"


async def test_the_secret_stays_until_the_operator_changes_it(
    env: Env, upstream: Upstream, main: Main
) -> None:
    agent, seen, value = await _port(env, upstream, main, HEADER)
    name = HEADER["header"]
    # Off and on again, and a changed declaration: an old client sends no key.
    for on in (False, True):
        _, found = await _decide(main, agent, seen, on=on)
        assert found["secret"] == HEADER
    seen = await _hook(env, agent, upstream, path="/")
    assert await _post(main, agent, {name: value}) == 404
    _, found = await _decide(main, agent, seen)
    assert found["secret"] == HEADER
    assert await _post(main, agent) == 404
    assert await _post(main, agent, {name: value}) == 200
    # A new one ends the old one.
    _, found = await _decide(main, agent, seen, secret=HEADER)
    new = found["secret"]["value"]
    assert new != value
    assert await _post(main, agent, {name: value}) == 404
    assert await _post(main, agent, {name: new}) == 200
    _, found = await _decide(main, agent, seen, secret=None)
    assert found["secret"] is None
    assert await _post(main, agent) == 200


@pytest.mark.parametrize("secret", [HEADER, HMAC])
async def test_the_secret_shows_one_time(
    env: Env,
    upstream: Upstream,
    main: Main,
    caplog: pytest.LogCaptureFixture,
    secret: dict[str, str],
) -> None:
    caplog.set_level(logging.DEBUG)
    agent, seen, value = await _port(env, upstream, main, secret)
    good = _sign(value).hex() if secret is HMAC else value
    await _post(main, agent, {secret["header"]: good})
    await _post(main, agent, {secret["header"]: "wrong"})
    _, again = await _decide(main, agent, seen)
    answers = [json.dumps(again)]
    for path in ("state", "calls"):
        response = await main.get(f"/api/agents/{agent.id}/machine/{path}")
        answers.append(await response.text())
    assert json.loads(answers[1])["ports"][0]["secret"] == secret
    now = datetime.now(UTC)
    answers.append(str(await env.h.db.run(lambda c: webhooks(c, agent.id, now))))
    # The channel of the agent does not even show that there is one.
    _, ports = await env.call(agent.id, "GET", "/ports")
    assert "secret" not in ports["ports"][0]
    answers += [json.dumps(ports), caplog.text, str(upstream.requests)]
    (row,) = await env.db("SELECT * FROM machine_port_optins")
    opt_in = (await env.machine.ui.hook_secrets(agent.id)) if env.machine.ui else {}
    answers += [str(opt_in), str([dict(r) for r in await _records(env, 2)])]
    hashed = hashlib.sha256(value.encode()).hexdigest()
    for text in answers:
        assert value not in text
        assert hashed not in text
    assert row["secret_key"] == (value if secret is HMAC else hashed)


@pytest.mark.parametrize(
    "secret",
    [
        {},
        "x",
        True,
        {"way": "header"},
        {"way": "query", "header": "X-A"},
        {"way": ["header"], "header": "X-A"},
        {**HEADER, "value": "mine"},
        *(
            {"way": "hmac", "header": h}
            for h in (
                "",
                "X A",
                "X_A",
                "é",
                "x" * 65,
                None,
                "Host",
                "Cookie",
                "Content-Length",
                "Content-Type",
                "Connection",
                "X-Forwarded-For",
                "Hagent-Sender",
            )
        ),
    ],
)
async def test_a_wrong_way_or_header_changes_nothing(
    env: Env, upstream: Upstream, main: Main, secret: Any
) -> None:
    agent = await env.machine_agent()
    seen = await _hook(env, agent, upstream)
    status, body = await _decide(main, agent, seen, secret=secret)
    assert (status, body["error"]["code"]) == (400, "bad_request")
    assert await env.db("SELECT * FROM machine_port_optins") == []


# ----------------------------------------------------------- the migration

MIGRATION = "webhook_secrets"
STORAGE = Path(__file__).resolve().parents[1] / "src/hagent_app/storage"


def test_the_export_leaves_out_each_port_with_a_secret(tmp_path: Path) -> None:
    """The port waits for the operator after a restore. It does not open without its
    secret."""
    path = tmp_path / "x.db"
    conn = connect(path)
    migrate(conn)
    insert = (
        "INSERT INTO machine_port_optins"
        " VALUES ('a', ?, 80, '[]', '/', 1, 'now', ?, ?, ?)"
    )
    with conn:
        conn.executemany(
            insert,
            [
                ("open", None, None, None),
                ("signed", "hmac", "X-A", "k" * 64),
                ("shown", "header", "X-A", "h" * 64),
            ],
        )
    conn.close()
    _drop_keys(path)
    with contextlib.closing(sqlite3.connect(path)) as copy:
        names = copy.execute("SELECT name FROM machine_port_optins").fetchall()
    assert names == [("open",)]
    assert b"k" * 64 not in path.read_bytes()


def _rows(conn: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in conn.execute("SELECT * FROM machine_port_optins")]


def test_the_migration_keeps_each_decision_and_the_way_back_closes_a_port(
    tmp_path: Path,
) -> None:
    (file,) = (STORAGE / "migrations").glob(f"*_{MIGRATION}.sql")
    version = int(file.name.partition("_")[0])
    conn = connect(tmp_path / "db.sqlite")
    migrate(conn, before(tmp_path, version))
    insert = "INSERT INTO machine_port_optins VALUES (?, ?, 80, '[]', '/', 1, 'now')"
    with conn:
        conn.executemany(insert, [("a", "open"), ("a", "guarded")])
    old = _rows(conn)
    migrate(conn)
    assert _rows(conn) == [(*r, None, None, None) for r in old]
    with conn:
        conn.execute(
            "UPDATE machine_port_optins SET secret_way = 'hmac', secret_header = 'X-A',"
            " secret_key = 'k' WHERE name = 'guarded'"
        )
    conn.executescript((STORAGE / "revert" / file.name).read_text())
    assert _rows(conn) == [r for r in old if r[1] == "open"]
    # A later upgrade adds the columns again.
    migrate(conn)
    assert _rows(conn) == [(*r, None, None, None) for r in old if r[1] == "open"]
    conn.close()
