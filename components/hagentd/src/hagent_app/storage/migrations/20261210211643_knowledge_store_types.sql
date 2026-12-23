-- TASK-231.6: each agent type has its own knowledge stores
-- (docs/decisions/2026-12-10-give-each-agent-type-its-own-knowledge-stores.md).
--
-- An agent type is the kind of an agent (agents.kind). The types with
-- stores are 'pipeline' and 'code'. This file:
--
-- 1. adds knowledge_stores.agent_kind, the type of the store. A store with
--    no type matches no agent. A store name is unique in its type.
-- 2. sets the type of each store: the type of the owner of a private
--    store, the type of the live agents that attach it, else the type of
--    the newest definition version that names it, else 'code'.
-- 3. splits each store that live agents of both types use, and the
--    reference store. The store keeps its ID and becomes the store of the
--    code agents, because their code can hold the ID. The pipeline agents
--    get a copy with a new ID (copy_of names the original; the reference
--    stores have none, because the app writes both). The copied passages
--    have the same content hashes, so they need no new vector.
-- 4. puts the new IDs into the definitions, rules and pipelines of the
--    pipeline agents, and into their records: a backtest finds the past
--    content of a store file by the store ID.
-- 5. removes the attachments of machine agents: nothing reads them.
-- 6. gives each type the current embedding model (knowledge_settings).
-- 7. removes the setting no_agent_daily_budget_usd. A call of no agent now
--    names its type in provider_calls.harness. With the value 0 the operator
--    allowed none of these calls, and most of them are embeddings: then the
--    vector search of both types goes off. The vectors stay.
--
-- knowledge_store_types_backup holds what the revert file
-- storage/revert/20261210211643_knowledge_store_types.sql cannot compute:
--
-- - tbl 'split': row_key is the new store ID, old the original ID.
-- - tbl 'agent_versions' and 'agents': the attachments of a machine agent.
--   row_key is the JSON array of the primary key.
-- - tbl 'app_settings': a removed setting. new is its updated_at.
-- - tbl 'knowledge_settings': a vector search that this file turned off.
-- - tbl 'notice': the app wrote the removed setting to the log.
--
-- The cost: each statement reads a table at most once. Only the copies
-- write passages. The runner applies the file in one transaction.

CREATE TABLE IF NOT EXISTS knowledge_store_types_backup (
    tbl TEXT NOT NULL,
    row_key TEXT NOT NULL,
    old TEXT NOT NULL,
    new TEXT,
    PRIMARY KEY (tbl, row_key)
) STRICT;

ALTER TABLE knowledge_stores ADD COLUMN agent_kind TEXT;
ALTER TABLE knowledge_stores ADD COLUMN copy_of TEXT;
ALTER TABLE provider_calls ADD COLUMN harness TEXT;
ALTER TABLE budget_reservations ADD COLUMN harness TEXT;

DROP INDEX knowledge_stores_name;
CREATE UNIQUE INDEX knowledge_stores_name
    ON knowledge_stores (agent_kind, name COLLATE NOCASE);

-- ------------------------------------------------- the type of each store

-- Each store that a definition version names, with the type of the agent.
-- live = 1: the current version of an agent that is not deleted.
CREATE TEMP TABLE kst_named AS
SELECT
    json_extract(k.value, '$.store_id') AS store_id,
    a.kind AS kind,
    (a.deleted_at IS NULL AND v.version = a.current_version) AS live,
    v.created_at AS at
FROM agents AS a
JOIN agent_versions AS v ON v.agent_id = a.id
JOIN json_each(v.definition, '$.knowledge') AS k
WHERE a.kind IN ('pipeline', 'code') AND k.type = 'object';

INSERT INTO kst_named (store_id, kind, live, at)
SELECT s.id, a.kind, 1, s.created_at
FROM knowledge_stores AS s JOIN agents AS a ON a.id = s.owner_agent_id
WHERE s.private = 1 AND a.kind IN ('pipeline', 'code');

CREATE TEMP TABLE kst_type (
    store_id TEXT PRIMARY KEY,
    pipeline INTEGER NOT NULL,
    code INTEGER NOT NULL,
    newest TEXT
);

