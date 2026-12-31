"""TASK-210.3: the outer shell of the machine harness against a fake Incus
API: the allowlist, the machine lifecycle and the availability check.

No test needs Incus. ``test_machine_incus.py`` runs the same steps on a
real Incus server when ``HAGENT_INCUS_TEST=1``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import stat
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from hagent_app.config import Config
from hagent_app.machine import states
from hagent_app.machine.allowlist import (
    BIN_DEVICE,
    CHANNEL_DEVICE,
    EGRESS_DEVICE,
    IPC_DEVICE,
    RAW_SECCOMP,
    ROOT_DEVICE,
    RUN_DEVICE,
    SUBVOLUME_IOCTLS,
    ForbiddenConfigError,
    MachinePaths,
    check_create,
    check_devices,
    check_patch,
    folder_devices,
    ipc_device,
    paths_for,
)
from hagent_app.machine.check import check
from hagent_app.machine.client_dir import (
    ENV,
    env_text,
    write_bin_dir,
    write_env,
    write_tools,
)
from hagent_app.machine.config import IDMAP_SIZE, MachineConfig
from hagent_app.machine.incus import IncusClient, IncusError
from hagent_app.machine.lifecycle import (
    FILTER_RESTART,
    Machine,
    MachineError,
    Machines,
    machine_name,
)
from hagent_app.machine.metadata import write_set
from helpers.fake_incus import FakeIncus, fake_incus, short_dir
from helpers.images import TEST_IMAGE

MIB = 1024 * 1024


@dataclass
class Shell:
    fake: FakeIncus
    config: MachineConfig
    incus: IncusClient
    machines: Machines


@pytest.fixture
async def shell() -> AsyncIterator[Shell]:
    async with short_dir() as folder, fake_incus(folder) as fake:
        root = folder / "m"
        root.mkdir()
        config = MachineConfig(incus_socket=fake.socket, root_dir=str(root))
        incus = IncusClient(config)
        try:
            yield Shell(fake, config, incus, Machines(config, incus))
        finally:
            await incus.close()


# ----------------------------------------------------------------- allowlist


def _isolated(base: int, size: int | None = None) -> dict[str, Any]:
    config = {"security.idmap.isolated": "true", "volatile.idmap.base": str(base)}
    if size is not None:
        entry = {"Hostid": base, "Nsid": 0, "Maprange": size}
        config["volatile.idmap.next"] = json.dumps(
            [
                {"Isuid": True, "Isgid": False, **entry},
                {"Isuid": False, "Isgid": True, **entry},
            ]
        )
    return {"config": config, "devices": {}, "profiles": [], "status": "Running"}


def _create_body(shell: Shell, agent_id: str = "a1") -> dict[str, Any]:
    machines = shell.machines
    paths = machines.paths(agent_id)
    return {
        "name": paths.machine,
        "type": "container",
        "source": {"type": "image", "fingerprint": TEST_IMAGE},
        "profiles": [],
        "config": machines._instance_config(
            agent_id, shell.config.idmap_base_first, paths
        ),
        "devices": machines._devices(paths, reserve=False),
    }


def test_the_body_of_the_outer_shell_passes(shell: Shell) -> None:
    body = _create_body(shell)
    check_create(body, shell.machines.paths("a1"), shell.config, TEST_IMAGE)


@pytest.mark.parametrize(
    ("change", "match"),
    [
        (lambda b: b["config"].update({"security.privileged": "true"}), "allowlist"),
        (lambda b: b["config"].update({"security.nesting": "true"}), "allowlist"),
        (lambda b: b["config"].update({"raw.idmap": "both 0 0"}), "allowlist"),
        (lambda b: b["config"].update({"raw.apparmor": "x"}), "allowlist"),
        (lambda b: b["config"].update({"raw.seccomp": "x"}), "raw.seccomp"),
        (lambda b: b["config"].update({"linux.kernel_modules": "x"}), "allowlist"),
        (lambda b: b["config"].update({"environment.TOKEN": "x"}), "allowlist"),
        (
            lambda b: b["config"].update(
                {"raw.lxc": "lxc.mount.entry = / host none bind 0 0\n"}
            ),
            "raw.lxc",
        ),
        (lambda b: b["config"].update({"security.idmap.base": "0"}), "idmap"),
        (lambda b: b["config"].update({"security.idmap.isolated": "false"}), "isol"),
        (lambda b: b["config"].update({"limits.memory": "100%"}), "limits.memory"),
        (lambda b: b["config"].update({"user.hagent.agent_id": "a b"}), "agent_id"),
        (lambda b: b.update({"profiles": ["default"]}), "profile"),
        (lambda b: b.update({"type": "virtual-machine"}), "containers"),
        (lambda b: b.update({"source": {"type": "image", "alias": "x"}}), "image"),
        (
            lambda b: b["source"].update({"fingerprint": TEST_IMAGE[:12]}),
            "image",
        ),
        (lambda b: b["source"].update({"fingerprint": "0" * 64}), "image"),
        (lambda b: b.update({"ephemeral": True}), "not allowed"),
        (
            lambda b: b["devices"].update({"eth0": {"type": "nic", "network": "x"}}),
            "eth0",
        ),
        (
            lambda b: b["devices"].update(
                {"gpu": {"type": "gpu"}, "kvm": {"type": "unix-char"}}
            ),
            "allowlist",
        ),
        (
            lambda b: b["devices"]["hagent-bin"].update({"source": "/"}),
            "hagent-bin",
        ),
        (
            lambda b: b["devices"]["hagent-bin"].update({"readonly": "false"}),
            "hagent-bin",
        ),
        (
            lambda b: b["devices"]["hagent-run"].update({"path": "/hagent"}),
            "hagent-run",
        ),
        (
            lambda b: b["devices"].update(
                {
                    "hagent-opt": {
                        "type": "disk",
                        "source": "/x",
                        "path": "/opt/hagent",
                        "readonly": "true",
                        "shift": "true",
                    }
                }
            ),
            "hagent-opt",
        ),
        (
            lambda b: b["devices"][CHANNEL_DEVICE].update(
                {"connect": "unix:/var/lib/incus/unix.socket"}
            ),
            CHANNEL_DEVICE,
        ),
        (
            lambda b: b["devices"][CHANNEL_DEVICE].update({"bind": "host"}),
            CHANNEL_DEVICE,
        ),
        # TASK-210.39: no socket of the host, of another machine or of the
        # channel, no other port, and no way into the machine.
        *(
            (
                lambda b, change=change: b["devices"][EGRESS_DEVICE].update(change),
                EGRESS_DEVICE,
            )
            for change in (
                {"connect": "unix:/var/lib/incus/unix.socket"},
                {"connect": "tcp:127.0.0.1:80"},
                {"connect": "unix:/var/lib/hagent-machines/channels/b/egress.sock"},
                {"listen": "tcp:0.0.0.0:3128"},
                {"listen": "tcp:127.0.0.1:22"},
                {"bind": "host"},
                {"nat": "true"},
            )
        ),
        (lambda b: b["devices"].pop(EGRESS_DEVICE), "exactly"),
        (lambda b: b["devices"][ROOT_DEVICE].update({"pool": "other"}), "root"),
        (lambda b: b["devices"].pop(CHANNEL_DEVICE), "exactly"),
        (lambda b: b["config"].pop("limits.memory"), "config keys"),
        (lambda b: b["config"].pop("security.idmap.isolated"), "config keys"),
        (lambda b: b["config"].pop("user.hagent.managed"), "config keys"),
        (lambda b: b["config"].update({"security.guestapi": "true"}), "guestapi"),
    ],
)
async def test_a_refused_create_sends_no_request(
    shell: Shell, change: Any, match: str
) -> None:
    body = _create_body(shell)
    change(body)
    with pytest.raises(ForbiddenConfigError, match=match):
        await shell.incus.create(body, shell.machines.paths("a1"), TEST_IMAGE)
    assert shell.fake.requests == []


async def test_a_refused_patch_sends_no_request(shell: Shell) -> None:
    paths = shell.machines.paths("a1")
    for body in (
        {"config": {"security.privileged": "true"}},
        {"config": {"raw.seccomp": "2\ndenylist\n"}},
        {"config": {"raw.seccomp": ""}},
        # Only a revert writes a part of the host, and only one that was there.
        {"config": {"limits.memory": "50%"}},
        # The text without its last line.
        {"config": {"raw.seccomp": "".join(RAW_SECCOMP.splitlines(True)[:-1])}},
        {"devices": {"host": {"type": "disk", "source": "/", "path": "/host"}}},
        {"devices": {ROOT_DEVICE: {"type": "disk", "path": "/", "pool": "x"}}},
        {"description": "x"},
    ):
        with pytest.raises(ForbiddenConfigError):
            await shell.incus.patch(paths.machine, body, paths)
    with pytest.raises(ValueError, match="not the machine"):
        await shell.incus.patch("other", {}, paths)
    assert shell.fake.requests == []


async def test_a_state_change_or_delete_of_another_instance_sends_no_request(
    shell: Shell,
) -> None:
    paths = shell.machines.paths("a1")
    for name in ("other", "web", paths.machine + "x"):
        with pytest.raises(ValueError, match="not the machine"):
            await shell.incus.set_state(name, "stop", paths)
        with pytest.raises(ValueError, match="not the machine"):
            await shell.incus.delete(name, paths)
    # Paths outside the prefix fail too, also when the name matches them.
    foreign = paths_for(shell.config, "web")
    with pytest.raises(ValueError, match="not the machine"):
        await shell.incus.delete("web", foreign)
    assert shell.fake.requests == []


async def test_an_operation_past_its_time_limit_is_a_timeout(shell: Shell) -> None:
    await shell.machines.provision("a1")
    shell.fake.pending_operations = True
    incus = IncusClient(replace(shell.config, timeout_seconds=1))
    try:
        with pytest.raises(IncusError, match="did not finish") as err:
            await Machines(shell.config, incus).start("a1")
    finally:
        await incus.close()
    assert err.value.status == 504


def test_a_channel_path_with_unsafe_characters_is_refused() -> None:
    with pytest.raises(ValueError, match="root_dir"):
        MachineConfig(root_dir="/var/lib/x\nlxc.mount.entry = / host")
    with pytest.raises(ValueError, match="root_dir"):
        MachineConfig(root_dir="relative/dir")


def test_the_machine_name_comes_from_the_agent_id() -> None:
    config = MachineConfig()
    assert machine_name(config, "0f3A_b") == "hagent-0f3a-b"
    assert len(machine_name(config, "a" * 200)) <= 63
    with pytest.raises(MachineError):
        machine_name(config, "__")


# ----------------------------------------------------------------- lifecycle


async def test_provision_builds_a_machine_without_profile_or_nic(shell: Shell) -> None:
    machine = await shell.machines.provision("a1")
    data = shell.fake.instances[machine.name]
    assert data["profiles"] == []
    assert set(data["devices"]) == {
        "root",
        "hagent-ipc",
        "hagent-bin",
        "hagent-run",
        "hagent-channel",
        "hagent-egress",
    }
    assert all(d["type"] != "nic" for d in data["devices"].values())
    config = data["config"]
    assert config["security.idmap.isolated"] == "true"
    assert config["security.idmap.base"] == str(shell.config.idmap_base_first)
    assert config["limits.memory"] == "1024MiB"
    assert config["limits.cpu.allowance"] == "100ms/100ms"
    assert config["limits.processes"] == "2000"
    # The root disk holds the disk limit and the image (btrfs counts it).
    root = data["devices"]["root"]
    assert root["size"] == f"{(10 * 1024 + 512) * MIB}B"
    channel_dir = shell.config.channel_dir(machine.name)
    assert channel_dir.is_dir()
    # Each folder is a locked read-only disk device in its only form (TASK-259).
    assert "raw.lxc" not in config
    assert data["devices"]["hagent-ipc"] == {
        "type": "disk",
        "source": str(channel_dir),
        "path": "/hagent/ipc",
        "readonly": "true",
    }
    assert data["devices"]["hagent-bin"] == {
        "type": "disk",
        "source": str(shell.config.bin_dir),
        "path": "/hagent/bin",
        "readonly": "true",
    }
    assert data["devices"]["hagent-run"] == {
        "type": "disk",
        "source": str(shell.config.meta_dir(machine.name)),
        "path": "/hagent/run",
        "readonly": "true",
    }
    # The env file is there before the first start.
    env = shell.config.meta_dir(machine.name) / "env"
    assert env.read_text() == env_text()
    assert config["raw.seccomp"] == RAW_SECCOMP
    assert data["devices"]["hagent-channel"]["connect"] == (
        f"unix:{channel_dir}/hagent.sock"
    )
    assert data["devices"]["hagent-egress"] == {
        "type": "proxy",
        "bind": "instance",
        "listen": "tcp:127.0.0.1:3128",
        "connect": f"unix:{channel_dir}/egress.sock",
    }
    assert data["status"] == "Stopped"
    # A second provision changes nothing.
    again = await shell.machines.provision("a1")
    assert again == machine
    assert len([w for w in shell.fake.writes() if w[0] == "POST"]) == 1


def test_the_seccomp_filter_refuses_the_subvolume_ioctls() -> None:
    """TASK-210.43: the filter keeps the default lines of Incus and refuses
    the four ioctls that make a btrfs subvolume or snapshot. It compares only
    the low 32 bits, because the kernel ignores the high bits."""
    assert SUBVOLUME_IOCTLS == (0x50009401, 0x5000940E, 0x50009417, 0x50009418)
    lines = RAW_SECCOMP.splitlines()
    # The default policy of Incus 6.0 for an unprivileged container, as Incus
    # writes it for a machine with no ``raw.seccomp``.
    assert lines[:10] == [
        "2",
        "denylist",
        "[all]",
        "reject_force_umount  # comment this to allow umount -f;  not recommended",
        "[all]",
        "kexec_load errno 38",
        "open_by_handle_at errno 38",
        "init_module errno 38",
        "finit_module errno 38",
        "delete_module errno 38",
    ]
    assert len(lines) == 14
    assert lines[-4:] == [
        f"ioctl errno 1 [1,{n},SCMP_CMP_MASKED_EQ,4294967295]"
        for n in (1342215169, 1342215182, 1342215191, 1342215192)
    ]


async def test_a_start_gives_an_old_machine_the_filter_first(shell: Shell) -> None:
    """TASK-210.43: a machine of an earlier app version has no filter. The
    start adds it before Incus starts the machine, so the filter holds from
    the first boot."""
    machine = await shell.machines.provision("a1")
    shell.fake.instances[machine.name]["config"].pop("raw.seccomp")
    shell.fake.requests.clear()
    await shell.machines.start("a1")
    writes = shell.fake.writes()
    assert writes[0][0] == "PATCH"
    assert writes[0][2] == {"config": {"raw.seccomp": RAW_SECCOMP}}
    assert writes[1][0] == "PUT"
    assert shell.fake.instances[machine.name]["config"]["raw.seccomp"] == RAW_SECCOMP
    # The next start sends no patch.
    await shell.machines.stop("a1")
    shell.fake.requests.clear()
    await shell.machines.start("a1")
    assert [w[0] for w in shell.fake.writes()] == ["PUT"]


@dataclass
class _Records:
    """The state records as the lifecycle sees them: each step with its
    cause."""

    steps: list[tuple[str, str, str]] = field(default_factory=list)

    @contextlib.contextmanager
    def step(self, agent_id: str, change: str) -> Iterator[None]:
        cause = states._STEP_CAUSE.get()
        self.steps.append((agent_id, change, cause.reason))
        yield

    async def done(self, _agent_id: str, _change: str) -> None:
        return None

    async def look(self) -> bool:
        return True


def _states(shell: Shell, name: str) -> list[str]:
    return [
        w[2]["action"]
        for w in shell.fake.writes()
        if w[0] == "PUT" and w[1] == f"/1.0/instances/{name}/state"
    ]


async def test_a_running_machine_without_the_filter_restarts(shell: Shell) -> None:
    """TASK-210.43 review I1: Incus loads the filter only at a start. So a
    start of the app restarts a machine that runs without it, and the stop
    gets a record with its cause."""
    records = _Records()
    shell.machines.records = records  # type: ignore[assignment]
    stopped: list[str] = []
    shell.machines.stopped = stopped.append
    machine = await shell.machines.provision("a1")
    await shell.machines.start("a1")
    shell.fake.instances[machine.name]["config"].pop("raw.seccomp")
    shell.fake.requests.clear()
    records.steps.clear()
    result = await shell.machines.start("a1")
    assert result.started
    assert _states(shell, machine.name) == ["stop", "start"]
    writes = shell.fake.writes()
    assert writes[0][2] == {"config": {"raw.seccomp": RAW_SECCOMP}}
    assert shell.fake.instances[machine.name]["status"] == "Running"
    assert ("a1", "stop", FILTER_RESTART) in records.steps
    assert stopped == ["a1"]


async def test_a_running_machine_with_the_filter_does_not_restart(
    shell: Shell,
) -> None:
    machine = await shell.machines.provision("a1")
    await shell.machines.start("a1")
    shell.fake.requests.clear()
    result = await shell.machines.start("a1")
    assert not result.started
    assert _states(shell, machine.name) == ["start"]
    assert [w[0] for w in shell.fake.writes()] == ["PUT"]


async def test_a_refused_filter_patch_ends_the_start(shell: Shell) -> None:
    """TASK-210.43 review I2: no start without the filter."""
    machine = await shell.machines.provision("a1")
    shell.fake.instances[machine.name]["config"].pop("raw.seccomp")
    shell.fake.refused_config = {"raw.seccomp"}
    shell.fake.requests.clear()
    with pytest.raises(IncusError):
        await shell.machines.start("a1")
    assert _states(shell, machine.name) == []
    assert shell.fake.instances[machine.name]["status"] == "Stopped"


async def test_the_converge_patch_leaves_the_filter_to_the_start(
    shell: Shell,
) -> None:
    """A patch of the key on a machine that runs would hide that the machine
    runs without the filter. So only the start sets it, and restarts."""
    machine = await shell.machines.provision("a1")
    await shell.machines.start("a1")
    config = shell.fake.instances[machine.name]["config"]
    config.pop("raw.seccomp")
    config["limits.memory"] = "1MiB"
    # The limits that the app wrote last were others (TASK-292.22).
    config["user.hagent.limits"] = "1MiB 1% 1GiB"
    assert await shell.machines.apply_limits("a1")
    assert "raw.seccomp" not in config
    shell.fake.requests.clear()
    await shell.machines.start("a1")
    assert _states(shell, machine.name) == ["stop", "start"]
    assert config["raw.seccomp"] == RAW_SECCOMP


async def test_each_machine_gets_its_own_pinned_idmap_range(shell: Shell) -> None:
    # An isolated instance outside hagent holds the end of slot 0 and the
    # start of slot 1.
    first = shell.config.idmap_base_first
    shell.fake.instances["other"] = _isolated(first + 5)
    one = await shell.machines.provision("a1")
    two = await shell.machines.provision("a2")
    assert one.idmap_base == first + 2 * IDMAP_SIZE
    assert two.idmap_base == first + 3 * IDMAP_SIZE
    assert await shell.machines.managed() == {one.name: "a1", two.name: "a2"}


async def test_a_range_that_starts_below_a_slot_blocks_it(shell: Shell) -> None:
    # Incus gives unpinned isolated ranges on its own grid, which does not
    # line up with the hagent slots. A range that starts below slot 0 and
    # runs into it blocks slot 0 (review S1).
    first = shell.config.idmap_base_first
    shell.fake.instances["other"] = _isolated(first - 1000, IDMAP_SIZE)
    # A range with a bigger size from security.idmap.size reaches slot 1.
    shell.fake.instances["big"] = _isolated(first + IDMAP_SIZE - 10)
    shell.fake.instances["big"]["config"]["security.idmap.size"] = "100"
    # A shared (not isolated) map spans the whole Incus range by design.
    shell.fake.instances["shared"] = {
        "config": {
            "volatile.idmap.base": "0",
            "volatile.idmap.next": json.dumps(
                [{"Isuid": True, "Hostid": 1000000, "Nsid": 0, "Maprange": 10**9}]
            ),
        },
        "devices": {},
        "profiles": [],
        "status": "Running",
    }
    machine = await shell.machines.provision("a1")
    assert machine.idmap_base == first + 2 * IDMAP_SIZE


async def test_two_provisions_at_once_get_two_ranges(shell: Shell) -> None:
    # Each create takes time: without the install lock, both provisions
    # read the instance list before either create and take the same base.
    shell.fake.create_delay = 0.05
    one, two = await asyncio.gather(
        shell.machines.provision("a1"), shell.machines.provision("a2")
    )
    assert {one.idmap_base, two.idmap_base} == {
        shell.config.idmap_base_first,
        shell.config.idmap_base_first + IDMAP_SIZE,
    }


def test_the_hagent_range_is_far_above_the_incus_ranges() -> None:
    config = MachineConfig()
    assert config.idmap_base_first == 500_000_000
    # It fits in the root range of a host with root:1000000:1000000000.
    assert config.idmap_end <= 1_000_000 + 1_000_000_000
    with pytest.raises(ValueError, match="2\\^32"):
        MachineConfig(idmap_base_first=2**32 - IDMAP_SIZE, idmap_slots=2)


async def test_no_free_idmap_range_fails(shell: Shell) -> None:
    machines = Machines(replace(shell.config, idmap_slots=1), shell.incus)
    await machines.provision("a1")
    with pytest.raises(MachineError, match="idmap"):
        await machines.provision("a2")


async def test_start_stop_and_remove(shell: Shell) -> None:
    machines = shell.machines
    assert await machines.state("a1") == "missing"
    machine = await machines.provision("a1")
    assert await machines.state("a1") == "stopped"
    assert (await machines.start("a1")).grew is False
    assert await machines.state("a1") == "running"
    # Only host root and the machine may reach the channel socket (review
    # S4): each user may pass both directories, only host root writes there,
    # and the mode of the socket keeps the others out.
    assert shell.config.channels_dir.stat().st_mode & 0o777 == 0o711
    assert os.stat(machine.paths.channel_dir).st_mode & 0o777 == 0o710  # noqa: PTH116
    # A second start and a second stop are no errors.
    await machines.start("a1")
    await machines.stop("a1")
    await machines.stop("a1")
    assert await machines.state("a1") == "stopped"
    await machines.start("a1")
    sock = Path(machine.paths.channel_socket)
    sock.write_text("")  # stands in for the channel socket  # noqa: ASYNC240
    assert await machines.remove("a1") is True
    assert machine.name not in shell.fake.instances
    assert not sock.exists()  # noqa: ASYNC240
    assert not Path(machine.paths.channel_dir).exists()  # noqa: ASYNC240
    assert await machines.remove("a1") is False


@pytest.mark.parametrize("busy", [0, 3])
async def test_a_full_disk_gets_the_reserve_once(
    shell: Shell, monkeypatch: pytest.MonkeyPatch, busy: int
) -> None:
    monkeypatch.setattr("hagent_app.machine.lifecycle.BUSY_WAIT_SECONDS", 0.0)
    shell.fake.busy_after_failed_start = busy
    machines = shell.machines
    machine = await machines.provision("a1")
    shell.fake.full_disk_starts = 1
    result = await machines.start("a1")
    assert result.grew is True
    assert "a1" in machines.reserve_used
    size = shell.fake.instances[machine.name]["devices"]["root"]["size"]
    assert size == f"{(10 * 1024 + 512 + 64) * MIB}B"
    # A second full start sets the same size: the reserve does not grow.
    await machines.stop("a1")
    shell.fake.full_disk_starts = 1
    await machines.start("a1")
    assert shell.fake.instances[machine.name]["devices"]["root"]["size"] == size
    # After an app restart, the root size tells that the reserve is in use.
    again = Machines(shell.config, shell.incus)
    assert "a1" not in again.reserve_used
    await again.get("a1")
    assert "a1" in again.reserve_used


async def test_the_reserve_keeps_a_disk_that_a_person_set_in_incus(
    shell: Shell, monkeypatch: pytest.MonkeyPatch
) -> None:
    """TASK-301: a start with a full disk adds the reserve to the size that the
    disk has. It does not go back to the size of the definition."""
    monkeypatch.setattr("hagent_app.machine.lifecycle.BUSY_WAIT_SECONDS", 0.0)
    machine = await shell.machines.provision("a1")
    root = shell.fake.instances[machine.name]["devices"]["root"]
    root["size"] = f"{(20 * 1024 + 512) * MIB}B"
    full = f"{(20 * 1024 + 512 + 64) * MIB}B"
    machines = shell.machines
    for _ in range(2):
        shell.fake.full_disk_starts = 1
        assert (await machines.start("a1")).grew is True
        device = shell.fake.instances[machine.name]["devices"]["root"]
        assert device["size"] == full
        await machines.stop("a1")
        # The next run of the app sees that the reserve is in use.
        machines = Machines(shell.config, shell.incus)
        await machines.get("a1")
        assert "a1" in machines.reserve_used
    assert (await machines.limits_now("a1"))["disk_gib"] == 20


async def test_a_stop_with_an_error_that_stopped_is_no_error(shell: Shell) -> None:
    machines = shell.machines
    await machines.provision("a1")
    await machines.start("a1")
    shell.fake.stop_error = (
        "Failed clearing ownership: chown /var/lib/incus/containers/x: "
        "disk quota exceeded"
    )
    await machines.stop("a1")
    assert await machines.state("a1") == "stopped"
    stops = [w for w in shell.fake.writes() if w[2] and w[2].get("action") == "stop"]
    assert len(stops) == 1


def test_the_full_disk_errors_of_incus() -> None:
    """TASK-210.5: Incus can give the failed write of backup.yaml without
    its cause."""
    for message in (
        "Failed to write backup.yaml: disk quota exceeded",
        "write /var/lib/incus/x/backup.yaml: no space left on device",
        "saving config file for the container failed",
    ):
        assert IncusError(500, message).disk_full
    assert not IncusError(500, "Instance is busy").disk_full


def test_the_busy_errors_of_incus() -> None:
    text = 'Instance is busy running a "stop" operation'
    assert IncusError(400, f"Failed to create instance update operation: {text}").busy
    assert IncusError(412, "Precondition failed").busy
    assert not IncusError(500, "Failed to run: forkstart: exit status 1").busy


async def test_another_start_error_passes(shell: Shell) -> None:
    with pytest.raises(IncusError) as err:
        await shell.machines.start("a1")
    assert err.value.not_found


async def test_an_instance_of_another_agent_is_not_taken(shell: Shell) -> None:
    name = machine_name(shell.config, "a1")
    shell.fake.instances[name] = {
        "config": {"security.idmap.base": "1"},
        "devices": {},
        "profiles": [],
        "status": "Stopped",
    }
    with pytest.raises(MachineError, match="not the machine"):
        await shell.machines.provision("a1")


# ------------------------------------------------------------------- client dir


def test_the_env_file_holds_no_secret_and_names_the_new_socket(
    tmp_path: Path,
) -> None:
    write_env(tmp_path)
    assert (tmp_path / "env").read_text() == env_text()
    assert dict(ENV)["HAGENT_SOCKET"] == "/hagent/ipc/hagent.sock"
    # Each key or token value is the dummy value of section 3.3.
    for name, value in ENV:
        if name.endswith(("_KEY", "_TOKEN")):
            assert value == "hagent"
    # A write of the same text keeps the file; a changed file is replaced.
    inode = (tmp_path / "env").stat().st_ino
    write_env(tmp_path)
    assert (tmp_path / "env").stat().st_ino == inode
    (tmp_path / "env").write_text("HAGENT_SOCKET=/run/hagent/hagent.sock\n")
    write_env(tmp_path)
    assert (tmp_path / "env").read_text() == env_text()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["env"]


def test_the_programs_of_the_bin_dir_are_executable(tmp_path: Path) -> None:
    """For TASK-257: a program in /hagent/bin has mode 0755, the README keeps
    0644. A program cannot take the name of the README."""
    folder = tmp_path / "bin"
    write_bin_dir(folder, {"hagent": b"\x7fELF fake"})
    program = folder / "hagent"
    assert program.is_symlink()
    assert program.read_bytes() == b"\x7fELF fake"
    assert stat.S_IMODE(program.stat().st_mode) == 0o755
    assert stat.S_IMODE((folder / "README.md").stat().st_mode) == 0o644
    with pytest.raises(ValueError, match="README"):
        write_bin_dir(folder, {"README.md": b"x"})
    # A later set with no program drops it.
    write_bin_dir(folder)
    assert not program.exists()


async def test_the_check_needs_no_image(shell: Shell) -> None:
    """TASK-264.2: a create imports its image, so an Incus with no image can
    run machines. The key ``image`` of an old options file still loads."""
    shell.fake.images.clear()
    config = _app_config(
        incus_socket=shell.fake.socket,
        root_dir=shell.config.root_dir,
        image="hagent-default",
    )
    assert await asyncio.to_thread(check, config) is None


def test_the_bin_dir_is_one_set_with_no_program(tmp_path: Path) -> None:
    """TASK-256: with no program, the README names the channel. Each write swaps
    the whole set with one rename of ``.data``."""
    folder = tmp_path / "bin"
    write_bin_dir(folder)
    readme = folder / "README.md"
    assert readme.is_symlink()
    assert os.readlink(readme) == ".data/README.md"  # noqa: PTH115
    assert "/hagent/bin" in readme.read_text()
    assert not (folder / "hagent").exists()
    assert not (folder / "skills").exists()
    first = os.readlink(folder / ".data")  # noqa: PTH115
    inode = folder.stat().st_ino
    write_bin_dir(folder)
    assert os.readlink(folder / ".data") != first  # noqa: PTH115
    # The mount keeps the inode of the folder.
    assert folder.stat().st_ino == inode


def test_the_app_writes_hagent_cli(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """TASK-257 AC 6: the program goes into the set of /hagent/bin. An app
    with no build of it writes the README and one log line."""
    folder, build = tmp_path / "bin", tmp_path / "hagent-cli"
    write_tools(folder, build)
    assert sorted(p.name for p in folder.iterdir() if p.name[0] != ".") == ["README.md"]
    assert "127.0.0.1:3180" in (folder / "README.md").read_text()
    (record,) = caplog.records
    assert "no hagent-cli" in record.getMessage()
    for content in (b"\x7fELF one", b"\x7fELF two"):
        build.write_bytes(content)
        old = (folder / "hagent-cli").open("rb") if content.endswith(b"two") else None
        write_tools(folder, build)
        program = folder / "hagent-cli"
        assert os.readlink(program) == ".data/hagent-cli"  # noqa: PTH115
        assert program.read_bytes() == content
        assert stat.S_IMODE(program.stat().st_mode) == 0o755
        if old is not None:
            # A program that runs keeps its file: the swap writes a new one.
            with old:
                assert old.read() == b"\x7fELF one"
    assert "/hagent/bin/hagent-cli help" in (folder / "README.md").read_text()
    assert len(caplog.records) == 1


# -------------------------------------------------------------------- layout


def _old_devices(paths: MachinePaths) -> dict[str, dict[str, str]]:
    return {
        "hagent-opt": {
            "type": "disk",
            "source": str(Path(paths.bin_dir).parent / "opt"),
            "path": "/opt/hagent",
            "readonly": "true",
            "shift": "true",
        },
        "hagent-meta": {
            "type": "disk",
            "source": paths.meta_dir,
            "path": "/hagent",
            "readonly": "true",
            "shift": "true",
        },
    }


def _old_raw_lxc(paths: MachinePaths) -> str:
    return (
        "lxc.mount.entry = tmpfs run tmpfs rw,nosuid,nodev,mode=755,create=dir 0 0\n"
        f"lxc.mount.entry = {paths.channel_dir} run/hagent none "
        "bind,ro,create=dir 0 0\n"
    )


def _assert_new_layout(shell: Shell, name: str) -> None:
    data = shell.fake.instances[name]
    folders = folder_devices(paths_for(shell.config, name))
    assert "raw.lxc" not in data["config"]
    assert set(data["devices"]) == {
        ROOT_DEVICE,
        IPC_DEVICE,
        BIN_DEVICE,
        RUN_DEVICE,
        CHANNEL_DEVICE,
        EGRESS_DEVICE,
    }
    assert {k: data["devices"][k] for k in folders} == folders


def test_the_allowlist_refuses_the_old_layout(shell: Shell) -> None:
    """Refuse both old mounts and the bind at /run/hagent."""
    paths = paths_for(shell.config, "hagent-a1")
    old = {
        **_old_devices(paths),
        BIN_DEVICE: {**_device_of(paths, BIN_DEVICE), "path": "/opt/hagent"},
        RUN_DEVICE: {**_device_of(paths, RUN_DEVICE), "path": "/hagent"},
    }
    for name, device in old.items():
        with pytest.raises(ForbiddenConfigError):
            check_patch({"devices": {name: device}}, paths, shell.config)
        with pytest.raises(ForbiddenConfigError):
            check_devices({name: device}, paths)
    for name in (IPC_DEVICE, BIN_DEVICE, RUN_DEVICE):
        check_patch({"devices": {name: _device_of(paths, name)}}, paths, shell.config)
        for change in ({"readonly": "false"}, {"shift": "true"}, {"source": "/"}):
            device = {**_device_of(paths, name), **change}
            with pytest.raises(ForbiddenConfigError):
                check_patch({"devices": {name: device}}, paths, shell.config)
    run_hagent = (
        f"lxc.mount.entry = {paths.channel_dir} run/hagent none "
        "bind,ro,create=dir 0 0\n"
    )
    for text in (_old_raw_lxc(paths), run_hagent, paths.former_raw_lxc()):
        with pytest.raises(ForbiddenConfigError):
            check_patch({"config": {"raw.lxc": text}}, paths, shell.config)


def _device_of(paths: MachinePaths, name: str) -> dict[str, str]:
    source, path = {
        IPC_DEVICE: (paths.channel_dir, "/hagent/ipc"),
        BIN_DEVICE: (paths.bin_dir, "/hagent/bin"),
        RUN_DEVICE: (paths.meta_dir, "/hagent/run"),
    }[name]
    return {"type": "disk", "source": source, "path": path, "readonly": "true"}


@pytest.mark.parametrize("name", ["hagent-opt", "hagent-meta"])
async def test_a_removal_refuses_each_old_device(shell: Shell, name: str) -> None:
    """The app must neither remove the device nor send it back in a PUT."""
    machine = await shell.machines.provision("a1")
    devices = shell.fake.instances[machine.name]["devices"]
    devices[name] = _old_devices(machine.paths)[name]
    shell.fake.requests.clear()
    with pytest.raises(ForbiddenConfigError, match=name):
        await shell.incus.remove_device(machine.name, name, machine.paths)
    assert shell.fake.requests == []
    with pytest.raises(ForbiddenConfigError, match=name):
        await shell.incus.remove_device(machine.name, BIN_DEVICE, machine.paths)
    assert shell.fake.writes() == []


@pytest.mark.parametrize("legacy", [True, False])
async def test_a_removal_refuses_an_edited_raw_lxc(shell: Shell, legacy: bool) -> None:
    machine = await shell.machines.provision("a1")
    config = shell.fake.instances[machine.name]["config"]
    config["raw.lxc"] = (
        _old_raw_lxc(machine.paths)
        if legacy
        else machine.paths.former_raw_lxc().rstrip()
    )
    shell.fake.requests.clear()
    with pytest.raises(ForbiddenConfigError, match=r"raw\.lxc"):
        await shell.incus.remove_device(machine.name, RUN_DEVICE, machine.paths)
    assert shell.fake.writes() == []


@pytest.mark.parametrize("name", ["hagent-opt", "hagent-meta", "raw.lxc"])
async def test_a_restore_refuses_each_old_mount(shell: Shell, name: str) -> None:
    """Do not add mounts to a snapshot that uses the retired layout."""
    machine = await shell.machines.provision("a1")
    instance = shell.fake.instances[machine.name]
    if name == "raw.lxc":
        instance["config"][name] = _old_raw_lxc(machine.paths)
    else:
        instance["devices"][name] = _old_devices(machine.paths)[name]
    shell.fake.requests.clear()
    with pytest.raises(ForbiddenConfigError, match=name):
        await shell.machines.reset_after_restore("a1")
    assert shell.fake.writes() == []


async def test_a_restore_repairs_mounts_and_removes_retired_ports(shell: Shell) -> None:
    """A version can lack the disk devices after a failed start."""
    machine = await shell.machines.provision("a1")
    devices = shell.fake.instances[machine.name]["devices"]
    for name in (IPC_DEVICE, BIN_DEVICE, RUN_DEVICE, EGRESS_DEVICE):
        devices.pop(name)
    devices["hagent-port-agui"] = {
        "type": "proxy",
        "bind": "host",
        "listen": f"unix:{machine.paths.channel_dir}/port-agui.sock",
        "connect": "tcp:127.0.0.1:8100",
    }
    await shell.machines.reset_after_restore("a1")
    _assert_new_layout(shell, machine.name)


async def test_a_new_layout_start_adds_no_removed_device(shell: Shell) -> None:
    """Review of TASK-256: a start of a machine of the new layout does not
    add /hagent/bin and /hagent/run again. ``mount_metadata`` does it."""
    machine = await shell.machines.provision("a1")
    shell.fake.instances[machine.name]["devices"].pop(BIN_DEVICE)
    shell.fake.requests.clear()
    await shell.machines.start("a1")
    assert [w[1] for w in shell.fake.writes()] == [
        f"/1.0/instances/{machine.name}/state"
    ]
    assert BIN_DEVICE not in shell.fake.instances[machine.name]["devices"]


async def test_the_start_fallback_keeps_hagent_run_when_it_can(
    shell: Shell, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of TASK-256: /hagent/run holds the env file. When only
    /hagent/bin stops the start, the machine starts with /hagent/run."""
    monkeypatch.setattr("hagent_app.machine.lifecycle.BUSY_WAIT_SECONDS", 0.0)
    machine = await shell.machines.provision("a1")
    shell.fake.blocked_devices.add(BIN_DEVICE)
    result = await shell.machines.start("a1")
    assert result.started
    devices = shell.fake.instances[machine.name]["devices"]
    assert BIN_DEVICE not in devices
    assert RUN_DEVICE in devices


