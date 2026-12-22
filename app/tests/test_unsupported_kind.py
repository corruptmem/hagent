"""A stored agent of a removed kind.

The app removed the pipeline harness (TASK-255.3) and the code harness
(TASK-255.4). A database can still hold their agents: a definition with
``"kind": "pipeline"`` or ``"kind": "code"``, or an old definition with no
kind. Such an agent must not stop the app start or the
agent list. The app does not load it, and the list reports it as
unsupported.
"""

import json
import sqlite3
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import store
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import App, default_components
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.providers.service import ProvidersComponent
from hagent_app.storage import Database
from helpers.fake_ha import FakeHA

NOW = "2026-12-18T00:00:00+00:00"
PIPELINE_ID = "a" * 32
NO_KIND_ID = "b" * 32
CODE_ID = "c" * 32
STORE_ID = "d" * 32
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
        assert unsupported == [
            {"id": CODE_ID, "name": "Climate", "kind": "code"},
            {"id": PIPELINE_ID, "name": "Heating", "kind": "pipeline"},
            {"id": NO_KIND_ID, "name": "Lights", "kind": "pipeline"},
        ]
    finally:
        await db.close()


def test_a_definition_of_a_removed_kind_is_not_valid() -> None:
    old = {**_BASE, "name": "x"}
    for data in ({**old, "kind": "pipeline"}, {**old, "kind": "code"}, old):
        with pytest.raises(ValueError, match="should be 'machine'"):
            AgentDefinition.model_validate(data)


def _seed_app(conn: sqlite3.Connection) -> None:
    """The agents, a knowledge store of the pipeline type with one note, and
    a model call of the pipeline agent today."""
    _seed(conn)
    with conn:
        conn.execute(
            "INSERT INTO knowledge_stores (id, name, description, private,"
            " builtin, created_at, agent_kind) VALUES (?, 'heating', 'd', 0, 0,"
            " ?, 'pipeline')",
            (STORE_ID, NOW),
        )
        conn.execute(
            "INSERT INTO knowledge_items (store_id, path, kind, version, content,"
            " size, created_at, updated_at) VALUES (?, 'a.md', 'file', 1, 'x', 1,"
            " ?, ?)",
            (STORE_ID, NOW, NOW),
        )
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
        # A knowledge store of the pipeline type stays readable.
        async with session.get(f"{api.url}/knowledge/stores") as resp:
            assert resp.status == 200, await resp.text()
            stores = await resp.json()
    assert body["agents"] == []
    assert [a["id"] for a in body["unsupported"]] == [
        CODE_ID,
        PIPELINE_ID,
        NO_KIND_ID,
    ]
    assert STORE_ID in json.dumps(stores)


async def test_the_budget_reads_take_an_agent_of_a_removed_kind(api: Api) -> None:
    """The model call of the pipeline agent today does not break a budget
    read, and no budget of the removed harness shows."""
    meter = api.component(ProvidersComponent).meter
    spent = await meter.installation_spent()
    assert all("pipeline" not in json.dumps(b.to_data()) for b in spent)
    await meter.spent_budgets(PIPELINE_ID)
    await meter.budget_state(PIPELINE_ID)
