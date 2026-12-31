"""TASK-210.3: the outer shell on a real Incus server.

The module runs only with ``HAGENT_INCUS_TEST=1`` and an Incus socket. It
needs root on the sandbox host (the Incus admin socket and the host
cgroup files). ``HAGENT_INCUS_IMAGE_FILE`` is the path of a published image
file: the module imports it with the code of the app and removes it at the
end. ``HAGENT_INCUS_POOL`` is the pool (default ``machines``). The module uses
small limits, and machines with the name prefix ``h210t-``. It removes its
machines at the end.

It covers:

- TASK-264.2: Incus takes the image file with the metadata of hagent, and a
  machine runs with it (AC #1);
- no app data, key or token is visible inside the machine (AC #2);
- limits stop a runaway machine, and the channel still answers (AC #3);
- no network interface except ``lo`` (AC #5);
- root in the machine cannot raise its memory, CPU, process or disk limit
  (AC #6);
- the channel round trip over the socket and over TCP, and the socket owner
  after a restart;
- TASK-210.38: a machine with a full disk always starts, and root in it gets
  no more disk;
- TASK-210.32: the disk limit of a machine holds after a revert and a version
  removal of another machine. The module runs the host script
  ``deploy/machine/hagent-qgroup-check.sh --watch`` of this tree;
- a host user other than root cannot reach the channel socket, and the
  machine has no ``/dev/incus`` (review S4, nit);
- Incus takes a second instance with a pinned base that is in use, so
  the outer shell must never hand one out (review S1);
- TASK-210.4: one model call through a fake provider and one HA read
  through the fake HA, from inside the machine. The key of the app never
  shows in the machine.
- TASK-210.8: a systemd timer stays after a restart of the machine.
- TASK-210.7: the agent saves a version through the channel. The
  operator reverts to it with the broken version at ``/mnt/broken``: the
  agent reads its old files there with their owners, root cannot write
  or remount it, and a restart keeps it. The export of the broken
  version from its real snapshot path leaves out the backup exclusions.
- TASK-210.21: ``/hagent/run`` is read-only and updates in place. A machine
  that runs gets the device with no restart. A file or a symlink at
  ``/hagent/run`` never stops the machine: it starts, if necessary without
  the directory.
- TASK-256: ``/hagent`` holds three read-only mounts, ``ipc/``, ``bin/`` and
  ``run/``, and root in the machine cannot change them. A file at ``/hagent``
  never stops the machine.
- TASK-259: the three folders are locked read-only disk devices, and host root owns
  them. A machine with the mounts of an earlier app gets the present mounts at its
  next start and at a revert.
- TASK-210.14: the operator reads the files of the machine through the SFTP
  call of Incus. Links to ``/``, to ``/proc``, to a device and to a path of
  the host stay inside the machine, also while the machine changes them. A
  FIFO, a sparse file of 1 TB and a directory with 100,000 entries end
  inside the limits. A stop of the machine ends a view and a download, and a
  view never holds the disk of a machine that stops.
- TASK-239: a stop during a download ends the SFTP session first, so the
  stop takes less than 10 s.
- TASK-210.9: a stop by the app, a stop by a program on the host, a power-off
  inside the machine, a restart inside it and an OOM kill each give one state
  record with its cause.
- TASK-210.24: the app reads the journal of the machine with its real
  ``journalctl``: the level, the source and the next lines. A program in its
  place that writes or waits without end stops at the limits, and Incus ends
  it.
- TASK-210.25: the gauges, the processes and the open ports of the machine. A
  read while the machine stops and starts gives a state, not an error.
- TASK-210.39: the egress proxy is the only way out of the machine. There is no
  other route and no DNS, also after root in the machine makes an interface. A
  listed host works through the proxy variables, for root and for another user,
  and after a restart. A machine that runs gets the device with no restart. A
  program on port 3128 does not stop the machine. Incus tells the networks of
  the host. The test needs no internet: the resolver is a fake, and each
  connection goes to a local server.
- TASK-210.40: a listed name that resolves into a refused network of the
  setting gets 403, and a change of the setting closes an open tunnel.
- TASK-210.6: a port device with ``bind=host`` forwards a socket in the host
  directory of the machine to the loopback of the machine. Another host user
  cannot reach the socket. Root in the machine cannot delete or replace it,
  and cannot connect to it. The forward survives a
  restart, and a removal ends it. The allowlist refuses a port device that
  listens on a host address or connects outside the machine.
- TASK-210.43: root in the machine cannot make a btrfs subvolume or a
  snapshot (each ioctl, each ABI), so a machine at its disk limit cannot
  write more through one. A version without the filter gets it back at a
  revert, and the limit holds after the revert and each version removal.
  A machine that runs without the filter restarts at the next start of the
  app. The filter holds the whole default policy of Incus. A kernel with
  x32 refuses the ioctls there too (skipped without x32).
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import hashlib
import io
import ipaddress
import json
import os
import shlex
import socket
import stat
import subprocess
import tarfile
import tempfile
import textwrap
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import aiohttp
import httpx2
import pytest
import pytest_asyncio
from hagent_app.agents import AgentDefinition
from hagent_app.common.egress_hosts import IPAddress, IPNetwork
from hagent_app.machine import egress as egress_module
from hagent_app.machine import egress_log
from hagent_app.machine.allowlist import (
    BIN_DEVICE,
    EGRESS_DEVICE,
    IPC_DEVICE,
    RAW_SECCOMP,
    RUN_DEVICE,
    ForbiddenConfigError,
    folder_devices,
    is_port_device,
    paths_for,
)
from hagent_app.machine.browse import BrowseError, Limits, MachineFiles, path_token
from hagent_app.machine.channel import ChannelServer, ChannelServices
from hagent_app.machine.client_dir import write_bin_dir
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.egress import Egress, HostNetworks, Stream
from hagent_app.machine.endpoint import Endpoints
from hagent_app.machine.export import write_export
from hagent_app.machine.ha_api import HAGateway, HAServices
from hagent_app.machine.image_tar import inspect
from hagent_app.machine.images import Image, metadata_tar, size_mib
from hagent_app.machine.inbox import Inbox
from hagent_app.machine.incus import IncusClient, IncusError
from hagent_app.machine.journal import AGENT_UNITS, LogLimits, MachineLogs
from hagent_app.machine.lifecycle import (
    Machine,
    Machines,
    foreign_overlaps,
    used_idmap_ranges,
)
from hagent_app.machine.messages import Messages
from hagent_app.machine.metadata import write_set
from hagent_app.machine.monitor import MachineMonitor
from hagent_app.machine.pool import FULL_BYTES, SYSFS, PoolState, filesystem_id
from hagent_app.machine.sockets import give_socket
from hagent_app.machine.states import Record, StateRecords, caused, records
from hagent_app.machine.traces import Traces
from hagent_app.machine.ui import MachineUi
from hagent_app.machine.versions import MachineVersions, VersionError
from helpers.fake_providers import OPENAI_BASE
from helpers.providers_env import ProvidersEnv
from helpers.tools import Harness, harness

SOCKET = os.environ.get("HAGENT_INCUS_SOCKET", "/var/lib/incus/unix.socket")
POOL = os.environ.get("HAGENT_INCUS_POOL", "machines")
IMAGE = os.environ.get("HAGENT_INCUS_IMAGE_FILE", "")
pytestmark = [
    pytest.mark.skipif(
        os.environ.get("HAGENT_INCUS_TEST") != "1"
        or not Path(SOCKET).exists()
        or not Path(IMAGE).is_file(),
        reason="needs HAGENT_INCUS_TEST=1, HAGENT_INCUS_IMAGE_FILE and an Incus socket",
    ),
    # One machine for the module: the tests share its event loop.
    pytest.mark.asyncio(loop_scope="module"),
]

AGENT = "inttest1"
# A value that must never show in a machine: it stands in for the HA token
# and the provider keys of the app.
CANARY = "hagent-canary-3f9c1d7e"
MEMORY_MIB = 512
BUDGET_USD = 5.0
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
    image: Image
    machines: Machines
    channel: ChannelServer
    machine: Machine
    providers: ProvidersEnv
    ha: Harness
    upstream: list[httpx2.Request]
    endpoints: Endpoints
    versions: MachineVersions
    wakes: list[dict[str, Any]]
    inbox: Inbox
    messages: Messages


class _OneAgent:
    """The agent reader of the HA gateway: the agent of the fake home has
    another ID than the machine of the test."""

    def __init__(self, agent: Any) -> None:
        self._agent = agent

    async def get(self, _agent_id: str) -> Any:
        return self._agent


OPENAI_MODEL = "openai/gpt-4o-mini"
PYTHON = "/usr/bin/python3"


def _upstream(seen: list[httpx2.Request]) -> httpx2.MockTransport:
    """The fake provider: the chat completions of OpenAI."""

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        url = str(request.url)
        if url.startswith(f"{OPENAI_BASE}/chat/completions"):
            return httpx2.Response(200, json=CHAT_REPLY)
        return httpx2.Response(404, json={"error": {"message": f"no fake: {url}"}})

    return httpx2.MockTransport(handle)


def _machine_agent(conn: Any, agent_id: str = AGENT) -> None:
    with conn:
        conn.execute(
            "INSERT INTO agents (id, name, enabled, current_version, created_at,"
            " updated_at, kind) VALUES (?1, ?1, 1, 1, '2026-12-09', '2026-12-09',"
            " 'machine')",
            (agent_id,),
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
        # The exit code, not the output: Incus records the output of ``sh`` in
        # the volume of the machine, so a machine with a full disk gives none.
        code, _, _ = await sh(
            live, "systemctl is-system-running | grep -qxE 'running|degraded'"
        )
        if code == 0:
            return
        await asyncio.sleep(1)
    msg = "the machine did not finish its boot"
    raise AssertionError(msg)


@pytest.fixture(scope="module")
def host_script() -> Iterator[None]:
    """Run the host script of this tree, as the systemd service does. At the
    end, the switch of the pool gets its old value back."""
    script = Path(__file__).parents[3] / "deploy" / "machine" / "hagent-qgroup-check.sh"
    pool = f"/var/lib/incus/storage-pools/{POOL}"
    switch = SYSFS / filesystem_id(Path(pool)) / "quota_override"
    before = switch.read_text()
    with tempfile.TemporaryDirectory(prefix="h210t-", dir="/tmp") as folder:
        env = {**os.environ, "POOL_PATH": pool, "STATUS": f"{folder}/status.json"}
        process = subprocess.Popen(["/bin/sh", str(script), "--watch"], env=env)  # noqa: S603
        try:
            yield
        finally:
            process.terminate()
            process.wait(timeout=90)
            switch.write_text(before)


async def _import(incus: IncusClient, path: Path) -> tuple[Image, bool]:
    """Import the image file as ``Images`` does. False: Incus had it already."""

    def read() -> tuple[int, bytes, str]:
        with path.open("rb") as handle:
            sha256 = hashlib.file_digest(handle, "sha256").hexdigest()
            metadata = metadata_tar(sha256)
            handle.seek(0)
            both = hashlib.sha256(metadata)
            while chunk := handle.read(1024 * 1024):
                both.update(chunk)
        return inspect(path)["size"], metadata, both.hexdigest()

    size, metadata, fingerprint = await asyncio.to_thread(read)
    found = await incus.own_image(fingerprint)
    if not found:
        await incus.import_image(metadata, path, fingerprint)
        assert await incus.own_image(fingerprint)
    return Image(fingerprint, size), not found


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def live(host_script: None) -> AsyncIterator[Live]:
    os.environ["HAGENT_HA_TOKEN"] = CANARY
    with tempfile.TemporaryDirectory(prefix="h210t-", dir="/tmp") as root:
        os.chmod(root, 0o755)  # noqa: PTH101, S103 - Incus reads it
        config = MachineConfig(
            incus_socket=SOCKET,
            pool=POOL,
            pool_dir=f"/var/lib/incus/storage-pools/{POOL}",
            root_dir=root,
            name_prefix="h210t-",
            idmap_base_first=510_000_000,
            memory_mib=MEMORY_MIB,
            cpu_percent=CPU_PERCENT,
            processes=PROCESSES,
            disk_gib=DISK_GIB,
        )
        write_bin_dir(config.bin_dir)
        incus = IncusClient(config)
        machines = Machines(config, incus)
        image, added = await _import(incus, Path(IMAGE))

        async def image_of(_agent_id: str) -> Image:
            return image

        machines.image_of = image_of
        machines.image_mib_of = lambda _id: size_mib(image.size)

        async def facts(agent_id: str) -> dict[str, Any] | None:
            return {
                "name": "Integration",
                "kind": "machine",
                "seen": agent_id,
                "models": [OPENAI_MODEL],
                "chat_model": {"key": OPENAI_MODEL, "problem": None},
                "operator_instructions": "Answer in one line.",
            }

        seen: list[httpx2.Request] = []
        (Path(root) / "ha").mkdir()
        providers = await ProvidersEnv.start(
            Path(root) / "providers",
            None,
            {
                "openai_api_key": CANARY,
                "anthropic_api_key": f"{CANARY}-a",
                # Pydantic AI reserves the full output limit of the model
                # (2.56 USD for the Anthropic call): above the default
                # budget of 0.50 USD.
                "agent_daily_budget_usd": BUDGET_USD,
                "installation_daily_budget_usd": 10 * BUDGET_USD,
            },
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
                    grounds=h.grounds,
                    executor=lambda: h.executor,
                    registry=lambda: h.registry,
                    audit=lambda: h.audit,
                )
            )
            endpoints = Endpoints(providers.db, machines.port_path)
            locks: dict[str, asyncio.Lock] = {}
            wakes: list[dict[str, Any]] = []

            async def agent_on(_agent_id: str) -> bool:
                return True

            def wake(_conn: Any, _agent_id: str, event: dict[str, Any]) -> None:
                wakes.append(event)

            versions = MachineVersions(
                providers.db,
                config,
                machines,
                lambda a: locks.setdefault(a, asyncio.Lock()),
                agent_on=agent_on,
                wake=wake,
            )
            inbox = Inbox(providers.db)
            messages = Messages(providers.db, inbox)
            channel = ChannelServer(
                facts,
                ChannelServices(
                    inbox=inbox,
                    messages=messages,
                    traces=Traces(providers.db),
                    relay=providers.component.relay,
                    ha=gateway,
                    ha_client=h.client,
                    ui=MachineUi(providers.db, machines.forward_port),
                    versions=versions,
                    # The channel lists the open requests only with this check.
                    agent_on=agent_on,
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
                    image,
                    machines,
                    channel,
                    machine,
                    providers,
                    h,
                    seen,
                    endpoints,
                    versions,
                    wakes,
                    inbox,
                    messages,
                )
                await _wait_running(live)
                yield live
            finally:
                await channel.close_all()
                await machines.remove(AGENT)
                if added:
                    await incus.delete_image(image.fingerprint)
                await incus.close()
                await providers.close()
                os.environ.pop("HAGENT_HA_TOKEN", None)


async def test_a_machine_runs_the_imported_image(live: Live) -> None:
    assert await live.machines.state(AGENT) == "running"
    code, out, _ = await sh(live, "cat /etc/os-release")
    assert code == 0
    assert "ID=" in out
    # The templates of hagent give the machine its name.
    code, out, _ = await sh(live, "cat /etc/hostname && getent hosts $(hostname)")
    assert code == 0
    assert out.split()[0] == live.machine.name


async def test_no_network_interface_except_lo(live: Live) -> None:
    code, out, _ = await sh(live, "ls /sys/class/net")
    assert code == 0
    assert out.split() == ["lo"]
    code, _, _ = await sh(live, "curl -s -m 5 http://1.1.1.1/ >/dev/null")
    assert code != 0


async def test_the_channel_round_trip(live: Live) -> None:
    for url in (
        "--unix-socket /hagent/ipc/hagent.sock http://hagent/self",
        "http://127.0.0.1:3180/self",
    ):
        code, out, err = await sh(live, f"curl -s -f {url}")
        assert code == 0, err
        data = json.loads(out)
        assert data["agent_id"] == AGENT
        assert data["seen"] == AGENT
    # The A2A routes came with TASK-210.6. This fixture has no A2A service,
    # so the channel answers 404 (test_machine_a2a.py tests the routes).
    code, out, _ = await sh(live, "curl -s -i -X POST http://127.0.0.1:3180/a2a/x")
    assert " 404 " in out.splitlines()[0]
    # Root in the machine owns the socket, and cannot replace it.
    code, out, _ = await sh(live, "stat -c %U /hagent/ipc/hagent.sock")
    assert out.strip() == "root"
    code, _, _ = await sh(live, "rm /hagent/ipc/hagent.sock")
    assert code != 0


async def test_the_default_agent_waits_at_the_socket(live: Live) -> None:
    """TASK-259 AC #3: the default agent has no other way to the channel than the
    socket, and it holds one request for its next inbox item."""
    for _ in range(60):
        if live.channel._requests.get(AGENT):
            break
        await asyncio.sleep(1)
    assert live.channel._requests.get(AGENT)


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


ENV_VALUES = {
    "OPENAI_BASE_URL": "http://127.0.0.1:3180/llm/openai/v1",
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:3180/llm/anthropic",
    "HTTPS_PROXY": "http://127.0.0.1:3128",
}


async def test_the_image_loads_the_env_for_services_and_login_shells(
    live: Live,
) -> None:
    """TASK-210.8, design-machine section 3.3."""
    for name, value in ENV_VALUES.items():
        _, out, _ = await sh(live, f"bash -lc 'printenv {name}'")
        assert out.strip() == value
        code, out, err = await sh(
            live, f"systemd-run --quiet --wait --pipe printenv {name}"
        )
        assert code == 0, err
        assert out.strip() == value
    # TASK-256: no stub program and no /opt/hagent.
    code, _, _ = await sh(live, "test -e /usr/bin/hagent || test -e /opt/hagent")
    assert code != 0


# A timer that the agent adds: it writes a line at each start of the
# machine.
# systemd can run a timer up to one minute late (AccuracySec), at a time
# that depends on the machine ID. Without AccuracySec=1s, the timer ran 2 to
# 40 seconds after the start on the VM (TASK-210.38).
TIMER = (
    r"printf '[Service]\nType=oneshot\n"
    r"ExecStart=/bin/sh -c \042echo tick >> /root/ticks\042\n'"
    " > /etc/systemd/system/tick.service && "
    r"printf '[Timer]\nOnStartupSec=2s\nAccuracySec=1s\n\n"
    r"[Install]\nWantedBy=timers.target\n'"
    " > /etc/systemd/system/tick.timer && "
    "systemctl daemon-reload && systemctl enable --now tick.timer && echo timer"
)


async def test_a_timer_survives_a_restart(live: Live) -> None:
    """TASK-210.8 AC #2: a systemd timer that an agent adds runs again after a
    restart of the machine."""
    code, _, err = await sh(live, TIMER)
    assert code == 0, err
    _, out, _ = await sh(live, "systemctl is-enabled tick.timer")
    assert out.strip() == "enabled"
    await sh(live, "rm -f /root/ticks")
    await live.machines.stop(AGENT)
    await live.machines.start(AGENT)
    await _wait_running(live)
    _, out, _ = await sh(live, "systemctl is-enabled tick.timer")
    assert out.strip() == "enabled"
    for _ in range(30):
        code, _, _ = await sh(live, "test -s /root/ticks")
        if code == 0:
            break
        await asyncio.sleep(1)
    assert code == 0, "the timer did not run after the restart"


# Root fills the disk to the last block: one large file, then small files.
FILL = (
    f"dd if=/dev/urandom of=/root/fill bs=1M count={(DISK_GIB + 1) * 1024} status=none;"
    " i=0; while [ $i -lt 2000 ]; do head -c 4096 /dev/urandom > /root/fill.$i"
    " || break; i=$((i+1)); done; sync; test $i -lt 2000"
)


# The switch lets Incus pass the limit with its own small files, for example
# ``backup.yaml``. The volume was 8 KiB above its limit in one measured run.
INCUS_BYTES = 1024 * 1024


async def _good_pool(live: Live) -> None:
    """Wait until the cleaner of btrfs dropped each removed volume and the
    host script repaired the qgroups."""
    await asyncio.to_thread(
        subprocess.run,
        ["/usr/bin/btrfs", "subvolume", "sync", live.config.pool_dir],
        check=True,
        capture_output=True,
        timeout=120,
    )
    # The kernel sets the flag just after the end of the drop.
    await asyncio.sleep(1)
    good = PoolState(quota=True, consistent=True, override=True)
    for _ in range(120):
        if live.machines.pool.state() == good:
            return
        await asyncio.sleep(0.5)
    msg = f"the pool did not get good: {live.machines.pool.state()}"
    raise AssertionError(msg)


async def _fill(live: Live) -> int:
    """Fill the disk of the machine. Return the bytes in use."""
    code, _, err = await sh(live, FILL)
    assert code == 0, err
    use = await live.machines.disk_use(live.machine.agent_id)
    assert use is not None
    assert use.full
    assert use.used <= use.limit + INCUS_BYTES
    return use.used


async def _no_more_disk(live: Live, before: int) -> None:
    """Root in the machine cannot write 64 MiB more."""
    code, _, _ = await sh(
        live, "dd if=/dev/urandom of=/root/fill.more bs=1M count=64 status=none && sync"
    )
    assert code != 0
    use = await live.machines.disk_use(live.machine.agent_id)
    assert use is not None
    assert use.used <= use.limit + INCUS_BYTES
    assert use.used - before < FULL_BYTES


async def test_a_machine_with_a_full_disk_always_starts(live: Live) -> None:
    """TASK-210.38: Incus writes its own files into the volume of the machine.
    With the host switch, it can write them also when root filled the disk to
    the last block. Root gets no more disk with any number of restarts."""
    await _good_pool(live)
    try:
        used = await _fill(live)
        size = live.config.root_size_bytes(image_mib=size_mib(live.image.size))
        for _ in range(3):
            await live.machines.stop(AGENT)
            result = await live.machines.start(AGENT)
            assert not result.grew
            assert await live.machines.state(AGENT) == "running"
            await _wait_running(live)
            await _no_more_disk(live, used)
            code, _, _ = await sh(live, FILL)
            assert code == 0
        data = await live.incus.instance(live.machine.name)
        # No start changed the limit or a device of the outer shell.
        assert data["devices"]["root"]["size"] == f"{size}B"
        devices = set(data["devices"])
        fixed = {
            "root",
            "hagent-bin",
            "hagent-ipc",
            "hagent-run",
            "hagent-channel",
            "hagent-egress",
        }
        assert fixed <= devices
        assert all(is_port_device(d) for d in devices - fixed)
        # A version of a full machine works too.
        version = await live.versions.save(AGENT, "schedule")
        await live.versions.delete(AGENT, version.id)
        # A program in the machine makes room on its full disk.
        code, _, err = await sh(live, "rm -f /root/fill*; sync")
        assert code == 0, err
        code, _, err = await sh(live, "head -c 64M /dev/urandom > /root/ok && sync")
        assert code == 0, err
    finally:
        # The next tests use this machine.
        await sh(live, "rm -f /root/fill* /root/ok; sync")


async def test_the_disk_limit_holds_after_a_revert_of_another_machine(
    live: Live,
) -> None:
    """TASK-210.32: the first revert of a machine makes the qgroups of the pool
    inconsistent, when btrfs drops the old volume. The host script repairs
    them. No limit holds until the end of that repair, so the test waits for
    it. A version removal leaves the qgroups good, so there the limit holds at
    once. The shared machine stands in for any other machine of the pool."""
    await _good_pool(live)
    used = await _fill(live)
    try:
        async with _second_machine(live) as other:
            agent_id = other.machine.agent_id
            await live.versions._db.run(lambda conn: _machine_agent(conn, agent_id))
            await sh(other, "head -c 20M /dev/urandom > /root/x; sync")
            good = await live.versions.save(agent_id, "schedule")
            await sh(other, "head -c 20M /dev/urandom > /root/x; sync")
            result = await live.versions.revert(agent_id, good.id, mount_broken=False)
            assert result.started
            await _good_pool(live)
            await _no_more_disk(live, used)
            # The limit of the new volume holds too.
            await _wait_running(other)
            await _fill(other)
            await sh(other, "rm -f /root/fill*; sync")
            for version in (result.broken, good.id):
                await live.versions.delete(agent_id, version)
                await _no_more_disk(live, used)
                await _good_pool(live)
                await _no_more_disk(live, used)
        # The removal of the machine drops its volume.
        await _good_pool(live)
        await _no_more_disk(live, used)
    finally:
        await sh(live, "rm -f /root/fill*; sync")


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


# TASK-210.43: a program that tries the four btrfs ioctls that make a
# subvolume or a snapshot. Each try goes in each place (a parent directory)
# with each source (only a snapshot reads it), through the x86_64 entry, with
# high bits in the number (the kernel ignores them), and through the i386
# entry (``int 0x80``). The arguments are first the places, then ``--``, then
# the sources. The output is one JSON line. The exit code is 0 only when each
# try failed with EPERM (the seccomp filter) and made no entry: a full disk
# keeps the output, but not the exit code.
SUBVOLUME_PROBE = r"""
import ctypes, errno, json, mmap, os, struct, sys
args = sys.argv[1:]
places, sources = args[: args.index("--")], args[args.index("--") + 1 :]
libc = ctypes.CDLL(None, use_errno=True)
libc.mmap.restype = ctypes.c_void_p
libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int,
                      ctypes.c_int, ctypes.c_int, ctypes.c_long]