@pytest.mark.parametrize("blocked", [IPC_DEVICE, BIN_DEVICE, RUN_DEVICE])
async def test_one_blocked_folder_does_not_take_the_others_away(
    shell: Shell, monkeypatch: pytest.MonkeyPatch, blocked: str
) -> None:
    """TASK-259: after a start without the folders, each one that Incus can
    mount comes back at once."""
    monkeypatch.setattr("hagent_app.machine.lifecycle.BUSY_WAIT_SECONDS", 0.0)
    machine = await shell.machines.provision("a1")
    shell.fake.blocked_devices.add(blocked)
    assert (await shell.machines.start("a1")).started
    devices = shell.fake.instances[machine.name]["devices"]
    assert folder_devices(machine.paths).keys() - devices.keys() == {blocked}
    # The app tries each folder: one that is still blocked stops no other one.
    del devices[BIN_DEVICE if blocked != BIN_DEVICE else RUN_DEVICE]
    with pytest.raises(IncusError, match=blocked):
        await shell.machines.mount_metadata("a1")
    assert folder_devices(machine.paths).keys() - devices.keys() == {blocked}


# ------------------------------------------------- the mounts before TASK-259


def _give_former_mounts(shell: Shell, paths: MachinePaths) -> dict[str, Any]:
    instance = shell.fake.instances[paths.machine]
    instance["config"]["raw.lxc"] = paths.former_raw_lxc()
    instance["devices"].pop(IPC_DEVICE, None)
    instance["devices"] |= {
        name: {**folder_devices(paths)[name], "source": source, "shift": "true"}
        for name, source in (
            (BIN_DEVICE, paths.former_bin_dir),
            (RUN_DEVICE, paths.former_meta_dir),
        )
    }
    return instance


