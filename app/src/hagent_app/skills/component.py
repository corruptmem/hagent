"""The skills component: the skill library and its management API.

``default_components()`` creates the component before the app starts and
gives ``component.access`` to ``ToolsComponent``. It forwards to the
running library. Before the start, the ``skill`` tools return
``unavailable`` and the prompt shows each fallback skill as not available.
``docs/api.md`` describes the routes.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.http.errors import ApiError, read_json
from hagent_app.http.events import ChangeEvents
from hagent_app.skills.fetch import GitFetcher, HttpFetcher
from hagent_app.skills.service import Lineage, SkillLibrary, VisibleSkill
from hagent_app.skills.store import Skill, SkillError, SkillVersion
from hagent_app.tools.base import ToolUnavailableError

if TYPE_CHECKING:
    from hagent_app.app import AppContext

type Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]

_BASE = "/api/skills"
_SKILL = _BASE + "/{skill_id:[a-f0-9]{32}}"
_IMPORTS_DIR = "skill-imports"


class SkillsComponent:
    """Owns ``SkillLibrary``. Serves the routes of ``api/skills``."""

    name = "skills"

    def __init__(
        self,
        events: ChangeEvents | None = None,
        *,
        http: HttpFetcher | None = None,
        git: GitFetcher | None = None,
        lineage: Lineage | None = None,
    ) -> None:
        self._events = events
        self._http = http
        self._git = git
        self.lineage = lineage
        self._library: SkillLibrary | None = None
        self.access = _Access(self)

    def library(self) -> SkillLibrary:
        """The running library. Raise ``ApiError`` 503 before start."""
        if self._library is None:
            raise ApiError(503, "not_ready", "the skills component is not running")
        return self._library

    def running(self) -> SkillLibrary | None:
        """The running library, or ``None``."""
        return self._library

    async def start(self, ctx: AppContext) -> None:
        """Create the library."""
        git = self._git or GitFetcher(work_dir=ctx.config.data_dir / _IMPORTS_DIR)
        self._library = SkillLibrary(
            ctx.db, events=self._events, http=self._http, git=git, lineage=self.lineage
        )

    async def stop(self) -> None:
        """Drop the library."""
        self._library = None

    def routes(self) -> list[web.RouteDef]:
        """The routes for ``HttpServer.add_routes``."""
        h = _wrap
        return [
            web.get(_BASE, h(self._list)),
            web.post(_BASE, h(self._create)),
            web.post(_BASE + "/import", h(self._import)),
            web.get(_SKILL, h(self._get)),
            web.put(_SKILL, h(self._edit)),
            web.delete(_SKILL, h(self._delete)),
            web.get(_SKILL + "/versions/{version:[0-9]+}", h(self._version)),
            web.post(_SKILL + "/update", h(self._update)),
            web.post(_SKILL + "/promote", h(self._promote)),
        ]

    # ---------------------------------------------------------------- routes

    async def _list(self, request: web.Request) -> web.Response:
        owner = request.query.get("owner") or None
        skills = await self.library().list_skills(owner)
        return web.json_response({"skills": [s.to_data() for s in skills]})

    async def _create(self, request: web.Request) -> web.Response:
        body = _object(await read_json(request))
        skill = await self.library().create(
            _text(body, "text"), _files(body), note=_opt_str(body, "note") or ""
        )
        return web.json_response(await self._detail(skill), status=201)

    async def _import(self, request: web.Request) -> web.Response:
        body = _object(await read_json(request))
        kind = _text(body, "kind")
        url = _text(body, "url")
        ref = _opt_str(body, "ref")
        path = _opt_str(body, "path") or ""
        library = self.library()
        if body.get("dry_run") is True:
            imported, source = await library.fetch(kind, url, ref, path)
            doc = imported.doc
            return web.json_response(
                {
                    "dry_run": True,
                    "name": doc.name,
                    "description": doc.description,
                    "text": doc.text,
                    "files": sorted(doc.files),
                    "size": doc.size,
                    "skipped": list(imported.skipped),
                    "source": source.to_data(),
                }
            )
        result = await library.import_skill(kind, url, ref, path)
        return web.json_response(result.to_data(), status=201)

    async def _get(self, request: web.Request) -> web.Response:
        skill = await self.library().get(request.match_info["skill_id"])
        return web.json_response(await self._detail(skill))

    async def _edit(self, request: web.Request) -> web.Response:
        body = _object(await read_json(request))
        base = body.get("base_version")
        if base is not None and (isinstance(base, bool) or not isinstance(base, int)):
            raise ApiError(400, "invalid_body", "base_version must be an integer")
        skill, changed = await self.library().edit(
            request.match_info["skill_id"],
            _text(body, "text"),
            _files(body),
            base_version=base,
            note=_opt_str(body, "note") or "",
        )
        data = await self._detail(skill)
        data["changed"] = changed
        return web.json_response(data)

    async def _delete(self, request: web.Request) -> web.Response:
        skill_id = request.match_info["skill_id"]
        await self.library().delete(skill_id)
        return web.json_response({"deleted": skill_id})

    async def _version(self, request: web.Request) -> web.Response:
        version = await self.library().version(
            request.match_info["skill_id"], int(request.match_info["version"])
        )
        return web.json_response(version.to_data())

    async def _update(self, request: web.Request) -> web.Response:
        raw = await request.read()
        body = _object(await read_json(request)) if raw.strip() else {}
        result = await self.library().update(
            request.match_info["skill_id"], _opt_str(body, "ref")
        )
        return web.json_response(result.to_data())

    async def _promote(self, request: web.Request) -> web.Response:
        skill = await self.library().promote(request.match_info["skill_id"])
        return web.json_response(await self._detail(skill))

    async def _detail(self, skill: Skill) -> dict[str, Any]:
        library = self.library()
        versions = await library.versions(skill.id)
        current = next(v for v in versions if v.version == skill.current_version)
        data = skill.to_data()
        data["current"] = current.to_data()
        data["versions"] = [v.summary() for v in versions]
        return data


def _wrap(handler: Handler) -> Handler:
    async def wrapped(request: web.Request) -> web.StreamResponse:
        try:
            return await handler(request)
        except SkillError as err:
            raise ApiError(err.status, err.code, err.message) from err

    return wrapped


def _object(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "the body must be a JSON object")
    return body


def _opt_str(body: Mapping[str, Any], key: str) -> str | None:
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApiError(400, "invalid_body", f"{key} must be a string")
    return value


def _text(body: Mapping[str, Any], key: str) -> str:
    value = _opt_str(body, key)
    if not value:
        raise ApiError(400, "invalid_body", f"the body needs {key}")
    return value


def _files(body: Mapping[str, Any]) -> dict[str, str] | None:
    files = body.get("files")
    if files is None:
        return None
    if not isinstance(files, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in files.items()
    ):
        raise ApiError(400, "invalid_body", "files must map paths to text")
    return files


class _Access:
    """The ``SkillAccess`` of the tools: forwards to the running library."""

    def __init__(self, component: SkillsComponent) -> None:
        self._component = component

    def _library(self) -> SkillLibrary:
        library = self._component.running()
        if library is None:
            msg = "the skill library is not running"
            raise ToolUnavailableError(msg)
        return library

    async def visible(self, agent_id: str) -> Sequence[VisibleSkill]:
        return await self._library().visible(agent_id)

    async def resolve(self, agent_id: str, name: str) -> VisibleSkill | None:
        return await self._library().resolve(agent_id, name)

    async def read_version(
        self, skill_id: str, version: int | None
    ) -> SkillVersion | None:
        return await self._library().read_version(skill_id, version)

    async def agent_write(  # noqa: PLR0913
        self,
        agent_id: str,
        name: str,
        description: str,
        body: str,
        files: Mapping[str, str] | None = None,
        *,
        note: str = "",
        base_version: int | None = None,
    ) -> tuple[Skill, bool]:
        return await self._library().agent_write(
            agent_id,
            name,
            description,
            body,
            files,
            note=note,
            base_version=base_version,
        )
