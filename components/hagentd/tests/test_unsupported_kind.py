"""A stored agent of a removed kind.

The app removed the pipeline harness (TASK-255.3) and the code harness
(TASK-255.4). A database can still hold their agents: a definition with
``"kind": "pipeline"`` or ``"kind": "code"``, or an old definition with no
kind. Such an agent must not stop the app start or the
agent list. The app does not load it, and the list reports it as
unsupported.
"""

import asyncio
import json
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent, store
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import App, default_components
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.providers.service import ProvidersComponent
from hagent_app.scheduler.store import list_items
from hagent_app.skills.store import skill_users
from hagent_app.storage import Database
from helpers.fake_ha import FakeHA
from helpers.wait import polls

NOW = "2026-12-18T00:00:00+00:00"
PIPELINE_ID = "a" * 32
NO_KIND_ID = "b" * 32
CODE_ID = "c" * 32
_BASE = {
    "instructions": "Keep the rooms warm.",
    "models": {"chat": {"provider": "openai", "model": "gpt-5-mini"}},
}
# Fields of the code harness, which no definition has now.
_CODE = {
    **_BASE,
    "name": "Climate",
    "kind": "code",
    "mode": "live",
    "library_skills": ["charts"],
    "remote": {"url": "https://example.org/a.git", "auto_push": True},
    "trajectory_judge": {"enabled": True},
}


def _insert(
    conn: sqlite3.Connection, agent_id: str, definition: dict[str, Any]
) -> None:
    """Insert an agent row and its first version, as an older release did.
    The trigger ``agents_kind_on_create`` sets ``agents.kind``."""
    conn.execute(
        "INSERT INTO agents (id, name, enabled, current_version, created_at,"
        " updated_at) VALUES (?, ?, 1, 1, ?, ?)",
        (agent_id, definition["name"], NOW, NOW),
    )
    conn.execute(
        "INSERT INTO agent_versions (agent_id, version, definition, change,"
        " created_at) VALUES (?, 1, ?, 'create', ?)",
        (agent_id, json.dumps(definition), NOW),
    )


def _seed(conn: sqlite3.Connection) -> None:
    with conn:
        _insert(conn, PIPELINE_ID, {**_BASE, "name": "Heating", "kind": "pipeline"})
        _insert(conn, NO_KIND_ID, {**_BASE, "name": "Lights"})
        _insert(conn, CODE_ID, _CODE)
        # What the app kept for a code agent: a trigger, a pin and a post.
        conn.execute(
            "INSERT INTO scheduler_items (id, agent_id, kind, spec, created_at,"
            " updated_at) VALUES (?, ?, 'trigger', ?, ?, ?)",
            (
                "e" * 32,
                CODE_ID,
                json.dumps({"type": "time", "cron": "* * * * *", "deliver": "code"}),
                NOW,
                NOW,
            ),
        )
        conn.execute(
            "INSERT INTO code_chat_posts (id, agent_id, origin, text, created_at)"
            " VALUES (?, ?, 'code', 'Warm.', ?)",
            ("f" * 32, CODE_ID, NOW),
        )
        conn.execute(
            "INSERT INTO code_pins (id, agent_id, message_id, title, pinned_at)"
            " VALUES (?, ?, ?, 'Warm', ?)",
            ("9" * 32, CODE_ID, "post-" + "f" * 32, NOW),
        )


async def test_the_store_reads_skip_an_agent_of_a_removed_kind(
    tmp_path: Path,
) -> None:
    db = await Database.open(tmp_path / "hagent.db")
    try:
        await db.run(_seed)
        listed = await db.run(store.list_agents)
        assert listed == []
        assert await db.run(lambda c: store.find_agent(c, PIPELINE_ID)) is None
        assert await db.run(lambda c: store.find_agent(c, NO_KIND_ID)) is None
        assert await db.run(lambda c: store.find_agent(c, CODE_ID)) is None
        unsupported = await db.run(store.unsupported_agents)
        assert [(a.id, a.name, a.kind, a.reason) for a in unsupported] == [
            (CODE_ID, "Climate", "code", "kind"),
            (PIPELINE_ID, "Heating", "pipeline", "kind"),
            (NO_KIND_ID, "Lights", "pipeline", "kind"),
        ]
    finally:
        await db.close()