async def test_a_former_machine_gets_the_mounts_at_its_next_start(
    shell: Shell,
) -> None:
    """One request replaces the mount with the device, at the next start of the
    machine."""
    machine = await shell.machines.provision("a1")
    await shell.machines.start("a1")
    instance = _give_former_mounts(shell, machine.paths)
    await shell.machines.start("a1")
    await shell.machines.mount_metadata("a1")
    assert instance["config"]["raw.lxc"] == machine.paths.former_raw_lxc()
    assert IPC_DEVICE not in instance["devices"]
    # The two other folders change at once.
    assert "shift" not in str(instance["devices"])
    # The machine does not have all present mounts yet, so it needs a restart.
    assert shell.machines.restart_needed == {"a1"}
    await shell.machines.get("a1")
    assert shell.machines.restart_needed == {"a1"}
    await shell.machines.stop("a1")
    _give_former_mounts(shell, machine.paths)
    shell.fake.requests.clear()
    await shell.machines.start("a1")
    _assert_new_layout(shell, machine.name)
    assert shell.machines.restart_needed == set()
    await shell.machines.get("a1")
    assert shell.machines.restart_needed == set()
    assert [w[0] for w in shell.fake.writes()] == ["PATCH", "PUT"]


async def test_the_app_replaces_a_former_folder_until_it_works(shell: Shell) -> None:
    """TASK-259: an error of Incus does not leave the device of an
    earlier app in place. A folder that is only missing gets one try."""
    machine = await shell.machines.provision("a1")
    await shell.machines.start("a1")
    instance = _give_former_mounts(shell, machine.paths)
    shell.fake.blocked_devices.add(BIN_DEVICE)
    for _ in range(2):
        with pytest.raises(IncusError, match=BIN_DEVICE):
            await shell.machines.mount_metadata("a1")
        assert instance["devices"][BIN_DEVICE]["shift"] == "true"
    assert "shift" not in instance["devices"][RUN_DEVICE]
    shell.fake.blocked_devices.clear()
    await shell.machines.start("a1")
    assert await shell.machines.mount_metadata("a1")
    assert "shift" not in str(instance["devices"])
    assert not await shell.machines.mount_metadata("a1")


