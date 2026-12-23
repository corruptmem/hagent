-- TASK-115: each code agent selects library skills with the definition
-- field library_skills. A new code agent gets the installation default
-- set. This migration gives the built-in default set to each live code
-- agent that has no selection yet. It changes the current definition
-- version in place, as migration 20261202074107 does. The repository sync
-- at the next start writes the field into [core] of agent.toml.
--
-- The list is the same as skills_library.DEFAULT_LIBRARY_SKILLS. A test
-- keeps both lists the same.
--
-- The release before this migration cannot parse a definition with the
-- field library_skills. The file
-- storage/revert/20261202120832_library_skills.sql removes the field again
-- (app/README.md, "How to revert a migration").

UPDATE agent_versions
SET definition = json_set(
    definition,
    '$.library_skills',
    json_array(
        'agent-notes',
        'choosing-a-model',
        'commit-messages',
        'karpathy-guidelines',
        'systematic-debugging',
        'test-driven-development',
        'validating-against-independent-evidence',
        'verification-before-completion',
        'writing-plans'
    )
)
WHERE json_extract(definition, '$.kind') = 'code'
    AND json_type(definition, '$.library_skills') IS NOT 'array'
    AND EXISTS (
        SELECT 1 FROM agents AS a
        WHERE a.id = agent_versions.agent_id
            AND a.current_version = agent_versions.version
            AND a.deleted_at IS NULL
    );
