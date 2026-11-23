"""The built-in admin agent and its reference store (task-31.3).

The app creates the admin agent once, also on the first start of an
existing installation. It does not create it again after a delete. The
reference store is a built-in store that the app writes on each start from
the packaged documents. People and agents cannot change it.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from hagent_app.agents import AgentsComponent, AgentService, store
from hagent_app.agents.definition import AgentDefinition
from hagent_app.app import App, default_components
from hagent_app.builtin import BuiltinComponent
from hagent_app.builtin.admin import (
    ADMIN_KEY,
    ADMIN_NAME,
    admin_approval_tools,
    admin_definition,
)
from hagent_app.builtin.reference import (
    DOCS_DIR,
    PARTS,
    REFERENCE_STORE_ID,
    ReferenceSourceError,
    reference_documents,
    section,
)
from hagent_app.config import Config
from hagent_app.http import HttpServer
from hagent_app.knowledge import KnowledgeComponent
from hagent_app.tools import ToolContext, ToolsComponent
from hagent_app.tools.manage import MANAGE_TOOLS
from hagent_app.tools.manage_change import MANAGE_CHANGE_TOOLS
from hagent_app.tools.stores import StoreError
from helpers.agents import definition
from helpers.fake_ha import FakeHA
from helpers.home import populate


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

    async def admins(self) -> list[Any]:
        return [a for a in await self.agents.list_agents() if a.builtin_key]

    async def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        http = self.components[-1]
        assert isinstance(http, HttpServer)
        async with (
            aiohttp.ClientSession() as session,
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


# ------------------------------------------------- the default definition


def test_default_definition() -> None:
    d = admin_definition()
    assert d.name == ADMIN_NAME
    assert d.tools.manage is True
    assert d.tools.knowledge is True
    assert d.tools.memory is True
    assert d.tools.self_ is False
    assert d.tools.ha.level == "none"
    assert d.wake_up.min_interval_seconds is None
    assert d.assist.enabled is False
    assert d.budget.daily_usd is None
    assert [(k.store_id, k.access) for k in d.knowledge] == [
        (REFERENCE_STORE_ID, "read")
    ]
    assert "build and maintain" in d.instructions
    assert "Explain your analysis" in d.instructions


def test_approval_lists_every_change_tool_and_no_read_tool() -> None:
    approval = set(admin_definition().approval.tools)
    assert approval == {t.name for t in MANAGE_CHANGE_TOOLS}
    assert approval == set(admin_approval_tools())
    assert not approval & {t.name for t in MANAGE_TOOLS if not t.writes}


# ------------------------------------------------------ the admin agent


async def test_new_installation_creates_the_admin_agent(install: Install) -> None:
    admins = await install.admins()
    assert len(admins) == 1
    agent = admins[0]
    assert agent.name == ADMIN_NAME
    assert agent.builtin is True
    assert agent.builtin_key == ADMIN_KEY
    assert agent.enabled is True
    assert agent.private_store is not None
    expected = admin_definition().to_data()
    data = agent.definition.to_data()
    # The live definition is the default plus the private store.
    assert {k["store_id"] for k in data["knowledge"]} == {
        REFERENCE_STORE_ID,
        agent.private_store.id,
    }
    data.pop("knowledge")
    expected.pop("knowledge")
    assert data == expected
    status, body = await install.call("GET", f"/api/agents/{agent.id}")
    assert status == 200, body
    assert body["builtin"] is True
    assert body["builtin_key"] == "admin"


async def test_a_restart_does_not_create_a_second_admin_agent(
    install: Install,
) -> None:
    first = await install.admins()
    await install.restart()
    assert [a.id for a in await install.admins()] == [first[0].id]


async def test_a_deleted_admin_agent_stays_deleted_and_can_be_created_again(
    install: Install,
) -> None:
    (admin,) = await install.admins()
    await install.agents.delete(admin.id, "delete")
    await install.restart()
    assert await install.admins() == []

    status, body = await install.call("POST", "/api/agents/builtin/admin")
    assert status == 201, body
    assert body["builtin_key"] == "admin"
    assert body["builtin"] is True
    assert body["id"] != admin.id
    assert body["name"] == ADMIN_NAME
    status, body = await install.call("POST", "/api/agents/builtin/admin")
    assert status == 409, body
    assert body["error"]["code"] == "builtin_exists"
    await install.restart()
    assert len(await install.admins()) == 1


async def test_existing_installation_gets_the_admin_agent_with_a_free_name(
    fake_ha: FakeHA, tmp_path: Path
) -> None:
    """An installation from before task-31.3 has no admin agent, and a
    person's agent can use the name."""
    populate(fake_ha)
    inst = Install(fake_ha, tmp_path / "data")
    await inst.start()
    try:
        (admin,) = await inst.admins()
        db = inst.app.ctx.db  # type: ignore[union-attr]
        # Make the state of an old installation: no built-in agent rows.
        await db.run(
            lambda c: c.execute(
                "UPDATE agents SET builtin_key = NULL, "
                "builtin_definition = NULL WHERE id = ?",
                (admin.id,),
            )
        )
        await inst.agents.update(
            admin.id,
            AgentDefinition.from_json(
                json.dumps({**admin.definition.to_data(), "name": ADMIN_NAME})
            ),
        )
        await inst.restart()
        (new,) = await inst.admins()
        assert new.id != admin.id
        assert new.name == f"{ADMIN_NAME} 2"
        builtin = await inst.app.ctx.db.run(  # type: ignore[union-attr]
            lambda c: store.builtin_definition(c, new.id)
        )
        assert builtin is not None
        assert builtin.name == f"{ADMIN_NAME} 2"
    finally:
        await inst.stop()


