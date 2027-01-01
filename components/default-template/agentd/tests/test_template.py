"""The manifest of the template, and the choices of the operator."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fake_channel import FakeChannel
from folders import inbox_folder, main_folder
from manifest import manifest
from test_agent import FakeModel, _do, _metadata, settings

from agent_cli.channel import Item
from agent_cli.options import Choices, TemplateSettings, choices, settings_of
from agent_cli.settings import INSTRUCTIONS, SKILLS, Settings
from agent_cli.store import InboxFiles, Session
from agent_cli.turns import Turns

__all__ = ["settings"]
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


# ------------------------------------------------------------- the settings


def test_a_choice_applies_when_settings_env_does_not_set_it(tmp_path: Path) -> None:
    _choose(
        tmp_path,
        settings={
            "AGENTD_HISTORY_TOKENS": "30000",
            "AGENTD_SMALL_MODEL": "openai/small",
            "AGENTD_MAX_TOKENS": 8192.0,
            "AGENTD_MODEL": "openai/chosen",
            "AGENTD_EFFORT": None,
            "AGENTD_STATE": "/elsewhere",
            "OPENAI_BASE_URL": "http://stranger",
        },
    )
    env = {"AGENTD_METADATA": str(tmp_path), "AGENTD_MODEL": ""}
    found = settings_of(env)
    assert found.small_model == "openai/small"
    assert found.max_tokens == 8192
    assert found.model == "openai/chosen"
    assert found.effort == ""
    # Only the settings of the manifest: a choice changes no path and no address.
    assert found.state == Settings().state
    assert found.openai_base_url == Settings().openai_base_url

    env |= {"AGENTD_MODEL": "openai/own", "AGENTD_SMALL_MODEL": "off"}
    found = settings_of(env)
    assert found.model == "openai/own"
    assert found.small_model == "off"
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


async def test_the_next_message_uses_the_new_settings_in_the_same_process(
    settings: Settings,
) -> None:
    fake = FakeChannel()
    chosen = TemplateSettings({"AGENTD_METADATA": str(settings.metadata)})
    channel = fake.channel()
    model = FakeModel(lambda *_: "Done.")
    turns = Turns(
        settings,
        channel,
        model.make,
        Session(main_folder(settings)),
        InboxFiles(inbox_folder(settings)),
        refresh_settings=lambda: replace(settings, model=chosen().model),
    )
    scheduled = ["openai/first", "openai/second", "openai/third"]
    for key in scheduled:
        _choose(settings.metadata, settings={"AGENTD_MODEL": key})
        ident = fake.put(
            "message", {"text": "Hi", "options": {"agentd_model": "default"}}
        )
        await turns.chat(Item.of(fake.items[ident], channel), reply=True)
    assert model.keys == scheduled
    assert [message["text"] for message in fake.posted()] == ["Done."] * len(scheduled)


def test_an_unreadable_file_keeps_the_last_settings(tmp_path: Path) -> None:
    load = TemplateSettings({"AGENTD_METADATA": str(tmp_path)})
    _choose(tmp_path, settings={"AGENTD_MODEL": "openai/chosen"})
    assert load().model == "openai/chosen"
    path = tmp_path / "template.json"
    path.write_text('{"settings":')
    assert load().model == "openai/chosen"
    path.unlink()
    assert load().model == "openai/chosen"
    _choose(tmp_path, settings={})
    assert load().model == ""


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
    assert "The operator switched off: `four`, `two`." in text
    # The skill of hagent is there as before.
    assert "How to heat." in text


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
