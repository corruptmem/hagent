-- TASK-157: the core has no model allowlist. An agent can call each model
-- that the app knows and that the installation setting allowed_models
-- allows. This migration removes guardrails.models (the allowlist and its
-- price limits) from each definition version and each built-in copy, so
-- that each stored version stays in the new form. The definition model
-- also drops the field on load, so an old client, an old agent.toml and an
-- old row still load.
--
-- Pipeline versions hold the handlers and the pipeline settings, not the
-- core, so they need no change.
--
-- The release before this migration reads a definition with no
-- guardrails.models (the default is an empty list). It then allows only
-- the chat, summary and job models in handler calls. The migration first
-- copies each removed list to guardrail_models_backup. The file
-- storage/revert/20261205011930_remove_guardrail_models.sql puts the lists
-- back (app/README.md, "How to revert a migration").
--
-- tbl: agent_versions or agents. row_key: the JSON array of the primary
-- key ([agent_id, version] or [id]). INSERT OR IGNORE keeps the first copy
-- when the file runs again.

CREATE TABLE IF NOT EXISTS guardrail_models_backup (
    tbl TEXT NOT NULL,
    row_key TEXT NOT NULL,
    models TEXT NOT NULL,
    PRIMARY KEY (tbl, row_key)
) STRICT;

INSERT OR IGNORE INTO guardrail_models_backup (tbl, row_key, models)
SELECT 'agent_versions', json_array(agent_id, version),
    json_extract(definition, '$.guardrails.models')
FROM agent_versions
WHERE json_type(definition, '$.guardrails.models') = 'array'
    AND json_array_length(definition, '$.guardrails.models') > 0;

INSERT OR IGNORE INTO guardrail_models_backup (tbl, row_key, models)
SELECT 'agents', json_array(id), json_extract(builtin_definition, '$.guardrails.models')
FROM agents
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.guardrails.models') = 'array'
    AND json_array_length(builtin_definition, '$.guardrails.models') > 0;

UPDATE agent_versions
SET definition = json_remove(definition, '$.guardrails.models')
WHERE json_type(definition, '$.guardrails.models') IS NOT NULL;

UPDATE agents
SET builtin_definition = json_remove(builtin_definition, '$.guardrails.models')
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.guardrails.models') IS NOT NULL;
