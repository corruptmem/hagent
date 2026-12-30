"""The ports of a machine agent (design-machine sections 5.6, 7.3 and 8).

The agent declares each port through the channel path ``/ports``. The modes:

- ``mcp`` (TASK-210.5): the app connects to it for MCP Apps views.
- ``ui`` and ``api`` (TASK-210.6): the operator reaches them on the sandbox
  origin of the agent (``port_proxy.py``). A linked peer calls an ``api`` port
  through its channel only when the declaration has ``peers: true``
  (``apis.py``, TASK-268.4).
- ``a2a`` (TASK-210.6): other agents call it through their channel
  (``a2a.py``).
- ``webhook`` (TASK-210.6): outside services call it on the main HTTP port,
  only after an opt-in of the operator (``hooks.py``).

The mode ``agui`` of the first spec is removed (TASK-210.16): a declaration
of it gets ``bad_request``.

A machine has at most one port of the modes ``mcp`` and ``a2a``, and any
number of the other modes, to at most 16 ports. For each declared port the
outer shell adds one Incus proxy device with ``bind=host``. It listens on a
UNIX socket in the host directory of the machine and connects to
``tcp:127.0.0.1:<port>`` in the machine. The app connects to that socket. No
port of the machine listens on a host network address. A delete removes the
declaration and the device.

A webhook port also has an opt-in row. The row keeps the port, the methods
and the path prefix that the operator saw. A declaration that differs from
the row waits for a new decision (``waiting_opt_in``).
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from hagent_app.machine.allowlist import (
    NAMED_PORT_MODES,
    PORT_MODES,
    port_device_name,
    port_key,
    port_socket_name,
)
from hagent_app.machine.hook_secrets import HookSecret

# A port name has 1 to 32 characters [a-z0-9-] (section 8).
NAME = re.compile(r"[a-z0-9-]{1,32}")
MIN_PORT = 1024
MAX_PORT = 65535
# The channel and the egress proxy use these ports in the machine.
RESERVED_PORTS = frozenset({3128, 3180})
MAX_PORTS = 16
# The sandbox origin serves its own page at this path.
RESERVED_NAMES = frozenset({"view-proxy"})
MAX_TITLE = 120
MAX_PATH = 256
# The modes that the outer shell forwards.
INBOUND_MODES = PORT_MODES
# The mode of the first spec that ADR 2026-12-10 removed.
REMOVED_MODES = frozenset({"agui"})
# The methods of a webhook port, and the default.
WEBHOOK_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
DEFAULT_WEBHOOK_METHODS = ("POST",)
# One segment of a clean path: no "." or ".." and no percent sign, so the
# prefix check of a webhook call compares plain text.
_SEGMENT = re.compile(r"[A-Za-z0-9._~!$&'()*+,;=:@-]+")
# The states of a port (section 5.6).
ACTIVE = "active"
WAITING = "waiting_opt_in"
REFUSED = "refused"


class PortError(ValueError):
    """A declaration that the channel refuses. ``code`` is a code of
    design-machine section 4.2."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Port:
    """One declared port."""

    name: str
    mode: str
    port: int
    title: str | None
    path: str
    # The methods of a webhook port; empty for the other modes.
    methods: tuple[str, ...] = ()
    # An ``api`` port that linked peers can call (TASK-268.4).
    peers: bool = False

    @property
    def key(self) -> str:
        """The key of the device and of the socket of the port."""
        return port_key(self.mode, self.name)

    def to_json(self, state: str = ACTIVE, url: str | None = None) -> dict[str, Any]:
        """The ``<port>`` object of section 5.6."""
        out: dict[str, Any] = {
            "name": self.name,
            "mode": self.mode,
            "port": self.port,
            "title": self.title,
            "path": self.path,
            "state": state,
            "url": url,
        }
        if self.mode == "webhook":
            out["methods"] = list(self.methods)
        if self.mode == "api":
            out["peers"] = self.peers
        return out


@dataclass(frozen=True, slots=True)
class OptIn:
    """The decision of the operator on one webhook port, with the declaration
    that the operator saw."""

    port: int
    methods: tuple[str, ...]
    path: str
    open: bool
    decided_at: str
    # A call needs it (TASK-293.17). It stays when the declaration changes.
    secret: HookSecret | None = None

    def matches(self, port: Port) -> bool:
        return (
            self.port == port.port
            and self.methods == port.methods
            and self.path == port.path
        )


def state_of(port: Port, opt_in: OptIn | None) -> str:
    """The state of a port: a webhook port is active only when the operator
    turned on this declaration."""
    if port.mode != "webhook":
        return ACTIVE
    if opt_in is None or not opt_in.matches(port):
        return WAITING
    return ACTIVE if opt_in.open else REFUSED


