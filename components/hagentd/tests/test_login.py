"""The login with HA and the sessions (TASK-267.1).

The app runs behind an imagined TLS proxy: the tests send plain HTTP with the
``Host`` of an ``https`` origin of the UI.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from hagent_app.app import App, default_components
from hagent_app.config import Config, ConfigError
from hagent_app.http import HttpServer
from hagent_app.link.component import LinkComponent
from hagent_app.login import LoginComponent, Person
from hagent_app.login.component import (
    ATTEMPT_COOKIE,
    ATTEMPT_SECONDS,
    CALLBACK_PATH,
    LOGIN_PATH,
    SESSION_COOKIE,
    safe_next,
)
from hagent_app.login.config import login_options
from hagent_app.login.sessions import (
    DAY,
    IDLE_SECONDS,
    MAX_SECONDS,
    Sessions,
    key_of,
)
from hagent_app.machine.hooks import ROUTES as HOOK_ROUTES
from hagent_app.storage import Database
from helpers.fake_ha import FakeHA
from helpers.wait import WAIT_SECONDS, wait_until

HOST = "hagent.example.lan"
UI = f"https://{HOST}"
HA_URL = "https://ha.example"
PERSON_ID = "a" * 32
OTHER_ID = "b" * 32
CHANGE = {"X-Hagent-UI": "1"}
PAGE = {"Sec-Fetch-Mode": "navigate", "Accept": "text/html"}


def _options(**login: Any) -> dict[str, Any]:
    return {
        "ingress": {"allowed_addresses": ["127.0.0.1"], "ui_origins": [UI]},
        "login": login,
    }


@dataclass
class Browser:
    """One browser: it keeps the cookies as a browser does over HTTPS."""

    base: str
    http: aiohttp.ClientSession
    cookies: dict[str, str] = field(default_factory=dict)

    def headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        found = {"Host": HOST, **(extra or {})}
        if self.cookies:
            found["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        return found

    async def send(
        self,
        method: str,
        path: str,
        headers: dict[str, str] | None = None,
        **more: Any,
    ) -> aiohttp.ClientResponse:
        response = await self.http.request(
            method,
            self.base + path,
            headers=self.headers(headers),
            allow_redirects=False,
            **more,
        )
        await response.read()
        for line in response.headers.getall("Set-Cookie", []):
            for name, morsel in SimpleCookie(line).items():
                assert morsel["secure"], line
                assert morsel["httponly"], line
                assert morsel["samesite"] == "Lax", line
                assert morsel["path"] == "/", line
                assert not morsel["domain"], line
                if morsel["max-age"] == "0":
                    self.cookies.pop(name, None)
                else:
                    # A browser keeps the field as it is, also its quotes.
                    field = line.partition(";")[0].partition("=")[2]
                    self.cookies[name] = field
        return response

    async def begin(self, next_path: str = "/agents/x") -> dict[str, str]:
        """Start the login. Return the query of the HA page."""
        response = await self.send(
            "POST", LOGIN_PATH, {"Origin": UI}, data={"next": next_path}
        )
        assert response.status == 303, await response.text()
        target = response.headers["Location"]
        assert target.startswith(f"{HA_URL}/auth/authorize?")
        return {k: v[0] for k, v in parse_qs(urlsplit(target).query).items()}

    async def back(self, code: str, state: str) -> aiohttp.ClientResponse:
        return await self.send(
            "GET", f"{CALLBACK_PATH}?code={code}&state={state}", PAGE
        )

    async def sign_in(
        self, ha: FakeHA, next_path: str = "/agents/x"
    ) -> aiohttp.ClientResponse:
        query = await self.begin(next_path)
        code = ha.new_code(query["client_id"], query["code_challenge"])
        return await self.back(code, query["state"])


@dataclass
class Env:
    ha: FakeHA
    app: App
    login: LoginComponent
    http: HttpServer
    session: aiohttp.ClientSession
    data_dir: Path

    def browser(self) -> Browser:
        return Browser(f"http://127.0.0.1:{self.http.port}", self.session)

    async def signed_in(self) -> Browser:
        browser = self.browser()
        response = await browser.sign_in(self.ha)
        assert response.status == 303, await response.text()
        return browser

    async def rows(self) -> list[Any]:
        assert self.app.ctx is not None
        return await self.app.ctx.db.run(
            lambda c: c.execute("SELECT * FROM login_sessions").fetchall()
        )


@contextlib.asynccontextmanager
async def _running(
    ha: FakeHA, data_dir: Path, options: dict[str, Any]
) -> AsyncIterator[Env]:
    components = default_components()
    config = Config(
        ha_url=ha.url, ha_token=ha.token, data_dir=data_dir, port=0, options=options
    )
    app = App(config, components)
    ctx = await app.start()
    http = components[-1]
    login = next(c for c in components if c.name == "login")
    assert isinstance(http, HttpServer)
    assert isinstance(login, LoginComponent)
    try:
        await asyncio.wait_for(ctx.ha.wait_connected(), WAIT_SECONDS)
        async with aiohttp.ClientSession(
            cookie_jar=aiohttp.DummyCookieJar()
        ) as session:
            yield Env(ha, app, login, http, session, data_dir)
    finally:
        await app.stop()


@pytest.fixture
async def env(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Env]:
    async with _running(fake_ha, tmp_path, _options(ha_url=HA_URL)) as found:
        yield found


def _users(ha: FakeHA, *users: dict[str, Any]) -> None:
    ha.handlers["config/auth/list"] = lambda _ha, _msg: [
        {"id": "f" * 32, "name": "hagent", "is_active": True},
        *users,
    ]


# ------------------------------------------------------- the refusal (AC1, AC2)


def _paths(http: HttpServer) -> list[tuple[str, str, str]]:
    """(method, canonical, path) of each route of the app."""
    found = []
    for route in http.make_app().router.routes():
        resource = route.resource
        assert resource is not None
        path = resource.canonical
        for name, value in {
            "agent_id": "a" * 32,
            "agent": "a" * 32,
            "tail": "agents",
            "version": "1",
            "file_id": "file-" + "0" * 32,
            "repository": "work.git",
        }.items():
            path = path.replace("{" + name + "}", value)
        method = "POST" if route.method == "*" else route.method
        found.append((method, resource.canonical, path))
    return found


OPEN = {
    "/api/login",
    "/api/login/callback",
    "/api/link/ws",
    # The health command of the image: test_health.py.
    "/api/health",
    *HOOK_ROUTES,
    # The programs outside hagent (TASK-274): test_outside.py.
    "/.well-known/{tail}",
    "/oauth/token",
    "/oauth/revoke",
    "/oauth/device_authorization",
    "/mcp",
    # Git for these programs (TASK-274.4): test_outside_git.py.
    "/git/{agent}/{repository}/info/refs",
    "/git/{agent}/{repository}/git-upload-pack",
    "/git/{agent}/{repository}/git-receive-pack",
    # The command-line program, a file with no secret: test_hagent_remote.py.
    "/hagent-remote",
    # Public texts for a program that knows only the address (TASK-298):
    # test_outside_discovery.py.
    "/llms.txt",
    "/.well-known/agent-skills/index.json",
    "/.well-known/agent-skills/{name}/SKILL.md",
}


async def test_each_route_needs_a_session(env: Env) -> None:
    """Each route of the app, also one that a later change adds, refuses a
    request with no session. The few open routes are in this test by name."""
    routes = _paths(env.http)
    assert len(routes) > 100
    assert {c for _m, c, _p in routes} >= OPEN
    # The decisions on a change of HA (TASK-290, TASK-300) are in the test.
    decide = "/api/agents/{agent_id}/machine/requests/{request_id}/"
    found = {c.removeprefix(decide) for _m, c, _p in routes if c.startswith(decide)}
    assert found >= {"content", "approve", "deny", "undo", "release", "activate"}
    browser = env.browser()
    for method, canonical, path in routes:
        if canonical in OPEN:
            continue
        # A path whose parameters do not match gets 401 too, from the check of
        # an unknown path. So the test proves the same for both.
        response = await browser.send(method, path, CHANGE)
        assert response.status == 401, (method, canonical, response.status)
        if method != "HEAD":
            assert (await response.json())["error"]["code"] == "login_required"


async def test_the_check_uses_the_route_and_not_the_path(env: Env) -> None:
    browser = env.browser()
    for path in (
        "/api/missing",
        "/api/login/other",
        "/api/login/",
        "/api/link/ws/x",
        "/api%2Flogin",
        "/hooks/only-one",
        "/assets/x.js",
        "/hooks/../api/agents",
        "/api/login/../agents",
    ):
        response = await browser.send("GET", path)
        assert response.status == 401, path


async def test_a_page_load_goes_to_the_login_page(env: Env) -> None:
    browser = env.browser()
    response = await browser.send("GET", "/agents/x/chat?view=status", PAGE)
    assert response.status == 303
    target = response.headers["Location"]
    assert target == "/api/login?next=/agents/x/chat%3Fview%3Dstatus"
    page = await browser.send("GET", target, PAGE)
    assert page.status == 200
    assert 'value="/agents/x/chat?view=status"' in await page.text()


async def test_the_event_socket_needs_a_session(env: Env) -> None:
    browser = env.browser()
    url = f"{browser.base}/api/events"
    with pytest.raises(aiohttp.WSServerHandshakeError) as info:
        await env.session.ws_connect(url, headers=browser.headers({"Origin": UI}))
    assert info.value.status == 401
    browser = await env.signed_in()
    async with env.session.ws_connect(
        url, headers=browser.headers({"Origin": UI})
    ) as ws:
        assert (await ws.receive_json())["action"] == "ready"


async def test_the_link_and_the_webhooks_need_no_session(env: Env) -> None:
    """The link checks its secret, and the webhook route answers itself."""
    link = next(c for c in env.app._components if isinstance(c, LinkComponent))
    base = f"http://127.0.0.1:{env.http.port}"
    with pytest.raises(aiohttp.WSServerHandshakeError) as info:
        await env.session.ws_connect(f"{base}/api/link/ws")
    assert info.value.status == 401
    async with env.session.ws_connect(
        f"{base}/api/link/ws", headers={"Authorization": f"Bearer {link.secret}"}
    ) as ws:
        assert (await ws.receive_json())["type"]
    for path in (f"/hooks/{'a' * 32}/hook", f"/hooks/{'a' * 32}/hook/in"):
        response = await env.browser().send("POST", path)
        # The answer of the route, not of the session check.
        assert response.status in {404, 503}, path
        assert response.headers["Content-Security-Policy"] == "sandbox"


@pytest.mark.parametrize("site", ["same-site", "cross-site"])
async def test_a_page_of_another_port_cannot_start_a_get(env: Env, site: str) -> None:
    """A browser sends the cookie with such a request, and no Origin."""
    browser = await env.signed_in()
    response = await browser.send("GET", "/api/agents", {"Sec-Fetch-Site": site})
    assert response.status == 403
    assert (await response.json())["error"]["code"] == "foreign_origin"
    # A link to a page of the UI, and the requests of the UI itself, work.
    response = await browser.send("GET", "/agents", {**PAGE, "Sec-Fetch-Site": site})
    assert response.status == 200
    for own in ("same-origin", "none"):
        response = await browser.send("GET", "/api/agents", {"Sec-Fetch-Site": own})
        assert response.status == 200


# -------------------------------------------------- the build data (TASK-285)


# ------------------------------------------------------------ the login (AC3)


async def test_a_person_signs_in_behind_a_trusted_proxy(
    fake_ha: FakeHA, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """TASK-293.13: the address of the person counts, not the one of the proxy."""
    caplog.set_level(logging.INFO)
    options = _options(ha_url=HA_URL)
    options["ingress"] |= {
        "allowed_addresses": ["198.51.100.0/24"],
        "trusted_proxies": ["127.0.0.1"],
    }
    async with _running(fake_ha, tmp_path, options) as env:
        env.session.headers["X-Forwarded-For"] = "203.0.113.9, 198.51.100.7"
        browser = await env.signed_in()
        assert (await browser.send("GET", "/api/session")).status == 200
        env.session.headers["X-Forwarded-For"] = "198.51.100.7, 203.0.113.9"
        assert (await browser.send("GET", "/api/session")).status == 403
    assert f"the HA user {PERSON_ID} signed in from 198.51.100.7" in caplog.text
    assert "refused a connection from 203.0.113.9" in caplog.text


async def test_no_file_of_the_app_holds_the_cookie_or_a_token(env: Env) -> None:
    browser = env.browser()
    seen: list[str] = []
    query = await browser.begin()
    code = env.ha.new_code(query["client_id"], query["code_challenge"])
    env.ha.tokens = _Recorder(seen)
    response = await browser.back(code, query["state"])
    assert response.status == 303
    assert len(seen) == 1
    secrets = [seen[0], code, browser.cookies[SESSION_COOKIE]]
    for path in env.data_dir.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            for secret in secrets:
                assert secret.encode() not in data, path


class _Recorder(dict[str, Any]):
    """The live tokens of the fake HA, with a list of each one that it gave."""

    def __init__(self, seen: list[str]) -> None:
        super().__init__()
        self.seen = seen

    def __setitem__(self, key: str, value: Any) -> None:
        self.seen.append(key)
        super().__setitem__(key, value)


async def test_the_callback_needs_the_state_and_the_browser(env: Env) -> None:
    victim = env.browser()
    query = await victim.begin()
    code = env.ha.new_code(query["client_id"], query["code_challenge"])
    # Another browser with the right state has no attempt cookie.
    other = env.browser()
    assert (await other.back(code, query["state"])).status == 400
    # The browser of the attempt with another state.
    assert (await victim.back(code, "x" * 43)).status == 400
    assert (await victim.back(code, "")).status == 400
    # A second browser with its own attempt cannot use the state of the first.
    await other.begin()
    assert (await other.back(code, query["state"])).status == 400
    # HA counts a bad code as a failed login of the app: no call came.
    assert env.ha.token_requests == []
    assert await env.rows() == []
    # The attempt is still open for its own browser, for one use.
    assert (await victim.back(code, query["state"])).status == 303
    victim.cookies.pop(SESSION_COOKIE)
    assert (await victim.back(code, query["state"])).status == 400


async def test_an_attempt_works_once_also_after_a_failure(env: Env) -> None:
    browser = env.browser()
    query = await browser.begin()
    cookies = dict(browser.cookies)
    response = await browser.back("wrong", query["state"])
    assert response.status == 403
    assert "refused" in await response.text()
    browser.cookies = cookies
    code = env.ha.new_code(query["client_id"], query["code_challenge"])
    assert (await browser.back(code, query["state"])).status == 400
    assert len(env.ha.token_requests) == 1


async def test_an_old_attempt_ends(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    browser = env.browser()
    query = await browser.begin()
    assert ATTEMPT_COOKIE in browser.cookies
    later = time.monotonic() + ATTEMPT_SECONDS
    monkeypatch.setattr("hagent_app.login.component.time.monotonic", lambda: later)
    assert (await browser.back("c", query["state"])).status == 400
    assert env.ha.token_requests == []


async def test_no_client_ends_the_attempt_of_another_one(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-292.33. Behind a proxy, all clients have the same address."""
    monkeypatch.setattr("hagent_app.login.component.MAX_USED", 3)
    person = env.browser()
    query = await person.begin()
    for _ in range(200):
        await env.browser().begin()
    for _ in range(5):
        other = env.browser()
        mine = await other.begin()
        assert (await other.back("wrong", mine["state"])).status == 403
    assert len(env.login._attempts._used) == 3
    code = env.ha.new_code(query["client_id"], query["code_challenge"])
    response = await person.back(code, query["state"])
    assert response.status == 303
    assert response.headers["Location"] == "/agents/x"