anon = mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS
low = libc.mmap(None, 4096, 3, anon | 0x40, -1, 0)  # MAP_32BIT
code = libc.mmap(None, 4096, 7, anon, -1, 0)
CALLS = {1: "snap", 14: "subvol", 23: "snap2", 24: "subvol2"}
found, good, n = [], True, 0
for place in places:
    parent = os.open(place, os.O_RDONLY | os.O_DIRECTORY)
    for source in sources:
        src = os.open(source, os.O_RDONLY | os.O_DIRECTORY)
        for nr, kind in CALLS.items():
            for entry in ("x86_64", "high", "i386"):
                n += 1
                name = f"h21043-{n}".encode()
                data = bytearray(4096)
                if nr in (23, 24):
                    struct.pack_into("=qQQ", data, 0, src, 0, 0)
                    data[56 : 56 + len(name)] = name
                else:
                    struct.pack_into("=q", data, 0, src)
                    data[8 : 8 + len(name)] = name
                number = (1 << 30) | (4096 << 16) | (0x94 << 8) | nr
                ctypes.memmove(low, bytes(data), 4096)
                if entry == "i386":
                    m = (b"\x53\xb8" + struct.pack("<I", 54) + b"\xbb"
                         + struct.pack("<I", parent) + b"\xb9"
                         + struct.pack("<I", number) + b"\xba"
                         + struct.pack("<I", low) + b"\xcd\x80\x5b\xc3")
                    ctypes.memmove(code, m, len(m))
                    ret = ctypes.CFUNCTYPE(ctypes.c_int)(code)()
                    err = -ret if ret < 0 else 0
                else:
                    high = 0xDEAD00000000 if entry == "high" else 0
                    ret = libc.syscall(16, ctypes.c_long(parent),
                                       ctypes.c_ulong(number | high),
                                       ctypes.c_void_p(low))
                    err = ctypes.get_errno() if ret else 0
                made = os.path.lexists(os.path.join(place, name.decode()))
                good = good and err == errno.EPERM and not made
                found.append([place, source, kind, entry, err, made])
