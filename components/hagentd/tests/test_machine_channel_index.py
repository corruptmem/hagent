"""``GET /self`` lists the routes of the channel (TASK-210.19 AC 3)."""

from __future__ import annotations

from typing import Any, cast
from unittest.mock import MagicMock

import aiohttp
from hagent_app.machine.channel import LATER_PATHS, ChannelServer, ChannelServices
from hagent_app.machine.channel_index import TEXTS
from helpers.fake_incus import short_dir

AGENT = "a" * 32


async def _routes() -> list[dict[str, Any]]:
    """The routes of a channel with each service."""

    async def facts(_agent_id: str) -> dict[str, Any]:
        return {"name": "Agent"}

    names = (
        "ha",
        "ha_client",
        "directory",
        "ui",
        "header",
        "traces",
        "messages",
        "inbox",
        "requests",
        "versions",
        "options",
        "files",
        "a2a",
        "apis",
        "outputs",
        "inputs",
        "repos",
        "proposals",
        "radio",
        "radio_streams",
        "rooms",
        "automations",
        "config_files",
        "executor",
        "shutdown",
    )
    services = cast("Any", ChannelServices)(**{n: MagicMock() for n in names})
    server = ChannelServer(facts, services)
    async with short_dir() as folder:
        sock = folder / "a.sock"
        await server.open(AGENT, sock, None)
        try:
            connector = aiohttp.UnixConnector(path=str(sock))
            async with (
                aiohttp.ClientSession(connector=connector) as session,
                session.get("http://hagent/self") as response,
            ):
                body = await response.json()
        finally:
            await server.close_all()
    return cast("list[dict[str, Any]]", body["routes"])


async def test_self_lists_each_route_with_a_text() -> None:
    routes = await _routes()
    paths = [r["path"] for r in routes]
    assert len(paths) == len(set(paths))
    names = [f"{m} {r['path']}" for r in routes for m in r["methods"]]
    assert len(names) == len(set(names))
    # A new route needs a text, and a removed route must lose its text.
    assert set(names) == set(TEXTS)
    assert all(TEXTS.values())
    (one,) = [r for r in routes if r["path"] == "/versions"]
    assert one["methods"] == ["GET", "POST"]
    assert one["doc"].startswith("GET: The saved versions of this machine. POST: ")
    assert "POST /inbox/<id>/result" in names
    later = tuple(prefix for prefix, _ in LATER_PATHS)
    assert not [r for r in routes if r["path"].startswith(later)]


async def test_self_lists_only_the_routes_that_run() -> None:
    async def facts(_agent_id: str) -> dict[str, Any]:
        return {"name": "Agent"}

    server = ChannelServer(facts)
    async with short_dir() as folder:
        await server.open(AGENT, folder / "a.sock", None)
        try:
            connector = aiohttp.UnixConnector(path=str(folder / "a.sock"))
            async with (
                aiohttp.ClientSession(connector=connector) as session,
                session.get("http://hagent/self") as response,
            ):
                paths = {r["path"] for r in (await response.json())["routes"]}
        finally:
            await server.close_all()
    assert "/self" in paths
    assert not [p for p in paths if p.startswith(("/ha", "/messages", "/ports"))]