async def test_a_changed_attempt_cookie_opens_nothing(env: Env) -> None:
    browser = env.browser()
    query = await browser.begin()
    value = browser.cookies[ATTEMPT_COOKIE]
    nonce, end, path = value.split(".")
    for wrong in (
        "",
        "x",
        "..",
        f"{nonce}.{int(end) + 9999}.{path}",
        f"{nonce}.{end}.{path[:-4]}",
        f"{nonce}.{end}",
        f"{nonce}x.{end}.{path}",
    ):
        browser.cookies = {ATTEMPT_COOKIE: wrong}
        assert (await browser.back("c", query["state"])).status == 400, wrong
    # The cookie does not hold the values that HA compares.
    assert query["state"] not in value
    assert env.ha.token_requests == []


async def test_the_verifier_is_proof_for_ha(env: Env) -> None:
    """A code that another client asked for does not work."""
    browser = env.browser()
    query = await browser.begin()
    code = env.ha.new_code(query["client_id"], "A" * 43)
    assert (await browser.back(code, query["state"])).status == 403
    assert await env.rows() == []


async def test_ha_is_down_at_the_login(env: Env) -> None:
    browser = env.browser()
    query = await browser.begin()
    code = env.ha.new_code(query["client_id"], query["code_challenge"])
    await env.ha.restart()
    response = await browser.back(code, query["state"])
    assert response.status == 502
    text = await response.text()
    assert "does not answer" in text
    assert 'value="/agents/x"' in text
    assert SESSION_COOKIE not in browser.cookies