async def test_a_start_ends_when_incus_keeps_the_former_mounts(shell: Shell) -> None:
    """TASK-259: no machine starts with the mounts of an earlier
    app."""
    machine = await shell.machines.provision("a1")
    instance = _give_former_mounts(shell, machine.paths)
    shell.fake.refused_config.add("raw.lxc")
    with pytest.raises(IncusError):
        await shell.machines.start("a1")
    assert instance["status"] == "Stopped"
    shell.fake.refused_config.clear()
    await shell.machines.start("a1")
    _assert_new_layout(shell, machine.name)


async def test_the_app_never_uses_the_folders_of_an_earlier_app(shell: Shell) -> None:
    """TASK-259: the app has its own new folders. It writes nothing into the folders
    of an earlier app and follows no link there."""
    machine = await shell.machines.provision("a1")
    paths = machine.paths
    outside = Path(shell.config.root_dir) / "outside"
    outside.mkdir()
    former = [Path(paths.former_bin_dir), Path(paths.former_meta_dir)]
    for folder in former:
        folder.mkdir(parents=True)
        (folder / "env").write_bytes(b"\xff\xfe")
        (folder / ".data").symlink_to(outside)
    before = [sorted(p.name for p in f.iterdir()) for f in former]
    _give_former_mounts(shell, paths)
    write_tools(shell.config.bin_dir)
    await shell.machines.start("a1")
    write_set(shell.machines.prepare_metadata("a1"), {"brief.md": "new"})
    assert [sorted(p.name for p in f.iterdir()) for f in former] == before
    assert (former[1] / "env").read_bytes() == b"\xff\xfe"
    assert list(outside.iterdir()) == []
    assert (Path(paths.meta_dir) / "env").read_text() == env_text()
    # A delete of the agent takes its two folders away, and follows no link.
    (outside / "keep").write_text("mine")
    await shell.machines.remove("a1")
    assert not former[1].exists()
    assert not shell.config.meta_dir(machine.name).exists()
    assert (outside / "keep").exists()


