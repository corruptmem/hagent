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
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from hagent_app.config import SUPERVISOR_WS_URL, Config
from hagent_app.machine import states
from hagent_app.machine.allowlist import (
    CHANNEL_DEVICE,
    EGRESS_DEVICE,
    RAW_SECCOMP,
    ROOT_DEVICE,
    SUBVOLUME_IOCTLS,
    ForbiddenConfigError,
    check_create,
    paths_for,
)
from hagent_app.machine.check import check
from hagent_app.machine.client_dir import ENV, env_text, write_client_dir
from hagent_app.machine.config import IDMAP_SIZE, MachineConfig
from hagent_app.machine.incus import IncusClient, IncusError
from hagent_app.machine.lifecycle import (
    FILTER_RESTART,
    MachineError,
    Machines,
    machine_name,
)
from helpers.fake_incus import FakeIncus, fake_incus, short_dir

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
        "source": {"type": "image", "alias": paths.image},
        "profiles": [],
        "config": machines._instance_config(
            agent_id, shell.config.idmap_base_first, paths
        ),
        "devices": machines._devices(paths, reserve=False),
    }


def test_the_body_of_the_outer_shell_passes(shell: Shell) -> None:
    body = _create_body(shell)
    check_create(body, shell.machines.paths("a1"), shell.config)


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
            lambda b: b["devices"]["hagent-opt"].update({"source": "/"}),
            "hagent-opt",
        ),
        (
            lambda b: b["devices"]["hagent-opt"].update({"readonly": "false"}),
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
        await shell.incus.create(body, shell.machines.paths("a1"))
    assert shell.fake.requests == []


async def test_a_refused_patch_sends_no_request(shell: Shell) -> None:
    paths = shell.machines.paths("a1")
    for body in (
        {"config": {"security.privileged": "true"}},
        {"config": {"raw.seccomp": "2\ndenylist\n"}},
        {"config": {"raw.seccomp": ""}},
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
    with pytest.raises(IncusError, match="did not finish") as err:
        await shell.machines.start("a1")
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
        "hagent-opt",
        "hagent-meta",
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
    assert f"{channel_dir} run/hagent none bind,ro" in config["raw.lxc"]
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
    # S4): each user may pass channels/, only the owner enters the
    # directory of the machine.
    assert shell.config.channels_dir.stat().st_mode & 0o777 == 0o711
    assert os.stat(machine.paths.channel_dir).st_mode & 0o777 == 0o700  # noqa: PTH116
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


def test_the_client_dir_holds_the_program_and_no_secret(tmp_path: Path) -> None:
    write_client_dir(tmp_path / "opt")
    names = sorted(p.name for p in (tmp_path / "opt").iterdir())
    assert names == ["env", "hagent"]
    assert os.access(tmp_path / "opt" / "hagent", os.X_OK)
    text = (tmp_path / "opt" / "env").read_text()
    assert text == env_text()
    # Each key or token value is the dummy value of section 3.3.
    for name, value in ENV:
        if name.endswith(("_KEY", "_TOKEN")):
            assert value == "hagent"
    # An update replaces the files.
    write_client_dir(tmp_path / "opt")
    assert sorted(p.name for p in (tmp_path / "opt").iterdir()) == names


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

    supervisor = Config(ha_url=SUPERVISOR_WS_URL, ha_token="x", data_dir=Path("/x"))  # noqa: S106
    assert (await asyncio.to_thread(check, supervisor) or "").startswith("app_install")
    assert await reason(incus_socket="/nonexistent/incus.sock") == "incus_unreachable"
    assert await reason(memory_mib=0) == "incus_access"
    assert await reason(project="other") == "incus_access"
    assert await reason(pool="other") == "pool_missing"
    assert await reason(image="other") == "image_missing"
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
    assert one.raw_lxc() != two.raw_lxc()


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
