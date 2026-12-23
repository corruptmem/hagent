-- TASK-143: a code agent has no summary model. It sets a model for each
-- job in models.jobs, and a job with no model uses the chat model. The
-- definition check now refuses models.summary for an agent of the kind
-- code. This migration sets models.summary to null in each definition
-- version and each built-in copy of a code agent, so that each stored
-- version stays valid (also an old version that the operator restores).
-- Each job of the agent then runs on the chat model. A pipeline agent
-- keeps its summary model. The repository sync at the next start writes
-- the new [core] into agent.toml.
--
-- The release before this migration accepts a null summary model, but it
-- refuses the field models.jobs, which this release writes into each
-- definition. The file storage/revert/20261204124430_code_job_models.sql
-- removes the field and puts back the old summary models (app/README.md,
-- "How to revert a migration"). The migration first copies each summary
-- model that it removes to the table code_summary_backup.
--
-- tbl: agent_versions or agents. row_key: the JSON array of the primary
-- key ([agent_id, version] or [id]). INSERT OR IGNORE keeps the first copy
-- when the file runs again.

CREATE TABLE IF NOT EXISTS code_summary_backup (
    tbl TEXT NOT NULL,
    row_key TEXT NOT NULL,
    summary TEXT NOT NULL,
    PRIMARY KEY (tbl, row_key)
) STRICT;

INSERT OR IGNORE INTO code_summary_backup (tbl, row_key, summary)
SELECT 'agent_versions', json_array(agent_id, version),
    json_extract(definition, '$.models.summary')
FROM agent_versions
WHERE json_extract(definition, '$.kind') = 'code'
    AND json_type(definition, '$.models.summary') = 'object';

INSERT OR IGNORE INTO code_summary_backup (tbl, row_key, summary)
SELECT 'agents', json_array(id), json_extract(builtin_definition, '$.models.summary')
FROM agents
WHERE builtin_definition IS NOT NULL
    AND json_extract(builtin_definition, '$.kind') = 'code'
    AND json_type(builtin_definition, '$.models.summary') = 'object';

UPDATE agent_versions
SET definition = json_set(definition, '$.models.summary', json('null'))
WHERE json_extract(definition, '$.kind') = 'code'
    AND json_type(definition, '$.models.summary') = 'object';

UPDATE agents
SET builtin_definition = json_set(
    builtin_definition, '$.models.summary', json('null')
)
WHERE builtin_definition IS NOT NULL
    AND json_extract(builtin_definition, '$.kind') = 'code'
    AND json_type(builtin_definition, '$.models.summary') = 'object';
