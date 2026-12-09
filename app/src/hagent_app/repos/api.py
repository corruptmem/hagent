"""The read-only repository routes of code agents (TASK-66.13.1).

``docs/api.md`` ("Repository of a code agent") is the contract:

- ``GET api/agents/{id}/code/folder?path=`` lists one folder of the
  working tree.
- ``GET api/agents/{id}/code/file?path=`` reads one file of it.
- ``GET api/agents/{id}/code/commits`` lists the commits of ``main``.
- ``GET api/agents/{id}/code/commits/{sha}`` shows one commit with its
  diff.
- ``GET api/agents/{id}/code/changes`` shows the uncommitted changes.
- ``GET api/agents/{id}/code/storage`` shows the git size, the warning,
  the last repack (TASK-66.20) and the push state (TASK-66.11).

With the setting ``code_agents`` off, each route gives 409
``code_agents_off`` and reads nothing. A pipeline agent gives 409
``not_code_agent``. No route makes the repository: a code agent without one
gives 404 ``no_repository``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.store import find_agent
from hagent_app.harness.descriptor import Feature, has
from hagent_app.http.errors import ApiError, json_response
from hagent_app.repos import viewer
from hagent_app.repos.git import GitError
from hagent_app.repos.guarded import MAX_LIST, guarded_changes
from hagent_app.settings.model import DEFAULT_REPO_GIT_WARNING_MB

if TYPE_CHECKING:
    from hagent_app.repos.service import RepoService

_ID = "{agent_id:[a-f0-9]{32}}"
_BASE = f"/api/agents/{_ID}/code"
FOLDER = f"{_BASE}/folder"
FILE = f"{_BASE}/file"
COMMITS = f"{_BASE}/commits"
COMMIT = f"{_BASE}/commits/{{sha:(?:[0-9a-f]{{40}}|[0-9a-f]{{64}})}}"
CHANGES = f"{_BASE}/changes"
STORAGE = f"{_BASE}/storage"
GUARDED = f"{_BASE}/guarded"


def _int(request: web.Request, name: str, low: int, high: int, default: int) -> int:
    text = request.query.get(name)
    if text is None:
        return default
    try:
        value = int(text)
    except ValueError:
        value = low - 1
    if not low <= value <= high:
        raise ApiError(400, "invalid_query", f"{name} must be {low} to {high}")
    return value


def _api_error(err: viewer.ViewerError) -> ApiError:
    return ApiError(err.status, err.code, str(err), err.details)


class RepoApi:
    """The routes. ``service`` gives the repo service after the app start,
    ``code_agents`` the installation setting ``code_agents``, and
    ``warning_bytes`` the git size warning in bytes."""

    def __init__(
        self,
        service: Callable[[], RepoService | None],
        code_agents: Callable[[], bool],
        warning_bytes: Callable[[], int] | None = None,
    ) -> None:
        self._service = service
        self._code_agents = code_agents
        self._warning_bytes = warning_bytes or (
            lambda: DEFAULT_REPO_GIT_WARNING_MB * 1024 * 1024
        )

    def routes(self) -> list[web.RouteDef]:
        """The management routes."""
        return [
            web.get(FOLDER, self.folder),
            web.get(FILE, self.file),
            web.get(COMMITS, self.commits),
            web.get(COMMIT, self.commit),
            web.get(CHANGES, self.changes),
            web.get(STORAGE, self.storage),
            web.get(GUARDED, self.guarded),
        ]

    async def _repo(self, request: web.Request) -> tuple[RepoService, str]:
        """The service and the ID of a code agent with a repository."""
        if not self._code_agents():
            raise ApiError(
                409,
                "code_agents_off",
                "the setting code_agents is off, so the app shows no repository",
            )
        service = self._service()
        if service is None:
            raise ApiError(503, "not_ready", "the app is starting")
        agent_id = request.match_info["agent_id"]
        db = service.database
        found = await db.run(lambda c: find_agent(c, agent_id))
        if found is None:
            raise ApiError(404, "agent_not_found", f"no agent with ID {agent_id!r}")
        if not has(found.definition, Feature.REPOSITORY):
            raise ApiError(409, "not_code_agent", "the agent is not a code agent")
        paths = service.paths(agent_id)
        exists = await asyncio.to_thread(
            lambda: paths.git_dir.is_dir() and paths.tree.is_dir()
        )
        if not exists:
            raise ApiError(404, "no_repository", "the agent has no repository yet")
        return service, agent_id

    async def _call(self, func: Callable[[], Any]) -> Any:
        try:
            return await func()
        except viewer.ViewerError as err:
            raise _api_error(err) from err
        except GitError as err:
            raise _api_error(viewer.git_error(err)) from err

    async def folder(self, request: web.Request) -> web.Response:
        """One folder of the working tree."""
        service, agent_id = await self._repo(request)
        path = request.query.get("path", "")
        offset = _int(request, "offset", 0, viewer.MAX_FOLDER_ENTRIES, 0)
        limit = _int(request, "limit", 1, viewer.MAX_PAGE, viewer.DEFAULT_PAGE)
        tree = service.paths(agent_id).tree

        async def run() -> dict[str, Any]:
            return await asyncio.to_thread(
                viewer.list_folder, tree, path, offset=offset, limit=limit
            )

        return json_response(await self._call(run))

    async def file(self, request: web.Request) -> web.Response:
        """One file of the working tree."""
        service, agent_id = await self._repo(request)
        path = request.query.get("path", "")
        tree = service.paths(agent_id).tree

        async def run() -> dict[str, Any]:
            return await asyncio.to_thread(viewer.read_file, tree, path)

        return json_response(await self._call(run))

    async def commits(self, request: web.Request) -> web.Response:
        """One page of the commit log, newest first."""
        service, agent_id = await self._repo(request)
        skip = _int(request, "skip", 0, 10**9, 0)
        limit = _int(request, "limit", 1, viewer.MAX_LOG, viewer.DEFAULT_LOG)
        git = service.git(agent_id)

        async def run() -> dict[str, Any]:
            return await viewer.log(git, skip=skip, limit=limit)

        return json_response(await self._call(run))

    async def commit(self, request: web.Request) -> web.Response:
        """One commit with its diff."""
        service, agent_id = await self._repo(request)
        git = service.git(agent_id)
        sha = request.match_info["sha"]

        async def run() -> dict[str, Any]:
            return await viewer.commit(git, sha)

        return json_response(await self._call(run))

    async def changes(self, request: web.Request) -> web.Response:
        """The uncommitted changes, with the diff against HEAD."""
        service, agent_id = await self._repo(request)
        git = service.git(agent_id)
        tree = service.paths(agent_id).tree

        async def run() -> dict[str, Any]:
            async with service.lock(agent_id):
                return await viewer.changes(git, tree)

        return json_response(await self._call(run))

    async def storage(self, request: web.Request) -> web.Response:
        """The git size, the warning, the last repack and the push state
        (TASK-66.11). No git runs."""
        service, agent_id = await self._repo(request)
        size = await service.git_size(agent_id)
        record = await service.repack_record(agent_id)
        push = await service.push_state(agent_id)
        limit = self._warning_bytes()
        return json_response(
            {
                "git_bytes": size,
                "warning_bytes": limit,
                "warning": size > limit,
                "repack": None if record is None else record.to_json(),
                "push": None if push is None else push.to_data(),
            }
        )

    async def guarded(self, request: web.Request) -> web.Response:
        """The changes of the guarded paths with their verdicts, newest
        first (TASK-109). ``limit`` is 1 to 200 (default 50)."""
        service, agent_id = await self._repo(request)
        limit = _int(request, "limit", 1, MAX_LIST, 50)
        changes = await guarded_changes(service.database, agent_id, limit=limit)
        return json_response({"changes": changes})
