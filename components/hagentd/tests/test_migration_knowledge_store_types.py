"""Migration 20261210211643 (TASK-231.6): each agent type has its own
knowledge stores. The tests also run the revert file.

Each test builds a database at the migration before it, with plain SQL.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from hagent_app.storage import connect, migrate
from hagent_app.storage.migrate import default_source
from helpers.agents import definition, old_agent

VERSION = 20261210211643
NAME = f"{VERSION}_knowledge_store_types.sql"
REVERT = Path(__file__).resolve().parents[1] / "src/hagent_app/storage/revert" / NAME
NOW = "2026-12-01T00:00:00+00:00"
MODEL = {"provider": "openai", "model": "text-embedding-3-small", "dimensions": 32}
KEY = "openai:text-embedding-3-small:32"


def sid(char: str) -> str:
    return char * 32


def file_item(store_id: str, path: str = 'notes/é "a".md') -> dict[str, Any]:
    """A store file context item of a rule, as the pipeline harness wrote it
    (TASK-255.3 removed the harness)."""
    return {
        "type": "store_file",
        "name": "f",
        "store_id": store_id,
        "path": path,
        "section": None,
        "cache_seconds": 0,
    }


# An empty database of the release before the migration, made by its own
# migrations. They take about 100 ms, so each test copies this database.
_TEMPLATE: list[sqlite3.Connection] = []


class Old:
    """A database of the release before the migration."""

    def __init__(self, tmp_path: Path, name: str = "db.sqlite") -> None:
        early = tmp_path / "early"
        early.mkdir()
        for item in default_source().iterdir():
            if item.name.endswith(".sql") and int(item.name.split("_")[0]) < VERSION:
                (early / item.name).write_text(item.read_text())
        self.early = early
        self.path = tmp_path / name
        self.conn = connect(self.path)
        if not _TEMPLATE:
            template = connect(":memory:")
            migrate(template, early)
            _TEMPLATE.append(template)
        _TEMPLATE[0].backup(self.conn)

    def agent(self, name: str, *stores: str, kind: str = "pipeline") -> str:
        data = definition(name=name, kind=kind)
        # TASK-255.3 and TASK-255.4 removed these kinds. The trigger sets
        # agents.kind at the insert (migration 20261209).
        found = old_agent(self.conn, data)
        if stores:
            self.attach(found.id, *stores)
        return found.id

    def attach(self, agent_id: str, *stores: str, at: str = NOW) -> None:
        """A new current version that attaches ``stores``."""
        version, raw = self.conn.execute(
            "SELECT version, definition FROM agent_versions WHERE agent_id = ? "
            "ORDER BY version DESC LIMIT 1",
            (agent_id,),
        ).fetchone()
        data = json.loads(raw)
        data["knowledge"] = [
            {"store_id": s, "access": "read_write", "inject_main": False}
            for s in stores
        ]
        self.conn.execute(
            "INSERT INTO agent_versions (agent_id, version, definition, change, "
            "created_at) VALUES (?, ?, ?, 'edit', ?)",
            (agent_id, version + 1, json.dumps(data), at),
        )
        self.conn.execute(
            "UPDATE agents SET current_version = ? WHERE id = ?",
            (version + 1, agent_id),
        )

    def store(
        self, store_id: str, name: str, *, owner: str | None = None, builtin: int = 0
    ) -> None:
        self.conn.execute(
            "INSERT INTO knowledge_stores (id, name, description, owner_agent_id, "
            "private, builtin, created_at) VALUES (?, ?, 'd', ?, ?, ?, ?)",
            (store_id, name, owner, int(owner is not None), builtin, NOW),
        )

    def document(self, store_id: str, path: str, texts: list[str]) -> None:
        """A document with one section and one passage for each text, two
        versions, and a vector for each passage."""
        item = self.conn.execute(
            "INSERT INTO knowledge_items (store_id, path, kind, version, content, "
            "size, media_type, pages, created_at, updated_at) "
            "VALUES (?, ?, 'document', 2, ?, 1, 'text/plain', 1, ?, ?)",
            (store_id, path, "\n".join(texts), NOW, NOW),
        ).lastrowid
        for version in (1, 2):
            self.conn.execute(
                "INSERT INTO knowledge_item_versions (store_id, path, version, "
                "kind, change, created_at) VALUES (?, ?, ?, 'document', 'upload', ?)",
                (store_id, path, version, NOW),
            )
        self.conn.executemany(
            "INSERT INTO knowledge_document_sections (item_id, ordinal, text) "
            "VALUES (?, ?, ?)",
            [(item, n, t) for n, t in enumerate(texts)],
        )
        hashes = [hashlib.sha256(t.encode()).hexdigest() for t in texts]
        self.conn.executemany(
            "INSERT INTO search_passages (collection, store_id, source_id, title, "
            "ordinal, text, content_hash) VALUES ('knowledge', ?, ?, ?, ?, ?, ?)",
            [
                (store_id, path, path, n, t, h)
                for n, (t, h) in enumerate(zip(texts, hashes, strict=True))
            ],
        )
        self.conn.executemany(
            "INSERT OR IGNORE INTO search_embeddings (content_hash, model, dims, "
            "vector, created_at) VALUES (?, ?, 32, x'00', ?)",
            [(h, KEY, NOW) for h in hashes],
        )

    def rule(self, agent_id: str, *stores: str) -> None:
        """A rule with one store file of each store."""
        rule_id = f"r-{agent_id}"
        self.conn.execute(
            "INSERT INTO rules (id, agent_id, position, state, current_version, "
            "latest_version, created_at, updated_at) VALUES (?, ?, 1, 'active', 1, "
            "1, ?, ?)",
            (rule_id, agent_id, NOW, NOW),
        )
        spec = {"context": [file_item(s) for s in stores]}
        self.conn.execute(
            "INSERT INTO rule_versions (rule_id, version, spec, created_at) "
            "VALUES (?, 1, ?, ?)",
            (rule_id, json.dumps(spec), NOW),
        )

    def record(self, agent_id: str, name: str, context: dict[str, Any]) -> None:
        """The record of one invocation, as ``Recorder.finish`` writes it."""
        self.conn.execute(
            "INSERT INTO invocation_records (invocation_id, agent_id, source_key, "
            "created_at, inputs, states, context) VALUES (?, ?, 's', ?, '{}', '{}', ?)",
            (name, agent_id, NOW, json.dumps(context, ensure_ascii=False)),
        )

    def turn(self, agent_id: str, name: str, *calls: tuple[str, Any]) -> None:
        """A turn with tool calls, as ``history.add_tool_call`` writes them."""
        self.conn.execute(
            "INSERT INTO turns (id, agent_id, agent_version, source, source_key, "
            "dry_run, started_at, status, input, instructions_sha256, prompt) "
            "VALUES (?, ?, 1, 's', 's', 0, ?, 'ok', '{}', '', '')",
            (name, agent_id, NOW),
        )
        self.conn.executemany(
            "INSERT INTO turn_tool_calls (turn_id, seq, created_at, tool, "
            "arguments, ok, result, result_chars, cut) "
            "VALUES (?, ?, ?, ?, ?, 1, '{}', 2, 0)",
            [
                (name, n, NOW, tool, json.dumps(args, sort_keys=True))
                for n, (tool, args) in enumerate(calls)
            ],
        )

    def context(self, name: str) -> dict[str, Any]:
        raw = self.one(
            "SELECT context FROM invocation_records WHERE invocation_id = ?", name
        )
        return dict(json.loads(raw))

    def arguments(self, name: str) -> list[Any]:
        rows = self.conn.execute(
            "SELECT arguments FROM turn_tool_calls WHERE turn_id = ? ORDER BY seq",
            (name,),
        )
        return [json.loads(r[0]) for r in rows]

    def budget(self, value: str) -> None:
        self.conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES "
            "('no_agent_daily_budget_usd', ?, ?)",
            (value, NOW),
        )

    def settings(self) -> dict[str, str]:
        rows = self.conn.execute("SELECT key, value FROM knowledge_settings")
        return {r[0]: r[1] for r in rows}

    def model(self, value: Any) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO knowledge_settings (key, value) "
            "VALUES ('embedding_model', ?)",
            (json.dumps(value),),
        )

    def upgrade(self) -> None:
        """Run this migration only, not the ones after it."""
        only = self.early.with_name("only")
        shutil.copytree(self.early, only, dirs_exist_ok=True)
        (only / NAME).write_text((default_source() / NAME).read_text())
        assert migrate(self.conn, only) == [VERSION]

    def revert(self) -> None:
        self.conn.executescript(REVERT.read_text())

    # ------------------------------------------------------------- reads

    def one(self, sql: str, *args: Any) -> Any:
        return self.conn.execute(sql, args).fetchone()[0]

    def kinds(self) -> dict[str, str | None]:
        return dict(
            tuple(r)
            for r in self.conn.execute("SELECT id, agent_kind FROM knowledge_stores")
        )

    def attached(self, agent_id: str) -> list[list[str]]:
        rows = self.conn.execute(
            "SELECT definition FROM agent_versions WHERE agent_id = ? ORDER BY version",
            (agent_id,),
        ).fetchall()
        return [
            [k["store_id"] for k in json.loads(r[0]).get("knowledge", [])] for r in rows
        ]

    def copy_of(self, store_id: str) -> str:
        return str(
            self.one("SELECT id FROM knowledge_stores WHERE copy_of = ?", store_id)
        )

    def dump(self) -> list[str]:
        return sorted(self.conn.iterdump())


@pytest.fixture
def old(tmp_path: Path) -> Old:
    return Old(tmp_path)


def test_a_store_of_two_types_gets_a_copy_for_the_pipeline_agents(old: Old) -> None:
    old.store(sid("1"), "heating")
    old.store(sid("2"), "house")
    old.document(sid("1"), "boiler.txt", ["boiler pressure", "boiler valve"])
    old.document(sid("2"), "plan.txt", ["a floor plan"])
    old.model(MODEL)
    code = old.agent("C", sid("1"), sid("2"), kind="code")
    pipe = old.agent("P", sid("2"), sid("1"))
    old.conn.execute(
        "INSERT INTO rules (id, agent_id, position, state, current_version, "
        "latest_version, created_at, updated_at) VALUES ('r', ?, 1, 'active', 1, 1, "
        "?, ?)",
        (pipe, NOW, NOW),
    )
    spec = {"context": [{"type": "store_file", "store_id": sid("1"), "path": "b"}]}
    old.conn.execute(
        "INSERT INTO rule_versions (rule_id, version, spec, created_at) "
        "VALUES ('r', 1, ?, ?)",
        (json.dumps(spec), NOW),
    )
    old.upgrade()
    one, two = old.copy_of(sid("1")), old.copy_of(sid("2"))
    assert old.kinds() == {
        sid("1"): "code",
        sid("2"): "code",
        one: "pipeline",
        two: "pipeline",
    }
    # The code agent keeps each ID. Both stores of the pipeline agent move.
    assert old.attached(code)[-1] == [sid("1"), sid("2")]
    assert old.attached(pipe)[-1] == [two, one]
    new = json.loads(old.one("SELECT spec FROM rule_versions"))
    assert new["context"][0]["store_id"] == one
    for table in ("knowledge_items", "knowledge_item_versions", "search_passages"):
        sql = f"SELECT COUNT(*) FROM {table} WHERE store_id = ?"  # noqa: S608
        assert old.one(sql, sid("1")) == old.one(sql, one) > 0
    sections = old.conn.execute(
        "SELECT i.path, d.text FROM knowledge_items i JOIN "
        "knowledge_document_sections d ON d.item_id = i.id WHERE i.store_id = ? "
        "ORDER BY d.ordinal",
        (one,),
    ).fetchall()
    assert [tuple(r) for r in sections] == [
        ("boiler.txt", "boiler pressure"),
        ("boiler.txt", "boiler valve"),
    ]
    # No passage waits for a vector, and the full-text index has the copy.
    assert not old.one(
        "SELECT COUNT(*) FROM search_passages p WHERE NOT EXISTS (SELECT 1 FROM "
        "search_embeddings e WHERE e.content_hash = p.content_hash AND e.model = ?)",
        KEY,
    )
    assert (
        old.one(
            "SELECT COUNT(*) FROM search_fts JOIN search_passages p ON "
            "p.id = search_fts.rowid WHERE search_fts MATCH 'valve' AND p.store_id = ?",
            one,
        )
        == 1
    )
    old.conn.execute("INSERT INTO search_fts (search_fts) VALUES ('integrity-check')")
    # Both names stay: a name is unique in its type.
    names = old.conn.execute(
        "SELECT name FROM knowledge_stores WHERE id IN (?, ?)", (sid("1"), one)
    ).fetchall()
    assert [r[0] for r in names] == ["heating", "heating"]
