"""The port modes ui, api, a2a and webhook (TASK-210.6, design-machine
sections 5.6, 7.3 and 8).

The fake Incus serves each ``bind=host`` proxy device: a UNIX listener in the
host directory of the machine that forwards to a TCP port on the loopback of
the host. A test HTTP server on that port stands in for the program of the
agent in the machine.
"""

from __future__ import annotations

from typing import Any

import pytest
from hagent_app.machine.allowlist import (
    ForbiddenConfigError,
    check_patch,
    extra_device_check,
    paths_for,
)
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.lifecycle import machine_name
from test_machine_chat import Env
from test_machine_chat import env as env  # noqa: PLC0414 - the fixture

CONFIG = MachineConfig()
PATHS = paths_for(CONFIG, "hagent-abc")


def _device(listen: str, connect: str = "tcp:127.0.0.1:8080") -> dict[str, str]:
    return {"type": "proxy", "bind": "host", "listen": listen, "connect": connect}


def _devices(env: Env, agent_id: str) -> dict[str, Any]:
    name = machine_name(env.machine._machines().config, agent_id)
    return dict(env.fake.instances[name]["devices"])


# ------------------------------------------------------------ the allowlist


@pytest.mark.parametrize(
    ("name", "listen"),
    [
        ("hagent-port-ui-graph", f"unix:{PATHS.channel_dir}/port-ui-graph.sock"),
        ("hagent-port-webhook-in", f"unix:{PATHS.channel_dir}/port-webhook-in.sock"),
        ("hagent-port-api-x", f"unix:{PATHS.channel_dir}/port-api-x.sock"),
        ("hagent-port-a2a", f"unix:{PATHS.channel_dir}/port-a2a.sock"),
        ("hagent-port-mcp", f"unix:{PATHS.channel_dir}/port-mcp.sock"),
    ],
)
def test_the_allowlist_takes_a_port_device_of_each_mode(name: str, listen: str) -> None:
    check_patch({"devices": {name: _device(listen)}}, PATHS, CONFIG)


@pytest.mark.parametrize(
    ("name", "device"),
    [
        # Another socket name than the device name.
        (
            "hagent-port-ui-a",
            _device(f"unix:{PATHS.channel_dir}/port-ui-b.sock"),
        ),
        # A socket outside the host directory of this machine.
        ("hagent-port-ui-a", _device("unix:/run/hagent-port-ui-a.sock")),
        (
            "hagent-port-ui-a",
            _device(
                f"unix:{PATHS.channel_dir}/../hagent-other/port-ui-a.sock",
            ),
        ),
        # A host network address.
        ("hagent-port-ui-a", _device("tcp:0.0.0.0:8080")),
        # A target outside the loopback of the machine.
        (
            "hagent-port-ui-a",
            _device(
                f"unix:{PATHS.channel_dir}/port-ui-a.sock", "tcp:192.168.1.10:8080"
            ),
        ),
        (
            "hagent-port-ui-a",
            _device(f"unix:{PATHS.channel_dir}/port-ui-a.sock", "unix:/etc/shadow"),
        ),
        # The channel and the egress ports.
        (
            "hagent-port-ui-a",
            _device(f"unix:{PATHS.channel_dir}/port-ui-a.sock", "tcp:127.0.0.1:3180"),
        ),
        # bind=instance would listen in the machine and connect on the host.
        (
            "hagent-port-ui-a",
            {
                "type": "proxy",
                "bind": "instance",
                "listen": f"unix:{PATHS.channel_dir}/port-ui-a.sock",
                "connect": "tcp:127.0.0.1:8080",
            },
        ),
        # An owner or a mode of the socket.
        (
            "hagent-port-ui-a",
            {
                **_device(f"unix:{PATHS.channel_dir}/port-ui-a.sock"),
                "mode": "0777",
            },
        ),
        # A name of a mode that the outer shell does not forward.
        (
            "hagent-port-shell-a",
            _device(f"unix:{PATHS.channel_dir}/port-shell-a.sock"),
        ),
        # Two ports of a mode of which a machine has one.
        (
            "hagent-port-a2a-b",
            _device(f"unix:{PATHS.channel_dir}/port-a2a-b.sock"),
        ),
    ],
)
def test_the_allowlist_refuses_each_other_port_device(
    name: str, device: dict[str, str]
) -> None:
    with pytest.raises(ForbiddenConfigError):
        check_patch({"devices": {name: device}}, PATHS, CONFIG)


def test_a_port_name_never_reaches_another_device() -> None:
    for name in ("hagent-port-ui-", "hagent-port-ui-A", "hagent-port-ui-a/b"):
        assert extra_device_check(name) is None
    assert extra_device_check("hagent-channel") is None


# ------------------------------------------------------------- declarations


