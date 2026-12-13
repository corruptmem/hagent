"""The GitHub App of the installation (TASK-66.11.1).

No test reaches GitHub: a fake transport (``httpx2.MockTransport``) answers
each call. The tests cover:

- the manifest and the return address (standalone and HA Ingress);
- the one-time states: a wrong, used or expired state stores nothing;
- a failed conversion stores nothing;
- the store: mode 0600, no client secret or webhook secret;
- no route, error or log holds the App ID, the client ID, the key, the
  installation ID or a token;
- the JWT and the token cache;
- the redaction values (``secret_values``);
- the review fixes: a disconnect during a flow step stays, a failed
  install check leaves the install step open, and the token is narrowed
  to ``contents: write`` and the repository of the remote.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import stat
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import aiohttp
import httpx2
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from hagent_app.app import App
from hagent_app.config import Config
from hagent_app.github import GitHubComponent
from hagent_app.github.client import (
    Conversion,
    GitHubApi,
    GitHubError,
    Installation,
)
from hagent_app.github.flow import (
    STATE_SECONDS,
    FlowError,
    FlowStates,
    create_url,
    install_url,
    manifest,
    return_address,
)
from hagent_app.github.jwt import app_jwt
from hagent_app.github.store import GITHUB_FILE, CredentialStore, GitHubCredentials
from hagent_app.http import HttpServer
from hagent_app.repos.remote import TOKEN_USER, RemoteConfig
from helpers.fake_ha import FakeHA

APP_ID = 9_876_543
CLIENT_ID = "Iv23liClientIdValue01"
CLIENT_SECRET = "client-secret-value-0123456789abcdef"
WEBHOOK_SECRET = "webhook-secret-value-0123456789"
INSTALLATION_ID = 55_443_322
SLUG = "hagent-abc123"
# The new token format (2026-04-27): longer than 40 characters. The app
# assumes no length or pattern.
TOKENS = [f"ghs_{APP_ID}_{'x' * 60}{n}" for n in range(5)]


def _new_pem() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


PEM = _new_pem()


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
        self.mono = 1000.0

    def __call__(self) -> datetime:
        return self.now

    def monotonic(self) -> float:
        return self.mono


@dataclass
class FakeGitHub:
    """The answers of the GitHub API, and the requests it got."""

    clock: Clock
    requests: list[httpx2.Request] = field(default_factory=list)
    conversion_status: int = 201
    permissions: dict[str, str] = field(
        default_factory=lambda: {"contents": "write", "metadata": "read"}
    )
    installation_app: int = APP_ID
    token_permissions: dict[str, str] = field(
        default_factory=lambda: {"contents": "write", "metadata": "read"}
    )
    minted: int = 0

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        path = request.url.path
        if path.startswith("/app-manifests/"):
            if self.conversion_status != 201:
                return httpx2.Response(
                    self.conversion_status,
                    json={"message": f"bad {PEM.splitlines()[1]}"},
                )
            return httpx2.Response(
                201,
                json={
                    "id": APP_ID,
                    "slug": SLUG,
                    "client_id": CLIENT_ID,
                    "client_secret": CLIENT_SECRET,
                    "webhook_secret": WEBHOOK_SECRET,
                    "pem": PEM,
                    "owner": {"login": "example-owner"},
                    "permissions": self.permissions,
                },
            )
        if path == f"/app/installations/{INSTALLATION_ID}":
            return httpx2.Response(
                200,
                json={"app_id": self.installation_app, "permissions": self.permissions},
            )
        if path == f"/app/installations/{INSTALLATION_ID}/access_tokens":
            if self.minted >= len(TOKENS):
                return httpx2.Response(
                    500, json={"message": f"no {PEM.splitlines()[2]}"}
                )
            token = TOKENS[self.minted]
            self.minted += 1
            end = self.clock.now + timedelta(hours=1)
            return httpx2.Response(
                201,
                json={
                    "token": token,
                    "expires_at": end.isoformat(),
                    "permissions": self.token_permissions,
                },
            )
        return httpx2.Response(404, json={"message": "Not Found"})


def _state_of(url: str) -> str:
    return parse_qs(urlsplit(url).query)["state"][0]


@dataclass
class Rig:
    session: aiohttp.ClientSession
    base: str
    github: GitHubComponent
    fake: FakeGitHub
    clock: Clock
    data_dir: Path

    async def call(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        origin: str | None = "default",
    ) -> tuple[int, Any]:
        headers = {}
        if origin == "default":
            origin = self.base
        if origin is not None:
            headers["Origin"] = origin
        else:
            headers["X-Hagent-UI"] = "1"
        async with self.session.request(
            method, self.base + path, json=body, headers=headers
        ) as resp:
            return resp.status, await resp.json()

    async def connect(self) -> str:
        """Start the flow. Return the state of the create step."""
        status, data = await self.call(
            "POST", "/api/github/connect", {"return_url": self.base + "/"}
        )
        assert status == 200, data
        return _state_of(data["action"])

    async def created(self) -> str:
        """Connect. Return the state of the install step."""
        state = await self.connect()
        status, data = await self.call(
            "POST", "/api/github/created", {"code": "abc123", "state": state}
        )
        assert status == 200, data
        return _state_of(data["install_url"])

    async def installed(self) -> None:
        state = await self.created()
        status, data = await self.call(
            "POST",
            "/api/github/installed",
            {"installation_id": str(INSTALLATION_ID), "state": state},
        )
        assert status == 200, data

    def stored(self) -> dict[str, Any] | None:
        path = self.data_dir / GITHUB_FILE
        if not path.exists():
            return None
        return json.loads(path.read_text())  # type: ignore[no-any-return]


@pytest.fixture
async def rig(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Rig]:
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path)
    clock = Clock()
    fake = FakeGitHub(clock)
    http = HttpServer(host="127.0.0.1", port=0)
    github = GitHubComponent(
        api=GitHubApi(
            base_url="https://api.example.invalid",
            transport=httpx2.MockTransport(fake.handle),
        ),
        clock=clock,
        states=FlowStates(clock.monotonic),
    )
    http.add_routes(github.routes())
    app = App(config, [github, http])
    await app.start()
    try:
        async with aiohttp.ClientSession() as session:
            yield Rig(
                session,
                f"http://127.0.0.1:{http.port}",
                github,
                fake,
                clock,
                tmp_path,
            )
    finally:
        await app.stop()


def _secrets() -> list[str]:
    """Each value that no route, error or log may hold."""
    lines = [line for line in PEM.splitlines() if not line.startswith("-----")]
    return [
        CLIENT_ID,
        CLIENT_SECRET,
        WEBHOOK_SECRET,
        str(APP_ID),
        str(INSTALLATION_ID),
        *lines,
        *TOKENS,
    ]


def _holds_secret(text: str) -> list[str]:
    return [s for s in _secrets() if s in text]


# ------------------------------------------------------ manifest + URLs


def test_the_manifest_asks_for_contents_only_and_no_webhook() -> None:
    data = json.loads(manifest("hagent-x", "https://hagent.example/"))
    assert data["public"] is False
    assert data["default_permissions"] == {"contents": "write"}
    assert data["default_events"] == []
    assert data["hook_attributes"] == {
        "url": "https://hagent.example/",
        "active": False,
    }
    assert data["redirect_url"] == data["setup_url"] == "https://hagent.example/"
    assert data["url"] == "https://hagent.example/"
    assert data["setup_on_update"] is False
    assert data["request_oauth_on_install"] is False


def test_the_form_target_and_the_install_page() -> None:
    assert create_url("s1", None) == "https://github.com/settings/apps/new?state=s1"
    assert create_url("s1", "example-org") == (
        "https://github.com/organizations/example-org/settings/apps/new?state=s1"
    )
    assert install_url(SLUG) == f"https://github.com/apps/{SLUG}/installations/new"
    assert install_url(SLUG, "s2").endswith("/installations/new?state=s2")


@pytest.mark.parametrize(
    ("value", "origin", "expected"),
    [
        # Standalone: the UI origin and its base path.
        (
            "https://hagent.example/",
            "https://hagent.example",
            "https://hagent.example/",
        ),
        ("http://127.0.0.1:8099", "http://127.0.0.1:8099", "http://127.0.0.1:8099/"),
        # HA Ingress: the panel of HA on the HA origin.
        (
            "https://ha.example:8123/hassio/ingress/local_hagent",
            "https://ha.example:8123",
            "https://ha.example:8123/hassio/ingress/local_hagent",
        ),
        (
            "https://HA.example/app/local_hagent",
            "https://ha.example",
            "https://ha.example/app/local_hagent",
        ),
    ],
)
def test_the_return_address(value: str, origin: str, expected: str) -> None:
    assert return_address(value, origin) == expected


@pytest.mark.parametrize(
    ("value", "origin", "code"),
    [
        ("https://hagent.example/", None, "origin_required"),
        ("https://evil.example/", "https://hagent.example", "foreign_return_url"),
        ("http://hagent.example/", "https://hagent.example", "foreign_return_url"),
        ("https://hagent.example:444/", "https://hagent.example", "foreign_return_url"),
        (
            "https://hagent.example/?next=x",
            "https://hagent.example",
            "invalid_return_url",
        ),
        ("https://hagent.example/#x", "https://hagent.example", "invalid_return_url"),
        ("https://u@hagent.example/", "https://hagent.example", "invalid_return_url"),
        ("javascript:alert(1)", "https://hagent.example", "invalid_return_url"),
        ("https://hagent.example/a b", "https://hagent.example", "invalid_return_url"),
        (42, "https://hagent.example", "invalid_return_url"),
    ],
)
def test_a_bad_return_address_is_refused(
    value: object, origin: str | None, code: str
) -> None:
    with pytest.raises(FlowError) as err:
        return_address(value, origin)
    assert err.value.code == code


def test_a_state_is_one_time_and_expires() -> None:
    clock = Clock()
    states = FlowStates(clock.monotonic)
    one = states.new("create")
    assert len(one) >= 40
    assert states.take("create", one)
    assert not states.take("create", one)
    two = states.new("create")
    # A state of the other step is used up and fails.
    assert not states.take("install", two)
    assert not states.take("create", two)
    three = states.new("create")
    clock.mono += STATE_SECONDS
    assert not states.take("create", three)
    # A missing state never passes the create step.
    states.new("create")
    assert not states.take("create", None)


# ---------------------------------------------------------------- JWT


def test_the_jwt_is_rs256_with_the_client_id() -> None:
    now = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)
    token = app_jwt(CLIENT_ID, PEM, now)
    head, body, signature = token.split(".")

    def part(text: str) -> bytes:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))

    assert json.loads(part(head)) == {"alg": "RS256", "typ": "JWT"}
    claims = json.loads(part(body))
    assert claims["iss"] == CLIENT_ID
    assert claims["iat"] == int(now.timestamp()) - 60
    assert claims["exp"] - int(now.timestamp()) <= 600
    key = serialization.load_pem_private_key(PEM.encode(), None)
    assert isinstance(key, rsa.RSAPrivateKey)
    key.public_key().verify(
        part(signature),
        f"{head}.{body}".encode(),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )


# --------------------------------------------------------------- flow


async def test_the_full_flow_stores_the_app_write_only(rig: Rig) -> None:
    status, data = await rig.call("GET", "/api/github")
    assert status == 200
    assert data["connected"] is False
    status, data = await rig.call(
        "POST", "/api/github/connect", {"return_url": rig.base + "/"}
    )
    assert status == 200, data
    assert data["action"].startswith("https://github.com/settings/apps/new?state=")
    sent = json.loads(data["manifest"])
    assert sent["redirect_url"] == rig.base + "/"
    assert sent["name"].startswith("hagent-")
    assert rig.fake.requests == []
    state = parse_qs(urlsplit(data["action"]).query)["state"][0]
    status, data = await rig.call(
        "POST", "/api/github/created", {"code": "abc123", "state": state}
    )
    assert status == 200, data
    assert data["install_url"].startswith(
        f"https://github.com/apps/{SLUG}/installations/new?state="
    )
    assert data["github"]["connected"] is True
    assert data["github"]["installed"] is False
    [request] = rig.fake.requests
    assert request.method == "POST"
    assert request.url.path == "/app-manifests/abc123/conversions"
    assert "Authorization" not in request.headers
    # The store: mode 0600, no client secret, no webhook secret.
    path = rig.data_dir / GITHUB_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    text = path.read_text()
    assert CLIENT_SECRET not in text
    assert WEBHOOK_SECRET not in text
    assert rig.stored() == {
        "app_id": APP_ID,
        "slug": SLUG,
        "client_id": CLIENT_ID,
        "owner": "example-owner",
        "pem": PEM,
        "installation_id": None,
    }
    install_state = parse_qs(urlsplit(data["install_url"]).query)["state"][0]
    status, data = await rig.call(
        "POST",
        "/api/github/installed",
        {"installation_id": str(INSTALLATION_ID), "state": install_state},
    )
    assert status == 200, data
    assert data == {
        "connected": True,
        "slug": SLUG,
        "owner": "example-owner",
        "installed": True,
        "manage_url": f"https://github.com/apps/{SLUG}/installations/new",
        "app_url": f"https://github.com/apps/{SLUG}",
    }
    check = rig.fake.requests[-1]
    assert check.method == "GET"
    assert check.url.path == f"/app/installations/{INSTALLATION_ID}"
    assert check.headers["Authorization"].startswith("Bearer ")
    stored = rig.stored()
    assert stored is not None and stored["installation_id"] == INSTALLATION_ID
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


async def test_an_org_app_goes_to_the_org_page(rig: Rig) -> None:
    status, data = await rig.call(
        "POST",
        "/api/github/connect",
        {"return_url": rig.base + "/", "organization": "example-org"},
    )
    assert status == 200, data
    assert data["action"].startswith(
        "https://github.com/organizations/example-org/settings/apps/new?state="
    )
    status, data = await rig.call(
        "POST",
        "/api/github/connect",
        {"return_url": rig.base + "/", "organization": "bad/org"},
    )
    assert (status, data["error"]["code"]) == (400, "invalid_organization")


async def test_connect_needs_the_origin_of_the_request(rig: Rig) -> None:
    status, data = await rig.call(
        "POST", "/api/github/connect", {"return_url": rig.base + "/"}, origin=None
    )
    assert (status, data["error"]["code"]) == (403, "origin_required")
    status, data = await rig.call(
        "POST",
        "/api/github/connect",
        {"return_url": "https://evil.example/"},
    )
    assert (status, data["error"]["code"]) == (403, "foreign_return_url")


@pytest.mark.parametrize("case", ["wrong", "missing", "reused", "expired"])
async def test_a_bad_state_stores_nothing(rig: Rig, case: str) -> None:
    state = await rig.connect()
    if case == "reused":
        status, _data = await rig.call(
            "POST", "/api/github/created", {"code": "abc123", "state": state}
        )
        assert status == 200
        await rig.github.disconnect()
        rig.fake.requests.clear()
    body: dict[str, Any] = {"code": "abc123", "state": state}
    if case == "wrong":
        body["state"] = state[:-2] + "xx"
    elif case == "missing":
        del body["state"]
    elif case == "expired":
        rig.clock.mono += STATE_SECONDS + 1
    status, data = await rig.call("POST", "/api/github/created", body)
    assert (status, data["error"]["code"]) == (400, "bad_state")
    assert rig.fake.requests == []
    assert rig.stored() is None
    assert (await rig.call("GET", "/api/github"))[1]["connected"] is False


@pytest.mark.parametrize("failure", ["status", "permissions", "code"])
async def test_a_failed_conversion_stores_nothing(
    rig: Rig, failure: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    state = await rig.connect()
    code = "abc123"
    if failure == "status":
        rig.fake.conversion_status = 422
    elif failure == "permissions":
        rig.fake.permissions = {"contents": "write", "administration": "write"}
    else:
        code = "../../user"
    status, data = await rig.call(
        "POST", "/api/github/created", {"code": code, "state": state}
    )
    if failure == "code":
        # A bad code is a bad request: no GitHub call (review L1).
        assert (status, data["error"]["code"]) == (400, "bad_code")
        assert rig.fake.requests == []
    else:
        assert status == 502, data
    assert rig.stored() is None
    assert _holds_secret(json.dumps(data)) == []
    assert _holds_secret(caplog.text) == []
    # The state is used up: a second try with it fails.
    rig.fake.conversion_status = 201
    rig.fake.permissions = {"contents": "write", "metadata": "read"}
    status, data = await rig.call(
        "POST", "/api/github/created", {"code": "abc123", "state": state}
    )
    assert (status, data["error"]["code"]) == (400, "bad_state")
    assert rig.stored() is None


async def test_connect_twice_needs_a_disconnect(rig: Rig) -> None:
    await rig.created()
    status, data = await rig.call(
        "POST", "/api/github/connect", {"return_url": rig.base + "/"}
    )
    assert (status, data["error"]["code"]) == (409, "already_connected")


async def test_the_install_return_checks_state_and_app(rig: Rig) -> None:
    state = await rig.created()
    # A wrong state: nothing stored, no GitHub call.
    rig.fake.requests.clear()
    status, data = await rig.call(
        "POST",
        "/api/github/installed",
        {"installation_id": INSTALLATION_ID, "state": "not-the-state"},
    )
    assert (status, data["error"]["code"]) == (400, "bad_state")
    assert rig.fake.requests == []
    # The wrong state used up nothing else: the real one is still open,
    # but an installation of another App stores nothing.
    rig.fake.installation_app = APP_ID + 1
    status, data = await rig.call(
        "POST",
        "/api/github/installed",
        {"installation_id": INSTALLATION_ID, "state": state},
    )
    assert (status, data["error"]["code"]) == (400, "foreign_installation")
    stored = rig.stored()
    assert stored is not None and stored["installation_id"] is None
    # A failed check does not use up the state (review L3): the real
    # return still works, one time.
    rig.fake.installation_app = APP_ID
    status, data = await rig.call(
        "POST",
        "/api/github/installed",
        {"installation_id": INSTALLATION_ID, "state": state},
    )
    assert status == 200, data
    status, data = await rig.call(
        "POST",
        "/api/github/installed",
        {"installation_id": INSTALLATION_ID, "state": state},
    )
    assert (status, data["error"]["code"]) == (400, "bad_state")
    # GitHub may not pass the state on: a missing state uses up the open
    # install step of POST /api/github/install.
    status, data = await rig.call("POST", "/api/github/install")
    assert status == 200, data
    status, data = await rig.call(
        "POST", "/api/github/installed", {"installation_id": INSTALLATION_ID}
    )
    assert status == 200, data
    assert data["installed"] is True
    # With no open install step, a missing state fails.
    status, data = await rig.call(
        "POST", "/api/github/installed", {"installation_id": INSTALLATION_ID}
    )
    assert (status, data["error"]["code"]) == (400, "bad_state")


@pytest.mark.parametrize("failure", ["not_found", "foreign", "permissions"])
async def test_a_forged_install_return_leaves_the_install_step_open(
    rig: Rig, failure: str
) -> None:
    """A crafted link with an ``installation_id`` and no state (review L3)
    must not end the open install step of the operator."""
    await rig.created()
    forged: int = INSTALLATION_ID
    if failure == "not_found":
        forged = INSTALLATION_ID + 1  # GitHub answers 404
    elif failure == "foreign":
        rig.fake.installation_app = APP_ID + 1
    else:
        rig.fake.permissions = {"contents": "write", "administration": "write"}
    status, data = await rig.call(
        "POST", "/api/github/installed", {"installation_id": forged}
    )
    assert status in {400, 502}, data
    stored = rig.stored()
    assert stored is not None and stored["installation_id"] is None
    # The real return of GitHub, with no state, still finds the open step.
    rig.fake.installation_app = APP_ID
    rig.fake.permissions = {"contents": "write", "metadata": "read"}
    status, data = await rig.call(
        "POST", "/api/github/installed", {"installation_id": INSTALLATION_ID}
    )
    assert status == 200, data
    assert data["installed"] is True


@pytest.mark.parametrize("value", [None, 0, -1, "12a", True, 1.5])
async def test_a_bad_installation_id_stores_nothing(rig: Rig, value: Any) -> None:
    state = await rig.created()
    status, data = await rig.call(
        "POST", "/api/github/installed", {"installation_id": value, "state": state}
    )
    assert (status, data["error"]["code"]) == (400, "invalid_installation")
    stored = rig.stored()
    assert stored is not None and stored["installation_id"] is None


async def test_disconnect_removes_the_credentials(rig: Rig) -> None:
    await rig.installed()
    assert (rig.data_dir / GITHUB_FILE).exists()
    status, data = await rig.call("DELETE", "/api/github")
    assert status == 200
    assert data["connected"] is False
    assert not (rig.data_dir / GITHUB_FILE).exists()
    assert await rig.github.push_secret("agent") is None
    # A restart reads no credentials.
    assert rig.github.credentials() is None


async def test_no_route_or_log_holds_a_credential(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    bodies: list[str] = []
    state = await rig.connect()
    for method, path, body in [
        ("POST", "/api/github/created", {"code": "abc123", "state": state}),
        ("GET", "/api/github", None),
        ("POST", "/api/github/install", None),
        ("POST", "/api/github/installed", {"installation_id": INSTALLATION_ID}),
        ("GET", "/api/github", None),
        ("POST", "/api/github/installed", {"installation_id": 1, "state": "x"}),
        ("POST", "/api/github/created", {"code": "abc123", "state": "x"}),
    ]:
        _status, data = await rig.call(method, path, body)
        bodies.append(json.dumps(data))
    await rig.github.push_secret("agent")
    # A mint that fails: the error names the call and the status only.
    rig.clock.now += timedelta(hours=2)
    rig.fake.minted = len(TOKENS)
    with pytest.raises(GitHubError) as err:
        await rig.github.push_secret("agent")
    assert err.value.message == "the installation token: GitHub answered HTTP 500"
    assert _holds_secret(str(err.value)) == []
    for text in bodies:
        assert _holds_secret(text) == [], text
    assert _holds_secret(caplog.text) == []


# ------------------------------------------------------------- tokens


async def test_the_token_is_cached_until_five_minutes_before_its_end(
    rig: Rig,
) -> None:
    assert await rig.github.push_secret("a") is None
    await rig.installed()
    rig.fake.requests.clear()
    first = await rig.github.push_secret("a")
    assert first is not None
    assert (first.kind, first.user, first.value) == ("token", TOKEN_USER, TOKENS[0])
    assert TOKEN_USER == "x-access-token"
    [mint] = rig.fake.requests
    assert mint.method == "POST"
    assert mint.url.path == f"/app/installations/{INSTALLATION_ID}/access_tokens"
    assert mint.headers["Authorization"].startswith("Bearer ")
    # Within the life of the token: no new call.
    rig.clock.now += timedelta(minutes=54)
    again = await rig.github.push_secret("b")
    assert again is not None and again.value == TOKENS[0]
    assert len(rig.fake.requests) == 1
    # Five minutes before the end: a new token.
    rig.clock.now += timedelta(minutes=1, seconds=1)
    fresh = await rig.github.push_secret("a")
    assert fresh is not None and fresh.value == TOKENS[1]
    assert len(rig.fake.requests) == 2
    # A change of the connection drops the cached token.
    await rig.github.disconnect()
    assert await rig.github.push_secret("a") is None


async def test_the_redaction_gets_the_key_and_each_token(rig: Rig) -> None:
    assert rig.github.secret_values() == []
    await rig.installed()
    await rig.github.push_secret("a")
    rig.clock.now += timedelta(hours=1)
    await rig.github.push_secret("a")
    values = rig.github.secret_values()
    assert PEM.strip() in values
    for line in PEM.splitlines():
        if not line.startswith("-----"):
            assert line in values
    # Both tokens, in full: no length or pattern is assumed.
    assert TOKENS[0] in values
    assert TOKENS[1] in values
    # After a disconnect the tokens stay in the redaction for a while.
    await rig.github.disconnect()
    values = rig.github.secret_values()
    assert TOKENS[1] in values
    assert PEM.strip() not in values


async def test_the_app_reads_the_stored_credentials_at_start(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    clock = Clock()
    fake = FakeGitHub(clock)
    api = GitHubApi(
        base_url="https://api.example.invalid",
        transport=httpx2.MockTransport(fake.handle),
    )
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path)
    (tmp_path / GITHUB_FILE).write_text(
        json.dumps(
            {
                "app_id": APP_ID,
                "slug": SLUG,
                "client_id": CLIENT_ID,
                "owner": None,
                "pem": PEM,
                "installation_id": INSTALLATION_ID,
            }
        )
    )
    github = GitHubComponent(api=api, clock=clock)
    app = App(config, [github])
    await app.start()
    try:
        secret = await github.push_secret("a")
        assert secret is not None and secret.value == TOKENS[0]
        assert github.state()["installed"] is True
    finally:
        await app.stop()


# ------------------------------------------- review fixes (TASK-66.11.1)


async def test_a_disconnect_during_the_install_check_stays(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review L2: the operator disconnects while the install check is in
    flight. The return then stores nothing, and the key stays removed."""
    state = await rig.created()
    api = rig.github.api
    real = api.installation
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(jwt: str, installation_id: int) -> Installation:
        entered.set()
        await release.wait()
        return await real(jwt, installation_id)

    monkeypatch.setattr(api, "installation", slow)
    task = asyncio.create_task(
        rig.call(
            "POST",
            "/api/github/installed",
            {"installation_id": INSTALLATION_ID, "state": state},
        )
    )
    await entered.wait()
    status, data = await rig.call("DELETE", "/api/github")
    assert (status, data["connected"]) == (200, False)
    release.set()
    status, data = await task
    assert (status, data["error"]["code"]) == (409, "connection_changed")
    assert rig.stored() is None
    assert rig.github.credentials() is None
    assert (await rig.call("GET", "/api/github"))[1]["connected"] is False