print(json.dumps(found))
sys.exit(0 if good else 1)
"""


async def _probe(
    live: Live, places: list[str], sources: list[str], *, full: bool = False
) -> tuple[int, list[list[Any]]]:
    """Run ``SUBVOLUME_PROBE``. Return its exit code and its tries. On a
    ``full`` disk, Incus cannot record the output, and Python exits with 120
    when it cannot write it: so the output goes to /dev/null."""
    quiet = " >/dev/null 2>&1" if full else ""
    script = (
        f"python3 - {shlex.join([*places, '--', *sources])}{quiet} <<'EOF'\n"
        f"{SUBVOLUME_PROBE}\nEOF\n"
    )
    code, out, _ = await sh(live, script)
    tries = json.loads(out) if out.strip() else []
    return code, tries


def _all_refused(tries: list[list[Any]], count: int) -> None:
    assert len(tries) == count
    wrong = [t for t in tries if t[4] != errno.EPERM or t[5]]
    assert wrong == [], wrong


PLACES = ["/root/h21043", "/root/h21043/a/b"]
SOURCES = ["/", "/root/h21043"]


async def _no_subvolume(live: Live) -> None:
    """Root gets EPERM for each subvolume ioctl. The default lines of Incus
    hold too: ``open_by_handle_at`` (304) gives ENOSYS."""
    code, _, err = await sh(live, "mkdir -p /root/h21043/a/b")
    assert code == 0, err
    code, tries = await _probe(live, PLACES, SOURCES)
    _all_refused(tries, len(PLACES) * len(SOURCES) * 4 * 3)
    assert code == 0
    code, out, _ = await sh(
        live,
        "python3 -c 'import ctypes; l = ctypes.CDLL(None, use_errno=True);"
        " print(l.syscall(304, -100, 0, 0), ctypes.get_errno())'",
    )
    assert out.split() == ["-1", str(errno.ENOSYS)]


async def test_root_cannot_make_a_subvolume_past_the_disk_limit(
    live: Live,
) -> None:
    """TASK-210.43 AC #2: a subvolume that root makes gets its own qgroup with
    no limit. So the seccomp filter of the machine refuses each ioctl that
    makes one: a new subvolume, a nested subvolume and a snapshot of its own
    subvolume (``/`` is the ``rootfs`` directory of the volume; the filter
    refuses before the kernel looks at the source). A machine at its limit
    then cannot write more."""
    await _good_pool(live)
    await _no_subvolume(live)
    data = await live.incus.instance(live.machine.name)
    assert data["config"]["raw.seccomp"] == RAW_SECCOMP
    used = await _fill(live)
    try:
        # A full disk: the output of the probe is lost, the exit code is not.
        code, _ = await _probe(live, PLACES, SOURCES, full=True)
        assert code == 0
        await _no_more_disk(live, used)
    finally:
        await sh(live, "rm -rf /root/fill* /root/h21043; sync")


async def _incus_put_config(
    live: Live, config: dict[str, str], devices: dict[str, Any] | None = None
) -> None:
    """Replace the config, and the devices if given, of the machine past the
    allowlist: a test stands in for an earlier app version."""
    data = await live.incus.instance(live.machine.name)
    body = {
        "architecture": data["architecture"],
        "config": config,
        "devices": data["devices"] if devices is None else devices,
        "ephemeral": data["ephemeral"],
        "profiles": data["profiles"],
        "stateful": data["stateful"],
        "description": data["description"],
    }
    connector = aiohttp.UnixConnector(path=live.config.incus_socket)
    async with aiohttp.ClientSession(connector=connector) as session:
        async with session.put(
            f"http://incus/1.0/instances/{live.machine.name}", json=body
        ) as response:
            answer = await response.json()
        if answer.get("type") == "async":
            async with session.get(
                f"http://incus{answer['operation']}/wait?timeout=120"
            ) as response:
                answer = (await response.json())["metadata"]
    assert answer.get("status_code") == 200 or answer.get("status") == "Success", answer


async def test_versions_revert_and_removal_keep_the_filter_and_the_limit(
    live: Live,
) -> None:
    """TASK-210.43 AC #3: a version of an earlier app version has no filter.
    A revert to it gets the filter back before the start. The broken version
    at ``/mnt/broken`` is no way out either. After the revert and after each
    version removal, the disk limit holds."""
    data = await live.incus.instance(live.machine.name)
    # The volatile keys of Incus stay.
    old = {k: v for k, v in data["config"].items() if k != "raw.seccomp"}
    try:
        await _incus_put_config(live, old)
        version = await live.versions.save(AGENT, "schedule")
        # The start of the app gives the filter back: it restarts the
        # machine, because Incus loads the filter only at a start.
        restarted = await live.machines.start(AGENT)
        assert restarted.started
        await _wait_running(live)
        data = await live.incus.instance(live.machine.name)
        assert data["config"]["raw.seccomp"] == RAW_SECCOMP
        result = await live.versions.revert(AGENT, version.id, mount_broken=True)
        assert result.started and result.mounted
        await _wait_running(live)
        data = await live.incus.instance(live.machine.name)
        assert data["config"]["raw.seccomp"] == RAW_SECCOMP
        await _no_subvolume(live)
        code, tries = await _probe(live, ["/root/h21043"], ["/mnt/broken"])
        _all_refused(tries, 12)
        assert code == 0
        await _good_pool(live)
        used = await _fill(live)
        try:
            await _no_more_disk(live, used)
            # A version of the full machine, then the removal of each version.
            extra = await live.versions.save(AGENT, "schedule")
            assert await live.versions.unmount(AGENT)
            for gone in (extra.id, result.broken, version.id):
                await live.versions.delete(AGENT, gone)
                await _good_pool(live)
                await _no_more_disk(live, used)
            code, _ = await _probe(live, PLACES, SOURCES, full=True)
            assert code == 0
        finally:
            await sh(live, "rm -rf /root/fill* /root/h21043; sync")
        # A restart keeps the filter.
        await live.machines.stop(AGENT)
        await live.machines.start(AGENT)
        await _wait_running(live)
        await _no_subvolume(live)
    finally:
        await live.versions.unmount(AGENT)
        for snap in await live.machines.snapshots(AGENT):
            await live.versions.delete(AGENT, str(snap["name"]))
        await live.machines.start(AGENT)
        await _wait_running(live)
        await sh(live, "rm -rf /root/fill* /root/h21043; sync")


# A machine-like instance with no ``raw.seccomp``: Incus writes its own
# default policy for it at the start.
POLICY_INSTANCE = "h210t-policy"


async def test_the_filter_starts_with_the_default_policy_of_incus(
    live: Live,
) -> None:
    """TASK-210.43 review N4: ``raw.seccomp`` replaces the policy of Incus.
    The filter must hold the whole default policy, also after an Incus
    upgrade: then this test fails, not the protection."""
    incus = ["/usr/bin/incus", "--project", live.config.project]

    def run(*args: str, check: bool = True) -> None:
        subprocess.run([*incus, *args], check=check, capture_output=True, timeout=120)  # noqa: S603

    image = live.image.fingerprint
    try:
        await asyncio.to_thread(
            run,
            "init",
            image,
            POLICY_INSTANCE,
            "--no-profiles",
            "--storage",
            live.config.pool,
            "--config",
            "security.idmap.isolated=true",
        )
        await asyncio.to_thread(run, "start", POLICY_INSTANCE)
        policy = Path(f"/var/lib/incus/security/seccomp/{POLICY_INSTANCE}")
        default = await asyncio.to_thread(policy.read_text)
    finally:
        await asyncio.to_thread(run, "delete", "--force", POLICY_INSTANCE, check=False)
    assert "ioctl" not in default
    assert RAW_SECCOMP.startswith(default), default


async def test_a_machine_that_runs_without_the_filter_restarts(live: Live) -> None:
    """TASK-210.43 review I1: Incus loads the filter only at a start. A
    machine of an earlier app version that runs has no filter, so root makes
    a subvolume. The next start of the app restarts it with the filter."""
    data = await live.incus.instance(live.machine.name)
    old = {k: v for k, v in data["config"].items() if k != "raw.seccomp"}
    try:
        await _incus_put_config(live, old)
        await live.machines.stop(AGENT)
        # A start past the app, as an earlier app version did it.
        await live.incus.set_state(live.machine.name, "start", live.machine.paths)
        await _wait_running(live)
        code, _, err = await sh(live, "mkdir -p /root/h21043")
        assert code == 0, err
        code, tries = await _probe(live, ["/root/h21043"], ["/"])
        assert code != 0
        made = [t for t in tries if t[4] == 0]
        # SUBVOL_CREATE and SUBVOL_CREATE_V2 through each entry. A snapshot
        # of ``/`` fails in the kernel: it is no subvolume root.
        assert len(made) == 6, tries
        assert all(t[5] for t in made)
        code, _, err = await sh(
            live, "for d in /root/h21043/h21043-*; do rmdir $d || exit 1; done"
        )
        assert code == 0, err
        result = await live.machines.start(AGENT)
        assert result.started
        await _wait_running(live)
        data = await live.incus.instance(live.machine.name)
        assert data["config"]["raw.seccomp"] == RAW_SECCOMP
        await _no_subvolume(live)
    finally:
        await live.machines.start(AGENT)
        await _wait_running(live)
        await sh(live, "rm -rf /root/h21043; sync")


# The x32 ABI (TASK-210.43 review N5): the system call numbers have the bit
# 0x40000000. ``ioctl`` is 514 there.
X32_PROBE = r"""
import ctypes, errno, mmap, os, struct, sys
libc = ctypes.CDLL(None, use_errno=True)
X32 = 0x40000000
if libc.syscall(X32 | 39) == -1 and ctypes.get_errno() == errno.ENOSYS:
    print("no-x32")
    sys.exit(0)
libc.mmap.restype = ctypes.c_void_p
libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int,
                      ctypes.c_int, ctypes.c_int, ctypes.c_long]
low = libc.mmap(None, 4096, 3, mmap.MAP_PRIVATE | mmap.MAP_ANONYMOUS | 0x40, -1, 0)
os.makedirs("/root/h21043", exist_ok=True)
parent = os.open("/root/h21043", os.O_RDONLY | os.O_DIRECTORY)
bad = []
for nr in (14, 24):
    data = bytearray(4096)
    name = f"x32-{nr}".encode()
    off = 56 if nr == 24 else 8
    data[off : off + len(name)] = name
    ctypes.memmove(low, bytes(data), 4096)
    number = (1 << 30) | (4096 << 16) | (0x94 << 8) | nr
    ret = libc.syscall(X32 | 514, parent, number, ctypes.c_void_p(low))
    err = ctypes.get_errno() if ret else 0
    if err != errno.EPERM or os.path.lexists(f"/root/h21043/{name.decode()}"):
        bad.append([nr, err])
