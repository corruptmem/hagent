"""TASK-281.2: the stand-ins of the playground (``components/playground``) and the
app. The test uses the real ``Machines`` and ``IncusClient`` of the app, the real
stand-in for Incus and the real ``wire.py`` of a container. It covers the calls that
these tests make: the life of a machine, its ports, log, terminal, versions and
events. A new call of the app in another place needs its own test here. No test starts
a container: ``mise run playground:test`` does.
"""

# ruff: noqa: ASYNC110, ASYNC240 - a test can wait for a file

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from hagent_app.config import Config
from hagent_app.http.errors import ApiError
from hagent_app.ingress.config import IngressConfig
from hagent_app.ingress.origin import check_request, ui_hosts
from hagent_app.link.config import LinkConfig
from hagent_app.login.config import login_options
from hagent_app.machine import image_tar
from hagent_app.machine.check import check_incus
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.images import CONTRACT, Image, metadata_tar
from hagent_app.machine.incus import IncusClient, IncusError
from hagent_app.machine.journal import command, parse_line
from hagent_app.machine.lifecycle import Machines
from hagent_app.machine.manifest import SUFFIX
from hagent_app.providers.config import PROVIDERS, ProvidersConfig
from hagent_app.settings.model import parse_patch
from helpers.fake_providers import fixture
from playground_programs import FOLDER, load

incus = load("incus")
# Never ``runner.py``: it ends processes and deletes folders of its machine.
wire = load("wire")
model = load("model")
net = load("net")
door = load("door")
way_out = load("way_out")

MIB, GIB = 1024**2, 1024**3


# ------------------------------------------------------------ the machines


@dataclass
class FakeUse:
    """The numbers of a container. ``use.Use`` has its own test."""

    held: Any = field(
        default_factory=lambda: {
            "memory": 2 * GIB,
            "cpu": [100_000, 100_000],
            "disk": 2 * GIB,
        }
    )
    used: Any = field(
        default_factory=lambda: {
            "cpu": 7_000_000_000,
            "memory": 300 * MIB,
            "disk": 170 * MIB,
            "oom_kills": 0,
        }
    )

    def limits(self) -> Any:
        return self.held

    def now(self) -> Any:
        return self.used


@dataclass
class FakeMachine:
    """The agent of a container. The real one ends each other process of its
    container, so no test may use it."""

    orders: list[str] = field(default_factory=list)
    journal: Any = field(default_factory=wire.Journal)
    terminals: set[int] = field(default_factory=set)
    left: asyncio.Event = field(default_factory=asyncio.Event)
    starts: int = 0
    # The manifest of its image. An image can have none.
    manifest: str = ""
    use: Any = field(default_factory=FakeUse)

    async def start(self) -> None:
        self.orders.append("start")

    async def stop(self) -> None:
        self.orders.append("stop")

    def leave(self) -> None:
        self.orders.append("leave")
        self.left.set()


@dataclass
class Setup:
    config: MachineConfig
    client: IncusClient
    machines: Machines
    root: Path
    containers: list[FakeMachine]
    server: Any

    def slot(self, name: str) -> Path:
        path: Path = self.server.slots[self.server.instances[name]["slot"]].ipc
        return path.parent