def socket_name(key: str) -> str:
    """The file name of the host socket of the port with ``key``."""
    return port_socket_name(key)


def device_name(key: str) -> str:
    """The name of the Incus proxy device of the port with ``key``."""
    return port_device_name(key)


def clean_path(path: object) -> bool:
    """True for an absolute path of clean segments: no ``.`` or ``..``, no
    empty segment except a trailing ``/``, no percent sign, no query."""
    if not isinstance(path, str) or not path.startswith("/") or len(path) > MAX_PATH:
        return False
    parts = path[1:].split("/")
    if parts[-1] == "":
        parts = parts[:-1]
    return all(_SEGMENT.fullmatch(p) and p not in {".", ".."} for p in parts)


def _methods(mode: str, body: Mapping[str, Any]) -> tuple[str, ...]:
    if mode != "webhook":
        if "methods" in body:
            raise PortError("bad_request", "only a webhook port has methods")
        return ()
    value = body.get("methods", list(DEFAULT_WEBHOOK_METHODS))
    if (
        not isinstance(value, list)
        or not value
        or any(m not in WEBHOOK_METHODS for m in value)
    ):
        msg = f"methods must be a list of: {', '.join(WEBHOOK_METHODS)}"
        raise PortError("bad_request", msg)
    return tuple(m for m in WEBHOOK_METHODS if m in value)


def _peers(mode: str, body: Mapping[str, Any]) -> bool:
    if mode != "api":
        if "peers" in body:
            raise PortError("bad_request", "only an api port has peers")
        return False
    value = body.get("peers", False)
    if not isinstance(value, bool):
        raise PortError("bad_request", "peers must be true or false")
    return value


def parse(name: str, body: Any) -> Port:
    """Check one declaration. Raise ``PortError``."""
    if not NAME.fullmatch(name) or name in RESERVED_NAMES:
        msg = (
            "a port name has 1 to 32 characters a-z, 0-9 and '-', and is not"
            " 'view-proxy'"
        )
        raise PortError("bad_request", msg)
    if not isinstance(body, Mapping):
        raise PortError("bad_request", "the body must be a JSON object")
    extra = set(body) - {"port", "mode", "title", "path", "methods", "peers"}
    if extra:
        msg = f"unknown fields: {', '.join(sorted(extra))}"
        raise PortError("bad_request", msg)
    mode = body.get("mode")
    if not isinstance(mode, str):
        msg = f"mode must be one of: {', '.join(INBOUND_MODES)}"
        raise PortError("bad_request", msg)
    if mode in REMOVED_MODES:
        msg = (
            f"the port mode {mode!r} is removed: the agent reads its chat and"
            " invocations from /inbox"
        )
        raise PortError("bad_request", msg)
    if mode not in INBOUND_MODES:
        modes = ", ".join(INBOUND_MODES)
        raise PortError("bad_request", f"mode must be one of: {modes}")
    port = body.get("port")
    if (
        not isinstance(port, int)
        or isinstance(port, bool)
        or not MIN_PORT <= port <= MAX_PORT
        or port in RESERVED_PORTS
    ):
        msg = f"port must be {MIN_PORT} to {MAX_PORT}, and not 3128 or 3180"
        raise PortError("bad_request", msg)
    title = body.get("title")
    if title is not None and (not isinstance(title, str) or len(title) > MAX_TITLE):
        msg = f"title must be text of at most {MAX_TITLE} characters"
        raise PortError("bad_request", msg)
    path = body.get("path", "/")
    if not clean_path(path):
        msg = (
            f"path must be an absolute path of at most {MAX_PATH} characters,"
            " with no '.' or '..' segment, no '//', no '%', no query"
        )
        raise PortError("bad_request", msg)
    return Port(name, mode, port, title, path, _methods(mode, body), _peers(mode, body))


def _row(row: sqlite3.Row) -> Port:
    methods = row["methods"]
    return Port(
        row["name"],
        row["mode"],
        row["port"],
        row["title"],
        row["path"] or "/",
        tuple(json.loads(methods)) if methods else (),
        bool(row["peers"]),
    )


def list_ports(conn: sqlite3.Connection, agent_id: str) -> list[Port]:
    """The ports of the agent, by name."""
    return [
        _row(r)
        for r in conn.execute(
            "SELECT * FROM machine_ports WHERE agent_id = ? ORDER BY name",
            (agent_id,),
        )
    ]


def port_of(conn: sqlite3.Connection, agent_id: str, mode: str) -> Port | None:
    """The port of a mode of which a machine has one (``mcp``, ``a2a``), or
    ``None``."""
    row = conn.execute(
        "SELECT * FROM machine_ports WHERE agent_id = ? AND mode = ?",
        (agent_id, mode),
    ).fetchone()
    return None if row is None else _row(row)