async def test_another_page_cannot_start_or_end_a_session(env: Env) -> None:
    """A GET starts nothing, and a POST needs the origin of the UI."""
    browser = await env.signed_in()
    for path in (LOGIN_PATH, CALLBACK_PATH, "/api/logout"):
        await browser.send("GET", path, {**PAGE, "Sec-Fetch-Site": "cross-site"})
    assert ATTEMPT_COOKIE not in browser.cookies
    assert len(await env.rows()) == 1
    for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {}):
        for path in (LOGIN_PATH, "/api/logout"):
            response = await browser.send("POST", path, headers)
            assert response.status == 403, (path, headers)
    assert ATTEMPT_COOKIE not in browser.cookies
    assert len(await env.rows()) == 1


async def test_a_new_login_replaces_the_session_of_the_browser(env: Env) -> None:
    browser = await env.signed_in()
    old = browser.cookies[SESSION_COOKIE]
    assert (await browser.sign_in(env.ha)).status == 303
    assert browser.cookies[SESSION_COOKIE] != old
    (row,) = await env.rows()
    assert row["token_hash"] == key_of(browser.cookies[SESSION_COOKIE])


@pytest.mark.parametrize(
    "value",
    [
        "https://evil.example/",
        "//evil.example",
        "/\\evil.example",
        "\\\\evil.example",
        "/%5c%5cevil.example",
        "/%2fevil.example",
        "/x/..//evil.example",
        "/x/%2e%2e//evil.example",
        "/%2e%2e/api/agents",
        "/api/agents",
        "/API/agents",
        "/api",
        "/%61pi/agents",
        "/%2561pi/agents",
        "/./api/agents",
        "/hooks/a/b",
        "/a\nb",
        "/a\tb",
        " /agents",
        "javascript:alert(1)",
        "agents",
        "",
        "/" + "a" * 3000,
        "/é",
        "http://[",
        None,
        7,
    ],
)
def test_a_foreign_return_address_becomes_the_start_page(value: object) -> None:
    assert safe_next(value) == "/"


