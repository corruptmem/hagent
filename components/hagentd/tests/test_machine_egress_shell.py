"""TASK-210.39: the egress proxy in the outer shell: the socket and the device
of each machine, a change of the list, a stop, a delete and the records.

The machines are fakes (``helpers/fake_incus.py``). The test is the program in
the machine: it uses the egress socket. The hosts are IP literals of a local
server, so the real resolver and connector run with no DNS.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import aiohttp
import pytest
from hagent_app.agents import Agent, AgentDefinition, AgentSwitch
from hagent_app.agents.models import Amendment, ResetKeep
from hagent_app.http.server import HttpServer
from hagent_app.machine.component import STANDARD_HOSTS
from helpers.agents import definition
from helpers.other_kind import other_kind
from helpers.wait import WAIT_SECONDS, wait_until
from test_machine_harness import Env, _get, _self, _status, env

__all__ = ["env"]


@asynccontextmanager
async def _echo() -> AsyncIterator[str]:
    """A local server that sends each byte back. Its ``address:port``."""

    async def handle(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            while data := await reader.read(1000):
                writer.write(data)
        except OSError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield f"127.0.0.1:{server.sockets[0].getsockname()[1]}"
    finally:
        server.close()


async def _machine(env: Env, *hosts: str) -> Agent:
    agent = await env.h.agent(kind="machine", machine={"egress": list(hosts)})
    await wait_until(lambda: _status(env, agent.id) == "Running")
    return agent


async def _idle(env: Env) -> None:
    await wait_until(
        lambda: not any(k.locked() for k in env.machine._agent_locks.values())
    )


async def _allow(env: Env, agent: Agent, *hosts: str) -> None:
    """The operator saves another list."""
    data = (await env.h.agents.get(agent.id)).definition.to_data()
    data["machine"]["egress"] = list(hosts)
    await env.h.agents.update(agent.id, AgentDefinition.from_json(json.dumps(data)))


def _folder(env: Env, agent: Agent) -> Path:
    return env.root / "channels" / f"hagent-{agent.id}"


type Stream = tuple[asyncio.StreamReader, asyncio.StreamWriter]


async def _connect(env: Env, agent: Agent, target: str) -> tuple[bytes, Stream]:
    """Ask for a tunnel. The status line and the connection."""
    stream = await asyncio.open_unix_connection(_folder(env, agent) / "egress.sock")
    stream[1].write(f"CONNECT {target} HTTP/1.1\r\n\r\n".encode())
    return await stream[0].readline(), stream


async def _open(env: Env, agent: Agent, target: str) -> bool:
    line, (_, writer) = await _connect(env, agent, target)
    writer.close()
    return b" 200 " in line


async def _closed(stream: Stream) -> bool:
    with suppress(ConnectionResetError):
        await stream[0].read()
    stream[1].close()
    return True


def _instance(env: Env, agent: Agent) -> dict[str, Any]:
    assert env.fake is not None
    return env.fake.instances[f"hagent-{agent.id}"]


async def test_the_channel_cannot_change_the_list(env: Env) -> None:
    """AC #5: no write to ``/self`` and no field of a request does it."""
    agent = await _machine(env)
    sock = _folder(env, agent) / "hagent.sock"
    hosts = {"egress": {"allow": ["a.example:443"]}}
    fields = {"egress": ["a.example:443"], "egress_standard": True}
    body = {**hosts, **fields, "machine": fields}
    async with aiohttp.ClientSession(
        connector=aiohttp.UnixConnector(path=str(sock))
    ) as session:
        for path in ("/self", "/self/scope", "/self/egress", "/egress"):
            for method in ("PUT", "POST", "PATCH", "DELETE"):
                url = f"http://127.0.0.1:3180{path}"
                async with session.request(method, url, json=body) as got:
                    assert got.status in {404, 405}, (method, path)
        url = "http://127.0.0.1:3180/requests"
        ask = {"kind": "egress", "reason": "I need it.", **body}
        async with session.post(url, json=ask) as got:
            assert 400 <= got.status < 500
        ha = {"level": "read", "scope": {"entities": ["light.hall"]}, **body}
        ask = {"kind": "ha_scope", "reason": "I need it.", "ha": ha, **body}
        async with session.post(url, json=ask) as got:
            assert 400 <= got.status < 500
    now = await env.h.agents.get(agent.id)
    assert (now.version, now.definition.machine.egress) == (agent.version, ())
    assert not now.definition.machine.egress_standard


