"""The built-in reference store (task-31.3) and the removal of the old
admin agent (TASK-69).

The app creates no agent. A start deletes the agent that earlier versions
created with the built-in key ``admin``, once. The reference store is a
built-in store that the app writes on each start from the packaged
documents. People and agents cannot change it.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent, AgentService
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import App, default_components
from hagent_app.builtin import BuiltinComponent
from hagent_app.builtin.component import REMOVED_KEY
from hagent_app.builtin.reference import (
    DOCS_DIR,
    PARTS,
    REFERENCE_STORE_IDS,
    ReferenceSourceError,
    reference_documents,
    section,
)
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.http.events import ChangeEvent
from hagent_app.knowledge import KnowledgeComponent
from hagent_app.tools import ToolContext, ToolsComponent
from hagent_app.tools.stores import StoreError
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.home import populate

# The store of the pipeline agents: the agents of these tests.
REFERENCE_STORE_ID = REFERENCE_STORE_IDS["pipeline"]


def _component[T](components: list[Any], cls: type[T]) -> T:
    return next(c for c in components if isinstance(c, cls))


class Install:
    """One installation (a data directory) that can start and stop the app."""

    def __init__(self, fake_ha: FakeHA, data_dir: Path) -> None:
        self.fake_ha = fake_ha
        self.data_dir = data_dir
        self.app: App | None = None
        self.components: list[Any] = []

    async def start(self, docs_dir: Path | None = None) -> None:
        config = Config(
            ha_url=self.fake_ha.url,
            ha_token=self.fake_ha.token,
            data_dir=self.data_dir,
            port=0,
            options={"ingress": {"allowed_addresses": ["127.0.0.1"]}},
        )
        self.components = default_components()
        if docs_dir is not None:
            builtin = _component(self.components, BuiltinComponent)
            builtin._docs_dir = docs_dir
        self.app = App(config, self.components)
        await self.app.start()

    async def stop(self) -> None:
        if self.app is not None:
            await self.app.stop()
            self.app = None

    async def restart(self, docs_dir: Path | None = None) -> None:
        await self.stop()
        await self.start(docs_dir)

    @property
    def agents(self) -> AgentService:
        return _component(self.components, AgentsComponent).service()

    @property
    def knowledge(self) -> KnowledgeComponent:
        return _component(self.components, KnowledgeComponent)

    @property
    def tools(self) -> ToolsComponent:
        return _component(self.components, ToolsComponent)

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        http = self.components[-1]
        assert isinstance(http, HttpServer)
        async with (
            # As the UI: a change carries X-Hagent-UI (the Origin check).
            aiohttp.ClientSession(headers={"X-Hagent-UI": "1"}) as session,
            session.request(
                method, f"http://127.0.0.1:{http.port}{path}", json=body
            ) as resp,
        ):
            return resp.status, await resp.json()


@pytest.fixture
async def install(fake_ha: FakeHA, tmp_path: Path) -> AsyncIterator[Install]:
    populate(fake_ha)
    inst = Install(fake_ha, tmp_path / "data")
    await inst.start()
    try:
        yield inst
    finally:
        await inst.stop()


# ------------------------------------- the removal of the old admin agent


async def _seed_old_builtin(inst: Install, *, attach: str | None = None) -> Any:
    """Make the state of an installation from before TASK-69.

    The old built-in agent has the key ``admin``, a private store, a chat
    history entry and a managed output. ``attach`` names another agent that
    attaches its private store.
    """
    data = definition(name="Admin agent", tools__manage=True)
    data["knowledge"] = [
        {"store_id": REFERENCE_STORE_ID, "access": "read", "inject_main": False}
    ]
    old = await inst.agents.create(AgentDefinition.from_json(json.dumps(data)))
    assert old.private_store is not None
    db = inst.app.ctx.db  # type: ignore[union-attr]
    now = "2026-11-01T00:00:00+00:00"

    def seed(conn: Any) -> None:
        conn.execute(
            "UPDATE agents SET builtin_key = ?, builtin_definition = ? WHERE id = ?",
            (REMOVED_KEY, old.definition.to_json(), old.id),
        )
        conn.execute(
            "INSERT INTO history_epochs (agent_id, epoch, created_at, reasons, "
            "agent_version, instructions_sha256, fingerprint, parts, base, state) "
            "VALUES (?, 1, ?, '[]', 1, 'x', 'x', '{}', 'x', '{}')",
            (old.id, now),
        )
        conn.execute(
            "INSERT INTO history_entries (agent_id, seq, epoch, created_at, kind, "
            "source, conversation_id, text) "
            "VALUES (?, 1, 1, ?, 'message', 'chat', 'chat', 'Hello.')",
            (old.id, now),
        )
        conn.execute(
            "INSERT INTO managed_outputs (id, agent_id, key, spec, created_at, "
            "updated_at) VALUES (?, ?, 'state', '{}', ?, ?)",
            ("e" * 32, old.id, now, now),
        )
        conn.commit()

    await db.run(seed)
    if attach is not None:
        other = await inst.agents.get(attach)
        changed = other.definition.to_data()
        changed["knowledge"].append(
            {"store_id": old.private_store.id, "access": "read", "inject_main": False}
        )
        await inst.agents.update(attach, AgentDefinition.from_json(json.dumps(changed)))
    return old


async def _rows(inst: Install, sql: str, *args: Any) -> int:
    db = inst.app.ctx.db  # type: ignore[union-attr]
    row = await db.run(lambda c: c.execute(sql, args).fetchone())
    return int(row[0])


async def test_new_installation_creates_no_agent(install: Install) -> None:
    assert await install.agents.list_agents() == []
    status, body = await install.call("GET", "/api/agents")
    assert status == 200, body
    assert body["agents"] == []
    status, body = await install.call("POST", "/api/agents/builtin/admin")
    assert status in {404, 405}, body
    await install.restart()
    assert await install.agents.list_agents() == []


async def test_a_start_removes_the_old_admin_agent_once(
    install: Install, caplog: pytest.LogCaptureFixture
) -> None:
    old = await _seed_old_builtin(install)
    store_id = old.private_store.id
    await install.restart()
    assert f"removed the built-in agent 'admin' ({old.id})" in caplog.text

    assert [a.id for a in await install.agents.list_agents()] == []
    count = "SELECT COUNT(*) FROM {} WHERE agent_id = ?"
    assert await _rows(install, count.format("history_entries"), old.id) == 0
    assert await _rows(install, count.format("managed_outputs"), old.id) == 0
    assert (
        await _rows(
            install,
            # A deleted store is marked; the store prune removes it (TASK-221).
            "SELECT COUNT(*) FROM knowledge_stores WHERE id = ? AND deleted_at IS NULL",
            store_id,
        )
        == 0
    )
    # The agent row stays for history, marked as deleted with its key.
    assert (
        await _rows(
            install,
            "SELECT COUNT(*) FROM agents WHERE id = ? AND deleted_at IS NOT NULL "
            "AND builtin_key = ?",
            old.id,
            REMOVED_KEY,
        )
        == 1
    )
    builtin = _component(install.components, BuiltinComponent)
    assert await builtin.remove_old_builtin() is None
    caplog.clear()
    await install.restart()
    assert "removed the built-in agent" not in caplog.text
    assert await install.agents.list_agents() == []


async def test_the_removal_publishes_the_normal_delete_event(
    install: Install,
) -> None:
    """The link sends ``agent_removed`` for this event, and a new hello
    leaves the agent out. The integration then removes the HA device and its
    entities (integration tests ``test_agents_appear_update_and_disappear``
    and ``test_hello_after_reconnect_removes_agents_deleted_meanwhile``)."""
    old = await _seed_old_builtin(install)
    http = install.components[-1]
    assert isinstance(http, HttpServer)
    events: list[ChangeEvent] = []
    unsubscribe = http.events.subscribe(events.append)
    try:
        builtin = _component(install.components, BuiltinComponent)
        assert await builtin.remove_old_builtin() == old.id
    finally:
        unsubscribe()
    assert ("agents", "deleted", old.id) in {(e.topic, e.action, e.id) for e in events}


async def test_the_removal_keeps_a_private_store_that_another_agent_attaches(
    install: Install,
) -> None:
    other = await install.agents.create(
        AgentDefinition.from_json(json.dumps(definition(name="Reader")))
    )
    old = await _seed_old_builtin(install, attach=other.id)
    await install.restart()
    assert [a.id for a in await install.agents.list_agents()] == [other.id]
    assert (
        await _rows(
            install,
            "SELECT COUNT(*) FROM knowledge_stores WHERE id = ? AND private = 0",
            old.private_store.id,
        )
        == 1
    )


async def test_the_removal_forgets_the_history_of_the_sub_agents(
    install: Install,
) -> None:
    old = await _seed_old_builtin(install)
    child = await install.agents.create(
        AgentDefinition.from_json(json.dumps(definition(name="Child")))
    )
    db = install.app.ctx.db  # type: ignore[union-attr]
    now = "2026-11-01T00:00:00+00:00"

    def seed(conn: Any) -> None:
        conn.execute(
            "UPDATE agents SET parent_agent_id = ? WHERE id = ?", (old.id, child.id)
        )
        conn.execute(
            "INSERT INTO history_epochs (agent_id, epoch, created_at, reasons, "
            "agent_version, instructions_sha256, fingerprint, parts, base, state) "
            "VALUES (?, 1, ?, '[]', 1, 'x', 'x', '{}', 'x', '{}')",
            (child.id, now),
        )
        conn.execute(
            "INSERT INTO history_entries (agent_id, seq, epoch, created_at, kind, "
            "source, conversation_id, text) "
            "VALUES (?, 1, 1, ?, 'message', 'chat', 'chat', 'Hello.')",
            (child.id, now),
        )
        conn.commit()

    await db.run(seed)
    await install.restart()
    assert await install.agents.list_agents() == []
    count = "SELECT COUNT(*) FROM history_entries WHERE agent_id = ?"
    assert await _rows(install, count, old.id) == 0
    assert await _rows(install, count, child.id) == 0


async def test_a_failed_removal_does_not_stop_the_start(
    fake_ha: FakeHA,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken(_self: BuiltinComponent) -> str | None:
        msg = "database is locked"
        raise sqlite3.OperationalError(msg)

    monkeypatch.setattr(BuiltinComponent, "remove_old_builtin", broken)
    populate(fake_ha)
    inst = Install(fake_ha, tmp_path / "data")
    await inst.start()
    try:
        assert "cannot remove the built-in agent 'admin'" in caplog.text
        assert "database is locked" in caplog.text
        status, _ = await inst.call("GET", "/api/agents")
        assert status == 200
    finally:
        await inst.stop()


async def test_agents_that_attach_the_reference_store_keep_working(
    install: Install,
) -> None:
    data = definition(name="Reader", tools__knowledge=True)
    data["knowledge"] = [
        {"store_id": REFERENCE_STORE_ID, "access": "read", "inject_main": False}
    ]
    reader = await install.agents.create(AgentDefinition.from_json(json.dumps(data)))
    await _seed_old_builtin(install)
    await install.restart()

    (live,) = await install.agents.list_agents()
    assert live.id == reader.id
    assert live.enabled is True
    assert REFERENCE_STORE_ID in {k.store_id for k in live.definition.knowledge}
    install.agents.check(live.definition)
    result = await install.tools.executor().execute(
        ToolContext(live, invocation_id=None),
        "knowledge.read",
        {"store_id": REFERENCE_STORE_ID, "path": "README.md"},
    )
    assert result.ok, result.error


# ---------------------------------------------------- the reference store


def test_every_reference_part_is_in_the_documents() -> None:
    docs = reference_documents()
    assert set(docs) == {
        "README.md",
        "definition-schema.md",
        *(p.path for p in PARTS),
    }
    for part in PARTS:
        assert docs[part.path].strip(), part.path
        if part.heading is not None:
            assert docs[part.path].startswith("## "), part.path
    schema = docs["definition-schema.md"]
    assert '"tools"' in schema
    # TASK-159: the schema has no approval rules.
    assert '"approval"' not in schema
    assert "## 12. Triggers" not in docs["design-rules.md"]
    assert "### 13.1" in docs["design-knowledge-history-epochs-caching.md"]
    assert "### 13.2 Caching" in docs["design-knowledge-history-epochs-caching.md"]


def test_a_missing_heading_fails(tmp_path: Path) -> None:
    with pytest.raises(ReferenceSourceError):
        section("# Doc\n\n## Other\n\ntext\n", "Rules", 2)
    (tmp_path / "design.md").write_text("# Design\n\n## 1. Terms\n\nx\n")
    with pytest.raises(ReferenceSourceError):
        reference_documents(tmp_path)


def test_section_ignores_headings_in_code_fences() -> None:
    text = "## 1. A\n\none\n\n```\n## 2. B\n```\n\n## 3. C\n\nthree\n"
    assert section(text, "A", 2) == "## 1. A\n\none\n\n```\n## 2. B\n```\n"


async def test_reference_store_holds_the_documents(install: Install) -> None:
    service = install.knowledge.service()
    info = await service.store(REFERENCE_STORE_ID)
    assert info["builtin"] is True
    assert info["name"] == "hagent-reference"
    items = {i["path"]: i for i in await service.list_items(REFERENCE_STORE_ID)}
    assert set(items) == set(reference_documents())
    assert {i["kind"] for i in items.values()} == {"document"}
    hits = await service.search_stores(
        [REFERENCE_STORE_ID], "approval", 5, kind="pipeline"
    )
    assert hits


async def test_an_app_update_replaces_the_reference_text(
    install: Install, tmp_path: Path
) -> None:
    service = install.knowledge.service()
    before = {i["path"]: i for i in await service.list_items(REFERENCE_STORE_ID)}
    # No change: a restart writes nothing.
    result = await _component(install.components, BuiltinComponent).sync_reference()
    assert result == {"added": [], "replaced": [], "deleted": []}

    docs = tmp_path / "docs-new"
    docs.mkdir()
    for name in ("design.md", "api.md", "rule-templates.md"):
        (docs / name).write_text((DOCS_DIR / name).read_text(encoding="utf-8"))
    rules = docs / "rule-templates.md"
    rules.write_text(rules.read_text(encoding="utf-8") + "\nA new line.\n")
    await install.restart(docs)
    service = install.knowledge.service()
    after = {i["path"]: i for i in await service.list_items(REFERENCE_STORE_ID)}
    assert (
        after["rule-templates.md"]["version"] > before["rule-templates.md"]["version"]
    )
    assert after["README.md"]["version"] == before["README.md"]["version"]
    text = await service.read(REFERENCE_STORE_ID, "rule-templates.md", None)
    assert "A new line." in json.dumps(text)


async def test_each_agent_type_has_its_own_reference_store(install: Install) -> None:
    service = install.knowledge.service()
    for kind, store_id in REFERENCE_STORE_IDS.items():
        info = await service.store(store_id)
        assert (info["agent_kind"], info["name"]) == (kind, "hagent-reference")
        assert {i["path"] for i in await service.list_items(store_id)} == set(
            reference_documents()
        )


async def test_sync_deletes_documents_that_the_package_no_longer_has(
    install: Install,
) -> None:
    service = install.knowledge.service()
    result = await service.sync_builtin_store(
        REFERENCE_STORE_ID,
        "hagent-reference",
        "d",
        {"README.md": "# Only\n\nx\n"},
        kind="pipeline",
    )
    assert "README.md" in result["replaced"]
    assert "rule-templates.md" in result["deleted"]
    paths = [i["path"] for i in await service.list_items(REFERENCE_STORE_ID)]
    assert paths == ["README.md"]


async def test_nobody_can_change_the_reference_store(install: Install) -> None:
    base = f"/api/knowledge/stores/{REFERENCE_STORE_ID}"
    status, body = await install.call("PUT", f"{base}/files/notes.md", {"content": "x"})
    assert status == 409, body
    assert body["error"]["code"] == "builtin_store"
    status, body = await install.call("DELETE", f"{base}/items/README.md")
    assert status == 409, body
    assert body["error"]["code"] == "builtin_store"
    status, body = await install.call("PATCH", base, {"description": "mine"})
    assert status == 409, body
    status, body = await install.call("DELETE", base)
    assert status == 409, body
    service = install.knowledge.service()
    items = await service.list_items(REFERENCE_STORE_ID)
    assert {i["path"] for i in items} == set(reference_documents())


async def test_agents_cannot_change_the_reference_store(install: Install) -> None:
    data = definition(name="Writer", tools__manage=True)
    data["knowledge"] = [
        {"store_id": REFERENCE_STORE_ID, "access": "read", "inject_main": False}
    ]
    writer = await install.agents.create(AgentDefinition.from_json(json.dumps(data)))
    executor = install.tools.executor()
    ctx = ToolContext(writer, invocation_id=None)
    result = await executor.execute(
        ctx,
        "knowledge.write",
        {
            "store_id": REFERENCE_STORE_ID,
            "path": "x.md",
            "mode": "create",
            "content": "x",
        },
    )
    # The attachment has read access, so the scope check refuses the write.
    assert not result.ok
    assert result.error_code == "read_only", result.error
    result = await executor.execute(
        ctx,
        "manage.write_file",
        {"store_id": REFERENCE_STORE_ID, "path": "x.md", "content": "x"},
    )
    assert result.error_code == "builtin_store", result.error
    result = await executor.execute(
        ctx,
        "manage.update_store",
        {"store_id": REFERENCE_STORE_ID, "description": "x"},
    )
    assert result.error_code == "builtin_store", result.error
    items = await install.knowledge.service().list_items(REFERENCE_STORE_ID)
    assert "x.md" not in {i["path"] for i in items}


async def test_a_definition_cannot_attach_the_reference_store_for_writing(
    install: Install,
) -> None:
    data = definition(name="Writer")
    data["knowledge"] = [
        {"store_id": REFERENCE_STORE_ID, "access": "read_write", "inject_main": False}
    ]
    status, body = await install.call("POST", "/api/agents", {"definition": data})
    assert status == 422, body
    assert any(e["type"] == "builtin_store_access" for e in body["error"]["details"])


async def test_a_failed_reference_sync_does_not_stop_the_start(
    fake_ha: FakeHA, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(_self: BuiltinComponent) -> dict[str, list[str]]:
        raise StoreError("disk", "the store write failed")

    monkeypatch.setattr(BuiltinComponent, "sync_reference", broken)
    populate(fake_ha)
    inst = Install(fake_ha, tmp_path / "data")
    await inst.start()
    try:
        status, _ = await inst.call("GET", "/api/agents")
        assert status == 200
    finally:
        await inst.stop()
