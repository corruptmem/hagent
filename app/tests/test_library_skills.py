"""TASK-115 phase 2: the library skills of code agents.

The selection is the definition field ``library_skills``. A new code agent
gets the installation default set. The library is read-only: each turn
loads it from a folder of the app, outside the tree of the agent.
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest import mock

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import App
from hagent_app.code.conversation import turn_skills
from hagent_app.code.tree_workspace import TreeBackend
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.settings import SettingsComponent
from hagent_app.skills_library import (
    DEFAULT_LIBRARY_SKILLS,
    LIBRARY,
    check_library,
    library_names,
)
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from pydantic import ValidationError


@dataclass
class Api:
    session: aiohttp.ClientSession
    base: str

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.session.request(method, self.base + path, json=body) as resp:
            return resp.status, await resp.json()

    async def create(self, **changes: Any) -> tuple[int, Any]:
        return await self.call(
            "POST", "/api/agents", {"definition": definition(**changes)}
        )


@pytest.fixture
async def api(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Api]:
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=tmp_path)
    http = HttpServer(host="127.0.0.1", port=0)
    settings = SettingsComponent(http.events)
    http.add_routes(settings.routes())
    agents = AgentsComponent(
        http.events,
        code_agents=settings.code_agents,
        library_default=settings.library_skills_default,
    )
    http.add_routes(agents.routes())
    app = App(config, [settings, agents, http])
    await app.start()
    try:
        async with aiohttp.ClientSession() as session:
            api = Api(session, f"http://127.0.0.1:{http.port}")
            status, _ = await api.call("PATCH", "/api/settings", {"code_agents": True})
            assert status == 200
            yield api
    finally:
        await app.stop()


# ------------------------------------------------------------ selection


async def test_a_new_code_agent_gets_the_installation_default_set(api: Api) -> None:
    status, data = await api.create(kind="code", operator_instructions="Rule.")
    assert status == 201, data
    assert data["definition"]["library_skills"] == list(DEFAULT_LIBRARY_SKILLS)
    status, _ = await api.call(
        "PATCH", "/api/settings", {"library_skills_default": ["agent-notes"]}
    )
    assert status == 200
    status, data = await api.create(
        kind="code", name="Second", operator_instructions="Rule."
    )
    assert status == 201, data
    assert data["definition"]["library_skills"] == ["agent-notes"]
    # An explicit selection stays, also an empty one.
    status, data = await api.create(
        kind="code", name="Third", operator_instructions="Rule.", library_skills=[]
    )
    assert status == 201, data
    assert data["definition"]["library_skills"] == []
    # A pipeline agent has no library skills.
    status, data = await api.create(name="Pipe")
    assert status == 201, data
    assert data["definition"]["library_skills"] is None


async def test_the_operator_changes_the_selection(api: Api) -> None:
    status, agent = await api.create(kind="code", operator_instructions="Rule.")
    assert status == 201, agent
    new = dict(agent["definition"], library_skills=["writing-plans"])
    status, data = await api.call(
        "PUT",
        f"/api/agents/{agent['id']}",
        {"definition": new, "base_version": agent["version"]},
    )
    assert status == 200, data
    assert data["definition"]["library_skills"] == ["writing-plans"]
    bad = dict(new, library_skills=["writing-plans", "no-such-skill"])
    status, data = await api.call(
        "PUT",
        f"/api/agents/{agent['id']}",
        {"definition": bad, "base_version": data["version"]},
    )
    assert status == 422, data
    assert data["error"]["details"][0]["loc"] == ["library_skills", 1], data


async def test_a_bad_default_set_is_refused(api: Api) -> None:
    for value in (["no-such-skill"], ["agent-notes", "agent-notes"]):
        status, data = await api.call(
            "PATCH", "/api/settings", {"library_skills_default": value}
        )
        assert status in {400, 422}, data
    status, data = await api.call("GET", "/api/settings")
    assert status == 200
    assert data["defaults"]["library_skills_default"] == list(DEFAULT_LIBRARY_SKILLS)


def test_the_definition_refuses_a_pipeline_selection_and_a_duplicate() -> None:
    with pytest.raises(ValidationError, match="library_skills is not a field"):
        AgentDefinition.from_json(
            json.dumps(definition(library_skills=["agent-notes"]))
        )
    with pytest.raises(ValidationError, match="named twice"):
        AgentDefinition.from_json(
            json.dumps(
                definition(
                    kind="code",
                    operator_instructions="Rule.",
                    library_skills=["agent-notes", "agent-notes"],
                )
            )
        )


async def test_the_route_lists_the_library(api: Api) -> None:
    status, data = await api.call("GET", "/api/agents/library-skills")
    assert status == 200, data
    names = [s["name"] for s in data["skills"]]
    assert names == sorted(library_names())
    assert set(DEFAULT_LIBRARY_SKILLS) <= set(names)
    by_name = {s["name"]: s for s in data["skills"]}
    assert by_name["systematic-debugging"]["license"].startswith("MIT")
    assert all(s["description"] for s in data["skills"])


# ------------------------------------------------------------ serving


async def test_library_skills_load_read_only_from_the_app_folder(
    tmp_path: Path,
) -> None:
    """AC #1: the selected skills come from the library folder, outside the
    tree, so no file tool of the agent reaches them. A name that the
    library does not have is skipped and never stops the turn."""
    tree = tmp_path / "tree"
    tree.mkdir()
    skills = turn_skills(library=("agent-notes", "no-such-skill"))
    catalog = await skills.load(TreeBackend(tree, "agent-a"))
    [skill] = [s for s in catalog.skills if s.name == "agent-notes"]
    assert not skill.in_run_workspace
    assert not LIBRARY.is_relative_to(tree)
    names = {s.name for s in catalog.skills}
    assert "systematic-debugging" not in names
    assert "no-such-skill" not in names
    # No selection: no library skill.
    catalog = await turn_skills().load(TreeBackend(tree, "agent-a"))
    assert not {s.name for s in catalog.skills} & library_names()


async def test_a_reset_code_agent_gets_the_default_set(api: Api) -> None:
    status, agent = await api.create(
        kind="code", operator_instructions="Rule.", library_skills=["agent-notes"]
    )
    assert status == 201, agent
    status, data = await api.call(
        "POST", f"/api/agents/{agent['id']}/reset", {"preview": True}
    )
    assert status == 200, data
    assert data["definition"]["library_skills"] == list(DEFAULT_LIBRARY_SKILLS)
    status, data = await api.call("POST", f"/api/agents/{agent['id']}/reset", {})
    assert status == 200, data
    assert data["definition"]["library_skills"] == list(DEFAULT_LIBRARY_SKILLS)


async def test_the_default_set_loads_cleanly_beside_the_app_skills(
    tmp_path: Path,
) -> None:
    """AC #3 on the serving path: each skill of the set of the live agents
    loads read-only next to the app skills, and nothing is skipped."""
    tree = tmp_path / "tree"
    tree.mkdir()
    catalog = await turn_skills(library=DEFAULT_LIBRARY_SKILLS).load(
        TreeBackend(tree, "agent-a")
    )
    names = {s.name for s in catalog.skills}
    assert set(DEFAULT_LIBRARY_SKILLS) <= names
    assert catalog.skipped == ()
    assert not any(s.in_run_workspace for s in catalog.skills)


async def test_a_stored_default_with_a_removed_skill_still_creates(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    """TASK-115 review: a stored default set that names a skill that a
    later release removed leaves the name out, with a warning, and the
    create works."""
    status, _ = await api.call(
        "PATCH", "/api/settings", {"library_skills_default": ["agent-notes"]}
    )
    assert status == 200
    with mock.patch(
        "hagent_app.skills_library.library_names",
        return_value=frozenset(library_names()) - {"agent-notes"},
    ):
        status, data = await api.create(kind="code", operator_instructions="Rule.")
    assert status == 201, data
    assert data["definition"]["library_skills"] == []
    assert "has no skill 'agent-notes'" in caplog.text


def test_a_missing_library_logs_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    assert check_library()
    monkeypatch.setattr("hagent_app.skills_library.LIBRARY", tmp_path / "none")
    with caplog.at_level(logging.ERROR):
        assert not check_library()
    assert "lacks the skills" in caplog.text
