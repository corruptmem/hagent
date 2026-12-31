"""TASK-210.3: the channel server skeleton of the machine harness.

The identity comes from the socket. The error model is the hagent shape of
design-machine section 4. The paths of later tasks answer 501 (none now).
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.machine import channel
from hagent_app.machine.channel import ChannelServer
from helpers.fake_incus import short_dir
from helpers.wait import WAIT_SECONDS
from multidict import CIMultiDictProxy


@dataclass
class Env:
    server: ChannelServer
    folder: Path
    facts_calls: list[str]

    def socket(self, agent_id: str) -> Path:
        return self.folder / agent_id / "hagent.sock"


@pytest.fixture
async def env() -> AsyncIterator[Env]:
    calls: list[str] = []

    async def facts(agent_id: str) -> dict[str, Any] | None:
        calls.append(agent_id)
        if agent_id == "gone":
            return None
        return {"name": f"Agent {agent_id}", "kind": "machine"}

    async with short_dir() as folder:
        server = ChannelServer(facts)
        env = Env(server, folder, calls)
        for agent_id in ("a1", "a2", "gone"):
            (folder / agent_id).mkdir()
            await server.open(agent_id, env.socket(agent_id), None)
        try:
            yield env
        finally:
            await server.close_all()


async def _call(
    sock: Path,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
) -> tuple[int, dict[str, Any], CIMultiDictProxy[str]]:
    connector = aiohttp.UnixConnector(path=str(sock))
    async with (
        aiohttp.ClientSession(connector=connector) as session,
        session.request(
            method, f"http://127.0.0.1:3180{path}", headers=headers, data=data
        ) as response,
    ):
        body = await response.json(content_type=None)
        return response.status, body, response.headers


async def test_self_knows_the_agent_from_the_socket(env: Env) -> None:
    status, body, headers = await _call(env.socket("a1"), "GET", "/self")
    assert status == 200
    assert body["agent_id"] == "a1"
    assert body["name"] == "Agent a1"
    assert body["channel_version"] == 2
    assert headers["Hagent-Request"]
    # A header, a query or a token that names another agent changes nothing.
    status, body, _ = await _call(
        env.socket("a2"),
        "GET",
        "/self?agent_id=a1",
        headers={"Authorization": "Bearer a1", "X-Agent-Id": "a1"},
    )
    assert body["agent_id"] == "a2"
    assert env.facts_calls == ["a1", "a2"]


async def test_self_of_a_deleted_agent_is_not_found(env: Env) -> None:
    status, body, _ = await _call(env.socket("gone"), "GET", "/self")
    assert status == 404
    assert body == {
        "error": {
            "code": "not_found",
            "message": "the agent does not exist",
            "retry_after": None,
        }
    }


async def test_the_paths_of_later_tasks_answer_501(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No path waits for a later task now (TASK-241.4 built /outputs). The
    # mechanism stays for the next one.
    assert channel.LATER_PATHS == ()
    monkeypatch.setattr(channel, "LATER_PATHS", (("/later/", "TASK-X"),))
    status, body, headers = await _call(env.socket("a1"), "POST", "/later/x")
    assert status == 501
    assert body["error"]["code"] == "not_supported"
    assert "TASK-X" in body["error"]["message"]
    # No retry storm: the SDKs retry each status of 500 or above.
    assert headers["x-should-retry"] == "false"


async def test_outputs_without_the_service_are_not_supported(env: Env) -> None:
    status, body, _ = await _call(env.socket("a1"), "GET", "/outputs")
    assert (status, body["error"]["code"]) == (404, "not_supported")


async def test_an_unknown_path_is_not_supported(env: Env) -> None:
    status, body, headers = await _call(env.socket("a1"), "GET", "/admin")
    assert status == 404
    assert body["error"]["code"] == "not_supported"
    assert headers["x-should-retry"] == "false"


async def test_only_the_owner_of_the_socket_connects(env: Env) -> None:
    """TASK-259: each host user can pass the directory, so the mode of the
    socket keeps them out."""
    mode = env.socket("a1").stat().st_mode & 0o777
    assert mode == 0o600


async def test_close_removes_only_the_socket(env: Env) -> None:
    sock = env.socket("a1")
    await env.server.close("a1")
    assert not sock.exists()
    assert sock.parent.is_dir()
    assert not env.server.is_open("a1")
    # Open again: the directory stays, a new socket file appears.
    await env.server.open("a1", sock, os.getuid())
    status, _, _ = await _call(sock, "GET", "/self")
    assert status == 200


async def test_an_internal_failure_is_an_upstream_error() -> None:
    async def facts(agent_id: str) -> dict[str, Any] | None:
        msg = "boom"
        raise RuntimeError(msg)

    async with short_dir() as folder:
        server = ChannelServer(facts)
        sock = folder / "hagent.sock"
        await server.open("a1", sock, None)
        try:
            status, body, headers = await _call(sock, "GET", "/self")
        finally:
            await server.close_all()
    assert status == 502
    assert body["error"]["code"] == "upstream_error"
    assert headers["x-should-retry"] == "false"


async def test_two_opens_at_once_give_one_site(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without the lock, both opens pass the check, and the second unlinks
    # the socket of the first and leaks its runner.
    opened: list[str] = []
    real = env.server._open

    async def counted(agent_id: str, path: Path, owner: int | None) -> None:
        opened.append(agent_id)
        await real(agent_id, path, owner)

    monkeypatch.setattr(env.server, "_open", counted)
    (env.folder / "a3").mkdir()
    sock = env.socket("a3")
    await asyncio.gather(
        env.server.open("a3", sock, None), env.server.open("a3", sock, None)
    )
    assert opened == ["a3"]
    status, _, _ = await _call(sock, "GET", "/self")
    assert status == 200


async def test_each_channel_has_its_own_connection_limit(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = 8
    monkeypatch.setattr(channel, "MAX_CONNECTIONS", limit)
    first = env.socket("a1")
    sockets = [await asyncio.open_unix_connection(first) for _ in range(2 * limit)]
    try:
        assert (await _call(env.socket("a2"), "GET", "/self"))[0] == 200
        async with asyncio.timeout(WAIT_SECONDS):
            for reader, _ in sockets[limit:]:
                assert await reader.read() == b""
        assert all(not reader.at_eof() for reader, _ in sockets[:limit])
    finally:
        for _, writer in sockets:
            writer.close()
            await writer.wait_closed()
    assert (await _call(first, "GET", "/self"))[0] == 200


async def test_channel_idle_timeout_starts_before_the_first_request(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await env.server.close("a1")
    # The limit of the wait below is far below the normal time of the app.
    assert 2 * WAIT_SECONDS < channel.KEEPALIVE_SECONDS <= 75
    monkeypatch.setattr(channel, "KEEPALIVE_SECONDS", 0.1)
    await env.server.open("a1", env.socket("a1"), None)
    reader, writer = await asyncio.open_unix_connection(env.socket("a1"))
    try:
        async with asyncio.timeout(WAIT_SECONDS):
            assert await reader.read() == b""
    finally:
        writer.close()
        await writer.wait_closed()
