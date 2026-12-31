"""The management API of a new machine agent (TASK-210.30, TASK-264.2,
design-machine section 19).

- ``GET /api/machine/new``: the default limits, their ceilings, the default
  skills and the address of the default image of a new machine agent.
- ``POST /api/machine/image/check``: the release, the hash and the manifest of
  the image at an address.
- ``POST /api/machine/agents``: create a machine agent from the image that the
  page showed, else from the default image.
- ``GET /api/agents/<id>/machine/image``: the image of an agent.

Only the management API has these routes: the channel of an agent has none.

``create`` and ``copy`` serve ``POST /api/agents`` and the copy of an agent, so
that each new machine agent has an image. A create first downloads and imports
an image that Incus does not have, so a bad image makes no agent.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp import web

from hagent_app.agents.definition import fill_new_agent
from hagent_app.agents.models import AgentError, DefinitionInvalidError
from hagent_app.agents.store import parse_written
from hagent_app.common.people import person_of
from hagent_app.harness.kinds import MACHINE
from hagent_app.http.errors import ApiError, json_response, read_json
from hagent_app.machine.images import (
    SHA256,
    ImageError,
    Source,
    insert_agent,
    known,
    manifest_hash,
)
from hagent_app.machine.incus import IncusError
from hagent_app.machine.limits import defaults_data
from hagent_app.machine.manifest import errors

# The status of an error of the agents service, as the agents API gives it.
_AGENT_STATUS = {"name_conflict": 409, "definition_invalid": 422}

if TYPE_CHECKING:
    from hagent_app.agents import Agent, AgentReader
    from hagent_app.agents.definition import AgentDefinition
    from hagent_app.agents.service import AgentService
    from hagent_app.common.people import Person
    from hagent_app.machine.config import MachineConfig
    from hagent_app.machine.images import Image, Images

# The HTTP status of each image error code. Each other code is 422.
_STATUS = {
    "image_changed": 409,
    "fetch_failed": 502,
    "resolve_failed": 502,
    "import_failed": 502,
    "timeout": 504,
    "no_space": 507,
}
_CREATE_KEYS = frozenset({"definition", "image"})
_IMAGE_KEYS = frozenset({"url", "sha256"})
# The hash of the manifest that the page showed, or null for none (TASK-297.1).
_MANIFEST_KEY = "manifest_sha256"
type _Also = Callable[[sqlite3.Connection, str], None]


@dataclass(frozen=True, slots=True)
class NewAgentParts:
    """The parts of the routes. Each callable reads the current value."""

    config: MachineConfig
    images: Images
    reader: AgentReader
    service: Callable[[], AgentService]
    agent_json: Callable[[Agent], dict[str, Any]]
    agent_budget: Callable[[], float]
    type_budget: Callable[[], float]
    default_skills: Callable[[], Sequence[str]]
    shared_skills: Callable[[], Awaitable[list[dict[str, Any]]]]
    # The address of the default image.
    default_image: Callable[[], str]


def image_error(err: ImageError) -> ApiError:
    return ApiError(_STATUS.get(err.code, 422), err.code, err.message)


async def _with_image(
    parts: NewAgentParts,
    source: Source,
    write: Callable[[_Also], Awaitable[Agent]],
    *,
    shown: bool,
) -> Agent:
    """Import the image of ``source``, then make the agent with ``write``. The
    row of the image is in the transaction of the agent. ``shown`` is the one of
    ``Images.hold``."""
    try:
        async with parts.images.hold(source, shown=shown) as image:
            agent = await write(
                lambda conn, new: _add(conn, new, source, image, parts.images)
            )
    except ImageError as err:
        raise image_error(err) from None
    except (IncusError, aiohttp.ClientError, OSError, TimeoutError) as err:
        raise ApiError(502, "incus_failed", f"Incus did not answer: {err}") from err
    return agent


def _add(
    conn: sqlite3.Connection,
    agent_id: str,
    source: Source,
    image: Image,
    images: Images,
) -> None:
    insert_agent(conn, agent_id, source, image)
    # Before the change event of the new agent: its machine needs the size.
    images.created(agent_id, source, image)


def _check_choices(source: Source, definition: AgentDefinition) -> None:
    """Refuse a choice that the image does not take (``machine.template``)."""
    found = errors(known(source.manifest), definition.machine.template)
    if found:
        msg = "the agent definition is not valid"
        raise DefinitionInvalidError(msg, found)


def _image_body(image: Any) -> bool:
    """True for a good ``image`` of a create."""
    if not isinstance(image, dict) or set(image) - {_MANIFEST_KEY} != _IMAGE_KEYS:
        return False
    hashes = [image["sha256"]]
    if image.get(_MANIFEST_KEY) is not None:
        hashes.append(image[_MANIFEST_KEY])
    return all(isinstance(h, str) and SHA256.fullmatch(h) for h in hashes)


def _changed(image: dict[str, Any], source: Source) -> bool:
    """True when the address has another release than the page showed. A client from
    before TASK-297.1 names no manifest."""
    return image["sha256"] != source.sha256 or (
        _MANIFEST_KEY in image
        and image[_MANIFEST_KEY] != manifest_hash(source.manifest)
    )


class NewAgentApi:
    """The routes. ``parts`` gives ``None`` while the harness does not run."""

    def __init__(self, parts: Callable[[], NewAgentParts | None]) -> None:
        self._parts = parts

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get("/api/machine/new", self._new),
            web.post("/api/machine/image/check", self._check),
            web.post("/api/machine/agents", self._create),
            web.get(
                "/api/agents/{agent_id:[A-Za-z0-9_-]{1,64}}/machine/image",
                self._image,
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
                "image": parts.default_image(),
            }
        )

    async def _check(self, request: web.Request) -> web.Response:
        parts = self._need()
        body = await read_json(request)
        if not isinstance(body, dict) or set(body) != {"url"}:
            raise ApiError(400, "invalid_body", "the body has url only")
        source = await self._resolve(parts, body["url"])
        return json_response(
            {
                **source.to_data(),
                "imported": await parts.images.imported(source),
            }
        )

    @staticmethod
    async def _resolve(parts: NewAgentParts, address: Any) -> Source:
        if not isinstance(address, str) or not address.strip():
            raise ApiError(400, "invalid_body", "the image needs an address")
        try:
            return await parts.images.resolve(address)
        except ImageError as err:
            raise image_error(err) from None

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
                "the body has definition and image only",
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
        definition = parse_written(fill_new_agent(raw))
        image = body.get("image")
        if image is not None and not _image_body(image):
            raise ApiError(
                400,
                "invalid_body",
                "image has url and sha256, and manifest_sha256 if you want",
            )
        # A bad limit costs no download.
        parts.service().check(definition)
        source = await self._resolve(
            parts, parts.default_image() if image is None else image["url"]
        )
        if image is not None and _changed(image, source):
            raise ApiError(
                409,
                "image_changed",
                "the image at this address changed after the page showed it. Check"
                " the current hash, then create the agent again",
            )
        _check_choices(source, definition)
        agent = await self._create_from(parts, definition, source, person_of(request))
        return json_response(parts.agent_json(agent), status=201)

    @staticmethod
    async def _create_from(
        parts: NewAgentParts,
        definition: AgentDefinition,
        source: Source,
        person: Person | None,
    ) -> Agent:
        async def write(also: _Also) -> Agent:
            return await parts.service().create(definition, person=person, also=also)

        return await _with_image(parts, source, write, shown=True)

    async def create(
        self, definition: AgentDefinition, *, person: Person | None
    ) -> Agent:
        """The create of ``POST /api/agents`` for a machine agent."""
        parts = self._need()
        parts.service().check(definition)
        source = await self._resolve(parts, parts.default_image())
        _check_choices(source, definition)
        return await self._create_from(parts, definition, source, person)

    async def copy(
        self, agent_id: str, name: str | None, *, person: Person | None
    ) -> Agent:
        """The copy of a machine agent. The new machine starts from the pinned
        image of the source: a copy holds no file of the source machine. The
        source can be older than TASK-264.2 and name no image. The copy then
        starts from the default image."""
        parts = self._need()
        # An unknown agent costs no download.
        await parts.service().get(agent_id)
        found = await parts.images.record(agent_id)
        source = (
            await self._resolve(parts, parts.default_image())
            if found is None
            else found.source
        )

        async def write(also: _Also) -> Agent:
            return await parts.service().copy(agent_id, name, person=person, also=also)

        # The record of an older agent does not say if its image has a manifest.
        return await _with_image(parts, source, write, shown=found is None)

    async def _image(self, request: web.Request) -> web.Response:
        parts = self._need()
        agent_id = request.match_info["agent_id"]
        agent = await parts.reader.get(agent_id)
        if agent is None or not MACHINE.owns(agent.definition):
            raise ApiError(404, "agent_not_found", "no machine agent with this ID")
        found = await parts.images.record(agent_id)
        return json_response({"image": None if found is None else found.to_data()})
