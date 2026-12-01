"""The code commit time of a code agent (TASK-85).

A commit by the agent (``agent_git.commit``) sets ``code_commit`` and moves
``changed_at``. A brain commit of the app and an operator rendering of the
protected files do not. A definition change still moves ``changed_at``
through ``updated_at``. The value is in the database, so it survives a
restart of the app.
"""

from __future__ import annotations

import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent
from hagent_app.agents.store import get_agent
from hagent_app.app import App, AppContext
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.repos import ReposComponent, RepoService, agent_git
from hagent_app.repos.brain import CHAT_FILE
from hagent_app.repos.git import BRANCH_REF
from hagent_app.settings import SettingsComponent
from helpers.agents import definition
from helpers.fake_ha import FakeHA

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")


@dataclass
class Rig:
    session: aiohttp.ClientSession
    base: str
    ctx: AppContext
    repos: ReposComponent

    @property
    def service(self) -> RepoService:
        service = self.repos.service
        assert service is not None
        return service

    async def call(self, method: str, path: str, body: Any = None) -> Any:
        async with self.session.request(method, self.base + path, json=body) as resp:
            data = await resp.json()
            assert resp.status in {200, 201}, data
            return data

    async def summary(self, agent_id: str) -> dict[str, Any]:
        data = await self.call("GET", "/api/agents")
        found = [a for a in data["agents"] if a["id"] == agent_id]
        assert len(found) == 1
        return found[0]  # type: ignore[no-any-return]

    async def commit(self, agent_id: str, path: str, text: str) -> str:
        """Write ``path`` in the tree and commit it as the agent."""
        agent = await self.ctx.db.run(lambda conn: get_agent(conn, agent_id))
        tree = self.service.paths(agent_id).tree
        (tree / path).write_text(text)
        result = await agent_git.commit(self.service, agent, f"Change {path}")
        assert result.sha is not None
        return result.sha


@asynccontextmanager
async def _rig(fake_ha: FakeHA, data_dir: Path) -> AsyncIterator[Rig]:
    config = Config(ha_url=fake_ha.url, ha_token=fake_ha.token, data_dir=data_dir)
    http = HttpServer(host="127.0.0.1", port=0)
    settings = SettingsComponent(http.events)
    http.add_routes(settings.routes())
    agents = AgentsComponent(http.events, code_agents=settings.code_agents)
    http.add_routes(agents.routes())
    repos = ReposComponent(http.events)
    app = App(config, [settings, agents, repos, http])
    ctx = await app.start()
    try:
        async with aiohttp.ClientSession() as session:
            yield Rig(session, f"http://127.0.0.1:{http.port}", ctx, repos)
    finally:
        await app.stop()


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text)


async def test_agent_commit_moves_changed_and_survives_a_restart(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """AC1, AC3 and AC4."""
    async with _rig(fake_ha, tmp_path) as rig:
        await rig.call("PATCH", "/api/settings", {"code_agents": True})
        created = await rig.call(
            "POST", "/api/agents", {"definition": definition(kind="code")}
        )
        await rig.repos.idle()
        agent_id = created["id"]
        assert created["code_commit"] is None
        assert created["changed_at"] == created["updated_at"]

        sha = await rig.commit(agent_id, "knowledge/notes.md", "A note.\n")
        row = await rig.summary(agent_id)
        assert row["code_commit"]["sha"] == sha
        assert row["updated_at"] == created["updated_at"]
        assert row["changed_at"] == row["code_commit"]["at"]
        assert _time(row["changed_at"]) > _time(row["updated_at"])
        detail = await rig.call("GET", f"/api/agents/{agent_id}")
        assert detail["code_commit"] == row["code_commit"]

        # A commit with no change records nothing.
        agent = await rig.ctx.db.run(lambda conn: get_agent(conn, agent_id))
        assert (await agent_git.commit(rig.service, agent, "Again")).sha is None
        assert (await rig.summary(agent_id))["code_commit"] == row["code_commit"]

    async with _rig(fake_ha, tmp_path) as rig:
        after = await rig.summary(agent_id)
        assert after["code_commit"] == row["code_commit"]
        assert after["changed_at"] == row["changed_at"]


async def test_app_and_operator_commits_do_not_move_the_code_commit(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """AC2."""
    async with _rig(fake_ha, tmp_path) as rig:
        await rig.call("PATCH", "/api/settings", {"code_agents": True})
        created = await rig.call(
            "POST", "/api/agents", {"definition": definition(kind="code")}
        )
        await rig.repos.idle()
        agent_id = created["id"]
        sha = await rig.commit(agent_id, "knowledge/notes.md", "A note.\n")
        before = await rig.summary(agent_id)
        git = rig.service.git(agent_id)

        # A brain commit of the app.
        await rig.service.ensure_brain(agent_id)
        tree = rig.service.paths(agent_id).tree
        (tree / CHAT_FILE).write_text("{}\n")
        assert await rig.service.commit_brain(agent_id, "Store the chat") is not None
        assert (await rig.summary(agent_id))["code_commit"] == before["code_commit"]

        # An operator rendering of core.toml and OPERATOR.md. The definition
        # change moves changed_at through updated_at, not code_commit.
        new = dict(created["definition"])
        new["budget"] = {"daily_usd": 2.5}
        new["operator_instructions"] = "Ask before you heat."
        updated = await rig.call(
            "PUT",
            f"/api/agents/{agent_id}",
            {"definition": new, "base_version": created["version"]},
        )
        await rig.repos.idle()
        log = await git.text("log", "-1", "--format=%an", BRANCH_REF)
        assert log.strip() == "operator"
        after = await rig.summary(agent_id)
        assert after["code_commit"] == {"sha": sha, "at": before["code_commit"]["at"]}
        assert after["changed_at"] == updated["updated_at"]
        assert _time(after["changed_at"]) > _time(before["changed_at"])