async def _container(control: Path, machine: FakeMachine) -> None:
    """The container with this machine. Docker starts it again after its end."""
    while True:
        machine.left.clear()
        machine.starts += 1
        serving = asyncio.create_task(_serve(control, machine))
        leaving = asyncio.create_task(machine.left.wait())
        try:
            await asyncio.wait({serving, leaving}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            serving.cancel()
            leaving.cancel()
            await asyncio.gather(serving, leaving, return_exceptions=True)
        await asyncio.sleep(0.05)


async def _serve(control: Path, machine: FakeMachine) -> None:
    """The loop of ``runner.serve`` with this machine."""
    reader, writer = await asyncio.open_unix_connection(str(control))
    hello = {
        "hello": "1",
        "image": f"IMAGE_VERSION={CONTRACT}\nSOURCE=x\n",
        "manifest": machine.manifest,
        "start": machine.starts,
        "limits": machine.use.limits(),
    }
    writer.write(json.dumps(hello).encode() + b"\n")
    commands = wire.Commands(machine, writer)
    tasks = set()
    commands._stream = lambda order: _stream(control, order)
    try:
        while line := await reader.readline():
            task = asyncio.create_task(commands.run(json.loads(line)))
            tasks.add(task)
    finally:
        writer.close()


async def _stream(
    control: Path, order: dict[str, Any]
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_unix_connection(str(control))
    writer.write(json.dumps({"stream": order["stream"]}).encode() + b"\n")
    return reader, writer


@asynccontextmanager
async def _playground(
    folder: Path, count: int = 2, manifest: str = ""
) -> AsyncIterator[Setup]:
    root, state = folder / "m", folder / "state"
    state.mkdir()
    for number in range(1, count + 1):
        for name in ("ipc", "run", "ctl"):
            (root / "slots" / str(number) / name).mkdir(parents=True)
    sock = folder / "incus.sock"
    server = incus.Server(root, state)
    listeners = [await slot.listen() for slot in server.slots.values()]
    api = web.AppRunner(server.api())
    await api.setup()
    await web.UnixSite(api, str(state / "api.sock")).start()
    front = await server.front(str(sock), str(state / "api.sock"))
    containers = [FakeMachine(manifest=manifest) for _ in range(count)]
    loops = [
        asyncio.create_task(_container(root / "slots" / str(n) / "ctl/ctl.sock", m))
        for n, m in enumerate(containers, 1)
    ]
    config = MachineConfig(incus_socket=str(sock), root_dir=str(root))
    client = IncusClient(config)
    machines = Machines(config, client)
    async with asyncio.timeout(5):
        while not all(slot.ready for slot in server.slots.values()):
            await asyncio.sleep(0.01)
    metadata = metadata_tar("a" * 64)
    image = folder / "image"
    image.write_bytes(b"image")
    fingerprint = incus.hashlib.sha256(metadata + b"image").hexdigest()
    await client.import_image(metadata, image, fingerprint)
    assert await client.own_image(fingerprint)

    async def image_of(_agent: str) -> Image:
        return Image(fingerprint, 5)

    machines.image_of = image_of
    try:
        yield Setup(config, client, machines, root, containers, server)
    finally:
        for loop in loops:
            loop.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
        await client.close()
        front.close()
        await api.cleanup()
        for listener in listeners:
            listener.close()


@pytest.fixture
async def play() -> AsyncIterator[Setup]:
    # The path of a UNIX socket has at most 107 characters.
    with tempfile.TemporaryDirectory(prefix="hp-") as folder:
        async with _playground(Path(folder)) as setup:
            yield setup


async def test_the_app_takes_the_stand_in_as_incus(play: Setup) -> None:
    assert await asyncio.to_thread(check_incus, play.config) is None
    assert await play.client.metrics() == ""
    networks = await play.client.host_networks()
    assert all(n.version == 4 for n in networks)


async def test_the_life_of_a_machine(play: Setup) -> None:
    machine = await play.machines.provision("one")
    name = machine.name
    channel = play.root / "channels" / name
    meta = play.root / "meta" / name
    slot = play.slot(name)
    # The app writes through the links into the folders of the container.
    assert channel.readlink() == slot / "ipc"
    assert meta.readlink() == slot / "run"
    assert "HAGENT_URL" in (slot / "run/env").read_text()
    assert await play.machines.state("one") == "stopped"

    assert (await play.machines.start("one")).started
    assert await play.machines.state("one") == "running"
    assert not (await play.machines.start("one")).started
    await play.machines.mount_metadata("one")
    await play.machines.add_egress("one")
    await play.machines.apply_limits("one")
    assert await play.machines.managed() == {name: "one"}
    await play.machines.stop("one")
    await play.machines.stop("one")
    assert await play.machines.state("one") == "stopped"

    (slot / "run/old").write_text("of the first agent")
    assert await play.machines.remove("one")
    assert await play.machines.state("one") == "missing"
    # Nothing of the agent stays for the next one, and the app removed its folders.
    assert not channel.exists(follow_symlinks=False)
    assert not meta.exists(follow_symlinks=False)
    assert not list((slot / "ipc").iterdir())
    assert not list((slot / "run").iterdir())
    used = next(m for m in play.containers if m.orders)
    assert used.orders == ["start", "stop", "leave"]
    # The delete ends with the new container of the slot.
    assert used.starts == 2
    assert play.server.slots[slot.name].ready


async def test_a_container_that_does_not_come_back_keeps_its_slot(
    play: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """So no other agent can get what is still in it."""
    machine = await play.machines.provision("one")
    monkeypatch.setattr(incus, "ORDER_SECONDS", 0.2)
    monkeypatch.setattr(FakeMachine, "leave", lambda _machine: None)
    with pytest.raises(IncusError, match="did not start again"):
        await play.machines.remove("one")
    assert machine.name in play.server.instances


async def test_only_a_new_runner_frees_a_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    """The runner of the deleted agent can lose its connection and come back."""
    with tempfile.TemporaryDirectory(prefix="hp-") as name:
        folder = Path(name)
        (folder / "ctl").mkdir()
        slot = incus.Slot(folder, lambda _contract, _manifest: None)

        async def runner(start: str) -> tuple[Any, Any]:
            path = str(folder / "ctl/ctl.sock")
            reader, writer = await asyncio.open_unix_connection(path)
            hello = {"hello": "1", "image": "", "start": start}
            writer.write(json.dumps(hello).encode() + b"\n")
            return reader, writer

        async def gone(writer: asyncio.StreamWriter) -> None:
            writer.close()
            while slot.ready:
                await asyncio.sleep(0.01)

        server = await slot.listen()
        # Nobody is connected at the start of the delete.
        renewed = asyncio.create_task(slot.renew())
        try:
            await asyncio.sleep(0.05)
            for _ in range(2):
                reader, writer = await runner("old")
                line = await asyncio.wait_for(reader.readline(), 5)
                assert json.loads(line)["op"] == "leave"
                await gone(writer)
                assert not renewed.done()
            _, writer = await runner("new")
            await renewed
            await gone(writer)

            monkeypatch.setattr(incus, "ORDER_SECONDS", 0.3)
            renewed = asyncio.create_task(slot.renew())
            for _ in range(2):
                _, writer = await runner("new")
                await asyncio.sleep(0.05)
                await gone(writer)
            with pytest.raises(incus.IncusError, match="did not start again"):
                await renewed
        finally:
            renewed.cancel()
            server.close()


async def test_the_app_hears_the_events_of_the_machines(play: Setup) -> None:
    machine = await play.machines.provision("one")
    async with asyncio.timeout(5), play.client.events() as events:
        await play.machines.start("one")
        event = await anext(events)
    assert event["type"] == "lifecycle"
    assert event["metadata"]["action"] == "instance-started"
    assert machine.name in event["metadata"]["source"]


def test_the_machines_get_only_the_program_files_of_the_source(tmp_path: Path) -> None:
    """The folder of a person can hold a file with a key."""
    source, target = tmp_path / "source", tmp_path / "target"
    (source / "agentd/__pycache__").mkdir(parents=True)
    (source / ".venv").mkdir()
    target.mkdir()
    program = source / "agentd/tools.py"
    program.write_text("ONE = 1")
    (source / "agentd/instructions.md").write_text("text")
    for name in (".env", "agentd/.env", "agentd/.env.py", "agentd/keys.json"):
        (source / name).write_text("canary")
    (source / "agentd/__pycache__/x.py").write_text("canary")
    (source / ".venv/x.py").write_text("canary")
    (source / "agentd/link.py").symlink_to(source / ".env")
    mirror = incus.Mirror(source, target)

    def seen() -> dict[str, str]:
        return {
            str(path.relative_to(target)): path.read_text()
            for path in target.rglob("*")
            if path.is_file()
        }

    mirror.copy()
    assert seen() == {
        "src/agentd/tools.py": "ONE = 1",
        "src/agentd/instructions.md": "text",
    }
    program.write_text("ONE = 11")
    (source / "agentd/instructions.md").unlink()
    mirror.copy()
    assert seen() == {"src/agentd/tools.py": "ONE = 11"}


async def test_each_agent_has_its_own_container(play: Setup) -> None:
    one = await play.machines.provision("one")
    two = await play.machines.provision("two")
    assert play.slot(one.name) != play.slot(two.name)
    with pytest.raises(IncusError, match="Delete an agent first"):
        await play.machines.provision("three")
    await play.machines.remove("one")
    three = await play.machines.provision("three")
    assert play.slot(three.name) != play.slot(two.name)


async def test_a_port_reaches_the_program_of_the_agent(play: Setup) -> None:
    async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"agent: " + await reader.read(100))
        writer.close()

    program = await asyncio.start_server(echo, "127.0.0.1", 0)
    port = program.sockets[0].getsockname()[1]
    await play.machines.provision("one")
    await play.machines.start("one")
    path = Path(await play.machines.forward_port("one", "ui-page", port))
    reader, writer = await asyncio.open_unix_connection(str(path))
    writer.write(b"hello")
    assert await reader.read() == b"agent: hello"
    writer.close()
    # The socket is there only while the machine runs.
    await play.machines.stop("one")
    assert not path.exists()
    await play.machines.start("one")
    assert path.exists()
    program.close()
    await program.wait_closed()
    reader, writer = await asyncio.open_unix_connection(str(path))
    assert await reader.read() == b""
    writer.close()
    assert await play.machines.unforward_port("one", "ui-page")
    assert not path.exists()


async def test_a_port_socket_stays_in_the_folder_of_the_machine(play: Setup) -> None:
    """The allowlist of the app refuses this too: the stand-in does not trust it."""
    machine = await play.machines.provision("one")
    device = {
        "type": "proxy",
        "bind": "host",
        "listen": f"unix:{play.root}/channels/{machine.name}/../other.sock",
        "connect": "tcp:127.0.0.1:8000",
    }
    await play.machines.start("one")
    with pytest.raises(IncusError, match="not a socket of this machine"):
        await play.client._request(
            "PATCH",
            f"/1.0/instances/{machine.name}",
            {"devices": {"hagent-port-ui-x": device}},
        )


async def test_the_log_of_the_agent(play: Setup) -> None:
    machine = await play.machines.provision("one")
    await play.machines.start("one")
    journal = next(m for m in play.containers if m.orders).journal
    for text in ("first", "<3>ERROR second", "<4>WARNING third"):
        journal.add(text)

    async def lines(*args: Any) -> list[dict[str, Any]]:
        found = await play.client.run_fixed(
            machine.name, machine.paths, command(*args), 100_000
        )
        assert found.code == 0
        parsed = [parse_line(part, 4000) for part in found.output.splitlines()]
        return [p for p in parsed if p is not None]

    every = await lines("info", 500, 7, None)
    assert [(e["text"], e["level"], e["source"]) for e in every] == [
        ("WARNING third", "warn", "agent"),
        ("ERROR second", "error", "agent"),
        ("first", "info", "agent"),
    ]
    assert [e["text"] for e in await lines("error", 500, 7, None)] == ["ERROR second"]
    newer = await lines("info", 1, 7, every[-1]["cursor"], "agent")
    assert [e["text"] for e in newer] == ["ERROR second"]
    # The place of another start of the container is lost, as after a revert.
    lost = await play.client.run_fixed(
        machine.name, machine.paths, command("info", 5, 7, "s=1;i=1"), 1000
    )
    assert lost.code == 1


async def test_the_answer_of_a_short_command_can_come_before_its_stream(
    play: Setup,
) -> None:
    """The two come on two connections, so their order is open."""
    machine = await play.machines.provision("one")
    await play.machines.start("one")
    slot = play.server.slots[play.server.instances[machine.name]["slot"]]
    control = play.slot(machine.name) / "ctl/ctl.sock"
    late: list[asyncio.Task[None]] = []

    async def open_late(token: str) -> None:
        await asyncio.sleep(0.1)
        _, writer = await _stream(control, {"stream": token})
        writer.write(b"output")
        writer.close()

    def send(op: str, **values: Any) -> tuple[int, asyncio.Future[dict[str, Any]]]:
        late.append(asyncio.create_task(open_late(values["stream"])))
        answer = asyncio.get_running_loop().create_future()
        answer.set_result({"ok": True, "return": 0})
        return 1, answer

    slot.send = send
    _, stream, answer = await slot.stream("exec")
    assert await stream.reader.read() == b"output"
    assert (await answer)["return"] == 0
    stream.writer.close()


async def test_what_is_missing_says_so(play: Setup) -> None:
    await play.machines.provision("one")
    await play.machines.start("one")
    assert await play.machines.snapshots("one") == []
    name = "agent-20270101t000000z-abcdef"
    with pytest.raises(IncusError, match="The playground has no versions"):
        await play.machines.snapshot("one", name)
    # The app saves these two kinds by itself. They give no error and no version.
    for kind in ("definition", "schedule"):
        await play.machines.snapshot("one", name.replace("agent", kind))
    assert await play.machines.snapshots("one") == []


async def test_a_restart_of_the_stand_in_keeps_the_machines(play: Setup) -> None:
    machine = await play.machines.provision("one")
    await play.machines.start("one")
    again = incus.Server(play.root, play.server._file.parent)
    assert again.instances[machine.name]["status"] == "Running"
    assert again.images == play.server.images


@pytest.mark.parametrize("size", [0, 60_000])
async def test_the_page_gets_the_image_and_its_manifest(size: int) -> None:
    """TASK-297.1: the app takes the small image, and its manifest is the one of the
    image in the container. Near its limit, the manifest is one long line."""
    manifest = json.dumps({"manifest": 1, "name": "A", "x": "y" * size}) if size else ""
    with tempfile.TemporaryDirectory(prefix="hp-") as name:
        async with (
            _playground(Path(name), count=1, manifest=manifest) as play,
            TestClient(TestServer(play.server.files())) as http,
        ):
            address = f"/{incus.IMAGE_FILE}"
            data = await (await http.get(address)).read()
            digest = (await (await http.get(f"{address}.sha256")).text()).strip()
            beside = await http.get(f"{address}{SUFFIX}")
            shown = await beside.text() if beside.status == 200 else None
        file = Path(name) / "small"
        file.write_bytes(data)
        found = image_tar.inspect(file)
    assert digest == hashlib.sha256(data).hexdigest()
    assert found["version"] == CONTRACT
    if not size:
        assert (beside.status, found["manifest"]) == (404, None)
        return
    assert shown == manifest
    assert base64.b64decode(found["manifest"]).decode() == manifest


# ------------------------------------------------------ the scripted model


def _call(prompt: str, *more: dict[str, Any]) -> dict[str, Any]:
    first = {"role": "user", "content": [{"type": "input_text", "text": prompt}]}
    return {"model": "gpt-test", "input": [first, *more]}


HEAD = "[inbox item inbox-1; kind: message]\n\n"


def test_the_scripted_model_runs_a_command_and_shows_its_output() -> None:
    asked = _call(HEAD + "run: hagent-cli self get")
    found = model.decide(asked)
    assert (found.tool, found.arguments) == (
        "shell",
        {"command": "hagent-cli self get"},
    )
    output = {"type": "function_call_output", "call_id": "1", "output": "the facts"}
    assert "the facts" in model.decide(_call(HEAD + "run: x", output)).text


def test_the_scripted_model_ends_a_turn_that_nobody_waits_for() -> None:
    data = json.dumps({"text": 'run: echo "now"'})
    wake = f'{HEAD}[Nobody waits for it.]\n\n<data source="wake">\n{data}\n</data>'
    assert model.decide(_call(wake)).arguments == {"command": 'echo "now"'}
    output = {"type": "function_call_output", "call_id": "1", "output": ""}
    assert model.decide(_call(wake, output)).tool == "end_silently"
    assert model.decide(_call(f"{HEAD}[Nobody waits for it.]")).tool == "end_silently"


def test_the_scripted_model_goes_on_after_an_approval() -> None:
    first = _call(HEAD + "Please turn off the kitchen light")["input"][0]
    decision = _call(f"{HEAD}{model.APPROVED} Your text is the answer.]")
    decision["input"].insert(0, first)
    found = model.decide(decision)
    assert "light.turn_off" in found.arguments["command"]


async def test_the_scripted_model_refuses_a_real_key() -> None:
    app = web.Application()
    model.Model().add(app)
    async with TestClient(TestServer(app)) as client:
        for path in ("/v1/responses", "/v1/decisions"):
            for headers in ({}, {"Authorization": "Bearer sk-real"}):
                answer = await client.post(path, json=_call("run: id"), headers=headers)
                assert answer.status == 401
                assert "sk-real" not in await answer.text()
        answer = await client.post(
            "/v1/responses",
            json={**_call("run: id"), "stream": True},
            headers={"Authorization": f"Bearer {model.DUMMY_KEY}"},
        )
        text = await answer.text()
    kinds = re.findall(r"^event: (.*)$", text, re.MULTILINE)
    assert kinds[0] == "response.created"
    assert kinds[-1] == "response.completed"


async def test_the_scripted_model_answers_a_decision() -> None:
    """TASK-287: the answers have the names, types and fields of a recorded answer."""
    recorded = fixture("decision-openai")
    app = web.Application()
    model.Model().add(app)
    key = {"Authorization": f"Bearer {model.DUMMY_KEY}"}
    async with TestClient(TestServer(app)) as client:

        async def decide(body: Any) -> tuple[int, Any]:
            answer = await client.post("/v1/decisions", json=body, headers=key)
            return answer.status, await answer.json()

        status, found = await decide(recorded["request"])
        assert status == 200
        assert found == (await decide(recorded["request"]))[1]
        bodies: list[Any] = [
            [],
            {"input": "x"},
            {"input": "x", "questions": [{"type": "no"}]},
        ]
        for bad in bodies:
            status, refused = await decide(bad)
            assert (status, "message" in refused["error"]) == (400, True)

    def form(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: form(v) for k, v in value.items()}
        if isinstance(value, list):
            return [form(v) for v in value]
        return value if isinstance(value, str) else type(value)

    real = recorded["response"]
    assert form(found) == form(real)
    yes, mode, urgency = found["answers"]
    assert yes["probability"] == 0.9
    assert (mode["choice"], urgency["score"]) == ("comfort", 0.3)
    assert found["usage"]["input_tokens"] > 0
    assert found["usage"]["output_tokens"] == 0


def test_the_scripted_model_takes_only_the_new_message_of_a_room() -> None:
    def prompt(note: str, **data: Any) -> dict[str, Any]:
        frame = f'<data source="room">\n{json.dumps(data)}\n</data>'
        return {
            "input": [{"role": "user", "content": f"[inbox item 1]\n{note}\n{frame}"}]
        }

    person, agent = {"kind": "person"}, {"kind": "agent"}
    old = {"sender": person, "text": "run: echo old"}
    new = {"sender": person, "text": "run: echo new", "new": True}
    other = {"sender": agent, "text": "I know `run: <command>`", "new": True}
    mention = model.decide(
        prompt("[Another agent", messages=[old, new], text="run: id")
    )
    assert mention.arguments == {"command": "id"}
    news = model.decide(prompt("[A room that you follow", messages=[old, new, other]))
    assert news.arguments == {"command": "echo new"}
    quiet = model.decide(prompt("[A room that you follow", messages=[old, other]))
    assert quiet.tool == "end_silently"


# -------------------------------------------------------- the start of the app


@pytest.fixture
def start(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.syspath_prepend(str(FOLDER))
    return load("app")


def test_the_scripted_mode_never_has_a_real_key(start: ModuleType) -> None:
    assert start.DUMMY_KEY == model.DUMMY_KEY
    key = {"HAGENT_ANTHROPIC_API_KEY": "sk-real"}
    assert start.scripted_mode({"PLAYGROUND_SCRIPTED": "1"})
    assert not start.scripted_mode({"PLAYGROUND_SCRIPTED": "0", **key})
    for env in ({"PLAYGROUND_SCRIPTED": "1", **key}, key, {"PLAYGROUND_SCRIPTED": "0"}):
        with pytest.raises(SystemExit) as err:
            start.scripted_mode(env)
        assert "sk-real" not in str(err.value)


def test_the_options_are_options_of_a_normal_install(
    start: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PLAYGROUND_ROOT", "/var/lib/hagent-machines")
    monkeypatch.setenv("PLAYGROUND_INCUS_SOCKET", "/run/incus/unix.socket")
    for scripted in (True, False):
        options = start.options(
            scripted=scripted, hosts=["192.0.2.1"], first_port=8410, last_port=8417
        )
        config = Config(
            ha_url="ws://unused.invalid/api/websocket",
            ha_token="unused",  # noqa: S106 - not a secret
            data_dir=tmp_path,
            options=options,
        )
        providers = config.section("providers", ProvidersConfig)
        # Each call goes to the recorder. The recorder alone knows the mode.
        for provider in PROVIDERS:
            base = "http://recorder.playground.invalid:8000/"
            assert providers.base_url(provider).startswith(f"{base}{provider}")
        assert bool(providers.openai_api_key) == scripted
        # The recorder leads to the list of OpenRouter, but not to GitHub.
        assert providers.refresh_openrouter_prices != scripted
        assert not providers.genai_prices_auto_update
        config.section("ingress", IngressConfig)
        config.section("link", LinkConfig)
        config.section("machine", MachineConfig)
        assert login_options(config) is None


def test_the_login_of_the_playground_leads_to_its_ha(
    start: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PLAYGROUND_ROOT", "/var/lib/hagent-machines")
    monkeypatch.setenv("PLAYGROUND_INCUS_SOCKET", "/run/incus/unix.socket")
    options = start.options(
        scripted=True,
        hosts=[],
        first_port=8510,
        last_port=8517,
        origin="https://box.example.ts.net:8500",
        login="https://box.example.ts.net:8501",
    )
    found = login_options(Config("ws://x", "unused", tmp_path, options=options))
    assert found is not None
    assert found.ha_origin == "https://box.example.ts.net:8501"


def test_only_the_named_host_reaches_the_app(
    start: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """TASK-281.5: the real checks of the app, with the options of the playground."""
    monkeypatch.setenv("PLAYGROUND_ROOT", "/var/lib/hagent-machines")
    monkeypatch.setenv("PLAYGROUND_INCUS_SOCKET", "/run/incus/unix.socket")
    host = "box.example.ts.net"

    def refusal(name: str, headers: dict[str, str]) -> str | None:
        env = {"PLAYGROUND_HOST": name, "PLAYGROUND_PORT": "8500"}
        options = start.options(
            scripted=True,
            hosts=[],
            first_port=8510,
            last_port=8517,
            origin=start.ui_origin(env),
        )
        assert ("ui_origins" in options["ingress"]) == bool(name)
        config = Config("ws://x", "unused", tmp_path, options=options)
        context: Any = SimpleNamespace(config=config)
        try:
            check_request(
                make_mocked_request("POST", "/api/agents", headers=headers),
                ui_hosts(context),
            )
        except ApiError as err:
            return err.code
        return None

    place, page = f"{host}:8500", {"Origin": f"https://{host}:8500"}
    local = {"Host": "127.0.0.1:8400", "Origin": "http://127.0.0.1:8400"}
    assert refusal(host, {"Host": place, **page}) is None
    assert refusal("", {"Host": place, **page}) == "foreign_host"
    assert refusal("", local) is refusal(host, local) is None
    for wrong in ("example.com:8500", host, f"{host}:8501", f"x.{place}"):
        origin = {"Origin": f"https://{wrong}"}
        assert refusal(host, {"Host": wrong, **origin}) == "foreign_host"
        assert refusal(host, {"Host": place, **origin}) == "foreign_origin"
    # The own page of an agent.
    origin = {"Origin": f"https://{host}:8510"}
    assert refusal(host, {"Host": place, **origin}) == "foreign_origin"


# ------------------------------------------------ no way to a real Home Assistant


CLOSED = {"ha", "hagentd", "incus", "model", "recorder"}


def _compose() -> dict[str, Any]:
    found: dict[str, Any] = yaml.safe_load((FOLDER / "compose.yaml").read_text())
    return found


def test_only_two_containers_are_in_a_network_with_a_way_out() -> None:
    compose = _compose()
    assert compose["networks"]["inside"]["internal"] is True
    for name, service in compose["services"].items():
        mode = service.get("network_mode")
        if name.startswith("machine-") or name in {"web", "pristine"}:
            assert mode == "none"
        elif name == "setup":
            assert mode == "service:hagentd"
        else:
            assert mode is None
            extra = {"door": {"door"}, "way-out": {"outside"}}.get(name, set())
            assert set(service["networks"]) == {"inside"} | extra
        assert service["dns_search"] == "." if mode is None else True
        if name in CLOSED | {"door"}:
            assert service["dns"] == ["127.0.0.1"]
        for port in service.get("ports", ()):
            assert name == "door"
            assert port.startswith("127.0.0.1:")
        assert "privileged" not in service
        assert "docker.sock" not in json.dumps(service)
    assert compose["services"]["way-out"]["profiles"] == ["real"]


def test_the_image_of_the_agent_leaves_out_hidden_programs() -> None:
    """``*.py`` also takes ``.env.py``. The last line that fits a file counts."""
    file = FOLDER.parent / "default-template/image/Dockerfile.dockerignore"
    lines = file.read_text().splitlines()
    for name in ("agentd", "agent_cli"):
        hidden, shown = f"agentd/src/{name}/.*", f"!agentd/src/{name}/*.py"
        assert lines.index(hidden) > lines.index(shown)


def test_a_machine_keeps_nothing_and_sees_no_folder_of_a_person() -> None:
    compose = _compose()
    for number in range(1, 5):
        machine = compose["services"][f"machine-{number}"]
        # What the agent writes ends with the container.
        assert machine["read_only"] is True
        assert "/srv:exec,mode=755" in machine["tmpfs"]
        for mount in machine["volumes"]:
            source, _, mode = mount.split(":")
            assert mode == "ro"
            programs = {f"./{name}.py" for name in ("runner", "wire", "files", "use")}
            assert source in programs | set(compose["volumes"])


async def test_the_door_connects_only_to_its_fixed_places(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Its network does not keep it away from this computer: only its program does."""
    places = door.targets(8410, 8417)
    assert set(places.values()) == {
        ("app.playground.invalid", 8099),
        ("ha.playground.invalid", 8123),
        ("recorder.playground.invalid", 8001),
        *(("app.playground.invalid", port) for port in range(8410, 8418)),
    }
    real, asked = asyncio.open_connection, []

    async def connect(*place: Any) -> Any:
        asked.append(place)
        raise OSError

    monkeypatch.setattr(asyncio, "open_connection", connect)
    for place in places.values():
        async with await door.forward(0, *place) as server:
            port = server.sockets[0].getsockname()[1]
            for request in (
                b"CONNECT 192.0.2.1:22 HTTP/1.1\r\nHost: 192.0.2.1\r\n\r\n",
                b"GET http://192.0.2.1/ HTTP/1.1\r\nHost: 192.0.2.1\r\n\r\n",
            ):
                reader, writer = await real("127.0.0.1", port)
                writer.write(request)
                with contextlib.suppress(ConnectionError):
                    assert await reader.read() == b""
                writer.close()
    assert asked == [place for place in places.values() for _ in range(2)]


def test_each_name_is_one_that_no_network_has() -> None:
    """Docker asks the network of the computer for a name that it does not know yet.
    A short name can then lead to the real Home Assistant of a home."""
    for name, service in _compose()["services"].items():
        for network in (service.get("networks") or {}).values():
            for alias in network.get("aliases", ()):
                assert alias.endswith(".playground.invalid"), name
    for file in FOLDER.glob("*"):
        if file.suffix not in {".py", ".yaml"}:
            continue
        for host in re.findall(r"(?:http|ws)://([a-z][\w.-]*)", file.read_text()):
            assert host.endswith(".playground.invalid"), file
    for host in (net.HA_HOST, net.DOOR, net.RECORDER, door.APP, door.HA, door.RECORDER):
        assert host.endswith(".playground.invalid")


def test_this_home_assistant_does_not_look_at_a_network() -> None:
    parts = set(re.findall(r"^(\w+):", load("ha").TEXT, re.MULTILINE))
    assert "demo" in parts
    assert not parts & {
        "default_config",
        "zeroconf",
        "ssdp",
        "dhcp",
        "bluetooth",
        "usb",
        "network",
        "cloud",
    }


class Foreign:
    """A server that is not the Home Assistant of the playground."""

    def __init__(self, status: int, text: str) -> None:
        self._status, self._text = status, text
        self.requests: list[tuple[str, str, dict[str, str], bytes]] = []

    async def answer(self, request: web.Request) -> web.Response:
        body = await request.read()
        self.requests.append(
            (request.method, request.path, dict(request.headers), body)
        )
        headers = {"Location": "http://127.0.0.1:1/"} if self._status == 302 else {}
        return web.Response(status=self._status, text=self._text, headers=headers)


@asynccontextmanager
async def _foreign(status: int, text: str) -> AsyncIterator[tuple[Foreign, int]]:
    server = Foreign(status, text)
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", server.answer)
    async with TestServer(app) as running:
        assert running.port is not None
        yield server, running.port


PROOF = "0123456789abcdef" * 2


@pytest.mark.parametrize(
    ("status", "text"), [(200, "f" * 32), (404, ""), (302, PROOF), (401, PROOF)]
)
async def test_a_foreign_home_assistant_gets_one_question_and_no_secret(
    monkeypatch: pytest.MonkeyPatch, status: int, text: str
) -> None:
    monkeypatch.setenv("PLAYGROUND_PROOF", PROOF)
    async with _foreign(status, text) as (server, port):
        with pytest.raises(net.NotOursError, match="Home Assistant of this playground"):
            await asyncio.to_thread(net.prove_ha, "127.0.0.1", port, 1.0)
    assert server.requests
    if status == 200:
        assert len(server.requests) == 1
    for method, path, headers, body in server.requests:
        assert (method, path, body) == ("GET", "/local/playground.txt", b"")
        assert set(headers) == {"Host", "Accept-Encoding"}
        assert PROOF not in path


async def test_the_own_home_assistant_proves_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PLAYGROUND_PROOF", PROOF)
    async with _foreign(200, PROOF) as (_, port):
        await asyncio.to_thread(net.prove_ha, "127.0.0.1", port, 5.0)


async def test_the_set_up_allows_only_the_models_of_the_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setup = load("setup")
    image = {"machine.default_image": setup.IMAGE}
    models = ["openrouter/a/b", "openai/c"]
    for status, wanted, asked in (
        (200, [], 0),
        (200, models[1:], 0),
        (200, models, 1),
        (502, models, 1),
    ):
        async with _foreign(status, "{}") as (server, port), ClientSession() as http:
            monkeypatch.setattr(setup, "APP", f"http://127.0.0.1:{port}")
            if status == 200:
                found = await setup.settings(http, wanted)
                more = {"machine.allowed_models": wanted} if wanted else {}
                assert found == image | more
                origins = ("http://incus.playground.invalid:8080",)
                patch = parse_patch(found, image_origins=origins)
                assert patch.changes() == found
            else:
                # With no prices, the app refuses the model. So the start fails.
                with pytest.raises(RuntimeError, match="gave 502"):
                    await setup.settings(http, wanted)
        # The new prices come first.
        calls = [(method, path) for method, path, *_ in server.requests]
        assert calls == [("POST", "/api/models/catalogue/refresh")] * asked


def test_no_home_assistant_ends_the_set_up_in_a_bounded_time() -> None:
    """The real program, with a name that nobody has."""
    started = time.monotonic()
    done = subprocess.run(  # noqa: S603 - the program of this repository
        [sys.executable, FOLDER / "setup.py"],
        env={**os.environ, "PLAYGROUND_PROOF": PROOF, "PLAYGROUND_PROOF_SECONDS": "1"},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert done.returncode == 1
    assert "did not prove in 1 s" in done.stderr
    assert time.monotonic() - started < 20


def test_no_program_starts_with_no_proof(monkeypatch: pytest.MonkeyPatch) -> None:
    for value in (None, "", "short", "G" * 32):
        if value is None:
            monkeypatch.delenv("PLAYGROUND_PROOF", raising=False)
        else:
            monkeypatch.setenv("PLAYGROUND_PROOF", value)
        with pytest.raises(net.NotOursError, match="not set"):
            net.prove_ha("127.0.0.1", 1, 1.0)


def test_the_way_out_leads_only_to_the_providers() -> None:
    for host in way_out.HOSTS:
        line = f"CONNECT {host}:443 HTTP/1.1\r\n\r\n".encode()
        assert way_out.permitted(line) == host
    for line in (
        b"CONNECT homeassistant.lan:8123 HTTP/1.1",
        b"CONNECT 192.0.2.5:443 HTTP/1.1",
        b"CONNECT api.openai.com:80 HTTP/1.1",
        b"CONNECT api.openai.com.example.com:443 HTTP/1.1",
        b"CONNECT example.com:443 HTTP/1.1 api.openai.com:443",
        b"GET http://api.openai.com/ HTTP/1.1",
    ):
        assert way_out.permitted(line) is None


async def test_the_way_out_refuses_a_private_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    given: list[str] = []

    async def answer(*_: object, **__: object) -> list[Any]:
        return [(0, 0, 0, "", (given[-1], 443))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", answer)
    for address in ("192.168.1.5", "10.0.0.1", "127.0.0.1", "fd00::1", "169.254.1.1"):
        given.append(address)
        with pytest.raises(OSError, match="no public address"):
            await way_out.public_address("api.openai.com")
    given.append("8.8.8.8")
    assert await way_out.public_address("api.openai.com") == "8.8.8.8"


def test_the_scripted_model_reads_no_meter() -> None:
    """The agent ends each call with one. Without this, each result of a command would
    start the command again."""
    meter = _call("<meter>\nturn: 1\n</meter>")["input"][0]
    output = {"type": "function_call_output", "call_id": "1", "output": "the facts"}
    found = model.decide(_call(HEAD + "run: x", output, meter))
    assert (found.tool, "the facts" in found.text) == ("", True)
    assert model.decide(_call(HEAD + "run: x", meter)).arguments == {"command": "x"}
