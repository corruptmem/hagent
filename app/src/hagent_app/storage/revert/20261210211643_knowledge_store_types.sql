-- Revert migration 20261210211643_knowledge_store_types (TASK-231.6).
--
-- Run this file before you install a release older than that migration.
-- Stop the app first. Use "sqlite3 -bail": the file is one transaction,
-- and an error must stop it. app/README.md ("How to revert a migration")
-- gives the steps.
--
-- The older release has one set of stores, one embedding model and the
-- setting no_agent_daily_budget_usd. This file:
--
-- - puts the original store IDs back into the definitions, rules and
--   pipelines of the pipeline agents and into their records, also in rows
--   written after the upgrade. It keeps the copy when the operator deleted
--   the original, or when the agent also attaches the original: a definition
--   cannot have one store two times.
-- - keeps each copy as a shared store that no agent attaches. Text that a
--   pipeline agent wrote after the upgrade is only there.
-- - gives a private store back to the original.
-- - deletes the second reference store: the app writes its text.
-- - adds a suffix to the name of a pipeline store that a code store also
--   has.
-- - puts back the attachments of machine agents and the removed setting.
-- - turns vector search off when a type uses another model than before the
--   upgrade. Else the older release would embed each text again, for a
--   price. A vector search that only the upgrade turned off goes on again.
--   Vectors that the newer release deleted do not come back.
-- - drops the new columns, the backup table and the row of the migration,
--   so a later upgrade runs it again.

BEGIN IMMEDIATE;

CREATE TEMP TABLE kst_back (
    new_id TEXT PRIMARY KEY,
    old_id TEXT NOT NULL
);

INSERT INTO kst_back (new_id, old_id)
SELECT b.row_key, b.old
FROM knowledge_store_types_backup AS b
JOIN knowledge_stores AS s ON s.id = b.old AND s.deleted_at IS NULL
WHERE b.tbl = 'split';

-- A new installation has both reference stores and no backup row.
INSERT OR IGNORE INTO kst_back (new_id, old_id) VALUES
    ('00000000000000000000000000000a02', '00000000000000000000000000000a01');

-- The agents whose current definition names a copy and its original. Their
-- rules and records keep the copy too.
CREATE TEMP TABLE kst_both AS
SELECT DISTINCT a.id AS agent_id, x.new_id AS new_id
FROM agents AS a
JOIN agent_versions AS v
    ON v.agent_id = a.id AND v.version = a.current_version
JOIN json_each(v.definition, '$.knowledge') AS k
JOIN kst_back AS x ON x.new_id = json_extract(k.value, '$.store_id')
WHERE k.type = 'object' AND EXISTS (
    SELECT 1 FROM json_each(v.definition, '$.knowledge') AS o
    WHERE o.type = 'object'
        AND json_extract(o.value, '$.store_id') = x.old_id
);

CREATE TEMP TABLE kst_edit (
    tbl TEXT NOT NULL,
    rid INTEGER NOT NULL,
    n INTEGER NOT NULL,
    new_id TEXT NOT NULL,
    old_id TEXT NOT NULL,
    PRIMARY KEY (tbl, rid, n)
);

INSERT INTO kst_edit (tbl, rid, n, new_id, old_id)
SELECT f.tbl, f.rid,
    ROW_NUMBER() OVER (PARTITION BY f.tbl, f.rid ORDER BY f.new_id),
    f.new_id, f.old_id
FROM (
    SELECT DISTINCT 'agent_versions' AS tbl, v.rowid AS rid, x.new_id, x.old_id
    FROM agent_versions AS v
    JOIN json_each(v.definition, '$.knowledge') AS k
    JOIN kst_back AS x ON x.new_id = json_extract(k.value, '$.store_id')
    WHERE k.type = 'object' AND NOT EXISTS (
        SELECT 1 FROM json_each(v.definition, '$.knowledge') AS o
        WHERE o.type = 'object'
            AND json_extract(o.value, '$.store_id') = x.old_id
    )
    UNION ALL
    SELECT DISTINCT 'agents', a.rowid, x.new_id, x.old_id
    FROM agents AS a
    JOIN json_each(a.builtin_definition, '$.knowledge') AS k
    JOIN kst_back AS x ON x.new_id = json_extract(k.value, '$.store_id')
    WHERE a.builtin_definition IS NOT NULL AND k.type = 'object'
        AND NOT EXISTS (
            SELECT 1 FROM json_each(a.builtin_definition, '$.knowledge') AS o
            WHERE o.type = 'object'
                AND json_extract(o.value, '$.store_id') = x.old_id
        )
    UNION ALL
    SELECT DISTINCT 'rule_versions', v.rowid, x.new_id, x.old_id
    FROM rule_versions AS v
    JOIN rules AS r ON r.id = v.rule_id
    JOIN json_tree(v.spec) AS k
    JOIN kst_back AS x ON x.new_id = k.atom
    WHERE k.type = 'text' AND NOT EXISTS (
        SELECT 1 FROM kst_both AS b
        WHERE b.agent_id = r.agent_id AND b.new_id = x.new_id
    )
    UNION ALL
    SELECT DISTINCT 'pipeline_versions', v.rowid, x.new_id, x.old_id
    FROM pipeline_versions AS v
    JOIN json_tree(v.config) AS k
    JOIN kst_back AS x ON x.new_id = k.atom
    WHERE k.type = 'text' AND NOT EXISTS (
        SELECT 1 FROM kst_both AS b
        WHERE b.agent_id = v.agent_id AND b.new_id = x.new_id
    )
) AS f;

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
    SELECT s.tbl, s.rid, e.n, replace(s.text, e.new_id, e.old_id)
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
    json_quote(replace(k.key, '"store_id": "' || x.new_id || '"',
        '"store_id": "' || x.old_id || '"')) || ': '
