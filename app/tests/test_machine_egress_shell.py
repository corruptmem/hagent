"""TASK-210.39: the egress proxy in the outer shell: the socket and the device
of each machine, a change of the list, a stop, a delete and the records.

The machines are fakes (``helpers/fake_incus.py``). The test is the program in
the machine: it uses the egress socket. The hosts are IP literals of a local
server, so the real resolver and connector run with no DNS.
"""

from __future__ import annotations

import asyncio
import json
import stat
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import Agent, AgentDefinition
from hagent_app.http.server import HttpServer
from hagent_app.machine.allowlist import EGRESS_DEVICE
from helpers.wait import wait_until
from test_machine_harness import Env, _get, _self, _status, env

__all__ = ["env"]
CONNECTED = b"HTTP/1.1 200 Connection established\r\n\r\n"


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


async def test_each_machine_has_its_own_socket_and_list(env: Env) -> None:
    """AC #1 and #5."""
    async with _echo() as target:
        rich = await _machine(env, target)
        poor = await _machine(env)
        for agent in (rich, poor):
            path = _folder(env, agent) / "egress.sock"
            assert stat.S_IMODE(path.stat().st_mode) == 0o666
            device = _instance(env, agent)["devices"][EGRESS_DEVICE]
            assert device["connect"] == f"unix:{path}"
        assert await _open(env, rich, target)
        assert not await _open(env, poor, target)
        facts = await _self(_folder(env, rich) / "hagent.sock")
        assert facts["egress"] == {"allow": [target]}
        text = (
            env.root / "meta" / f"hagent-{rich.id}" / "permissions.json"
        ).read_text()
        assert json.loads(text)["egress"] == {"allow": [target]}


async def test_the_channel_cannot_change_the_list(env: Env) -> None:
    """AC #5: no write to ``/self`` and no field of a request does it."""
    agent = await _machine(env)
    sock = _folder(env, agent) / "hagent.sock"
    hosts = {"egress": {"allow": ["a.example:443"]}}
    body = {**hosts, "machine": {"egress": ["a.example:443"]}}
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
        await env.h.agents.delete(agent.id, "delete")
        assert await _closed(stream)
        await wait_until(lambda: not _folder(env, agent).exists())
        assert not path.exists()


async def test_a_turn_off_closes_the_connections(env: Env) -> None:
    async with _echo() as target:
        agent = await _machine(env, target)
        _, stream = await _connect(env, agent, target)
        await env.h.agents.set_enabled(agent.id, False)
        assert await _closed(stream)


async def test_a_machine_of_an_earlier_app_gets_the_device(env: Env) -> None:
    """A machine that runs gets it with no restart. A revert to a version with
    no device gets it too."""
    async with _echo() as target:
        agent = await _machine(env, target)
        await _idle(env)
        assert env.fake is not None
        devices = _instance(env, agent)["devices"]
        device = devices.pop(EGRESS_DEVICE)
        versions = env.machine.versions
        assert versions is not None
        saved = await versions.save(agent.id, "agent", "old")
        starts = env.fake.starts
        await env.restart_machine()
        await wait_until(
            lambda: _instance(env, agent)["devices"].get(EGRESS_DEVICE) == device
        )
        assert env.fake.starts == starts
        await _idle(env)
        assert await _open(env, agent, target)
        versions = env.machine.versions
        assert versions is not None
        await versions.revert(agent.id, saved.id, mount_broken=False)
        assert _instance(env, agent)["devices"][EGRESS_DEVICE] == device
        assert await _open(env, agent, target)


async def test_a_program_on_the_port_does_not_stop_the_machine(
    env: Env, caplog: pytest.LogCaptureFixture
) -> None:
    """A program of the machine listens on port 3128, so the hot-add fails. The
    next start tries again."""
    agent = await _machine(env)
    await _idle(env)
    assert env.fake is not None
    devices = _instance(env, agent)["devices"]
    del devices[EGRESS_DEVICE]
    env.fake.blocked_devices.add(EGRESS_DEVICE)
    await env.restart_machine()
    text = "cannot add the egress proxy"
    await wait_until(lambda: text in caplog.text)
    await _idle(env)
    await env.machine.ensure(agent.id)
    assert caplog.text.count(text) == 1
    assert _status(env, agent.id) == "Running"
    await env.machine.halt(agent.id)
    env.fake.blocked_devices.clear()
    await env.machine.ensure(agent.id)
    assert EGRESS_DEVICE in _instance(env, agent)["devices"]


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
        code = await env.h.agent(kind="code")
        async with api.get(f"/api/agents/{code.id}/machine/egress") as got:
            assert got.status == 404
        # The channel has no such route: an agent does not read its records.
        sock = _folder(env, agent) / "hagent.sock"
        assert (await _get(sock, "/machine/egress"))[0] == 404


async def test_a_name_needs_the_networks_of_the_host(env: Env) -> None:
    """The app asks Incus for them: in a container it does not see the
    addresses of the host."""
    assert env.fake is not None
    env.fake.networks["eth0"] = [("2600:1:2:3::9", "64")]
    assert env.machine.egress is not None
    found = await env.machine.egress._networks()
    assert "2600:1:2:3::/64" in {str(n) for n in found or ()}
