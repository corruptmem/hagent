-- Built-in agents and stores (task-31.3).
--
-- agents.builtin_key names an agent that the app creates itself, for
-- example 'admin' for the admin agent. It is NULL for an agent that a
-- person creates. The row of a deleted agent keeps its key, so that the app
-- knows that it created the agent once and does not create it again on the
-- next start. At most one live agent has each key.
--
-- knowledge_stores.builtin = 1 marks a store that the app writes itself,
-- for example the reference store of the admin agent. The app replaces its
-- content on each start. People and agents cannot change it.

ALTER TABLE agents ADD COLUMN builtin_key TEXT;

CREATE UNIQUE INDEX agents_live_builtin_key
    ON agents (builtin_key)
    WHERE builtin_key IS NOT NULL AND deleted_at IS NULL;

ALTER TABLE knowledge_stores ADD COLUMN builtin INTEGER NOT NULL DEFAULT 0
    CHECK (builtin IN (0, 1));
