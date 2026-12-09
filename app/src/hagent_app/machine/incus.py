"""A small client of the Incus REST API over the admin UNIX socket.

The client has one typed method for each call of the outer shell. Each
instance write passes the allowlist (``allowlist.py``) before a request
goes out. The client has no method for an untyped config write.

The availability check runs before the event loop work of the app, so it
uses ``probe``: a short synchronous GET on the socket.
"""

from __future__ import annotations

import http.client
import json
import socket
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any
from urllib.parse import quote, urlencode

import aiohttp

from hagent_app.machine.allowlist import MachinePaths, check_create, check_patch
from hagent_app.machine.config import MachineConfig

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
    def disk_full(self) -> bool:
        """True when the error is a full root disk (spike: Incus writes
        ``backup.yaml`` into the volume on start and snapshot). On a full
        volume Incus can also give the failed write of ``backup.yaml``
        without its cause (seen on the VM with a proxy device, TASK-210.5).
        """
        message = self.message.lower()
        return any(text in message for text in _DISK_FULL)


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
    ) -> Any:
        """Send one request. Wait for an async operation. Return the
        metadata of the response or of the operation."""
        async with self._http().request(
            method, self._url(path, query), json=body
        ) as response:
            data = await response.json(content_type=None)
        if not isinstance(data, dict):
            raise IncusError(response.status, "Incus sent no JSON object")
        if data.get("type") == "error":
            raise IncusError(
                int(data.get("error_code") or response.status),
                str(data.get("error") or "unknown Incus error"),
            )
        if data.get("type") == "async":
            return await self._wait(str(data["operation"]))
        return data.get("metadata")

    async def _wait(self, operation: str) -> Any:
        timeout = str(int(self._config.timeout_seconds))
        path = operation.split("?", 1)[0]
        async with self._http().get(
            self._url(f"{path}/wait", {"timeout": timeout})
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

    # ----------------------------------------------------------- writes

    async def create(self, body: Mapping[str, Any], paths: MachinePaths) -> None:
        """Create an instance. The allowlist checks the body first."""
        check_create(body, paths, self._config)
        await self._request("POST", "/1.0/instances", body)

    def _target(self, name: str, paths: MachinePaths, what: str) -> None:
        """Each write goes to the machine of ``paths`` only. The app holds
        the admin socket, so a wrong name could reach any instance."""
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