FROM invocation_records AS r
JOIN agents AS a ON a.id = r.agent_id AND a.kind = 'pipeline'
CROSS JOIN json_each(
    CASE WHEN json_valid(r.context) THEN r.context END
) AS k
JOIN kst_back AS x ON x.new_id = CASE
    WHEN json_valid(k.key) AND json_extract(k.key, '$.type') = 'store_file'
        THEN json_extract(k.key, '$.store_id')
END
WHERE instr(r.context, 'store_file') > 0 AND NOT EXISTS (
    SELECT 1 FROM kst_both AS b
    WHERE b.agent_id = a.id AND b.new_id = x.new_id
);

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
    k.fullkey, x.old_id
FROM turn_tool_calls AS c
JOIN turns AS t ON t.id = c.turn_id
JOIN agents AS a ON a.id = t.agent_id AND a.kind = 'pipeline'
CROSS JOIN json_tree(
    CASE WHEN json_valid(c.arguments) THEN c.arguments END
) AS k
JOIN kst_back AS x ON x.new_id = k.atom
WHERE instr(c.arguments, 'store_id') > 0 AND c.tool NOT LIKE 'ha.%'
    AND k.type = 'text'
    AND (k.key = 'store_id' OR k.path GLOB '*."store_ids"'
        OR k.path GLOB '*.store_ids') AND NOT EXISTS (
    SELECT 1 FROM kst_both AS b
    WHERE b.agent_id = a.id AND b.new_id = x.new_id
);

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

-- The private store of a pipeline agent: the original takes the flag back.
CREATE TEMP TABLE kst_private AS
SELECT x.new_id, x.old_id, s.owner_agent_id AS owner
FROM kst_back AS x JOIN knowledge_stores AS s ON s.id = x.new_id
WHERE s.private = 1;

UPDATE knowledge_stores SET private = 0, owner_agent_id = NULL
WHERE id IN (SELECT new_id FROM kst_private);

UPDATE knowledge_stores SET private = 1, owner_agent_id = p.owner
FROM kst_private AS p WHERE p.old_id = knowledge_stores.id;

-- The foreign keys are off in the sqlite3 program, so each table goes by
-- itself.
DELETE FROM search_passages
WHERE collection = 'knowledge' AND store_id = '00000000000000000000000000000a02';
DELETE FROM knowledge_document_sections WHERE item_id IN (
    SELECT id FROM knowledge_items
    WHERE store_id = '00000000000000000000000000000a02'
);
DELETE FROM knowledge_items WHERE store_id = '00000000000000000000000000000a02';
DELETE FROM knowledge_item_versions
WHERE store_id = '00000000000000000000000000000a02';
DELETE FROM knowledge_stores WHERE id = '00000000000000000000000000000a02';

DROP INDEX knowledge_stores_name;

UPDATE knowledge_stores
SET name = substr(name, 1, 46) || '_pipeline_' || substr(id, 1, 6)
WHERE agent_kind IS NOT 'code' AND EXISTS (
    SELECT 1 FROM knowledge_stores AS o
    WHERE o.agent_kind = 'code' AND o.name = knowledge_stores.name COLLATE NOCASE
);

ALTER TABLE knowledge_stores DROP COLUMN agent_kind;
ALTER TABLE knowledge_stores DROP COLUMN copy_of;
ALTER TABLE provider_calls DROP COLUMN harness;
ALTER TABLE budget_reservations DROP COLUMN harness;

CREATE UNIQUE INDEX knowledge_stores_name
    ON knowledge_stores (name COLLATE NOCASE);

UPDATE agent_versions
SET definition = json_set(definition, '$.knowledge', json(b.old))
FROM knowledge_store_types_backup AS b
WHERE b.tbl = 'agent_versions'
    AND b.row_key = json_array(agent_versions.agent_id, agent_versions.version);

UPDATE agents
SET builtin_definition = json_set(builtin_definition, '$.knowledge', json(b.old))
FROM knowledge_store_types_backup AS b
WHERE b.tbl = 'agents' AND b.row_key = json_array(agents.id)
    AND agents.builtin_definition IS NOT NULL;

INSERT OR REPLACE INTO app_settings (key, value, updated_at)
SELECT row_key, old, new FROM knowledge_store_types_backup
WHERE tbl = 'app_settings';

-- A row "<kind>.embedding_model" that differs from the row of the older
-- release is a change after the upgrade.
INSERT OR REPLACE INTO knowledge_settings (key, value)
SELECT 'embedding_model', 'null'
WHERE EXISTS (
    SELECT 1 FROM knowledge_settings AS t
    WHERE t.key IN ('pipeline.embedding_model', 'code.embedding_model')
        AND t.value IS NOT (
            SELECT value FROM knowledge_settings WHERE key = 'embedding_model'
        )
        AND NOT EXISTS (
            SELECT 1 FROM knowledge_store_types_backup AS b
            WHERE b.tbl = 'knowledge_settings' AND b.row_key = t.key
                AND b.new = t.value
        )
);

DELETE FROM knowledge_settings
WHERE key IN ('pipeline.embedding_model', 'code.embedding_model',
    'pipeline.embedded_model', 'code.embedded_model',
    'pipeline.kept_models', 'code.kept_models');

DROP TABLE kst_back;
DROP TABLE kst_both;
DROP TABLE kst_record;
DROP TABLE kst_call;
DROP TABLE kst_edit;
DROP TABLE kst_text;
DROP TABLE kst_private;
DROP TABLE knowledge_store_types_backup;

DELETE FROM schema_migrations WHERE version = 20261210211643;

COMMIT;
