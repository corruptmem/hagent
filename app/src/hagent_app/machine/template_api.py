"""The management API of a new machine agent (TASK-210.30, design-machine
section 19).

- ``GET /api/machine/new``: the default limits, their ceilings and the
  default skills of a new machine agent.
- ``POST /api/machine/template/check``: what a template repository holds at
  a branch or a tag: the commit, the base, the setup script, the agent entry
  and the ports, and the branches and tags for the picker.
- ``POST /api/machine/agents``: create a machine agent, from the default
  machine or from the pinned commit of a template.
- ``GET /api/agents/<id>/machine/template``: the template of an agent.

Only the management API has these routes: the channel of an agent has none.
No answer holds the deploy key.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.models import AgentError, DefinitionInvalidError
from hagent_app.agents.store import parse_definition
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.machine.limits import budget_errors, defaults_data
from hagent_app.machine.template import TemplateError

# The status of an error of the agents service, as the agents API gives it.
_AGENT_STATUS = {"name_conflict": 409, "definition_invalid": 422}

if TYPE_CHECKING:
    import sqlite3

    from hagent_app.agents import Agent, AgentReader
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.agents.service import AgentService
    from hagent_app.machine.config import MachineConfig
    from hagent_app.machine.templates import Templates

# The HTTP status of each template error code. Each other code is 422.
_STATUS = {
    "git_missing": 503,
    "timeout": 504,
    "git_failed": 502,
    "resolve_failed": 502,
    "template_moved": 409,
}
_BODY_KEYS = frozenset({"url", "ref", "deploy_key"})
_CREATE_KEYS = frozenset({"definition", "template", "deploy_key"})
_TEMPLATE_KEYS = frozenset({"url", "ref", "ref_kind", "commit"})


@dataclass(frozen=True, slots=True)
class NewAgentParts:
    """The parts of the routes. Each callable reads the current value."""

    config: MachineConfig
    templates: Templates
    reader: AgentReader
    service: Callable[[], AgentService]
    agent_json: Callable[[Agent], dict[str, Any]]
    agent_budget: Callable[[], float]
    type_budget: Callable[[], float]
    default_skills: Callable[[], Sequence[str]]
    shared_skills: Callable[[], Awaitable[list[dict[str, Any]]]]


def template_error(err: TemplateError) -> ApiError:
    return ApiError(_STATUS.get(err.code, 422), err.code, err.message)


class NewAgentApi:
    """The routes. ``parts`` gives ``None`` while the harness does not run."""

    def __init__(self, parts: Callable[[], NewAgentParts | None]) -> None:
        self._parts = parts

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get("/api/machine/new", self._new),
            web.post("/api/machine/template/check", self._check),
            web.post("/api/machine/agents", self._create),
            web.get(
                "/api/agents/{agent_id:[A-Za-z0-9_-]{1,64}}/machine/template",
                self._template,
            ),
        ]

    def _need(self) -> NewAgentParts:
        parts = self._parts()
        if parts is None:
            raise ApiError(
                503, "harness_unavailable", "the machine harness does not run"
            )
        return parts

    async def _default_skills(self, parts: NewAgentParts) -> list[dict[str, Any]]:
        """The installed skills that the setting names, in its order. A name
        with no installed skill is left out: a machine loads only installed
        skills."""
        found = {s["name"]: s for s in await parts.shared_skills()}
        return [
            {
                "name": name,
                "description": found[name].get("description"),
                "source": found[name].get("source"),
            }
            for name in parts.default_skills()
            if name in found
        ]

    async def _new(self, _request: web.Request) -> web.Response:
        parts = self._need()
        return json_response(
            {
                "limits": defaults_data(
                    parts.config, parts.agent_budget(), parts.type_budget()
                ),
                "skills": await self._default_skills(parts),
                "base": {"name": "debian-13", "label": "Debian 13"},
            }
        )

    async def _check(self, request: web.Request) -> web.Response:
        parts = self._need()
        body = await read_json(request)
        if not isinstance(body, dict) or set(body) - _BODY_KEYS:
            raise ApiError(
                400, "invalid_body", "the body has url, ref and deploy_key only"
            )
        try:
            preview = await parts.templates.check(
                body.get("url"), body.get("ref"), body.get("deploy_key")
            )
        except TemplateError as err:
            raise template_error(err) from None
        return json_response(preview.to_data())

    async def _create(self, request: web.Request) -> web.Response:
        """POST /api/machine/agents. An error of the agents service gets the
        status of the agents API."""
        try:
            return await self._create_agent(request)
        except AgentError as err:
            status = _AGENT_STATUS.get(err.code, 400)
            raise ApiError(status, err.code, err.message, err.details) from err

    async def _create_agent(self, request: web.Request) -> web.Response:
        parts = self._need()
        body = await read_json(request)
        if not isinstance(body, dict) or set(body) - _CREATE_KEYS:
            raise ApiError(
                400,
                "invalid_body",
                "the body has definition, template and deploy_key only",
            )
        raw = body.get("definition")
        if not isinstance(raw, dict):
            raise ApiError(400, "invalid_body", "the body needs a definition object")
        if raw.get("kind") != MACHINE.kind:
            raise ApiError(
                400, "invalid_body", "the definition must be of kind machine"
            )
        if "skills" not in raw:
            raw = {
                **raw,
                "skills": [
                    {"name": s["name"]} for s in await self._default_skills(parts)
                ],
            }
        definition = parse_definition(json.dumps(raw))
        errors = budget_errors(definition, parts.type_budget())
        if errors:
            msg = "the agent definition is not valid"
            raise DefinitionInvalidError(msg, errors)
        template = body.get("template")
        key = body.get("deploy_key")
        service = parts.service()
        if template is None:
            if key:
                raise ApiError(400, "invalid_body", "a deploy key needs a template")
            agent = await service.create(definition)
        else:
            if not isinstance(template, dict) or set(template) - _TEMPLATE_KEYS:
                raise ApiError(
                    400,
                    "invalid_body",
                    "template has url, ref, ref_kind and commit only",
                )

            async def create(
                found: AgentDefinition,
                also: Callable[[sqlite3.Connection, str], None],
            ) -> Agent:
                return await service.create(found, also=also)

            # The checks of the definition run before the fetch, so that a
            # bad limit costs no download.
            service.check(definition)
            try:
                agent = await parts.templates.create(definition, template, key, create)
            except TemplateError as err:
                raise template_error(err) from None
        return json_response(parts.agent_json(agent), status=201)

    async def _template(self, request: web.Request) -> web.Response:
        parts = self._need()
        agent_id = request.match_info["agent_id"]
        agent = await parts.reader.get(agent_id)
        if agent is None or not MACHINE.owns(agent.definition):
            raise ApiError(404, "agent_not_found", "no machine agent with this ID")
        found = await parts.templates.record(agent_id)
        return json_response({"template": None if found is None else found.to_data()})