-- With one MAX, SQLite takes the bare column kind from the row of the
-- newest version.
INSERT INTO kst_type (store_id, pipeline, code, newest)
SELECT n.store_id, MAX(n.live AND n.kind = 'pipeline'),
    MAX(n.live AND n.kind = 'code'), NULL
FROM kst_named AS n WHERE n.store_id IS NOT NULL
GROUP BY n.store_id;

UPDATE kst_type SET newest = t.kind
FROM (SELECT store_id, kind, MAX(at) FROM kst_named GROUP BY store_id) AS t
WHERE t.store_id = kst_type.store_id;

CREATE TEMP TABLE kst_split (
    old_id TEXT PRIMARY KEY,
    new_id TEXT NOT NULL UNIQUE,
    owner TEXT
);

INSERT INTO kst_split (old_id, new_id, owner)
SELECT s.id, lower(hex(randomblob(16))),
    CASE WHEN s.private = 1 AND a.kind = 'pipeline' THEN s.owner_agent_id END
FROM knowledge_stores AS s
JOIN kst_type AS t ON t.store_id = s.id
LEFT JOIN agents AS a ON a.id = s.owner_agent_id
WHERE s.deleted_at IS NULL AND s.builtin = 0 AND t.pipeline = 1 AND t.code = 1;

-- The reference store: a fixed second ID (builtin/reference.py).
INSERT INTO kst_split (old_id, new_id, owner)
SELECT id, '00000000000000000000000000000a02', NULL
FROM knowledge_stores
WHERE id = '00000000000000000000000000000a01';

UPDATE knowledge_stores
SET agent_kind = COALESCE(
    (
        SELECT CASE
            WHEN s.id IN (SELECT old_id FROM kst_split) THEN 'code'
            WHEN t.code = 1 THEN 'code'
            WHEN t.pipeline = 1 THEN 'pipeline'
            ELSE t.newest
        END
        FROM knowledge_stores AS s LEFT JOIN kst_type AS t ON t.store_id = s.id
        WHERE s.id = knowledge_stores.id
    ),
    'code'
);

INSERT INTO knowledge_store_types_backup (tbl, row_key, old)
SELECT 'split', new_id, old_id FROM kst_split;

-- ------------------------------------------------------------- the copies

INSERT INTO knowledge_stores (id, name, description, owner_agent_id, private,
    created_at, size_limit, updated_at, builtin, agent_kind, copy_of)
SELECT x.new_id, s.name, s.description, NULL, 0, s.created_at, s.size_limit,
    s.updated_at, s.builtin, 'pipeline', CASE WHEN s.builtin = 0 THEN s.id END
FROM kst_split AS x JOIN knowledge_stores AS s ON s.id = x.old_id;

-- The private store of a pipeline agent: the copy takes over the flag.
UPDATE knowledge_stores SET private = 0, owner_agent_id = NULL
WHERE id IN (SELECT old_id FROM kst_split WHERE owner IS NOT NULL);

UPDATE knowledge_stores SET private = 1, owner_agent_id = x.owner
FROM kst_split AS x
WHERE x.new_id = knowledge_stores.id AND x.owner IS NOT NULL;

-- CROSS JOIN fixes the join order: the few split stores drive each copy,
-- through an index on the store ID.
INSERT INTO knowledge_items (store_id, path, kind, version, content, size,
    media_type, pages, created_at, updated_at, updated_by_agent_id)
SELECT x.new_id, i.path, i.kind, i.version, i.content, i.size, i.media_type,
    i.pages, i.created_at, i.updated_at, i.updated_by_agent_id
FROM kst_split AS x CROSS JOIN knowledge_items AS i ON i.store_id = x.old_id;

INSERT INTO knowledge_document_sections (item_id, ordinal, heading, page, text)
SELECT n.id, d.ordinal, d.heading, d.page, d.text
FROM kst_split AS x
CROSS JOIN knowledge_items AS i ON i.store_id = x.old_id
CROSS JOIN knowledge_items AS n
    ON n.store_id = x.new_id AND n.path = i.path COLLATE NOCASE
CROSS JOIN knowledge_document_sections AS d ON d.item_id = i.id;

-- The row order is the age order of the versions (_prune_history).
INSERT INTO knowledge_item_versions (store_id, path, version, kind, change,
    content, deleted, author_agent_id, created_at)
SELECT x.new_id, v.path, v.version, v.kind, v.change, v.content, v.deleted,
    v.author_agent_id, v.created_at
