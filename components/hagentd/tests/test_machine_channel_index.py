"""``GET /self`` lists the routes of the channel, and the instructions of the
default agent name only what exists (TASK-210.19 AC 3)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock

import aiohttp
import pytest
from hagent_app.machine.channel import LATER_PATHS, ChannelServer, ChannelServices
from hagent_app.machine.channel_index import TEXTS
from hagent_app.machine.ports import REMOVED_MODES
from helpers.fake_incus import short_dir

AGENT = "a" * 32
INSTRUCTIONS = (
    Path(__file__).parents[2] / "machine-agent/src/hagent_agent/instructions.md"
)
# The addresses that start a path in the instructions.
_CHANNEL = r"(?:http://127\.0\.0\.1:3180|http://hagent)"


async def _routes() -> list[dict[str, Any]]:
    """The routes of a channel with each service."""

    async def facts(_agent_id: str) -> dict[str, Any]:
        return {"name": "Agent"}

    names = (
        "ha",
        "ha_client",
        "ui",
        "traces",
        "messages",
        "inbox",
        "requests",
        "versions",
        "options",
        "files",
        "a2a",
        "outputs",
        "repos",
        "radio",
        "radio_streams",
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


def _paths(text: str) -> Iterator[str]:
    """Each channel path in the instructions: after the address of the
    channel, after an HTTP method, and in a call of an HTTP client."""
    yield from re.findall(_CHANNEL + r"(/[\w/<>.-]*)", text)
    yield from re.findall(r"\b(?:GET|POST|PUT|PATCH|DELETE) (/[\w/<>.-]*)", text)
    yield from re.findall(r"\.(?:get|post|put|patch|delete)\(\"(/[\w/<>.-]*)", text)


async def test_the_instructions_name_only_routes_that_exist() -> None:
    text = INSTRUCTIONS.read_text()
    found = {p.rstrip("/.") for p in _paths(text)}
    assert "/self" in found
    assert set(_paths('http.get("/ha/api/states").json()')) == {"/ha/api/states"}
    patterns = [
        re.compile(re.sub(r"<\w+>", "[^/]+", r["path"].rstrip("/")) + "$")
        for r in await _routes()
    ]
    unknown = [p for p in found if not any(x.match(p) for x in patterns)]
    assert unknown == []
    for gone in ("AG-UI", "uvicorn"):
        assert gone not in text


@pytest.mark.parametrize("mode", sorted(REMOVED_MODES))
def test_the_instructions_name_only_port_modes_that_exist(mode: str) -> None:
    text = INSTRUCTIONS.read_text()
    assert f"`{mode}`" not in text
    assert f'"mode": "{mode}"' not in text
