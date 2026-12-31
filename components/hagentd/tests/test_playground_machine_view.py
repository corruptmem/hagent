"""TASK-294: what a person sees of a machine of the playground: its files, processes,
numbers and limits. The test uses the real readers of the app, the real stand-in for
Incus, and the real ``wire.py``, ``files.py`` and ``use.py`` of a container. The
"machine" is this computer: the file server gives what the user of the test can read.
"""

# ruff: noqa: ASYNC110, ASYNC240 - a test can wait, and it makes small files

from __future__ import annotations

import asyncio
import gc
import json
import os
import socket
import struct
import tempfile
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from hagent_app.machine.browse import BrowseError, MachineFiles, path_token
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.incus import IncusError
from hagent_app.machine.journal import LogLimits, MachineLogs
from hagent_app.machine.limits import Limits
from hagent_app.machine.monitor import MachineMonitor, MonitorLimits
from hagent_app.machine.pool import (
    QGROUP_STATUS,
    has_other_limit,
    pool_problems,
    status_problem,
)
from hagent_app.machine.states import oom_counts
from helpers.wait import WAIT_SECONDS
from playground_programs import FOLDER, load
from test_playground import (
    GIB,
    MIB,
    FakeMachine,
    FakeUse,
    Setup,
    _playground,
    incus,
    wire,
)

files = load("files")
use = load("use")
start = load("app")


@pytest.fixture
async def play() -> AsyncIterator[Setup]:
    with tempfile.TemporaryDirectory(prefix="hp-") as folder:
        async with _playground(Path(folder)) as setup:
            yield setup


async def _run(play: Setup, agent: str = "one") -> FakeMachine:
    """Start a machine for the agent and give its container."""
    machine = await play.machines.provision(agent)
    await play.machines.start(agent)
    number = int(play.server.instances[machine.name]["slot"])
    return play.containers[number - 1]


async def _off(_agent: str) -> bool:
    return False


def _browse(play: Setup) -> MachineFiles:
    return MachineFiles(play.client, play.machines, _off)


# -------------------------------------------------------------- the files


async def test_the_files_of_a_machine(play: Setup, tmp_path: Path) -> None:
    await _run(play)
    view = _browse(play)
    (tmp_path / "folder").mkdir()
    (tmp_path / "note.txt").write_text("one\ntwo\n")
    (tmp_path / "data").write_bytes(b"\x7fELF\0\0")
    (tmp_path / "to-folder").symlink_to("folder")
    (tmp_path / "broken").symlink_to("missing")
    strange = os.fsencode(tmp_path) + b"/\xff%\n"
    Path(os.fsdecode(strange)).write_text("strange")
    os.mkfifo(tmp_path / "pipe")
    # A time that SFTP does not know.
    os.utime(tmp_path / "note.txt", (-5, 2**33))

    found = await view.view("one", str(tmp_path))
    rows = {e["name"]: (e["type"], e.get("target_type")) for e in found["entries"]}
    assert rows == {
        "folder": ("directory", None),
        "to-folder": ("link", "directory"),
        "note.txt": ("file", None),
        "data": ("file", None),
        "broken": ("link", None),
        "\ufffd%\n": ("file", None),
        "pipe": ("special", None),
    }
    shown = await view.view("one", str(tmp_path / "note.txt"))
    assert (shown["kind"], shown["text"]) == ("text", "one\ntwo")
    assert (await view.view("one", str(tmp_path / "data")))["label"] == "Program (ELF)"
    assert (await view.view("one", path_token(strange)))["text"] == "strange"
    # The app does not open the pipe, so nothing waits.
    assert (await view.view("one", str(tmp_path / "pipe")))["kind"] == "special"

    big = os.urandom(300_000)
    (tmp_path / "big").write_bytes(big)
    async with view.download("one", str(tmp_path / "big")) as file:
        assert b"".join([part async for part in file.chunks]) == big


