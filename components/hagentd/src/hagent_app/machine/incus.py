"""A small client of the Incus REST API over the admin UNIX socket.

The client has one typed method for each call of the outer shell. Each
instance write passes the allowlist (``allowlist.py``) before a request
goes out. The client has no method for an untyped config write.

The availability check runs before the event loop work of the app, so it
uses ``probe``: a short synchronous GET on the socket.
"""

from __future__ import annotations

import asyncio
import contextlib
import http.client
import json
import socket
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from http import HTTPStatus
from ipaddress import ip_network
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import aiohttp

from hagent_app.common.egress_hosts import IPNetwork
from hagent_app.machine.allowlist import (
    BIN_DEVICE,
    FINGERPRINT,
    OLD_LAYOUT_DEVICES,
    RETIRED_DEVICES,
    RUN_DEVICE,
    SNAPSHOT_NAME,
    TERMINAL_COMMAND,
    ForbiddenConfigError,
    MachinePaths,
    check_config,
    check_create,
    check_devices,
    check_exec,
    check_patch,
    check_terminal,
    extra_device_check,
    old_layout_device,
)
from hagent_app.machine.config import MachineConfig
from hagent_app.machine.sftp import SftpClient, SftpRefusedError, connect

# The image properties that hagent writes at an import (``images.py``): the
# version of the image contract, the hash of the file, and the mark.
IMAGE_PROPERTY = "hagent.image_version"
IMAGE_SHA256 = "hagent.image_sha256"
IMAGE_MARK = "hagent.imported"
# The time limit of the upload of an image, and of its import.
IMAGE_SECONDS = 600.0
# The files that the app reads in a machine (``read_small_file``).
IMAGE_FILE = "/etc/hagent-image"
READABLE_FILES = frozenset({IMAGE_FILE})
# The error texts of a full root disk.
_DISK_FULL = (
    "disk quota exceeded",
    "no space left on device",
    "saving config file for the container failed",
)


