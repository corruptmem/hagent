-- TASK-247. Older images and services still read chat_model from GET /self.
-- Keep their choice across edits. Leave all definition versions intact.
CREATE TABLE machine_legacy_models (
    agent_id TEXT PRIMARY KEY REFERENCES agents (id) ON DELETE CASCADE,
    model_key TEXT NOT NULL,
    effort TEXT
) STRICT;

INSERT INTO machine_legacy_models (agent_id, model_key, effort)
SELECT a.id,
       json_extract(v.definition, '$.models.chat.provider') || '/' ||
       trim(json_extract(v.definition, '$.models.chat.model')),
       json_extract(v.definition, '$.models.chat.reasoning_effort')
FROM agents AS a
JOIN agent_versions AS v ON v.agent_id = a.id AND v.version = a.current_version
WHERE a.kind = 'machine' AND a.deleted_at IS NULL
  AND json_type(v.definition, '$.models.chat.model') = 'text';
