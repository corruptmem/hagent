"""The management API of the git repositories of a machine agent
(design-machine section 21, TASK-241.7).

- ``GET /api/agents/<id>/machine/repos``: each registered repository with
  its mirror, its remote and its push state.
- ``POST /api/agents/<id>/machine/repos/<name>/sync``: a sync now, also
  before the retry time of a failure.

The operator sets the remote of a repository in the definition
(``machine.repos.<name>.remote``) with the agent update route.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from aiohttp import web

from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response
from hagent_app.machine.repos import RepoError

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.machine.repos import MachineRepos

BASE = "/api/agents/{agent_id:[A-Za-z0-9_-]{1,64}}/machine/repos"
ONE = BASE + "/{name:[a-z0-9][a-z0-9_-]{0,63}}"


class RepoApi:
    """The repository routes. ``parts`` gives the agent reader and the
    service, or ``None`` while the machine harness does not run."""

    def __init__(
        self, parts: Callable[[], tuple[AgentReader, MachineRepos] | None]
    ) -> None:
        self._parts = parts

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get(BASE, self._list),
            web.post(f"{ONE}/sync", self._sync),
        ]

    async def _agent(self, request: web.Request) -> tuple[str, MachineRepos]:
        parts = self._parts()
        if parts is None:
            raise ApiError(
                503, "harness_unavailable", "the machine harness does not run"
            )
        reader, repos = parts
        agent = await reader.get(request.match_info["agent_id"])
        if agent is None or not MACHINE.owns(agent.definition):
            raise ApiError(404, "not_found", "no machine agent with this ID")
        return agent.id, repos

    async def _list(self, request: web.Request) -> web.Response:
        agent_id, repos = await self._agent(request)
        return json_response({"repos": await repos.view(agent_id)})

    async def _sync(self, request: web.Request) -> web.Response:
        agent_id, repos = await self._agent(request)
        try:
            await repos.sync_now(agent_id, request.match_info["name"])
        except RepoError as err:
            raise ApiError(404, err.code, err.message) from None
        return json_response({"queued": True}, status=202)