FROM kst_split AS x
CROSS JOIN knowledge_item_versions AS v ON v.store_id = x.old_id
ORDER BY v.rowid;

INSERT INTO search_passages (collection, store_id, agent_id, source_id, title,
    heading, page, ordinal, text, content_hash, charge_agent_id, source,
    source_key, record_type, at)
SELECT p.collection, x.new_id, p.agent_id, p.source_id, p.title, p.heading,
    p.page, p.ordinal, p.text, p.content_hash, p.charge_agent_id, p.source,
    p.source_key, p.record_type, p.at
FROM kst_split AS x
CROSS JOIN search_passages AS p
    ON p.collection = 'knowledge' AND p.store_id = x.old_id;

-- ------------------------------------- the new IDs in the pipeline agents

-- One row for each split store that a row names. n counts them in the row.
CREATE TEMP TABLE kst_edit (
    tbl TEXT NOT NULL,
    rid INTEGER NOT NULL,
    n INTEGER NOT NULL,
    old_id TEXT NOT NULL,
    new_id TEXT NOT NULL,
    PRIMARY KEY (tbl, rid, n)
);

INSERT INTO kst_edit (tbl, rid, n, old_id, new_id)
SELECT f.tbl, f.rid,
    ROW_NUMBER() OVER (PARTITION BY f.tbl, f.rid ORDER BY f.old_id),
    f.old_id, f.new_id
FROM (
    SELECT DISTINCT 'agent_versions' AS tbl, v.rowid AS rid, x.old_id, x.new_id
    FROM agents AS a
    JOIN agent_versions AS v ON v.agent_id = a.id
    JOIN json_each(v.definition, '$.knowledge') AS k
    JOIN kst_split AS x ON x.old_id = json_extract(k.value, '$.store_id')
    WHERE a.kind = 'pipeline' AND k.type = 'object'
    UNION ALL
    SELECT DISTINCT 'agents', a.rowid, x.old_id, x.new_id
    FROM agents AS a
    JOIN json_each(a.builtin_definition, '$.knowledge') AS k
    JOIN kst_split AS x ON x.old_id = json_extract(k.value, '$.store_id')
    WHERE a.kind = 'pipeline' AND a.builtin_definition IS NOT NULL
        AND k.type = 'object'
    UNION ALL
    SELECT DISTINCT 'rule_versions', v.rowid, x.old_id, x.new_id
    FROM rule_versions AS v
    JOIN rules AS r ON r.id = v.rule_id
    JOIN agents AS a ON a.id = r.agent_id
    JOIN json_tree(v.spec) AS k
    JOIN kst_split AS x ON x.old_id = k.atom
    WHERE a.kind = 'pipeline' AND k.type = 'text'
    UNION ALL
    SELECT DISTINCT 'pipeline_versions', v.rowid, x.old_id, x.new_id
    FROM pipeline_versions AS v
    JOIN agents AS a ON a.id = v.agent_id
    JOIN json_tree(v.config) AS k
    JOIN kst_split AS x ON x.old_id = k.atom
    WHERE a.kind = 'pipeline' AND k.type = 'text'
) AS f;

-- The new text of each row: one replacement after the other. A store ID is
-- 32 hex digits, so it never is a part of another word.
CREATE TEMP TABLE kst_text (
    tbl TEXT NOT NULL,
    rid INTEGER NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (tbl, rid)
);

INSERT INTO kst_text (tbl, rid, text)
WITH RECURSIVE
base (tbl, rid, text) AS (
    SELECT e.tbl, e.rid, CASE e.tbl
        WHEN 'agent_versions'
            THEN (SELECT definition FROM agent_versions WHERE rowid = e.rid)
        WHEN 'agents'
            THEN (SELECT builtin_definition FROM agents WHERE rowid = e.rid)
        WHEN 'rule_versions'
            THEN (SELECT spec FROM rule_versions WHERE rowid = e.rid)
        ELSE (SELECT config FROM pipeline_versions WHERE rowid = e.rid)
    END
    FROM kst_edit AS e WHERE e.n = 1
),
step (tbl, rid, n, text) AS (
    SELECT tbl, rid, 0, text FROM base
    UNION ALL
    SELECT s.tbl, s.rid, e.n, replace(s.text, e.old_id, e.new_id)
    FROM step AS s
    JOIN kst_edit AS e ON e.tbl = s.tbl AND e.rid = s.rid AND e.n = s.n + 1
)
SELECT s.tbl, s.rid, s.text FROM step AS s
WHERE s.n > 0 AND NOT EXISTS (
    SELECT 1 FROM kst_edit AS e
    WHERE e.tbl = s.tbl AND e.rid = s.rid AND e.n = s.n + 1
);