# ---------------------------------------------------------- the cookie (AC4)


async def test_a_bad_cookie_of_another_port_does_not_hide_the_session(
    env: Env,
) -> None:
    browser = await env.signed_in()
    value = browser.cookies[SESSION_COOKIE]
    cookie = f'bad="{{[; =x; ;b@d=1; {SESSION_COOKIE}={value}; z="'
    response = await env.session.get(
        f"{browser.base}/api/session", headers={"Host": HOST, "Cookie": cookie}
    )
    assert response.status == 200


# ----------------------------------------------- the end of a session (AC5, AC6)


async def _socket(env: Env, browser: Browser) -> aiohttp.ClientWebSocketResponse:
    ws = await env.session.ws_connect(
        f"{browser.base}/api/events", headers=browser.headers({"Origin": UI})
    )
    assert (await ws.receive_json())["action"] == "ready"
    return ws


async def _closed(ws: aiohttp.ClientWebSocketResponse) -> None:
    async with asyncio.timeout(WAIT_SECONDS):
        while (await ws.receive()).type not in {
            aiohttp.WSMsgType.CLOSE,
            aiohttp.WSMsgType.CLOSED,
            aiohttp.WSMsgType.CLOSING,
            aiohttp.WSMsgType.ERROR,
        }:
            pass


