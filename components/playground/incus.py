"""The stand-in for Incus in the playground.

The app manages its machines with the REST API of Incus. This program answers the
calls that the app makes, and gives each new machine one of the containers of the
playground (a **slot**). ``runner.py`` in the container does the work there.

The app and this program see two folders of each slot below ``SLOTS``: ``ipc`` (the
sockets of the app, ``/hagent/ipc`` in the container) and ``run`` (the metadata,
``/hagent/run``). The app writes to ``channels/<machine>`` and ``meta/<machine>``. At
a create, this program replaces these two folders with links to the slot. At a
delete, it puts empty folders back, because the app refuses to delete a link.

The app follows only links that this program made: they are in ``ROOT``, and no
machine mounts ``ROOT``. A machine mounts only the folders of its own slot, and all
of them read-only.

The parts of Incus that the playground does not have (versions, files) answer with
an error that says so. README.md has the list.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import itertools
import json
import logging
import lzma
import os
import secrets
import shutil
import socket
import struct
import sys
import tarfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aiohttp import BodyPartReader, WSMsgType, web

LOG = logging.getLogger("playground.incus")

EXTENSIONS = (
    "instances",
    "instance_all_projects",
    "projects",
    "proxy",
    "proxy_unix",
    "container_disk_shift",
    "operation_wait",
)
POOL = "machines"
IMAGE_FILE = "machine.tar.xz"
# The app waits 30 s for a stop, and a new disk needs a moment.
ORDER_SECONDS = 60.0
CONNECT_SECONDS = 10.0
MIRROR_SECONDS = 0.5
RUNNING, STOPPED = 103, 102
NOT_THERE = 501
# The names of the versions that the app saves by itself (machine/versions.py).
AUTOMATIC = ("definition-", "schedule-")
MISSING = "The playground has no {}. Use a real machine for this"

type Json = dict[str, Any]


class IncusError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def missing(what: str) -> IncusError:
    """The error of a part of Incus that the playground does not have."""
    return IncusError(NOT_THERE, MISSING.format(what))


@dataclass
class Stream:
    """One connection of a runner for the bytes of a port or of a command."""

    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter


class Slot:
    """One container and its control socket."""

    def __init__(self, folder: Path, contract: Callable[[str], None]) -> None:
        self.name = folder.name
        self.ipc = folder / "ipc"
        self.run = folder / "run"
        self._socket = folder / "ctl" / "ctl.sock"
        self._contract = contract
        self._writer: asyncio.StreamWriter | None = None
        self._numbers = itertools.count(1)
        self._answers: dict[int, asyncio.Future[Json]] = {}
        self._streams: dict[str, asyncio.Future[Stream]] = {}
        # The random value of the runner that connected last, and the event of the
        # next connection.
        self._runner = ""
        self._came = asyncio.Event()
        # The state that the machine of this slot must have, set by ``Server``.
        self.connected: Callable[[], Awaitable[None]] | None = None

    @property
    def ready(self) -> bool:
        return self._writer is not None

    async def listen(self) -> asyncio.Server:
        self._socket.unlink(missing_ok=True)
        return await asyncio.start_unix_server(self._accept, str(self._socket))

    async def _accept(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """The first line says what the connection is."""
        try:
            first = json.loads(await reader.readline())
            if "stream" in first:
                waiting = self._streams.pop(str(first["stream"]), None)
                if waiting is None or waiting.done():
                    writer.close()
                else:
                    waiting.set_result(Stream(reader, writer))
                return
            await self._control(first, reader, writer)
        except (OSError, ValueError) as err:
            LOG.warning("slot %s: a bad connection: %s", self.name, err)
            writer.close()

    async def _control(
        self, hello: Json, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self._writer = writer
        self._runner = str(hello.get("start", ""))
        self._came.set()
        self._came = asyncio.Event()
        self._contract(str(hello.get("image", "")))
        LOG.info("slot %s: the container is there", self.name)
        again = None
        if self.connected is not None:
            again = asyncio.create_task(self._again(self.connected))
        try:
            while line := await reader.readline():
                answer = json.loads(line)
                waiting = self._answers.pop(int(answer["id"]), None)
                if waiting is not None and not waiting.done():
                    waiting.set_result(answer)
        finally:
            LOG.info("slot %s: the container is gone", self.name)
            if self._writer is writer:
                self._writer = None
            for waiting in self._answers.values():
                if not waiting.done():
                    waiting.set_exception(IncusError(500, "the container is gone"))
            self._answers.clear()
            writer.close()
            if again is not None:
                again.cancel()

    async def _again(self, call: Callable[[], Awaitable[None]]) -> None:
        try:
            await call()
        except IncusError as err:
            LOG.warning("slot %s: %s", self.name, err)

    def send(self, op: str, **values: Any) -> tuple[int, asyncio.Future[Json]]:
        """Send an order. The future gets the answer."""
        if self._writer is None:
            raise IncusError(500, f"the container of slot {self.name} does not run")
        number = next(self._numbers)
        answer = asyncio.get_running_loop().create_future()
        self._answers[number] = answer
        order = {"id": number, "op": op, **values}
        self._writer.write(json.dumps(order).encode() + b"\n")
        return number, answer

    async def order(self, op: str, **values: Any) -> Json:
        """Send an order and wait for its end."""
        _, answer = self.send(op, **values)
        return checked(await asyncio.wait_for(answer, ORDER_SECONDS))

    async def renew(self) -> None:
        """End the container and wait for the new one, which Docker starts. The
        writable folders, the processes and the log end with the old one.

        Only another runner is the proof: the old one can lose its connection and
        come back. It then gets the order again."""
        old = None
        try:
            async with asyncio.timeout(ORDER_SECONDS):
                while True:
                    came = self._came
                    if self.ready:
                        if old is None:
                            old = self._runner
                        elif self._runner != old:
                            return
                        # The container can end before its answer is here.
                        with contextlib.suppress(IncusError):
                            await self.order("leave")
                    await came.wait()
        except TimeoutError:
            msg = f"the container of slot {self.name} did not start again"
            raise IncusError(500, msg) from None

    async def stream(
        self, op: str, **values: Any
    ) -> tuple[int, Stream, asyncio.Future[Json]]:
        """Send an order that opens a stream. Return its number, the stream and
        its answer, which comes at the end."""
        token = secrets.token_hex(16)
        opened: asyncio.Future[Stream] = asyncio.get_running_loop().create_future()
        self._streams[token] = opened
        try:
            number, answer = self.send(op, stream=token, **values)
            async with asyncio.timeout(CONNECT_SECONDS):
                both: set[asyncio.Future[Any]] = {opened, answer}
                await asyncio.wait(both, return_when=asyncio.FIRST_COMPLETED)
                if not opened.done():
                    checked(answer.result())
                    # A short command can end before its stream is here: the two
                    # come on two connections.
                    await opened
            return number, opened.result(), answer
        finally:
            self._streams.pop(token, None)


def checked(answer: Json) -> Json:
    if not answer.get("ok"):
        raise IncusError(500, str(answer.get("error")))
    return answer


@dataclass
class Exec:
    """A command in a machine. It starts when the app opened all its sockets."""

    slot: Slot
    body: Json
    secrets: dict[str, str]
    sockets: dict[str, web.WebSocketResponse] = field(default_factory=dict)
    all_open: asyncio.Event = field(default_factory=asyncio.Event)
    done: asyncio.Event = field(default_factory=asyncio.Event)
    number: int = 0
    stream: Stream | None = None
    code: int | None = None
    error: str = ""

    @property
    def tty(self) -> bool:
        return bool(self.body.get("interactive"))

    async def run(self) -> None:
        try:
            async with asyncio.timeout(CONNECT_SECONDS):
                await self.all_open.wait()
            number, stream, answer = await self.slot.stream(
                "exec",
                command=self.body["command"],
                env=self.body.get("environment") or {},
                cwd=self.body.get("cwd"),
                tty=self.tty,
                cols=int(self.body.get("width") or 80),
                rows=int(self.body.get("height") or 24),
            )
            self.number, self.stream = number, stream
            output = self.sockets["0" if self.tty else "1"]
            while data := await stream.reader.read(32_768):
                await output.send_bytes(data)
            self.code = int(checked(await answer)["return"])
        except (IncusError, OSError, TimeoutError) as err:
            self.error = str(err) or "the command did not start"
        finally:
            self.done.set()
            for one in self.sockets.values():
                with contextlib.suppress(OSError):
                    await one.close()

    async def message(self, name: str, data: bytes | str) -> None:
        """A message of the app: input of the command, or a control order."""
        if name == "0" and isinstance(data, bytes) and self.stream is not None:
            self.stream.writer.write(data)
            await self.stream.writer.drain()
        elif name == "control" and isinstance(data, str) and self.number:
            order = json.loads(data)
            if order["command"] == "window-resize":
                size = order["args"]
                await self.slot.order(
                    "resize",
                    exec=self.number,
                    cols=int(size["width"]),
                    rows=int(size["height"]),
                )
            elif order["command"] == "signal":
                await self.slot.order(
                    "signal", exec=self.number, signal=int(order["signal"])
                )


class Mirror:
    """The source of the agent for the machines: a copy of the program files only.

    The folder of a person can hold more, for example a file with a key. No machine
    mounts it. This program has it read-only and copies the files with these
    endings, as the image does (``image/Dockerfile.dockerignore``)."""

    ENDINGS = (".py", ".md")

    def __init__(self, source: Path, target: Path) -> None:
        self._source = source
        self._target = target
        self._seen: dict[Path, tuple[int, int]] = {}

    def _scan(self) -> dict[Path, tuple[int, int]]:
        found = {}
        for path in self._source.rglob("*"):
            name = path.relative_to(self._source)
            hidden = any(p.startswith(".") or p == "__pycache__" for p in name.parts)
            if hidden or path.suffix not in self.ENDINGS or path.is_symlink():
                continue
            # An editor can remove a file now.
            with contextlib.suppress(FileNotFoundError):
                facts = path.stat()
                if path.is_file():
                    found[name] = (facts.st_mtime_ns, facts.st_size)
        return found

    def copy(self) -> None:
        """Copy each change. A machine never sees a part of a file."""
        now = self._scan()
        for name, facts in now.items():
            if self._seen.get(name) == facts:
                continue
            place, part = self._target / "src" / name, self._target / "part"
            place.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(FileNotFoundError):
                shutil.copy2(self._source / name, part, follow_symlinks=False)
                part.replace(place)
        for name in self._seen.keys() - now.keys():
            (self._target / "src" / name).unlink(missing_ok=True)
        self._seen = now

    async def run(self) -> None:
        while True:
            await asyncio.sleep(MIRROR_SECONDS)
            try:
                await asyncio.to_thread(self.copy)
            except OSError as err:
                LOG.warning("the source of the agent: %s", err)


class Server:
    """The state of the stand-in, and the routes that the app calls."""

    def __init__(self, root: Path, state: Path) -> None:
        self._root = root
        self._file = state / "state.json"
        self.instances: dict[str, Json] = {}
        self.images: dict[str, Json] = {}
        self._load()
        self.contract = ""
        self.slots: dict[str, Slot] = {}
        for folder in sorted((root / "slots").iterdir()):
            slot = Slot(folder, self._contract)
            slot.connected = lambda name=folder.name: self._again(name)
            self.slots[folder.name] = slot
        self._events: set[web.WebSocketResponse] = set()
        self._execs: dict[str, Exec] = {}
        self._ports: dict[tuple[str, str], asyncio.Server] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._lock = asyncio.Lock()

    def _load(self) -> None:
        with contextlib.suppress(FileNotFoundError):
            data = json.loads(self._file.read_text())
            self.instances, self.images = data["instances"], data["images"]

    def _save(self) -> None:
        part = self._file.with_suffix(".part")
        part.write_text(
            json.dumps({"instances": self.instances, "images": self.images})
        )
        part.replace(self._file)

    def _contract(self, text: str) -> None:
        self.contract = text

    def _task(self, work: Awaitable[Any]) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------ helpers

    def _instance(self, request: web.Request) -> Json:
        try:
            return self.instances[request.match_info["name"]]
        except KeyError:
            raise IncusError(404, "Instance not found") from None

    def _slot(self, instance: Json) -> Slot:
        return self.slots[instance["slot"]]

    @staticmethod
    def _shown(instance: Json) -> Json:
        return {k: v for k, v in instance.items() if k != "slot"}

    def _places(self, name: str) -> tuple[Path, Path]:
        """The two folders that the app uses for the machine ``name``."""
        return self._root / "channels" / name, self._root / "meta" / name

    def _adopt(self, name: str, slot: Slot) -> None:
        """Connect the folders of the app with the container. The app waits for
        the answer, so nothing else uses the folders now."""
        channel, meta = self._places(name)
        for folder, place in ((channel, slot.ipc), (meta, slot.run)):
            empty(place)
            if folder.is_symlink():
                folder.unlink()
            elif folder.exists():
                shutil.copytree(folder, place, symlinks=True, dirs_exist_ok=True)
                shutil.rmtree(folder)
            folder.symlink_to(place)
        slot.ipc.chmod(0o700)
        slot.run.chmod(0o755)

    def _release(self, name: str, slot: Slot) -> None:
        """Give the app two empty folders, which it then removes itself."""
        for folder, place in zip(self._places(name), (slot.ipc, slot.run), strict=True):
            if folder.is_symlink():
                folder.unlink()
                folder.mkdir(mode=0o700)
            empty(place)

    async def _again(self, name: str) -> None:
        """A container connected: it can be a new one, so tell it the state."""
        for instance in self.instances.values():
            if instance["slot"] == name and instance["status"] == "Running":
                await self._slot(instance).order("start")
                await self._sync_ports(instance)

    async def _event(self, action: str, name: str) -> None:
        message = {
            "type": "lifecycle",
            "timestamp": now(),
            "project": "default",
            "metadata": {
                "action": action,
                "source": f"/1.0/instances/{name}",
                "requestor": {"protocol": "unix", "username": "root"},
            },
        }
        for one in list(self._events):
            with contextlib.suppress(OSError):
                await one.send_json(message)

    # --------------------------------------------------------------- ports

    async def _sync_ports(self, instance: Json) -> None:
        """Make the sockets of the port devices, only while the machine runs."""
        name = instance["name"]
        prefix = f"unix:{self._places(name)[0]}/"
        wanted: dict[str, int] = {}
        if instance["status"] == "Running":
            for device in instance["devices"].values():
                if device.get("bind") != "host":
                    continue
                listen, connect = device["listen"], device["connect"]
                file = listen.removeprefix(prefix)
                if not listen.startswith(prefix) or "/" in file:
                    raise IncusError(400, f"not a socket of this machine: {listen}")
                wanted[file] = int(connect.rpartition(":")[2])
        for key in [k for k in self._ports if k[0] == name]:
            self._ports.pop(key).close()
            (self._slot(instance).ipc / key[1]).unlink(missing_ok=True)
        for file, port in wanted.items():
            path = self._slot(instance).ipc / file
            path.unlink(missing_ok=True)
            self._ports[name, file] = await asyncio.start_unix_server(
                self._port(self._slot(instance), port), str(path)
            )

    @staticmethod
    def _port(
        slot: Slot, port: int
    ) -> Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]:
        async def connected(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                _, stream, _ = await slot.stream("connect", port=port)
            except (IncusError, TimeoutError) as err:
                LOG.info("port %d of slot %s: %s", port, slot.name, err)
                writer.close()
                return
            try:
                await asyncio.gather(
                    pump(reader, stream.writer), pump(stream.reader, writer)
                )
            finally:
                stream.writer.close()
                writer.close()

        return connected

    # ------------------------------------------------------ the server itself

    async def server(self, _request: web.Request) -> Any:
        return {"api_extensions": EXTENSIONS, "auth": "trusted", "api_version": "1.0"}

    async def project(self, request: web.Request) -> Any:
        if request.match_info["name"] != "default":
            raise IncusError(404, "Project not found")
        return {"name": "default", "config": {}}

    async def pool(self, request: web.Request) -> Any:
        if request.match_info["name"] != POOL:
            raise IncusError(404, "Storage pool not found")
        # The app takes only btrfs. It reads the disk use from the pool folder,
        # which is not there: the health page says that it cannot read it.
        return {"name": POOL, "driver": "btrfs", "config": {}}

    async def networks(self, _request: web.Request) -> Any:
        return [{"name": "playground", "managed": False}]

    async def network(self, _request: web.Request) -> Any:
        """The network of the containers. The egress proxy of the app keeps the
        machines away from it, as from the network of a real host."""
        return {"addresses": own_networks()}

    async def metrics(self, _request: web.Request) -> web.Response:
        return web.Response(text="")

    async def events(self, request: web.Request) -> web.WebSocketResponse:
        one = web.WebSocketResponse(heartbeat=30)
        await one.prepare(request)
        self._events.add(one)
        try:
            async for _ in one:
                pass
        finally:
            self._events.discard(one)
        return one

    # ----------------------------------------------------------- instances

    async def list_instances(self, _request: web.Request) -> Any:
        return [self._shown(i) for i in self.instances.values()]

    async def get_instance(self, request: web.Request) -> web.Response:
        instance = self._shown(self._instance(request))
        response = answered(instance)
        response.headers["ETag"] = etag(instance)
        return response

    async def create(self, request: web.Request) -> Any:
        body = await request.json()
        name, image = body["name"], body["source"]["fingerprint"]
        async with self._lock:
            if name in self.instances:
                raise IncusError(409, f"Instance {name!r} already exists")
            if image not in self.images:
                raise IncusError(404, "Image not found")
            used = {i["slot"] for i in self.instances.values()}
            free = [s for s in self.slots.values() if s.name not in used]
            if not free:
                raise IncusError(
                    507,
                    f"the playground has {len(self.slots)} machines, and each one has"
                    " an agent. Delete an agent first",
                )
            slot = next((s for s in free if s.ready), None)
            if slot is None:
                raise IncusError(503, "no container of a machine is ready yet")
            await asyncio.to_thread(self._adopt, name, slot)
            self.instances[name] = {
                "name": name,
                "slot": slot.name,
                "type": "container",
                "project": "default",
                "architecture": "x86_64",
                "description": "",
                "ephemeral": False,
                "stateful": False,
                "profiles": [],
                "config": {
                    **body["config"],
                    "volatile.base_image": image,
                    "volatile.idmap.base": body["config"]["security.idmap.base"],
                },
                "devices": body["devices"],
                "status": "Stopped",
                "status_code": STOPPED,
                "created_at": now(),
                "last_used_at": "1970-01-01T00:00:00Z",
            }
            self._save()
        LOG.info("machine %s got slot %s", name, slot.name)
        await self._event("instance-created", name)

    async def patch(self, request: web.Request) -> Any:
        instance, body = self._instance(request), await request.json()
        instance["config"].update(body.get("config") or {})
        instance["devices"].update(body.get("devices") or {})
        await self._changed(instance)

    async def put(self, request: web.Request) -> Any:
        instance, body = self._instance(request), await request.json()
        if "restore" in body:
            raise missing("versions")
        match = request.headers.get("If-Match")
        if match is not None and match != etag(self._shown(instance)):
            raise IncusError(412, "Precondition failed")
        instance["config"], instance["devices"] = body["config"], body["devices"]
        await self._changed(instance)

    async def _changed(self, instance: Json) -> None:
        self._save()
        await self._sync_ports(instance)

    async def delete(self, request: web.Request) -> Any:
        instance = self._instance(request)
        if instance["status"] == "Running":
            raise IncusError(400, "The instance is currently running, stop it first")
        name, slot = instance["name"], self._slot(instance)
        await slot.renew()
        async with self._lock:
            await asyncio.to_thread(self._release, name, slot)
            del self.instances[name]
            self._save()
        await self._event("instance-deleted", name)

    async def get_state(self, request: web.Request) -> Any:
        instance = self._instance(request)
        return {"status": instance["status"], "status_code": instance["status_code"]}

    async def put_state(self, request: web.Request) -> Any:
        instance, body = self._instance(request), await request.json()
        action, name = body["action"], instance["name"]
        running = instance["status"] == "Running"
        if action == "start" and running:
            raise IncusError(400, "The instance is already running")
        if action == "stop" and not running:
            raise IncusError(400, "The instance is already stopped")
        slot = self._slot(instance)
        if action in {"stop", "restart"} and running:
            await slot.order("stop")
            instance.update(status="Stopped", status_code=STOPPED)
            await self._changed(instance)
            if action == "stop":
                await self._event("instance-shutdown", name)
                return
        await slot.order("start")
        instance.update(status="Running", status_code=RUNNING, last_used_at=now())
        await self._changed(instance)
        await self._event(f"instance-{action}ed", name)

    # ------------------------------------------------------ what is not there

    async def list_snapshots(self, request: web.Request) -> Any:
        self._instance(request)
        return []

    async def take_snapshot(self, request: web.Request) -> Any:
        """The app saves a version by itself before a change of the definition and
        once a day. It only logs an error of these, with a traceback for each change.
        So they get an answer with no error, and the list stays empty: a person
        never sees a version that cannot come back. A version that a person or an
        agent wants gets the error."""
        self._instance(request)
        name = str((await request.json()).get("name"))
        if not name.startswith(AUTOMATIC):
            raise missing("versions")
        LOG.info("kept nothing for the automatic version %s", name)
        return None

    async def no_version(self, _request: web.Request) -> Any:
        raise missing("versions")

    async def no_files(self, _request: web.Request) -> Any:
        raise missing("file view")  # noqa: TRY003 - the name of a part

    # ------------------------------------------------------------ commands

    async def start_exec(self, request: web.Request) -> web.Response:
        instance, body = self._instance(request), await request.json()
        if instance["status"] != "Running":
            raise IncusError(400, "The instance is not running")
        names = ("control", "0") if body.get("interactive") else ("control", *"012")
        found = Exec(
            self._slot(instance), body, {n: secrets.token_hex(16) for n in names}
        )
        ident = secrets.token_hex(16)
        self._execs[ident] = found
        self._task(self._run_exec(ident, found))
        path = f"/1.0/operations/{ident}"
        return web.json_response(
            {
                "type": "async",
                "status": "Operation created",
                "status_code": 100,
                "operation": path,
                "metadata": {
                    "id": ident,
                    "status": "Running",
                    "status_code": RUNNING,
                    "metadata": {"fds": found.secrets},
                },
            },
            status=202,
        )

    async def _run_exec(self, ident: str, found: Exec) -> None:
        await found.run()
        await asyncio.sleep(ORDER_SECONDS)  # the app reads the result
        self._execs.pop(ident, None)

    def _exec(self, request: web.Request) -> Exec:
        try:
            return self._execs[request.match_info["id"]]
        except KeyError:
            raise IncusError(404, "Operation not found") from None

    async def exec_socket(self, request: web.Request) -> web.WebSocketResponse:
        found = self._exec(request)
        secret = request.query.get("secret", "")
        name = next((n for n, s in found.secrets.items() if s == secret), None)
        if name is None:
            raise IncusError(403, "not a secret of this operation")
        one = web.WebSocketResponse()
        await one.prepare(request)
        found.sockets[name] = one
        if len(found.sockets) == len(found.secrets):
            found.all_open.set()
        async for message in one:
            if message.type in {WSMsgType.TEXT, WSMsgType.BINARY}:
                with contextlib.suppress(IncusError, OSError):
                    await found.message(name, message.data)
        return one

    async def wait_operation(self, request: web.Request) -> Any:
        found = self._exec(request)
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(float(request.query.get("timeout", 60))):
                await found.done.wait()
        if not found.done.is_set():
            return {"status": "Running", "status_code": RUNNING}
        if found.error:
            return {"status": "Failure", "status_code": 400, "err": found.error}
        result = {"return": found.code}
        return {"status": "Success", "status_code": 200, "metadata": result}

    # -------------------------------------------------------------- images

    async def import_image(self, request: web.Request) -> Any:
        """Keep the facts of the image. The containers have their files already."""
        whole, metadata = hashlib.sha256(), b""
        async for part in await request.multipart():
            if not isinstance(part, BodyPartReader):
                raise IncusError(400, "not an image")
            while chunk := await part.read_chunk(1024 * 1024):
                whole.update(chunk)
                if part.name == "metadata":
                    metadata += chunk
        fingerprint = whole.hexdigest()
        if fingerprint != request.headers.get("X-Incus-fingerprint"):
            raise IncusError(400, "The fingerprint of the image is another one")
        with tarfile.open(fileobj=io.BytesIO(metadata)) as tar:
            file = tar.extractfile("metadata.yaml")
            properties = json.load(file)["properties"] if file is not None else {}
        self.images[fingerprint] = {
            "fingerprint": fingerprint,
            "aliases": [],
            "properties": properties,
        }
        self._save()

    async def get_image(self, request: web.Request) -> Any:
        try:
            return self.images[request.match_info["fingerprint"]]
        except KeyError:
            raise IncusError(404, "Image not found") from None

    async def delete_image(self, request: web.Request) -> Any:
        self.images.pop(request.match_info["fingerprint"], None)
        self._save()

    # -------------------------------------------------------- the two servers

    def api(self) -> web.Application:
        """The API of Incus."""
        app = web.Application(middlewares=[envelope])
        one = "/1.0/instances/{name}"
        add = app.router.add_route
        add("GET", "/1.0", self.server)
        add("GET", "/1.0/projects/{name}", self.project)
        add("GET", "/1.0/storage-pools/{name}", self.pool)
        add("GET", "/1.0/networks", self.networks)
        add("GET", "/1.0/networks/{name}/state", self.network)
        add("GET", "/1.0/metrics", self.metrics)
        add("GET", "/1.0/events", self.events)
        add("GET", "/1.0/instances", self.list_instances)
        add("POST", "/1.0/instances", self.create)
        add("GET", one, self.get_instance)
        add("PATCH", one, self.patch)
        add("PUT", one, self.put)
        add("DELETE", one, self.delete)
        add("GET", f"{one}/state", self.get_state)
        add("PUT", f"{one}/state", self.put_state)
        add("GET", f"{one}/snapshots", self.list_snapshots)
        add("POST", f"{one}/snapshots", self.take_snapshot)
        add("DELETE", f"{one}/snapshots/{{snapshot}}", self.no_version)
        add("GET", f"{one}/sftp", self.no_files)
        add("POST", f"{one}/exec", self.start_exec)
        add("GET", "/1.0/operations/{id}/websocket", self.exec_socket)
        add("GET", "/1.0/operations/{id}/wait", self.wait_operation)
        add("POST", "/1.0/images", self.import_image)
        add("GET", "/1.0/images/{fingerprint}", self.get_image)
        add("DELETE", "/1.0/images/{fingerprint}", self.delete_image)
        return app

    def files(self) -> web.Application:
        """The image file that a new agent of the playground names. It is small and
        never starts: the files of the agent are in the containers."""

        async def image(_request: web.Request) -> web.Response:
            return web.Response(body=image_file(self._need_contract()))

        async def digest(_request: web.Request) -> web.Response:
            data = image_file(self._need_contract())
            return web.Response(text=f"{hashlib.sha256(data).hexdigest()}\n")

        app = web.Application()
        app.router.add_get(f"/{IMAGE_FILE}", image)
        app.router.add_get(f"/{IMAGE_FILE}.sha256", digest)
        return app

    def _need_contract(self) -> str:
        if not self.contract:
            raise web.HTTPServiceUnavailable(text="no container is ready yet")
        return self.contract


@web.middleware
async def envelope(
    request: web.Request, handler: Callable[[web.Request], Awaitable[Any]]
) -> web.StreamResponse:
    """The answers of Incus: the metadata of a call, or an error."""
    try:
        result = await handler(request)
    except web.HTTPNotFound:
        return failed(404, f"{request.path} is not in the playground")
    except IncusError as err:
        # The UI asks again every two seconds for a part that is not there.
        level = logging.DEBUG if err.status == NOT_THERE else logging.INFO
        LOG.log(level, "%s %s: %s", request.method, request.path, err)
        return failed(err.status, str(err))
    except TimeoutError:
        return failed(500, "the container did not answer in time")
    except OSError as err:
        LOG.warning("%s %s: %s", request.method, request.path, err)
        return failed(500, str(err))
    if isinstance(result, web.StreamResponse):
        return result
    return answered(result)


def answered(metadata: Any) -> web.Response:
    return web.json_response(
        {
            "type": "sync",
            "status": "Success",
            "status_code": 200,
            "metadata": metadata,
        }
    )


def failed(status: int, message: str) -> web.Response:
    return web.json_response(
        {"type": "error", "error": message, "error_code": status}, status=status
    )


def etag(instance: Json) -> str:
    kept = {k: instance[k] for k in ("config", "devices")}
    return hashlib.sha256(json.dumps(kept, sort_keys=True).encode()).hexdigest()


def now() -> str:
    return datetime.now(UTC).isoformat()


def empty(folder: Path) -> None:
    """Remove the content of a folder that a container mounts."""
    for path in folder.iterdir():
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()


async def pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Copy one direction, then end it."""
    with contextlib.suppress(OSError):
        while data := await reader.read(65_536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()


def own_networks() -> list[Json]:
    """The IPv4 networks of the interfaces of this container."""
    found = []
    for line in Path("/proc/net/route").read_text().splitlines()[1:]:
        fields = line.split()
        address, gateway, mask = (int(fields[n], 16) for n in (1, 2, 7))
        if gateway == 0 and mask:
            size = mask.bit_count()
            text = socket.inet_ntoa(struct.pack("<L", address))
            found.append({"family": "inet", "address": text, "netmask": str(size)})
    return found


def image_file(contract: str) -> bytes:
    """The smallest image that the check of the app takes, with the contract version
    of the real image of the agent (``/etc/hagent-image``)."""
    out = io.BytesIO()

    def add(name: str, kind: bytes, data: bytes = b"", link: str = "") -> None:
        info = tarfile.TarInfo(name)
        info.type, info.size, info.linkname = kind, len(data), link
        info.mode = 0o755
        tar.addfile(info, io.BytesIO(data))

    with tarfile.open(fileobj=out, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for name in (".", "./usr", "./usr/sbin", "./usr/lib", "./usr/lib/systemd"):
            add(name, tarfile.DIRTYPE)
        add("./sbin", tarfile.SYMTYPE, link="usr/sbin")
        add("./usr/sbin/init", tarfile.SYMTYPE, link="../lib/systemd/systemd")
        add("./usr/lib/systemd/systemd", tarfile.REGTYPE, b"\x7fELF" * 2000)
        add("./etc", tarfile.DIRTYPE)
        add("./etc/hagent-image", tarfile.REGTYPE, contract.encode())
        for name in ("./hagent", "./hagent/ipc", "./hagent/bin", "./hagent/run"):
            add(name, tarfile.DIRTYPE)
    return lzma.compress(out.getvalue(), preset=0)


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    root = Path(os.environ["PLAYGROUND_ROOT"])
    api = Path(os.environ["PLAYGROUND_INCUS_SOCKET"])
    server = Server(root, Path(os.environ["PLAYGROUND_STATE"]))
    mirror = Mirror(
        Path(os.environ["PLAYGROUND_SOURCE"]), Path(os.environ["PLAYGROUND_MIRROR"])
    )
    mirror.copy()
    copying = asyncio.create_task(mirror.run())
    listeners = [await slot.listen() for slot in server.slots.values()]
    runners = [
        web.AppRunner(app, access_log=None) for app in (server.api(), server.files())
    ]
    for runner in runners:
        await runner.setup()
    api.unlink(missing_ok=True)
    await web.UnixSite(runners[0], str(api)).start()
    # Only the network of the playground reaches this port.
    await web.TCPSite(runners[1], "0.0.0.0", 8080).start()  # noqa: S104
    LOG.info("%d machines, %d with an agent", len(listeners), len(server.instances))
    try:
        await asyncio.Event().wait()
    finally:
        copying.cancel()
        for runner in runners:
            await runner.cleanup()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
    sys.exit(0)
