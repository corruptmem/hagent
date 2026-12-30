"""The source-address guard and the UI files (design section 6.1)."""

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
from hagent_app.ingress import IngressGuard
from hagent_app.ingress.client import (
    Clients,
    address_allowed,
    client_of,
    parse_networks,
)
from hagent_app.ingress.ui import inject_base
from helpers.fake_ha import TOKEN, FakeHA
from multidict import CIMultiDict
from yarl import URL

INDEX = (
    '<!doctype html><html lang="en"><head><meta charset="UTF-8">'
    '<script type="module" src="./assets/index-abc.js"></script></head>'
    '<body><div id="root"></div></body></html>'
)
ALLOWED = {"ingress": {"allowed_addresses": ["192.0.2.10"]}}


def _config(fake_ha: FakeHA, data_dir: Path, **ingress: Any) -> Config:
    return Config(
        ha_url=fake_ha.url,
        ha_token=fake_ha.token,
        data_dir=data_dir,
        port=0,
        options={"ingress": ingress} if ingress else {},
    )


def _ui_dir(tmp_path: Path) -> Path:
    ui = tmp_path / "ui"
    (ui / "assets").mkdir(parents=True)
    (ui / "index.html").write_text(INDEX, encoding="utf-8")
    (ui / "assets" / "index-abc.js").write_text("console.log(1)", encoding="utf-8")
    (ui / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    (ui / "sw.js").write_text("// worker", encoding="utf-8")
    (ui / "manifest.webmanifest").write_text("{}", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("secret", encoding="utf-8")
    return ui


def _request(remote: str, *forwarded: str, **other: str) -> web.Request:
    transport = MagicMock()
    transport.get_extra_info.side_effect = lambda name, default=None: (
        (remote, 40000) if name == "peername" else default
    )
    headers = CIMultiDict[str]([("X-Forwarded-For", value) for value in forwarded])
    headers.extend({name.replace("_", "-"): value for name, value in other.items()})
    return make_mocked_request(
        "GET", "/api/agents", headers=headers, transport=transport
    )


async def _ok(_request: web.Request) -> web.Response:
    return web.json_response({"ok": True})


class _Ctx:
    def __init__(self, options: dict[str, Any]) -> None:
        self.config = Config(
            ha_url="ws://x", ha_token=TOKEN, data_dir=Path(), options=options
        )


# ------------------------------------------------------------- the guard


@pytest.mark.parametrize(
    ("remote", "allowed"),
    [
        ("192.0.2.10", True),
        ("::ffff:192.0.2.10", True),
        ("192.0.2.11", False),
        ("172.30.32.2", False),
        ("127.0.0.1", False),
        ("::1", False),
        ("", False),
        ("not-an-ip", False),
    ],
)
async def test_guard_allows_only_the_listed_addresses(
    remote: str, allowed: bool
) -> None:
    guard = IngressGuard()
    await guard.start(_Ctx(ALLOWED))  # type: ignore[arg-type]
    request = _request(remote)
    if allowed:
        response = await guard.middleware(request, _ok)
        assert response.status == 200
    else:
        with pytest.raises(Exception) as info:
            await guard.middleware(request, _ok)
        assert getattr(info.value, "status", None) == 403


@pytest.mark.parametrize("remote", ["172.30.32.2", "127.0.0.1", "192.0.2.10"])
async def test_guard_allows_nobody_by_default(remote: str) -> None:
    guard = IngressGuard()
    await guard.start(_Ctx({}))  # type: ignore[arg-type]
    with pytest.raises(Exception) as info:
        await guard.middleware(_request(remote), _ok)
    assert getattr(info.value, "status", None) == 403


async def test_guard_refuses_everything_before_start_and_after_stop() -> None:
    guard = IngressGuard()
    with pytest.raises(Exception) as info:
        await guard.middleware(_request("192.0.2.10"), _ok)
    assert getattr(info.value, "status", None) == 503
    await guard.start(_Ctx(ALLOWED))  # type: ignore[arg-type]
    await guard.stop()
    with pytest.raises(Exception) as info:
        await guard.middleware(_request("192.0.2.10"), _ok)
    assert getattr(info.value, "status", None) == 503


async def test_guard_override_accepts_networks() -> None:
    guard = IngressGuard()
    ctx = _Ctx({"ingress": {"allowed_addresses": ["127.0.0.0/8", "::1"]}})
    await guard.start(ctx)  # type: ignore[arg-type]
    for remote in ("127.0.0.1", "127.1.2.3", "::1"):
        assert (await guard.middleware(_request(remote), _ok)).status == 200
    with pytest.raises(Exception) as info:
        await guard.middleware(_request("172.30.32.2"), _ok)
    assert getattr(info.value, "status", None) == 403


def test_bad_allowed_addresses_stop_the_start() -> None:
    with pytest.raises(ConfigError):
        parse_networks(["172.30.32.300"])
    with pytest.raises(ConfigError):
        parse_networks("172.30.32.2")
    assert not address_allowed("fe80::1%eth0", parse_networks(["172.30.32.2"]))


async def test_guard_exempt_prefix() -> None:
    guard = IngressGuard(exempt_prefixes=["/link"])
    await guard.start(_Ctx({}))  # type: ignore[arg-type]
    transport = MagicMock()
    transport.get_extra_info.side_effect = lambda name, default=None: (
        ("10.0.0.5", 1) if name == "peername" else default
    )
    request = make_mocked_request("GET", "/link/ws", transport=transport)
    assert (await guard.middleware(request, _ok)).status == 200
    request = make_mocked_request("GET", "/linkx", transport=transport)
    with pytest.raises(Exception) as info:
        await guard.middleware(request, _ok)
    assert getattr(info.value, "status", None) == 403
    # Review L1: the guard matches the raw path; an encoded separator is
    # never exempt, also below an exempt prefix.
    for path in ("/link%2Fws", "/link/a%2f..%2fb", "/link%5Cws"):
        request = make_mocked_request("GET", path, transport=transport)
        with pytest.raises(Exception) as info:
            await guard.middleware(request, _ok)
        assert getattr(info.value, "status", None) == 403, path


async def test_default_app_refuses_local_clients(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """With the default options, a client on 127.0.0.1 gets nothing."""
    components = default_components()
    app = App(_config(fake_ha, tmp_path), components)
    await app.start()
    try:
        http = components[-1]
        assert isinstance(http, HttpServer)
        base = f"http://127.0.0.1:{http.port}"
        async with aiohttp.ClientSession() as session:
            for path in ("/api/agents", "/api/ha/catalog", "/", "/agents/x"):
                async with session.get(base + path) as resp:
                    assert resp.status == 403, path
                    body = await resp.json()
                    assert body["error"]["code"] == "forbidden"
            async with session.post(
                base + "/api/agents", json={"definition": {}}
            ) as resp:
                assert resp.status == 403
            with pytest.raises(aiohttp.WSServerHandshakeError) as info:
                await session.ws_connect(base + "/api/events")
            assert info.value.status == 403
    finally:
        await app.stop()


# ------------------------------------------- the trusted proxies (TASK-293.13)

PROXY = "192.0.2.10"
PERSON = "198.51.100.7"


@pytest.mark.parametrize(
    ("proxies", "remote", "forwarded", "client"),
    [
        # A peer that is no trusted proxy speaks only for itself.
        ([], PROXY, [PERSON], PROXY),
        ([PROXY], "192.0.2.11", [PERSON], "192.0.2.11"),
        # A trusted proxy names the client. With no header, it is the client.
        ([PROXY], PROXY, [PERSON], PERSON),
        ([PROXY], f"::ffff:{PROXY}", [PERSON], PERSON),
        ([PROXY], PROXY, [], PROXY),
        # The client wrote the start of the list.
        ([PROXY], PROXY, [f"127.0.0.1, {PERSON}"], PERSON),
        ([PROXY], PROXY, ["127.0.0.1", PERSON], PERSON),
        ([PROXY], PROXY, [f"not an address, {PERSON}"], PERSON),
        # A chain of two trusted proxies.
        (["192.0.2.0/24"], PROXY, [f"{PERSON}, 192.0.2.20"], PERSON),
        (["192.0.2.0/24"], PROXY, ["192.0.2.30, 192.0.2.20"], "192.0.2.30"),
        # One form for each address.
        ([PROXY], PROXY, [f"::ffff:{PERSON}"], PERSON),
        ([PROXY], PROXY, ["2001:DB8:0::1"], "2001:db8::1"),
        # No address at the place of the client: nobody.
        ([PROXY], PROXY, ["unknown"], None),
        ([PROXY], PROXY, [f"{PERSON}, "], None),
        ([PROXY], PROXY, [""], None),
    ],
)
def test_only_a_trusted_proxy_names_the_client(
    proxies: list[str], remote: str, forwarded: list[str], client: str | None
) -> None:
    clients = Clients(parse_networks(proxies))
    assert clients.address(_request(remote, *forwarded)) == client


async def test_the_guard_checks_the_client_behind_a_trusted_proxy(
    caplog: pytest.LogCaptureFixture,
) -> None:
    guard = IngressGuard()
    options = {"allowed_addresses": [PERSON], "trusted_proxies": [PROXY]}
    await guard.start(_Ctx({"ingress": options}))  # type: ignore[arg-type]

    async def seen(request: web.Request) -> web.Response:
        return web.json_response(client_of(request))

    response = await guard.middleware(_request(PROXY, PERSON), seen)
    assert isinstance(response, web.Response)
    assert response.text == f'"{PERSON}"'
    refused = [
        # The address of the proxy itself opens nothing.
        (PROXY, _request(PROXY)),
        ("198.51.100.8", _request(PROXY, "198.51.100.8")),
        ("192.0.2.11", _request("192.0.2.11", PERSON)),
        # The app reads one header only.
        (PROXY, _request(PROXY, Forwarded=f"for={PERSON}", X_Real_IP=PERSON)),
    ]
    for address, request in refused:
        caplog.clear()
        with pytest.raises(ApiError) as info:
            await guard.middleware(request, _ok)
        assert info.value.status == 403
        assert f"refused a connection from {address}" in caplog.text
    caplog.clear()
    with pytest.raises(ApiError):
        await guard.middleware(_request(PROXY, "x\u2028evil"), _ok)
    assert "evil" not in caplog.text
    assert "gave no valid client address" in caplog.text


async def test_with_no_proxy_option_the_header_has_no_effect() -> None:
    guard = IngressGuard()
    await guard.start(_Ctx(ALLOWED))  # type: ignore[arg-type]
    # The proxy of an install from before the option goes on.
    assert (await guard.middleware(_request(PROXY, PERSON), _ok)).status == 200
    with pytest.raises(ApiError):
        await guard.middleware(_request("192.0.2.11", PROXY), _ok)


@pytest.mark.parametrize("value", ["192.0.2.10", ["x"], ["0.0.0.0/0"], ["::/0"]])
async def test_a_bad_proxy_option_stops_the_start(value: Any) -> None:
    guard = IngressGuard()
    ctx = _Ctx({"ingress": {"trusted_proxies": value}})
    with pytest.raises(ConfigError, match=r"ingress\.trusted_proxies"):
        await guard.start(ctx)  # type: ignore[arg-type]


# ----------------------------------------------------------- the UI files


def test_inject_base_puts_base_first_in_head() -> None:
    assert '<head><base href="/"><meta' in inject_base(INDEX)
    assert inject_base("<p>x</p>").startswith('<base href="/">')


@pytest.fixture
async def ui_server(fake_ha: FakeHA, tmp_path: Path) -> Any:
    components = default_components()
    config = _config(
        fake_ha,
        tmp_path / "data",
        allowed_addresses=["127.0.0.1"],
        ui_dir=str(_ui_dir(tmp_path)),
    )
    app = App(config, components)
    await app.start()
    http = components[-1]
    assert isinstance(http, HttpServer)
    try:
        yield f"http://127.0.0.1:{http.port}"
    finally:
        await app.stop()


async def test_ui_loads_with_the_base_element(ui_server: str) -> None:
    # The app takes no base path from a client.
    headers = {"X-Ingress-Path": "/other"}
    async with aiohttp.ClientSession() as session:
        for path in ("/", "/agents", "/agents/0123/versions"):
            async with session.get(ui_server + path, headers=headers) as resp:
                assert resp.status == 200, path
                assert resp.content_type == "text/html"
                text = await resp.text()
                assert '<base href="/">' in text
                # Vite builds with base "./": every asset URL is relative.
                assert 'src="./assets/index-abc.js"' in text
                assert 'src="/' not in text
        async with session.get(ui_server + "/index.html", headers=headers) as resp:
            assert '<base href="/">' in await resp.text()
        async with session.get(ui_server + "/assets/index-abc.js") as resp:
            assert resp.status == 200
            assert await resp.text() == "console.log(1)"
            assert "immutable" in resp.headers["Cache-Control"]
        async with session.get(ui_server + "/favicon.svg") as resp:
            assert resp.status == 200
        async with session.get(ui_server + "/") as resp:
            assert '<base href="/">' in await resp.text()


async def test_the_files_of_the_web_app_are_never_old(ui_server: str) -> None:
    """TASK-267.3: these names are the same in each version, so an upgrade
    must reach the browser."""
    types = {
        "/sw.js": "text/javascript",
        "/manifest.webmanifest": "application/manifest+json",
        "/": "text/html",
    }
    async with aiohttp.ClientSession() as session:
        for path, content_type in types.items():
            async with session.get(ui_server + path) as resp:
                assert resp.status == 200, path
                assert resp.content_type == content_type, path
                assert resp.headers["Cache-Control"] == "no-cache", path


async def test_only_the_own_origin_can_frame_the_ui_and_the_api(ui_server: str) -> None:
    """TASK-292.15: also a file, an error and an unknown path. The policy has
    nothing else, so the UI can still show the frames of the agent origins."""
    async with aiohttp.ClientSession() as session:
        for path, status in {
            "/": 200,
            "/agents/0123": 200,
            "/assets/index-abc.js": 200,
            "/assets/missing.js": 404,
            "/api/session": 200,
            "/api/agents": 200,
            "/api/missing": 404,
        }.items():
            async with session.get(ui_server + path) as resp:
                assert resp.status == status, path
                assert resp.headers.getall("Content-Security-Policy") == [
                    "frame-ancestors 'self'"
                ], path


async def test_ui_refuses_missing_files_and_traversal(ui_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        async with session.get(ui_server + "/assets/missing.js") as resp:
            assert resp.status == 404
            assert (await resp.json())["error"]["code"] == "not_found"
        for path in (
            "/../secret.txt",
            "/assets/../../secret.txt",
            "/%2e%2e/secret.txt",
            "/assets/%2e%2e/%2e%2e/secret.txt",
            "/..%5csecret.txt",
        ):
            async with session.get(URL(ui_server + path, encoded=True)) as resp:
                assert await resp.text() != "secret", path
                assert resp.status in {200, 404}, path


async def test_api_paths_never_fall_back_to_the_ui(ui_server: str) -> None:
    async with aiohttp.ClientSession() as session:
        for path in ("/api", "/api/", "/api/missing", "/api/agents/x/y"):
            async with session.get(ui_server + path) as resp:
                assert resp.status == 404, path
                assert (await resp.json())["error"]["code"] == "not_found"


async def test_ui_without_build_shows_a_message(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    components = default_components()
    config = _config(
        fake_ha,
        tmp_path,
        allowed_addresses=["127.0.0.1"],
        ui_dir=str(tmp_path / "missing"),
    )
    app = App(config, components)
    await app.start()
    try:
        http = components[-1]
        assert isinstance(http, HttpServer)
        async with (
            aiohttp.ClientSession() as session,
            session.get(f"http://127.0.0.1:{http.port}/") as resp,
        ):
            assert resp.status == 200
            assert "not built" in await resp.text()
    finally:
        await app.stop()
