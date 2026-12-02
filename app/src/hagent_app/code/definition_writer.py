"""The narrow writer of judge-accepted definition changes (TASK-109).

A code agent edits ``[core]`` of ``agent.toml`` and the operator section of
``AGENTS.md`` itself. The judge checks each change. An accepted change of
these parts becomes a new definition version.

This writer is the third deliberate path from a tool call to a definition
writer (see ``tests/test_tools_no_writer.py``). The first two are
``ToolEnv.manage_writer`` and ``ToolEnv.sub_agents``. The writer is narrow:

- Its one public method, ``apply``, takes an agent id and a change kind
  (``core`` or ``operator_section``). It takes no definition data from the
  caller.
- It reads the bytes itself from the accepted snapshot: the record of the
  accepted blobs in the git directory, outside the working tree. The
  worker and the commands of the agent cannot write that record. Only the
  diff check writes it, after the judge accepts a change.
- ``AgentService.update`` runs the definition check of the app and the
  backstops. The writer writes one version against the version that it
  read (``base_version``), so a concurrent edit makes it fail.

So a caller can only apply a change that the judge already accepted.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from hagent_app.agents.models import AgentError, DefinitionInvalidError
from hagent_app.agents.service import AgentReader
from hagent_app.agents.store import parse_definition
from hagent_app.code.guard_service import Applied
from hagent_app.repos.accepted import read_record
from hagent_app.repos.render import (
    AGENT_TOML,
    AGENTS_MD,
    core_of,
    definition_data,
    operator_section,
)

if TYPE_CHECKING:
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.agents.service import AgentService
    from hagent_app.repos.service import RepoService

type ChangeKind = Literal["core", "operator_section"]

__all__ = ["AcceptedDefinitionWriter", "ChangeKind"]


@dataclass(frozen=True)
class AcceptedDefinitionWriter:
    """Write the accepted ``[core]`` or operator section of an agent as a
    new definition version. ``apply`` is the only public method."""

    _agents: Callable[[], AgentService | None]
    _repos: Callable[[], RepoService | None]

    async def apply(self, agent_id: str, kind: ChangeKind) -> Applied:
        """Write the accepted ``kind`` of ``agent_id`` as a new definition
        version. Nothing changes when the accepted snapshot holds no such
        part, or the part equals the live definition."""
        service = self._agents()
        repos = self._repos()
        if service is None or repos is None:
            return Applied(error="the app is starting")
        agent = await AgentReader(repos.database).get(agent_id)
        path = AGENT_TOML if kind == "core" else AGENTS_MD
        data = None if agent is None else await self._accepted(repos, agent_id, path)
        if agent is None or data is None:
            return Applied(error=f"the accepted snapshot of the agent has no {path}")
        wanted = _wanted(agent.definition, kind, data)
        if isinstance(wanted, str):
            return Applied(error=wanted)
        try:
            definition = parse_definition(json.dumps(wanted))
            if definition == agent.definition:
                return Applied()
            updated = await service.update(
                agent_id, definition, base_version=agent.version
            )
        except (DefinitionInvalidError, AgentError) as err:
            return Applied(error=f"the definition is not valid: {err}"[:1000])
        return Applied(note=f"definition version {updated.version}")

    @staticmethod
    async def _accepted(repos: RepoService, agent_id: str, path: str) -> bytes | None:
        """The accepted bytes of ``path``: the blob that the record names."""
        record = read_record(repos.paths(agent_id).git_dir) or {}
        sha = record.get(path)
        if sha is None:
            return None
        return await repos.git(agent_id).read_blob(sha)


def _wanted(
    definition: AgentDefinition, kind: ChangeKind, data: bytes
) -> dict[str, Any] | str:
    """The definition data with the accepted part of ``data``, or why
    there is none."""
    if kind == "core":
        core = core_of(data)
        if core is None:
            return "agent.toml has no [core] table"
        return definition_data(definition, core)
    text = operator_section(data)
    if text is None:
        return "AGENTS.md has no valid operator section"
    wanted = definition.to_data()
    wanted["operator_instructions"] = text
    return wanted