def _waiting(env: Env) -> int:
    return [t.get_name() for t in env.machine._after].count("metadata")


async def test_a_changed_standard_list_reaches_a_running_machine(env: Env) -> None:
    """TASK-321: ``GET /self``, ``permissions.json`` and the provider tools follow
    the setting, with no new version and no wake of the agent."""
    env.standard[:] = ["a.example:443", "b.example:443"]
    end = {"b.example:443": "2999-01-01T00:00:00+00:00"}
    fields = {"egress": list(end), "egress_ends": end, "egress_standard": True}
    agent = await env.h.agent(kind="machine", machine=fields)
    await wait_until(lambda: _status(env, agent.id) == "Running")
    await _idle(env)
    permissions = env.root / "run" / f"hagent-{agent.id}" / "permissions.json"

    async def shown() -> dict[str, Any]:
        found = (await _self(_folder(env, agent) / "hagent.sock"))["egress"]
        assert json.loads(permissions.read_text())["egress"] == found
        access = await env.machine._provider_access(agent.id)
        assert sorted(map(str, access.egress)) == sorted(found["allow"])
        return cast("dict[str, Any]", found)

    # The standard list has no end, so the end of the own entry says nothing.
    assert await shown() == {"allow": ["b.example:443", "a.example:443"]}
    env.standard[:] = ["c.example:443"]
    env.machine.settings_changed({STANDARD_HOSTS})
    await asyncio.gather(*env.machine._after)
    assert await shown() == {"allow": ["b.example:443", "c.example:443"], "ends": end}
    # A busy machine gets the newest list when its step ends.
    async with env.machine._agent_lock(agent.id):
        for hosts in (["d.example:443"], ["e.example:443"]):
            env.standard[:] = hosts
            env.machine.settings_changed({STANDARD_HOSTS})
            await wait_until(lambda: _waiting(env) > 0)
    await asyncio.gather(*env.machine._after)
    assert (await shown())["allow"] == ["b.example:443", "e.example:443"]
    assert (await env.h.agents.get(agent.id)).version == 1
    wakes = await env.h.db.run(
        lambda c: c.execute("SELECT COUNT(*) FROM machine_inbox").fetchone()[0]
    )
    assert wakes == 0


async def test_a_change_works_with_no_restart(env: Env) -> None:
    """AC #3. The app applies the change before it waits for the lock of the
    agent: a step of the machine can hold that lock for minutes."""
    assert env.fake is not None
    async with _echo() as first, _echo() as second:
        agent = await _machine(env, first)
        await _idle(env)
        starts = env.fake.starts
        _, stream = await _connect(env, agent, first)
        async with env.machine._agent_lock(agent.id):
            await _allow(env, agent, second)
            assert await _closed(stream)
            assert not await _open(env, agent, first)
            assert await _open(env, agent, second)
        await _idle(env)
        assert env.fake.starts == starts


type Change = Callable[[Env, Agent], Awaitable[object]]


async def _update(env: Env, agent: Agent) -> None:
    await _allow(env, agent)


async def _amend(env: Env, agent: Agent) -> None:
    """As the approval of a harness request. That one keeps the list."""

    def change(_: sqlite3.Connection, now: Agent) -> Amendment:
        data = now.definition.to_data()
        data["machine"]["egress"] = []
        return Amendment(AgentDefinition.from_json(json.dumps(data)), "note", None)

    await env.h.agents.amend(agent.id, change, lambda _conn, _version: None)


async def _switch_off(env: Env, agent: Agent) -> None:
    """The switch entity in HA."""
    await AgentSwitch(env.h.db, env.h.agents._events).set_enabled(agent.id, False)


# Each method of the service that can take a host or the agent away.
WRITERS: dict[str, Change] = {
    "update": _update,
    "amend": _amend,
    "restore": lambda env, agent: env.h.agents.restore(agent.id, 1),
    "reset": lambda env, agent: env.h.agents.reset(
        agent.id, definition(kind="machine"), ResetKeep(name=True)
    ),
    "set_enabled": lambda env, agent: env.h.agents.set_enabled(agent.id, False),
    "switch": _switch_off,
    "delete": lambda env, agent: env.h.agents.delete(agent.id),
}


