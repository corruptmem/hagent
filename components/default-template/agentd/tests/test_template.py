"""The manifest of the template, and the choices of the operator."""

from __future__ import annotations

import asyncio
import io
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fake_channel import FakeChannel
from fake_provider import MESSAGES
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo
from test_agent import FakeModel, Reply, _do, _metadata, _returned, settings
from test_prompt_cache import Chat, _marks, _read, _written

from agent_cli import app
from agent_cli.args import parse
from agent_cli.settings import INSTRUCTIONS, SKILLS, Settings
from agent_cli.template import (
    OPTIONS,
    Choices,
    choices,
    manifest,
    settings_of,
)
from agent_cli.terminal import Front

__all__ = ["settings"]
ENV_FILE = SKILLS.parent / "settings.env"
BUILT_IN = sorted(file.parent.name for file in SKILLS.glob("*/SKILL.md"))


def _choose(folder: Path, **data: Any) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "template.json").write_text(json.dumps({"definition_version": 7, **data}))


def _skill(folder: Path, name: str, metadata: str = "", text: str = "Text.") -> None:
    (folder / name).mkdir(parents=True)
    (folder / name / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: How to {name}.\nmetadata:\n  title: T\n"
        f"  summary: S\n{metadata}---\n{text}\n"
    )


# ------------------------------------------------------------- the manifest


def test_the_manifest_names_each_skill_of_the_folder() -> None:
    found = manifest()
    assert found["manifest"] == 1
    assert found["name"]
    assert [skill["name"] for skill in found["skills"]] == BUILT_IN
    assert BUILT_IN
    for skill in found["skills"]:
        assert set(skill) == {"name", "title", "description", "default"}
        assert 0 < len(skill["title"]) <= 60
        assert 0 < len(skill["description"]) <= 300
        assert isinstance(skill["default"], bool)
    assert json.loads(json.dumps(found)) == found


@pytest.mark.parametrize("name", BUILT_IN)
def test_a_skill_is_short_and_names_only_files_that_exist(name: str) -> None:
    text = (SKILLS / name / "SKILL.md").read_text()
    assert len(text.splitlines()) <= 160
    for file in re.findall(rf"/srv/agent/skills/({name}/[\w./-]+\w)", text):
        assert (SKILLS / file).is_file(), file


@pytest.mark.parametrize("name", BUILT_IN)
def test_no_skill_names_another_one(name: str) -> None:
    """The operator can switch the other one off. The agent then loaded it, or read its
    files (TASK-297)."""
    others = [other for other in BUILT_IN if other != name]
    for file in sorted((SKILLS / name).rglob("*")):
        if file.is_file() and file.suffix in {".md", ".py", ".sh"}:
            text = file.read_text()
            assert not [other for other in others if other in text], file


def test_the_instructions_name_no_skill() -> None:
    """The operator can switch each one off. The program adds the ones that are on."""
    text = INSTRUCTIONS.read_text()
    assert not [name for name in BUILT_IN if name in text]
    assert "/srv/agent/skills" not in text


@pytest.mark.parametrize(
    "rule",
    [
        # Services and events
        "Never read `default` from the shell or from a service",
        "Never let code do this with a list of words or a pattern",
        "Test each service and each watcher before you say that it works",
        "It acks an item only after the work is done",
        "Never bind a service to `agentd.service`",
        "The clock is UTC",
        # The own program
        "When the save fails, change nothing and tell the operator",
        "hagent-cli version save",
        "import agentd, agent_cli.__main__",
        "systemd-run --on-active=20 systemctl reload agentd",
        "Do not change your model without the agreement of the operator",
        # The own history
        "Do not change or delete them",
        "Never change your context to hide a mistake or a word of the operator",
        # The shell
        "Look at a path before you delete it",
    ],
)
def test_the_instructions_have_the_safety_rules_of_the_skills(rule: str) -> None:
    """The operator can switch each skill off."""
    assert rule in " ".join(INSTRUCTIONS.read_text().split())


def test_each_section_that_the_instructions_name_exists() -> None:
    text = " ".join(INSTRUCTIONS.read_text().split())
    named = re.findall(r'[Ss]ee "([^"]+)"', text)
    sections = re.findall(r"^#+ (.+)$", INSTRUCTIONS.read_text(), re.MULTILINE)
    assert named
    assert {name for name in named if name != "Principles"} <= set(sections)


def test_the_programs_of_the_skills_are_python() -> None:
    files = sorted(SKILLS.glob("*/*.py"))
    assert files
    for file in files:
        compile(file.read_text(), file, "exec")