async def test_person_edits_and_resets_the_admin_agent(install: Install) -> None:
    (admin,) = await install.admins()
    changed = admin.definition.to_data()
    changed["instructions"] = "Only explain costs."
    changed["approval"]["tools"] = []
    edited = await install.agents.update(
        admin.id, AgentDefinition.from_json(json.dumps(changed))
    )
    assert edited.version == 2
    status, body = await install.call(
        "POST", f"/api/agents/{admin.id}/reset", {"base_version": 2}
    )
    assert status == 200, body
    assert body["version"] == 3
    assert body["definition"]["instructions"] == admin.definition.instructions
    assert set(body["definition"]["approval"]["tools"]) == set(admin_approval_tools())
    assert body["definition"] == admin.definition.to_data()


async def test_a_start_stores_the_new_builtin_definition(install: Install) -> None:
    """An app update brings a new default: "Reset to default" uses it, and
    the live definition stays as the person left it."""
    (admin,) = await install.admins()
    db = install.app.ctx.db  # type: ignore[union-attr]
    old = admin_definition().model_copy(update={"instructions": "Old text."})
    await db.run(lambda c: store.set_builtin_definition(c, admin.id, old))
    await install.restart()
    db = install.app.ctx.db  # type: ignore[union-attr]
    builtin = await db.run(lambda c: store.builtin_definition(c, admin.id))
    assert builtin is not None
    assert builtin.to_json() == admin_definition().to_json()
    (again,) = await install.admins()
    assert again.version == admin.version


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
    assert '"approval"' in schema
    assert "Self-scheduling" not in docs["design-rules.md"]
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
    hits = await service.search_stores([REFERENCE_STORE_ID], "approval", 5)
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


async def test_sync_deletes_documents_that_the_package_no_longer_has(
    install: Install,
) -> None:
    service = install.knowledge.service()
    result = await service.sync_builtin_store(
        REFERENCE_STORE_ID, "hagent-reference", "d", {"README.md": "# Only\n\nx\n"}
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
    (admin,) = await install.admins()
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
    assert admin.id != writer.id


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
        # The admin definition attaches the missing store, so the app does
        # not create the agent, and it runs.
        status, _ = await inst.call("GET", "/api/agents")
        assert status == 200
        assert await inst.admins() == []
    finally:
        await inst.stop()