print("bad" if bad else "ok", bad)
sys.exit(1 if bad else 0)
"""


async def test_the_filter_holds_for_x32(live: Live) -> None:
    """The deploy host must not turn on x32 (design-machine section 6). When
    a kernel has it, the filter must refuse the subvolume ioctls there too."""
    code, out, err = await sh(live, f"python3 - <<'EOF'\n{X32_PROBE}\nEOF\n")
    await sh(live, "rm -rf /root/h21043")
    if out.startswith("no-x32"):
        pytest.skip("the kernel has no x32 ABI")
    assert code == 0, (out, err)


async def test_the_three_mounts_below_hagent_are_read_only(live: Live) -> None:
    """TASK-256 AC #1: /hagent is a plain folder of root. ipc/, bin/ and run/
    are read-only mounts, and root in the machine cannot change them: no
    write, no remount as writable, no change of the socket. The old paths
    are gone (AC #4)."""
    code, out, _ = await sh(live, "stat -c '%U %a' /hagent")
    assert (code, out.strip()) == (0, "root 755")
    code, out, _ = await sh(live, "ls /hagent")
    assert out.split() == ["bin", "ipc", "run"]
    rows: dict[str, str] = {}
    for target in ("/hagent/ipc", "/hagent/bin", "/hagent/run"):
        # findmnt takes one target: a second argument is a source.
        code, out, err = await sh(live, f"findmnt -n -o TARGET,OPTIONS {target}")
        assert code == 0, (target, err)
        name, options = out.strip().split(None, 1)
        rows[name] = options
    assert set(rows) == {"/hagent/ipc", "/hagent/bin", "/hagent/run"}
    for target, options in rows.items():
        assert options.split(",")[0] == "ro", (target, options)
    code, _, _ = await sh(live, "mountpoint -q /hagent")
    assert code != 0
    assert (await sh(live, "test -S /hagent/ipc/hagent.sock"))[0] == 0
    assert (await sh(live, "test -r /hagent/bin/README.md"))[0] == 0
    assert (await sh(live, "test -r /hagent/run/env"))[0] == 0
    for gone in ("/opt/hagent", "/run/hagent", "/usr/bin/hagent"):
        code, _, _ = await sh(live, f"test -e {gone} || mountpoint -q {gone}")
        assert code != 0, gone
    await _folders_are_locked(live)
    code, out, _ = await sh(live, "cat /hagent/run/env")
    assert "HAGENT_SOCKET=/hagent/ipc/hagent.sock" in out


_TCP = "http://127.0.0.1:3180"
FOLDERS = ("/hagent/ipc", "/hagent/bin", "/hagent/run")


async def _no_write_below(live: Live, folder: str) -> None:
    """Each write of root in the machine fails, and the host folder keeps its
    entries."""
    paths = live.machine.paths
    host = {
        "/hagent/ipc": paths.channel_dir,
        "/hagent/bin": paths.bin_dir,
        "/hagent/run": paths.meta_dir,
    }[folder]
    before = sorted(os.listdir(host))  # noqa: PTH208
    known = {
        "/hagent/ipc": "hagent.sock",
        "/hagent/bin": "README.md",
        "/hagent/run": "env",
    }[folder]
    writes = (
        f"touch {folder}/x",
        f"mkdir {folder}/x",
        f"ln -s /etc/passwd {folder}/x",
        f"chmod 777 {folder}",
        f"chown root {folder}",
        f"rm -f {folder}/{known}",
        f"mv {folder}/{known} {folder}/x",
        f"cp --remove-destination /etc/hostname {folder}/{known}",
    )
    # One exec for all: it prints each write that worked.
    script = "\n".join(f"( {w} ) 2>/dev/null && echo '{w}'" for w in writes)
    assert await sh(live, f"{script}\ntrue") == (0, "", "")
    assert sorted(os.listdir(host)) == before  # noqa: PTH208


async def _folders_are_locked(live: Live) -> None:
    """TASK-259: the three folders are locked read-only, and host root owns
    them."""
    paths = live.machine.paths
    for host in (paths.channel_dir, paths.bin_dir, paths.meta_dir):
        assert os.stat(host).st_uid == 0, host  # noqa: PTH116
    for folder in FOLDERS:
        code, _, err = await sh(live, f"mountpoint -q {folder}")
        assert code == 0, (folder, err)
        await _no_write_below(live, folder)
        for options in ("remount,rw", "remount,rw,bind"):
            code, _, _ = await sh(live, f"mount -o {options} {folder}")
            assert code != 0, (folder, options)
        await _no_write_below(live, folder)
    code, _, err = await sh(
        live,
        "curl -s -f --unix-socket /hagent/ipc/hagent.sock http://h/self"
        " && test -r /hagent/bin/README.md && test -r /hagent/run/env",
    )
    assert code == 0, err


async def test_the_folders_are_locked_after_mount_metadata(live: Live) -> None:
    """TASK-259: ``mount_metadata`` gives the three folders in the same form as a
    start."""
    async with _second_machine(live) as other:
        started = await sh(other, "cut -d' ' -f22 /proc/1/stat")
        for name in folder_devices(other.machine.paths):
            assert await live.incus.remove_device(
                other.machine.name, name, other.machine.paths
            )
        for folder in FOLDERS:
            code, _, _ = await sh(other, f"mountpoint -q {folder}")
            assert code != 0, folder
        live.machines._meta_checked.discard(other.machine.name)
        assert await live.machines.mount_metadata(other.machine.agent_id)
        assert await sh(other, "cut -d' ' -f22 /proc/1/stat") == started
        await _folders_are_locked(other)


async def _former_mounts(live: Live) -> None:
    """Give the stopped machine the mounts and the channel directory of an app
    before TASK-259."""
    paths = live.machine.paths
    data = await live.incus.instance(live.machine.name)
    devices = dict(data["devices"])
    devices.pop(IPC_DEVICE)
    for name, source in (
        (BIN_DEVICE, paths.former_bin_dir),
        (RUN_DEVICE, paths.former_meta_dir),
    ):
        os.makedirs(source, exist_ok=True)  # noqa: PTH103
        (Path(source) / "old").write_text("old")
        devices[name] = {**devices[name], "source": source, "shift": "true"}
    config = {**data["config"], "raw.lxc": paths.former_raw_lxc()}
    await _incus_put_config(live, config, devices)
    base = live.machine.idmap_base
    os.chown(paths.channel_dir, base, base)
    os.chmod(paths.channel_dir, 0o700)  # noqa: PTH101


async def _present_mounts(live: Live) -> None:
    data = await live.incus.instance(live.machine.name)
    assert "raw.lxc" not in data["config"]
    for name, device in folder_devices(live.machine.paths).items():
        assert data["devices"][name] == device
    await _folders_are_locked(live)


async def _its_sockets_stay_closed(other: Live) -> None:
    """The folder keeps the other users of the host out, for each mode of a
    socket."""
    paths = other.machine.paths
    with contextlib.closing(socket.socket(socket.AF_UNIX)) as egress:
        egress.bind(paths.egress_socket)
        egress.listen()
        give_socket(Path(paths.egress_socket), other.machine.idmap_base)
        for sock in (paths.channel_socket, paths.egress_socket):
            await sh(other, f"chmod 666 /hagent/ipc/{Path(sock).name}")
            assert os.stat(sock).st_mode & 0o777 == 0o666  # noqa: PTH116
            await _host_user_is_refused(sock)
    os.unlink(paths.egress_socket)  # noqa: PTH108


async def test_a_machine_with_former_mounts_gets_the_present_ones(live: Live) -> None:
    """TASK-259 AC #4, TASK-256 AC #5 and #6. The app sets the owner and
    the mode of the channel directory. The next start of the machine replaces the
    mounts, and so does a revert to a version with the former mounts."""
    async with _second_machine(live) as other:
        agent_id, paths = other.machine.agent_id, other.machine.paths
        await live.machines.stop(agent_id)
        await _former_mounts(other)
        version = "agent-20261220t000000z-aaaaaa"
        await live.machines.snapshot(agent_id, version)
        # The state of an earlier app: it started the machine itself.
        await live.incus.set_state(other.machine.name, "start", paths)
        await _wait_running(other)
        # Entries that are no socket of the app, with a link out of the folder.
        folder = Path(paths.channel_dir)
        (folder / "left").mkdir()
        (folder / "left" / "file").write_text("x")
        (folder / "egress.sock").symlink_to(live.config.bin_dir / "README.md")
        for path in (folder / "left", folder / "left" / "file"):
            os.chown(path, other.machine.idmap_base, other.machine.idmap_base)
        readme = (live.config.bin_dir / "README.md").stat()

        # A new run of the app opens the channel again.
        await live.channel.close(agent_id)
        live.machines.prepare_channel(other.machine)
        await live.channel.open(
            agent_id, Path(paths.channel_socket), other.machine.idmap_base
        )
        assert os.listdir(folder) == ["hagent.sock"]  # noqa: PTH208
        assert (live.config.bin_dir / "README.md").stat() == readme
        await sh(other, "mount -o remount,rw,bind /hagent/ipc")
        await _no_write_below(other, "/hagent/ipc")
        await _its_sockets_stay_closed(other)
        # A program that uses a former folder does not stop the replacement.
        code, _, err = await sh(
            other,
            "cat /hagent/bin/old /hagent/run/old && (cd /hagent/bin && exec setsid"
            " sleep 600 >/dev/null 2>&1 &)",
        )
        assert code == 0, err
        for way in ("--unix-socket /hagent/ipc/hagent.sock http://h", _TCP):
            code, _, err = await sh(other, f"curl -s -f {way}/self")
            assert code == 0, (way, err)
        # The two other folders change at once. The first one needs the restart.
        live.machines._meta_checked.discard(other.machine.name)
        assert await live.machines.mount_metadata(agent_id)
        assert agent_id in live.machines.restart_needed
        for name in ("/hagent/bin", "/hagent/run"):
            await sh(other, f"mount -o remount,rw,bind {name}")
            await _no_write_below(other, name)

        await _restart(other)
        await _present_mounts(other)
        await live.machines.get(agent_id)
        assert agent_id not in live.machines.restart_needed

        # A revert to the version with the former mounts.
        await live.machines.stop(agent_id)
        await live.machines.restore(agent_id, version)
        config = (await live.incus.instance(other.machine.name))["config"]
        assert config["raw.lxc"] == paths.former_raw_lxc()
        await live.machines.reset_after_restore(agent_id)
        await live.machines.start(agent_id)
        await _wait_running(other)
        await _present_mounts(other)


async def test_the_metadata_directory_is_read_only_and_updates_in_place(
    live: Live,
) -> None:
    """TASK-210.21: root in the machine cannot write to ``/hagent/run``, and a
    new set shows with no restart."""
    folder = live.machines.prepare_metadata(AGENT)
    files = {"brief.md": "one", "skills/notes/SKILL.md": "a skill"}
    await asyncio.to_thread(write_set, folder, files)
    script = "cat /hagent/run/brief.md /hagent/run/skills/notes/SKILL.md"
    assert await sh(live, script) == (0, "onea skill", "")
    # A user of the machine that is not root reads it too.
    code, out, _ = await sh(live, f"setpriv --reuid=65534 --clear-groups {script}")
    assert (code, out) == (0, "onea skill")
    for write in (
        "touch /hagent/run/x",
        "echo x > /hagent/run/brief.md",
        "rm /hagent/run/brief.md",
        "mkdir /hagent/run/skills/x",
        "chmod 777 /hagent/run",
        "mount -o remount,rw /hagent/run",
        "mount -o remount,rw,bind /hagent/run && touch /hagent/run/x",
    ):
        code, _, _ = await sh(live, write)
        assert code != 0, write
    await asyncio.to_thread(write_set, folder, {**files, "brief.md": "two"})
    _, out, _ = await sh(live, "cat /hagent/run/brief.md")
    assert out == "two"
    assert not (folder / "x").exists()


async def test_the_bin_folder_updates_in_place(live: Live) -> None:
    """TASK-256 AC #6: the app swaps the whole set of /hagent/bin with one
    rename. A machine that runs sees the new set with no restart."""
    folder = live.config.bin_dir
    await asyncio.to_thread(write_set, folder, {"README.md": "new"}, dirs=())
    assert await sh(live, "cat /hagent/bin/README.md") == (0, "new", "")
    await asyncio.to_thread(write_bin_dir, folder)
    _, out, _ = await sh(live, "cat /hagent/bin/README.md")
    assert "/hagent/bin" in out


async def _take_metadata_away(live: Live, script: str) -> None:
    """Remove the device of /hagent/run, as after a start without it, then
    run ``script`` as root in the machine."""
    await live.incus.remove_device(live.machine.name, RUN_DEVICE, live.machine.paths)
    live.machines._meta_checked.discard(live.machine.name)
    code, _, err = await sh(
        live, f"! mountpoint -q /hagent/run && rm -rf /hagent/run && {script}"
    )
    assert code == 0, err


async def _restart(live: Live) -> None:
    agent_id = live.machine.agent_id
    await live.machines.stop(agent_id)
    await live.machines.start(agent_id)
    await _wait_running(live)
    assert await live.machines.state(agent_id) == "running"
    code, _, err = await sh(live, "curl -s -f http://127.0.0.1:3180/self")
    assert code == 0, err


async def _bring_metadata_back(live: Live) -> None:
    """Make ``/hagent/run`` a normal mount again for the later tests."""
    if await live.machines.state(AGENT) != "running":
        await live.machines.start(AGENT)
    await live.incus.remove_device(live.machine.name, RUN_DEVICE, live.machine.paths)
    await sh(live, "umount /hagent/run; rm -rf /hagent/run")
    live.machines._meta_checked.discard(live.machine.name)
    await live.machines.mount_metadata(AGENT)
    code, _, err = await sh(live, "cat /hagent/run/brief.md")
    assert code == 0, err


async def _write_brief(live: Live) -> None:
    folder = live.machines.prepare_metadata(live.machine.agent_id)
    await asyncio.to_thread(write_set, folder, {"brief.md": "one"})


@asynccontextmanager
async def _second_machine(live: Live) -> AsyncIterator[Live]:
    """A machine of its own, for a test that can break the start. The
    shared machine stays good for the later tests."""
    agent_id = "inttest2"
    try:
        machine = await live.machines.provision(agent_id)
        await live.channel.open(
            agent_id, Path(machine.paths.channel_socket), machine.idmap_base
        )
        other = replace(live, machine=machine)
        await _write_brief(other)
        await live.machines.start(agent_id)
        await _wait_running(other)
        yield other
    finally:
        await live.channel.close(agent_id)
        await live.machines.remove(agent_id)


async def test_a_revert_refuses_a_snapshot_with_the_old_channel_bind(
    live: Live,
) -> None:
    """Real Incus must report the saved config and devices with recursion=1."""
    async with _second_machine(live) as other:
        agent_id = other.machine.agent_id
        await live.machines.stop(agent_id)
        config = (await live.incus.instance(other.machine.name))["config"]
        old_bind = (
            f"lxc.mount.entry = {other.machine.paths.channel_dir} run/hagent none "
            "bind,ro,create=dir 0 0\n"
        )
        await _incus_put_config(other, {**config, "raw.lxc": old_bind})
        name = "agent-20261220t000000z-aaaaaa"
        await live.machines.snapshot(agent_id, name)
        await _incus_put_config(other, config)
        await live.machines.start(agent_id)
        await _wait_running(other)
        started = await sh(other, "cut -d' ' -f22 /proc/1/stat")
        assert started[0] == 0
        (snap,) = await live.machines.snapshots(agent_id)
        assert RUN_DEVICE in snap["devices"]
        assert snap["config"]["raw.lxc"] == old_bind
        with pytest.raises(VersionError) as caught:
            await live.versions.revert(agent_id, name, mount_broken=False)
        assert caught.value.code == "old_layout"
        assert await sh(other, "cut -d' ' -f22 /proc/1/stat") == started
        assert len(await live.machines.snapshots(agent_id)) == 1


async def test_a_running_machine_gets_the_metadata_directory(live: Live) -> None:
    """TASK-210.21: the hot-add after a start without the device."""
    await _write_brief(live)
    try:
        await _take_metadata_away(live, "cat /proc/sys/kernel/random/boot_id")
        started = await sh(live, "cut -d' ' -f22 /proc/1/stat")
        assert await live.machines.mount_metadata(AGENT)
        assert await sh(live, "cat /hagent/run/brief.md") == (0, "one", "")
        code, _, _ = await sh(live, "touch /hagent/run/x")
        assert code != 0
        assert await sh(live, "cut -d' ' -f22 /proc/1/stat") == started
        await _restart(live)
        assert await sh(live, "cat /hagent/run/brief.md") == (0, "one", "")
    finally:
        await _bring_metadata_back(live)


@pytest.mark.parametrize(
    "script",
    [
        "echo mine > /hagent/run",
        "mkdir -p /root/other && ln -s /root/other /hagent/run",
    ],
    ids=["file", "symlink"],
)
async def test_a_file_at_hagent_run_before_the_hot_add_does_not_stop_the_machine(
    live: Live, script: str
) -> None:
    """TASK-210.21, review S2. Incus can refuse the hot-add: the app logs
    the error, and the machine runs on and starts again."""
    await _write_brief(live)
    try:
        await _take_metadata_away(live, script)
        try:
            await live.machines.mount_metadata(AGENT)
        except IncusError as err:
            print(f"the hot-add failed: {err}")
        assert await live.machines.state(AGENT) == "running"
        await _restart(live)
    finally:
        await _bring_metadata_back(live)


async def test_a_file_at_hagent_run_after_an_unmount_does_not_stop_the_machine(
    live: Live,
) -> None:
    """TASK-210.21, review S2. Root in the machine unmounts ``/hagent/run``
    and puts a file there. LXC cannot mount a directory on a file, so the
    start with the device fails. The app starts the machine without it and adds
    it again. Incus replaces the file at this step (TASK-259)."""
    async with _second_machine(live) as other:
        name = other.machine.name
        assert await sh(other, "cat /hagent/run/brief.md") == (0, "one", "")
        for _ in range(2):
            code, _, err = await sh(
                other,
                "umount /hagent/run && rmdir /hagent/run && echo mine > /hagent/run",
            )
            assert code == 0, err
            await _restart(other)
            assert await sh(other, "cat /hagent/run/brief.md") == (0, "one", "")
            devices = (await live.incus.instance(name))["devices"]
            assert {BIN_DEVICE, IPC_DEVICE, RUN_DEVICE} <= set(devices)
            await _folders_are_locked(other)
        # The next start works with no repair.
        await _restart(other)
        assert await sh(other, "cat /hagent/run/brief.md") == (0, "one", "")
        await _folders_are_locked(other)


async def test_a_symlink_at_hagent_run_after_an_unmount_does_not_stop_the_machine(
    live: Live,
) -> None:
    async with _second_machine(live) as other:
        code, _, err = await sh(
            other,
            "umount /hagent/run && rmdir /hagent/run && ln -s /nowhere /hagent/run",
        )
        assert code == 0, err
        await _restart(other)


async def test_a_file_at_hagent_does_not_stop_the_machine(live: Live) -> None:
    """TASK-256: root unmounts the three folders and puts a file at /hagent.
    The app starts the machine without the three devices. The TCP channel
    still works. After root removes the file, the next start gives the three
    mounts again."""
    async with _second_machine(live) as other:
        code, _, err = await sh(
            other,
            "umount /hagent/ipc /hagent/bin /hagent/run && rm -r /hagent"
            " && echo mine > /hagent",
        )
        assert code == 0, err
        await _restart(other)
        assert await sh(other, "cat /hagent") == (0, "mine\n", "")
        code, _, err = await sh(other, "rm /hagent")
        assert code == 0, err
        await _restart(other)
        await live.machines.mount_metadata(other.machine.agent_id)
        await _restart(other)
        code, _, err = await sh(
            other,
            "curl -s -f --unix-socket /hagent/ipc/hagent.sock http://h/self"
            " && cat /hagent/run/brief.md && test -r /hagent/bin/README.md",
        )
        assert code == 0, err


def _host_mounts() -> str:
    return Path("/proc/self/mountinfo").read_text()


@pytest.mark.parametrize(
    "plant",
    [
        "umount /hagent/ipc && rmdir /hagent/ipc && ln -s /tmp /hagent/ipc",
        "umount /hagent/ipc /hagent/bin /hagent/run && rm -r /hagent"
        " && ln -s /tmp /hagent",
    ],
    ids=["ipc", "hagent"],
)
async def test_a_symlink_below_hagent_moves_no_mount(live: Live, plant: str) -> None:
    """TASK-256: /hagent/ipc is on the root disk of the machine, which root
    writes. A symlink there must not stop the machine or make a mount on the
    host. The machine runs, with the TCP channel."""
    async with _second_machine(live) as other:
        before = _host_mounts()
        code, _, err = await sh(other, plant)
        assert code == 0, err
        await _restart(other)
        # Debian mounts a tmpfs on /tmp. The bind of the channel directory
        # would show another file system type there.
        code, out, _ = await sh(other, "findmnt -n -o FSTYPE /tmp")
        assert code != 0 or out.strip() == "tmpfs", out
        code, _, _ = await sh(other, "test -e /tmp/hagent.sock")
        assert code != 0
        channel = other.machine.paths.channel_dir
        assert _host_mounts().count(channel) == before.count(channel)
        # After root removes the symlink, the next start gives the mounts.
        code, _, err = await sh(
            other, "rm /hagent/ipc 2>/dev/null || rm /hagent; mkdir -p /hagent"
        )
        assert code == 0, err
        await _restart(other)
        await live.machines.mount_metadata(other.machine.agent_id)
        await _restart(other)
        code, _, err = await sh(
            other,
            "curl -s -f --unix-socket /hagent/ipc/hagent.sock http://h/self"
            " && cat /hagent/run/brief.md && test -r /hagent/bin/README.md",
        )
        assert code == 0, err


def _browser(live: Live, limits: Limits | None = None) -> MachineFiles:
    async def starting(_agent_id: str) -> bool:
        return False

    return MachineFiles(live.incus, live.machines, starting, limits)


async def _refusal(files: MachineFiles, path: bytes) -> str:
    """The error code of a read that must fail."""
    with pytest.raises(BrowseError) as caught:
        await files.view(AGENT, path_token(path))
    return caught.value.code


async def test_the_operator_reads_hostile_files_inside_the_machine(
    live: Live,
) -> None:
    """TASK-210.14, AC #2 and #3, with the SFTP server of the real Incus."""
    host = Path(live.config.root_dir) / "host-only.txt"
    host.write_text(CANARY)
    script = f"""
        set -e
        mkdir -p /srv/h/many && cd /srv/h
        printf 'one\\ntwo\\n' > plain.txt
        ln -s / root; ln -s /proc/1/environ environ; ln -s /dev/zero zero
        ln -s ../../../../../../../../etc/hostname up; ln -s {host} host
        mkfifo pipe; truncate -s 1T sparse
        printf x > "$(printf 'a\\nb')"; printf y > "$(printf '\\377\\376')"
        cd many && seq 1 100000 | xargs touch
    """
    files = _browser(live)
    try:
        code, _, err = await sh(live, script)
        assert code == 0, err
        listing = await files.view(AGENT, "/srv/h")
        types = {e.get("token", e["name"]): e["type"] for e in listing["entries"]}
        assert types == {
            "many": "directory",
            "plain.txt": "file",
            "root": "link",
            "environ": "link",
            "zero": "link",
            "up": "link",
            "host": "link",
            "pipe": "special",
            "sparse": "file",
            "a\nb": "file",
            "%FF%FE": "file",
        }
        assert (await files.view(AGENT, "/srv/h/plain.txt"))["text"] == "one\ntwo"
        assert (await files.view(AGENT, "/srv/h/a%0Ab"))["text"] == "x"
        assert (await files.view(AGENT, "/srv/h/%FF%FE"))["text"] == "y"
        assert (await files.view(AGENT, "/srv/h/root"))["path"] == "/"
        _, name, _ = await sh(live, "cat /etc/hostname")
        assert (await files.view(AGENT, "/srv/h/up"))["text"] == name.strip()
        assert await _refusal(files, b"/srv/h/host") == "not_found"
        assert await _refusal(files, b"/srv/h/environ") == "kernel_files"
        for special in ("zero", "pipe"):
            assert (await files.view(AGENT, f"/srv/h/{special}"))["kind"] == "special"
        sparse = await files.view(AGENT, "/srv/h/sparse")
        assert (sparse["size"], sparse["download"]) == (1024**4, False)
        many = await files.view(AGENT, "/srv/h/many")
        assert (len(many["entries"]), many["more"]) == (2000, True)
        async with files.download(AGENT, "/srv/h/plain.txt") as found:
            data = b"".join([chunk async for chunk in found.chunks])
        assert data == b"one\ntwo\n"
    finally:
        host.unlink()
        await sh(live, "rm -rf /srv/h")


async def _file_threads(live: Live) -> int:
    """The threads of the process that Incus runs on the host for the files of
    the machine. The last argument of the process is the PID of the machine."""
    pid = str((await live.incus.state(live.machine.name)).get("pid"))

    def count() -> int:
        found = 0
        for process in Path("/proc").glob("[0-9]*"):
            with contextlib.suppress(OSError):
                args = (process / "cmdline").read_bytes().split(b"\0")
                if b"forkfile" in args and pid.encode() in args:
                    found += len(list((process / "task").iterdir()))
        return found

    return await asyncio.to_thread(count)


async def test_a_file_that_changes_during_the_read_stays_in_the_machine(  # noqa: PLR0915 - one machine, one sequence
    live: Live,
) -> None:
    """The machine changes one path in a loop: a file, a link to a path of the
    host, a link to ``/``, and a FIFO. The machine then stops during a read.
    Incus 6.0 can keep one thread for each open of the FIFO. They go away with
    the machine."""
    host = Path(live.config.root_dir) / "host-only.txt"
    host.write_text(CANARY)
    loop = f"""
        mkdir -p /srv/r && cd /srv/r && mkfifo p
        nohup sh -c 'while [ -d /srv/r ]; do
          echo ok > t; mv -fT t x; ln -s {host} t; mv -fT t x
          ln -s / t; mv -fT t x; ln p t; mv -fT t x
        done' > /dev/null 2>&1 &
    """
    files = _browser(live, Limits(seconds=2.0, agent_requests=1))
    seen: set[str] = set()
    timeouts = 0

    async def views() -> None:
        while True:
            try:
                await files.view(AGENT, "/srv/r/x")
            except BrowseError as err:
                if err.code == "machine_not_running":
                    return
            except IncusError:
                # Incus has no state for a moment while the machine stops
                # ("Invalid PID"). The route gives 502 ``incus_error``.
                await asyncio.sleep(0.05)

    try:
        await files.view(AGENT, "/")
        before = await _file_threads(live)
        assert before > 0
        code, _, err = await sh(live, loop)
        assert code == 0, err
        end = asyncio.get_running_loop().time() + 20
        while asyncio.get_running_loop().time() < end:
            try:
                found = await files.view(AGENT, "/srv/r/x")
            except BrowseError as err:
                seen.add(err.code)
                timeouts += err.code == "timeout"
                assert CANARY not in str(err)
            else:
                seen.add(str(found["type"]))
                assert CANARY not in json.dumps(found)
                if found["type"] == "directory":
                    assert found["path"] == "/"
        assert "file" in seen
        after = await _file_threads(live)
        # The text shows in the result of ``pytest -rP``.
        print(f"file threads: {before} before, {after} after, {timeouts} timeouts")
        # One for each open that did not end, and some of the Go runtime.
        assert after <= before + timeouts + 10
        # The machine still answers, and the outer shell can still stop it.
        assert (await files.view(AGENT, "/"))["type"] == "directory"
        async with asyncio.timeout(90), asyncio.TaskGroup() as group:
            group.create_task(views())
            await asyncio.sleep(1)
            await live.machines.stop(AGENT)
        assert await _refusal(files, b"/") == "machine_not_running"
        assert await live.machines.state(AGENT) == "stopped"
        assert files.places() == 0
    finally:
        host.unlink()
        await live.machines.start(AGENT)
        await _wait_running(live)
        await sh(live, "rm -rf /srv/r")


async def test_a_stop_during_a_download_ends_both(live: Live) -> None:
    """TASK-239: the stop ends the SFTP session first. Without that, the
    session keeps the machine busy, and Incus kills it after 30 s (31 s on the
    VM on 2026-12-11)."""
    files = _browser(live)
    live.machines.stopping = files.stopping
    try:
        code, _, err = await sh(
            live, "mkdir -p /srv/d && head -c 200M /dev/urandom > /srv/d/big"
        )
        assert code == 0, err
        with pytest.raises(BrowseError) as caught:
            async with files.download(AGENT, "/srv/d/big") as found:
                await anext(found.chunks)
                began = time.monotonic()
                async with asyncio.timeout(60):
                    await live.machines.stop(AGENT)
                took = time.monotonic() - began
                async for _ in found.chunks:
                    pass
        assert took < 10, f"the stop took {took:.1f} s"
        assert caught.value.details == {"state": "stopping"}
        assert files.places() == 0
        assert await live.machines.state(AGENT) == "stopped"
        # After a stop that cut an SFTP session, Incus can still hold the
        # machine, and the first start fails. The app then starts it again,
        # and not without ``/hagent/bin`` and ``/hagent/run``.
        result = await live.machines.start(AGENT)
        await _wait_running(live)
        assert result.started
        devices = (await live.incus.instance(live.machine.name))["devices"]
        assert {BIN_DEVICE, RUN_DEVICE} <= set(devices)
    finally:
        live.machines.stopping = lambda _id: contextlib.nullcontext()
        await live.machines.start(AGENT)
        await _wait_running(live)
        await sh(live, "rm -rf /srv/d")


async def test_views_during_stop_and_start_never_hold_the_disk(live: Live) -> None:
    """Between the state check and the SFTP call the machine can stop. Incus
    then mounts the disk of a stopped machine. Each next start must work."""
    files, done = _browser(live), asyncio.Event()
    good = 0

    async def views() -> None:
        nonlocal good
        while not done.is_set():
            with contextlib.suppress(BrowseError, IncusError):
                await files.view(AGENT, "/")
                good += 1
            await asyncio.sleep(0)

    task = asyncio.create_task(views())
    try:
        for _ in range(8):
            seen = good
            async with asyncio.timeout(60):
                await live.machines.stop(AGENT)
            assert await live.machines.state(AGENT) == "stopped"
            await live.machines.start(AGENT)
            await _wait_running(live)
            assert good > seen
    finally:
        done.set()
        await task
        # A failed step must not stop the next test of the module.
        await live.machines.start(AGENT)
        await _wait_running(live)
    assert files.places() == 0


async def test_a_second_procfs_stays_inside_the_limits(live: Live) -> None:
    """SFTP gives no type of a file system, so the app does not know a procfs
    at another place than ``/proc``. The files are those of the machine, and
    each read ends."""
    code, _, err = await sh(live, "mkdir -p /srv/p && mount -t proc proc /srv/p")
    if code != 0:
        await sh(live, "rmdir /srv/p")
        pytest.skip(f"the machine cannot mount a second procfs: {err.strip()}")
    files = _browser(live, Limits(seconds=3.0))
    try:
        for name in ("1/environ", "1/mem", "kmsg", "kcore", "self/mountinfo"):
            async with asyncio.timeout(10):
                try:
                    found = await files.view(AGENT, f"/srv/p/{name}")
                except BrowseError as err:
                    # ``self`` is no process: Incus reads from outside.
                    absent = {"not_found"} if name.startswith("self") else set()
                    refused = {"no_access", "read_failed", "timeout"}
                    assert err.code in refused | absent, name
                else:
                    assert CANARY not in json.dumps(found)
                    assert not (found.get("text") and found["download"])
        assert files.places() == 0
        assert (await files.view(AGENT, "/"))["type"] == "directory"
    finally:
        # A read that hangs can hold the mount.
        await sh(live, "umount -l /srv/p; rmdir /srv/p")


def _logs(live: Live, limits: LogLimits | None = None) -> MachineLogs:
    async def running(agent_id: str) -> Machine:
        machine = await live.machines.find(agent_id)
        assert machine is not None
        return machine

    return MachineLogs(live.incus, running, lambda: 30, limits)


async def _log_with(
    logs: MachineLogs, text: str, *, source: str | None = None, after: str | None = None
) -> dict[str, Any]:
    """The log when it has the line ``text``. The journal takes a line a moment
    after the program wrote it. The limit only ends a hang."""
    async with asyncio.timeout(60):
        while True:
            found = await logs.read(AGENT, source=source, after=after)
            if text in [e["text"] for e in found["lines"]]:
                return found
            await asyncio.sleep(0.2)


async def test_the_operator_reads_the_journal(live: Live) -> None:
    """TASK-210.24: the real ``journalctl`` takes each form of the command."""
    logs = _logs(live)
    # The journal is on the disk, so it stays after a restart (section 18.11).
    code, _, _ = await sh(live, "test -d /var/log/journal")
    assert code == 0, "the journal is in memory: a restart loses it"
    code, _, err = await sh(
        live,
        "systemd-run --wait --collect --unit=h210web sh -c '"
        'echo "<3>first bad"; echo "<4>a warning"; echo "<b>plain</b>"\'',
    )
    assert code == 0, err
    found = await _log_with(logs, "<b>plain</b>", source="h210web")
    lines = [(e["level"], e["text"]) for e in found["lines"]]
    assert lines == [
        ("error", "first bad"),
        ("warn", "a warning"),
        ("info", "<b>plain</b>"),
    ]
    warnings = await logs.read(AGENT, "warn", source="h210web")
    assert [e["text"] for e in warnings["lines"]] == ["first bad", "a warning"]
    own = await _agent_line(live, logs)
    assert {e["source"] for e in own["lines"]} == {"agent"}
    everything = await logs.read(AGENT)
    assert {"agent", "system"} <= {e["source"] for e in everything["lines"]}

    # The next read starts after the last line, with no line two times.
    place = everything["next"]
    code, _, err = await sh(
        live, "systemd-run --wait --collect --unit=h210web sh -c 'echo later'"
    )
    assert code == 0, err
    after = await _log_with(logs, "later", after=place)
    old = {e["cursor"] for e in everything["lines"]}
    assert not old & {e["cursor"] for e in after["lines"]}
    last = await logs.read(AGENT, after=after["next"], source="h210web")
    assert last["lines"] == []


async def _screen_with(data: Any, text: bytes) -> bytes:
    """The output of the terminal up to ``text``."""
    seen = b""
    async with asyncio.timeout(20):
        while text not in seen:
            message = await data.receive()
            assert message.type is aiohttp.WSMsgType.BINARY, message
            seen += message.data
    return seen


async def test_the_operator_terminal_is_a_login_shell(live: Live) -> None:
    """TASK-258: the real Incus gives a PTY of the size of the panel, a
    resize reaches the shell, the login shell loads /hagent/run/env
    (section 3.5), and the hang-up at the end leaves no shell."""
    machine = await live.machines.get(AGENT)
    assert machine is not None
    async with live.incus.terminal(machine.name, machine.paths, 100, 30) as term:
        await term.data.send_bytes(b"echo h258-$((6*7)) $(stty size)\r")
        assert b"h258-42 30 100" in await _screen_with(term.data, b"h258-42 30")
        await term.resize(120, 40)
        await term.data.send_bytes(b"echo h258-$(stty size) $(id -u)\r")
        assert b"h258-40 120 0" in await _screen_with(term.data, b"h258-40")
        # The output text differs from the echo of the command line, as in
        # the checks above: the shell computes "h258-env2".
        await term.data.send_bytes(b"echo h258-env$((1+1))=${OPENAI_BASE_URL:+set}\r")
        assert b"h258-env2=set" in await _screen_with(term.data, b"h258-env2=")
    for _ in range(50):
        # The pattern does not match the command line of this check.
        _, out, _ = await sh(live, "pgrep -c -f '^/usr/bin/bash --login$' || true")
        if out.strip() == "0":
            break
        await asyncio.sleep(0.2)
    assert out.strip() == "0", "a login shell outlived its terminal"


async def _agent_line(live: Live, logs: MachineLogs) -> dict[str, Any]:
    """The log of the agent, with one line of its service.

    The service runs in the test machine, but a healthy agent with no work writes
    no line. So the service gets one more command that writes a line before each
    start. The other tests use the same machine, so the command goes again."""
    unit = AGENT_UNITS[0]
    folder = f"/run/systemd/system/{unit}.d"
    async with asyncio.timeout(60):
        while (await sh(live, f"systemctl is-active --quiet {unit}"))[0] != 0:  # noqa: ASYNC110 - polls the machine
            await asyncio.sleep(0.2)
    try:
        code, _, err = await sh(
            live,
            f"mkdir -p {folder} && printf '[Service]\\nExecStartPre=/bin/sh -c"
            f' "echo h210-agent-line"\\n\' > {folder}/h210.conf'
            f" && systemctl daemon-reload && systemctl restart {unit}",
        )
        assert code == 0, err
        return await _log_with(logs, "h210-agent-line", source="agent")
    finally:
        await sh(live, f"rm -f {folder}/h210.conf && systemctl daemon-reload")


@pytest.mark.parametrize(
    ("program", "code"),
    [("yes '{}'", "read_failed"), ("exec sleep 98765", "timeout")],
)
async def test_a_hostile_journalctl_stops_at_the_limits(
    live: Live, program: str, code: str
) -> None:
    """Root in the machine can replace the program that the app runs. The app
    reads no more than its limits, and no process stays in the machine."""
    logs = _logs(live, LogLimits(seconds=5))
    script = f"#!/bin/sh\n{program}\n"
    await sh(
        live,
        f"printf '%b' {shlex.quote(script)} > /root/fake && chmod 755 /root/fake"
        " && mount --bind /root/fake /usr/bin/journalctl",
    )
    try:
        with pytest.raises(BrowseError) as caught:
            await logs.read(AGENT)
        assert caught.value.code == code
        assert logs.places() == 0
        for _ in range(60):
            found, _, _ = await sh(live, "pgrep -x yes || pgrep -f 'sleep 9876[5]'")
            if found != 0:
                break
            await asyncio.sleep(1)
        assert found != 0, "the program still runs in the machine"
    finally:
        await sh(live, "umount /usr/bin/journalctl; pkill -x yes; rm -f /root/fake")


async def test_the_status_values_come_from_the_real_machine(live: Live) -> None:
    """TASK-210.25: the limits, the use, the processes and the ports."""
    monitor = MachineMonitor(live.incus, live.machines, lambda _agent: None)
    await sh(
        live,
        "systemd-run --unit=h210port python3 -m http.server 8123 --bind 127.0.0.1",
    )
    try:
        for _ in range(60):
            monitor.forget(AGENT)
            found = await monitor.read(AGENT)
            if found["listening"] and 8123 in found["listening"]:
                break
            await asyncio.sleep(1)
        assert found["state"] == "running"
        assert found["started_at"] is not None
        assert found["cpu"]["limit"] == CPU_PERCENT / 100
        assert found["memory"]["limit"] == MEMORY_MIB * 1024 * 1024
        assert 0 < found["memory"]["used"] <= found["memory"]["limit"]
        assert found["disk"]["limit"] == DISK_GIB * 1024**3
        # The data of the image counts, so the use is never 0.
        assert 100 * 1024**2 < found["disk"]["used"] < DISK_GIB * 1024**3
        assert 8123 in found["listening"]
        commands = [p["command"] for p in found["processes"]["items"]]
        assert any("http.server 8123" in c for c in commands)
        # The second read has the CPU rate.
        monitor.forget(AGENT)
        assert (await monitor.read(AGENT))["cpu"]["used"] is not None
    finally:
        await sh(live, "systemctl stop h210port")
        await monitor.close()


async def test_a_status_read_during_a_stop_gives_a_state(live: Live) -> None:
    """Incus answers "Invalid PID" for a moment while a machine stops."""
    monitor = MachineMonitor(live.incus, live.machines, lambda _agent: None)
    done, seen = asyncio.Event(), set[str]()

    async def reads() -> None:
        while not done.is_set():
            monitor.forget(AGENT)
            seen.add((await monitor.read(AGENT))["state"])

    task = asyncio.create_task(reads())
    try:
        for _ in range(4):
            await live.machines.stop(AGENT)
            await live.machines.start(AGENT)
            await _wait_running(live)
    finally:
        done.set()
        try:
            await task
        finally:
            await monitor.close()
            await live.machines.start(AGENT)
            await _wait_running(live)
    assert {"running", "stopped"} <= seen
    assert seen <= {"running", "stopped", "stopping"}


async def _ask_incus(live: Live, action: str) -> None:
    """A program on the host asks Incus, not the app."""
    connector = aiohttp.UnixConnector(path=live.config.incus_socket)
    async with aiohttp.ClientSession(connector=connector) as session:
        url = f"http://incus/1.0/instances/{live.machine.name}/state"
        body = {"action": action, "timeout": 60, "force": False}
        async with session.put(url, json=body) as response:
            op = (await response.json())["operation"]
        async with session.get(f"http://incus{op}/wait?timeout=90") as response:
            assert (await response.json())["metadata"]["status"] == "Success"


async def test_each_stop_gives_one_record_with_its_cause(live: Live) -> None:
    """TASK-210.9 with the real events and the real metrics of Incus."""
    db = live.providers.db
    service = StateRecords(
        db,
        live.machines.listing,
        metrics=live.incus.metrics,
        events=live.incus.events,
        project=live.config.project,
    )
    live.machines.records = service
    tasks = [asyncio.create_task(service.follow()), asyncio.create_task(service.run())]
    known = 0

    async def new(count: int) -> list[tuple[str, str]]:
        """The next records, the oldest first. A late one would show in the
        next call."""
        nonlocal known
        rows: list[Record] = []
        for _ in range(90):
            rows = await db.run(lambda c: records(c, AGENT, 200, None))
            if len(rows) >= known + count:
                break
            await asyncio.sleep(1)
        fresh = rows[: len(rows) - known]
        known = len(rows)
        return [(r.kind, r.cause) for r in reversed(fresh)]

    try:
        await new(1)  # the state at the first look
        with caused("operator", "test"):
            await live.machines.stop(AGENT)
            await live.machines.start(AGENT)
        assert await new(2) == [("stop", "operator"), ("start", "operator")]
        await _wait_running(live)

        await _ask_incus(live, "stop")
        assert await new(1) == [("stop", "host")]
        await _ask_incus(live, "start")
        assert await new(1) == [("start", "host")]
        await _wait_running(live)

        await sh(live, "systemctl --no-block poweroff")
        assert await new(1) == [("crash", "machine")]
        await live.machines.start(AGENT)
        assert await new(1) == [("start", "app")]
        await _wait_running(live)

        await sh(live, "systemctl --no-block reboot")
        assert await new(2) == [("stop", "machine"), ("start", "machine")]
        await _wait_running(live)

        await sh(live, f"head -c {MEMORY_MIB * 3}M /dev/zero | tail >/dev/null")
        assert await new(1) == [("oom", "machine")]
    finally:
        live.machines.records = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await live.machines.start(AGENT)
        await _wait_running(live)


async def test_no_app_secret_is_visible(live: Live) -> None:
    # The canary is in the environment of the outer shell (the stand-in
    # for the app). It must not reach the machine.
    script = (
        f"grep -rs -l {CANARY} /proc/[0-9]*/environ /hagent "
        "/etc /root /home 2>/dev/null; true"
    )
    _, out, _ = await sh(live, script)
    assert out.strip() == ""
    _code, out, _ = await sh(live, "cat /proc/self/mountinfo")
    assert "/var/lib/hagent " not in out
    assert "/data " not in out
    assert "incus/unix.socket" not in out
    _, out, _ = await sh(live, "cat /hagent/run/env")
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


async def test_the_idmap_and_the_socket_owner_survive_a_restart(live: Live) -> None:
    await live.machines.stop(AGENT)
    await live.machines.start(AGENT)
    await _wait_running(live)
    data = await live.incus.instance(live.machine.name)
    assert data["config"]["volatile.idmap.base"] == str(live.machine.idmap_base)
    code, out, _ = await sh(live, "stat -c %U /hagent/ipc/hagent.sock")
    assert out.strip() == "root"
    code, out, _ = await sh(live, "curl -s -f http://127.0.0.1:3180/self")
    assert code == 0


async def _host_user_is_refused(sock: str) -> None:
    """nobody (65534) stands in for any local user of the sandbox host."""
    refused = await asyncio.to_thread(
        subprocess.run,
        [
            "/usr/bin/setpriv",
            "--reuid=65534",
            "--regid=65534",
            "--clear-groups",
            "/usr/bin/python3",
            "-c",
            f"import socket\nsocket.socket(socket.AF_UNIX).connect({sock!r})\n",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert refused.returncode != 0
    assert "PermissionError" in refused.stderr


async def test_a_host_user_cannot_reach_the_channel(live: Live) -> None:
    assert live.config.channels_dir.stat().st_mode & 0o777 == 0o711
    folder = os.stat(live.machine.paths.channel_dir)  # noqa: PTH116
    assert folder.st_mode & 0o777 == 0o710
    assert (folder.st_uid, folder.st_gid) == (0, live.machine.idmap_base)
    sock = live.machine.paths.channel_socket
    found = os.stat(sock)  # noqa: PTH116
    assert found.st_mode & 0o777 == 0o600
    assert found.st_uid == live.machine.idmap_base
    await _host_user_is_refused(sock)
    # The machine still reaches it (the round trip test covers TCP too).
    code, _, _ = await sh(
        live, "curl -s -f --unix-socket /hagent/ipc/hagent.sock http://hagent/self"
    )
    assert code == 0


async def test_the_machine_has_no_guest_api(live: Live) -> None:
    code, _, _ = await sh(live, "test -e /dev/incus")
    assert code != 0


async def test_incus_takes_a_pinned_base_that_is_in_use(live: Live) -> None:
    # Incus does not check a pinned base against other instances, so the
    # install lock and the overlap test of the outer shell must (review S1).
    paths = paths_for(live.config, "h210t-dup")
    # Incus refuses a disk device with no source. ``provision`` makes the
    # directories before its create too.
    live.machines._host_dirs(paths, live.machine.idmap_base)
    body = {
        "name": paths.machine,
        "type": "container",
        "source": {"type": "image", "fingerprint": live.image.fingerprint},
        "profiles": [],
        "config": live.machines._instance_config("dup", live.machine.idmap_base, paths),
        "devices": live.machines._devices(paths, reserve=False),
    }
    try:
        await live.incus.create(body, paths, live.image.fingerprint)
        data = await live.incus.instance(paths.machine)
        assert data["config"]["security.idmap.base"] == str(live.machine.idmap_base)
    finally:
        try:
            await live.incus.delete(paths.machine, paths)
        except IncusError as err:
            # A refused create leaves no instance. Show its error, not this.
            if not err.not_found:
                raise


async def test_no_foreign_range_in_the_hagent_range(live: Live) -> None:
    instances = await live.incus.instances()
    assert foreign_overlaps(live.config, instances) == []
    # The machine counts as an isolated range of its own size.
    mine = [r for r in used_idmap_ranges(instances) if r.instance == live.machine.name]
    assert {(r.base, r.size) for r in mine} == {(live.machine.idmap_base, 65536)}


# ------------------------------------------------------ the ports (TASK-210.6)

PORT_KEY = "ui-itest"
PORT = 8124


async def _port_get(sock: str, path: str) -> tuple[int, str]:
    """One GET from the host to a port socket of the machine."""
    connector = aiohttp.UnixConnector(path=sock)
    timeout = aiohttp.ClientTimeout(total=10)
    async with (
        aiohttp.ClientSession(connector=connector, timeout=timeout) as session,
        session.get(f"http://127.0.0.1:{PORT}{path}") as response,
    ):
        return response.status, await response.text()


async def _port_answers(sock: str) -> tuple[int, str]:
    """Wait until the program in the machine answers through the socket."""
    error: Exception | None = None
    for _ in range(30):
        try:
            return await _port_get(sock, "/hostname")
        except (aiohttp.ClientError, OSError) as err:
            error = err
            await asyncio.sleep(1)
    msg = f"the port does not answer: {error}"
    raise AssertionError(msg)


async def _serve(live: Live) -> None:
    await sh(live, "systemctl stop h210ui 2>/dev/null; systemctl reset-failed h210ui")
    code, _, err = await sh(
        live,
        f"systemd-run --unit=h210ui python3 -m http.server {PORT}"
        " --bind 127.0.0.1 --directory /etc",
    )
    assert code == 0, err


async def test_a_port_forwards_through_a_host_socket(live: Live) -> None:
    """A proxy device with bind=host listens on a socket in the host
    directory of the machine and connects to the loopback of the machine.
    The spike did not test it. The test also reports the owner and the mode
    that Incus gives the socket."""
    await _serve(live)
    try:
        sock = await live.machines.forward_port(AGENT, PORT_KEY, PORT)
        assert sock == f"{live.machine.paths.channel_dir}/port-{PORT_KEY}.sock"
        data = await live.incus.instance(live.machine.name)
        assert data["devices"][f"hagent-port-{PORT_KEY}"] == {
            "type": "proxy",
            "bind": "host",
            "listen": f"unix:{sock}",
            "connect": f"tcp:127.0.0.1:{PORT}",
        }
        status, text = await _port_answers(sock)
        assert status == 200
        assert text.strip()
        found = os.stat(sock)  # noqa: PTH116
        # Report for the lead: the owner and the mode of the socket.
        print(
            f"port socket: uid={found.st_uid} gid={found.st_gid}"
            f" mode={found.st_mode & 0o777:o}"
        )
        # Each host user can pass the directory. The socket refuses the
        # others: only host root can write to it.
        assert found.st_uid == 0
        assert found.st_mode & 0o022 == 0
    finally:
        await sh(live, "systemctl stop h210ui")
        await live.machines.unforward_port(AGENT, PORT_KEY)


async def test_a_host_user_cannot_reach_a_port_socket(live: Live) -> None:
    await _serve(live)
    try:
        sock = await live.machines.forward_port(AGENT, PORT_KEY, PORT)
        await _port_answers(sock)
        probe = (
            f"import socket\ns = socket.socket(socket.AF_UNIX)\ns.connect({sock!r})\n"
        )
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
    finally:
        await sh(live, "systemctl stop h210ui")
        await live.machines.unforward_port(AGENT, PORT_KEY)


async def test_root_in_the_machine_cannot_move_a_port_socket(live: Live) -> None:
    """The machine sees the host directory read-only at /hagent/ipc. Root
    there cannot delete or replace the socket of a port, and cannot connect
    to it."""
    await _serve(live)
    try:
        sock = await live.machines.forward_port(AGENT, PORT_KEY, PORT)
        await _port_answers(sock)
        inside = f"/hagent/ipc/port-{PORT_KEY}.sock"
        code, _, _ = await sh(live, f"test -S {inside}")
        assert code == 0
        code, _, _ = await sh(live, f"rm -f {inside} || true; test -S {inside}")
        assert code == 0
        code, _, _ = await sh(live, f"ln -sf /etc/passwd {inside}; test -S {inside}")
        assert code == 0
        code, _, _ = await sh(live, "touch /hagent/ipc/port-ui-other.sock")
        assert code != 0
        assert stat.S_ISSOCK(os.stat(sock).st_mode)  # noqa: PTH116
        status, _ = await _port_get(sock, "/hostname")
        assert status == 200
        # The socket belongs to root of the host (mode 644). Root in the
        # machine is an unprivileged user of the host, so the machine cannot
        # use the host side of its own port at all.
        code, _, _ = await sh(
            live,
            f"curl -s --unix-socket {inside} http://x/hostname",
        )
        assert code != 0
    finally:
        await sh(live, "systemctl stop h210ui")
        await live.machines.unforward_port(AGENT, PORT_KEY)


async def test_a_port_survives_a_restart_and_a_removal_ends_it(live: Live) -> None:
    await _serve(live)
    sock = await live.machines.forward_port(AGENT, PORT_KEY, PORT)
    try:
        await _port_answers(sock)
        await live.machines.stop(AGENT)
        await live.machines.start(AGENT)
        await _wait_running(live)
        await _serve(live)
        status, _ = await _port_answers(sock)
        assert status == 200
        assert await live.machines.unforward_port(AGENT, PORT_KEY)
        data = await live.incus.instance(live.machine.name)
        assert f"hagent-port-{PORT_KEY}" not in data["devices"]
        with pytest.raises((aiohttp.ClientError, OSError)):
            await _port_get(sock, "/hostname")
    finally:
        await sh(live, "systemctl stop h210ui")
        await live.machines.unforward_port(AGENT, PORT_KEY)


async def test_a_port_device_never_reaches_the_host(live: Live) -> None:
    """The allowlist refuses each port device that listens on a host
    address or connects outside the loopback of the machine. Incus never
    sees it."""
    channel = live.machine.paths.channel_dir
    before = len((await live.incus.instance(live.machine.name))["devices"])
    for device in (
        {"listen": "tcp:0.0.0.0:8125", "connect": "tcp:127.0.0.1:8125"},
        {"listen": f"unix:{channel}/port-ui-x.sock", "connect": "tcp:10.0.0.1:80"},
        {
            "listen": f"unix:{channel}/port-ui-x.sock",
            "connect": "unix:/var/lib/incus/unix.socket",
        },
        {"listen": "unix:/run/port-ui-x.sock", "connect": "tcp:127.0.0.1:8125"},
    ):
        with pytest.raises(ForbiddenConfigError):
            await live.incus.patch(
                live.machine.name,
                {
                    "devices": {
                        "hagent-port-ui-x": {"type": "proxy", "bind": "host", **device}
                    }
                },
                live.machine.paths,
            )
    after = len((await live.incus.instance(live.machine.name))["devices"])
    assert after == before


# ----------------------------------------------------- the egress (TASK-210.39)

# A public address that the fake resolver gives. No packet goes there.
PUBLIC = "8.8.8.8"
PROXY = "http://127.0.0.1:3128"


@dataclass
class Out:
    """The egress of the shared machine, and the addresses that it used."""

    egress: Egress
    agent_id: str
    connects: list[tuple[str, int]]
    # The refused networks of the setting (TASK-210.40).
    refused: list[IPNetwork]


@asynccontextmanager
async def _egress(live: Live) -> AsyncIterator[Out]:
    """Serve the egress socket of the shared machine with the list
    ``a.example:80``. The list comes from an agent of the fake home."""
    connects: list[tuple[str, int]] = []
    refused: list[IPNetwork] = []

    async def answer(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        with contextlib.suppress(OSError, asyncio.IncompleteReadError):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\nweb!")
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    async def connect(address: IPAddress, asked: int, head: int) -> Stream:
        connects.append((str(address), asked))
        return await egress_module.connect(
            ipaddress.ip_address("127.0.0.1"), port, head
        )

    agent = await live.ha.agent(kind="machine", machine={"egress": ["a.example:80"]})
    egress = Egress(
        live.ha.db,
        HostNetworks(live.incus.host_networks),
        lambda: "2026-12-11",
        protected=frozenset({8099}),
        refused=lambda: tuple(refused),
        lookup=lambda _name: [ipaddress.ip_address(PUBLIC)],
        connect=connect,
    )
    await egress.open(
        agent.id, Path(live.machine.paths.egress_socket), live.machine.idmap_base
    )
    try:
        yield Out(egress, agent.id, connects, refused)
    finally:
        await egress.close_all()
        server.close()


async def _web(live: Live, user: str = "root") -> str:
    """The answer of the listed host, with only the variables of the image."""
    command = "curl -s -m 30 http://a.example/"
    _, out, err = await sh(
        live, f"runuser -u {user} -- bash -c 'set -a; . /hagent/run/env; {command}'"
    )
    return out or err


# One word for each address and port: what a direct connection gives.
REACH = textwrap.dedent(
    """
    import socket, sys

    for address in sys.argv[1:]:
        for port in (22, 53, 80, 443):
            try:
                socket.create_connection((address, port), 1).close()
                print("open")
            except ConnectionRefusedError:
                print("refused")
            except OSError:
                print("none")
    """
)


async def test_the_egress_proxy_is_the_only_way_out(live: Live) -> None:
    """AC #1."""
    async with _egress(live) as out:
        assert await _web(live) == "web!"
        assert await _web(live, "nobody") == "web!"
        # A login shell of the image has the variables too.
        _, text, _ = await sh(live, "bash -lc 'curl -s -m 30 http://a.example/'")
        assert text == "web!"
        # The same through CONNECT, as a TLS client does.
        _, text, err = await sh(
            live, f"curl -s -m 30 -p -x {PROXY} http://a.example:80/"
        )
        assert text == "web!", err
        assert set(out.connects) == {(PUBLIC, 80)}
        count = len(out.connects)
        _, text, _ = await sh(live, f"curl -s -m 30 -x {PROXY} http://b.example/")
        assert text == "egress_denied: b.example\n"
        code, _, _ = await sh(live, f"curl -s -m 30 -p -x {PROXY} http://b.example/")
        assert code != 0

        # No DNS: the machine cannot resolve the listed host or another one.
        for name in ("a.example", "deb.debian.org"):
            code, text, _ = await sh(live, f"timeout 30 getent ahosts {name}")
            assert (code != 0, text) == (True, "")
        # No other route. The second round has an interface that root in the
        # machine made, with a default route: it leads nowhere.
        host = [
            str(a.ip)
            for a in await _host_addresses()
            if not a.ip.is_loopback and not a.ip.is_link_local
        ]
        assert host
        for made in (False, True):
            if made:
                await sh(
                    live,
                    "ip link add out0 type dummy; ip addr add 198.51.100.2/24 dev out0;"
                    " ip link set out0 up; ip route add default dev out0",
                )
            _, text, err = await sh(
                live, f"{PYTHON} -c {shlex.quote(REACH)} {PUBLIC} {' '.join(host)}"
            )
            # A refusal also needs a route to the address.
            found = text.split()
            assert len(found) == 4 * (1 + len(host)), err
            assert not {"open", "refused"} & set(found), (made, found)
        await sh(live, "ip link del out0")
        assert len(out.connects) == count


async def test_a_refused_network_of_the_setting(live: Live) -> None:
    """TASK-210.40 AC #1: a listed name that resolves into a refused network
    gets 403, and an open tunnel to it closes after a change of the setting."""
    async with _egress(live) as out:
        script = (
            "import socket; s = socket.create_connection(('127.0.0.1', 3128));"
            " s.sendall(b'CONNECT a.example:80 HTTP/1.1\\r\\n\\r\\n');"
            " print(s.recv(12), flush=True); s.settimeout(60);"
            " [None for _ in iter(lambda: s.recv(100), b'')]; print('closed')"
        )
        waits = asyncio.create_task(sh(live, f'{PYTHON} -c "{script}"'))
        async with asyncio.timeout(60):
            flows = out.egress._sites[out.agent_id].flows
            while not any(f.answered for f in flows):  # noqa: ASYNC110 - polls
                await asyncio.sleep(0.05)
        out.refused[:] = [ipaddress.ip_network("8.8.8.0/24")]
        await out.egress.refuse_again()
        code, text, err = await waits
        assert code == 0, err
        assert text.split("\n")[:2] == ["b'HTTP/1.1 200'", "closed"]
        # A new request: the check after the DNS answer refuses it.
        count = len(out.connects)
        _, text, _ = await sh(live, f"curl -s -m 30 -x {PROXY} http://a.example/")
        assert text == "egress_denied: a.example (its address is refused)\n"
        assert len(out.connects) == count
        await out.egress.flush()
        rows = await live.ha.db.run(lambda c: egress_log.records(c, out.agent_id, 50))
        assert {(r["result"], r["host"]) for r in rows} >= {
            ("closed", "a.example"),
            ("address", "a.example"),
        }
        # Without the network, the name works again at once.
        out.refused.clear()
        await out.egress.refuse_again()
        assert await _web(live) == "web!"


async def _host_addresses() -> list[ipaddress.IPv4Interface | ipaddress.IPv6Interface]:
    """The addresses of the interfaces of the sandbox host."""
    found = await asyncio.to_thread(
        subprocess.run,
        ["/usr/sbin/ip", "-j", "addr"],
        capture_output=True,
        text=True,
        check=True,
    )
    return [
        ipaddress.ip_interface(f"{a['local']}/{a['prefixlen']}")
        for link in json.loads(found.stdout)
        if not link["ifname"].startswith("veth")
        for a in link.get("addr_info", [])
        if "local" in a
    ]


async def test_incus_tells_the_networks_of_the_host(live: Live) -> None:
    """AC #2: the app can run in a container that does not see them."""
    found = set(await live.incus.host_networks())
    assert {a.network for a in await _host_addresses()} <= found


async def test_the_egress_works_after_a_restart(live: Live) -> None:
    async with _egress(live):
        await _restart(live)
        assert await _web(live) == "web!"
        code, owner, _ = await sh(live, "stat -c %U /hagent/ipc/egress.sock")
        assert (code, owner.strip()) == (0, "root")


async def _take_egress_away(live: Live) -> None:
    """Remove the device, as in a machine of an earlier app version. The app
    has no call for it, so the test writes to Incus."""
    path = f"/1.0/instances/{live.machine.name}"
    etag, data = await live.incus._exchange("GET", path)
    del data["devices"][EGRESS_DEVICE]
    keys = ("architecture", "config", "description", "ephemeral", "profiles")
    body = {k: data[k] for k in (*keys, "devices")}
    await live.incus._request("PUT", path, body, headers={"If-Match": str(etag)})
    live.machines._egress_checked.discard(live.machine.name)


async def test_a_running_machine_gets_the_egress(live: Live) -> None:
    """The hot-add for a machine of an earlier app version."""
    async with _egress(live):
        await _take_egress_away(live)
        assert await _web(live) != "web!"
        started = await sh(live, "cut -d' ' -f22 /proc/1/stat")
        assert await live.machines.add_egress(AGENT)
        assert await _web(live) == "web!"
        assert await sh(live, "cut -d' ' -f22 /proc/1/stat") == started
        assert not await live.machines.add_egress(AGENT)


async def test_a_program_on_the_egress_port_does_not_stop_the_machine(
    live: Live,
) -> None:
    """Incus cannot add the device while a program listens on port 3128. The
    machine runs on, and the next start adds it."""
    async with _egress(live):
        await _take_egress_away(live)
        code, _, err = await sh(
            live,
            f"systemd-run --quiet --unit=holder {PYTHON} -m http.server"
            " --bind 127.0.0.1 3128 && for i in $(seq 100); do"
            " curl -s -o /dev/null --noproxy '*' http://127.0.0.1:3128/ && exit 0;"
            " sleep 0.1; done; exit 1",
        )
        assert code == 0, err
        with pytest.raises(IncusError) as caught:
            await live.machines.add_egress(AGENT)
        # The app tries again after another error, and not after this one.
        assert caught.value.port_used, caught.value.message
        assert await live.machines.state(AGENT) == "running"
        await live.machines.stop(AGENT)
        assert await live.machines.add_egress(AGENT)
        await live.machines.start(AGENT)
        await _wait_running(live)
        assert await _web(live) == "web!"


async def test_a_list_change_closes_a_tunnel(live: Live) -> None:
    """AC #3 with the proxy of Incus between the program and the app."""
    async with _egress(live) as out:
        script = (
            "import socket; s = socket.create_connection(('127.0.0.1', 3128));"
            " s.sendall(b'CONNECT a.example:80 HTTP/1.1\\r\\n\\r\\n');"
            " print(s.recv(12), flush=True); s.settimeout(60);"
            " [None for _ in iter(lambda: s.recv(100), b'')]; print('closed')"
        )
        waits = asyncio.create_task(sh(live, f'{PYTHON} -c "{script}"'))
        async with asyncio.timeout(60):
            flows = out.egress._sites[out.agent_id].flows
            while not any(f.answered for f in flows):  # noqa: ASYNC110 - polls
                await asyncio.sleep(0.05)
        agent = await live.ha.agents.get(out.agent_id)
        data = agent.definition.to_data()
        data["machine"]["egress"] = []
        await live.ha.agents.update(
            agent.id, AgentDefinition.from_json(json.dumps(data))
        )
        await out.egress.apply(agent.id)
        code, text, err = await waits
        assert code == 0, err
        assert text.split("\n")[:2] == ["b'HTTP/1.1 200'", "closed"]
