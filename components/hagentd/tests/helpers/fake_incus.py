"""A fake Incus REST API on a UNIX socket, for the machine harness tests.

It serves the calls of the outer shell and of the availability check. It
records each request, so that a test can show that a refused write sent
no request.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import errno
import hashlib
import io
import json
import os
import socket
import tarfile
import tempfile
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

import yaml
from aiohttp import BodyPartReader, web

from helpers.images import TEST_IMAGE

# The JSON body of a request, or an empty object.
BODY: web.RequestKey[dict[str, Any]] = web.RequestKey("body", dict)

EXTENSIONS = [
    "instances",
    "instance_all_projects",
    "projects",
    "proxy",
    "proxy_unix",
    "container_disk_shift",
    "operation_wait",
]


@dataclass
class FakeIncus:
    """The state of the fake server."""

    socket: str
    requests: list[tuple[str, str, Any]] = field(default_factory=list)
    instances: dict[str, dict[str, Any]] = field(default_factory=dict)
    pools: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {
            "machines": {"driver": "btrfs", "config": {"source": "uuid"}}
        }
    )
    projects: set[str] = field(default_factory=lambda: {"default"})
    extensions: list[str] = field(default_factory=lambda: list(EXTENSIONS))
    auth: str = "trusted"
    # The number of starts that fail with a full disk.
    full_disk_starts: int = 0
    # An error of a stop that still stops the machine (a full btrfs disk).
    stop_error: str | None = None
    # The number of stops and deletes that fail and change nothing.
    failing_stops: int = 0
    failing_deletes: int = 0
    # The read of one instance fails with a server error.
    instance_error: bool = False
    # Each read of this instance waits for the event.
    slow_reads: dict[str, asyncio.Event] = field(default_factory=dict)
    # Seconds that each create takes before the instance exists (an image
    # unpack).
    create_delay: float = 0.0
    # Each create waits for this event before the instance exists, and
    # ``creating`` counts the creates that came.
    create_gate: asyncio.Event | None = None
    creating: int = 0
    # The instance list fails with a server error.
    list_error: bool = False
    # Each operation stays "Running": the wait reaches its time limit.
    pending_operations: bool = False
    _operations: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The bind=host proxy devices: a UNIX listener that forwards to a TCP
    # port on the loopback, as Incus forwards into the machine
    # (TASK-210.5). By listen path.
    forwarders: dict[str, asyncio.Server] = field(default_factory=dict)
    # The snapshots of each instance, oldest first: name, the config and
    # devices at the time of the snapshot, and the exclusive size
    # (TASK-210.7).
    snaps: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # The number of snapshots that fail with a full disk.
    full_disk_snapshots: int = 0
    # The devices that the root file system blocks, for example with a file
    # at the mount path: a start with one fails, and a hot-add fails.
    blocked_devices: set[str] = field(default_factory=set)
    # The reason that a hot-add of such a device gives.
    blocked_reason: str = "the mount path is a file"
    # The number of writes that Incus refuses after a failed start, while its
    # own "stop" operation cleans up (seen on the VM, TASK-210.21).
    busy_after_failed_start: int = 0
    _busy: int = 0
    # The config keys whose patch Incus refuses with an error 500.
    refused_config: set[str] = field(default_factory=set)
    # The number of starts that fail for a short time, as after a stop that cut
    # an SFTP session. After each one, Incus says for ``false_running`` starts
    # that the machine runs, and it has no state (seen on the VM, TASK-210.25).
    failing_starts: int = 0
    false_running: int = 0
    _false_running: int = 0
    start_requests: int = 0
    # The number of restores that fail with "In use".
    restores_in_use: int = 0
    # TASK-210.9, TASK-210.24, TASK-210.25. Incus sends its own events for the
    # calls of the API when ``events`` is true.
    events: bool = True
    listeners: list[web.WebSocketResponse] = field(default_factory=list)
    # The time of the last start by instance: each start is 1 s later.
    starts: int = 0
    # A stop waits for this event, if the test sets one.
    stop_gate: asyncio.Event | None = None
    # The fields of the live state by instance, with the status on top.
    live: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The state call fails with "Invalid PID", as in a real machine that stops.
    invalid_pid: bool = False
    metrics: str = ""
    # The host: 32 GiB of memory, 8 CPUs and a pool of 100 GiB.
    host: dict[str, Any] = field(
        default_factory=lambda: {
            "memory": {"total": 32 * 2**30, "used": 12 * 2**30},
            "cpu": {"total": 8},
        }
    )
    space: dict[str, int] = field(
        default_factory=lambda: {"total": 100 * 2**30, "used": 40 * 2**30}
    )
    # The addresses of the interfaces of the host: (address, prefix length).
    # ``None``: the interface went away after the list.
    networks: dict[str, list[tuple[str, str]] | None] = field(
        default_factory=lambda: {"lo": [("127.0.0.1", "8"), ("::1", "128")]}
    )
    # The output of a command: (chunks, the exit code). A callable chunk source
    # can have no end. ``execs`` has the bodies, ``signals`` the control texts.
    output: Callable[[list[str]], tuple[AsyncIterator[bytes], int]] | None = None
    execs: list[dict[str, Any]] = field(default_factory=list)
    signals: list[str] = field(default_factory=list)
    # TASK-258: an interactive command has one stream. The fake sends the
    # chunks of ``output``, then echoes each input. The input ``exit\r`` ends
    # the shell. A signal on the control stream ends the operation.
    terminal_input: list[bytes] = field(default_factory=list)
    # The shell takes no notice of the hang-up signal: only a kill ends it.
    hangup_ignored: bool = False
    # The shell takes no input, as a program that stopped.
    terminal_stuck: asyncio.Event | None = None
    # The images by fingerprint: the properties, the aliases and the parts of
    # the import (TASK-264.2). ``TEST_IMAGE`` is an image that a person made.
    images: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {
            TEST_IMAGE: {"properties": {}, "aliases": [{"name": "hagent-default"}]}
        }
    )
    # The error of each import, and an import that Incus ends after the wait.
    import_error: str | None = None
    late_import: bool = False

    async def lifecycle(self, name: str, action: str, *, asked: bool = False) -> None:
        """Send a lifecycle event to each listener."""
        metadata: dict[str, Any] = {
            "action": action,
            "source": f"/1.0/instances/{name}",
        }
        if asked:
            metadata["requestor"] = {"protocol": "unix", "username": "x"}
        for ws in list(self.listeners):
            with contextlib.suppress(ConnectionError):
                await ws.send_json(
                    {
                        "type": "lifecycle",
                        "timestamp": datetime.now(UTC).isoformat(),
                        "project": "default",
                        "metadata": metadata,
                    }
                )

    def started(self, name: str) -> None:
        """The machine runs, with a new start time in the form of Incus."""
        self.starts += 1
        at = datetime.now(UTC) + timedelta(microseconds=self.starts)
        self.instances[name].update(
            status="Running", last_used_at=f"{at:%Y-%m-%dT%H:%M:%S.%f}123Z"
        )

    async def forward(self, device: dict[str, Any]) -> None:
        """Serve one ``bind=host`` proxy device."""
        listen = str(device["listen"]).removeprefix("unix:")
        port = int(str(device["connect"]).rsplit(":", 1)[1])
        old = self.forwarders.pop(listen, None)
        if old is not None:
            old.close()
        with contextlib.suppress(FileNotFoundError):
            os.unlink(listen)  # noqa: PTH108

        async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
            try:
                while data := await src.read(65536):
                    dst.write(data)
                    await dst.drain()
            except ConnectionError, OSError:
                pass
            finally:
                with contextlib.suppress(Exception):
                    dst.close()

        async def handle(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                up_reader, up_writer = await asyncio.open_connection("127.0.0.1", port)
            except OSError:
                writer.close()
                return
            await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))

        self.forwarders[listen] = await asyncio.start_unix_server(handle, listen)

    def close_forwarders(self) -> None:
        for server in self.forwarders.values():
            server.close()
        self.forwarders.clear()

    def writes(self) -> list[tuple[str, str, Any]]:
        """The requests that change state."""
        return [r for r in self.requests if r[0] != "GET"]


def _sync(metadata: Any) -> web.Response:
    return web.json_response(
        {"type": "sync", "status": "Success", "status_code": 200, "metadata": metadata}
    )


def _error(status: int, message: str) -> web.Response:
    return web.json_response(
        {"type": "error", "error": message, "error_code": status}, status=status
    )


def _kept(config: Mapping[str, str]) -> dict[str, str]:
    """As Incus: a key with an empty value goes away."""
    return {key: value for key, value in config.items() if value != ""}


def _refuse_busy(fake: FakeIncus) -> web.Response | None:
    if fake._busy == 0:
        return None
    fake._busy -= 1
    return _error(
        400,
        "Failed to create instance update operation: Instance is busy running"
        ' a "stop" operation',
    )


def _app(fake: FakeIncus) -> web.Application:  # noqa: PLR0915 - one fake API
    def op(ok: bool, err: str = "", code: int = 200) -> web.Response:
        op_id = uuid.uuid4().hex
        status = "Success" if ok else "Failure"
        fake._operations[op_id] = {
            "id": op_id,
            "status": "Running" if fake.pending_operations else status,
            "status_code": code if ok else 400,
            "err": err,
            "metadata": None,
        }
        return web.json_response(
            {
                "type": "async",
                "status": "Operation created",
                "status_code": 100,
                "operation": f"/1.0/operations/{op_id}",
                "metadata": fake._operations[op_id],
            },
            status=202,
        )

    @web.middleware
    async def record(
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        # An image import takes a multipart body (TASK-264.2).
        is_json = request.can_read_body and not request.path.endswith("/images")
        body: dict[str, Any] = await request.json() if is_json else {}
        fake.requests.append((request.method, request.path, body))
        request[BODY] = body
        return await handler(request)

    async def server(_: web.Request) -> web.Response:
        return _sync(
            {
                "api_extensions": fake.extensions,
                "auth": fake.auth,
                "environment": {"server_version": "6.0.4"},
            }
        )

    async def project(request: web.Request) -> web.Response:
        if request.match_info["name"] not in fake.projects:
            return _error(404, "Project not found")
        return _sync({"name": request.match_info["name"]})

    async def pool(request: web.Request) -> web.Response:
        found = fake.pools.get(request.match_info["name"])
        return _error(404, "Storage pool not found") if found is None else _sync(found)

    async def networks(request: web.Request) -> web.Response:
        # Only the project "default" lists the interfaces of the host.
        host = request.query.get("project") == "default"
        return _sync([{"name": n, "managed": False} for n in fake.networks if host])

    async def network_state(request: web.Request) -> web.Response:
        found = fake.networks.get(request.match_info["name"])
        if found is None:
            return _error(404, "Network not found")
        return _sync(
            {
                "addresses": [
                    {
                        "family": "inet6" if ":" in address else "inet",
                        "address": address,
                        "netmask": prefix,
                        "scope": "global",
                    }
                    for address, prefix in found
                ]
            }
        )

    async def image(request: web.Request) -> web.Response:
        # As Incus: the start of a fingerprint is enough.
        start = request.match_info["fingerprint"]
        for fingerprint, found in fake.images.items():
            if fingerprint.startswith(start):
                shown = {k: v for k, v in found.items() if k != "parts"}
                return _sync({"fingerprint": fingerprint, **shown})
        return _error(404, "Image not found")

    async def delete_image(request: web.Request) -> web.Response:
        found = fake.images.pop(request.match_info["fingerprint"], None)
        return _error(404, "Image not found") if found is None else op(ok=True)

    async def import_image(request: web.Request) -> web.Response:  # noqa: PLR0911 - one for each error
        """The split import of Incus 6.0.4 (``getImgPostInfo``): the part
        ``metadata``, then the part ``rootfs``. The fingerprint is the hash of
        both, and the metadata must have an architecture and a date."""
        parts: dict[str, bytes] = {}
        async for part in await request.multipart():
            assert isinstance(part, BodyPartReader)
            parts[str(part.name)] = await part.read()
        if list(parts) != ["metadata", "rootfs"]:
            return op(ok=False, err="Invalid multipart image")
        fingerprint = hashlib.sha256(parts["metadata"] + parts["rootfs"]).hexdigest()
        if fingerprint != request.headers["X-Incus-fingerprint"]:
            return op(ok=False, err="fingerprints don't match")
        if fake.import_error is not None:
            return op(ok=False, err=fake.import_error)
        with tarfile.open(fileobj=io.BytesIO(parts["metadata"])) as tar:
            text = tar.extractfile("metadata.yaml")
            assert text is not None
            metadata = yaml.safe_load(text)
        if not metadata["creation_date"] or metadata["architecture"] != "x86_64":
            return op(ok=False, err="Missing creation date")
        if fingerprint in fake.images:
            return op(ok=False, err="Image with same fingerprint already exists")
        fake.images[fingerprint] = {
            "properties": metadata["properties"],
            "aliases": [],
            "parts": parts,
        }
        if fake.late_import:
            answer = op(ok=True)
            next(reversed(fake._operations.values()))["status"] = "Running"
            return answer
        return op(ok=True)

    async def list_instances(_: web.Request) -> web.Response:
        if fake.list_error:
            return _error(500, "Failed to fetch instances")
        return _sync(
            [
                {"name": n, "project": "default", **copy.deepcopy(i)}
                for n, i in fake.instances.items()
            ]
        )

    async def create(request: web.Request) -> web.Response:
        body = request[BODY]
        name = body["name"]
        if name in fake.instances:
            return _error(409, "Instance already exists")
        if body["source"].get("fingerprint") not in fake.images:
            return _error(404, "Image not found")
        fake.creating += 1
        if fake.create_gate is not None:
            await fake.create_gate.wait()
        if fake.create_delay:
            await asyncio.sleep(fake.create_delay)
        fake.instances[name] = {
            "config": {
                **_kept(body["config"]),
                "volatile.base_image": body["source"]["fingerprint"],
            },
            "devices": copy.deepcopy(body["devices"]),
            "profiles": list(body["profiles"]),
            "status": "Stopped",
        }
        return op(ok=True)

    def find(request: web.Request) -> dict[str, Any] | None:
        return fake.instances.get(request.match_info["name"])

    async def get_instance(request: web.Request) -> web.Response:
        if fake.instance_error:
            return _error(500, "the fake refused the read")
        if gate := fake.slow_reads.get(request.match_info["name"]):
            await gate.wait()
        found = find(request)
        if found is None:
            return _error(404, "Instance not found")
        response = _sync({"name": request.match_info["name"], **copy.deepcopy(found)})
        response.headers["ETag"] = etag(found)
        return response

    async def patch_instance(request: web.Request) -> web.Response:
        found = find(request)
        if found is None:
            return _error(404, "Instance not found")
        if (busy := _refuse_busy(fake)) is not None:
            return busy
        body = request[BODY]
        if fake.refused_config & set(body.get("config", {})):
            return _error(500, "Failed to write the config")
        blocked = fake.blocked_devices & set(body.get("devices", {}))
        if blocked and found["status"] == "Running":
            return _error(
                400, f"Failed to add device {min(blocked)!r}: {fake.blocked_reason}"
            )
        # In place: a test can hold the dict.
        found["config"].update(body.get("config", {}))
        for key in [k for k, v in found["config"].items() if v == ""]:
            del found["config"][key]
        found["devices"].update(copy.deepcopy(body.get("devices", {})))
        for device in body.get("devices", {}).values():
            if device.get("type") == "proxy" and device.get("bind") == "host":
                await fake.forward(device)
        return _sync({})

    def etag(found: dict[str, Any]) -> str:
        return str(hash(repr(sorted(found["devices"].items()))))

    def restore(request: web.Request, found: dict[str, Any]) -> web.Response:
        if found["status"] == "Running":
            return op(ok=False, err="The instance is running")
        snap = next(
            (
                x
                for x in fake.snaps.get(request.match_info["name"], [])
                if x["name"] == request[BODY]["restore"]
            ),
            None,
        )
        if snap is None:
            return op(ok=False, err="Snapshot not found")
        if fake.restores_in_use > 0:
            fake.restores_in_use -= 1
            return op(ok=False, err="In use")
        # As Incus: the restore brings back the config and the devices of
        # the snapshot. Newer snapshots stay (btrfs).
        found["config"] = copy.deepcopy(snap["config"])
        found["devices"] = copy.deepcopy(snap["devices"])
        found["restored"] = snap["name"]
        return op(ok=True)

    async def put_instance(request: web.Request) -> web.Response:
        found = find(request)
        if found is None:
            return _error(404, "Instance not found")
        body = request[BODY]
        if "restore" in body:
            return restore(request, found)
        if (busy := _refuse_busy(fake)) is not None:
            return busy
        if request.headers.get("If-Match") not in {None, etag(found)}:
            return _error(412, "ETag doesn't match")
        found["config"] = _kept(body["config"])
        found["devices"] = copy.deepcopy(body["devices"])
        found["profiles"] = list(body.get("profiles", []))
        # A removed bind=host proxy device stops its listener (TASK-210.6).
        listens = {
            str(d.get("listen", "")).removeprefix("unix:")
            for d in found["devices"].values()
        }
        for listen in [x for x in fake.forwarders if x not in listens]:
            fake.forwarders.pop(listen).close()
            with contextlib.suppress(FileNotFoundError):
                os.unlink(listen)  # noqa: PTH108
        return _sync({})

    async def list_snaps(request: web.Request) -> web.Response:
        if find(request) is None:
            return _error(404, "Instance not found")
        return _sync(fake.snaps.get(request.match_info["name"], []))

    async def create_snap(request: web.Request) -> web.Response:
        found = find(request)
        if found is None:
            return _error(404, "Instance not found")
        if fake.full_disk_snapshots > 0:
            fake.full_disk_snapshots -= 1
            return op(
                ok=False,
                err="Failed to write backup file: write backup.yaml: "
                "disk quota exceeded",
            )
        name = request[BODY]["name"]
        fake.snaps.setdefault(request.match_info["name"], []).append(
            {
                "name": name,
                "size": 16384,
                "created_at": "2026-12-09T00:00:00Z",
                "config": copy.deepcopy(found["config"]),
                "devices": copy.deepcopy(found["devices"]),
            }
        )
        return op(ok=True)

    async def delete_snap(request: web.Request) -> web.Response:
        snaps = fake.snaps.get(request.match_info["name"], [])
        name = request.match_info["snap"]
        if not any(x["name"] == name for x in snaps):
            return _error(404, "Snapshot not found")
        snaps[:] = [x for x in snaps if x["name"] != name]
        return op(ok=True)

    async def delete_instance(request: web.Request) -> web.Response:
        found = find(request)
        if found is None:
            return _error(404, "Instance not found")
        if found["status"] == "Running":
            return op(ok=False, err="The instance is running")
        if fake.failing_deletes > 0:
            fake.failing_deletes -= 1
            return op(ok=False, err="the fake refused the delete")
        del fake.instances[request.match_info["name"]]
        fake.snaps.pop(request.match_info["name"], None)
        return op(ok=True)

    async def get_state(request: web.Request) -> web.Response:
        found = find(request)
        if found is None:
            return _error(404, "Instance not found")
        if fake.invalid_pid or fake._false_running > 0:
            return _error(500, "Invalid PID '-1'")
        live = fake.live.get(request.match_info["name"], {})
        return _sync({**live, "status": found["status"]})

    async def put_state(  # noqa: PLR0911, PLR0912 - one return for each fault
        request: web.Request,
    ) -> web.Response:
        found = find(request)
        if found is None:
            return _error(404, "Instance not found")
        action = request[BODY]["action"]
        if action == "start":
            if (busy := _refuse_busy(fake)) is not None:
                return busy
            if found["status"] == "Running":
                return op(ok=False, err="The instance is already running")
            fake.start_requests += 1
            if fake._false_running > 0:
                fake._false_running -= 1
                return op(ok=False, err="The instance is already running")
            if fake.failing_starts > 0:
                fake.failing_starts -= 1
                fake._false_running = fake.false_running
                return op(ok=False, err="Failed to run: forkstart: exit status 1")
            if fake.blocked_devices & set(found["devices"]):
                fake._busy = fake.busy_after_failed_start
                return op(ok=False, err="Failed to run: forkstart: exit status 1")
            if fake.full_disk_starts > 0:
                fake.full_disk_starts -= 1
                fake._busy = fake.busy_after_failed_start
                return op(
                    ok=False,
                    err="Failed to write backup file: write backup.yaml: "
                    "disk quota exceeded",
                )
            fake.started(request.match_info["name"])
            if fake.events:
                await fake.lifecycle(
                    request.match_info["name"], "instance-started", asked=True
                )
        elif action == "stop":
            if found["status"] == "Stopped":
                return op(ok=False, err="The instance is already stopped")
            if fake.stop_gate is not None:
                await fake.stop_gate.wait()
            if fake.failing_stops > 0:
                fake.failing_stops -= 1
                return op(ok=False, err="the fake refused the stop")
            found["status"] = "Stopped"
            if fake.events:
                await fake.lifecycle(
                    request.match_info["name"], "instance-stopped", asked=True
                )
            if fake.stop_error is not None:
                return op(ok=False, err=fake.stop_error)
        return op(ok=True)

    async def wait(request: web.Request) -> web.Response:
        found = fake._operations.get(request.match_info["id"])
        if found is None:
            return _error(404, "Operation not found")
        # As Incus: the call waits while the operation runs, up to ``timeout``.
        loop = asyncio.get_running_loop()
        end = loop.time() + float(request.query.get("timeout", "0") or 0)
        while found["status"] == "Running" and loop.time() < end:  # noqa: ASYNC110 - the status is a plain field
            await asyncio.sleep(0.02)
        return _sync(found)

    async def events(request: web.Request) -> web.StreamResponse:
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        fake.listeners.append(ws)
        try:
            async for _ in ws:
                pass
        finally:
            fake.listeners.remove(ws)
        return ws

    async def host_resources(_: web.Request) -> web.Response:
        return _sync(fake.host)

    async def pool_resources(_: web.Request) -> web.Response:
        return _sync({"space": fake.space})

    async def metrics(_: web.Request) -> web.Response:
        return web.Response(text=fake.metrics)

    runs: dict[str, dict[str, Any]] = {}

    async def execute(request: web.Request) -> web.Response:
        if fake.output is None:
            return _error(400, "no command in this test")
        fake.execs.append(request[BODY])
        chunks, code = fake.output(request[BODY]["command"])
        op_id = uuid.uuid4().hex
        interactive = bool(request[BODY].get("interactive"))
        names = ("0", "control") if interactive else ("0", "1", "2", "control")
        fds = {fd: uuid.uuid4().hex for fd in names}
        fake._operations[op_id] = {
            "id": op_id,
            "status": "Running" if interactive else "Success",
            "status_code": 200,
            "err": "",
            "metadata": {"return": code},
        }
        runs[op_id] = {"fds": fds, "chunks": chunks, "interactive": interactive}
        return web.json_response(
            {
                "type": "async",
                "status_code": 100,
                "operation": f"/1.0/operations/{op_id}",
                "metadata": {"id": op_id, "metadata": {"fds": fds}},
            },
            status=202,
        )

    async def stream(request: web.Request) -> web.StreamResponse:
        run = runs[request.match_info["id"]]
        fd = next(k for k, v in run["fds"].items() if v == request.query["secret"])
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        operation = fake._operations[request.match_info["id"]]
        if run["interactive"] and fd == "0":
            with contextlib.suppress(ConnectionError):
                async for chunk in run["chunks"]:
                    await ws.send_bytes(chunk)
                async for message in ws:
                    fake.terminal_input.append(message.data)
                    if fake.terminal_stuck is not None:
                        await fake.terminal_stuck.wait()
                    if message.data == b"exit\r":
                        operation["status"] = "Success"
                        break
                    await ws.send_bytes(b"echo:" + message.data)
            await ws.close()
            return ws
        if fd == "1":
            with contextlib.suppress(ConnectionError):
                async for chunk in run["chunks"]:
                    await ws.send_bytes(chunk)
                await ws.send_str("")
        async for message in ws:
            if fd == "control":
                fake.signals.append(message.data)
                signal = json.loads(message.data).get("signal")
                if signal == 9 or (signal == 1 and not fake.hangup_ignored):
                    operation["status"] = "Success"
        return ws

    app = web.Application(middlewares=[record], client_max_size=256 * 1024 * 1024)
    app.router.add_get("/1.0/images/{fingerprint}", image)
    app.router.add_delete("/1.0/images/{fingerprint}", delete_image)
    app.router.add_post("/1.0/images", import_image)
    app.router.add_get("/1.0/events", events)
    app.router.add_get("/1.0/metrics", metrics)
    app.router.add_get("/1.0/resources", host_resources)
    app.router.add_get("/1.0/storage-pools/{pool}/resources", pool_resources)
    app.router.add_post("/1.0/instances/{name}/exec", execute)
    app.router.add_get("/1.0/operations/{id}/websocket", stream)
    app.router.add_get("/1.0", server)
    app.router.add_get("/1.0/projects/{name}", project)
    app.router.add_get("/1.0/storage-pools/{name}", pool)
    app.router.add_get("/1.0/networks", networks)
    app.router.add_get("/1.0/networks/{name}/state", network_state)
    app.router.add_get("/1.0/instances", list_instances)
    app.router.add_post("/1.0/instances", create)
    app.router.add_get("/1.0/instances/{name}", get_instance)
    app.router.add_patch("/1.0/instances/{name}", patch_instance)
    app.router.add_put("/1.0/instances/{name}", put_instance)
    app.router.add_delete("/1.0/instances/{name}", delete_instance)
    app.router.add_get("/1.0/instances/{name}/snapshots", list_snaps)
    app.router.add_post("/1.0/instances/{name}/snapshots", create_snap)
    app.router.add_delete("/1.0/instances/{name}/snapshots/{snap}", delete_snap)
    app.router.add_get("/1.0/instances/{name}/state", get_state)
    app.router.add_put("/1.0/instances/{name}/state", put_state)
    app.router.add_get("/1.0/operations/{id}/wait", wait)
    return app


@asynccontextmanager
async def short_dir() -> AsyncIterator[Path]:
    """A directory with a short path: a UNIX socket path has at most 107
    bytes, and the pytest folders are long."""
    with tempfile.TemporaryDirectory(prefix="hm-", dir="/tmp") as path:
        yield Path(path)


@asynccontextmanager
async def fake_incus(folder: Path) -> AsyncIterator[FakeIncus]:
    """Run a fake Incus API on ``folder/incus.sock``."""
    fake = FakeIncus(str(folder / "incus.sock"))
    runner = web.AppRunner(_app(fake), access_log=None, shutdown_timeout=1)
    await runner.setup()
    site = web.UnixSite(runner, fake.socket)
    await site.start()
    try:
        yield fake
    finally:
        fake.close_forwarders()
        await runner.cleanup()


@asynccontextmanager
async def reserve_origin_ports(size: int = 8) -> AsyncIterator[int]:
    """Hold the sandbox origin range until the listeners take its sockets."""
    loop = asyncio.get_running_loop()
    create_server = loop.create_server
    reserved: dict[int, socket.socket] = {}

    async def listen(
        protocol_factory: Callable[[], asyncio.BaseProtocol],
        host: Any = None,
        port: int | None = None,
        **options: Any,
    ) -> asyncio.Server:
        if host == "127.0.0.1" and isinstance(port, int):
            held = reserved.pop(port, None)
            if held is not None:
                held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                return await create_server(protocol_factory, sock=held, **options)
        return await create_server(protocol_factory, host, port, **options)

    for _ in range(50):
        with contextlib.ExitStack() as sockets:
            sock = sockets.enter_context(socket.socket())
            sock.bind(("127.0.0.1", 0))
            first = int(sock.getsockname()[1])
            if first + size - 1 > 65535:
                continue
            reserved = {first: sock}
            try:
                for port in range(first + 1, first + size):
                    sock = sockets.enter_context(socket.socket())
                    sock.bind(("127.0.0.1", port))
                    reserved[port] = sock
            except OSError as err:
                if err.errno != errno.EADDRINUSE:
                    raise
                continue

            with patch.object(loop, "create_server", listen):
                yield first
            return
    msg = "no free port range"
    raise AssertionError(msg)
