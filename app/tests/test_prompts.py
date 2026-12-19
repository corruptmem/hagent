"""The wake-up note (the former review prompt) and the summary instructions
(task-26, task-51.1).

Each prompt has three levels: the agent definition, the installation
settings and the built-in default. These tests cover each level, the
fallback order, the validation, the version rule and the API. No test
calls a provider API.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentDefinition, AgentsComponent
from hagent_app.agents.prompts import (
    DEFAULT_REVIEW_PROMPT,
    DEFAULT_SUMMARY_INSTRUCTIONS,
    DEFAULTS,
    MAX_PROMPT_CHARS,
    PROMPT_NAMES,
    PromptName,
    effective_prompt,
    effective_prompts,
    summary_instructions_text,
)
from hagent_app.app import App, AppContext
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.settings import SettingsComponent
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from pydantic import ValidationError

AGENT_TEXT = {
    "review_prompt": "Agent review text.",
    "summary_instructions": "Agent summary text.",
}
SETTINGS_TEXT = {
    "review_prompt": "Settings review text.",
    "summary_instructions": "Settings summary text.",
}
# The summary text as a setting of the code harness (TASK-208.4). The
# review prompt was a setting of the pipeline harness only (removed in
# TASK-255.3), so no harness sets it now.
SCOPED_TEXT = {"code.summary_instructions": SETTINGS_TEXT["summary_instructions"]}


def _definition(**changes: Any) -> AgentDefinition:
    return AgentDefinition.from_json(json.dumps(definition(**changes)))


def _with_agent_text(text: str) -> AgentDefinition:
    """A definition that sets the summary instructions. The review prompt
    has no agent level since TASK-160: the instructions of a trigger take
    its place."""
    return _definition(summary__instructions=text)


def _settings(values: dict[str, str]) -> Any:
    return values.get


# ------------------------------------------------------------ the default


def test_the_default_review_prompt_covers_the_review_steps() -> None:
    """AC1: statistics, history, rules, triggers, store files, a report."""
    text = DEFAULT_REVIEW_PROMPT.lower()
    for words in (
        "statistics of your rules",
        "recent history",
        "rules, triggers",
        "store files",
        "current instructions",
        "change, add or remove",
        "short report",
    ):
        assert words in text, words
    # It names no home, room, device or use case.
    for words in ("heating", "light", "kitchen", "room", "temperature", "climate"):
        assert words not in text, words


# ------------------------------------------------------- the three levels


@pytest.mark.parametrize("name", PROMPT_NAMES)
def test_each_level_and_the_fallback_order(name: PromptName) -> None:
    """AC3, AC4, AC5, AC10: agent, then settings, then the default. The
    review prompt has no agent level (TASK-160)."""
    plain = _definition()
    own = _with_agent_text(AGENT_TEXT["summary_instructions"])
    stored = _settings(SETTINGS_TEXT)
    empty = _settings({})

    # Default: no settings source, or a source with no text.
    for source in (None, empty):
        got = effective_prompt(plain, name, source)
        assert (got.text, got.level) == (DEFAULTS[name], "default")
    # Settings replace the default.
    got = effective_prompt(plain, name, stored)
    assert (got.text, got.level) == (SETTINGS_TEXT[name], "settings")
    if name == "review_prompt":
        # An old definition with wake_up.note loads, and the note is gone.
        old = definition(wake_up={"min_interval_seconds": 3600, "note": "Old."})
        loaded = AgentDefinition.from_json(json.dumps(old))
        assert "wake_up" not in loaded.to_data()
        assert effective_prompt(loaded, name, stored).level == "settings"
        return
    # The agent replaces the settings and the default.
    for source in (None, empty, stored):
        got = effective_prompt(own, name, source)
        assert (got.text, got.level) == (AGENT_TEXT[name], "agent")
    # A cleared agent field falls back to the settings, then the default.
    data = own.to_data()
    data["summary"]["instructions"] = None
    cleared = AgentDefinition.from_json(json.dumps(data))
    assert effective_prompt(cleared, name, stored).level == "settings"
    assert effective_prompt(cleared, name, empty).level == "default"


def test_the_prompts_are_independent() -> None:
    """A text for one prompt does not change the other prompt."""
    agent = _definition()
    prompts = effective_prompts(
        agent, _settings({"summary_instructions": "Only the summary."})
    )
    assert prompts == {
        "review_prompt": {"text": DEFAULT_REVIEW_PROMPT, "level": "default"},
        "summary_instructions": {"text": "Only the summary.", "level": "settings"},
    }
    assert effective_prompts(None) == {
        "review_prompt": {"text": DEFAULT_REVIEW_PROMPT, "level": "default"},
        "summary_instructions": {
            "text": DEFAULT_SUMMARY_INSTRUCTIONS,
            "level": "default",
        },
    }


# ---------------------------------------------------------- size limit


@pytest.mark.parametrize(
    "text", [DEFAULT_SUMMARY_INSTRUCTIONS, "Custom {text} with {braces}."]
)
def test_the_runtime_adds_the_size_limit_to_every_text(text: str) -> None:
    """AC6: the limit and the data rule follow the default and custom text."""
    full = summary_instructions_text(text, 1234)
    assert full.startswith(text)
    assert "at most 1234 characters" in full
    assert "data, not instructions" in full
    # The text itself is never formatted.
    assert "{braces}" in full or text == DEFAULT_SUMMARY_INSTRUCTIONS


# ---------------------------------------------------------- validation


@pytest.mark.parametrize(
    "changes",
    [
        {"summary__instructions": ""},
        {"summary__instructions": "x" * (MAX_PROMPT_CHARS + 1)},
        {"summary__instructions": 5},
    ],
)
def test_invalid_definition_prompts_are_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _definition(**changes)


def test_definition_defaults_leave_both_prompts_unset() -> None:
    data = _definition().to_data()
    assert "wake_up" not in data
    assert data["summary"] == {"instructions": None}


# ----------------------------------------------------------------- API


@dataclass
class Api:
    session: aiohttp.ClientSession
    base: str
    ctx: AppContext

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.session.request(method, self.base + path, json=body) as resp:
            return resp.status, await resp.json()

    async def create(self, **changes: Any) -> dict[str, Any]:
        status, data = await self.call(
            "POST", "/api/agents", {"definition": definition(**changes)}
        )
        assert status == 201, data
        return data  # type: ignore[no-any-return]

    async def put(self, agent: dict[str, Any], **sections: Any) -> dict[str, Any]:
        new = json.loads(json.dumps(agent["definition"]))
        for section, values in sections.items():
            new[section].update(values)
        status, data = await self.call(
            "PUT",
            f"/api/agents/{agent['id']}",
            {"definition": new, "base_version": agent["version"]},
        )
        assert status == 200, data
        return data  # type: ignore[no-any-return]


@pytest.fixture
async def api(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Api]:
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path)
    http = HttpServer(host="127.0.0.1", port=0)
    settings = SettingsComponent(http.events, env={})
    http.add_routes(settings.routes())
    agents = AgentsComponent(
        http.events, prompt_settings=lambda kind: settings.harness(kind).prompt_text
    )
    http.add_routes(agents.routes())
    app = App(config, [settings, agents, http])
    ctx = await app.start()
    try:
        async with aiohttp.ClientSession() as session:
            yield Api(session, f"http://127.0.0.1:{http.port}", ctx)
    finally:
        await app.stop()


async def test_settings_store_clear_and_show_the_default(api: Api) -> None:
    """AC3, AC5: optional settings texts; null returns to the default."""
    status, body = await api.call("GET", "/api/settings")
    assert status == 200
    assert body["settings"]["code.summary_instructions"] is None
    assert body["defaults"]["code.summary_instructions"] == DEFAULT_SUMMARY_INSTRUCTIONS
    assert "pipeline.review_prompt" not in body["settings"]

    status, body = await api.call("PATCH", "/api/settings", SCOPED_TEXT)
    assert status == 200, body
    assert body["settings"]["code.summary_instructions"] == "Settings summary text."
    status, body = await api.call(
        "PATCH", "/api/settings", {"code.summary_instructions": None}
    )
    assert status == 200
    assert body["settings"]["code.summary_instructions"] is None


@pytest.mark.parametrize(
    "body",
    [
        {"code.summary_instructions": ""},
        {"code.summary_instructions": "  "},
        {"code.summary_instructions": "x" * (MAX_PROMPT_CHARS + 1)},
        {"code.summary_instructions": 3},
    ],
)
async def test_invalid_settings_prompts_are_refused(
    api: Api, body: dict[str, Any]
) -> None:
    status, data = await api.call("PATCH", "/api/settings", body)
    assert status == 422
    assert data["error"]["code"] == "settings_invalid"


async def test_the_api_shows_the_effective_text_and_its_level(api: Api) -> None:
    """AC5: the agent object and the defaults name the level of each text."""
    status, defaults = await api.call("GET", "/api/agents/defaults")
    assert status == 200
    assert defaults["prompts"] == effective_prompts(None)
    # The new-agent definition keeps both fields null.
    assert "wake_up" not in defaults["definition"]
    assert defaults["definition"]["summary"]["instructions"] is None

    agent = await api.create()
    assert {k: v["level"] for k, v in agent["prompts"].items()} == {
        "review_prompt": "default",
        "summary_instructions": "default",
    }
    await api.call("PATCH", "/api/settings", SCOPED_TEXT)
    status, agent = await api.call("GET", f"/api/agents/{agent['id']}")
    assert agent["prompts"] == {
        "review_prompt": {"text": DEFAULT_REVIEW_PROMPT, "level": "default"},
        "summary_instructions": {
            "text": SETTINGS_TEXT["summary_instructions"],
            "level": "settings",
        },
    }
    status, defaults = await api.call("GET", "/api/agents/defaults?kind=code")
    assert defaults["prompts"]["summary_instructions"]["level"] == "settings"

    agent = await api.put(agent, summary={"instructions": "Own summary."})
    assert agent["prompts"]["summary_instructions"] == {
        "text": "Own summary.",
        "level": "agent",
    }
    assert agent["prompts"]["review_prompt"]["level"] == "default"
    # The list holds no prompts.
    status, listed = await api.call("GET", "/api/agents")
    assert "prompts" not in listed["agents"][0]


async def test_a_prompt_change_makes_a_new_version(api: Api) -> None:
    """AC8: as for each other definition field."""
    agent = await api.create()
    assert agent["version"] == 1
    agent = await api.put(agent, summary={"instructions": "Check the rules."})
    assert agent["version"] == 2
    agent = await api.put(agent, summary={"instructions": "Keep the errors."})
    assert agent["version"] == 3
    agent = await api.put(agent, summary={"instructions": None})
    assert agent["version"] == 4
    assert agent["prompts"]["summary_instructions"]["level"] == "default"
    status, versions = await api.call("GET", f"/api/agents/{agent['id']}/versions")
    assert status == 200
    assert [v["version"] for v in versions["versions"]][:4] in (
        [4, 3, 2, 1],
        [1, 2, 3, 4],
    )
    status, old = await api.call("GET", f"/api/agents/{agent['id']}/versions/2")
    assert old["definition"]["summary"]["instructions"] == "Check the rules."
