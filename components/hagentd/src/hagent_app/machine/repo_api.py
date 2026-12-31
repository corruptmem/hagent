"""The management API of the git repositories of a machine agent
(design-machine section 21, TASK-241.7).

- ``GET /api/agents/<id>/machine/repos``: each registered repository with
  its mirror, its remote and its push state.
- ``POST /api/agents/<id>/machine/repos/<name>/sync``: a sync now, also
  before the retry time of a failure. With the way ``origin``, a fetch.
- ``POST /api/agents/<id>/machine/repos/<name>/origin/check``: compare ``main`` of the
  app with ``main`` of the remote. It moves no branch.
- ``POST /api/agents/<id>/machine/repos/<name>/origin/accept``: the operator agrees that
  the remote replaces ``main``: ``{url, commit, store}``, from the check (TASK-299.1).

The operator sets the remote and the way of a repository in the definition
(``machine.repos.<name>``) with the agent update route.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from aiohttp import web

from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.machine.origin import OriginError
from hagent_app.machine.repos import RepoError

if TYPE_CHECKING:
    from hagent_app.agents import AgentReader
    from hagent_app.machine.repos import MachineRepos

BASE = "/api/agents/{agent_id:[A-Za-z0-9_-]{1,64}}/machine/repos"
ONE = BASE + "/{name:[a-z0-9][a-z0-9_-]{0,63}}"


def _origin_error(err: OriginError) -> ApiError:
    """A change of the operator is a conflict. All else is a fault of the remote."""
    status = 409 if err.code == "remote_changed" else 502
    return ApiError(status, err.code, err.detail)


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
            web.post(f"{ONE}/origin/check", self._check),
            web.post(f"{ONE}/origin/accept", self._accept),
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

    async def _check(self, request: web.Request) -> web.Response:
        agent_id, repos = await self._agent(request)
        try:
            found = await repos.compare_origin(agent_id, request.match_info["name"])
        except RepoError as err:
            raise ApiError(404, err.code, err.message) from None
        except OriginError as err:
            raise _origin_error(err) from None
        return json_response(found)

    async def _accept(self, request: web.Request) -> web.Response:
        agent_id, repos = await self._agent(request)
        body = await read_json(request)
        found = body if isinstance(body, dict) else {}
        url, commit, store = (found.get(k) for k in ("url", "commit", "store"))
        if not (
            isinstance(url, str) and isinstance(commit, str) and isinstance(store, str)
        ):
            raise ApiError(400, "bad_request", "url, commit and store must be text")
        try:
            await repos.accept_origin(
                agent_id, request.match_info["name"], url, commit, store
            )
        except RepoError as err:
            status = 409 if err.code == "conflict" else 404
            raise ApiError(status, err.code, err.message) from None
        except OriginError as err:
            raise _origin_error(err) from None
        return json_response({"accepted": True})
