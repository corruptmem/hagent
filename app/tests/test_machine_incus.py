"""TASK-210.3: the outer shell on a real Incus server.

The module runs only with ``HAGENT_INCUS_TEST=1`` and an Incus socket. It
needs root on the sandbox host (the Incus admin socket and the host
cgroup files). It uses the pool and the image of the machine settings
(``HAGENT_INCUS_POOL``, ``HAGENT_INCUS_IMAGE``; defaults ``machines`` and
``debian13``), small limits, and machines with the name prefix
``h210t-``. It removes its machines at the end.

It covers:

- a machine runs with the default image (AC #1);
- no app data, key or token is visible inside the machine (AC #2);
- limits stop a runaway machine, and the channel still answers (AC #3);
- no network interface except ``lo`` (AC #5);
- root in the machine cannot raise its memory, CPU, process or disk limit
  (AC #6);
- the channel round trip over the socket and over TCP, the socket owner
  after a restart, and the full-disk reserve;
- a host user other than root cannot reach the channel socket, and the
  machine has no ``/dev/incus`` (review S4, nit);
- Incus takes a second instance with a pinned base that is in use, so
  the outer shell must never hand one out (review S1);
- TASK-210.4: one model call through a fake provider and one HA read
  through the fake HA, from inside the machine. The key of the app never
  shows in the machine.
- TASK-210.5: one AG-UI round trip. A small agent in the machine (Python
  standard library only: the machine has no network) declares its
  ``agui`` port through the channel. The app runs one chat over the
  forwarded port, and records the run.
- TASK-210.7: the agent saves a version through the channel. The
  operator reverts to it with the broken version at ``/mnt/broken``: the
  agent reads its old files there with their owners, root cannot write
  or remount it, and a restart keeps it. The export of the broken
  version from its real snapshot path leaves out the backup exclusions.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import subprocess
import tarfile
import tempfile
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import httpx2
import pytest
import pytest_asyncio
from hagent_app.agui_runs import store as agui_runs
from hagent_app.agui_runs.store import Runs
from hagent_app.machine import agui
from hagent_app.machine.allowlist import PORT_DEVICES, paths_for
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.client_dir import write_client_dir
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.endpoint import Endpoints
from hagent_app.machine.export import write_export
from hagent_app.machine.ha_api import HAGateway, HAServices
from hagent_app.machine.incus import IncusClient
from hagent_app.machine.lifecycle import (
    Machine,
    Machines,
    foreign_overlaps,
    used_idmap_ranges,
)
from hagent_app.machine.ui import MachineUi
from hagent_app.machine.versions import MachineVersions
from helpers.providers_env import ProvidersEnv
from helpers.tools import Harness, harness

SOCKET = os.environ.get("HAGENT_INCUS_SOCKET", "/var/lib/incus/unix.socket")
pytestmark = [
    pytest.mark.skipif(
        os.environ.get("HAGENT_INCUS_TEST") != "1" or not Path(SOCKET).exists(),
        reason="needs HAGENT_INCUS_TEST=1 and an Incus socket",
    ),
    # One machine for the module: the tests share its event loop.
    pytest.mark.asyncio(loop_scope="module"),
]

AGENT = "inttest1"
# A value that must never show in a machine: it stands in for the HA token
# and the provider keys of the app.
CANARY = "hagent-canary-3f9c1d7e"
MEMORY_MIB = 256
PROCESSES = 100
CPU_PERCENT = 50
DISK_GIB = 1


# The read scope of the machine agent: the kitchen of the sample home.
KITCHEN_IDS = ["light.kitchen", "switch.kettle"]
CHAT_REPLY = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "created": 1,
    "model": "gpt-4o-mini",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "Blue."},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
}


@dataclass
class Live:
    config: MachineConfig
    incus: IncusClient
    machines: Machines
    channel: ChannelServer
    machine: Machine
    providers: ProvidersEnv
    ha: Harness
    upstream: list[httpx2.Request]
    endpoints: Endpoints
    versions: MachineVersions
    wakes: list[dict[str, Any]]


class _OneAgent:
    """The agent reader of the HA gateway: the agent of the fake home has
    another ID than the machine of the test."""

    def __init__(self, agent: Any) -> None:
        self._agent = agent

    async def get(self, _agent_id: str) -> Any:
        return self._agent


def _upstream(seen: list[httpx2.Request]) -> httpx2.MockTransport:
    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=CHAT_REPLY)

    return httpx2.MockTransport(handle)


def _machine_agent(conn: Any) -> None:
    with conn:
        conn.execute(
            "INSERT INTO agents (id, name, enabled, current_version, created_at,"
            " updated_at, kind) VALUES (?, 'm', 1, 1, '2026-12-09', '2026-12-09',"
            " 'machine')",
            (AGENT,),
        )


async def _exec(
    config: MachineConfig, name: str, command: list[str]
) -> tuple[int, str, str]:
    """Run ``command`` in the machine. Return the exit code, stdout and
    stderr."""
    connector = aiohttp.UnixConnector(path=config.incus_socket)
    async with aiohttp.ClientSession(connector=connector) as session:
        body = {
            "command": command,
            "record-output": True,
            "wait-for-websocket": False,
            "interactive": False,
        }
        async with session.post(
            f"http://incus/1.0/instances/{name}/exec", json=body
        ) as response:
            data = await response.json()
        op = data["operation"]
        async with session.get(f"http://incus{op}/wait?timeout=300") as response:
            answer = await response.json()
            meta = answer["metadata"]
        if meta is None or meta.get("metadata") is None:
            msg = f"the exec of {command!r} failed: {answer!r}"
            raise AssertionError(msg)
        output = meta["metadata"].get("output", {})
        texts = []
        for key in ("1", "2"):
            async with session.get(f"http://incus{output[key]}") as response:
                texts.append(await response.text())
        return int(meta["metadata"]["return"]), texts[0], texts[1]


async def sh(live: Live, script: str) -> tuple[int, str, str]:
    return await _exec(live.config, live.machine.name, ["sh", "-c", script])


def _host_cgroup(name: str, file: str) -> str:
    return (Path("/sys/fs/cgroup") / f"lxc.payload.{name}" / file).read_text().strip()


async def _wait_running(live: Live) -> None:
    for _ in range(60):
        _, out, _ = await sh(live, "systemctl is-system-running || true")
        if out.strip() in {"running", "degraded"}:
            return
        await asyncio.sleep(1)
    msg = "the machine did not finish its boot"
    raise AssertionError(msg)


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def live() -> AsyncIterator[Live]:
    os.environ["HAGENT_HA_TOKEN"] = CANARY
    with tempfile.TemporaryDirectory(prefix="h210t-", dir="/tmp") as root:
        os.chmod(root, 0o755)  # noqa: PTH101, S103 - Incus reads it
        pool = os.environ.get("HAGENT_INCUS_POOL", "machines")
        config = MachineConfig(
            incus_socket=SOCKET,
            pool=pool,
            pool_dir=f"/var/lib/incus/storage-pools/{pool}",
            image=os.environ.get("HAGENT_INCUS_IMAGE", "debian13"),
            root_dir=root,
            name_prefix="h210t-",
            idmap_base_first=510_000_000,
            memory_mib=MEMORY_MIB,
            cpu_percent=CPU_PERCENT,
            processes=PROCESSES,
            disk_gib=DISK_GIB,
        )
        write_client_dir(config.opt_dir)
        incus = IncusClient(config)
        machines = Machines(config, incus)

        async def facts(agent_id: str) -> dict[str, Any] | None:
            return {"name": "Integration", "kind": "machine", "seen": agent_id}

        seen: list[httpx2.Request] = []
        (Path(root) / "ha").mkdir()
        providers = await ProvidersEnv.start(
            Path(root) / "providers",
            None,
            {"openai_api_key": CANARY},
            http_client=httpx2.AsyncClient(transport=_upstream(seen)),
        )
        await providers.db.run(_machine_agent)
        async with harness(Path(root) / "ha") as h:
            agent = await h.agent(
                tools__ha={"level": "control", "scope": {"areas": ["kitchen"]}}
            )
            gateway = HAGateway(
                HAServices(
                    reader=_OneAgent(agent),  # type: ignore[arg-type]
                    ha=h.client,
                    states=h.states,
                    executor=lambda: h.executor,
                    registry=lambda: h.registry,
                    audit=lambda: h.audit,
                )
            )
            runs = Runs(providers.db)
            endpoints = Endpoints(providers.db, runs, machines.port_path)
            locks: dict[str, asyncio.Lock] = {}
            wakes: list[dict[str, Any]] = []

            async def agent_on(_agent_id: str) -> bool:
                return True

            async def wake(_agent_id: str, event: dict[str, Any]) -> None:
                wakes.append(event)

            versions = MachineVersions(
                providers.db,
                config,
                machines,
                lambda a: locks.setdefault(a, asyncio.Lock()),
                agent_on=agent_on,
                wake=wake,
            )
            channel = ChannelServer(
                facts,
                ChannelServices(
                    relay=providers.component.relay,
                    ha=gateway,
                    ha_client=h.client,
                    ui=MachineUi(providers.db, runs, machines.forward_port),
                    versions=versions,
                ),
            )
            try:
                machine = await machines.provision(AGENT)
                await channel.open(
                    AGENT, Path(machine.paths.channel_socket), machine.idmap_base
                )
                await machines.start(AGENT)
                live = Live(
                    config,
                    incus,
                    machines,
                    channel,
                    machine,
                    providers,
                    h,
                    seen,
                    endpoints,
                    versions,
                    wakes,
                )
                await _wait_running(live)
                yield live
            finally:
                await versions.close()
                await channel.close_all()
                await machines.remove(AGENT)
                await incus.close()
                await providers.close()
                os.environ.pop("HAGENT_HA_TOKEN", None)


async def test_a_machine_runs_the_default_image(live: Live) -> None:
    assert await live.machines.state(AGENT) == "running"
    code, out, _ = await sh(live, "cat /etc/os-release")
    assert code == 0
    assert "trixie" in out


async def test_no_network_interface_except_lo(live: Live) -> None:
    code, out, _ = await sh(live, "ls /sys/class/net")
    assert code == 0
    assert out.split() == ["lo"]
    code, _, _ = await sh(live, "curl -s -m 5 http://1.1.1.1/ >/dev/null")
    assert code != 0


async def test_the_channel_round_trip(live: Live) -> None:
    for url in (
        "--unix-socket /run/hagent/hagent.sock http://hagent/self",
        "http://127.0.0.1:3180/self",
    ):
        code, out, err = await sh(live, f"curl -s -f {url}")
        assert code == 0, err
        data = json.loads(out)
        assert data["agent_id"] == AGENT
        assert data["seen"] == AGENT
    code, out, _ = await sh(live, "curl -s -i -X POST http://127.0.0.1:3180/a2a/x")
    assert "501" in out.splitlines()[0]
    assert "x-should-retry: false" in out.lower()
    # Root in the machine owns the socket, and cannot replace it.
    code, out, _ = await sh(live, "stat -c %U /run/hagent/hagent.sock")
    assert out.strip() == "root"
    code, _, _ = await sh(live, "rm /run/hagent/hagent.sock")
    assert code != 0


async def test_a_model_call_from_the_machine(live: Live) -> None:
    """TASK-210.4: a model call with the dummy key goes out with the key of
    the app, and the reply holds no key."""
    body = json.dumps(
        {"model": "openai/gpt-4o-mini", "messages": [{"role": "user", "content": "Hi"}]}
    )
    code, out, err = await sh(
        live,
        "curl -s -i -H 'Authorization: Bearer hagent'"
        " -H 'content-type: application/json'"
        f" -d '{body}' http://127.0.0.1:3180/llm/openai/v1/chat/completions",
    )
    assert code == 0, err
    assert " 200" in out.splitlines()[0]
    assert "Blue." in out
    assert CANARY not in out
    assert live.upstream[-1].headers["authorization"] == f"Bearer {CANARY}"
    rows = await live.providers.calls()
    assert rows[-1]["agent_id"] == AGENT
    assert rows[-1]["status"] == "ok"
    state = await live.providers.component.meter.budget_state("harness:machine")
    assert state.spent_usd > 0


async def test_an_ha_read_from_the_machine(live: Live) -> None:
    """TASK-210.4: the HA states hold only the read scope; an entity outside
    it is not found."""
    code, out, err = await sh(live, "curl -s -f http://127.0.0.1:3180/ha/api/states")
    assert code == 0, err
    assert sorted(s["entity_id"] for s in json.loads(out)) == KITCHEN_IDS
    code, out, _ = await sh(
        live,
        "curl -s -o /dev/null -w '%{http_code}'"
        " http://127.0.0.1:3180/ha/api/states/light.lounge",
    )
    assert out.strip() == "404"


# A minimal AG-UI agent in Perl: the image has perl-base (Essential in
# Debian), but no Python. It answers each run with "Echo: <text>" and
# the result event of hagent. It reads the request with regular
# expressions: enough for the one request of the test.
AGUI_AGENT = r"""
use strict;
use IO::Socket::INET;
my $s = IO::Socket::INET->new(
    LocalAddr => "127.0.0.1", LocalPort => 8123, Listen => 5, ReuseAddr => 1
) or die "listen: $!";
while (my $c = $s->accept) {
    my $req = <$c>;
    my $len = 0;
    while (defined(my $line = <$c>)) {
        $line =~ s/\r?\n$//;
        last if $line eq "";
        $len = $1 if $line =~ /^content-length:\s*(\d+)/i;
    }
    my $body = "";
    read($c, $body, $len) if $len;
    if ($req !~ /^POST /) {
        print $c "HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n"
            . "Connection: close\r\n\r\n";
        close $c;
        next;
    }
    my ($thread) = $body =~ /"threadId":\s*"([^"]*)"/;
    my ($run) = $body =~ /"runId":\s*"([^"]*)"/;
    my @texts = $body =~ /"content":\s*"([^"]*)"/g;
    my $text = $texts[-1];
    my ($source) = $body =~ /"source":\s*"([^"]*)"/;
    my $ids = qq("threadId": "$thread", "runId": "$run");
    print $c "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
        . "Connection: close\r\n\r\n";
    for my $e (
        qq({"type": "RUN_STARTED", $ids}),
        qq({"type": "TEXT_MESSAGE_START", "messageId": "m1", "role": "assistant"}),
        qq({"type": "TEXT_MESSAGE_CONTENT", "messageId": "m1", "delta": "Echo: $text"}),
        qq({"type": "TEXT_MESSAGE_END", "messageId": "m1"}),
        qq({"type": "CUSTOM", "name": "hagent.result",)
            . qq( "value": {"echo": "$text", "source": "$source"}}),
        qq({"type": "RUN_FINISHED", $ids}),
    ) {
        print $c "data: $e\n\n";
    }
    close $c;
}
"""


async def test_an_agui_round_trip(live: Live) -> None:
    """TASK-210.5: the app runs one chat on the agui port of the machine."""
    code, _, err = await sh(live, "command -v perl")
    assert code == 0, err
    script = base64.b64encode(AGUI_AGENT.encode()).decode()
    code, _, err = await sh(
        live,
        f"echo {script} | base64 -d > /root/agui.pl && "
        "systemd-run --unit=agui-test perl /root/agui.pl",
    )
    assert code == 0, err
    code, out, err = await sh(
        live,
        "for i in $(seq 1 50); do"
        " curl -s -o /dev/null http://127.0.0.1:8123/ && break;"
        " sleep 0.2; done; curl -s -f -X PUT -H 'content-type: application/json'"
        ' -d \'{"mode": "agui", "port": 8123}\''
        " http://127.0.0.1:3180/ports/chat",
    )
    assert code == 0, (out, err)
    # The outer shell forwarded the port into the host directory.
    assert Path(live.machines.port_path(AGENT, "agui")).exists()  # noqa: ASYNC240
    state = await live.endpoints.run(
        AGENT,
        thread=agui.thread_id(AGENT),
        text="hello machine",
        hagent={"source": "chat"},
        invocation_id=None,
        source="chat",
    )
    assert state.status == "finished", state.error
    assert state.last_text() == "Echo: hello machine"
    assert state.outcome() == {"echo": "hello machine", "source": "chat"}

    def runs(conn: Any) -> list[dict[str, Any]]:
        return agui_runs.agent_runs(conn, AGENT, None, None)

    recorded = await live.providers.db.run(runs)
    assert any(r["run_id"] == state.run_id for r in recorded)


async def test_a_revert_shows_the_broken_version_at_mnt_broken(
    live: Live,
) -> None:
    """TASK-210.7, AC #1: the operator reverts the machine, and the agent
    reads its old files at /mnt/broken. The later tests expect a machine
    without versions, so the test removes /mnt/broken and each version
    also after a failure (review N6)."""
    finished = False
    try:
        await _revert_scenario(live)
        finished = True
    finally:
        # After a failure, the cleanup stays quiet so that the first error
        # shows. After a success, a cleanup error fails the test.
        errors: list[Exception] = []
        try:
            await live.versions.unmount(AGENT)
        except Exception as err:
            errors.append(err)
        for snap in await live.machines.snapshots(AGENT):
            try:
                await live.versions.delete(AGENT, str(snap["name"]))
            except Exception as err:
                errors.append(err)
        left = [s["name"] for s in await live.machines.snapshots(AGENT)]
        if finished:
            assert errors == []
            assert left == []


async def _revert_scenario(live: Live) -> None:  # noqa: PLR0915 - one scenario
    url = "http://127.0.0.1:3180"
    code, _, err = await sh(
        live,
        "printf good > /root/state.txt && printf key > /root/secret.txt"
        " && chmod 600 /root/secret.txt",
    )
    assert code == 0, err
    code, out, err = await sh(
        live,
        "curl -s -f -H 'content-type: application/json'"
        f' -d \'{{"label": "good"}}\' {url}/versions',
    )
    assert code == 0, err
    good = json.loads(out)
    assert good["reason"] == "agent"
    code, out, _ = await sh(live, f"curl -s -f {url}/versions")
    listing = json.loads(out)
    assert [v["id"] for v in listing["versions"]] == [good["id"]]
    assert listing["disk_cap_bytes"] == live.config.version_cap_bytes
    code, _, err = await sh(
        live,
        "curl -s -f -X PUT -H 'content-type: application/json'"
        f' -d \'{{"exclude": ["/root/junk/**"]}}\' {url}/backup',
    )
    assert code == 0, err
    # The agent cannot revert or delete.
    code, out, _ = await sh(
        live, f"curl -s -o /dev/null -w '%{{http_code}}' -X DELETE {url}/versions/x"
    )
    assert out.strip() == "405"
    # The agent breaks its state.
    code, _, err = await sh(
        live,
        "printf broken > /root/state.txt && mkdir -p /root/junk"
        " && printf junk > /root/junk/big",
    )
    assert code == 0, err

    result = await live.versions.revert(AGENT, good["id"], mount_broken=True)
    assert result.started and result.mounted
    await _wait_running(live)

    _, out, _ = await sh(live, "cat /root/state.txt")
    assert out == "good"
    _, out, _ = await sh(live, "cat /mnt/broken/root/state.txt")
    assert out == "broken"
    # Correct owners (shift=true): root reads a file with mode 0600.
    _, out, _ = await sh(live, "stat -c '%U %a' /mnt/broken/root/secret.txt")
    assert out.strip() == "root 600"
    _, out, _ = await sh(live, "cat /mnt/broken/root/secret.txt")
    assert out == "key"
    code, _, _ = await sh(live, "touch /mnt/broken/x")
    assert code != 0
    code, _, _ = await sh(live, "mount -o remount,rw /mnt/broken")
    assert code != 0
    # A restart keeps /mnt/broken.
    await live.machines.stop(AGENT)
    await live.machines.start(AGENT)
    await _wait_running(live)
    _, out, _ = await sh(live, "cat /mnt/broken/root/state.txt")
    assert out == "broken"
    await asyncio.sleep(0.1)
    assert live.wakes and live.wakes[-1]["broken_version"] == result.broken

    # AC #3: the export of the broken version from its real snapshot path
    # leaves out the backup exclusions.
    root = Path(live.versions.snapshot_root(AGENT, result.broken))
    out_file = io.BytesIO()
    patterns = await live.versions.exclude(AGENT)
    await asyncio.to_thread(write_export, root, patterns, out_file)
    out_file.seek(0)
    with tarfile.open(fileobj=out_file, mode="r:gz") as tar:
        names = set(tar.getnames())
        state = tar.extractfile("root/state.txt")
        assert state is not None
        assert state.read() == b"broken"
        assert tar.getmember("root/secret.txt").uid == 0
    assert "root/junk" in names
    assert "root/junk/big" not in names
    assert "etc/os-release" in names

    # The operator removes /mnt/broken and the broken version.
    assert await live.versions.unmount(AGENT)
    code, _, _ = await sh(live, "test -e /mnt/broken/root/state.txt")
    assert code != 0
    await live.versions.delete(AGENT, result.broken)
    names_left = {s["name"] for s in await live.machines.snapshots(AGENT)}
    assert names_left == {good["id"]}


async def test_opt_hagent_is_read_only(live: Live) -> None:
    code, out, _ = await sh(live, "ls /opt/hagent")
    assert out.split() == ["env", "hagent"]
    code, _, _ = await sh(live, "touch /opt/hagent/x")
    assert code != 0
    code, _, _ = await sh(live, "mount -o remount,rw /opt/hagent")
    assert code != 0


async def test_no_app_secret_is_visible(live: Live) -> None:
    # The canary is in the environment of the outer shell (the stand-in
    # for the app). It must not reach the machine.
    script = (
        f"grep -rs -l {CANARY} /proc/[0-9]*/environ /opt/hagent /run/hagent /etc "
        "/root /home 2>/dev/null; true"
    )
    _, out, _ = await sh(live, script)
    assert out.strip() == ""
    _code, out, _ = await sh(live, "cat /proc/self/mountinfo")
    assert "/var/lib/hagent " not in out
    assert "/data " not in out
    assert "incus/unix.socket" not in out
    _, out, _ = await sh(live, "cat /opt/hagent/env")
    for line in out.splitlines():
        _, value = line.split("=", 1)
        assert CANARY not in value


async def test_root_cannot_raise_a_limit(live: Live) -> None:
    name = live.machine.name
    before = {f: _host_cgroup(name, f) for f in ("memory.max", "cpu.max", "pids.max")}
    assert before["memory.max"] == str(MEMORY_MIB * 1024 * 1024)
    assert before["cpu.max"] == f"{CPU_PERCENT * 1000} 100000"
    assert before["pids.max"] == str(PROCESSES)
    for file, value in (
        ("memory.max", "max"),
        ("cpu.max", "max 100000"),
        ("pids.max", "max"),
    ):
        await sh(live, f"echo '{value}' > /sys/fs/cgroup/{file}")
    # A child cgroup with a higher limit does not help either.
    code, _, _ = await sh(
        live,
        "mkdir -p /sys/fs/cgroup/esc && echo 4G > /sys/fs/cgroup/esc/memory.max "
        "&& echo $$ > /sys/fs/cgroup/esc/cgroup.procs "
        f"&& head -c {MEMORY_MIB * 3}M /dev/zero | tail > /dev/null",
    )
    assert code != 0
    after = {f: _host_cgroup(name, f) for f in before}
    assert after == before
    events = _host_cgroup(name, "memory.events")
    assert "oom_kill 0" not in events
    # The disk limit is outside the machine (the size of the root device).
    data = await live.incus.instance(name)
    size_before = data["devices"]["root"]["size"]
    await sh(live, "btrfs qgroup limit none / 2>/dev/null; true")
    assert (await live.incus.instance(name))["devices"]["root"]["size"] == size_before


async def test_limits_stop_a_runaway_without_effect_on_the_app(live: Live) -> None:
    # A fork bomb stops at the process limit: the host counts each refused
    # fork in ``pids.events``. The short sleeps end by themselves.
    await sh(
        live,
        "(for i in $(seq 1 300); do sleep 3 & done) 2>/dev/null; true",
    )
    events = _host_cgroup(live.machine.name, "pids.events")
    assert "max 0" not in events
    await asyncio.sleep(4)
    # The memory hog is killed by the OOM killer of the machine.
    code, _, _ = await sh(
        live, f"head -c {MEMORY_MIB * 3}M /dev/zero | tail >/dev/null"
    )
    assert code != 0
    # The channel (the app side) still answers.
    code, out, _ = await sh(live, "curl -s -f http://127.0.0.1:3180/self")
    assert code == 0
    assert json.loads(out)["agent_id"] == AGENT


async def test_a_full_disk_stops_writes_and_gets_the_reserve(live: Live) -> None:
    code, _, err = await sh(
        live,
        f"dd if=/dev/urandom of=/root/fill bs=1M count={(DISK_GIB + 1) * 1024} "
        "status=none",
    )
    assert code != 0
    # Incus writes the exec output log into the volume of the instance
    # (containers/<name>/exec-output), so a full volume can cut the
    # message of dd after its first bytes.
    assert "quota" in err.lower() or "space" in err.lower() or err.startswith("dd:")
    await live.machines.stop(AGENT)
    result = await live.machines.start(AGENT)
    assert await live.machines.state(AGENT) == "running"
    await _wait_running(live)
    data = await live.incus.instance(live.machine.name)
    # The patch kept each device of the outer shell, and the forwarded
    # port of the AG-UI test (TASK-210.5).
    devices = set(data["devices"])
    assert {"root", "hagent-opt", "hagent-channel"} <= devices
    assert devices - {"root", "hagent-opt", "hagent-channel"} <= set(PORT_DEVICES)
    # A full btrfs volume cannot start: Incus writes backup.yaml into it.
    assert result.grew
    reserve = live.config.root_size_bytes(reserve=True)
    assert data["devices"]["root"]["size"] == f"{reserve}B"
    await sh(live, "rm -f /root/fill")


async def test_the_idmap_and_the_socket_owner_survive_a_restart(live: Live) -> None:
    await live.machines.stop(AGENT)
    await live.machines.start(AGENT)
    await _wait_running(live)
    data = await live.incus.instance(live.machine.name)
    assert data["config"]["volatile.idmap.base"] == str(live.machine.idmap_base)
    code, out, _ = await sh(live, "stat -c %U /run/hagent/hagent.sock")
    assert out.strip() == "root"
    code, out, _ = await sh(live, "curl -s -f http://127.0.0.1:3180/self")
    assert code == 0


async def test_a_host_user_cannot_reach_the_channel(live: Live) -> None:
    assert live.config.channels_dir.stat().st_mode & 0o777 == 0o711
    folder = os.stat(live.machine.paths.channel_dir)  # noqa: PTH116
    assert folder.st_mode & 0o777 == 0o700
    assert folder.st_uid == live.machine.idmap_base
    sock = live.machine.paths.channel_socket
    probe = (
        f"import socket, sys\ns = socket.socket(socket.AF_UNIX)\ns.connect({sock!r})\n"
    )
    # nobody (65534) stands in for any local user of the sandbox host.
    found = await asyncio.to_thread(
        subprocess.run,
        [
            "/usr/bin/setpriv",
            "--reuid=65534",
            "--regid=65534",
            "--clear-groups",
            "/usr/bin/python3",
            "-c",
            probe,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert found.returncode != 0
    assert "PermissionError" in found.stderr
    # The machine still reaches it (the round trip test covers TCP too).
    code, _, _ = await sh(
        live, "curl -s -f --unix-socket /run/hagent/hagent.sock http://hagent/self"
    )
    assert code == 0


async def test_the_machine_has_no_guest_api(live: Live) -> None:
    code, _, _ = await sh(live, "test -e /dev/incus")
    assert code != 0


async def test_incus_takes_a_pinned_base_that_is_in_use(live: Live) -> None:
    # Incus does not check a pinned base against other instances, so the
    # install lock and the overlap test of the outer shell must (review S1).
    paths = paths_for(live.config, "h210t-dup")
    body = {
        "name": paths.machine,
        "type": "container",
        "source": {"type": "image", "alias": paths.image},
        "profiles": [],
        "config": live.machines._instance_config("dup", live.machine.idmap_base, paths),
        "devices": live.machines._devices(paths, reserve=False),
    }
    try:
        await live.incus.create(body, paths)
        data = await live.incus.instance(paths.machine)
        assert data["config"]["security.idmap.base"] == str(live.machine.idmap_base)
    finally:
        await live.incus.delete(paths.machine, paths)


async def test_no_foreign_range_in_the_hagent_range(live: Live) -> None:
    instances = await live.incus.instances()
    assert foreign_overlaps(live.config, instances) == []
    # The machine counts as an isolated range of its own size.
    mine = [r for r in used_idmap_ranges(instances) if r.instance == live.machine.name]
    assert {(r.base, r.size) for r in mine} == {(live.machine.idmap_base, 65536)}
