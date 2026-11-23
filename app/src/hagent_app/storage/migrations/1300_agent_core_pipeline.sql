-- Task-51.1: split each agent into a user-owned core and an agent-owned
-- pipeline (ADR 2026-11-22).
--
-- 1. pipeline_versions holds the versions of the pipeline of each agent:
--    the ordered handlers and their settings, with the reason and the
--    author of each change. The latest version is the current version.
-- 2. invocations records the pipeline version and the handler chain.
-- 3. Each agent gets pipeline version 1: its rules as rule handlers, in
--    their order, versions and states, and the decision model of its
--    current definition as the decision model of the pipeline.
-- 4. Every stored definition (each version and the built-in copy) becomes
--    a core:
--    - models.decision and models.review go to guardrails.models (the
--      model allowlist) and leave models;
--    - review becomes wake_up: reviews off -> no wake-up; mode cron -> a
--      minimum wake-up of 86400 seconds; mode flexible -> its maximum
--      interval (the old guarantee); the review prompt -> the wake-up note;
--    - fallback (the result mode) becomes on_failure;
--    - skills (the fallback skills of task-51.2) stays; a definition
--      without it gets an empty list.
--
-- A live database can have migration 1310 (task-51.2) before this one. The
-- runner then applies 1300 after 1310; this file does not depend on 1310.
-- 5. review_next (migration 1160) goes: the flexible review is gone.

CREATE TABLE pipeline_versions (
    agent_id TEXT NOT NULL REFERENCES agents (id),
    version INTEGER NOT NULL CHECK (version >= 1),
    config TEXT NOT NULL,
    reason TEXT NOT NULL,
    author TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, version)
) STRICT;

ALTER TABLE invocations ADD COLUMN pipeline_version INTEGER;
ALTER TABLE invocations ADD COLUMN handler_chain TEXT;

INSERT INTO pipeline_versions (agent_id, version, config, reason, author, created_at)
SELECT
    a.id,
    1,
    json_object(
        'handlers', json((
            SELECT json_group_array(
                json_object(
                    'type', 'rule',
                    'rule_id', r.id,
                    'version', r.current_version,
                    'state', r.state
                ) ORDER BY r.position
            )
            FROM rules r
            WHERE r.agent_id = a.id AND r.deleted_at IS NULL
        )),
        'settings', json_object(
            'decision_model', json(json_extract(v.definition, '$.models.decision'))
        )
    ),
    'migration 1300: the rules and the decision model of the definition',
    'migration',
    strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')
FROM agents a
JOIN agent_versions v ON v.agent_id = a.id AND v.version = a.current_version;

-- The model allowlist from the decision and review models.
CREATE TEMP TABLE core_1300 (
    agent_id TEXT,
    version INTEGER,
    builtin INTEGER NOT NULL,
    old TEXT NOT NULL,
    new TEXT
);

INSERT INTO core_1300 (agent_id, version, builtin, old)
SELECT agent_id, version, 0, definition FROM agent_versions
WHERE json_type(definition, '$.wake_up') IS NULL;

INSERT INTO core_1300 (agent_id, version, builtin, old)
SELECT id, NULL, 1, builtin_definition FROM agents
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.wake_up') IS NULL;

UPDATE core_1300 SET new = json_set(
    old,
    '$.guardrails', json_object(
        'models', json(CASE
            WHEN json_extract(old, '$.models.decision.model') IS NULL
                AND json_extract(old, '$.models.review.model') IS NULL
                THEN '[]'
            WHEN json_extract(old, '$.models.review.model') IS NULL
                OR (
                    json_extract(old, '$.models.decision.model')
                        = json_extract(old, '$.models.review.model')
                    AND json_extract(old, '$.models.decision.provider')
                        = json_extract(old, '$.models.review.provider')
                )
                THEN json_array(json_object(
                    'provider', json_extract(old, '$.models.decision.provider'),
                    'model', json_extract(old, '$.models.decision.model')
                ))
            WHEN json_extract(old, '$.models.decision.model') IS NULL
                THEN json_array(json_object(
                    'provider', json_extract(old, '$.models.review.provider'),
                    'model', json_extract(old, '$.models.review.model')
                ))
            ELSE json_array(
                json_object(
                    'provider', json_extract(old, '$.models.decision.provider'),
                    'model', json_extract(old, '$.models.decision.model')
                ),
                json_object(
                    'provider', json_extract(old, '$.models.review.provider'),
                    'model', json_extract(old, '$.models.review.model')
                )
            )
        END)
    ),
    '$.wake_up', json_object(
        'min_interval_seconds', CASE
            WHEN json_type(old, '$.review') IS NULL THEN 86400
            WHEN json_extract(old, '$.review.enabled') = 0 THEN NULL
            WHEN json_extract(old, '$.review.mode') = 'flexible'
                THEN COALESCE(json_extract(old, '$.review.max_interval_seconds'), 259200)
            ELSE 86400
        END,
        'note', json_extract(old, '$.review.prompt')
    ),
    '$.on_failure', json(COALESCE(json_extract(old, '$.fallback'), '{}'))
);

-- The fallback skills: migration 1310 (task-51.2) can run first on a live
-- database, and a definition of app 0.3.8 can hold skills already. Keep
-- them; add an empty list only where the key is missing.
UPDATE core_1300 SET new = json_insert(new, '$.skills', json('[]'));

UPDATE core_1300 SET new = json_remove(
    new, '$.review', '$.fallback', '$.models.decision', '$.models.review'
);

UPDATE agent_versions SET definition = (
    SELECT c.new FROM core_1300 c
    WHERE c.builtin = 0
        AND c.agent_id = agent_versions.agent_id
        AND c.version = agent_versions.version
)
WHERE EXISTS (
    SELECT 1 FROM core_1300 c
    WHERE c.builtin = 0
        AND c.agent_id = agent_versions.agent_id
        AND c.version = agent_versions.version
);

UPDATE agents SET builtin_definition = (
    SELECT c.new FROM core_1300 c WHERE c.builtin = 1 AND c.agent_id = agents.id
)
WHERE EXISTS (
    SELECT 1 FROM core_1300 c WHERE c.builtin = 1 AND c.agent_id = agents.id
);

DROP TABLE core_1300;

DROP TABLE review_next;
