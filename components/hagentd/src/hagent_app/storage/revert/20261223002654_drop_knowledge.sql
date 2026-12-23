-- Revert migration 20261223002654_drop_knowledge (TASK-255.5).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. app/README.md ("How to revert a migration") gives
-- the steps. Run it with sqlite3 -bail, so that an error stops it.
--
-- The older release needs the tables of the knowledge stores: it does not
-- start without them. This file builds them again, empty, with the
-- constraints, indexes and triggers of the older release. It removes the row
-- of the migration in schema_migrations.
--
-- Limit: the rows of the dropped tables are gone. The older release starts
-- with no stores, no search index and no embedding model.

BEGIN;

CREATE TABLE knowledge_stores (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    owner_agent_id TEXT REFERENCES agents (id),
    private INTEGER NOT NULL DEFAULT 0 CHECK (private IN (0, 1)),
    created_at TEXT NOT NULL, builtin INTEGER NOT NULL DEFAULT 0
    CHECK (builtin IN (0, 1)), size_limit INTEGER NOT NULL DEFAULT 1000000, updated_at TEXT, deleted_at TEXT, agent_kind TEXT, copy_of TEXT,
    CHECK (private = 0 OR owner_agent_id IS NOT NULL)
) STRICT;

CREATE UNIQUE INDEX knowledge_stores_private_owner
    ON knowledge_stores (owner_agent_id)
    WHERE private = 1;

CREATE TABLE knowledge_items (
    id INTEGER PRIMARY KEY,
    store_id TEXT NOT NULL REFERENCES knowledge_stores (id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('file', 'document')),
    version INTEGER NOT NULL,
    content TEXT NOT NULL,
    size INTEGER NOT NULL,
    media_type TEXT,
    pages INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by_agent_id TEXT
) STRICT;

CREATE UNIQUE INDEX knowledge_items_path
    ON knowledge_items (store_id, path COLLATE NOCASE);

CREATE TABLE knowledge_item_versions (
    store_id TEXT NOT NULL REFERENCES knowledge_stores (id) ON DELETE CASCADE,
    path TEXT NOT NULL COLLATE NOCASE,
    version INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('file', 'document')),
    change TEXT NOT NULL,
    content TEXT,
    deleted INTEGER NOT NULL DEFAULT 0 CHECK (deleted IN (0, 1)),
    author_agent_id TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (store_id, path, version)
) STRICT;

CREATE TABLE knowledge_document_sections (
    item_id INTEGER NOT NULL REFERENCES knowledge_items (id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    heading TEXT,
    page INTEGER,
    text TEXT NOT NULL,
    PRIMARY KEY (item_id, ordinal)
) STRICT;

CREATE TABLE search_passages (
    id INTEGER PRIMARY KEY,
    collection TEXT NOT NULL
        CHECK (collection IN ('knowledge', 'history', 'conversation', 'entity')),
    store_id TEXT REFERENCES knowledge_stores (id) ON DELETE CASCADE,
    agent_id TEXT,
    source_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    heading TEXT,
    page INTEGER,
    ordinal INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    charge_agent_id TEXT,
    source TEXT,
    source_key TEXT,
    record_type TEXT,
    at TEXT,
    CHECK (collection != 'knowledge' OR store_id IS NOT NULL)
) STRICT;

CREATE INDEX search_passages_store ON search_passages (collection, store_id, source_id);

CREATE INDEX search_passages_agent ON search_passages (collection, agent_id, source_id);

CREATE INDEX search_passages_hash ON search_passages (content_hash);

CREATE VIRTUAL TABLE search_fts USING fts5 (
    text,
    title,
    content = 'search_passages',
    content_rowid = 'id',
    tokenize = 'porter unicode61'
);

CREATE TRIGGER search_passages_ai AFTER INSERT ON search_passages BEGIN
    INSERT INTO search_fts (rowid, text, title) VALUES (new.id, new.text, new.title);
END;

CREATE TRIGGER search_passages_ad AFTER DELETE ON search_passages BEGIN
    INSERT INTO search_fts (search_fts, rowid, text, title)
        VALUES ('delete', old.id, old.text, old.title);
END;

CREATE TRIGGER search_passages_au AFTER UPDATE ON search_passages BEGIN
    INSERT INTO search_fts (search_fts, rowid, text, title)
        VALUES ('delete', old.id, old.text, old.title);
    INSERT INTO search_fts (rowid, text, title) VALUES (new.id, new.text, new.title);
END;

CREATE TABLE search_embeddings (
    content_hash TEXT NOT NULL,
    model TEXT NOT NULL,
    dims INTEGER NOT NULL,
    vector BLOB NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (content_hash, model)
) STRICT;

CREATE TABLE knowledge_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
) STRICT;

CREATE INDEX search_passages_store_id ON search_passages (store_id)
    WHERE store_id IS NOT NULL;

CREATE UNIQUE INDEX knowledge_stores_name
    ON knowledge_stores (agent_kind, name COLLATE NOCASE);

DELETE FROM schema_migrations WHERE version = 20261223002654;

COMMIT;
