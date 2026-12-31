"""The texts for a program that knows only the address of hagent (TASK-298).

- ``GET /llms.txt``: what hagent is and where a program reads on
  (https://llmstxt.org).
- ``GET /.well-known/agent-skills/index.json``: the list of the skills, in the
  format Agent Skills Discovery 0.2.0
  (https://github.com/cloudflare/agent-skills-discovery-rfc).
- ``GET /.well-known/agent-skills/<name>/SKILL.md``: one skill.

The texts are the files ``llms.txt`` and ``skills/<name>/SKILL.md`` of this folder.
``tests/test_outside_discovery.py`` compares them with the program and the tools.

**Public.** The routes need no session, because a program reads them before it has
access. So the texts are the same in each installation, and they name no agent, no
repository, no person and no setting.

**The address.** A downloaded skill must say for which hagent it is. The files have
``PLACE`` there, and each answer has the origin of the request. This origin comes from
the options (``OutsideComponent._origin_for``): the ``Host`` header only selects one,
so a caller cannot put an address into a text. The digest is of the text after this
step, so it can differ between two addresses of one hagent.

**No origin, no text.** With the login off, or at another address, no program can
connect, and each instruction would be wrong. Then the answer is 404: for a client of
the format it means that nothing is published here.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Final

from aiohttp import web

from hagent_app import json_text
from hagent_app.http.errors import ApiError
from hagent_app.skills.format import parse_skill

LLMS_PATH: Final = "/llms.txt"
SKILLS_PATH: Final = "/.well-known/agent-skills"
INDEX_PATH: Final = f"{SKILLS_PATH}/index.json"
SKILL_PATH: Final = f"{SKILLS_PATH}/{{name}}/SKILL.md"
OPEN_ROUTES: Final = (LLMS_PATH, INDEX_PATH, SKILL_PATH)
SCHEMA: Final = "https://schemas.agentskills.io/discovery/0.2.0/schema.json"
# The address in the files.
PLACE: Final = "https://hagent.example"
_FOLDER: Final = Path(__file__).parent
# In the order in which a program needs them.
SKILLS: Final = ("hagent-connect", "hagent-messages", "hagent-changes")


def _read(name: str) -> str:
    return (_FOLDER / name).read_text(encoding="utf-8")


class Discovery:
    """The routes. ``origin_for`` gives the ``https`` origin of a request, or
    ``None`` when no program can connect there."""

    def __init__(self, origin_for: Callable[[web.Request], str | None]) -> None:
        self._origin_for = origin_for
        self._llms = _read("llms.txt")
        self._skills = {name: _read(f"skills/{name}/SKILL.md") for name in SKILLS}

    def routes(self) -> list[web.RouteDef]:
        # ``web.get`` also takes HEAD.
        return [
            web.get(LLMS_PATH, self._get_llms),
            web.get(INDEX_PATH, self._get_index),
            web.get(SKILL_PATH, self._get_skill),
        ]

    def _origin(self, request: web.Request) -> str:
        origin = self._origin_for(request)
        if origin is None:
            msg = (
                "programs connect only at the https address of hagent, and only "
                "with the login on"
            )
            raise ApiError(404, "not_found", msg)
        return origin

    async def _get_llms(self, request: web.Request) -> web.Response:
        text = self._llms.replace(PLACE, self._origin(request))
        return _answer(request, text.encode(), "text/plain")

    async def _get_index(self, request: web.Request) -> web.Response:
        origin = self._origin(request)
        skills = []
        for name, source in self._skills.items():
            text = source.replace(PLACE, origin)
            skills.append(
                {
                    "name": name,
                    "type": "skill-md",
                    "description": parse_skill(text).description,
                    "url": SKILL_PATH.format(name=name),
                    "digest": f"sha256:{_digest(text.encode())}",
                }
            )
        body = json_text.dumps({"$schema": SCHEMA, "skills": skills}, indent=2)
        return _answer(request, body.encode(), "application/json")

    async def _get_skill(self, request: web.Request) -> web.Response:
        origin = self._origin(request)
        source = self._skills.get(request.match_info["name"])
        if source is None:
            raise ApiError(404, "not_found", "there is no skill with this name")
        text = source.replace(PLACE, origin)
        return _answer(request, text.encode(), "text/markdown")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _answer(request: web.Request, data: bytes, kind: str) -> web.Response:
    """The text, or 304 when the caller has it.

    ``no-cache`` lets a client keep the text, but it must ask each time. An index and a
    skill of two versions of hagent would not have the same digest."""
    tag = _digest(data)
    headers = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"}
    known = {t.value for t in request.if_none_match or ()}
    if known & {tag, "*"}:
        response = web.Response(status=304, headers=headers)
    else:
        response = web.Response(
            body=data, content_type=kind, charset="utf-8", headers=headers
        )
    response.etag = tag
    return response
