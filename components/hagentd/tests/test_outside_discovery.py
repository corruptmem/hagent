"""The texts for a program that knows only the address of hagent (TASK-298)."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from hagent_app.outside.access import PERMISSIONS
from hagent_app.outside.discovery import INDEX_PATH, PLACE, SKILLS
from hagent_app.outside.mcp import TOOLS
from hagent_app.outside.remote import hagent_remote
from hagent_app.outside.service import MAX_CALLS, MAX_FILE, MAX_MESSAGES, MAX_TEXT
from hagent_app.skills.format import parse_skill
from helpers.fake_ha import FakeHA
from test_login import PAGE, UI, _options, _running
from test_outside import AGENT, Outside
from test_outside import out as out  # noqa: PLC0414 - the fixture

FOLDER = Path(hagent_remote.__file__).parents[1] / "discovery"
FILES = [FOLDER / "llms.txt", *(FOLDER / f"skills/{n}/SKILL.md" for n in SKILLS)]
TEXTS = {str(p.relative_to(FOLDER)): p.read_text(encoding="utf-8") for p in FILES}
ALL = "\n".join(TEXTS.values())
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


async def test_llms_txt_has_its_format_and_links_to_each_skill(out: Outside) -> None:
    response, body = await _get(out, "/llms.txt")
    assert (response.status, response.content_type) == (200, "text/plain")
    text = body.decode()
    lines = text.splitlines()
    assert lines[0] == "# hagent"
    assert [line for line in lines if line.startswith("# ")] == ["# hagent"]
    assert lines[2].startswith("> ")
    assert f"Base URL: {UI}/" in lines
    top, *sections = text.split("\n## ")
    assert "Base URL" in top
    for word in ("hagent-remote", "MCP", "git"):
        assert f"**{word}**" in top
    links = []
    for section in sections:
        found = re.findall(r"^- \[[^]]+\]\(([^)]+)\): .+$", section, re.M)
        assert len(found) == section.count("\n- ")
        links += found
    assert links == [UI + p for p in (*SKILL_PATHS, INDEX_PATH, "/hagent-remote")]
    for link in links:
        assert (await _get(out, link.removeprefix(UI)))[0].status == 200


@pytest.mark.parametrize("path", PATHS)
async def test_a_client_can_ask_again_for_the_same_text(
    out: Outside, path: str
) -> None:
    response, body = await _get(out, path)
    assert response.headers["Cache-Control"] == "no-cache"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    head = await out.env.browser().send("HEAD", path)
    assert (head.status, await head.read()) == (200, b"")
    for name in ("Content-Type", "Content-Length", "ETag", "Cache-Control"):
        assert head.headers[name] == response.headers[name]
    assert int(head.headers["Content-Length"]) == len(body)
    tag = response.headers["ETag"]
    again, empty = await _get(out, path, **{"If-None-Match": f'"x", W/{tag}'})
    assert (again.status, empty, again.headers["ETag"]) == (304, b"", tag)
    assert (await _get(out, path, **{"If-None-Match": '"x"'}))[0].status == 200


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


async def test_the_first_answer_leads_a_program_to_the_texts(out: Outside) -> None:
    browser = out.env.browser()
    refused = await browser.send("GET", "/")
    assert refused.status == 401
    assert "/llms.txt" in (await refused.json())["error"]["message"]
    first = await browser.send("GET", "/", PAGE)
    page = await browser.send("GET", first.headers["Location"], PAGE)
    assert '<link rel="describedby" type="text/plain" href="/llms.txt">' in (
        await page.text()
    )


# ------------------------------------------------------------------ the texts


_BLOCK = re.compile(r"^```sh\n(.*?)^```", re.M | re.S)


def _commands(lines: Iterable[str]) -> Iterator[list[str]]:
    """The arguments of each ``hagent-remote`` command in the lines."""
    for line in lines:
        words = shlex.split(line)
        for index, word in enumerate(words):
            if word.rpartition("/")[2] == "hagent-remote" and (
                index == 0 or words[index - 1] == "|"
            ):
                yield words[index + 1 :]


def _in_blocks(text: str) -> list[list[str]]:
    lines = [line for block in _BLOCK.findall(text) for line in block.splitlines()]
    return list(_commands(lines))


def _in_prose(text: str) -> list[list[str]]:
    """Also the name of the program alone, and a command with no arguments."""
    return list(_commands(re.findall(r"`([^`\n]+)`", _BLOCK.sub("", text))))


def _names() -> dict[str, argparse.ArgumentParser]:
    actions = hagent_remote.parser()._actions
    [found] = [a.choices for a in actions if a.dest == "command"]
    return dict(cast("dict[str, argparse.ArgumentParser]", found))


@pytest.mark.parametrize("name", TEXTS)
def test_the_program_knows_each_command_of_the_texts(name: str) -> None:
    prose = [c for c in _in_prose(TEXTS[name]) if c]
    assert {c[0] for c in prose} <= set(_names())
    whole = _in_blocks(TEXTS[name]) + [c for c in prose if len(c) > 1]
    assert prose or whole
    for command in whole:
        # An unknown command or option ends the parser with SystemExit.
        args = hagent_remote.parser().parse_args(command)
        if args.command == "login":
            assert args.url == PLACE
            assert set(args.permissions.split(",")) <= set(PERMISSIONS)


def test_the_texts_name_only_options_that_exist_and_each_command() -> None:
    options = {o for p in _names().values() for o in p._option_string_actions}
    named = re.findall(r"`(--?[a-z][a-z-]*)`", _BLOCK.sub("", ALL))
    assert "--wait" in named
    assert set(named) <= options
    used = {c[0] for c in _in_blocks(ALL)}
    # The texts name these only in the prose, or not at all.
    assert set(_names()) - used == {"logout", "git-credential"}


def test_a_wrong_command_fails_the_check() -> None:
    [command] = _in_prose("Run `hagent-remote send A b --forever`.")
    with pytest.raises(SystemExit):
        hagent_remote.parser().parse_args(command)


def test_the_tables_are_the_ones_of_the_program_and_the_tools() -> None:
    messages = TEXTS["skills/hagent-messages/SKILL.md"]
    tools = {
        name: set(re.findall(r"`([a-z_]+)`", arguments))
        for name, arguments in re.findall(
            r"^\| `([a-z_]+)` \| (.+) \|$", messages, re.M
        )
    }
    known = {t.name: set(t.schema["properties"]) for t in TOOLS}
    # The skill about changes has the proposals.
    assert known.pop("list_proposals") == set()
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


def test_the_limits_in_the_texts_are_the_ones_of_the_app() -> None:
    assert f"at most {MAX_TEXT} characters" in ALL
    assert f"at most {MAX_FILE // 1024} KiB" in ALL
    assert f"{MAX_CALLS} calls in a minute and send {MAX_MESSAGES} messages" in ALL