def test_the_defaults_of_the_manifest_are_the_ones_of_the_settings() -> None:
    defaults = {str(o["key"]): o["default"] for o in OPTIONS}
    given = {key: str(value) for key, value in defaults.items() if value is not None}
    assert Settings.from_env(given) == Settings()
    for option in OPTIONS:
        if option["type"] == "choice":
            assert option["default"] in [c["value"] for c in option["choices"]]
        if option["type"] == "number":
            assert option["min"] <= option["default"] <= option["max"]
            assert option["integer"] is True


def test_settings_env_names_each_setting_and_sets_none() -> None:
    lines = ENV_FILE.read_text().splitlines()
    assert all(line.startswith("#") for line in lines)
    for option in OPTIONS:
        default = "" if option["default"] is None else option["default"]
        assert f"# {option['key']}={default}" in lines


# ------------------------------------------------------------- the settings


def test_a_choice_applies_when_settings_env_does_not_set_it(tmp_path: Path) -> None:
    _choose(
        tmp_path,
        settings={
            "AGENTD_HISTORY_TOKENS": "30000",
            "AGENTD_MAX_TOKENS": 8192.0,
            "AGENTD_MODEL": "openai/chosen",
            "AGENTD_EFFORT": None,
            "AGENTD_STATE": "/elsewhere",
            "OPENAI_BASE_URL": "http://stranger",
        },
    )
    env = {"AGENTD_METADATA": str(tmp_path), "AGENTD_MODEL": ""}
    found = settings_of(env)
    assert found.history_tokens == 30_000
    assert found.max_tokens == 8192
    assert found.model == "openai/chosen"
    assert found.effort == ""
    # Only the settings of the manifest: a choice changes no path and no address.
    assert found.state == Settings().state
    assert found.openai_base_url == Settings().openai_base_url

    env |= {"AGENTD_MODEL": "openai/own", "AGENTD_HISTORY_TOKENS": "9000"}
    found = settings_of(env)
    assert found.model == "openai/own"
    assert found.history_tokens == 9000
    assert found.max_tokens == 8192


@pytest.mark.parametrize("text", [None, "{", "[]", '{"skills": [], "settings": 3}'])
def test_without_a_good_file_all_defaults_apply(
    tmp_path: Path, text: str | None
) -> None:
    if text is not None:
        (tmp_path / "template.json").write_text(text)
    assert choices(tmp_path) == Choices()
    found = settings_of({"AGENTD_METADATA": str(tmp_path)})
    assert found == Settings(metadata=tmp_path)


