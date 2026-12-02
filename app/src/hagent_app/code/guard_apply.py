"""The application of an accepted change of a guarded path (TASK-109).

The judge accepted a change of the agent. Some files only describe
settings that the app holds elsewhere. The app applies those changes:

- ``[core]`` of ``agent.toml``: a new definition version. The checks of
  the management API run on it (``AgentService.update``).
- The operator section of ``AGENTS.md``: a new definition version with the
  new operator instructions.
- ``[project].dependencies`` of ``env/pyproject.toml``: the requirements
  that changed go through the steps of a package request
  (``EnvService.apply_requirements``): the rules of each requirement, the
  lock with the minimum package age, the lock guard, the build and its
  import check. The app writes ``uv.lock`` itself and never takes a lock
  file or other ``pyproject.toml`` bytes from the agent.

A failure gives an error. The diff check then takes the change back and
records the rejection. The definition change starts the repository sync,
which writes the rendered part again and updates the accepted bytes.
"""

from __future__ import annotations

import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from hagent_app.change_requests.parse import RequestInvalidError, parse_requirement
from hagent_app.code.guard import Change
from hagent_app.code.guard_service import ENV_PYPROJECT, Applied
from hagent_app.envs.builder import BuildError
from hagent_app.envs.files import normalize
from hagent_app.repos.render import (
    AGENT_TOML,
    AGENTS_MD,
)

if TYPE_CHECKING:
    from hagent_app.agents.models import Agent
    from hagent_app.code.definition_writer import (
        AcceptedDefinitionWriter,
        ChangeKind,
    )
    from hagent_app.envs.service import EnvService
    from hagent_app.repos.service import RepoService


def _dependencies(data: bytes) -> list[str]:
    project = tomllib.loads(data.decode("utf-8")).get("project")
    items = project.get("dependencies") if isinstance(project, dict) else None
    return [i for i in items if isinstance(i, str)] if isinstance(items, list) else []


def wanted_requirements(change: Change) -> dict[str, str | None]:
    """The requirements that ``change`` sets (normalized name to the
    requirement, ``None``: removed). Raise ``RequestInvalidError`` for a
    requirement that breaks the rules of a package request."""
    old = _dependencies(change.old or b"")
    new = _dependencies(change.new or b"")
    before = {_name(item): item.strip() for item in old}
    after: dict[str, str] = {}
    for index, item in enumerate(new):
        if item.strip() in old:
            after[_name(item)] = item.strip()
            continue
        parsed = parse_requirement(index, item)
        after[parsed.name] = f"{parsed.name}{parsed.specifier}"
    wanted: dict[str, str | None] = {
        name: req for name, req in after.items() if before.get(name) != req
    }
    wanted |= {name: None for name in before if name not in after}
    return wanted


def _name(item: str) -> str:
    text = item.strip()
    end = 0
    while end < len(text) and (text[end].isalnum() or text[end] in "._-"):
        end += 1
    return normalize(text[:end])


@dataclass
class GuardApplier:
    """Applies an accepted change (``GuardChecker.after_accept``)."""

    # The narrow writer of the accepted core and operator section: it
    # reads the bytes itself from the accepted snapshot.
    definitions: Callable[[], AcceptedDefinitionWriter | None]
    envs: Callable[[], EnvService | None]
    repos: Callable[[], RepoService | None]

    async def __call__(
        self, agent: Agent, change: Change, flags: tuple[str, ...]
    ) -> Applied:
        """Apply ``change``. Return a note, or the error."""
        if change.path == AGENT_TOML and "core" in flags:
            applied = await self._version(agent, "core")
        elif change.path == AGENTS_MD and "operator_section" in flags:
            applied = await self._version(agent, "operator_section")
        elif change.path == ENV_PYPROJECT:
            applied = await self._env(agent, change)
        else:
            return Applied()
        await self._sync(agent)
        return applied

    async def _sync(self, agent: Agent) -> None:
        """Write the app parts again: the rendered core and operator
        section, the approved environment files."""
        repos = self.repos()
        if repos is not None:
            await repos.sync(agent.id)

    async def _version(self, agent: Agent, kind: ChangeKind) -> Applied:
        writer = self.definitions()
        if writer is None:
            return Applied(error="the app is starting")
        return await writer.apply(agent.id, kind)

    async def _env(self, agent: Agent, change: Change) -> Applied:
        envs = self.envs()
        if envs is None:
            return Applied(error="the environment service is not running")
        try:
            wanted = wanted_requirements(change)
        except RequestInvalidError as err:
            return Applied(error="; ".join(err.problems)[:1000])
        except (UnicodeDecodeError, tomllib.TOMLDecodeError, ValueError) as err:
            return Applied(error=f"env/pyproject.toml is not valid: {err}"[:1000])
        if not wanted:
            return Applied()
        try:
            await envs.apply_requirements(agent.id, wanted)
        except BuildError as err:
            return Applied(
                error=f"the environment build failed: {err.stage}: {err.text}"[-1000:]
            )
        names = ", ".join(sorted(wanted))
        return Applied(
            note=f"built the environment with the changed requirements: {names}"
        )