def named(conn: sqlite3.Connection, agent_id: str, name: str) -> Port | None:
    """The port with ``name``, or ``None``."""
    row = conn.execute(
        "SELECT * FROM machine_ports WHERE agent_id = ? AND name = ?",
        (agent_id, name),
    ).fetchone()
    return None if row is None else _row(row)


def check_put(conn: sqlite3.Connection, agent_id: str, port: Port) -> bool:
    """Check ``port`` against the ports of the agent. Return True when the
    name is new. Raise ``PortError``."""
    ports = list_ports(conn, agent_id)
    same = next((p for p in ports if p.name == port.name), None)
    other = next(
        (
            p
            for p in ports
            if p.mode == port.mode
            and p.name != port.name
            and port.mode not in NAMED_PORT_MODES
        ),
        None,
    )
    if other is not None:
        msg = f"the port {other.name!r} has the mode {port.mode!r} already"
        raise PortError("bad_request", msg)
    if same is None and len(ports) >= MAX_PORTS:
        raise PortError("rate_limited", f"a machine has at most {MAX_PORTS} ports")
    return same is None


def save(conn: sqlite3.Connection, agent_id: str, port: Port) -> None:
    """Insert or replace the declaration. A port of another mode than
    ``webhook`` has no opt-in."""
    now = datetime.now(UTC).isoformat()
    methods = json.dumps(list(port.methods)) if port.mode == "webhook" else None
    conn.execute(
        "INSERT INTO machine_ports (agent_id, name, mode, port, title, path,"
        " methods, peers, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (agent_id, name) DO UPDATE SET mode = excluded.mode,"
        " port = excluded.port, title = excluded.title, path = excluded.path,"
        " methods = excluded.methods, peers = excluded.peers,"
        " updated_at = excluded.updated_at",
        (
            agent_id,
            port.name,
            port.mode,
            port.port,
            port.title,
            port.path,
            methods,
            int(port.peers),
            now,
            now,
        ),
    )
    if port.mode != "webhook":
        # A port that leaves the mode ``webhook`` loses its opt-in. A later
        # ``webhook`` declaration needs a new decision, also when it is the
        # same as before.
        conn.execute(
            "DELETE FROM machine_port_optins WHERE agent_id = ? AND name = ?",
            (agent_id, port.name),
        )


def delete(conn: sqlite3.Connection, agent_id: str, name: str) -> bool:
    """Remove the declaration and its opt-in. False when there was none."""
    cur = conn.execute(
        "DELETE FROM machine_ports WHERE agent_id = ? AND name = ?", (agent_id, name)
    )
    conn.execute(
        "DELETE FROM machine_port_optins WHERE agent_id = ? AND name = ?",
        (agent_id, name),
    )
    return cur.rowcount > 0


# ----------------------------------------------------------- opt-in


def opt_ins(conn: sqlite3.Connection, agent_id: str) -> dict[str, OptIn]:
    """The opt-in rows of the agent, by port name."""
    return {
        str(r["name"]): OptIn(
            int(r["port"]),
            tuple(json.loads(r["methods"])),
            str(r["path"]),
            bool(r["open"]),
            str(r["decided_at"]),
            None
            if r["secret_way"] is None
            else HookSecret(r["secret_way"], r["secret_header"], r["secret_key"]),
        )
        for r in conn.execute(
            "SELECT * FROM machine_port_optins WHERE agent_id = ?", (agent_id,)
        )
    }


def decide(
    conn: sqlite3.Connection,
    agent_id: str,
    port: Port,
    *,
    open_port: bool,
    secret: HookSecret | None = None,
) -> OptIn:
    """Store the decision of the operator on the declaration ``port``. ``secret`` is
    the whole secret of the port from now on."""
    now = datetime.now(UTC).isoformat()
    parts = (
        (None, None, None)
        if secret is None
        else (secret.way, secret.header, secret.key)
    )
    conn.execute(
        "INSERT INTO machine_port_optins (agent_id, name, port, methods, path,"
        " open, decided_at, secret_way, secret_header, secret_key)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (agent_id, name) DO UPDATE SET port = excluded.port,"
        " methods = excluded.methods, path = excluded.path, open = excluded.open,"
        " decided_at = excluded.decided_at, secret_way = excluded.secret_way,"
        " secret_header = excluded.secret_header, secret_key = excluded.secret_key",
        (
            agent_id,
            port.name,
            port.port,
            json.dumps(list(port.methods)),
            port.path,
            int(open_port),
            now,
            *parts,
        ),
    )
    return OptIn(port.port, port.methods, port.path, open_port, now, secret)