async def test_the_refusals_are_those_of_a_real_machine(
    play: Setup, tmp_path: Path
) -> None:
    await _run(play)
    view = _browse(play)
    os.mkfifo(tmp_path / "pipe")
    (tmp_path / "kernel").symlink_to("/proc/self/environ")
    (tmp_path / "loop").symlink_to("loop")
    (tmp_path / "closed").write_text("closed")
    (tmp_path / "closed").chmod(0)
    with (tmp_path / "huge").open("wb") as huge:
        huge.truncate(257 * MIB)
    refused = {
        "missing": "not_found",
        "loop": "not_found",
        "kernel": "kernel_files",
        "../x": "bad_request",
        "pipe": "not_a_file",
        "huge": "too_large",
    }
    if os.getuid():
        refused["closed"] = "no_access"
    for name, code in refused.items():
        with pytest.raises(BrowseError) as caught:
            async with view.download("one", f"{tmp_path}/{name}"):
                pass
        assert caught.value.code == code, name
    await play.machines.stop("one")
    with pytest.raises(BrowseError) as caught:
        await view.view("one", "/")
    assert caught.value.code == "machine_not_running"


async def test_only_a_running_machine_gives_its_files(play: Setup) -> None:
    """The stand-in refuses it too, also when the app does not look before."""
    machine = await play.machines.provision("one")

    async def refusal() -> int:
        with pytest.raises(IncusError) as caught:
            async with play.client.files(machine.name, machine.paths):
                pass
        return caught.value.status

    assert await refusal() == 400
    del play.server.instances[machine.name]
    assert await refusal() == 404