@pytest.mark.parametrize("damage", ["bytes", "mode", "link", "fifo", "long"])
def test_the_app_repairs_a_damaged_env_file(tmp_path: Path, damage: str) -> None:
    """TASK-259: a file with a wrong content, type or mode does not
    stop a start and does not stay."""
    path, other = tmp_path / "env", tmp_path / "other"
    other.write_text(env_text())
    other.chmod(0o644)
    if damage == "bytes":
        path.write_bytes(b"\xff\xfe")
    elif damage == "mode":
        path.write_text(env_text())
        path.chmod(0o600)
    elif damage == "link":
        path.symlink_to(other)
    elif damage == "fifo":
        os.mkfifo(path)
    else:
        path.write_text(env_text() + "X=1\n")
    write_env(tmp_path)
    assert not path.is_symlink()
    assert path.read_text() == env_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    inode = path.stat().st_ino
    write_env(tmp_path)
    assert path.stat().st_ino == inode


async def test_a_start_makes_the_host_folders_again(shell: Shell) -> None:
    """Incus does not start a machine when the source of a device is missing."""
    machine = await shell.machines.provision("a1")
    folders = [Path(machine.paths.channel_dir), Path(machine.paths.meta_dir)]

    def remove() -> None:
        for folder in folders:
            shutil.rmtree(folder)

    for step in (shell.machines.start, shell.machines.reset_after_restore):
        remove()
        await step("a1")
        assert [f.is_dir() for f in folders] == [True, True]