def test_a_definition_of_a_removed_kind_is_not_valid() -> None:
    old = {**_BASE, "name": "x"}
    for data in ({**old, "kind": "pipeline"}, {**old, "kind": "code"}, old):
        with pytest.raises(ValueError, match="should be 'machine'"):
            AgentDefinition.model_validate(data)


def _seed_app(conn: sqlite3.Connection) -> None:
    """The agents and a model call of the pipeline agent today."""
    _seed(conn)
    with conn:
        conn.execute(
            "INSERT INTO provider_calls (started_at, finished_at, budget_day,"
            " agent_id, provider, call_type, model, status, input_tokens,"
            " cache_read_tokens, cache_write_tokens, output_tokens, cost_pusd,"
            " cost_source, reserved_pusd) VALUES (?, ?, date('now'), ?, 'openai',"
            " 'chat', 'm', 'ok', 1, 0, 0, 1, 1000000, 'price_table', 0)",
            (NOW, NOW, PIPELINE_ID),
        )


@dataclass
class Api:
    url: str
    components: list[Any]

    def component(self, kind: type[Any]) -> Any:
        return next(c for c in self.components if isinstance(c, kind))


@pytest.fixture
async def api(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Api]:
    config = Config(
        ha_url=fake_ha.url,
        ha_token=fake_ha.token,
        data_dir=tmp_path,
        port=0,
        options={"ingress": {"allowed_addresses": ["127.0.0.1"]}},
    )
    config.data_dir.mkdir(parents=True, exist_ok=True)
    db = await Database.open(config.database_path)
    try:
        await db.run(_seed_app)
    finally:
        await db.close()
    components = default_components()
    app = App(config, components)
    await app.start()
    http = components[-1]
    assert isinstance(http, HttpServer)
    try:
        yield Api(f"http://127.0.0.1:{http.port}/api", components)
    finally:
        await app.stop()


async def test_the_app_starts_and_lists_an_agent_of_a_removed_kind(
    api: Api, caplog: pytest.LogCaptureFixture
) -> None:
    # The start logs the agents that it does not load, once.
    warnings = [r.getMessage() for r in caplog.get_records("setup")]
    assert any("3 stored agents have a kind that no harness" in w for w in warnings)
    async with aiohttp.ClientSession() as session:
        async with session.get(f"{api.url}/agents") as resp:
            assert resp.status == 200
            body = await resp.json()
        async with session.get(f"{api.url}/agents/{PIPELINE_ID}") as resp:
            assert resp.status == 404
    assert body["agents"] == []
    assert [a["id"] for a in body["unsupported"]] == [
        CODE_ID,
        PIPELINE_ID,
        NO_KIND_ID,
    ]


async def test_the_budget_reads_take_an_agent_of_a_removed_kind(api: Api) -> None:
    """The model call of the pipeline agent today does not break a budget
    read, and no budget of the removed harness shows."""
    meter = api.component(ProvidersComponent).meter
    spent = await meter.installation_spent()
    assert all("pipeline" not in json.dumps(b.to_data()) for b in spent)
    await meter.spent_budgets(PIPELINE_ID)
    await meter.budget_state(PIPELINE_ID)