async def test_the_end_of_a_view_ends_the_connection_in_the_machine(
    play: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    ended: list[bool] = []
    serve = wire.Files.serve

    async def seen(self: Any, *args: Any) -> None:
        await serve(self, *args)
        ended.append(not self._files and not self._folders)

    monkeypatch.setattr(wire.Files, "serve", seen)
    container = await _run(play)
    assert container.orders == ["start"]
    await _browse(play).view("one", "/")
    async with asyncio.timeout(WAIT_SECONDS):
        while not ended:
            await asyncio.sleep(0.01)
    assert ended == [True]


class Direct:
    """The calls of SFTP with no app between."""

    def __init__(self) -> None:
        self.server = files.Files()

    def __call__(self, kind: int, name: bytes = b"", rest: bytes = b"") -> Any:
        packet = bytes([kind]) + b"\0\0\0\1" + struct.pack(">I", len(name))
        answer = self.server.answer(packet + name + rest)
        assert answer[1:5] == b"\0\0\0\1"
        if answer[0] == files.STATUS:
            return struct.unpack_from(">I", answer, 5)[0]
        return answer[5:]

    def open(self, path: Path, flags: int = files.READ_ONLY) -> Any:
        found = self(files.OPEN, os.fsencode(path), struct.pack(">II", flags, 0))
        return found if isinstance(found, int) else found[4:]


def test_the_file_server_cannot_write(tmp_path: Path) -> None:
    call, file = Direct(), tmp_path / "file"
    file.write_text("same")
    # Write, append, create, truncate, and each of them with read.
    for flags in (0, 2, 3, 6, 10, 26, 0x1B, 0x3F):
        assert call.open(file, flags) == files.DENIED
        assert call.open(tmp_path / "new", flags) == files.DENIED
    # Write, setstat, remove, mkdir, rename, symlink and the extensions.
    for kind in (6, 9, 10, 13, 14, 15, 18, 20, 200):
        assert call(kind, os.fsencode(file), bytes(16)) == files.UNSUPPORTED
    assert [p.name for p in tmp_path.iterdir()] == ["file"]
    assert file.read_text() == "same"


def test_no_file_stops_the_file_server(tmp_path: Path) -> None:
    call = Direct()
    os.mkfifo(tmp_path / "pipe")
    # An open that waits for a writer of the pipe never ends.
    pipe = call.open(tmp_path / "pipe")
    # The app sees the type of the open file.
    assert struct.unpack_from(">I", call(files.FSTAT, pipe), 20)[0] == 0o010000 | (
        (tmp_path / "pipe").stat().st_mode & 0o777
    )
    assert call(files.READ, pipe, struct.pack(">QI", 0, 10)) == files.FAILURE
    line = socket.socket(socket.AF_UNIX)
    with tempfile.TemporaryDirectory(prefix="hp-") as short, line:
        line.bind(f"{short}/s")
        assert call.open(Path(short) / "s") == files.FAILURE


def test_a_bad_call_gets_a_refusal() -> None:
    call = Direct()
    place = struct.pack(">QI", 2**64 - 1, 10)
    file = call.open(Path(__file__))
    assert call(files.READ, file, place) == files.FAILURE
    assert call(files.LSTAT, b"/a\0b") == files.FAILURE
    for kind in (files.READ, files.READDIR, files.CLOSE, files.FSTAT):
        assert call(kind, b"77", place) == files.FAILURE
    server = files.Files()
    for packet in (b"\3", b"\3\0\0\0\1", b"\5\0\0\0\1\0\0"):
        assert server.answer(packet)[0] == files.STATUS


def _open_files() -> int:
    return len(list(Path("/proc/self/fd").iterdir()))


def test_many_files_and_a_long_folder(tmp_path: Path) -> None:
    """The app reads each file of ``/proc`` and closes none."""
    call = Direct()
    for number in range(300):
        (tmp_path / f"{number}").write_text(f"{number}")
    before = _open_files()
    for number in range(300):
        file = call.open(tmp_path / f"{number}")
        data = call(files.READ, file, struct.pack(">QI", 0, 10))
        assert data[4:] == str(number).encode()
    assert _open_files() <= before + files.MAX_FILES
    folder = call(files.OPENDIR, os.fsencode(tmp_path))[4:]
    counts = []
    while not isinstance(found := call(files.READDIR, folder), int):
        counts.append(struct.unpack_from(">I", found)[0])
    assert (counts, found) == ([128, 128, 44], files.EOF)
    call.server._close_all()
    assert _open_files() == before


# ------------------------------------------------- the numbers and the limits


def _cgroup(folder: Path, **change: str) -> Path:
    texts = {
        "memory.max": str(2 * GIB),
        "memory.current": str(300 * MIB),
        "memory.swap.max": "0",
        "memory.events": "low 0\noom 4\noom_kill 3\noom_group_kill 0",
        "cpu.max": "100000 100000",
        "cpu.stat": "usage_usec 7000\nuser_usec 5000",
    }
    for name, text in (texts | change).items():
        (folder / name).write_text(f"{text}\n")
    return folder


def test_the_numbers_of_the_kernel(tmp_path: Path) -> None:
    found = use.Use(_cgroup(tmp_path), [tmp_path])
    assert found.limits() == {
        "memory": 2 * GIB,
        "cpu": [100_000, 100_000],
        "disk": 2 * GIB,
    }
    now = found.now()
    facts = os.statvfs(tmp_path)
    near = (facts.f_blocks - facts.f_bfree) * facts.f_frsize
    assert abs(now.pop("disk") - near) < GIB
    assert now == {"cpu": 7_000_000, "memory": 300 * MIB, "oom_kills": 3}
    # A start of the machine in the same container.
    found.begin()
    assert found.now()["oom_kills"] == 0
    _cgroup(tmp_path, **{"memory.events": "oom_kill 5"})
    assert found.now()["oom_kills"] == 2


def test_a_value_that_the_kernel_does_not_give_is_absent(tmp_path: Path) -> None:
    empty = use.Use(tmp_path / "missing", [tmp_path / "missing"])
    assert set(empty.limits().values()) == {None}
    assert set(empty.now().values()) == {None}
    no_limit = {"memory.max": "max", "cpu.max": "max 100000"}
    found = use.Use(_cgroup(tmp_path, **no_limit), [tmp_path])
    assert set(found.limits().values()) == {None}
    # Swap is more room for the files, so the memory is not their limit.
    found = use.Use(_cgroup(tmp_path, **{"memory.swap.max": str(GIB)}), [tmp_path])
    assert (found.limits()["memory"], found.limits()["disk"]) == (2 * GIB, None)


async def test_the_state_of_a_machine(play: Setup) -> None:
    container = await _run(play)
    now = [1000.0]
    limits = MonitorLimits(processes=5)
    monitor = MachineMonitor(
        play.client, play.machines, lambda _agent: None, limits, lambda: now[0]
    )
    first = await monitor.read("one")
    assert first["cpu"] == {"used": None, "limit": 1.0}
    container.use.used["cpu"] += 5_000_000_000
    now[0] += 10
    found = await monitor.read("one")
    assert found["cpu"] == {"used": 0.5, "limit": 1.0}
    assert found["memory"] == {"used": 300 * MIB, "limit": 2 * GIB}
    assert found["disk"] == {"used": 170 * MIB, "limit": 2 * GIB}
    # Another process of this computer can end during the read.
    assert found["processes"]["more"]
    assert all(p["command"] for p in found["processes"]["items"])
    assert found["processes"]["items"]
    await monitor.close()


async def _limits(play: Setup) -> list[Any]:
    """The limits that the panel shows, from a new reader."""
    monitor = MachineMonitor(
        play.client, play.machines, lambda _agent: None, MonitorLimits(processes=1)
    )
    found = await monitor.read("one")
    await monitor.close()
    return [found[name]["limit"] for name in ("cpu", "memory", "disk")]


async def test_a_limit_with_no_effect_does_not_show(play: Setup) -> None:
    """Only Docker can change the limits of a container, and nothing here has it."""
    container = await _run(play)
    play.machines.limits_of = lambda _agent: Limits(512, 50, 1, 2000)
    assert await play.machines.apply_limits("one")
    real = [1.0, 2 * GIB, 2 * GIB]
    assert await _limits(play) == real
    # The same with no sample of the use, and for a machine that is off.
    del container.use.used["disk"]
    assert await _limits(play) == real
    await play.machines.stop("one")
    assert await _limits(play) == real
    # The container has no limit for its files: the setting of the app is none either.
    await play.machines.start("one")
    container.use.used["disk"] = 170 * MIB
    play.server.slots["1"].limits = incus.Limits(
        {"memory": 2 * GIB, "cpu": [100_000, 100_000], "disk": None}
    )
    assert await _limits(play) == [1.0, 2 * GIB, None]


@pytest.mark.parametrize("value", [None, -1, 1.5, "7", True, [1], {"a": 1}, 2**60])
async def test_a_hostile_number_is_no_number(
    monkeypatch: pytest.MonkeyPatch, value: Any
) -> None:
    """The agent is root next to the runner, so it can answer for its machine."""
    names = ("cpu", "memory", "disk", "oom_kills")
    monkeypatch.setattr(FakeUse, "limits", lambda _self: dict.fromkeys(names, value))
    monkeypatch.setattr(FakeUse, "now", lambda _self: dict.fromkeys(names, value))
    with tempfile.TemporaryDirectory(prefix="hp-") as folder:
        async with _playground(Path(folder), 1) as play:
            machine = await play.machines.provision("one")
            await play.machines.start("one")
            state = await play.client.state(machine.name)
            assert state.pop("disk") == {"root": {"total": None}}
            assert set(state) == {"status", "status_code"}
            assert await play.client.metrics() == ""
            config = (await play.client.instance(machine.name))["config"]
            assert not {"limits.memory", "limits.cpu.allowance"} & config.keys()
            assert _pool_codes(play) == ["pool_unknown", "service"]


@pytest.mark.parametrize("value", [None, 7, "text", [1, 2], {"cpu": [1]}])
def test_hostile_limits_are_no_limits(value: Any) -> None:
    assert incus.Limits(value).config() == {}


async def test_a_container_that_does_not_answer_has_a_state(
    play: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _run(play)
    machine = await play.machines.provision("one")
    slot = play.server.slots[play.server.instances[machine.name]["slot"]]

    async def silent(_self: Any, _order: Any) -> Any:
        await asyncio.sleep(60)

    monkeypatch.setattr(wire.Commands, "_use", silent)
    monkeypatch.setattr(incus, "USE_SECONDS", 0.1)
    state = await play.client.state(machine.name)
    # The limit is no part of the answer that did not come.
    assert state.pop("disk") == {"root": {"total": 2 * GIB}}
    assert state == {"status": "Running", "status_code": 103}
    assert not slot._answers


async def test_the_numbers_are_those_of_the_own_container(play: Setup) -> None:
    one, two = await _run(play, "one"), await _run(play, "two")
    one.use.used["memory"], two.use.used["memory"] = 1, 2
    one.use.used["oom_kills"], two.use.used["oom_kills"] = 3, 4
    names = [(await play.machines.provision(agent)).name for agent in ("one", "two")]
    states = [await play.client.state(name) for name in names]
    assert [s["memory"]["usage"] for s in states] == [1, 2]
    counts = oom_counts(await play.client.metrics(), "default")
    assert counts == dict(zip(names, (3, 4), strict=True))


async def test_a_new_container_is_a_new_start(play: Setup) -> None:
    container = await _run(play)
    name = (await play.machines.provision("one")).name

    async def started() -> str:
        return str((await play.client.instance(name))["last_used_at"])

    before = await started()
    container.left.set()  # The container ends, and Docker starts it again.
    async with asyncio.timeout(WAIT_SECONDS):
        while await started() == before:
            await asyncio.sleep(0.02)
    assert container.orders == ["start", "start"]


def _saved(play: Setup) -> Any:
    return json.loads(play.server._file.read_text())


async def test_a_new_stand_in_knows_the_last_container(play: Setup) -> None:
    """The stand-in and a container can start again at the same time."""
    await _run(play)
    name = (await play.machines.provision("one")).name
    before = play.server.instances[name]["last_used_at"]
    root, state = play.root, play.server._file.parent

    async def again(start: str) -> str:
        """A new stand-in, and then a runner with this start."""
        server = incus.Server(root, state)
        # Before a container is there: the last limits, and no proof that they hold.
        assert server.slots["1"].limits.disk == 2 * GIB
        server.tell_limits()
        assert _pool_codes(play) == ["pool_unknown", "service"]
        listener = await server.slots["1"].listen()
        reader, writer = await asyncio.open_unix_connection(
            str(root / "slots/1/ctl/ctl.sock")
        )
        hello = {"hello": "1", "start": start, "limits": FakeUse().limits()}
        writer.write(json.dumps(hello).encode() + b"\n")
        order = json.loads(await asyncio.wait_for(reader.readline(), WAIT_SECONDS))
        assert order["op"] == "start"
        writer.write(json.dumps({"id": order["id"], "ok": True}).encode() + b"\n")
        async with asyncio.timeout(WAIT_SECONDS):
            while _pool_codes(play):
                await asyncio.sleep(0.01)
            while _saved(play)["slots"]["1"]["runner"] != start:
                await asyncio.sleep(0.01)
        writer.close()
        listener.close()
        return str(_saved(play)["instances"][name]["last_used_at"])

    same = str(play.server.slots["1"].facts()["runner"])
    assert await again(same) == before
    assert await again("another") != before


async def test_an_order_with_no_answer_leaves_nothing(
    play: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _run(play)
    name = (await play.machines.provision("one")).name
    slot = play.server.slots["1"]
    failed: list[Any] = []
    asyncio.get_running_loop().set_exception_handler(
        lambda _loop, context: failed.append(context)
    )

    async def silent(_self: Any, _order: Any) -> Any:
        await asyncio.sleep(60)

    # A view that works: its connection goes on, and nobody waits for the answer.
    stream = await play.server.open_files(name)
    assert not slot._answers
    stream.writer.close()
    monkeypatch.setattr(wire.Commands, "_files", silent)
    monkeypatch.setattr(incus, "CONNECT_SECONDS", 0.05)
    for _ in range(4):
        with pytest.raises(TimeoutError):
            await play.server.open_files(name)
    assert not slot._answers
    assert not slot._streams
    slot._writer.close()
    async with asyncio.timeout(WAIT_SECONDS):
        while slot.ready:
            await asyncio.sleep(0.01)
    gc.collect()
    await asyncio.sleep(0)
    assert not failed


# --------------------------------------------------------------- the log


async def test_the_log_always_says_what_it_does_not_have(play: Setup) -> None:
    container = await _run(play)
    journal = container.journal
    logs = MachineLogs(play.client, play.machines.provision, lambda: 7)
    journal.add("before")
    journal.explain("no systemd here")
    note = "playground: no systemd here"

    async def texts(source: str | None = None, after: str | None = None) -> list[str]:
        found = await logs.read("one", after=after, source=source)
        return [line["text"] for line in found["lines"]]

    # In its place while the read reaches it.
    journal.add("0")
    assert await texts() == ["before", note, "0"]
    for number in range(1, 700):
        journal.add(str(number))
    assert await texts("system") == [note]
    assert await texts("agent") == [str(n) for n in range(200, 700)]
    assert await texts() == [note, *(str(n) for n in range(201, 700))]
    # The next lines do not repeat it.
    place = (await logs.read("one"))["next"]
    journal.add("new")
    assert await texts(after=place) == ["new"]
    # The limit of the bytes cuts only older lines.
    for number in range(20):
        journal.add(f"{number} {'x' * 100_000}")
    found = await logs.read("one")
    assert found["more"]
    assert found["lines"][0]["text"] == note
    assert found["lines"][-1]["text"].startswith("19 ")
    assert len(found["lines"]) > 5
    # Also when the note is older than the time of the read, or gone from the lines.
    journal._about["__REALTIME_TIMESTAMP"] = "946684800000001"
    journal._lines.clear()
    assert await texts("system") == [note]
    assert LogLimits().out_bytes == wire.READ_BYTES


# ------------------------------------------------------- the limits hold


def _pool_codes(play: Setup) -> list[str]:
    """The faults on the page System health, as the app finds them."""
    path, now = play.root / QGROUP_STATUS, time.time()
    found = pool_problems(
        play.machines.pool.state(),
        status_problem(path, now),
        other_limit=has_other_limit(path, now),
    )
    return [p.code for p in found]


async def test_system_health_knows_that_the_limits_hold(play: Setup) -> None:
    assert play.machines.pool.state() is None
    assert _pool_codes(play) == []
    # One container with no limit: then the page says that they do not hold.
    slot = play.server.slots["1"]
    held, slot.limits = slot.limits, incus.Limits({"memory": GIB})
    play.server.tell_limits()
    assert _pool_codes(play) == ["pool_unknown", "service"]
    slot.limits = held
    play.server.tell_limits()
    assert _pool_codes(play) == []


async def test_a_machine_with_no_container_proves_nothing(
    play: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _run(play, "one")
    await _run(play, "two")
    assert _pool_codes(play) == []
    codes: list[list[str]] = []
    tell = play.server.tell_limits

    def seen() -> None:
        tell()
        codes.append(_pool_codes(play))

    slot = play.server.slots["2"]
    monkeypatch.setattr(slot, "lost", seen)
    slot._writer.close()
    async with asyncio.timeout(WAIT_SECONDS):
        while not codes:
            await asyncio.sleep(0.01)
        # The other container is there, and that is not enough.
        assert codes == [["pool_unknown", "service"]]
        while _pool_codes(play):
            await asyncio.sleep(0.01)


def test_the_limits_of_the_containers_are_those_of_the_app(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PLAYGROUND_ROOT", "/var/lib/hagent-machines")
    monkeypatch.setenv("PLAYGROUND_INCUS_SOCKET", "/run/incus/unix.socket")
    options = start.options(scripted=True, hosts=[], first_port=8410, last_port=8417)
    config = MachineConfig(**options["machine"])
    services = yaml.safe_load((FOLDER / "compose.yaml").read_text())["services"]
    for number in range(1, 5):
        machine = services[f"machine-{number}"]
        # No swap: then the memory limits the files too.
        assert machine["mem_limit"] == machine["memswap_limit"] == "2g"
        assert config.memory_mib == 2048
        assert config.disk_gib == 2
        assert machine["cpus"] * 100 == config.cpu_percent
        assert machine["pids_limit"] == config.processes
        folders = [mount.partition(":")[0] for mount in machine["tmpfs"]]
        assert folders == list(use.FOLDERS)