async def test_a_former_machine_that_runs_can_lose_a_port(shell: Shell) -> None:
    """The removal of a device sends the other mounts back unchanged."""
    machine = await shell.machines.provision("a1")
    await shell.machines.start("a1")
    instance = _give_former_mounts(shell, machine.paths)
    before = json.dumps(instance["devices"], sort_keys=True)
    await shell.machines.forward_port("a1", "ui-page", 8000)
    assert await shell.machines.unforward_port("a1", "ui-page")
    now = shell.fake.instances[machine.name]
    assert json.dumps(now["devices"], sort_keys=True) == before
    assert now["config"]["raw.lxc"] == machine.paths.former_raw_lxc()


def test_the_channel_directory_holds_only_the_sockets_of_the_app(
    shell: Shell, caplog: pytest.LogCaptureFixture
) -> None:
    """TASK-259: the app sets the owner and the mode of the directory. It removes
    each other entry and follows no link."""
    paths = paths_for(shell.config, "hagent-a1")
    machine = Machine(paths.machine, "a1", shell.config.idmap_base_first, paths)
    shell.machines.prepare_channel(machine)
    folder = Path(machine.paths.channel_dir)
    folder.chmod(0o700)
    outside = Path(shell.config.root_dir) / "outside"
    outside.mkdir()
    (outside / "keep").write_text("mine")
    (folder / "file").write_text("x")
    (folder / "deep" / "er").mkdir(parents=True)
    (folder / "deep" / "er" / "link").symlink_to(outside)
    (folder / "link").symlink_to(outside)
    # A name of the app is no socket either when it is a link.
    (folder / "egress.sock").symlink_to(outside / "keep")
    (folder / "port-ui-page.sock").symlink_to(outside / "keep")
    kept = ("hagent.sock", "port-ui-other.sock")
    with contextlib.ExitStack() as stack:
        for name in (*kept, "stranger.sock"):
            sock = stack.enter_context(socket.socket(socket.AF_UNIX))
            sock.bind(str(folder / name))
        shell.machines.prepare_channel(machine)
    assert sorted(p.name for p in folder.iterdir()) == sorted(kept)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o710
    assert (outside / "keep").read_text() == "mine"
    assert "removed 6 unknown files" in caplog.text
    caplog.clear()
    shell.machines.prepare_channel(machine)
    assert "unknown" not in caplog.text


