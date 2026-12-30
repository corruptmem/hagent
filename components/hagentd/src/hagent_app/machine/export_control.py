"""The machines for ``python -m hagent_app.backup export --machines``
(TASK-293.20).

The export is a process of its own in the app container. Only the app has the lock
of an agent and writes to Incus. So the export sends the command
``machine-export`` with a JSON object through the control socket
(``hagent_app.backup.control``):

- ``{"do": "list"}``: each machine agent, with ``machine``: ``ready``, ``none``
  (no machine yet) or ``waiting`` (a restored machine that did not start yet).
- ``{"do": "save", "agent": ID}``: save a new version. The answer has its ID and
  the folder of its root file system.
- ``{"do": "delete", "agent": ID, "version": ID}``: remove this version.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiohttp

from hagent_app.harness.kinds import MACHINE
from hagent_app.machine.incus import IncusError
from hagent_app.machine.lifecycle import MachineError
from hagent_app.machine.versions import VersionError

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.machine.lifecycle import Machines
    from hagent_app.machine.restores import MachineRestores
    from hagent_app.machine.versions import MachineVersions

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
                return {"ok": True} | await _run(parts, body)
        except ValueError, KeyError, TypeError:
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
        case "list":
            return {"agents": await _list(parts)}
        case "save":
            return await _save(parts, str(body["agent"]))
        case "delete":
            await parts.versions.delete(str(body["agent"]), str(body["version"]))
            return {}
        case action:
            msg = f"an unknown action: {action}"
            raise ValueError(msg)


def _refusal(error: str) -> dict[str, Any]:
    return {"ok": False, "error": error}


async def _list(parts: ExportParts) -> list[dict[str, str]]:
    there = await parts.machines.listing()
    found = []
    for agent in await parts.reader.list_agents():
        if not MACHINE.owns(agent.definition):
            continue
        if agent.id in there:
            state = "ready"
        else:
            state = "waiting" if await parts.restores.waiting(agent.id) else "none"
        found.append({"id": agent.id, "name": agent.definition.name, "machine": state})
    return found


async def _save(parts: ExportParts, agent_id: str) -> dict[str, Any]:
    found = (await parts.machines.listing()).get(agent_id)
    if found is None:
        raise VersionError("not_found", "the agent has no machine")
    if _shifted(found.get("config") or {}):
        msg = "the pool holds its files with the user IDs of the host"
        raise VersionError("shifted", msg)
    version = await parts.versions.save_for_export(agent_id)
    root: Path | None = None
    try:
        root = await parts.versions.folder(agent_id, version.id)
    finally:
        if root is None:
            await parts.versions.delete(agent_id, version.id)
    if root is None:
        msg = (
            "the app cannot read the snapshots of the pool; "
            "see deploy/machine/README.md"
        )
        raise VersionError("version_unavailable", msg)
    return {"version": version.id, "root": str(root)}


def _shifted(config: dict[str, Any]) -> bool:
    """True when Incus wrote other user IDs to the disk than the machine sees. It
    does this only on a kernel with no ID-mapped mounts for the pool. The new
    machine would then have wrong owners."""
    try:
        return bool(json.loads(config.get("volatile.last_state.idmap") or "[]"))
    except ValueError:
        return True