async def test_the_operator_exports_and_deletes_an_agent_of_a_removed_kind(
    api: Api,
) -> None:
    """TASK-292.23: the export is the definition as it is stored. After the
    delete, the name is free and the skill is not in use."""
    db = next(c for c in api.components if isinstance(c, AgentsComponent)).service()._db

    def name_skill(conn: sqlite3.Connection) -> None:
        with conn:
            conn.execute(
                "UPDATE agent_versions SET definition ="
                " json_set(definition, '$.skills', json(?)) WHERE agent_id = ?",
                ('[{"name": "charts"}]', CODE_ID),
            )

    await db.run(name_skill)
    assert (await db.run(lambda c: skill_users(c, "charts"))).agents == (
        (CODE_ID, "Climate"),
    )
    async with aiohttp.ClientSession(headers={"X-Hagent-UI": "1"}) as session:
        url = f"{api.url}/agents/{CODE_ID}"
        async with session.get(f"{url}/export") as resp:
            assert resp.status == 200
            assert resp.headers["Content-Disposition"] == (
                f'attachment; filename="agent-{CODE_ID}.json"'
            )
            body = await resp.json()
        assert body == {
            "id": CODE_ID,
            "name": "Climate",
            "kind": "code",
            "enabled": True,
            "version": 1,
            "created_at": NOW,
            "updated_at": NOW,
            "definition": {**_CODE, "skills": [{"name": "charts"}]},
        }
        new = {"definition": {**_BASE, "name": "climate", "kind": "machine"}}
        del new["definition"]["models"]
        async with session.delete(url) as resp:
            assert (resp.status, await resp.json()) == (200, {"deleted": True})
        async with session.get(f"{url}/export") as resp:
            assert resp.status == 404
        async with session.get(f"{api.url}/agents") as resp:
            left = [a["id"] for a in (await resp.json())["unsupported"]]
        assert left == [PIPELINE_ID, NO_KIND_ID]
    assert not await db.run(lambda c: skill_users(c, "charts"))
    agents = next(c for c in api.components if isinstance(c, AgentsComponent)).service()
    made = await agents.create(AgentDefinition.model_validate(new["definition"]))
    assert made.name == "climate"
    # Its trigger goes too.
    for _ in polls():
        if not await db.run(lambda c: list_items(c, agent_id=CODE_ID)):
            break
        await asyncio.sleep(0.01)
    else:
        pytest.fail("the trigger of the deleted agent stays")


async def test_an_old_row_with_a_parent_stays_and_goes_with_its_parent(
    tmp_path: Path,
) -> None:
    """TASK-255.3: a database can hold a sub-agent of the removed pipeline
    harness. The app does not run it. The list of unsupported agents shows it,
    the operator can delete it, and a delete of its parent deletes it too."""
    child, other = "1" * 32, "2" * 32

    def seed(conn: sqlite3.Connection) -> None:
        _seed(conn)
        with conn:
            for agent_id, name in ((child, "Helper"), (other, "Second helper")):
                _insert(conn, agent_id, {**_BASE, "name": name, "kind": "pipeline"})
                conn.execute(
                    "UPDATE agents SET parent_agent_id = ? WHERE id = ?",
                    (PIPELINE_ID, agent_id),
                )

    db = await Database.open(tmp_path / "hagent.db")
    try:
        await db.run(seed)

        async def unsupported() -> set[str]:
            return {a.id for a in await db.run(store.unsupported_agents)}

        assert {child, other} <= await unsupported()
        assert await db.run(lambda c: store.find_agent(c, child)) is None
        assert await db.run(lambda c: store.delete_agent(c, child)) == [child]
        assert {PIPELINE_ID, other} <= await unsupported()
        deleted = await db.run(lambda c: store.delete_agent(c, PIPELINE_ID))
        assert deleted == [PIPELINE_ID, other]
        assert not {PIPELINE_ID, child, other} & await unsupported()
    finally:
        await db.close()


def test_a_stored_sub_agent_depth_still_loads() -> None:
    data = {
        "name": "x",
        "instructions": "Keep the rooms warm.",
        "kind": "machine",
        "guardrails": {"sub_agent_depth": 2},
    }
    loaded = AgentDefinition.from_json(json.dumps(data))
    assert "sub_agent_depth" not in loaded.to_json()
