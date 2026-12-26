"""The access of programs outside hagent: OAuth, tokens and their page (TASK-274).

The app runs behind an imagined TLS proxy, as in ``test_login.py``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html
import json
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import aiohttp
import pytest
from hagent_app.backup.export import _drop_keys
from hagent_app.common.people import Person
from hagent_app.outside import OutsideComponent, oauth
from hagent_app.outside import access as access_rows
from hagent_app.outside.access import Accesses, TooManyError
from hagent_app.outside.clients import (
    CLI,
    ClientError,
    Clients,
    check_client_id,
    read_document,
    same_uri,
    usable_uri,
)
from hagent_app.outside.proposals import _save
from hagent_app.skills.fetch import Download, FetchError
from hagent_app.storage import Database
from helpers.fake_ha import FakeHA
from test_login import (
    HA_URL,
    HOST,
    OTHER_ID,
    PERSON_ID,
    UI,
    Browser,
    Env,
    _options,
    _running,
    _users,
)
from test_login import db as db  # noqa: PLC0414 - the fixture

CLIENT = "https://vendor.example/client.json"
BACK = "http://localhost:4711/callback"
VERIFIER = "v" * 60
AGENT, HIDDEN = "1" * 32, "2" * 32
FORM = {"Content-Type": "application/x-www-form-urlencoded"}
ORIGIN = {"Origin": UI}
LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def _document(**changes: Any) -> bytes:
    found = {
        "client_id": CLIENT,
        "client_name": "Coder <b>x</b>\u202e",
        "redirect_uris": ["http://localhost/callback", "https://vendor.example/back"],
        "token_endpoint_auth_method": "none",
    }
    return json.dumps(found | changes).encode()


@dataclass
class FakeFetcher:
    data: bytes = field(default_factory=_document)
    urls: list[str] = field(default_factory=list)

    async def get(self, url: str) -> Download:
        self.urls.append(url)
        if url != CLIENT:
            msg = "not a public address"
            raise FetchError(msg, "address_refused")
        return Download(url, self.data)


@dataclass
class Outside:
    env: Env
    part: OutsideComponent
    fetcher: FakeFetcher
    agents: list[tuple[str, str]]

    @property
    def accesses(self) -> Accesses:
        assert self.part.accesses is not None
        return self.part.accesses

    async def program(
        self, path: str, form: dict[str, str], **headers: str
    ) -> tuple[int, dict[str, Any]]:
        """One call of a program: no cookie."""
        response = await self.env.browser().send("POST", path, headers, data=form)
        return response.status, await response.json()

    async def mcp(self, secret: str, **headers: str) -> aiohttp.ClientResponse:
        return await self.env.browser().send(
            "POST", "/mcp", {"Authorization": f"Bearer {secret}", **headers}, json=LIST
        )

    async def ask(self, browser: Browser, **changes: str | None) -> Any:
        query = {
            "response_type": "code",
            "client_id": CLIENT,
            "redirect_uri": BACK,
            "code_challenge": _challenge(VERIFIER),
            "code_challenge_method": "S256",
            "state": "s1",
            "scope": "message read",
            "resource": f"{UI}/mcp",
        } | changes
        kept = {k: v for k, v in query.items() if v is not None}
        return await browser.send(
            "GET",
            f"/oauth/authorize?{urlencode(kept)}",
            {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "cross-site"},
        )

    async def decide(self, browser: Browser, page: str, **changes: Any) -> Any:
        found = re.search(r'name="request" value="([^"]+)"', page)
        assert found is not None, page
        form = {
            "request": html.unescape(found[1]),
            "decision": "allow",
            "agent": [AGENT],
            "permission": ["message", "read"],
        } | changes
        return await browser.send(
            "POST", "/api/oauth/consent", {**ORIGIN, **FORM}, data=urlencode(form, True)
        )

    async def code(self, browser: Browser) -> str:
        page = await self.ask(browser)
        answer = await self.decide(browser, await page.text())
        return _query(answer)["code"]

    async def exchange(self, code: str, **changes: str) -> tuple[int, dict[str, Any]]:
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "client_id": CLIENT,
            "redirect_uri": BACK,
            "code_verifier": VERIFIER,
            "resource": f"{UI}/mcp",
        } | changes
        return await self.program("/oauth/token", form)

    async def connected(self) -> dict[str, Any]:
        status, tokens = await self.exchange(
            await self.code(await self.env.signed_in())
        )
        assert status == 200, tokens
        return tokens

    async def refresh(self, value: str, **more: str) -> tuple[int, dict[str, Any]]:
        form = {"grant_type": "refresh_token", "refresh_token": value}
        return await self.program("/oauth/token", form | {"client_id": CLIENT} | more)


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _query(response: aiohttp.ClientResponse) -> dict[str, str]:
    assert response.status == 303
    target = response.headers["Location"]
    return {k: v[0] for k, v in parse_qs(urlsplit(target).query).items()}


def _bind(env: Env) -> Outside:
    part = next(f for f in env.login.followers if isinstance(f, OutsideComponent))
    agents = [(AGENT, "Garden <i>agent</i>"), (HIDDEN, "Hidden")]
    fetcher = FakeFetcher()
    found = Outside(env, part, fetcher, agents)

    async def names() -> list[tuple[str, str]]:
        return found.agents

    part.oauth._agents = names
    part._api._agents = names
    part.oauth._clients = Clients(fetcher)
    return found


@pytest.fixture
async def out(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Outside]:
    async with _running(fake_ha, tmp_path, _options(ha_url=HA_URL)) as env:
        yield _bind(env)


# ------------------------------------------------------------- the metadata


async def test_a_program_finds_the_sign_in(out: Outside) -> None:
    browser = out.env.browser()
    refused = await browser.send("POST", "/mcp", json=LIST)
    assert refused.status == 401
    challenge = refused.headers["WWW-Authenticate"]
    found = re.search(r'resource_metadata="([^"]+)"', challenge)
    assert found is not None
    assert found[1] == f"{UI}/.well-known/oauth-protected-resource/mcp"
    resource = await (await browser.send("GET", found[1].removeprefix(UI))).json()
    assert resource["resource"] == f"{UI}/mcp"
    assert resource["authorization_servers"] == [UI]
    server = await (
        await browser.send("GET", "/.well-known/oauth-authorization-server")
    ).json()
    assert server["issuer"] == UI
    assert server["code_challenge_methods_supported"] == ["S256"]
    assert server["client_id_metadata_document_supported"] is True
    for name in ("openid-configuration", "oauth-authorization-server/x", "a/b"):
        other = await browser.send("GET", f"/.well-known/{name}")
        assert (other.status, other.content_type) == (404, "application/json")


@pytest.mark.parametrize("host", ["127.0.0.1", "evil.example", f"{HOST}.evil.example"])
async def test_another_host_gets_nothing(out: Outside, host: str) -> None:
    tokens = await out.connected()
    browser = out.env.browser()
    found = await browser.send(
        "GET", "/.well-known/oauth-authorization-server", {"Host": host}
    )
    assert found.status == 404
    assert (await out.mcp(tokens["access_token"], Host=host)).status == 403
    status, _ = await out.program("/oauth/token", {}, Host=host)
    assert status == 400


async def test_without_the_login_no_program_connects(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    async with _running(fake_ha, tmp_path, _options()) as env:
        browser = env.browser()
        assert (await browser.send("GET", "/oauth/authorize")).status == 400
        for name in ("oauth-authorization-server", "oauth-protected-resource"):
            assert (await browser.send("GET", f"/.well-known/{name}")).status == 404
        assert (await browser.send("POST", "/mcp", json=LIST)).status == 403
        listed = await (await browser.send("GET", "/api/programs")).json()
        assert listed == {"available": False, "programs": []}
        made = await browser.send(
            "POST",
            "/api/programs/tokens",
            ORIGIN,
            json={"name": "x", "agents": [AGENT], "permissions": ["read"], "days": 1},
        )
        assert made.status == 409


# ------------------------------------------------------------- the consent


async def test_a_person_gives_a_program_access(out: Outside) -> None:
    browser = out.env.browser()
    # No session: the login comes first, then the same request.
    first = await out.ask(browser)
    assert first.status == 303
    target = parse_qs(urlsplit(first.headers["Location"]).query)["next"][0]
    assert target.startswith("/oauth/authorize?")
    back = await browser.sign_in(out.env.ha, target)
    assert back.headers["Location"] == target
    page = await browser.send("GET", target, {"Sec-Fetch-Mode": "navigate"})
    text = await page.text()
    assert page.status == 200
    assert "vendor.example" in text
    assert "Coder &lt;b&gt;x&lt;/b&gt;" in text
    assert "<i>" not in text
    assert "\u202e" not in text
    assert "<script" not in text
    policy = page.headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in policy
    # A browser applies form-action also to a redirect of the program.
    assert "form-action" not in policy
    assert CLIENT in text
    assert "localhost:4711" in text
    assert not re.search(rf'value="{AGENT}" checked', text)
    answer = _query(await out.decide(browser, text))
    assert (answer["state"], answer["iss"]) == ("s1", UI)
    status, tokens = await out.exchange(answer["code"])
    assert status == 200
    assert tokens["scope"] == "message read"
    assert tokens["expires_in"] == 3600
    assert (await out.mcp(tokens["access_token"])).status == 200
    (access,) = out.accesses.all()
    assert access.person.id == PERSON_ID
    assert access.agents == {AGENT}
    # A second request of the same program asks again.
    again = await out.ask(browser)
    assert 'name="decision" value="allow"' in await again.text()


async def test_the_answer_no_gives_nothing(out: Outside) -> None:
    browser = await out.env.signed_in()
    page = await (await out.ask(browser)).text()
    answer = _query(await out.decide(browser, page, decision="deny"))
    assert answer["error"] == "access_denied"
    assert "code" not in answer
    assert (await out.decide(browser, page)).status == 400
    assert len(out.accesses) == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"client_id": "https://10.0.0.1/x.json"},
        {"client_id": "vendor"},
        {"redirect_uri": "http://localhost:4711/other"},
        {"redirect_uri": "http://evil.example/callback"},
        {"redirect_uri": "https://vendor.example.evil.example/back"},
        {"redirect_uri": "http://localhost:4711@evil.example/callback"},
        {"redirect_uri": None},
        {"state": "a\nb"},
    ],
)
async def test_a_bad_client_never_gets_the_browser(
    out: Outside, changes: dict[str, str | None]
) -> None:
    browser = await out.env.signed_in()
    response = await out.ask(browser, **changes)
    assert response.status == 400
    assert "Location" not in response.headers


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"code_challenge": None}, "invalid_request"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"response_type": "token"}, "unsupported_response_type"),
        ({"resource": "https://other.example/mcp"}, "invalid_target"),
    ],
)
async def test_a_fault_of_the_request_goes_back(
    out: Outside, changes: dict[str, str | None], code: str
) -> None:
    answer = _query(await out.ask(await out.env.signed_in(), **changes))
    assert (answer["error"], answer["state"], answer["iss"]) == (code, "s1", UI)


async def test_the_page_never_selects_an_agent(out: Outside) -> None:
    """A double click on another page must not give access."""
    out.agents[:] = [(AGENT, "Only one")]
    text = await (await out.ask(await out.env.signed_in())).text()
    assert f'value="{AGENT}">' in text


async def test_a_second_try_keeps_the_choice_of_the_person(out: Outside) -> None:
    browser = await out.env.signed_in()
    page = await (await out.ask(browser)).text()
    again = await out.decide(browser, page, agent=[], permission=["message"])
    text = await again.text()
    assert 'value="message" checked' in text
    assert 'value="read" checked' not in text
    again = await out.decide(browser, page, permission=[])
    text = await again.text()
    assert f'value="{AGENT}" checked' in text
    assert 'value="message" checked' not in text


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Mode": "no-cors", "Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "iframe"},
        {"Sec-Fetch-Mode": "navigate", "Sec-Purpose": "prefetch"},
    ],
)
async def test_a_script_or_a_frame_opens_no_request(
    out: Outside, headers: dict[str, str]
) -> None:
    browser = await out.env.signed_in()
    for path in ("/oauth/authorize?client_id=x", "/oauth/device?user_code=x"):
        answer = await browser.send("GET", path, {**ORIGIN, **headers})
        assert answer.status == 400
        assert "Open this page in a tab" in await answer.text()
    assert not out.fetcher.urls
    assert not out.part.oauth._asks


async def test_the_open_requests_have_a_limit_for_each_person(
    out: Outside, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth, "MAX_ASKS", 4)
    browser = await out.env.signed_in()
    pages = [await (await out.ask(browser)).text() for _ in range(5)]
    assert len(out.part.oauth._asks) == 4
    assert (await out.decide(browser, pages[0])).status == 400
    assert (await out.decide(browser, pages[1])).status == 303


async def test_an_error_leads_to_no_foreign_page_by_itself(out: Outside) -> None:
    answer = await out.ask(
        await out.env.signed_in(),
        redirect_uri="https://vendor.example/back",
        response_type="token",
    )
    assert answer.status == 400
    assert "Location" not in answer.headers
    assert 'href="https://vendor.example/back?error=' in await answer.text()


async def test_the_form_cannot_widen_the_request(out: Outside) -> None:
    """Another person, another page, an agent that does not exist, and no choice."""
    browser = await out.env.signed_in()
    page = await (await out.ask(browser)).text()
    out.env.ha.person = {**out.env.ha.person, "id": OTHER_ID}
    other = await out.env.signed_in()
    assert (await out.decide(other, page)).status == 400
    foreign = await browser.send(
        "POST", "/api/oauth/consent", {"Origin": "https://evil.example"}, data={}
    )
    assert foreign.status == 403
    wrong: list[dict[str, list[str]]] = [
        {"agent": ["9" * 32]},
        {"agent": []},
        {"permission": ["admin"]},
    ]
    for changes in wrong:
        answer = await out.decide(browser, page, **changes)
        assert answer.status == 400
        assert "Choose at least one" in await answer.text()
    assert len(out.accesses) == 0
    assert "code" in _query(await out.decide(browser, page))


# ------------------------------------------------------------- the tokens


@pytest.mark.parametrize(
    "changes",
    [
        {"code_verifier": "w" * 60},
        {"client_id": CLI},
        {"redirect_uri": "http://localhost:1/callback"},
        {"resource": "https://other.example/mcp"},
    ],
)
async def test_a_code_belongs_to_its_request(
    out: Outside, changes: dict[str, str]
) -> None:
    code = await out.code(await out.env.signed_in())
    status, answer = await out.exchange(code, **changes)
    assert status == 400
    assert answer["error"] in {"invalid_grant", "invalid_target"}
    # A code works once, also after a fault.
    assert (await out.exchange(code))[0] == 400
    assert len(out.accesses) == 0


async def test_a_stolen_code_ends_the_access(out: Outside) -> None:
    code = await out.code(await out.env.signed_in())
    _, tokens = await out.exchange(code)
    assert (await out.exchange(code))[0] == 400
    assert (await out.mcp(tokens["access_token"])).status == 401


async def test_two_uses_of_a_code_at_one_time_end_the_access(out: Outside) -> None:
    code = await out.code(await out.env.signed_in())
    connect = out.accesses.connect
    gate = asyncio.Event()

    async def slow(*args: Any, **more: Any) -> Any:
        await gate.wait()
        return await connect(*args, **more)

    out.accesses.connect = slow  # type: ignore[method-assign]
    first = asyncio.create_task(out.exchange(code))
    while not next(iter(out.part.oauth._codes.values())).used:  # noqa: ASYNC110
        await asyncio.sleep(0.01)
    assert (await out.exchange(code))[0] == 400
    gate.set()
    assert (await first)[0] == 400
    assert len(out.accesses) == 0


async def test_one_access_cannot_make_tokens_without_end(
    out: Outside, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(access_rows, "MAX_PAIRS", 2)
    tokens = await out.connected()
    value = tokens["refresh_token"]
    assert (await out.refresh(value))[0] == 200
    assert (await out.refresh(value))[0] == 200
    status, answer = await out.refresh(value)
    assert (status, answer["error"]) == (429, "slow_down")
    assert (await out.mcp(tokens["access_token"])).status == 200


@pytest.mark.parametrize("charset", ["nope", "hex", "utf-8"])
async def test_a_form_that_is_no_text(out: Outside, charset: str) -> None:
    headers = {"Content-Type": f"application/x-www-form-urlencoded; charset={charset}"}
    for path in ("/oauth/token", "/oauth/revoke", "/oauth/device_authorization"):
        answer = await out.env.browser().send("POST", path, headers, data=b"\xff=%ff")
        assert answer.status in {200, 400}
    browser = await out.env.signed_in()
    answer = await browser.send(
        "POST", "/api/oauth/consent", {**ORIGIN, **headers}, data=b"\xff=%ff"
    )
    assert answer.status == 400


async def test_an_old_code_ends(out: Outside, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oauth, "CODE_SECONDS", -1.0)
    assert (await out.exchange(await out.code(await out.env.signed_in())))[0] == 400


async def test_a_refresh_token_works_once(out: Outside) -> None:
    tokens = await out.connected()
    now = [out.accesses.now()]
    out.accesses._clock = lambda: now[0]
    # Two processes of one program at the same time.
    first, second = await asyncio.gather(
        out.refresh(tokens["refresh_token"]), out.refresh(tokens["refresh_token"])
    )
    assert (first[0], second[0]) == (200, 200)
    assert first[1]["refresh_token"] != second[1]["refresh_token"]
    assert (await out.refresh(first[1]["refresh_token"], client_id=CLI))[0] == 400
    assert (await out.mcp(first[1]["access_token"])).status == 200
    # Later, somebody uses the old one: the access ends for both.
    now[0] += access_rows.GRACE_SECONDS
    status, answer = await out.refresh(tokens["refresh_token"])
    assert (status, answer["error"]) == (400, "invalid_grant")
    assert (await out.mcp(first[1]["access_token"])).status == 401
    assert (await out.refresh(second[1]["refresh_token"]))[0] == 400


async def test_the_use_of_a_refresh_token_lives_through_a_restart(
    out: Outside,
) -> None:
    tokens = await out.connected()
    await out.refresh(tokens["refresh_token"])
    assert out.env.app.ctx is not None
    again = Accesses(out.env.app.ctx.db)
    await again.load()
    later = again.now() + access_rows.GRACE_SECONDS + 1
    again._clock = lambda: later
    assert await again.refresh(tokens["refresh_token"], CLIENT) is None
    assert len(again) == 0


async def test_an_access_token_ends_and_a_refresh_token_opens_nothing(
    out: Outside,
) -> None:
    tokens = await out.connected()
    assert (await out.mcp(tokens["refresh_token"])).status == 401
    now = out.accesses.now()
    out.accesses._clock = lambda: now + access_rows.ACCESS_SECONDS
    assert (await out.mcp(tokens["access_token"])).status == 401
    assert (await out.refresh(tokens["refresh_token"]))[0] == 200
    out.accesses._clock = lambda: now + access_rows.IDLE_SECONDS * 2.1
    assert (await out.refresh(tokens["refresh_token"]))[0] == 400


async def test_a_program_gives_its_access_back(out: Outside) -> None:
    tokens = await out.connected()
    status, _ = await out.program("/oauth/revoke", {"token": tokens["refresh_token"]})
    assert status == 200
    assert (await out.mcp(tokens["access_token"])).status == 401
    assert (await out.program("/oauth/revoke", {"token": "x"}))[0] == 200


async def test_a_page_of_a_browser_is_no_program(out: Outside) -> None:
    tokens = await out.connected()
    evil = {"Origin": "https://evil.example"}
    assert (await out.mcp(tokens["access_token"], **evil)).status == 403
    assert (await out.program("/oauth/token", {}, **evil))[0] == 400
    # The cookie of a person opens nothing here.
    browser = await out.env.signed_in()
    assert (await browser.send("POST", "/mcp", ORIGIN, json=LIST)).status == 401
    two = await browser.http.post(
        f"{browser.base}/mcp",
        headers=[
            ("Host", HOST),
            ("Authorization", f"Bearer {tokens['access_token']}"),
            ("Authorization", "Bearer x"),
        ],
        json=LIST,
    )
    assert two.status in {400, 401}


async def test_a_secret_opens_no_route_of_the_operator(out: Outside) -> None:
    tokens = await out.connected()
    browser = out.env.browser()
    headers = {"Authorization": f"Bearer {tokens['access_token']}", "X-Hagent-UI": "1"}
    for method, path in (
        ("GET", "/api/agents"),
        ("GET", "/api/programs"),
        ("POST", "/api/programs/tokens"),
        ("POST", "/api/oauth/consent"),
        ("POST", f"/api/agents/{AGENT}/chat/messages"),
    ):
        assert (await browser.send(method, path, headers, json={})).status == 401


# ------------------------------------------------------------- short codes


async def _device(out: Outside, **more: str) -> tuple[int, dict[str, Any]]:
    return await out.program(
        "/oauth/device_authorization", {"client_id": CLI, "scope": "read"} | more
    )


async def test_a_computer_with_no_browser_uses_a_short_code(out: Outside) -> None:
    _, device = await _device(out)
    clock = [0.0]
    base = out.part.oauth._clock()
    out.part.oauth._clock = lambda: base + clock[0]
    form = {
        "grant_type": oauth.DEVICE_GRANT,
        "device_code": device["device_code"],
        "client_id": CLI,
    }
    assert (await out.program("/oauth/token", form))[1] == {
        "error": "authorization_pending"
    }
    assert (await out.program("/oauth/token", form))[1] == {"error": "slow_down"}
    browser = await out.env.signed_in()
    blank = await browser.send("GET", "/oauth/device")
    assert 'name="user_code"' in await blank.text()
    wrong = await browser.send("GET", "/oauth/device?user_code=BBBB-BBBB")
    assert wrong.status == 400
    page = await browser.send(
        "GET", f"/oauth/device?user_code={device['user_code'].lower()}"
    )
    text = await page.text()
    assert device["user_code"] in text
    done = await out.decide(browser, text, permission=["read"])
    assert done.status == 200
    clock[0] = 10
    status, tokens = await out.program("/oauth/token", form)
    assert (status, tokens["scope"]) == (200, "read")
    clock[0] = 20
    assert (await out.program("/oauth/token", form))[1]["error"] == "invalid_grant"
    used = await browser.send("GET", f"/oauth/device?user_code={device['user_code']}")
    assert used.status == 400


async def test_many_callers_drop_no_open_short_code(
    out: Outside, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(oauth, "MAX_DEVICES", 1)
    _, device = await _device(out)
    status, answer = await _device(out)
    assert (status, answer["error"]) == (400, "temporarily_unavailable")
    browser = await out.env.signed_in()
    page = await browser.send("GET", f"/oauth/device?user_code={device['user_code']}")
    assert page.status == 200


async def test_a_refused_or_old_short_code_gives_nothing(out: Outside) -> None:
    assert (await _device(out, client_id=CLIENT))[1]["error"] == "unauthorized_client"
    browser = await out.env.signed_in()
    _, device = await _device(out)
    page = await browser.send("GET", f"/oauth/device?user_code={device['user_code']}")
    await out.decide(browser, await page.text(), decision="deny")
    form = {
        "grant_type": oauth.DEVICE_GRANT,
        "device_code": device["device_code"],
        "client_id": CLI,
    }
    assert (await out.program("/oauth/token", form))[1] == {"error": "access_denied"}
    _, old = await _device(out)
    base = out.part.oauth._clock()
    out.part.oauth._clock = lambda: base + oauth.DEVICE_SECONDS
    late = form | {"device_code": old["device_code"]}
    assert (await out.program("/oauth/token", late))[1] == {"error": "expired_token"}


# ------------------------------------------------------------- the page


async def _token(browser: Browser, **changes: Any) -> Any:
    body = {
        "name": "Night job",
        "agents": [AGENT],
        "permissions": ["read"],
        "days": 1,
    } | changes
    return await browser.send("POST", "/api/programs/tokens", ORIGIN, json=body)


async def test_the_page_reads_the_proposals(out: Outside) -> None:
    browser = await out.env.signed_in()
    answer = await browser.send("GET", "/api/programs/proposals")
    assert (answer.status, await answer.json()) == (200, {"proposals": []})
    assert answer.headers["Cache-Control"] == "no-store"


async def test_a_person_makes_changes_and_ends_a_token(out: Outside) -> None:
    browser = await out.env.signed_in()
    made = await _token(browser)
    assert made.status == 201
    assert made.headers["Cache-Control"] == "no-store"
    found = await made.json()
    secret, ident = found["token"], found["program"]["id"]
    assert secret.startswith("hagent_pat_")

    async def tools() -> list[str]:
        answer = await (await out.mcp(secret)).json()
        return [t["name"] for t in answer["result"]["tools"]]

    assert await tools() == ["list_agents", "list_files", "read_file"]
    raw = await (await browser.send("GET", "/api/programs")).text()
    assert secret not in raw
    (listed,) = json.loads(raw)["programs"]
    assert (listed["name"], listed["user_id"]) == ("Night job", PERSON_ID)
    assert listed["used_at"] is not None
    one = f"/api/programs/{ident}"
    changed = await browser.send(
        "PATCH", one, ORIGIN, json={"agents": [HIDDEN], "permissions": ["message"]}
    )
    assert (await changed.json())["program"]["agents"] == [HIDDEN]
    assert await tools() == ["list_agents", "send_message", "get_reply"]
    assert (await browser.send("DELETE", one, ORIGIN)).status == 200
    assert (await out.mcp(secret)).status == 401
    assert (await browser.send("DELETE", one, ORIGIN)).status == 404


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({"name": " "}, 400),
        ({"agents": []}, 400),
        ({"agents": ["9" * 32]}, 404),
        ({"permissions": ["admin"]}, 400),
        ({"days": 0}, 400),
        ({"days": True}, 400),
        ({"more": 1}, 400),
    ],
)
async def test_a_bad_token_request_makes_nothing(
    out: Outside, changes: dict[str, Any], status: int
) -> None:
    assert (await _token(await out.env.signed_in(), **changes)).status == status
    assert len(out.accesses) == 0


async def test_the_end_of_a_token(out: Outside) -> None:
    browser = await out.env.signed_in()
    secret = (await (await _token(browser)).json())["token"]
    forever = (await (await _token(browser, days=None)).json())["token"]
    now = out.accesses.now()
    out.accesses._clock = lambda: now + 400 * 86_400
    assert (await out.mcp(secret)).status == 401
    assert (await out.mcp(forever)).status == 200
    await out.accesses.sweep()
    assert len(out.accesses) == 1


# ------------------------------------------------------------- the person


async def test_a_removed_user_loses_each_program(out: Outside) -> None:
    """Also when the person has no session any more."""
    tokens = await out.connected()
    browser = await out.env.signed_in()
    secret = (await (await _token(browser)).json())["token"]
    sessions = out.env.login.sessions
    assert sessions is not None
    await sessions.end(list(sessions._by_key.values()))
    _users(out.env.ha, {"id": PERSON_ID, "name": "New name", "is_active": True})
    await out.env.login.check_users()
    assert {a.person.name for a in out.accesses.all()} == {"New name"}
    out.env.ha.handlers["config/auth/list"] = lambda _ha, _msg: []
    await out.env.login.check_users()
    assert (await out.mcp(secret)).status == 200
    _users(out.env.ha, {"id": PERSON_ID, "name": "New name", "is_active": False})
    await out.env.login.check_users()
    assert (await out.mcp(secret)).status == 401
    assert (await out.mcp(tokens["access_token"])).status == 401
    assert (await out.refresh(tokens["refresh_token"]))[0] == 400


async def test_a_failed_write_brings_no_access_back(
    out: Outside, monkeypatch: pytest.MonkeyPatch
) -> None:
    accesses, db = out.accesses, out.accesses._db
    parts: dict[str, Any] = {"agents": [AGENT], "permissions": ["message", "read"]}
    who = Person("u", "U")
    gone, gone_value = await accesses.make_token(who, "x", **parts, expires_at=None)
    less, less_value = await accesses.make_token(who, "y", **parts, expires_at=None)

    class Full:
        async def run(self, _work: Any) -> Any:
            msg = "disk full"
            raise OSError(msg)

    accesses._db = Full()  # type: ignore[assignment]
    with pytest.raises(OSError, match="disk full"):
        await accesses.end([gone.id])
    with pytest.raises(OSError, match="disk full"):
        await accesses.change(less.id, [AGENT], ["message"])
    assert accesses.find(gone_value, UI) is None
    accesses._db = db
    # A second press of the button works too.
    assert await accesses.end([gone.id]) == 1
    await accesses.sweep()
    again = Accesses(db)
    await again.load()
    assert again.find(gone_value, UI) is None
    found = again.find(less_value, UI)
    assert found is not None
    assert found.permissions == {"message"}


async def test_no_file_and_no_log_holds_a_secret(
    out: Outside, caplog: pytest.LogCaptureFixture
) -> None:
    tokens = await out.connected()
    secret = (await (await _token(await out.env.signed_in())).json())["token"]
    values = [secret, tokens["access_token"], tokens["refresh_token"]]
    await out.env.app.stop()
    files = [p for p in out.env.data_dir.rglob("*") if p.is_file()]
    assert files
    for value in values:
        assert value not in caplog.text
        assert not [p for p in files if value.encode() in p.read_bytes()]


async def test_the_export_leaves_the_programs_out(db: Database) -> None:
    accesses = Accesses(db)
    await accesses.make_token(
        Person("u", "U"), "x", agents=[AGENT], permissions=["read"], expires_at=None
    )
    row = {
        "agent_id": AGENT,
        "repository": "work",
        "access_id": "a" * 32,
        "branch": "fix",
        "commit_id": "1" * 40,
        "base_id": "2" * 40,
        "title": "Fix",
        "program": "x",
        "user_id": "u",
        "user_name": "U",
    }
    await db.run(lambda c: _save(c, None, row, 1.0))
    path = Path(
        (await db.run(lambda c: c.execute("PRAGMA database_list").fetchone()))[2]
    )
    await asyncio.to_thread(_drop_keys, path)
    sql = "SELECT (SELECT COUNT(*) FROM outside_access),"
    sql += " (SELECT COUNT(*) FROM outside_proposals),"
    sql += " (SELECT COUNT(*) FROM outside_tokens)"
    assert tuple(await db.run(lambda c: c.execute(sql).fetchone())) == (0, 0, 0)


async def test_the_number_of_programs_has_a_limit(
    db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(access_rows, "MAX_ACCESSES", 1)
    accesses = Accesses(db)
    parts: dict[str, Any] = {"agents": [AGENT], "permissions": ["read"]}
    await accesses.make_token(Person("u", "U"), "x", **parts, expires_at=None)
    with pytest.raises(TooManyError):
        await accesses.make_token(Person("u", "U"), "y", **parts, expires_at=None)


# ------------------------------------------------------------- the clients


@pytest.mark.parametrize(
    "value",
    [
        "http://vendor.example/x",
        "https://vendor.example",
        "https://vendor.example/",
        "https://vendor.example/a/../x",
        "https://vendor.example/a/%2e%2e/x",
        "https://u:p@vendor.example/x",
        "https://vendor.example/x#y",
        "https://127.0.0.1/x",
        "https://[::1]/x",
        "https://100.64.0.1/x",
        "file:///etc/passwd",
        " https://vendor.example/x",
    ],
)
def test_a_client_id_is_a_public_https_address(value: str) -> None:
    with pytest.raises(ClientError):
        check_client_id(value)


@pytest.mark.parametrize(
    "data",
    [
        b"no",
        b"[]",
        _document(client_id="https://other.example/x"),
        _document(**{"token_endpoint_auth_method": "private_key_jwt"}),
        _document(redirect_uris=["app://x", "http://evil.example/x"]),
        _document(redirect_uris="https://vendor.example/x"),
    ],
)
def test_a_bad_document_is_no_client(data: bytes) -> None:
    with pytest.raises(ClientError):
        read_document(CLIENT, data)


async def test_the_document_is_read_once_and_its_name_is_never_the_proof() -> None:
    fetcher = FakeFetcher(_document(client_name="hagent.example.lan"))
    clients = Clients(fetcher)
    first = await clients.find(CLIENT)
    assert first.host == "vendor.example"
    assert await clients.find(CLIENT) is first
    assert fetcher.urls == [CLIENT]


@pytest.mark.parametrize(
    ("uri", "known", "same"),
    [
        ("http://localhost:1/cb", "http://localhost/cb", True),
        ("http://127.0.0.1:1/cb", "http://127.0.0.1:2/cb", True),
        ("http://[::1]:1/cb", "http://[::1]/cb", True),
        ("http://localhost:1/cb", "http://127.0.0.1/cb", False),
        ("http://localhost:1/cb?x=1", "http://localhost/cb", False),
        ("https://localhost:1/cb", "https://localhost/cb", False),
        ("https://a.example:1/cb", "https://a.example/cb", False),
    ],
)
def test_only_the_port_of_a_loopback_address_is_free(
    uri: str, known: str, same: bool
) -> None:
    assert same_uri(uri, known) is same


@pytest.mark.parametrize(
    "uri",
    [
        "http://localhost:x/cb",
        "http://localhost.evil.example/cb",
        "javascript:alert(1)",
        "https://a.example/cb#x",
        "https://a.example/cb;x",
        "https://a.example/c b",
        "https:///cb",
        None,
    ],
)
def test_a_bad_return_address(uri: object) -> None:
    assert not usable_uri(uri)
