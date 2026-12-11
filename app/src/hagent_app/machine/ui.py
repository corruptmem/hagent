"""The channel service of the ports (design-machine section 5.6).

``MachineUi`` serves the channel paths ``/ports`` (reserved modes only,
``ports.py``). The scope is the agent of the channel: each method takes
the agent ID that the socket gave, never one from the request. The chat
goes through ``/messages`` and ``/inbox`` (TASK-210.16).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from hagent_app.machine import ports as port_rows
from hagent_app.machine.allowlist import PORT_MODES
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# Add or replace the proxy device of a port: (agent ID, mode, port).
type Forward = Callable[[str, str, int], Awaitable[object]]
# Forward the ports (mode, port) that the machine of an agent does not forward.
type Restore = Callable[[str, list[tuple[str, int]]], Awaitable[list[str]]]


class MachineUi:
    """The ``/ports`` service of the channel."""

    def __init__(self, db: Database, forward: Forward) -> None:
        self._db = db
        self._forward = forward
        # One lock for each agent: two declarations of one agent must not
        # both pass the checks.
        self._locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------ ports

    async def ports(self, agent_id: str) -> list[dict[str, Any]]:
        found = await self._db.run(lambda c: port_rows.list_ports(c, agent_id))
        return [p.to_json() for p in found]

    async def put_port(self, agent_id: str, name: str, body: Any) -> tuple[bool, Any]:
        """Declare a port. Return (created, the port). Raise
        ``port_rows.PortError``. The device comes first: a declaration that
        Incus refuses is not stored."""
        port = port_rows.parse(name, body)
        async with self._locks.setdefault(agent_id, asyncio.Lock()):
            created = await self._db.run(
                lambda c: port_rows.check_put(c, agent_id, port)
            )
            await self._forward(agent_id, port.mode, port.port)

            def save(conn: Any) -> None:
                with transaction(conn):
                    port_rows.save(conn, agent_id, port)

            await self._db.run(save)
        _LOG.info(
            "agent %s declared the %s port %s on %d",
            agent_id,
            port.mode,
            port.name,
            port.port,
        )
        return created, port.to_json()

    async def restore_ports(self, agent_id: str, restore: Restore) -> list[str]:
        """Forward the declared ports that are not there. The lock keeps a new
        declaration from a race with its old value."""
        async with self._locks.setdefault(agent_id, asyncio.Lock()):
            ports = [
                (str(p["mode"]), int(p["port"]))
                for p in await self.ports(agent_id)
                if p.get("mode") in PORT_MODES
            ]
            return await restore(agent_id, ports)

    async def delete_port(self, agent_id: str, name: str) -> bool:
        async with self._locks.setdefault(agent_id, asyncio.Lock()):
            return await self._db.run(lambda c: port_rows.delete(c, agent_id, name))
