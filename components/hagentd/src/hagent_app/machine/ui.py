"""The channel service of the ports (design-machine section 5.6).

``MachineUi`` serves the channel paths ``/ports`` (``ports.py``). The scope
is the agent of the channel: each method takes the agent ID that the socket
gave, never one from the request. The chat goes through ``/messages`` and
``/inbox`` (TASK-210.16).

The device of a port comes before its row: a declaration that Incus refuses
is not stored. A delete removes the row first, so the app stops its use of
the port at once, then the device.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from hagent_app.machine import hook_secrets
from hagent_app.machine import ports as port_rows
from hagent_app.storage.database import transaction

if TYPE_CHECKING:
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# Add or replace the proxy device of a port: (agent ID, key, port).
type Forward = Callable[[str, str, int], Awaitable[object]]
# Remove the proxy device of a port: (agent ID, key).
type Unforward = Callable[[str, str], Awaitable[object]]
# Forward the ports (key, port) that the machine of an agent does not
# forward, and remove the devices of ports that the agent has no more.
type Restore = Callable[[str, list[tuple[str, int]]], Awaitable[list[str]]]
# Called after a declaration of a ui or api port: the sandbox origin of the
# agent opens its listener.
type Declared = Callable[[str], Awaitable[object]]


async def _nothing(_agent_id: str) -> None:
    return None


def _no_change(_agent_id: str) -> None:
    return None


async def _no_unforward(_agent_id: str, _key: str) -> None:
    return None


class MachineUi:
    """The ``/ports`` service of the channel."""

    def __init__(
        self,
        db: Database,
        forward: Forward,
        unforward: Unforward = _no_unforward,
        declared: Declared = _nothing,
        changed: Callable[[str], None] = _no_change,
    ) -> None:
        self._db = db
        self._forward = forward
        self._unforward = unforward
        self._declared = declared
        # Called after each change of the ports of an agent.
        self._changed = changed
        # One lock for each agent: two declarations of one agent must not
        # both pass the checks.
        self._locks: dict[str, asyncio.Lock] = {}

    # ------------------------------------------------------------ ports

    async def declared_ports(self, agent_id: str) -> list[port_rows.Port]:
        return await self._db.run(lambda c: port_rows.list_ports(c, agent_id))

    async def ports(self, agent_id: str) -> list[dict[str, Any]]:
        """The ``<port>`` objects, with the state of each. The channel does
        not know the host of the operator, so ``url`` is ``null`` here; the
        management API gives the link."""

        def read(conn: Any) -> list[dict[str, Any]]:
            found = port_rows.list_ports(conn, agent_id)
            opt_ins = port_rows.opt_ins(conn, agent_id)
            return [
                p.to_json(port_rows.state_of(p, opt_ins.get(p.name))) for p in found
            ]

        return await self._db.run(read)

    async def hook_secrets(self, agent_id: str) -> dict[str, dict[str, str]]:
        """The way and the header of the secret of each webhook port that has one, by
        port name. Only the management API calls this."""
        found = await self._db.run(lambda c: port_rows.opt_ins(c, agent_id))
        return {n: o.secret.to_json() for n, o in found.items() if o.secret is not None}

    async def put_port(self, agent_id: str, name: str, body: Any) -> tuple[bool, Any]:
        """Declare a port. Return (created, the port). Raise
        ``port_rows.PortError``. The device comes first: a declaration that
        Incus refuses is not stored."""
        port = port_rows.parse(name, body)
        async with self._locks.setdefault(agent_id, asyncio.Lock()):
            old = await self._db.run(lambda c: port_rows.named(c, agent_id, name))
            created = await self._db.run(
                lambda c: port_rows.check_put(c, agent_id, port)
            )
            await self._forward(agent_id, port.key, port.port)

            def save(conn: Any) -> dict[str, Any]:
                with transaction(conn):
                    port_rows.save(conn, agent_id, port)
                    opt_in = port_rows.opt_ins(conn, agent_id).get(port.name)
                return port.to_json(port_rows.state_of(port, opt_in))

            found = await self._db.run(save)
            if old is not None and old.key != port.key:
                await self._unforward(agent_id, old.key)
        if port.mode in {"ui", "api"}:
            await self._declared(agent_id)
        self._changed(agent_id)
        _LOG.info(
            "agent %s declared the %s port %s on %d",
            agent_id,
            port.mode,
            port.name,
            port.port,
        )
        return created, found

    async def restore_ports(self, agent_id: str, restore: Restore) -> list[str]:
        """Forward the declared ports that are not there, and remove the
        devices of ports that are gone. The lock keeps a new declaration from
        a race with its old value."""
        async with self._locks.setdefault(agent_id, asyncio.Lock()):
            ports = [(p.key, p.port) for p in await self.declared_ports(agent_id)]
            return await restore(agent_id, ports)

    async def delete_port(self, agent_id: str, name: str) -> bool:
        async with self._locks.setdefault(agent_id, asyncio.Lock()):
            old = await self._db.run(lambda c: port_rows.named(c, agent_id, name))
            if old is None:
                return False

            def drop(conn: Any) -> bool:
                with transaction(conn):
                    return port_rows.delete(conn, agent_id, name)

            found = await self._db.run(drop)
            self._changed(agent_id)
            try:
                await self._unforward(agent_id, old.key)
            except Exception:
                # The row is gone, so the app no longer uses the port. The
                # next start removes the device (``forward_missing``).
                _LOG.exception("cannot remove the device of port %s", name)
            return found

    async def decide(
        self, agent_id: str, name: str, seen: Any, *, open_port: bool
    ) -> dict[str, Any]:
        """The decision of the operator on a webhook port. ``seen`` holds the
        port, the methods and the path that the operator saw: a declaration
        that changed since then raises ``PortError`` with ``conflict``. Only
        the management API calls this; the channel has no route to it.

        The key ``secret`` of ``seen`` changes the secret (TASK-293.17): an object makes
        a new one, and ``None`` removes it. Without the key, it stays. Only the answer
        to the new one has its value."""
        new = value = None
        if isinstance(seen, dict) and seen.get("secret") is not None:
            try:
                new, value = hook_secrets.make(seen["secret"])
            except hook_secrets.SecretError as err:
                raise port_rows.PortError("bad_request", str(err)) from err
        async with self._locks.setdefault(agent_id, asyncio.Lock()):

            def run(conn: Any) -> dict[str, Any]:
                with transaction(conn):
                    port = port_rows.named(conn, agent_id, name)
                    if port is None:
                        raise port_rows.PortError("not_found", "no port with this name")
                    if port.mode != "webhook":
                        msg = "only a webhook port needs an opt-in"
                        raise port_rows.PortError("bad_request", msg)
                    if not _same(port, seen):
                        msg = "the agent changed the port; read it again"
                        raise port_rows.PortError("conflict", msg)
                    old = port_rows.opt_ins(conn, agent_id).get(name)
                    secret = new
                    if "secret" not in seen and old is not None:
                        secret = old.secret
                    opt_in = port_rows.decide(
                        conn, agent_id, port, open_port=open_port, secret=secret
                    )
                shown = None if secret is None else secret.to_json()
                if shown is not None and value is not None:
                    shown["value"] = value
                state = port_rows.state_of(port, opt_in)
                return {**port.to_json(state), "secret": shown}

            found = await self._db.run(run)
        _LOG.info(
            "the operator turned the webhook port %s of agent %s %s",
            name,
            agent_id,
            "on" if open_port else "off",
        )
        return found


def _same(port: port_rows.Port, seen: Any) -> bool:
    if not isinstance(seen, dict):
        return False
    methods = seen.get("methods")
    return (
        seen.get("port") == port.port
        and seen.get("path") == port.path
        and isinstance(methods, list)
        and sorted(methods) == sorted(port.methods)
    )
