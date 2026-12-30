"""The Origin and Host check of the management API (TASK-210.5, review
S1 and S2).

- The check runs with or without the machine harness (S1).
- The ``Host`` must be a UI host: loopback, ``link.host`` or an origin in
  ``ingress.ui_origins``. A rebound host name gets 403 also for a GET (S2).
- An ``Origin`` must match the ``Host`` with its port, so a sandbox origin
  on the same host gets 403.
- A change needs ``Origin`` or ``X-Hagent-UI: 1``.
- No peer address skips the check.
- The integration link path is exempt. The guard refuses each request
  before it starts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from hagent_app.app import App, default_components
from hagent_app.config import Config, ConfigError
from hagent_app.http import HttpServer
from hagent_app.http.errors import ApiError
from hagent_app.ingress.origin import OriginGuard
from hagent_app.link.component import LinkComponent
from hagent_app.login.component import LOGIN_PATH
from helpers.fake_ha import TOKEN, FakeHA

LAN = "192.0.2.10"


class _Ctx:
    def __init__(self, options: dict[str, Any]) -> None:
        self.config = Config(
            ha_url="ws://x", ha_token=TOKEN, data_dir=Path(), port=8099, options=options
        )


def _request(
    method: str,
    path: str = "/api/agents",
    *,
    remote: str = LAN,
    headers: dict[str, str] | None = None,
) -> web.Request:
    transport = MagicMock()
    transport.get_extra_info.side_effect = lambda name, default=None: (
        (remote, 40000) if name == "peername" else default
    )
    return make_mocked_request(method, path, headers=headers or {}, transport=transport)


async def _ok(_request: web.Request) -> web.Response:
    return web.json_response({"ok": True})


async def _guard(options: dict[str, Any]) -> OriginGuard:
    guard = OriginGuard(
        exempt_paths=LinkComponent.exempt_paths, own_scheme_paths=(LOGIN_PATH,)
    )
    await guard.start(_Ctx(options))  # type: ignore[arg-type]
    return guard


async def _code(guard: OriginGuard, request: web.Request) -> str | None:
    """The error code of the guard, or None when it passes the request."""
    try:
        await guard.middleware(request, _ok)
    except ApiError as err:
        return err.code
    return None


STANDALONE = {"link": {"host": "hagent.example.lan"}}


@pytest.mark.parametrize(
    ("method", "headers", "code"),
    [
        # The UI on link.host, with the app port and with port 80.
        ("GET", {"Host": "hagent.example.lan:8099"}, None),
        ("GET", {"Host": "HAGENT.example.lan"}, None),
        (
            "POST",
            {
                "Host": "hagent.example.lan:8099",
                "Origin": "http://hagent.example.lan:8099",
            },
            None,
        ),
        ("POST", {"Host": "hagent.example.lan:8099", "X-Hagent-UI": "1"}, None),
        # Loopback on any port (a dev server, an SSH tunnel).
        ("POST", {"Host": "localhost:5173", "Origin": "http://localhost:5173"}, None),
        ("GET", {"Host": "127.0.0.1:18001"}, None),
        ("GET", {"Host": "[::1]:8099"}, None),
        # DNS rebinding: the Host is the name of the attacker, GET included.
        ("GET", {"Host": "evil.example:8099"}, "foreign_host"),
        (
            "POST",
            {"Host": "evil.example:8099", "Origin": "http://evil.example:8099"},
            "foreign_host",
        ),
        # Another port of the UI host: a sandbox origin.
        ("GET", {"Host": "hagent.example.lan:18000"}, "foreign_host"),
        (
            "GET",
            {
                "Host": "hagent.example.lan:8099",
                "Origin": "http://hagent.example.lan:18000",
            },
            "foreign_origin",
        ),
        (
            "POST",
            {"Host": "localhost:8099", "Origin": "http://localhost:18000"},
            "foreign_origin",
        ),
        # A cross-site request from a page of another site.
        (
            "POST",
            {"Host": "hagent.example.lan:8099", "Origin": "https://evil.example"},
            "foreign_origin",
        ),
        (
            "GET",
            {"Host": "hagent.example.lan:8099", "Origin": "null"},
            "foreign_origin",
        ),
        # A change with neither Origin nor X-Hagent-UI.
        ("POST", {"Host": "hagent.example.lan:8099"}, "origin_required"),
        ("DELETE", {"Host": "hagent.example.lan:8099"}, "origin_required"),
        # No Host at all.
        ("GET", {}, "foreign_host"),
    ],
)
async def test_the_guard_checks_host_and_origin(
    method: str, headers: dict[str, str], code: str | None
) -> None:
    guard = await _guard(STANDALONE)
    assert await _code(guard, _request(method, headers=headers)) == code


async def test_ui_origins_add_hosts() -> None:
    guard = await _guard(
        {"ingress": {"ui_origins": ["http://hagent.lan", "https://h.example:8443"]}}
    )
    for host in ("hagent.lan", "h.example:8443"):
        assert await _code(guard, _request("GET", headers={"Host": host})) is None
    origin = {"Host": "h.example:8443", "Origin": "https://h.example:8443"}
    assert await _code(guard, _request("POST", headers=origin)) is None
    # Without link.host only loopback and the listed origins pass.
    for host in ("hagent.lan:8099", "h.example"):
        assert await _code(guard, _request("GET", headers={"Host": host})) == (
            "foreign_host"
        )


@pytest.mark.parametrize(
    ("host", "scheme", "code"),
    [
        # A TLS proxy serves this host: a page on plain HTTP is another origin.
        ("h.example:8443", "https", None),
        ("h.example:8443", "http", "foreign_origin"),
        ("h.example", "https", None),
        ("h.example", "http", "foreign_origin"),
        ("H.example", "http", "foreign_origin"),
        # The option names both.
        ("both.example", "https", None),
        ("both.example", "http", None),
        # The app does not know the scheme of a proxy in front of these.
        ("hagent.lan", "http", None),
        ("hagent.lan", "https", None),
        ("link.example:8099", "http", None),
        ("link.example:8099", "https", None),
        ("localhost:5173", "http", None),
        ("localhost:5173", "https", None),
        # The exact origin says more than ``link.host``.
        ("link.example", "https", None),
        ("link.example", "http", "foreign_origin"),
    ],
)
async def test_the_scheme_of_the_origin_counts(
    host: str, scheme: str, code: str | None
) -> None:
    """TASK-292.32."""
    origins = [
        "https://h.example:8443",
        "https://h.example",
        "https://both.example",
        "http://both.example:80",
        "http://hagent.lan",
        "https://link.example",
    ]
    options = {"ingress": {"ui_origins": origins}, "link": {"host": "link.example"}}
    guard = await _guard(options)
    headers = {"Host": host, "Origin": f"{scheme}://{host}"}
    for method in ("GET", "POST"):
        assert await _code(guard, _request(method, headers=headers)) == code
    # The login answers a wrong scheme itself, with the address of the UI.
    login = _request("POST", "/api/login", headers=headers)
    assert await _code(guard, login) is None
    headers["Origin"] = f"{scheme}://evil.example"
    login = _request("POST", "/api/login", headers=headers)
    assert await _code(guard, login) == "foreign_origin"


@pytest.mark.parametrize(
    "value",
    ["hagent.lan", "ftp://hagent.lan", "http://hagent.lan/ui", "http://u@h.lan"],
)
async def test_a_bad_ui_origin_stops_the_start(value: str) -> None:
    with pytest.raises(ConfigError):
        await _guard({"ingress": {"ui_origins": [value]}})
    with pytest.raises(ConfigError):
        await _guard({"ingress": {"ui_origins": "http://hagent.lan"}})


async def test_an_ipv6_link_host_is_a_ui_host() -> None:
    guard = await _guard({"link": {"host": "2001:db8::5"}})
    host = {"Host": "[2001:db8::5]:8099"}
    assert await _code(guard, _request("GET", headers=host)) is None


@pytest.mark.parametrize("remote", ["172.30.32.2", "::ffff:172.30.32.2", "127.0.0.1"])
async def test_no_peer_address_skips_the_check(remote: str) -> None:
    """Also not 172.30.32.2: the HA Supervisor had an exemption before
    TASK-255.6."""
    guard = await _guard(STANDALONE)
    headers = {"Host": "evil.example:8099"}
    request = _request("GET", remote=remote, headers=headers)
    assert await _code(guard, request) == "foreign_host"


async def test_the_link_path_and_ui_files_are_exempt() -> None:
    guard = await _guard(STANDALONE)
    foreign = {"Host": "ha-core.lan:8099"}
    assert await _code(guard, _request("GET", "/api/link/ws", headers=foreign)) is None
    assert await _code(guard, _request("GET", "/agents/x", headers=foreign)) is None
    # Only the exact link path.
    request = _request("GET", "/api/link/ws/x", headers=foreign)
    assert await _code(guard, request) == "foreign_host"
    request = _request("GET", "/api%2Flink%2Fws", headers=foreign)
    assert await _code(guard, request) == "foreign_host"


async def test_the_guard_refuses_each_request_before_start_and_after_stop() -> None:
    guard = OriginGuard()
    host = {"Host": "localhost:8099"}
    assert await _code(guard, _request("GET", headers=host)) == "not_ready"
    await guard.start(_Ctx({}))  # type: ignore[arg-type]
    assert await _code(guard, _request("GET", headers=host)) is None
    await guard.stop()
    assert await _code(guard, _request("GET", headers=host)) == "not_ready"


async def test_the_default_app_checks_origins_without_the_machine_harness(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """S1: the check is part of the app, not of the machine
    harness. Here the machine harness is not available."""
    config = Config(
        ha_url=fake_ha.url,
        ha_token=fake_ha.token,
        data_dir=tmp_path,
        port=0,
        options={"ingress": {"allowed_addresses": ["127.0.0.1"]}},
    )
    components = default_components()
    app = App(config, components)
    await app.start()
    try:
        http = components[-1]
        assert isinstance(http, HttpServer)
        base = f"http://127.0.0.1:{http.port}"
        async with aiohttp.ClientSession() as session:
            async with session.get(base + "/api/agents") as resp:
                assert resp.status == 200
            # A page of another site posts a simple request.
            async with session.post(
                base + "/api/agents",
                data='{"definition": {}}',
                headers={"Content-Type": "text/plain", "Origin": "http://evil.test"},
            ) as resp:
                assert resp.status == 403
                assert (await resp.json())["error"]["code"] == "foreign_origin"
            # A rebound host name.
            async with session.get(
                base + "/api/agents", headers={"Host": "evil.test"}
            ) as resp:
                assert resp.status == 403
                assert (await resp.json())["error"]["code"] == "foreign_host"
            # The event WebSocket from another site.
            with pytest.raises(aiohttp.WSServerHandshakeError) as info:
                await session.ws_connect(
                    base + "/api/events", headers={"Origin": "http://evil.test"}
                )
            assert info.value.status == 403
    finally:
        await app.stop()