async def test_a_sign_out_ends_the_session_and_its_streams(env: Env) -> None:
    browser = await env.signed_in()
    other = await env.signed_in()
    mine, theirs = await _socket(env, browser), await _socket(env, other)
    copy = dict(browser.cookies)
    response = await browser.send("POST", "/api/logout", CHANGE)
    assert response.status == 200
    assert browser.cookies == {}
    await _closed(mine)
    await wait_until(lambda: len(env.http._clients) == 1)
    browser.cookies = copy
    assert (await browser.send("GET", "/api/session")).status == 401
    # The session of the other browser goes on.
    assert not theirs.closed
    assert (await other.send("GET", "/api/session")).status == 200
    await theirs.close()
    assert len(await env.rows()) == 1


async def _sessions(browser: Browser) -> list[dict[str, Any]]:
    response = await browser.send("GET", "/api/sessions")
    assert response.status == 200
    found: list[dict[str, Any]] = (await response.json())["sessions"]
    return found


async def test_a_person_ends_another_session_and_its_streams(env: Env) -> None:
    """TASK-293.14."""
    lost, here = await env.signed_in(), await env.signed_in()
    streams = await _socket(env, lost), await _socket(env, here)
    ident = next(s["id"] for s in await _sessions(here) if not s["current"])
    path = f"/api/sessions/{ident}"
    # A page of another origin cannot do it.
    foreign = {**CHANGE, "Origin": "https://evil.example"}
    assert (await here.send("DELETE", path, foreign)).status == 403
    assert (await here.send("DELETE", path, CHANGE)).status == 200
    assert SESSION_COOKIE in here.cookies
    await _closed(streams[0])
    assert (await lost.send("GET", "/api/session")).status == 401
    assert not streams[1].closed
    assert [s["current"] for s in await _sessions(here)] == [True]
    assert len(await env.rows()) == 1
    for unknown in (path, "/api/sessions/x", f"/api/sessions/{key_of('x')}"):
        assert (await here.send("DELETE", unknown, CHANGE)).status == 404
    await streams[1].close()


