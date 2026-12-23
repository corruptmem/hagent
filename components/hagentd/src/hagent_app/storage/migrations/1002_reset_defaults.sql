-- Reset to default (task-32).
--
-- agents.builtin_definition holds the built-in default definition of an
-- agent that the app creates itself, as canonical JSON text. It is NULL for
-- an agent that a person creates. "Reset to default" uses it when it is
-- set. Otherwise the reset uses the defaults of a new agent.

ALTER TABLE agents ADD COLUMN builtin_definition TEXT;

-- app_settings_history records every change of app_settings (task-32).
-- Each row holds the stored values before and after the change, so that a
-- person can return the settings to an earlier state.
--
-- before and after are JSON objects: each setting name with its stored
-- value or null. keys_before and keys_after are JSON objects: each provider
-- with true when the settings hold an API key. A row never holds the value
-- of an API key, and a restore never changes a key.
--
-- actor_kind is 'person' (the management UI), 'agent' or 'app'. actor_id
-- is the HA user ID or the agent ID, or NULL when the app does not know it.

CREATE TABLE app_settings_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    changed_at TEXT NOT NULL,
    actor_kind TEXT NOT NULL CHECK (actor_kind IN ('person', 'agent', 'app')),
    actor_id TEXT,
    action TEXT NOT NULL
        CHECK (action IN ('change', 'reset', 'restore', 'key_set', 'key_delete')),
    names TEXT NOT NULL,
    before TEXT NOT NULL,
    after TEXT NOT NULL,
    keys_before TEXT NOT NULL,
    keys_after TEXT NOT NULL,
    restored_from INTEGER REFERENCES app_settings_history (id)
) STRICT;
