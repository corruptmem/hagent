"""The management API routes for agents. ``docs/api.md`` describes them."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from hagent_app.agents.definition import AgentDefinition, default_definition_data
from hagent_app.agents.models import (
    Agent,
    AgentError,
    AgentVersion,
    FieldChange,
    ResetKeep,
    StoreChoice,
)
from hagent_app.agents.prompts import PromptSettings, effective_prompts
from hagent_app.agents.service import AgentService
from hagent_app.agents.store import parse_definition
from hagent_app.harness.descriptor import (
    DESCRIPTORS,
    HARNESS_FIELDS,
    HarnessDescriptor,
)
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.skills_library import library_skills

_STATUS = {
    "agent_not_found": 404,
    "version_not_found": 404,
    "name_conflict": 409,
    "version_conflict": 409,
    "private_store_in_use": 409,
    "sub_agent_limit": 409,
    "definition_invalid": 422,
    "private_store_choice_required": 400,
}

_ID = "{agent_id:[a-f0-9]{32}}"
_VERSION = "{version:[0-9]{1,9}}"
_KIND = "{kind:[a-z0-9_]{1,40}}"

type Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def agent_json(agent: Agent, settings: PromptSettings | None = None) -> dict[str, Any]:
    """The JSON form of an agent with its current definition.

    ``prompts`` holds the effective wake-up note (``review_prompt``) and
    summary instructions and the level that supplied each
    (``agents/prompts.py``). ``pipeline_version`` is the current version of
    the agent-owned pipeline. ``changed_at`` is the later of
    ``updated_at`` and the time of the last commit by the agent
    (``code_commit``, TASK-85).
    """
    return {
        "id": agent.id,
        "name": agent.name,
        "enabled": agent.enabled,
        "version": agent.version,
        "created_at": agent.created_at,
        "updated_at": agent.updated_at,
        "changed_at": agent.changed_at,
        "code_commit": (
            {"sha": agent.code_commit_sha, "at": agent.code_commit_at}
            if agent.code_commit_sha is not None and agent.code_commit_at is not None
            else None
        ),
        "private_store": (
            {"id": agent.private_store.id, "name": agent.private_store.name}
            if agent.private_store
            else None
        ),
        "definition": agent.definition.to_data(),
        "parent_agent_id": agent.parent_agent_id,
        "prompts": effective_prompts(agent.definition, settings),
        # TASK-82.2: the runtime settings of agent.toml, for an agent with
        # declarations, else null.
        "runtime": (
            None if agent.runtime is None else agent.runtime.to_json(agent.definition)
        ),
    }


def _summary_json(agent: Agent) -> dict[str, Any]:
    data = agent_json(agent)
    del data["definition"]
    del data["prompts"]
    del data["runtime"]
    # The kind and mode let the agents list show them without a fetch of
    # each definition (TASK-73).
    data["kind"] = agent.definition.kind
    data["mode"] = agent.definition.mode
    return data


def version_json(version: AgentVersion, *, definition: bool = True) -> dict[str, Any]:
    """The JSON form of a definition version."""
    data: dict[str, Any] = {
        "version": version.version,
        "change": version.change,
        "source_agent_id": version.source_agent_id,
        "source_version": version.source_version,
        "created_at": version.created_at,
        "note": version.note,
        "request_id": version.request_id,
    }
    if definition:
        data["definition"] = version.definition.to_data()
    return data


def _change_json(change: FieldChange) -> dict[str, Any]:
    return {"path": change.path, "old": change.old, "new": change.new}


def _object(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ApiError(400, "invalid_body", "the body must be a JSON object")
    return body


def _definition(body: dict[str, Any]) -> AgentDefinition:
    raw = body.get("definition")
    if not isinstance(raw, dict):
        raise ApiError(400, "invalid_body", "the body needs a definition object")
    return parse_definition(json.dumps(raw))


def _optional_int(body: dict[str, Any], key: str) -> int | None:
    value = body.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ApiError(400, "invalid_body", f"{key} must be an integer")
    return value


def _int_query(request: web.Request, key: str) -> int:
    try:
        return int(request.query[key])
    except (KeyError, ValueError) as err:
        raise ApiError(
            400, "invalid_query", f"the query needs an integer {key!r}"
        ) from err


type InstalledSkills = Callable[[], Awaitable[list[dict[str, Any]]]]


class AgentsApi:
    """The routes of the agents area. They call ``AgentService``."""

    def __init__(
        self,
        service: Callable[[], AgentService],
        default_budget: Callable[[str], float | None] | None = None,
        prompt_settings: Callable[[str], PromptSettings | None] | None = None,
        *,
        cache_lifetimes: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._service = service
        self._default_budget = default_budget
        self._prompt_settings = prompt_settings
        self._cache_lifetimes = cache_lifetimes
        # The shared skills that a code agent can select (TASK-230).
        self.installed_skills: InstalledSkills | None = None
        # "Check again" of a harness (TASK-210.10). The component sets the
        # configuration at start. The app binds ``harness_runs``: whether a
        # runtime of a kind is bound to the router.
        self.config: Any = None
        self.harness_runs: Callable[[str], bool] = lambda _kind: True
        self._check_lock = asyncio.Lock()

    def _prompts(self, kind: str) -> PromptSettings | None:
        """The prompt settings of the harness of ``kind`` (TASK-208.4)."""
        return None if self._prompt_settings is None else self._prompt_settings(kind)

    def agent_json(self, agent: Agent) -> dict[str, Any]:
        """The JSON form of an agent with the prompt levels of the settings
        of its harness."""
        return agent_json(agent, self._prompts(agent.definition.kind))

    def routes(self) -> list[web.RouteDef]:
        """The route table. ``HttpServer.add_routes`` takes it."""
        h = self._wrap
        return [
            web.get("/api/agents/schema", h(self.schema)),
            web.get("/api/harnesses", h(self.harnesses)),
            web.post(f"/api/harnesses/{_KIND}/check", h(self.check_harness)),
            web.get("/api/agents/defaults", h(self.defaults)),
            web.get("/api/agents/cache-lifetimes", h(self.cache_lifetimes)),
            web.get("/api/agents/library-skills", h(self.library_skills)),
            web.get("/api/agents", h(self.index)),
            web.post("/api/agents", h(self.create)),
            web.get(f"/api/agents/{_ID}", h(self.get)),
            web.put(f"/api/agents/{_ID}", h(self.update)),
            web.delete(f"/api/agents/{_ID}", h(self.delete)),
            web.put(f"/api/agents/{_ID}/enabled", h(self.set_enabled)),
            web.post(f"/api/agents/{_ID}/copy", h(self.copy)),
            web.get(f"/api/agents/{_ID}/versions", h(self.versions)),
            web.get(f"/api/agents/{_ID}/versions/{_VERSION}", h(self.version)),
            web.post(f"/api/agents/{_ID}/versions/{_VERSION}/restore", h(self.restore)),
            web.get(f"/api/agents/{_ID}/diff", h(self.diff)),
            web.get(f"/api/agents/{_ID}/defaults", h(self.agent_defaults)),
            web.post(f"/api/agents/{_ID}/reset", h(self.reset)),
        ]

    @staticmethod
    def _wrap(handler: Handler) -> Handler:
        async def wrapped(request: web.Request) -> web.StreamResponse:
            try:
                return await handler(request)
            except AgentError as err:
                status = _STATUS.get(err.code, 400)
                raise ApiError(status, err.code, err.message, err.details) from err

        return wrapped

    async def schema(self, _request: web.Request) -> web.Response:
        """GET /api/agents/schema: the JSON schema of a definition."""
        return json_response(
            AgentDefinition.model_json_schema(by_alias=True, mode="validation")
        )

    async def harnesses(self, _request: web.Request) -> web.Response:
        """GET /api/harnesses: the descriptor of each harness (TASK-208.3)."""
        return json_response(
            {
                "default_kind": DESCRIPTORS.default_kind(),
                "harnesses": [descriptor_json(d) for d in DESCRIPTORS],
            }
        )

    async def check_harness(self, request: web.Request) -> web.Response:
        """POST /api/harnesses/{kind}/check: run the availability check of
        the harness again ("check again", TASK-210.10). The check runs in a
        thread; one check runs at a time. The answer is the descriptor of
        the harness with the new result."""
        kind = request.match_info["kind"]
        if kind not in DESCRIPTORS:
            raise ApiError(404, "not_found", f"no harness has the kind {kind!r}")
        if DESCRIPTORS.get(kind).prerequisite is None:
            raise ApiError(400, "bad_request", "this harness has no check")
        if self.config is None:
            raise ApiError(503, "not_ready", "the agents component is not running")
        async with self._check_lock:
            reason = await asyncio.to_thread(DESCRIPTORS.recheck, kind, self.config)
            DESCRIPTORS.record(kind, reason, runs=self.harness_runs(kind))
        return json_response(descriptor_json(DESCRIPTORS.get(kind)))

    def new_agent_defaults(self, kind: str | None = None) -> dict[str, Any]:
        """The definition data of a new agent of ``kind`` (no kind: the
        default harness): the defaults and the default agent budget of the
        settings of its harness."""
        data = default_definition_data(kind)
        if self._default_budget is not None:
            with contextlib.suppress(RuntimeError):
                data["budget"]["daily_usd"] = self._default_budget(data["kind"])
        return data

    @staticmethod
    def _reset_defaults() -> dict[str, Any]:
        """The new-agent defaults for a reset.

        ``budget.daily_usd`` stays ``None``, so that the agent follows the
        default agent budget of the settings, also after a later change of
        that setting.
        """
        return default_definition_data()

    async def defaults(self, request: web.Request) -> web.Response:
        """GET /api/agents/defaults?kind=K: a definition with every default
        value, for a new agent of the kind ``K`` (no kind: the default
        harness).

        ``budget.daily_usd`` is the current default agent budget of the
        settings of the harness. If the settings are not loaded, it stays
        ``None``.
        ``prompts`` holds the review prompt and the summary instructions that
        a new agent inherits, and their level (``settings`` or ``default``).
        The definition fields stay ``null``, so that the agent follows later
        changes of the settings.
        """
        kind = request.query.get("kind") or DESCRIPTORS.default_kind() or ""
        if kind not in DESCRIPTORS:
            raise ApiError(400, "invalid_query", f"no harness has the kind {kind!r}")
        return json_response(
            {
                "definition": self.new_agent_defaults(kind),
                "prompts": effective_prompts(None, self._prompts(kind)),
            }
        )

    async def agent_defaults(self, request: web.Request) -> web.Response:
        """GET /api/agents/{id}/defaults: the default definition of one agent.

        It is the definition that "Reset to default" saves with the default
        choices. The UI marks the fields that differ from it.
        """
        _, target, _ = await self._service().reset_target(
            request.match_info["agent_id"], self._reset_defaults(), ResetKeep()
        )
        return json_response({"definition": target.to_data()})

    async def reset(self, request: web.Request) -> web.Response:
        """POST /api/agents/{id}/reset: return the agent to its default."""
        body = _object(await read_json(request)) if request.can_read_body else {}
        unknown = set(body) - {"keep", "preview", "base_version"}
        if unknown:
            raise ApiError(400, "invalid_body", f"unknown fields: {sorted(unknown)}")
        keep_raw = body.get("keep", {})
        if not isinstance(keep_raw, dict) or set(keep_raw) - {"name", "knowledge"}:
            raise ApiError(400, "invalid_body", "keep takes only name and knowledge")
        if not all(isinstance(v, bool) for v in keep_raw.values()):
            raise ApiError(400, "invalid_body", "keep values must be true or false")
        keep = ResetKeep(**keep_raw)
        preview = body.get("preview", False)
        if not isinstance(preview, bool):
            raise ApiError(400, "invalid_body", "preview must be true or false")
        agent_id = request.match_info["agent_id"]
        if preview:
            agent, target, changes = await self._service().reset_target(
                agent_id, self._reset_defaults(), keep
            )
            return json_response(
                {
                    "preview": True,
                    "version": agent.version,
                    "definition": target.to_data(),
                    "changes": [_change_json(c) for c in changes],
                }
            )
        agent = await self._service().reset(
            agent_id, self._reset_defaults(), keep, _optional_int(body, "base_version")
        )
        return json_response(agent_json(agent))

    async def cache_lifetimes(self, _request: web.Request) -> web.Response:
        """GET /api/agents/cache-lifetimes: the prompt cache lifetime table."""
        if self._cache_lifetimes is None:
            data: dict[str, Any] = {
                "lifetimes": [],
                "models": {},
                "default_cache_lifetime": None,
            }
        else:
            data = self._cache_lifetimes()
        return json_response(data)

    async def library_skills(self, _request: web.Request) -> web.Response:
        """GET /api/agents/library-skills: the skills of the skill library
        that a code agent can select (TASK-115), and the shared skills
        (TASK-230), sorted by name. A library skill wins a name."""
        found = {
            s["name"]: s
            for s in (
                await self.installed_skills()
                if self.installed_skills is not None
                else ()
            )
        }
        for skill in await library_skills():
            found[skill.name] = {**skill.to_data(), "id": None, "source": None}
        return json_response({"skills": [found[n] for n in sorted(found)]})

    async def index(self, _request: web.Request) -> web.Response:
        """GET /api/agents. ``unsupported`` lists the stored agents of a kind
        that no harness takes (TASK-255.3): the app does not load them."""
        service = self._service()
        agents = await service.list_agents()
        return json_response(
            {
                "agents": [_summary_json(a) for a in agents],
                "unsupported": await service.unsupported_agents(),
            }
        )

    async def create(self, request: web.Request) -> web.Response:
        """POST /api/agents."""
        body = _object(await read_json(request))
        agent = await self._service().create(_definition(body))
        return json_response(self.agent_json(agent), status=201)

    async def get(self, request: web.Request) -> web.Response:
        """GET /api/agents/{id}."""
        agent = await self._service().get(request.match_info["agent_id"])
        return json_response(self.agent_json(agent))

    async def update(self, request: web.Request) -> web.Response:
        """PUT /api/agents/{id}."""
        body = _object(await read_json(request))
        agent = await self._service().update(
            request.match_info["agent_id"],
            _definition(body),
            _optional_int(body, "base_version"),
        )
        return json_response(self.agent_json(agent))

    async def set_enabled(self, request: web.Request) -> web.Response:
        """PUT /api/agents/{id}/enabled."""
        body = _object(await read_json(request))
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            raise ApiError(400, "invalid_body", "enabled must be true or false")
        agent = await self._service().set_enabled(
            request.match_info["agent_id"], enabled
        )
        return json_response(self.agent_json(agent))

    async def copy(self, request: web.Request) -> web.Response:
        """POST /api/agents/{id}/copy."""
        body = _object(await read_json(request)) if request.can_read_body else {}
        name = body.get("name")
        if name is not None and not isinstance(name, str):
            raise ApiError(400, "invalid_body", "name must be a string")
        agent = await self._service().copy(request.match_info["agent_id"], name)
        return json_response(self.agent_json(agent), status=201)

    async def delete(self, request: web.Request) -> web.Response:
        """DELETE /api/agents/{id}?private_store=keep|delete."""
        choice = request.query.get("private_store")
        await self._service().delete(
            request.match_info["agent_id"], store_choice(choice)
        )
        return json_response({"deleted": True, "private_store": choice})

    async def versions(self, request: web.Request) -> web.Response:
        """GET /api/agents/{id}/versions."""
        versions = await self._service().versions(request.match_info["agent_id"])
        return json_response(
            {"versions": [version_json(v, definition=False) for v in versions]}
        )

    async def version(self, request: web.Request) -> web.Response:
        """GET /api/agents/{id}/versions/{version}."""
        found = await self._service().version(
            request.match_info["agent_id"], int(request.match_info["version"])
        )
        return json_response(version_json(found))

    async def diff(self, request: web.Request) -> web.Response:
        """GET /api/agents/{id}/diff?from=A&to=B."""
        old, new = _int_query(request, "from"), _int_query(request, "to")
        changes = await self._service().diff(request.match_info["agent_id"], old, new)
        return json_response(
            {"from": old, "to": new, "changes": [_change_json(c) for c in changes]}
        )

    async def restore(self, request: web.Request) -> web.Response:
        """POST /api/agents/{id}/versions/{version}/restore."""
        body = _object(await read_json(request)) if request.can_read_body else {}
        agent = await self._service().restore(
            request.match_info["agent_id"],
            int(request.match_info["version"]),
            _optional_int(body, "base_version"),
        )
        return json_response(self.agent_json(agent))


def store_choice(value: str | None) -> StoreChoice | None:
    """The private-store choice of a delete request, or ``None``."""
    if value == "keep":
        return "keep"
    if value == "delete":
        return "delete"
    return None


def descriptor_json(descriptor: HarnessDescriptor) -> dict[str, Any]:
    """The JSON form of a harness descriptor for the UI."""
    reason = DESCRIPTORS.unavailable_reason(descriptor.kind)
    return {
        "kind": descriptor.kind,
        "title": descriptor.title,
        "features": sorted(descriptor.features),
        "definition_fields": sorted(descriptor.definition_fields),
        "other_fields": sorted(HARNESS_FIELDS - descriptor.definition_fields),
        "hidden_fields": list(descriptor.hidden_fields),
        # TASK-210.13: the whitelist of the definition view, or null.
        "shown_fields": (
            None if descriptor.shown_fields is None else list(descriptor.shown_fields)
        ),
        "tabs": list(descriptor.tabs),
        "commands": list(descriptor.commands),
        "new_agent_order": descriptor.new_agent_order,
        # TASK-208.4: the harness settings, budgets first, without the kind.
        "settings": list(descriptor.setting_names()),
        "available": reason is None,
        "unavailable_reason": reason,
        "schema": kind_schema(descriptor),
    }


def kind_schema(descriptor: HarnessDescriptor) -> dict[str, Any]:
    """The JSON schema of a definition of the kind of ``descriptor``: the
    schema of ``GET api/agents/schema`` with ``kind`` fixed to the kind and
    with no harness field that the kind does not take. The app builds it at
    each request, so a harness that registers later has its schema too."""
    schema = copy.deepcopy(
        AgentDefinition.model_json_schema(by_alias=True, mode="validation")
    )
    schema["properties"]["kind"] = {
        "const": descriptor.kind,
        "default": descriptor.kind,
        "type": "string",
    }
    for path in HARNESS_FIELDS - descriptor.definition_fields:
        _drop_property(schema, schema, path.split("."))
    return schema


def _drop_property(root: dict[str, Any], node: dict[str, Any], path: list[str]) -> None:
    """Remove the property at ``path`` from the object schema ``node``.
    Follow a local ``$ref`` into ``root["$defs"]``."""
    ref = node.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        node = root["$defs"][ref.removeprefix("#/$defs/")]
    props = node.get("properties", {})
    head, *rest = path
    if head not in props:
        return
    if rest:
        _drop_property(root, props[head], rest)
        return
    del props[head]
    if head in node.get("required", []):
        node["required"] = [r for r in node["required"] if r != head]