async def test_a_start_without_the_devices_below_hagent_adds_them_later(
    shell: Shell,
) -> None:
    """After a start without /hagent/bin and /hagent/run (root in the
    machine put a file there), ``mount_metadata`` adds both again."""
    machine = await shell.machines.provision("a1")
    await shell.machines.start("a1")
    devices = shell.fake.instances[machine.name]["devices"]
    devices.pop(BIN_DEVICE)
    devices.pop(RUN_DEVICE)
    assert await shell.machines.mount_metadata("a1")
    _assert_new_layout(shell, machine.name)
    # One check for each app run.
    assert not await shell.machines.mount_metadata("a1")


# --------------------------------------------------------------------- check


def _app_config(**machine: Any) -> Config:
    return Config(
        ha_url="ws://ha.invalid/api/websocket",
        ha_token="unused",  # noqa: S106
        data_dir=Path("/nonexistent"),
        options={"machine": machine},
    )


async def test_the_check_passes_on_a_good_install(shell: Shell) -> None:
    config = _app_config(incus_socket=shell.fake.socket, root_dir=shell.config.root_dir)
    assert await asyncio.to_thread(check, config) is None


async def test_the_check_reports_each_reason(shell: Shell) -> None:
    fake = shell.fake
    base = {"incus_socket": fake.socket, "root_dir": shell.config.root_dir}

    async def reason(**changes: Any) -> str:
        found = await asyncio.to_thread(check, _app_config(**{**base, **changes}))
        assert found is not None
        return found.split(":", 1)[0]

    assert await reason(incus_socket="/nonexistent/incus.sock") == "incus_unreachable"
    assert await reason(memory_mib=0) == "incus_access"
    assert await reason(project="other") == "incus_access"
    assert await reason(pool="other") == "pool_missing"
    assert await reason(root_dir="/nonexistent/machines") == "client_missing"
    fake.pools["machines"]["driver"] = "zfs"
    assert await reason() == "pool_driver"
    fake.pools["machines"]["driver"] = "btrfs"
    fake.auth = "untrusted"
    assert await reason() == "incus_access"
    fake.auth = "trusted"
    fake.extensions.remove("proxy_unix")
    assert await reason() == "incus_unreachable"
    fake.extensions.append("proxy_unix")
    fake.list_error = True
    assert await reason() == "incus_access"


