"""The texts for a program that knows only the address of hagent (TASK-298)."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest
from hagent_app.outside.access import PERMISSIONS
from hagent_app.outside.discovery import INDEX_PATH, PLACE, SKILLS
from hagent_app.outside.mcp import TOOLS
from hagent_app.outside.remote import hagent_remote
from hagent_app.skills.format import parse_skill
from helpers.fake_ha import FakeHA
from test_login import UI, _options, _running
from test_outside import AGENT, Outside
from test_outside import out as out  # noqa: PLC0414 - the fixture

FOLDER = Path(hagent_remote.__file__).parents[1] / "discovery"
FILES = [FOLDER / "llms.txt", *(FOLDER / f"skills/{n}/SKILL.md" for n in SKILLS)]
TEXTS = {str(p.relative_to(FOLDER)): p.read_text(encoding="utf-8") for p in FILES}
SKILL_PATHS = [f"/.well-known/agent-skills/{name}/SKILL.md" for name in SKILLS]
PATHS = ["/llms.txt", INDEX_PATH, *SKILL_PATHS]


async def _get(out: Outside, path: str, **headers: str) -> tuple[Any, bytes]:
    response = await out.env.browser().send("GET", path, headers)
    return response, await response.read()


# ------------------------------------------------------------------ the routes


async def test_the_index_lists_each_skill_with_its_digest(out: Outside) -> None:
    response, body = await _get(out, INDEX_PATH)
    assert (response.status, response.content_type) == (200, "application/json")
    index = json.loads(body)
    assert set(index) == {"$schema", "skills"}
    assert index["$schema"] == (
        "https://schemas.agentskills.io/discovery/0.2.0/schema.json"
    )
    assert [s["name"] for s in index["skills"]] == list(SKILLS)
    for entry in index["skills"]:
        assert set(entry) == {"name", "type", "description", "url", "digest"}
        assert entry["type"] == "skill-md"
        skill, data = await _get(out, entry["url"])
        assert (skill.status, skill.content_type) == (200, "text/markdown")
        assert entry["digest"] == f"sha256:{hashlib.sha256(data).hexdigest()}"
        # ``parse_skill`` checks the rules of the format.
        doc = parse_skill(data.decode())
        assert (doc.name, doc.description) == (entry["name"], entry["description"])
        assert " Use when " in doc.description
        assert UI in doc.description


@pytest.mark.parametrize(
    "path",
    [
        "/.well-known/agent-skills/other/SKILL.md",
        "/.well-known/agent-skills/hagent-connect/other.md",
        "/.well-known/agent-skills/hagent-connect",
        "/.well-known/agent-skills/..%2Fhagent-connect/SKILL.md",
        "/.well-known/agent-skills/",
        "/.well-known/skills/index.json",
    ],
)
async def test_an_unknown_skill_does_not_exist(out: Outside, path: str) -> None:
    response, _ = await _get(out, path)
    assert (response.status, response.content_type) == (404, "application/json")


@pytest.mark.parametrize("path", PATHS)
async def test_the_texts_hold_nothing_of_the_installation(
    out: Outside, path: str
) -> None:
    """No session is necessary, and each answer is the file with the address."""
    before = (await _get(out, path))[1]
    await out.connected()
    person = await out.env.signed_in()
    after = await (await person.send("GET", path)).read()
    assert before == after
    name = path.removeprefix("/.well-known/agent-").removeprefix("/")
    if name in TEXTS:
        assert before.decode() == TEXTS[name].replace(PLACE, UI)
    for private in (AGENT, "Garden <i>", "ha.example", "Person"):
        assert private.encode() not in before


@pytest.mark.parametrize("path", PATHS)
async def test_the_address_never_comes_from_the_caller(out: Outside, path: str) -> None:
    headers = {"X-Forwarded-Host": "evil.example", "Forwarded": "host=evil.example"}
    response, body = await _get(out, path, **headers)
    assert response.status == 200
    assert b"evil.example" not in body
    assert PLACE.encode() + b"/" not in body
    response, body = await _get(out, path, Host="evil.example")
    assert (response.status, response.content_type) == (404, "application/json")
    assert b"evil.example" not in body


async def test_without_the_login_there_is_no_text(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    async with _running(fake_ha, tmp_path, _options()) as env:
        for path in PATHS:
            response = await env.browser().send("GET", path)
            assert response.status == 404
            assert "login" in (await response.json())["error"]["message"]


# ------------------------------------------------------------------ the texts


def test_the_tables_are_the_ones_of_the_program_and_the_tools() -> None:
    messages = TEXTS["skills/hagent-messages/SKILL.md"]
    tools = {
        name: set(re.findall(r"`([a-z_]+)`", arguments))
        for name, arguments in re.findall(
            r"^\| `([a-z_]+)` \| (.+) \|$", messages, re.M
        )
    }
    known = {t.name: set(t.schema["properties"]) for t in TOOLS}
    assert tools == known
    codes = {int(n) for n in re.findall(r"^\| (\d) \| ", messages, re.M)}
    assert codes == {
        0,
        hagent_remote.REFUSED,
        hagent_remote.USAGE,
        hagent_remote.SIGN_IN,
        hagent_remote.NO_ANSWER,
        hagent_remote.NOT_FINISHED,
        hagent_remote.AGENT_FAILED,
    }
    connect = TEXTS["skills/hagent-connect/SKILL.md"]
    assert re.findall(r"^\| `([a-z]+)` \| ", connect, re.M) == list(PERMISSIONS)