async def test_the_agent_declares_ports_of_each_mode(env: Env) -> None:
    agent = await env.machine_agent()
    for name, body in (
        ("graph", {"port": 8080, "mode": "ui", "title": "Graph", "path": "/home/"}),
        ("data", {"port": 8081, "mode": "api"}),
        ("calls", {"port": 8082, "mode": "a2a"}),
        ("in", {"port": 8083, "mode": "webhook", "methods": ["POST", "PUT"]}),
        ("other", {"port": 8084, "mode": "ui"}),
    ):
        status, found = await env.call(agent.id, "PUT", f"/ports/{name}", body)
        assert status == 201, found
    status, found = await env.call(agent.id, "GET", "/ports")
    assert status == 200
    ports = {p["name"]: p for p in found["ports"]}
    assert ports["graph"]["state"] == "active"
    assert ports["graph"]["path"] == "/home/"
    # A webhook port waits for the operator.
    assert ports["in"]["state"] == "waiting_opt_in"
    assert ports["in"]["methods"] == ["POST", "PUT"]
    assert "methods" not in ports["graph"]
    devices = _devices(env, agent.id)
    for key in ("ui-graph", "api-data", "a2a", "webhook-in", "ui-other"):
        assert f"hagent-port-{key}" in devices, key
    # The sandbox origin of the agent opened for its ui port.
    assert env.machine.origins is not None
    assert agent.id in env.machine.origins.ports()


@pytest.mark.parametrize(
    "body",
    [
        {"port": 8080, "mode": "webhook", "methods": ["CONNECT"]},
        {"port": 8080, "mode": "webhook", "methods": []},
        {"port": 8080, "mode": "webhook", "methods": "POST"},
        {"port": 8080, "mode": "ui", "methods": ["GET"]},
        {"port": 8080, "mode": "webhook", "path": "/a/../b"},
        {"port": 8080, "mode": "webhook", "path": "/a//b"},
        {"port": 8080, "mode": "webhook", "path": "/a%2Fb"},
        {"port": 8080, "mode": "ui", "path": "/a?b"},
        {"port": 8080, "mode": ["ui"]},
        {"port": 8080, "mode": "shell"},
    ],
)
async def test_bad_declarations_change_nothing(env: Env, body: Any) -> None:
    agent = await env.machine_agent()
    before = len(env.fake.writes())
    status, found = await env.call(agent.id, "PUT", "/ports/x", body)
    assert (status, found["error"]["code"]) == (400, "bad_request"), found
    assert len(env.fake.writes()) == before


async def test_one_a2a_port_for_each_machine(env: Env) -> None:
    agent = await env.machine_agent()
    status, _ = await env.call(
        agent.id, "PUT", "/ports/one", {"port": 8080, "mode": "a2a"}
    )
    assert status == 201
    status, found = await env.call(
        agent.id, "PUT", "/ports/two", {"port": 8081, "mode": "a2a"}
    )
    assert (status, found["error"]["code"]) == (400, "bad_request")


async def test_a_delete_removes_the_device(env: Env) -> None:
    agent = await env.machine_agent()
    status, _ = await env.call(
        agent.id, "PUT", "/ports/graph", {"port": 8080, "mode": "ui"}
    )
    assert status == 201
    assert "hagent-port-ui-graph" in _devices(env, agent.id)
    status, _ = await env.call(agent.id, "DELETE", "/ports/graph")
    assert status == 204
    assert "hagent-port-ui-graph" not in _devices(env, agent.id)


async def test_a_new_mode_removes_the_old_device(env: Env) -> None:
    agent = await env.machine_agent()
    await env.call(agent.id, "PUT", "/ports/p", {"port": 8080, "mode": "ui"})
    status, _ = await env.call(
        agent.id, "PUT", "/ports/p", {"port": 8080, "mode": "api"}
    )
    assert status == 200
    devices = _devices(env, agent.id)
    assert "hagent-port-api-p" in devices
    assert "hagent-port-ui-p" not in devices


async def test_a_start_removes_a_device_of_a_port_that_is_gone(env: Env) -> None:
    """A revert brings back the devices of the version. The next start
    removes a port device that no declaration has."""
    agent = await env.machine_agent()
    name = machine_name(env.machine._machines().config, agent.id)
    channel = env.sock(agent.id).parent
    env.fake.instances[name]["devices"]["hagent-port-webhook-old"] = _device(
        f"unix:{channel}/port-webhook-old.sock"
    )
    await env.call(agent.id, "PUT", "/ports/keep", {"port": 8080, "mode": "ui"})
    await env.machine.halt(agent.id)
    await env.machine.ensure(agent.id)
    devices = _devices(env, agent.id)
    assert "hagent-port-webhook-old" not in devices
    assert "hagent-port-ui-keep" in devices