@pytest.mark.parametrize("name", WRITERS)
async def test_each_writer_changes_the_list(env: Env, name: str) -> None:
    """The proxy keeps the list in memory. So each change of the list, of the
    enabled state and of the deleted state must drop it."""
    egress = env.machine.egress
    assert egress is not None
    # The list has no end in this test: only the change can drop it.
    egress.limits = replace(egress.limits, entries_seconds=float("inf"))
    async with _echo() as target:
        # Version 1 has no host: ``restore`` goes back to it.
        agent = await _machine(env)
        await _allow(env, agent, target)
        await wait_until(lambda: _has(env, agent, target))
        _, stream = await _connect(env, agent, target)
        await WRITERS[name](env, agent)
        async with asyncio.timeout(WAIT_SECONDS):
            assert await _closed(stream)
        if name == "delete":
            await wait_until(lambda: agent.id not in egress._sites)
        else:
            assert egress._sites[agent.id].entries == ()


def _has(env: Env, agent: Agent, target: str) -> bool:
    assert env.machine.egress is not None
    site = env.machine.egress._sites[agent.id]
    return [str(e) for e in site.entries or ()] == [target]


async def test_a_stop_and_a_delete_close_the_connections(env: Env) -> None:
    async with _echo() as target:
        agent = await _machine(env, target)
        path = _folder(env, agent) / "egress.sock"
        _, stream = await _connect(env, agent, target)
        await env.machine.halt(agent.id)
        assert await _closed(stream)
        await env.machine.ensure(agent.id)
        # A person stops the machine with the Incus command.
        _, stream = await _connect(env, agent, target)
        assert env.fake is not None
        _instance(env, agent)["status"] = "Stopped"
        await env.fake.lifecycle(f"hagent-{agent.id}", "instance-shutdown")
        assert await _closed(stream)

        await env.machine.ensure(agent.id)
        _, stream = await _connect(env, agent, target)
        await env.h.agents.delete(agent.id)
        assert await _closed(stream)
        await wait_until(lambda: not _folder(env, agent).exists())
        assert not path.exists()


@asynccontextmanager
async def _api(env: Env) -> AsyncIterator[aiohttp.ClientSession]:
    """The management API of the machine harness."""
    http = HttpServer(host="127.0.0.1", port=0)
    http.add_routes(env.machine.routes())
    await http.start(env.ctx)
    try:
        async with aiohttp.ClientSession(f"http://127.0.0.1:{http.port}") as api:
            yield api
    finally:
        await http.stop()


async def test_the_operator_sees_the_requests(env: Env) -> None:
    """AC #4, also while the machine is off."""
    async with _echo() as target, _api(env) as api:
        agent = await _machine(env, target)
        line, (reader, writer) = await _connect(env, agent, target)
        assert b" 200 " in line
        writer.write(b"ping")
        assert await reader.readuntil(b"ping")
        writer.close()
        # The record comes when both ends are closed.
        egress = env.machine.egress
        assert egress is not None
        await wait_until(lambda: not egress._sites[agent.id].tasks)
        assert not await _open(env, agent, "a.example:443")
        assert not await _open(env, agent, "b.example:443")
        await env.machine.halt(agent.id)

        async def read(**query: str) -> Any:
            path = f"/api/agents/{agent.id}/machine/egress"
            async with api.get(path, params=query) as got:
                assert got.headers["Cache-Control"] == "no-store"
                assert got.status == 200
                return await got.json()

        found = await read()
        items = found["items"]
        assert [(i["result"], i["host"]) for i in items[:2]] == [
            ("not_listed", "b.example"),
            ("not_listed", "a.example"),
        ]
        assert {
            k: items[2][k] for k in ("host", "port", "count", "sent", "received")
        } == {
            "host": "127.0.0.1",
            "port": int(target.rpartition(":")[2]),
            "count": 1,
            "sent": 4,
            "received": 4,
        }
        assert (found["used_bytes"], found["limit_bytes"]) == (8, 1024**3)
        assert (await read(limit="1"))["items"] == items[:1]
        assert (await read(before=str(items[0]["id"])))["items"] == items[1:]
        assert (await read(refused="true"))["items"] == items[:2]
        assert (await read(refused="false"))["items"] == items[2:]
        path = f"/api/agents/{agent.id}/machine/egress"
        for query in ({"refused": "1"}, {"limit": "0"}, {"before": "x"}):
            async with api.get(path, params=query) as got:
                assert got.status == 400
        with other_kind() as kind:
            other = await env.h.agent(kind=kind)
            async with api.get(f"/api/agents/{other.id}/machine/egress") as got:
                assert got.status == 404
        # The channel has no such route: an agent does not read its records.
        sock = _folder(env, agent) / "hagent.sock"
        assert (await _get(sock, "/machine/egress"))[0] == 404