class IncusError(RuntimeError):
    """Incus refused a request or an operation failed. ``status`` is the
    HTTP status or the error code of the operation."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message

    @property
    def not_found(self) -> bool:
        return self.status == HTTPStatus.NOT_FOUND

    @property
    def goes_on(self) -> bool:
        """True when the app stopped to wait and Incus goes on."""
        return self.status == HTTPStatus.GATEWAY_TIMEOUT

    @property
    def port_used(self) -> bool:
        """True when a program in the machine listens on the port of a proxy
        device. The text comes from the kernel (``EADDRINUSE``)."""
        return "address already in use" in self.message

    @property
    def disk_full(self) -> bool:
        """True when the error is a full root disk (spike: Incus writes
        ``backup.yaml`` into the volume on start and snapshot). On a full
        volume Incus can also give the failed write of ``backup.yaml``
        without its cause (seen on the VM with a proxy device, TASK-210.5).
        """
        message = self.message.lower()
        return any(text in message for text in _DISK_FULL)

    @property
    def busy(self) -> bool:
        """True when another operation of Incus changes the instance. After a
        failed start, Incus runs its own "stop" operation and refuses each
        write until it ends (seen on the VM, TASK-210.21). 412 tells that
        the instance changed between the read and the write."""
        return (
            self.status == HTTPStatus.PRECONDITION_FAILED
            or "instance is busy" in self.message.lower()
        )


@dataclass(frozen=True, slots=True)
class ExecResult:
    """The output of a command in a machine. ``cut``: the app stopped the
    command at the limit of the bytes. ``code`` is then ``None``."""

    output: bytes
    code: int | None
    cut: bool


# The largest message of an exec stream. Incus sends at most 32 KiB.
_EXEC_MESSAGE = 1024 * 1024
# The time for the end of a command that the app stops.
_EXEC_STOP_SECONDS = 2.0
_EXEC_CLOSE_SECONDS = 0.5
# The time that the client gives Incus to answer after the end of a wait.
WAIT_GRACE_SECONDS = 10.0
# The environment of the terminal. The login shell adds /hagent/run/env.
_TERMINAL_ENV = {
    "TERM": "xterm-256color",
    "LANG": "C.UTF-8",
    "HOME": "/root",
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
}
# The time for a shell to end after its hang-up signal.
_TERMINAL_HANGUP_SECONDS = 2.0
SIGHUP = 1
SIGKILL = 9
TERMINAL_COLUMNS = range(2, 1001)
TERMINAL_ROWS = range(2, 501)


@dataclass(frozen=True, slots=True)
class Terminal:
    """An interactive shell in a machine (TASK-258). ``data`` carries the
    bytes of the terminal in both directions: Incus gives an interactive
    command one stream only."""

    data: aiohttp.ClientWebSocketResponse
    control: aiohttp.ClientWebSocketResponse

    async def resize(self, columns: int, rows: int) -> None:
        """Change the size of the window of the terminal."""
        if columns not in TERMINAL_COLUMNS or rows not in TERMINAL_ROWS:
            msg = "the size of the terminal is out of range"
            raise ValueError(msg)
        args = {"width": str(columns), "height": str(rows)}
        await self.control.send_str(
            json.dumps({"command": "window-resize", "args": args})
        )

    async def signal(self, number: int) -> None:
        await self.control.send_str(json.dumps({"command": "signal", "signal": number}))


class IncusClient:
    """The Incus REST API of one project over a UNIX socket."""

    def __init__(self, config: MachineConfig) -> None:
        self._config = config
        self._session: aiohttp.ClientSession | None = None

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    def _http(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession(
                connector=aiohttp.UnixConnector(path=self._config.incus_socket),
                timeout=aiohttp.ClientTimeout(total=self._config.timeout_seconds),
            )
        return self._session

    def _url(self, path: str, query: Mapping[str, str] | None = None) -> str:
        params = {"project": self._config.project, **(query or {})}
        return f"http://incus{path}?{urlencode(params)}"

    async def _request(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        """Send one request. Wait for an async operation. Return the
        metadata of the response or of the operation."""
        _, result = await self._exchange(method, path, body, query, headers)
        return result

    async def _exchange(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any] | None = None,
        query: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> tuple[str | None, Any]:
        """``_request`` that also returns the ``ETag`` of the response."""
        async with self._http().request(
            method, self._url(path, query), json=body, headers=headers
        ) as response:
            data = await response.json(content_type=None)
            etag = response.headers.get("ETag")
        return etag, await self._result(response.status, data)

    async def _result(
        self, status: int, data: Any, seconds: float | None = None
    ) -> Any:
        """The metadata of an answer, or of its operation after the end."""
        if not isinstance(data, dict):
            raise IncusError(status, "Incus sent no JSON object")
        if data.get("type") == "error":
            raise IncusError(
                int(data.get("error_code") or status),
                str(data.get("error") or "unknown Incus error"),
            )
        if data.get("type") == "async":
            return await self._wait(str(data["operation"]), seconds)
        return data.get("metadata")

    async def _wait(self, operation: str, seconds: float | None = None) -> Any:
        seconds = self._config.timeout_seconds if seconds is None else seconds
        timeout = str(int(seconds))
        path = operation.split("?", 1)[0]
        # Incus answers at its time limit. The client waits a little longer, else
        # its own timeout can end the call before this answer.
        limit = aiohttp.ClientTimeout(total=seconds + WAIT_GRACE_SECONDS)
        async with self._http().get(
            self._url(f"{path}/wait", {"timeout": timeout}), timeout=limit
        ) as response:
            data = await response.json(content_type=None)
        if data.get("type") == "error":
            raise IncusError(
                int(data.get("error_code") or response.status),
                str(data.get("error") or "unknown Incus error"),
            )
        meta = data.get("metadata") or {}
        if meta.get("status") in {"Running", "Pending", "Cancelling"}:
            # The wait ended at its time limit. Incus goes on with the work.
            raise IncusError(
                int(HTTPStatus.GATEWAY_TIMEOUT),
                f"the Incus operation did not finish in {timeout} s; "
                "Incus goes on with it",
            )
        if meta.get("status") != "Success":
            raise IncusError(
                int(meta.get("status_code") or 500),
                str(meta.get("err") or "the Incus operation failed"),
            )
        return meta.get("metadata")

    # ------------------------------------------------------------ reads

    async def instances(self) -> list[dict[str, Any]]:
        """Each instance of the server in every project, with its config."""
        async with self._http().get(
            "http://incus/1.0/instances?recursion=1&all-projects=true"
        ) as response:
            data = await response.json(content_type=None)
        if data.get("type") == "error":
            raise IncusError(int(data.get("error_code") or 500), str(data["error"]))
        return list(data.get("metadata") or [])

    async def instance(self, name: str) -> dict[str, Any]:
        result = await self._request("GET", f"/1.0/instances/{quote(name)}")
        return dict(result)

    async def state(self, name: str) -> dict[str, Any]:
        result = await self._request("GET", f"/1.0/instances/{quote(name)}/state")
        return dict(result)

    async def host_networks(self) -> list[IPNetwork]:
        """The networks of each interface of the sandbox host, from its
        addresses. Only the project ``default`` lists the interfaces that Incus
        does not manage. Incus leaves the ``veth`` interfaces out."""
        project = {"project": "default"}
        found = await self._request(
            "GET", "/1.0/networks", query={**project, "recursion": "1"}
        )
        networks: set[IPNetwork] = set()
        for item in found or []:
            path = f"/1.0/networks/{quote(str(item['name']), safe='')}/state"
            try:
                state = await self._request("GET", path, query=project)
            except IncusError as err:
                if err.not_found:
                    # The interface went away after the list.
                    continue
                raise
            networks.update(
                ip_network(f"{a['address']}/{a['netmask']}", strict=False)
                for a in (state or {}).get("addresses") or []
            )
        return sorted(networks, key=str)

    async def metrics(self) -> str:
        """The metrics of the instances of the project, as text."""
        async with self._http().get(self._url("/1.0/metrics")) as response:
            if response.status != HTTPStatus.OK:
                raise IncusError(response.status, "Incus gave no metrics")
            return await response.text()

    @asynccontextmanager
    async def events(self) -> AsyncIterator[AsyncIterator[Any]]:
        """The lifecycle events of the project: each message as an object."""
        async with self._http().ws_connect(
            self._url("/1.0/events", {"type": "lifecycle"}), heartbeat=60
        ) as socket:

            async def messages() -> AsyncIterator[Any]:
                async for message in socket:
                    if message.type is aiohttp.WSMsgType.TEXT:
                        with contextlib.suppress(ValueError):
                            yield json.loads(message.data)

            yield messages()

    @asynccontextmanager
    async def files(self, name: str, paths: MachinePaths) -> AsyncIterator[SftpClient]:
        """The files of the machine of ``paths``, to read only (``sftp.py``).
        The caller checks first that the machine runs: Incus mounts the disk
        of a stopped instance for this call. The caller sets the time limit."""
        self._target(name, paths, "file read")
        target = self._url(f"/1.0/instances/{quote(name)}/sftp")
        try:
            async with connect(
                self._config.incus_socket, target.removeprefix("http://incus")
            ) as client:
                yield client
        except SftpRefusedError as err:
            raise IncusError(err.status, err.message) from err

    async def run_fixed(
        self, name: str, paths: MachinePaths, command: Sequence[str], limit: int
    ) -> ExecResult:
        """Run ``command`` in the machine and return the first ``limit`` bytes
        of its output. The allowlist takes one command only (``check_exec``).
        The caller checks first that the machine runs, and sets the time limit.

        The program can be a file that the machine changed. So the app reads a
        stream with a limit: ``record-output`` would write without a limit to
        the disk of the host."""
        self._target(name, paths, "command")
        check_exec(command)
        body = {
            "command": list(command),
            "environment": {"LC_ALL": "C.UTF-8", "PATH": "/usr/bin:/bin"},
            "wait-for-websocket": True,
            "interactive": False,
        }
        operation, secrets = await self._start_exec(name, body)

        def stream(
            fd: str,
        ) -> contextlib.AbstractAsyncContextManager[aiohttp.ClientWebSocketResponse]:
            return self._exec_stream(operation, secrets[fd])

        async with (
            stream("control") as control,
            stream("0") as stdin,
            stream("1") as stdout,
            stream("2") as stderr,
        ):
            drain = asyncio.create_task(_drop(stderr))
            done = False
            try:
                await stdin.close()
                output, cut = await _collect(stdout, limit)
                if cut:
                    return ExecResult(output, None, cut=True)
                result = await self._wait(operation)
                done = True
            finally:
                drain.cancel()
                if not done:
                    with contextlib.suppress(Exception):
                        async with asyncio.timeout(_EXEC_STOP_SECONDS):
                            await control.send_str(
                                json.dumps({"command": "signal", "signal": 9})
                            )
        code = result.get("return") if isinstance(result, dict) else None
        return ExecResult(output, code if isinstance(code, int) else None, cut=False)

    @asynccontextmanager
    async def terminal(
        self, name: str, paths: MachinePaths, columns: int, rows: int
    ) -> AsyncIterator[Terminal]:
        """Open the login shell of the operator in the machine, as root, with
        a terminal of ``columns`` x ``rows``. The allowlist takes this one
        command only (``check_terminal``). The caller checks first that the
        machine runs. At the end the shell gets a hang-up signal, and after
        ``_TERMINAL_HANGUP_SECONDS`` a kill signal: no shell outlives the
        terminal of the browser."""
        if columns not in TERMINAL_COLUMNS or rows not in TERMINAL_ROWS:
            msg = "the size of the terminal is out of range"
            raise ValueError(msg)
        self._target(name, paths, "terminal")
        check_terminal(TERMINAL_COMMAND)
        body = {
            "command": list(TERMINAL_COMMAND),
            "environment": _TERMINAL_ENV,
            "wait-for-websocket": True,
            "interactive": True,
            "width": columns,
            "height": rows,
            "user": 0,
            "group": 0,
            "cwd": "/root",
        }
        operation, secrets = await self._start_exec(name, body)
        async with (
            self._exec_stream(operation, secrets["control"]) as control,
            self._exec_stream(operation, secrets["0"]) as data,
        ):
            found = Terminal(data, control)
            try:
                yield found
            finally:
                await self._end_terminal(found, operation)

    async def _end_terminal(self, found: Terminal, operation: str) -> None:
        """Send the hang-up signal, wait a short time for the end of the
        operation, then send the kill signal."""
        with contextlib.suppress(Exception):
            async with asyncio.timeout(_EXEC_STOP_SECONDS):
                await found.signal(SIGHUP)
        try:
            async with asyncio.timeout(_TERMINAL_HANGUP_SECONDS):
                await self._ended(operation)
        except Exception:  # any fault: the kill below ends the shell
            with contextlib.suppress(Exception):
                async with asyncio.timeout(_EXEC_STOP_SECONDS):
                    await found.signal(SIGKILL)

    async def _ended(self, operation: str) -> None:
        """Wait until the operation ends. Raise if it still runs."""
        async with self._http().get(
            self._url(f"{operation}/wait", {"timeout": "1"})
        ) as response:
            data = await response.json(content_type=None)
        meta = data.get("metadata") or {}
        if meta.get("status") in {"Running", "Pending", "Cancelling"}:
            msg = "the shell still runs"
            raise IncusError(int(HTTPStatus.GATEWAY_TIMEOUT), msg)

    async def _start_exec(
        self, name: str, body: Mapping[str, Any]
    ) -> tuple[str, Mapping[str, str]]:
        """Start an exec operation. Return its path and the secrets of its
        streams."""
        async with self._http().post(
            self._url(f"/1.0/instances/{quote(name)}/exec"), json=body
        ) as response:
            data = await response.json(content_type=None)
        if data.get("type") != "async":
            raise IncusError(
                int(data.get("error_code") or response.status),
                str(data.get("error") or "unknown Incus error"),
            )
        operation = str(data["operation"]).split("?", 1)[0]
        return operation, data["metadata"]["metadata"]["fds"]

    @asynccontextmanager
    async def _exec_stream(
        self, operation: str, secret: str
    ) -> AsyncIterator[aiohttp.ClientWebSocketResponse]:
        socket = await self._http().ws_connect(
            self._url(f"{operation}/websocket", {"secret": secret}),
            max_msg_size=_EXEC_MESSAGE,
        )
        try:
            yield socket
        finally:
            # The close reads up to the answer of the other side. A program
            # that still writes must not hold it.
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(_EXEC_CLOSE_SECONDS):
                    await socket.close()

    # ----------------------------------------------------------- writes

    async def create(
        self, body: Mapping[str, Any], paths: MachinePaths, image: str
    ) -> None:
        """Create an instance from the image with the fingerprint ``image``.
        The allowlist checks the body first."""
        check_create(body, paths, self._config, image)
        await self._request("POST", "/1.0/instances", body)

    def _target(self, name: str, paths: MachinePaths, what: str) -> None:
        """Each write and each file read goes to the machine of ``paths``
        only. The app holds the admin socket, so a wrong name could reach any
        instance."""
        if name != paths.machine or not name.startswith(self._config.name_prefix):
            msg = f"the {what} target is not the machine"
            raise ValueError(msg)

    async def patch(
        self, name: str, body: Mapping[str, Any], paths: MachinePaths
    ) -> None:
        """Change config keys or devices. The allowlist checks the body
        first."""
        self._target(name, paths, "patch")
        check_patch(body, paths, self._config)
        await self._request("PATCH", f"/1.0/instances/{quote(name)}", body)

    # ----------------------------------------------------------- images

    async def own_image(self, fingerprint: str) -> bool:
        """True when Incus has the image ``fingerprint`` with the mark of
        hagent."""
        image = await self._image(fingerprint)
        return image is not None and _marked(image)

    async def _image(self, fingerprint: str) -> dict[str, Any] | None:
        try:
            found = await self._request("GET", f"/1.0/images/{_checked(fingerprint)}")
        except IncusError as err:
            if err.not_found:
                return None
            raise
        # Incus also takes the start of a fingerprint.
        image = dict(found)
        return image if image.get("fingerprint") == fingerprint else None

    async def import_image(self, metadata: bytes, path: Path, fingerprint: str) -> None:
        """Import the root file system ``path`` with the metadata tar file
        ``metadata``. Incus refuses the image when its hash is not
        ``fingerprint``. The file goes to Incus as a stream. The image gets no
        alias."""
        url = self._url("/1.0/images")
        headers = {"X-Incus-fingerprint": _checked(fingerprint)}
        limit = aiohttp.ClientTimeout(total=IMAGE_SECONDS)
        handle = await asyncio.to_thread(path.open, "rb")
        try:
            # Incus reads the two parts in this order.
            with aiohttp.MultipartWriter("form-data") as body:
                for name, content in (("metadata", metadata), ("rootfs", handle)):
                    part = body.append(
                        content, {"Content-Type": "application/octet-stream"}
                    )
                    part.set_content_disposition("form-data", name=name, filename=name)
            async with self._http().post(
                url, data=body, headers=headers, timeout=limit
            ) as response:
                data = await response.json(content_type=None)
                status = response.status
        finally:
            await asyncio.to_thread(handle.close)
        await self._result(status, data, IMAGE_SECONDS)

    async def delete_image(self, fingerprint: str) -> bool:
        """Remove the image ``fingerprint``. The client itself refuses an image
        without the mark of hagent and an image with an alias: a person uses
        such an image. False when it stays."""
        image = await self._image(fingerprint)
        if image is None:
            return True
        if not _marked(image) or image.get("aliases"):
            return False
        await self._request("DELETE", f"/1.0/images/{fingerprint}")
        return True

    async def read_small_file(
        self, name: str, paths: MachinePaths, path: str, limit: int = 4096
    ) -> bytes | None:
        """The first ``limit`` bytes of the plain file ``path`` of the machine,
        through the file API of Incus. Incus also reads the file system of a
        stopped machine. ``None`` when the path is no plain file. The machine
        controls the content: use it only as a hint about the machine itself.
        Only the fixed paths of ``READABLE_FILES``."""
        self._target(name, paths, "file read")
        if path not in READABLE_FILES:
            msg = f"the app does not read {path!r} in a machine"
            raise ForbiddenConfigError(msg)
        url = self._url(f"/1.0/instances/{quote(name)}/files", {"path": path})
        async with self._http().get(url) as response:
            if response.status == HTTPStatus.NOT_FOUND:
                return None
            if response.status != HTTPStatus.OK:
                data = await response.json(content_type=None)
                error = data if isinstance(data, dict) else {}
                raise IncusError(
                    int(error.get("error_code") or response.status),
                    str(error.get("error") or "unknown Incus error"),
                )
            if response.headers.get("X-Incus-type") != "file":
                return None
            return await response.content.read(limit)

    async def set_state(
        self,
        name: str,
        action: str,
        paths: MachinePaths,
        *,
        force: bool = False,
        wait_seconds: int = 30,
    ) -> None:
        self._target(name, paths, "state")
        if action not in {"start", "stop", "restart"}:
            msg = f"not a state action: {action!r}"
            raise ValueError(msg)
        await self._request(
            "PUT",
            f"/1.0/instances/{quote(name)}/state",
            {"action": action, "force": force, "timeout": wait_seconds},
        )

    async def delete(self, name: str, paths: MachinePaths) -> None:
        self._target(name, paths, "delete")
        await self._request("DELETE", f"/1.0/instances/{quote(name)}")

    async def remove_device(self, name: str, device: str, paths: MachinePaths) -> bool:
        """Remove one device that a patch added (``extra_device_check``), a
        device below ``/hagent`` when it stops the start (section 3.6), or a
        device of the old layout. Incus removes a device only with a PUT of
        the whole instance, so read the instance, drop the device and send
        it back with its ``ETag``. The other devices must still pass the
        allowlist; a device of the old layout stays until the move at the
        next start (``relayout``). False when the device was not there."""
        self._target(name, paths, "device removal")
        if extra_device_check(device) is None and device not in {
            *RETIRED_DEVICES,
            *OLD_LAYOUT_DEVICES,
            RUN_DEVICE,
            BIN_DEVICE,
        }:
            msg = f"the device {device!r} is not one that the outer shell removes"
            raise ForbiddenConfigError(msg)

        def drop(devices: dict[str, Any], _config: dict[str, Any]) -> bool:
            if devices.pop(device, None) is None:
                return False
            # A device of the old layout goes back only as the outer shell
            # made it.
            for old in OLD_LAYOUT_DEVICES:
                if old in devices and devices[old] != old_layout_device(old, paths):
                    msg = f"device {old!r} is not allowed"
                    raise ForbiddenConfigError(msg)
            rest = {k: v for k, v in devices.items() if k not in OLD_LAYOUT_DEVICES}
            check_devices(rest, paths)
            return True

        return await self._replace(name, drop)

    async def relayout(
        self,
        name: str,
        paths: MachinePaths,
        config: Mapping[str, str],
        devices: Mapping[str, Mapping[str, str]],
    ) -> bool:
        """Move a machine to the layout of TASK-256 in one write: set the
        keys ``config`` and the devices ``devices``, and remove the devices
        of the old layout and of removed port modes. The allowlist checks
        the keys and the whole result. The machine must be stopped: Incus
        applies ``raw.lxc`` only at a start. False when nothing changed."""
        self._target(name, paths, "layout change")
        check_config(config, paths, self._config)

        def move(found: dict[str, Any], current: dict[str, Any]) -> bool:
            before = (dict(found), dict(current))
            for key in (*OLD_LAYOUT_DEVICES, *RETIRED_DEVICES):
                found.pop(key, None)
            found.update({k: dict(v) for k, v in devices.items()})
            current.update(config)
            check_devices(found, paths)
            return (found, current) != before

        return await self._replace(name, move)

    async def _replace(
        self, name: str, step: Callable[[dict[str, Any], dict[str, Any]], bool]
    ) -> bool:
        """Read the instance, let ``step`` change its devices and its config,
        and send it back with a PUT and its ``ETag``: a write in between
        makes Incus refuse the PUT. No PUT when ``step`` returns false."""
        path = f"/1.0/instances/{quote(name)}"
        etag, data = await self._exchange("GET", path)
        devices = dict((data or {}).get("devices") or {})
        config = dict((data or {}).get("config") or {})
        if not step(devices, config):
            return False
        body = {
            key: data[key]
            for key in (
                "architecture",
                "description",
                "ephemeral",
                "profiles",
                "stateful",
            )
            if key in data
        }
        body["config"] = config
        body["devices"] = devices
        await self._request(
            "PUT", path, body, headers={"If-Match": etag} if etag else None
        )
        return True

    # -------------------------------------------------------- snapshots

    def _snapshot(self, name: str, snapshot: str, paths: MachinePaths) -> str:
        self._target(name, paths, "snapshot")
        if not SNAPSHOT_NAME.match(snapshot):
            msg = f"not a version name: {snapshot!r}"
            raise ValueError(msg)
        return f"/1.0/instances/{quote(name)}/snapshots"

    async def snapshots(self, name: str) -> list[dict[str, Any]]:
        """The snapshots of an instance with their fields (``size`` is the
        exclusive size on btrfs)."""
        result = await self._request(
            "GET",
            f"/1.0/instances/{quote(name)}/snapshots",
            query={"recursion": "1"},
        )
        return [dict(s) for s in result or []]

    async def snapshot_create(
        self, name: str, snapshot: str, paths: MachinePaths
    ) -> None:
        """Take a snapshot of the root file system. It never expires in
        Incus: the outer shell removes versions itself, so that Incus never
        removes the source of ``/mnt/broken``."""
        path = self._snapshot(name, snapshot, paths)
        await self._request("POST", path, {"name": snapshot, "stateful": False})

    async def snapshot_delete(
        self, name: str, snapshot: str, paths: MachinePaths
    ) -> None:
        path = self._snapshot(name, snapshot, paths)
        await self._request("DELETE", f"{path}/{quote(snapshot)}")

    async def snapshot_restore(
        self, name: str, snapshot: str, paths: MachinePaths
    ) -> None:
        """Restore a snapshot. Newer snapshots stay (btrfs). The restore
        also brings back the config and the devices of the snapshot."""
        self._snapshot(name, snapshot, paths)
        await self._request(
            "PUT", f"/1.0/instances/{quote(name)}", {"restore": snapshot}
        )


async def _collect(
    stream: aiohttp.ClientWebSocketResponse, limit: int
) -> tuple[bytes, bool]:
    """The bytes up to the end of the stream, or the first ``limit`` bytes and
    true. Incus ends a stream with a text message or a close."""
    parts: list[bytes] = []
    size = 0
    while True:
        message = await stream.receive()
        if message.type is not aiohttp.WSMsgType.BINARY:
            return b"".join(parts), message.type is aiohttp.WSMsgType.ERROR
        parts.append(message.data)
        size += len(message.data)
        if size > limit:
            return b"".join(parts)[:limit], True


async def _drop(stream: aiohttp.ClientWebSocketResponse) -> None:
    """Read the error output, so that the command does not wait, and keep
    nothing: it can hold text of the machine."""
    with contextlib.suppress(aiohttp.ClientError, OSError):
        while (await stream.receive()).type is aiohttp.WSMsgType.BINARY:
            pass


def _checked(fingerprint: str) -> str:
    if not FINGERPRINT.fullmatch(fingerprint):
        msg = "not a full image fingerprint"
        raise ValueError(msg)
    return fingerprint


def _marked(image: Mapping[str, Any]) -> bool:
    return (image.get("properties") or {}).get(IMAGE_MARK) == "true"


def probe(socket_path: str, path: str, timeout: float = 3.0) -> tuple[int, Any]:
    """A synchronous GET on the Incus socket. Return the HTTP status and the
    JSON body. Raise ``OSError`` when the socket does not answer."""

    class _Conn(http.client.HTTPConnection):
        def connect(self) -> None:
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect(socket_path)
            self.sock = sock

    conn = _Conn("incus", timeout=timeout)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        raw = response.read()
    finally:
        conn.close()
    try:
        return response.status, json.loads(raw)
    except ValueError as err:
        msg = "Incus sent no JSON"
        raise OSError(msg) from err
