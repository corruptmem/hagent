"""The management API of a new machine agent (TASK-210.30, design-machine
section 19).

- ``GET /api/machine/new``: the default limits, their ceilings and the
  default skills of a new machine agent.
- ``POST /api/machine/template/check``: what a template repository holds at
  a branch or a tag: the commit, the base, the setup script, the agent entry
  and the ports, and the branches and tags for the picker.
- ``POST /api/machine/agents``: create a machine agent, from the default
  template, from the pinned commit of another template or with no template.
- ``GET /api/agents/<id>/machine/template``: the template of an agent.

Only the management API has these routes: the channel of an agent has none.
No answer holds the deploy key.

``create`` and ``copy`` serve ``POST /api/agents`` and the copy of an agent
(TASK-261.2), so that each new machine agent gets its template. The copy of an
agent with no template has none too: it runs the agent of the image.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from aiohttp import web

from hagent_app.agents.definition import fill_new_agent
from hagent_app.agents.models import AgentError
from hagent_app.agents.store import parse_definition
from hagent_app.common.git_remote import is_ssh
from hagent_app.common.people import person_of
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.machine.limits import defaults_data
from hagent_app.machine.template import TemplateError
from hagent_app.machine.templates import insert_copy

# The status of an error of the agents service, as the agents API gives it.
_AGENT_STATUS = {"name_conflict": 409, "definition_invalid": 422}

if TYPE_CHECKING:
    from hagent_app.agents import Agent, AgentReader
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.agents.service import AgentService
    from hagent_app.common.people import Person
    from hagent_app.machine.config import MachineConfig
    from hagent_app.machine.templates import Templates

# The HTTP status of each template error code. Each other code is 422.
_STATUS = {
    "git_missing": 503,
    "timeout": 504,
    "git_failed": 502,
    "resolve_failed": 502,
    "template_moved": 409,
    "host_key_changed": 502,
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
    # The URL of the default template, or ``None`` for no template.
    default_template: Callable[[], str | None]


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
                "template": parts.default_template(),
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
        # The definition check of the agents (``kind_checks``) runs the
        # limits and the budget at the save, as for each other save.
        definition = parse_definition(json.dumps(fill_new_agent(raw)))
        key = body.get("deploy_key")
        person = person_of(request)
        template = body.get("template")
        if template is None and key:
            raise ApiError(400, "invalid_body", "a deploy key needs a template")
        if "template" not in body:
            agent = await self._create_default(parts, definition, person)
        elif template is None:
            agent = await parts.service().create(definition, person=person)
        elif isinstance(template, dict) and not set(template) - _TEMPLATE_KEYS:
            agent = await self._create_from(parts, definition, template, key, person)
        else:
            raise ApiError(
                400,
                "invalid_body",
                "template has url, ref, ref_kind and commit only",
            )
        return json_response(parts.agent_json(agent), status=201)

    async def _create_default(
        self,
        parts: NewAgentParts,
        definition: AgentDefinition,
        person: Person | None,
    ) -> Agent:
        """Create the agent from the default template, at the head of its default
        branch. With an empty setting, the machine has no template. A template
        that the app cannot read makes no agent."""
        service = parts.service()
        url = parts.default_template()
        if url is None:
            return await service.create(definition, person=person)
        service.check(definition)
        try:
            found = await parts.templates.check(url, None, None)
        except TemplateError as err:
            raise template_error(err) from None
        template = {
            "url": found.url,
            "ref": found.ref,
            "ref_kind": found.ref_kind,
            "commit": found.commit,
        }
        return await self._create_from(parts, definition, template, None, person)

    @staticmethod
    async def _create_from(
        parts: NewAgentParts,
        definition: AgentDefinition,
        template: dict[str, Any],
        key: Any,
        person: Person | None,
    ) -> Agent:
        service = parts.service()

        async def create(
            found: AgentDefinition,
            also: Callable[[sqlite3.Connection, str], None],
        ) -> Agent:
            return await service.create(found, person=person, also=also)

        # The checks of the definition run before the fetch, so that a bad
        # limit costs no download.
        service.check(definition)
        try:
            return await parts.templates.create(definition, template, key, create)
        except TemplateError as err:
            raise template_error(err) from None

    async def create(
        self, definition: AgentDefinition, *, person: Person | None
    ) -> Agent:
        """The create of ``POST /api/agents`` for a machine agent."""
        return await self._create_default(self._need(), definition, person)

    async def copy(
        self, agent_id: str, name: str | None, *, person: Person | None
    ) -> Agent:
        """The copy of a machine agent. The new machine starts from the template
        of the source, at the same commit: a copy holds no file of the source
        machine. The app no longer has the deploy key of a private template, so
        it refuses such a copy."""
        parts = self._need()
        found = await parts.templates.record(agent_id)
        if found is None:
            return await parts.service().copy(agent_id, name, person=person)
        if is_ssh(found.url):
            raise ApiError(
                422,
                "deploy_key_needed",
                "the template of this agent needs its deploy key; create a new"
                " agent from the template",
            )
        return await parts.service().copy(
            agent_id,
            name,
            person=person,
            also=lambda c, new: insert_copy(c, new, agent_id),
        )

    async def _template(self, request: web.Request) -> web.Response:
        parts = self._need()
        agent_id = request.match_info["agent_id"]
        agent = await parts.reader.get(agent_id)
        if agent is None or not MACHINE.owns(agent.definition):
            raise ApiError(404, "agent_not_found", "no machine agent with this ID")
        found = await parts.templates.record(agent_id)
        return json_response({"template": None if found is None else found.to_data()})