UPDATE agent_versions SET definition = t.text
FROM kst_text AS t
WHERE t.tbl = 'agent_versions' AND t.rid = agent_versions.rowid;

UPDATE agents SET builtin_definition = t.text
FROM kst_text AS t WHERE t.tbl = 'agents' AND t.rid = agents.rowid;

UPDATE rule_versions SET spec = t.text
FROM kst_text AS t
WHERE t.tbl = 'rule_versions' AND t.rid = rule_versions.rowid;

UPDATE pipeline_versions SET config = t.text
FROM kst_text AS t
WHERE t.tbl = 'pipeline_versions' AND t.rid = pipeline_versions.rowid;

-- The context of an invocation record: the key of a value is the JSON text of
-- a context item, so the JSON text of the key holds the store ID. Only the
-- keys of store files change. In a JSON string each quote has a backslash,
-- so the search text matches no string value. An object inside a value can
-- have an equal key, and then that key changes too.
CREATE TEMP TABLE kst_record (
    rid INTEGER NOT NULL,
    n INTEGER NOT NULL,
    before TEXT NOT NULL,
    after TEXT NOT NULL,
    PRIMARY KEY (rid, n)
);

INSERT INTO kst_record (rid, n, before, after)
SELECT r.rowid, ROW_NUMBER() OVER (PARTITION BY r.rowid ORDER BY k.id),
    json_quote(k.key) || ': ',
    json_quote(replace(k.key, '"store_id": "' || x.old_id || '"',
        '"store_id": "' || x.new_id || '"')) || ': '
FROM invocation_records AS r
JOIN agents AS a ON a.id = r.agent_id AND a.kind = 'pipeline'
CROSS JOIN json_each(
    CASE WHEN json_valid(r.context) THEN r.context END
) AS k
JOIN kst_split AS x ON x.old_id = CASE
    WHEN json_valid(k.key) AND json_extract(k.key, '$.type') = 'store_file'
        THEN json_extract(k.key, '$.store_id')
END
WHERE instr(r.context, 'store_file') > 0;

UPDATE invocation_records SET context = (
    WITH RECURSIVE step (n, text) AS (
        SELECT 0, invocation_records.context
        UNION ALL
        SELECT e.n, replace(s.text, e.before, e.after)
        FROM step AS s JOIN kst_record AS e
            ON e.rid = invocation_records.rowid AND e.n = s.n + 1
    )
    SELECT text FROM step ORDER BY n DESC LIMIT 1
)
WHERE rowid IN (SELECT rid FROM kst_record);

-- The arguments of a tool call: the field store_id at each depth, and the
-- elements of store_ids (SQLite puts quotes around this key in a path). A
-- call of an HA tool names no store.
CREATE TEMP TABLE kst_call (
    rid INTEGER NOT NULL,
    n INTEGER NOT NULL,
    path TEXT NOT NULL,
    id TEXT NOT NULL,
    PRIMARY KEY (rid, n)
);

INSERT INTO kst_call (rid, n, path, id)
SELECT c.rowid, ROW_NUMBER() OVER (PARTITION BY c.rowid ORDER BY k.id),
    k.fullkey, x.new_id
FROM turn_tool_calls AS c
JOIN turns AS t ON t.id = c.turn_id
JOIN agents AS a ON a.id = t.agent_id AND a.kind = 'pipeline'
CROSS JOIN json_tree(
    CASE WHEN json_valid(c.arguments) THEN c.arguments END
) AS k
JOIN kst_split AS x ON x.old_id = k.atom
WHERE instr(c.arguments, 'store_id') > 0 AND c.tool NOT LIKE 'ha.%'
    AND k.type = 'text'
    AND (k.key = 'store_id' OR k.path GLOB '*."store_ids"'
        OR k.path GLOB '*.store_ids');

