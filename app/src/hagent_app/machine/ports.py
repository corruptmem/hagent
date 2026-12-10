"""The ports of a machine agent (design-machine sections 5.6, 7.3 and 8).

The agent declares each port through the channel path ``/ports``. This
module serves the reserved mode ``mcp`` (TASK-210.5): the app connects to
it for MCP Apps views. The chat and the invocations go through the inbox
(TASK-210.16): the mode ``agui`` of the first spec is removed, and a
declaration of it gets ``bad_request``. The other modes (``ui``, ``api``,
``a2a``, ``webhook``) come with TASK-210.6. Until then a declaration of
such a mode gets ``not_supported``.

For each declared port the outer shell adds one Incus proxy device with
``bind=host``. It listens on a UNIX socket in the host directory of the
machine and connects to ``tcp:127.0.0.1:<port>`` in the machine. The app
connects to that socket. No port of the machine listens on a host network
address. A delete removes the declaration. The device stays until the
next declaration of the same mode replaces it: it points at a port that
the app no longer uses. A removal needs a full instance replace, and the
allowlist takes no full replace.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

# A port name has 1 to 32 characters [a-z0-9-] (section 8).
NAME = re.compile(r"^[a-z0-9-]{1,32}$")
MIN_PORT = 1024
MAX_PORT = 65535
# The channel and the egress proxy use these ports in the machine.
RESERVED_PORTS = frozenset({3128, 3180})
MAX_PORTS = 16
MAX_TITLE = 120
MAX_PATH = 256
# The modes that this task serves. A machine has at most one port of each.
INBOUND_MODES = ("mcp",)
# The mode of the first spec that ADR 2026-12-10 removed.
REMOVED_MODES = frozenset({"agui"})
# The modes of TASK-210.6.
LATER_MODES = frozenset({"ui", "api", "a2a", "webhook"})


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

    def to_json(self) -> dict[str, Any]:
        """The ``<port>`` object of section 5.6. The reserved modes have no
        address for the operator."""
        return {
            "name": self.name,
            "mode": self.mode,
            "port": self.port,
            "title": self.title,
            "path": self.path,
            "state": "active",
            "url": None,
        }


def socket_name(mode: str) -> str:
    """The file name of the host socket of the port of ``mode``."""
    return f"port-{mode}.sock"


def device_name(mode: str) -> str:
    """The name of the Incus proxy device of the port of ``mode``."""
    return f"hagent-port-{mode}"


def parse(name: str, body: Any) -> Port:
    """Check one declaration. Raise ``PortError``."""
    if not NAME.match(name):
        msg = "a port name has 1 to 32 characters a-z, 0-9 and '-'"
        raise PortError("bad_request", msg)
    if not isinstance(body, Mapping):
        raise PortError("bad_request", "the body must be a JSON object")
    extra = set(body) - {"port", "mode", "title", "path"}
    if extra:
        msg = f"unknown fields: {', '.join(sorted(extra))}"
        raise PortError("bad_request", msg)
    mode = body.get("mode")
    if mode in LATER_MODES:
        msg = f"the port mode {mode!r} is not built yet (TASK-210.6)"
        raise PortError("not_supported", msg)
    if mode in REMOVED_MODES:
        msg = (
            f"the port mode {mode!r} is removed: the agent reads its chat and"
            " invocations from /inbox"
        )
        raise PortError("bad_request", msg)
    if mode not in INBOUND_MODES:
        modes = ", ".join((*INBOUND_MODES, *sorted(LATER_MODES)))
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
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or len(path) > MAX_PATH
        or any(c.isspace() or ord(c) < 0x20 for c in path)  # noqa: PLR2004
        or "?" in path
        or "#" in path
    ):
        msg = f"path must be an absolute path of at most {MAX_PATH} characters"
        raise PortError("bad_request", msg)
    return Port(name, mode, port, title, path)


def _row(row: sqlite3.Row) -> Port:
    return Port(row["name"], row["mode"], row["port"], row["title"], row["path"] or "/")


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
    """The port of ``mode``, or ``None``."""
    row = conn.execute(
        "SELECT * FROM machine_ports WHERE agent_id = ? AND mode = ?",
        (agent_id, mode),
    ).fetchone()
    return None if row is None else _row(row)


def check_put(conn: sqlite3.Connection, agent_id: str, port: Port) -> bool:
    """Check ``port`` against the ports of the agent. Return True when the
    name is new. Raise ``PortError``."""
    ports = list_ports(conn, agent_id)
    same = next((p for p in ports if p.name == port.name), None)
    other = next(
        (p for p in ports if p.mode == port.mode and p.name != port.name), None
    )
    if other is not None:
        msg = f"the port {other.name!r} has the mode {port.mode!r} already"
        raise PortError("bad_request", msg)
    if same is None and len(ports) >= MAX_PORTS:
        raise PortError("rate_limited", f"a machine has at most {MAX_PORTS} ports")
    return same is None


def save(conn: sqlite3.Connection, agent_id: str, port: Port) -> None:
    """Insert or replace the declaration."""
    now = datetime.now(UTC).isoformat()
    conn.execute(
        "INSERT INTO machine_ports (agent_id, name, mode, port, title, path,"
        " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (agent_id, name) DO UPDATE SET mode = excluded.mode,"
        " port = excluded.port, title = excluded.title, path = excluded.path,"
        " updated_at = excluded.updated_at",
        (agent_id, port.name, port.mode, port.port, port.title, port.path, now, now),
    )


def delete(conn: sqlite3.Connection, agent_id: str, name: str) -> bool:
    """Remove the declaration. False when there was none."""
    cur = conn.execute(
        "DELETE FROM machine_ports WHERE agent_id = ? AND name = ?", (agent_id, name)
    )
    return cur.rowcount > 0


def delete_all(conn: sqlite3.Connection, agent_id: str) -> None:
    """Remove each declaration and the sandbox origin of the agent."""
    conn.execute("DELETE FROM machine_ports WHERE agent_id = ?", (agent_id,))
    conn.execute("DELETE FROM machine_origins WHERE agent_id = ?", (agent_id,))