async def test_a_disconnect_during_the_conversion_stays(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review L2: a disconnect during the code exchange. Nothing is
    stored."""
    state = await rig.connect()
    api = rig.github.api
    real = api.convert
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(code: str) -> Conversion:
        entered.set()
        await release.wait()
        return await real(code)

    monkeypatch.setattr(api, "convert", slow)
    task = asyncio.create_task(rig.github.created("abc123", state))
    await entered.wait()
    await rig.github.disconnect()
    release.set()
    with pytest.raises(FlowError) as err:
        await task
    assert err.value.code == "connection_changed"
    assert rig.stored() is None
    assert rig.github.credentials() is None


async def test_two_conversions_store_one_app(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review N4: two open create steps return at the same time. One
    stores its App, the other stores nothing."""
    first, second = await rig.connect(), await rig.connect()
    api = rig.github.api
    real = api.convert
    both = asyncio.Barrier(2)

    async def together(code: str) -> Conversion:
        await both.wait()
        return await real(code)

    monkeypatch.setattr(api, "convert", together)
    results = await asyncio.gather(
        rig.github.created("abc123", first),
        rig.github.created("abc123", second),
        return_exceptions=True,
    )
    errors = [r for r in results if isinstance(r, FlowError)]
    assert [e.code for e in errors] == ["connection_changed"]
    assert rig.stored() is not None


async def test_the_token_asks_for_contents_write_and_the_remote_repo(
    rig: Rig,
) -> None:
    """Review L4: the token request narrows the permissions, and the
    repository when the agent has a GitHub remote. Each narrowing has its
    own cached token."""
    await rig.installed()
    remotes = {
        "a": RemoteConfig("https://github.com/example-owner/heating.git", True),
        "c": RemoteConfig("https://github.com/example-owner/lights", True),
    }
    rig.github.remote = remotes.get
    rig.fake.requests.clear()
    secret = await rig.github.push_secret("a")
    assert secret is not None and secret.value == TOKENS[0]
    [mint] = rig.fake.requests
    assert json.loads(mint.content) == {
        "permissions": {"contents": "write"},
        "repositories": ["heating"],
    }
    # An agent with no remote: no repository narrowing, a new token.
    other = await rig.github.push_secret("b")
    assert other is not None and other.value == TOKENS[1]
    assert json.loads(rig.fake.requests[-1].content) == {
        "permissions": {"contents": "write"}
    }
    # Another repository: a new token. The same one: the cached token.
    lights = await rig.github.push_secret("c")
    assert lights is not None and lights.value == TOKENS[2]
    again = await rig.github.push_secret("a")
    assert again is not None and again.value == TOKENS[0]
    assert len(rig.fake.requests) == 3
    assert set(TOKENS[:3]) <= set(rig.github.secret_values())


@pytest.mark.parametrize(
    "permissions",
    [{"contents": "write", "administration": "write"}, None],
)
async def test_a_token_with_extra_permissions_is_refused(
    rig: Rig, permissions: dict[str, str] | None
) -> None:
    """Review L4: the app checks the permissions of the token answer. No
    answer field counts as unknown, so the token is refused too."""
    await rig.installed()
    if permissions is None:
        rig.fake.token_permissions = None  # type: ignore[assignment]
    else:
        rig.fake.token_permissions = permissions
    with pytest.raises(GitHubError) as err:
        await rig.github.push_secret("a")
    assert err.value.code == "github_permissions"
    assert _holds_secret(str(err.value)) == []


def test_the_store_syncs_the_file_before_the_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review N1: the key is on disk before the rename."""
    synced: list[int] = []
    real = os.fsync

    def record(fd: int) -> None:
        synced.append(fd)
        real(fd)

    monkeypatch.setattr(os, "fsync", record)
    store = CredentialStore(tmp_path)
    store.save(GitHubCredentials(APP_ID, SLUG, CLIENT_ID, None, PEM))
    assert len(synced) >= 1
    assert store.load() is not None


async def test_the_token_of_a_machine_mirror_covers_one_repository(
    rig: Rig,
) -> None:
    """TASK-241.7: the push secret of the mirror of a machine repository
    names exactly the repository of its remote. A URL with no repository
    name gets no token for each repository of the installation."""
    await rig.installed()
    rig.fake.requests.clear()
    secret = await rig.github.push_secret_for(
        "https://github.com/example-owner/climate-agent.git"
    )
    assert secret is not None and secret.value == TOKENS[0]
    [mint] = rig.fake.requests
    assert json.loads(mint.content) == {
        "permissions": {"contents": "write"},
        "repositories": ["climate-agent"],
    }
    with pytest.raises(GitHubError) as err:
        await rig.github.push_secret_for("https://example.com/owner/repo")
    assert err.value.code == "bad_remote"
    assert len(rig.fake.requests) == 1