async def test_a_session_lives_through_a_restart_and_an_ha_outage(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    options = _options(ha_url=HA_URL)
    async with _running(fake_ha, tmp_path, options) as env:
        cookies = (await env.signed_in()).cookies
    async with _running(fake_ha, tmp_path, options) as env:
        browser = env.browser()
        browser.cookies = cookies
        ctx = env.app.ctx
        assert ctx is not None
        await fake_ha.restart()
        await wait_until(lambda: not ctx.ha.connected)
        await env.login.check_users()
        assert (await browser.send("GET", "/api/session")).status == 200


async def test_a_removed_user_loses_the_session_and_the_streams(env: Env) -> None:
    browser = await env.signed_in()
    env.ha.person = {"id": OTHER_ID, "name": "Person B"}
    other = await env.signed_in()
    ws = await _socket(env, browser)
    _users(
        env.ha,
        {"id": PERSON_ID, "name": "New name", "is_active": True},
        {"id": OTHER_ID, "name": "Person B", "is_active": False},
    )
    await env.login.check_users()
    # HA turned the second user off, and gave the first one a new name.
    assert (await other.send("GET", "/api/session")).status == 401
    shown = await (await browser.send("GET", "/api/session")).json()
    assert shown["person"]["name"] == "New name"
    _users(env.ha)
    await env.login.check_users()
    await _closed(ws)
    assert (await browser.send("GET", "/api/session")).status == 401
    assert await env.rows() == []


@pytest.mark.parametrize("answer", [None, [], {}, [{"name": "x"}], ["x"]])
async def test_a_bad_user_list_ends_no_session(env: Env, answer: Any) -> None:
    browser = await env.signed_in()
    env.ha.handlers["config/auth/list"] = lambda _ha, _msg: answer
    await env.login.check_users()
    assert (await browser.send("GET", "/api/session")).status == 200


async def test_a_login_during_the_user_check_stays(env: Env) -> None:
    async def slow(_ha: FakeHA, _msg: Any) -> Any:
        browsers.append(await env.signed_in())
        return [{"id": "f" * 32, "name": "hagent"}]

    first = await env.signed_in()
    browsers: list[Browser] = []
    env.ha.handlers["config/auth/list"] = slow
    await env.login.check_users()
    assert (await first.send("GET", "/api/session")).status == 401
    assert (await browsers[0].send("GET", "/api/session")).status == 200


# ------------------------------------------------------------ the sessions


class _Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[Database]:
    found = await Database.open(tmp_path / "x.db")
    yield found
    await found.close()


async def test_the_age_limits_of_a_session(db: Database) -> None:
    clock = _Clock()
    sessions = Sessions(db, clock)
    person = Person("1", "A")
    idle, used = await sessions.create(person), await sessions.create(person)
    start = clock.now
    for days in range(20, 180, 20):
        clock.now = start + days * DAY
        found = sessions.find(used)
        assert found is not None
        with sessions.hold(found, make_mocked_request("GET", "/")):
            pass
        assert (sessions.find(idle) is not None) == (days * DAY < IDLE_SECONDS)
    # The absolute limit also ends a session that is in use.
    clock.now = start + MAX_SECONDS
    assert sessions.find(used) is None
    await sessions.sweep()
    assert len(sessions) == 0
    assert not await db.run(
        lambda c: c.execute("SELECT 1 FROM login_sessions").fetchall()
    )


async def test_an_open_stream_keeps_the_session_in_use(db: Database) -> None:
    clock = _Clock()
    sessions = Sessions(db, clock)
    value = await sessions.create(Person("1", "A"))
    session = sessions.find(value)
    assert session is not None
    with sessions.hold(session, make_mocked_request("GET", "/")):
        for _ in range(5):
            clock.now += 20 * DAY
            await sessions.sweep()
    loaded = Sessions(db, clock)
    await loaded.load()
    assert loaded.find(value) is not None


async def test_the_end_of_a_session_cancels_only_a_read(db: Database) -> None:
    sessions = Sessions(db)
    session = sessions.find(await sessions.create(Person("1", "A")))
    assert session is not None
    done: list[str] = []
    started = asyncio.Semaphore(0)
    go = asyncio.Event()
    requests = {m: make_mocked_request(m, "/") for m in ("GET", "POST")}

    async def handle(method: str) -> None:
        with sessions.hold(session, requests[method]):
            started.release()
            await go.wait()
            done.append(method)

    tasks = [asyncio.create_task(handle(m)) for m in ("GET", "POST")]
    await started.acquire()
    await started.acquire()
    await sessions.end([session])
    # Both connections close: a POST can have a long answer too.
    for request in requests.values():
        cast("Any", request.transport).abort.assert_called_once_with()
    go.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    assert isinstance(results[0], asyncio.CancelledError)
    assert done == ["POST"]


# ------------------------------------------------------- the option (AC7)


async def test_without_the_option_nothing_changes(
    fake_ha: FakeHA, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    options = {"ingress": {"allowed_addresses": ["127.0.0.1"]}}
    async with _running(fake_ha, tmp_path, options) as env:
        assert "the login is off" in caplog.text
        base = f"http://127.0.0.1:{env.http.port}"
        async with env.session.get(f"{base}/api/agents") as response:
            assert response.status == 200
            assert "Set-Cookie" not in response.headers
        async with env.session.get(f"{base}/api/session") as response:
            shown = await response.json()
            assert shown.keys() == {"login", "person", "build"}
            assert (shown["login"], shown["person"]) == (False, None)
        async with env.session.get(
            f"{base}/api/login?next=/agents", allow_redirects=False
        ) as response:
            assert response.headers["Location"] == "/agents"
        async with env.session.post(f"{base}/api/login", headers=CHANGE) as response:
            assert response.status == 409
        async with env.session.get(
            f"{base}{CALLBACK_PATH}?code=x&state=y", allow_redirects=False
        ) as response:
            assert response.headers["Location"] == "/"
        async with env.session.post(f"{base}/api/logout", headers=CHANGE) as response:
            assert response.status == 200
        async with env.session.get(f"{base}/api/sessions") as response:
            assert await response.json() == {"sessions": []}
        async with env.session.delete(
            f"{base}/api/sessions/x", headers=CHANGE
        ) as response:
            assert response.status == 404
    assert fake_ha.token_requests == []


async def test_the_check_refuses_before_the_start_and_after_the_stop() -> None:
    login = LoginComponent(open_routes=["/open"])

    async def ok(_request: web.Request) -> web.Response:
        return web.Response()

    app = web.Application(middlewares=[login.middleware])
    app.add_routes([web.get("/open", ok), web.get("/closed", ok)])
    server = aiohttp.test_utils.TestClient(aiohttp.test_utils.TestServer(app))
    async with server:
        assert (await server.get("/open")).status == 200
        # No error middleware here: the ApiError 503 is a plain 500.
        assert (await server.get("/closed")).status == 500


def _config(options: dict[str, Any]) -> Config:
    return Config(ha_url="ws://x", ha_token="t", data_dir=Path(), options=options)  # noqa: S106


@pytest.mark.parametrize(
    ("value", "origins"),
    [
        (HA_URL, []),
        (HA_URL, ["http://hagent.lan"]),
        ("ha.example", [UI]),
        ("ftp://ha.example", [UI]),
        ("https://ha.example/lovelace", [UI]),
        ("https://user@ha.example", [UI]),
        ("https://ha.example;script-src *", [UI]),
        ("https://ha.example:x", [UI]),
        (7, [UI]),
    ],
)
def test_a_bad_option_stops_the_start(value: Any, origins: list[str]) -> None:
    options = {"login": {"ha_url": value}, "ingress": {"ui_origins": origins}}
    with pytest.raises(ConfigError, match=r"login\.ha_url"):
        login_options(_config(options))


async def test_a_session_of_an_older_release_gets_an_id(db: Database) -> None:
    """After a rollback, the older release makes rows with no ID. The next upgrade has
    no migration to run."""
    now = time.time()
    await db.run(
        lambda c: c.executemany(
            "INSERT INTO login_sessions"
            " (token_hash, user_id, name, created_at, seen_at)"
            " VALUES (?, 'u', 'Person A', ?, ?)",
            [("a" * 64, now, now), ("b" * 64, now, now)],
        )
    )
    ids = []
    for _ in range(2):
        sessions = Sessions(db)
        await sessions.load()
        ids.append({s.id for s in sessions.live()})
    assert ids[0] == ids[1]
    assert len(ids[0]) == 2
    assert all(isinstance(i, str) and len(i) == 16 for i in ids[0])


def test_the_export_leaves_the_sessions_out(tmp_path: Path) -> None:
    from hagent_app.backup.export import _drop_keys  # noqa: PLC0415
    from hagent_app.storage.database import connect  # noqa: PLC0415
    from hagent_app.storage.migrate import migrate  # noqa: PLC0415

    path = tmp_path / "x.db"
    conn = connect(path)
    migrate(conn)
    conn.execute(
        "INSERT INTO login_sessions (token_hash, user_id, name, created_at, seen_at)"
        " VALUES (?, 'u', 'Person A', 1, 1)",
        ("0" * 64,),
    )
    conn.close()
    _drop_keys(path)
    with contextlib.closing(sqlite3.connect(path)) as copy:
        assert copy.execute("SELECT count(*) FROM login_sessions").fetchone() == (0,)


async def test_the_app_revokes_the_token_when_the_user_read_fails(env: Env) -> None:
    def fail(_ha: FakeHA, _msg: Any) -> Any:
        return None

    env.ha.handlers["auth/current_user"] = fail
    browser = env.browser()
    assert (await browser.sign_in(env.ha)).status == 502
    assert len(env.ha.token_requests) == 1
    assert env.ha.tokens == {}
    assert await env.rows() == []


async def test_a_person_ends_the_own_session(env: Env) -> None:
    browser = await env.signed_in()
    (mine,) = await _sessions(browser)
    answer = await browser.send("DELETE", f"/api/sessions/{mine['id']}", CHANGE)
    assert answer.status == 200
    assert browser.cookies == {}
    assert await env.rows() == []
