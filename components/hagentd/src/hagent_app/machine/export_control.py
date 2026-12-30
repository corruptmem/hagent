"""The machines for ``python -m hagent_app.backup export --machines``
(TASK-293.20).

The export is a process of its own in the app container. Only the app has the lock
of an agent and writes to Incus. So the export sends the command
``machine-export`` with a JSON object through the control socket
(``hagent_app.backup.control``). ``app`` in each object names the database of the
export (``hagent_app.backup.identity``). The app refuses another one.

- ``{"do": "check"}``: is the machine harness ready.
- ``{"do": "save", "agent": ID}``: take a snapshot. The answer has its ID as
  ``version`` and the folder of its root file system. ``version`` is ``null`` for an
  agent with no machine yet. The app looks at the agent and at its machine now, under
  the lock of the agent. The export got the ID some time before.
- ``{"do": "delete", "agent": ID, "version": ID}``: remove this snapshot.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import aiohttp

from hagent_app.backup import identity
from hagent_app.harness.kinds import MACHINE
from hagent_app.machine.evidence import with_machine
from hagent_app.machine.incus import IncusError
from hagent_app.machine.lifecycle import MachineError
from hagent_app.machine.versions import VersionError, pending_reverts

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.machine.lifecycle import Machines
    from hagent_app.machine.restores import MachineRestores
    from hagent_app.machine.versions import MachineVersions
    from hagent_app.storage import Database

_LOG = logging.getLogger(__name__)

# A step of the agent can hold its lock for a long time, for example the download
# of an image. The export then goes on with the next machine.
STEP_SECONDS = 120.0


@dataclass(frozen=True, slots=True)
class ExportParts:
    reader: AgentReader
    machines: Machines
    versions: MachineVersions
    restores: MachineRestores
    db: Database
    # The lock of an agent.
    lock: Callable[[str], asyncio.Lock]


class ExportControl:
    """Runs one command. ``parts`` gives ``None`` while the machine harness does
    not run."""

    def __init__(self, parts: Callable[[], ExportParts | None]) -> None:
        self._parts = parts

    async def __call__(self, argument: str) -> dict[str, Any]:
        parts = self._parts()
        if parts is None:
            return _refusal("the machine harness does not run")
        try:
            body = json.loads(argument)
            async with asyncio.timeout(STEP_SECONDS):
                error = await identity.refusal(parts.db, body.get("app"))
                if error is not None:
                    return _refusal(error)
                return {"ok": True} | await _run(parts, body)
        except ValueError, KeyError, TypeError, AttributeError:
            return _refusal("a bad command")
        except TimeoutError:
            return _refusal(f"no answer in {STEP_SECONDS:.0f} seconds")
        except (
            VersionError,
            IncusError,
            MachineError,
            aiohttp.ClientError,
            OSError,
        ) as err:
            _LOG.warning("a command of the export failed: %s", err)
            return _refusal(str(err) or type(err).__name__)


async def _run(parts: ExportParts, body: dict[str, Any]) -> dict[str, Any]:
    match body["do"]:
        case "check":
            return {}
        case "save":
            agent_id = str(body["agent"])
            async with parts.lock(agent_id):
                return await _save(parts, agent_id)
        case "delete":
            agent_id, version = str(body["agent"]), str(body["version"])
            async with parts.lock(agent_id):
                await parts.versions.delete_export(agent_id, version)
            return {}
        case action:
            msg = f"an unknown action: {action}"
            raise ValueError(msg)


def _refusal(error: str) -> dict[str, Any]:
    return {"ok": False, "error": error}


async def _save(parts: ExportParts, agent_id: str) -> dict[str, Any]:
    agent = await parts.reader.get(agent_id)
    if agent is None or not MACHINE.owns(agent.definition):
        raise VersionError("not_found", "hagent does not have this agent any more")
    # This also refuses a machine of another install.
    if await parts.machines.get(agent_id) is None:
        await _check_new(parts, agent_id)
        return {"version": None}
    if agent_id in await parts.db.run(pending_reverts):
        # The disk can be of the version or of the time before the revert.
        msg = "a revert of it did not end yet; start the agent, then export again"
        raise VersionError("reverting", msg)
    found = (await parts.machines.listing()).get(agent_id) or {}
    if _shifted(found.get("config") or {}):
        msg = "the pool holds its files with the user IDs of the host"
        raise VersionError("shifted", msg)
    name, root = await parts.versions.save_export(agent_id)
    if root is None:
        await parts.versions.delete_export(agent_id, name)
        msg = (
            "the app cannot read the snapshots of the pool; "
            "see deploy/machine/README.md"
        )
        raise VersionError("version_unavailable", msg)
    return {"version": name, "root": str(root)}


async def _check_new(parts: ExportParts, agent_id: str) -> None:
    """The agent has no machine. Raise ``VersionError`` when it should have one."""
    if await parts.restores.waiting(agent_id):
        msg = "it waits for its first start after a restore; start it first"
        raise VersionError("waiting", msg)
    if agent_id in await parts.db.run(with_machine):
        raise VersionError("lost", "it had a machine, and Incus does not have it now")


def _shifted(config: dict[str, Any]) -> bool:
    """True when Incus wrote other user IDs to the disk than the machine sees. It
    does this only on a kernel with no ID-mapped mounts for the pool. The new
    machine would then have wrong owners."""
    try:
        return bool(json.loads(config.get("volatile.last_state.idmap") or "[]"))
    except ValueError:
        return True
