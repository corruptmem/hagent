"""TASK-290: the REST client for the configuration items of HA."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from hagent_app.ha import config_api
from hagent_app.ha.config_api import (
    ConfigApiError,
    ConfigRefusedError,
    HAConfigApi,
    valid_id,
)
from helpers.fake_ha import FakeHA

ITEM = {"alias": "Night", "triggers": [], "actions": []}


@pytest.fixture
async def ha() -> AsyncIterator[FakeHA]:
    async with FakeHA() as fake:
        yield fake


async def test_read_write_and_delete(ha: FakeHA) -> None:
    api = HAConfigApi(ha.url, ha.token)
    assert await api.get("automation", "1") is None
    await api.put("automation", "1", {**ITEM, "id": "other"})
    # An ID in the body would win over the ID of the URL.
    assert ha.config_calls[-1] == ("POST", "1", ITEM)
    assert await api.get("automation", "1") == {"id": "1", **ITEM}
    await api.delete("automation", "1")
    assert ha.automations == {}
    with pytest.raises(ConfigRefusedError, match="Resource not found"):
        await api.delete("automation", "1")


async def test_ha_refuses_the_item(ha: FakeHA) -> None:
    api = HAConfigApi(ha.url, ha.token)
    with pytest.raises(ConfigRefusedError, match="Message malformed"):
        await api.put("automation", "1", {**ITEM, "mode": "fast"})


@pytest.mark.parametrize("ident", ["", ".", "..", "a/b", "a\\b", "a\nb", "{x}"])
async def test_an_id_that_changes_the_path_never_reaches_ha(
    ha: FakeHA, ident: str
) -> None:
    assert not valid_id(ident)
    api = HAConfigApi(ha.url, ha.token)
    for call in (
        api.get("automation", ident),
        api.put("automation", ident, ITEM),
        api.delete("automation", ident),
        api.get("script", "1"),
    ):
        with pytest.raises(ConfigApiError):
            await call
    assert ha.config_calls == []


async def test_an_odd_id_is_one_path_segment(ha: FakeHA) -> None:
    api = HAConfigApi(ha.url, ha.token)
    await api.put("automation", "a b?c=1#%2e", ITEM)
    assert list(ha.automations) == ["a b?c=1#%2e"]


async def _served(handler: object) -> TestServer:
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)  # type: ignore[arg-type]
    server = TestServer(app)
    await server.start_server()
    return server


async def test_the_token_never_follows_a_redirect(ha: FakeHA) -> None:
    async def away(_: web.Request) -> web.Response:
        raise web.HTTPTemporaryRedirect(
            ha.url.replace("ws", "http", 1).replace("websocket", "config/automation")
        )

    server = await _served(away)
    try:
        api = HAConfigApi(str(server.make_url("/api/websocket")), "secret-token")
        with pytest.raises(ConfigApiError, match="307") as err:
            await api.put("automation", "1", ITEM)
        assert not err.value.unsure
        assert ha.config_calls == []
    finally:
        await server.close()


async def test_the_limits_of_an_answer(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="hagent_app")

    async def large(request: web.Request) -> web.Response:
        if request.method == "GET":
            return web.Response(body=b"x" * (config_api.MAX_BYTES + 1))
        await asyncio.sleep(5)
        return web.Response()

    server = await _served(large)
    try:
        api = HAConfigApi(str(server.make_url("/api/websocket")), "secret-token")
        with pytest.raises(ConfigApiError, match="more than"):
            await api.get("automation", "1")
        monkeypatch.setattr(config_api, "CALL_SECONDS", 0.2)
        with pytest.raises(ConfigApiError, match="TimeoutError") as err:
            await api.put("automation", "1", ITEM)
        # The app does not know what HA did.
        assert err.value.unsure
        assert "secret-token" not in f"{err.value}{caplog.text}"
        assert "Night" not in f"{err.value}{caplog.text}"
    finally:
        await server.close()
