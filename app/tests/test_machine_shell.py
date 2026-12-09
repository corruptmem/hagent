"""TASK-210.3: the outer shell of the machine harness against a fake Incus
API: the allowlist, the machine lifecycle and the availability check.

No test needs Incus. ``test_machine_incus.py`` runs the same steps on a
real Incus server when ``HAGENT_INCUS_TEST=1``.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from hagent_app.config import SUPERVISOR_WS_URL, Config
from hagent_app.machine.allowlist import (
    CHANNEL_DEVICE,
    ROOT_DEVICE,
    ForbiddenConfigError,
    check_create,
    paths_for,
)
from hagent_app.machine.check import check
from hagent_app.machine.client_dir import ENV, env_text, write_client_dir
from hagent_app.machine.config import IDMAP_SIZE, MachineConfig
from hagent_app.machine.incus import IncusClient, IncusError
from hagent_app.machine.lifecycle import MachineError, Machines, machine_name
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
        (lambda b: b["config"].update({"raw.seccomp": "x"}), "allowlist"),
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
        (lambda b: b["devices"][ROOT_DEVICE].update({"pool": "other"}), "root"),
        (lambda b: b["devices"].pop(CHANNEL_DEVICE), "exactly"),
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
        {"devices": {"host": {"type": "disk", "source": "/", "path": "/host"}}},
        {"devices": {ROOT_DEVICE: {"type": "disk", "path": "/", "pool": "x"}}},
        {"description": "x"},
    ):
        with pytest.raises(ForbiddenConfigError):
            await shell.incus.patch(paths.machine, body, paths)
    with pytest.raises(ValueError, match="not the machine"):
        await shell.incus.patch("other", {}, paths)
    assert shell.fake.requests == []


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
    assert set(data["devices"]) == {"root", "hagent-opt", "hagent-channel"}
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
    assert data["devices"]["hagent-channel"]["connect"] == (
        f"unix:{channel_dir}/hagent.sock"
    )
    assert data["status"] == "Stopped"
    # A second provision changes nothing.
    again = await shell.machines.provision("a1")
    assert again == machine
    assert len([w for w in shell.fake.writes() if w[0] == "POST"]) == 1


async def test_each_machine_gets_its_own_pinned_idmap_range(shell: Shell) -> None:
    # An instance outside hagent holds the first range.
    first = shell.config.idmap_base_first
    shell.fake.instances["other"] = {
        "config": {"volatile.idmap.base": str(first + 5)},
        "devices": {},
        "profiles": [],
        "status": "Running",
    }
    one = await shell.machines.provision("a1")
    two = await shell.machines.provision("a2")
    assert one.idmap_base == first + IDMAP_SIZE
    assert two.idmap_base == first + 2 * IDMAP_SIZE
    assert await shell.machines.managed() == {one.name: "a1", two.name: "a2"}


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


async def test_a_full_disk_gets_the_reserve_once(shell: Shell) -> None:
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