async def test_the_program_starts_again_for_new_settings_and_not_in_a_turn(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(app, "SETTINGS_SECONDS", 0.01)
    fake = FakeChannel()
    _choose(settings.metadata, skills={"systemd-services": False})
    go = asyncio.Event()
    started = asyncio.Event()

    def script(_messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        started.set()
        return "Done." if go.is_set() else {"shell": {"command": "sleep 0.1"}}

    model = FakeModel(script)
    options = parse(["--session", "main", "--inbox", "default", "--no-tty"])
    item = fake.put("message", {"text": "Hi."})
    front = Front(io.StringIO())
    running = asyncio.create_task(
        app.run(options, settings, fake.channel(), model.make, front)
    )
    try:
        await asyncio.wait_for(started.wait(), 10)
        # A choice of a skill needs no new start.
        _choose(settings.metadata, skills={"systemd-services": True})
        await asyncio.sleep(0.2)
        _choose(settings.metadata, settings={"AGENTD_HISTORY_TOKENS": "30000"})
        await asyncio.sleep(0.3)
        assert not running.done()
        go.set()
        assert await asyncio.wait_for(running, 20) == app.WORKED
        assert fake.state(item) == "acked"
    finally:
        running.cancel()


# ------------------------------------------------------------- the skills


async def _instructions(settings: Settings, fake: FakeChannel) -> str:
    item = fake.put("message", {"text": "Hi."})
    model = await _do(settings, fake, lambda *_: "Hello.", item)
    return model.info[0].instructions or ""


async def test_the_agent_offers_the_skills_that_are_on(
    settings: Settings, tmp_path: Path
) -> None:
    own = tmp_path / "own"
    _skill(own, "one")
    _skill(own, "two")
    _skill(own, "three", "  default: off\n")
    _skill(own, "four", "  default: off\n")
    settings = replace(settings, skills=own)
    fake = FakeChannel()
    # An older app: no file, so each default applies.
    text = await _instructions(settings, fake)
    assert "How to one." in text
    assert "How to two." in text
    assert "How to three." not in text

    _metadata(settings.metadata, trusted=True)
    _choose(settings.metadata, skills={"two": False, "three": True, "gone": False})
    text = await _instructions(settings, fake)
    assert "How to one." in text
    assert "How to two." not in text
    assert "How to three." in text
    assert "How to four." not in text
    # The skill of hagent is there as before.
    assert "How to heat." in text


async def test_the_agent_hears_only_of_the_skills_that_are_on(
    settings: Settings,
) -> None:
    settings = replace(settings, skills=SKILLS, instructions=INSTRUCTIONS)
    fake = FakeChannel()
    text = await _instructions(settings, fake)
    assert all(f"\n- `{name}`: " in text for name in BUILT_IN)

    off, *on = BUILT_IN
    _choose(settings.metadata, skills={off: False})
    text = await _instructions(settings, fake)
    assert f"\n- `{off}`: " not in text
    assert all(f"\n- `{name}`: " in text for name in on)
    assert f"switched off: `{off}`. Do not load them" in " ".join(text.split())
    assert text.count(off) == 1

    _choose(settings.metadata, skills=dict.fromkeys(BUILT_IN, False))
    text = await _instructions(settings, fake)
    assert "Never bind a service" in " ".join(text.split())
    assert "load_capability" not in text
    assert "\n- `" not in text.partition("# Your skills")[2]
    assert all(text.count(name) == 1 for name in BUILT_IN)


async def test_a_refused_load_shows_as_one_in_the_steps(
    settings: Settings, tmp_path: Path
) -> None:
    own = tmp_path / "own"
    _skill(own, "one")
    _skill(own, "two")
    _choose(settings.metadata, skills={"two": False})
    settings = replace(settings, skills=own)

    calls = iter(["two", "one"])

    def script(_messages: list[ModelMessage], _info: AgentInfo) -> Reply:
        name = next(calls, None)
        return {"load_capability": {"id": name}} if name else "Done."

    fake = FakeChannel()
    await _do(settings, fake, script, fake.put("message", {"text": "Hi."}))
    steps = [m["text"] for m in fake.posted("step")]
    assert steps == [
        "Did not load the skill two",
        "Read the skill one",
    ]


async def test_a_skill_of_hagent_replaces_one_of_the_template(
    settings: Settings, tmp_path: Path
) -> None:
    own = tmp_path / "own"
    _skill(own, "heating", text="The one of the template.")
    _metadata(settings.metadata, trusted=True)
    settings = replace(settings, skills=own)
    seen: list[str] = []

    def script(messages: list[ModelMessage], info: AgentInfo) -> Reply:
        if _returned(messages) is None:
            return {"load_capability": {"id": "heating"}}
        seen.append(str(messages) + (info.instructions or ""))
        return "Done."

    fake = FakeChannel()
    await _do(settings, fake, script, fake.put("message", {"text": "Hi."}))
    assert "Use the pump." in seen[0]
    assert "The one of the template." not in seen[0]


async def test_the_skills_keep_the_prompt_cache(settings: Settings) -> None:
    """Anthropic takes 4 marks at most, and the list of the skills has one."""
    _metadata(settings.metadata, trusted=True)
    chat = Chat(replace(settings, skills=SKILLS))
    first, second = await chat.turn()
    assert _read(second) == _written(first) > 0
    third, _ = await chat.turn()
    assert _read(third) == _read(second) + _written(second)
    for body in chat.provider.bodies(MESSAGES):
        assert BUILT_IN[0] in json.dumps(body["system"])
        assert len(_marks(body)) <= 4


# The agent can edit its skills, so each of these can be there.
BROKEN: dict[str, bytes] = {
    "bad-yaml": b"---\nname: [x\ndescription: d\n---\nText.\n",
    "tab-yaml": b"---\nname: tab-yaml\n\tdescription: d\n---\nText.\n",
    "colon-yaml": b"---\nname: colon-yaml\ndescription: Use it: now\n---\nText.\n",
    "no-front": b"Text.\n",
    "open-front": b"---\nname: open-front\n",
    "empty": b"",
    "not-text": b"---\nname: not-text\ndescription: \xff\xfe\n---\nText.\n",
    "other-name": b"---\nname: zzz\ndescription: d\n---\nText.\n",
    "no-description": b"---\nname: no-description\n---\nText.\n",
    "a-list": b"---\n- a\n---\nText.\n",
    "a-word": b"---\nname: a-word\ndescription: d\nmetadata: hi\n---\nText.\n",
}


@pytest.mark.parametrize("name", [*BROKEN, "a-folder", "a-lost-link", "all"])
async def test_a_broken_skill_of_the_agent_stops_no_turn(
    settings: Settings, tmp_path: Path, name: str
) -> None:
    own = tmp_path / "own"
    _skill(own, "good")
    for one in BROKEN if name == "all" else [name]:
        (own / one).mkdir()
        file = own / one / "SKILL.md"
        if one == "a-folder":
            file.mkdir()
        elif one == "a-lost-link":
            file.symlink_to(tmp_path / "gone")
        else:
            file.write_bytes(BROKEN[one])
    fake = FakeChannel()
    text = await _instructions(replace(settings, skills=own), fake)
    # The turn has its answer, and the other skill is there.
    assert "How to good." in text