UPDATE turn_tool_calls SET arguments = (
    WITH RECURSIVE step (n, text) AS (
        SELECT 0, turn_tool_calls.arguments
        UNION ALL
        SELECT e.n, json_replace(s.text, e.path, e.id)
        FROM step AS s JOIN kst_call AS e
            ON e.rid = turn_tool_calls.rowid AND e.n = s.n + 1
    )
    SELECT text FROM step ORDER BY n DESC LIMIT 1
)
WHERE rowid IN (SELECT rid FROM kst_call);

-- ------------------------------------- the attachments of machine agents

INSERT INTO knowledge_store_types_backup (tbl, row_key, old)
SELECT 'agent_versions', json_array(v.agent_id, v.version),
    json_extract(v.definition, '$.knowledge')
FROM agents AS a JOIN agent_versions AS v ON v.agent_id = a.id
WHERE a.kind = 'machine' AND json_array_length(v.definition, '$.knowledge') > 0;

INSERT INTO knowledge_store_types_backup (tbl, row_key, old)
SELECT 'agents', json_array(id), json_extract(builtin_definition, '$.knowledge')
FROM agents
WHERE kind = 'machine' AND builtin_definition IS NOT NULL
    AND json_array_length(builtin_definition, '$.knowledge') > 0;

UPDATE agent_versions
SET definition = json_set(definition, '$.knowledge', json('[]'))
WHERE agent_id IN (SELECT id FROM agents WHERE kind = 'machine')
    AND json_array_length(definition, '$.knowledge') > 0;

UPDATE agents
SET builtin_definition = json_set(builtin_definition, '$.knowledge', json('[]'))
WHERE kind = 'machine' AND builtin_definition IS NOT NULL
    AND json_array_length(builtin_definition, '$.knowledge') > 0;

-- ----------------------------------------------------------- the settings

-- <kind>.embedding_model: the model that the operator selected, or null.
-- With no row, the option default applies. <kind>.embedded_model: the key
-- of the model whose vectors are complete. The search uses it. The row
-- embedding_model stays for the older release.
INSERT INTO knowledge_settings (key, value)
SELECT k.kind || '.embedding_model', s.value
FROM knowledge_settings AS s
JOIN (SELECT 'pipeline' AS kind UNION ALL SELECT 'code') AS k
WHERE s.key = 'embedding_model';

INSERT INTO knowledge_settings (key, value)
SELECT k.kind || '.embedded_model', m.model
FROM (SELECT 'pipeline' AS kind UNION ALL SELECT 'code') AS k
JOIN (
    SELECT COALESCE(
        (
            SELECT json_extract(value, '$.provider') || ':'
                || json_extract(value, '$.model') || ':'
                || COALESCE(json_extract(value, '$.dimensions'), '')
            FROM knowledge_settings WHERE key = 'embedding_model'
        ),
        (SELECT model FROM search_embeddings LIMIT 1)
    ) AS model
) AS m
WHERE m.model IS NOT NULL;

INSERT INTO knowledge_store_types_backup (tbl, row_key, old, new)
SELECT 'app_settings', key, value, updated_at FROM app_settings
WHERE key = 'no_agent_daily_budget_usd';

DELETE FROM app_settings WHERE key = 'no_agent_daily_budget_usd';

INSERT INTO knowledge_store_types_backup (tbl, row_key, old, new)
SELECT 'knowledge_settings', k.kind || '.embedding_model',
    COALESCE(s.value, ''), 'null'
FROM (SELECT 'pipeline' AS kind UNION ALL SELECT 'code') AS k
JOIN knowledge_store_types_backup AS b
    ON b.tbl = 'app_settings' AND b.row_key = 'no_agent_daily_budget_usd'
    AND json_type(b.old) IN ('integer', 'real')
    AND CAST(b.old AS REAL) <= 0
LEFT JOIN knowledge_settings AS s ON s.key = 'embedding_model'
WHERE s.value IS NOT 'null';

INSERT OR REPLACE INTO knowledge_settings (key, value)
SELECT row_key, new FROM knowledge_store_types_backup
WHERE tbl = 'knowledge_settings';

DROP TABLE kst_named;
DROP TABLE kst_type;
DROP TABLE kst_split;
DROP TABLE kst_edit;
DROP TABLE kst_text;
DROP TABLE kst_record;
DROP TABLE kst_call;