async def test_the_check_refuses_a_foreign_range_in_the_hagent_range(
    shell: Shell,
) -> None:
    fake = shell.fake
    base = {"incus_socket": fake.socket, "root_dir": shell.config.root_dir}
    first = shell.config.idmap_base_first
    # A machine of hagent in the range is fine.
    await shell.machines.provision("a1")
    assert await asyncio.to_thread(check, _app_config(**base)) is None
    # An isolated instance outside hagent that reaches into it is not.
    fake.instances["web"] = _isolated(first + 3 * IDMAP_SIZE + 7)
    found = await asyncio.to_thread(check, _app_config(**base))
    assert found is not None
    assert found.startswith("incus_access")
    assert "default/web" in found


async def test_the_check_reads_the_host_subuid_file(
    shell: Shell, tmp_path: Path
) -> None:
    base = {"incus_socket": shell.fake.socket, "root_dir": shell.config.root_dir}
    subuid = tmp_path / "subuid"
    subuid.write_text("operator:100000:65536\nroot:1000000:1000000000\n")
    config = _app_config(**base, subuid_file=str(subuid))
    assert await asyncio.to_thread(check, config) is None
    subuid.write_text("root:1000000:65536\n")
    found = await asyncio.to_thread(check, config)
    assert (found or "").startswith("incus_access")
    assert "not inside" in (found or "")
    missing = _app_config(**base, subuid_file=str(tmp_path / "none"))
    assert "Cannot read" in (await asyncio.to_thread(check, missing) or "")


async def test_a_pool_file_on_the_root_disk_is_a_warning_only(
    shell: Shell, caplog: pytest.LogCaptureFixture
) -> None:
    shell.fake.pools["machines"]["config"]["source"] = "/var/lib/incus/disks/m.img"
    config = _app_config(incus_socket=shell.fake.socket, root_dir=shell.config.root_dir)
    assert await asyncio.to_thread(check, config) is None
    assert "pool_on_root_disk" in caplog.text


def test_the_paths_of_two_machines_differ() -> None:
    config = MachineConfig()
    one = paths_for(config, "hagent-a1")
    two = paths_for(config, "hagent-a2")
    assert one.channel_socket != two.channel_socket
    assert ipc_device(one) != ipc_device(two)


async def test_the_networks_of_the_host(shell: Shell) -> None:
    """TASK-210.39: the app can run in a container, so Incus tells the networks
    of the host. An interface that went away is no error."""
    shell.fake.networks |= {
        "eth0": [("192.168.7.9", "24"), ("2600:1:2:3::9", "64")],
        "eth0.5": [],
        "gone": None,
    }
    found = await shell.incus.host_networks()
    assert [str(n) for n in found] == [
        "127.0.0.0/8",
        "192.168.7.0/24",
        "2600:1:2:3::/64",
        "::1/128",
    ]
