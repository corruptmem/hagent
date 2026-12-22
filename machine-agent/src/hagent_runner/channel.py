"""HTTP calls to the machine channel over its UNIX socket (section 3.1).

The runner uses the standard library only, because a child runs in the
Python 3.14 environment of a repository. That environment has no
``httpx2``. ``Http`` is the interface of a channel: the tests give a fake.
"""

from __future__ import annotations

import http.client
import json
import os
import socket
from typing import Any, Protocol
from urllib.parse import urlencode

SOCKET_ENV = "HAGENT_SOCKET"
DEFAULT_SOCKET = "/hagent/ipc/hagent.sock"
# The socket of the layout before TASK-256. A machine of an older image uses
# it until its next start. Remove it when no machine has the old layout.
OLD_SOCKET = "/run/hagent/hagent.sock"
TIMEOUT = 75.0


class ChannelError(Exception):
    """The channel refused a call, or the call failed. ``code`` is the
    hagent code of design-machine section 4."""

    def __init__(self, code: str, message: str, status: int = 0) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status = status


class Http(Protocol):
    """One request to the channel. Return the decoded JSON body, or ``None``
    for an empty body. Raise ``ChannelError``."""

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        query: dict[str, Any] | None = None,
        timeout: float = TIMEOUT,
    ) -> Any: ...


def socket_path() -> str:
    """The path of the channel socket: ``HAGENT_SOCKET``, else
    ``DEFAULT_SOCKET``, or ``OLD_SOCKET`` in a machine of the old layout."""
    found = os.environ.get(SOCKET_ENV)
    if found:
        return found
    if not os.path.exists(DEFAULT_SOCKET) and os.path.exists(OLD_SOCKET):  # noqa: PTH110
        return OLD_SOCKET
    return DEFAULT_SOCKET


class _Connection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float) -> None:
        super().__init__("hagent", timeout=timeout)
        self._path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


def error_of(status: int, data: Any, text: str) -> ChannelError:
    """The error of a refused request. The hagent shape is
    ``{"error": {"code", "message"}}``. The HA REST shape is
    ``{"message", "code"}``."""
    if isinstance(data, dict):
        inner = data.get("error")
        if isinstance(inner, dict) and inner.get("code"):
            return ChannelError(
                str(inner["code"]), str(inner.get("message", "")), status
            )
        if data.get("code"):
            return ChannelError(str(data["code"]), str(data.get("message", "")), status)
    code = "not_found" if status == 404 else "upstream_error"  # noqa: PLR2004
    return ChannelError(code, f"HTTP {status}: {text[:300]}", status)


class SocketHttp:
    """The channel over its UNIX socket. One connection for each request."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path or socket_path()

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        query: dict[str, Any] | None = None,
        timeout: float = TIMEOUT,
    ) -> Any:
        target = path
        if query:
            target += "?" + urlencode(query, doseq=True)
        headers = {}
        payload = None
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
            headers["Content-Type"] = "application/json"
        conn = _Connection(self.path, timeout)
        try:
            conn.request(method, target, body=payload, headers=headers)
            response = conn.getresponse()
            raw = response.read()
        except OSError as err:
            raise ChannelError("no_channel", f"the channel failed: {err}") from err
        finally:
            conn.close()
        text = raw.decode("utf-8", "replace")
        data: Any = None
        if raw:
            try:
                data = json.loads(text)
            except ValueError:
                data = None
        if response.status >= 400:  # noqa: PLR2004
            raise error_of(response.status, data, text)
        return data
