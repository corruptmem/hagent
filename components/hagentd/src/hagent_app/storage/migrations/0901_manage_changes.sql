-- Manage change tools (range 0900-0999, task-31.2).
--
-- approval_requests.diff holds the change of a held manage call as JSON:
-- the target and each changed field with its old and new value. The app
-- computes it from the same frozen payload that runs after an accept. It
-- is NULL for other tools.
--
-- manage_changes records each change that a manage change tool made. A row
-- names the acting agent, the tool, the target and, for an approved call,
-- the approval request and the HA user who accepted it.
--
-- target_kind is agent, rule, schedule, subscription, store, file or
-- settings. target_id is the agent, item or store ID, or NULL for the
-- settings. target_version is the new definition or rule version, or the
-- new file version, when the target has versions. settings_entry_id is
-- the row of app_settings_history for a settings change. It has no
-- foreign key: migration 1002 creates that table after this file runs on a
-- new database.

ALTER TABLE approval_requests ADD COLUMN diff TEXT;

CREATE TABLE manage_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    changed_at TEXT NOT NULL,
    actor_agent_id TEXT NOT NULL,
    invocation_id TEXT,
    tool TEXT NOT NULL,
    action TEXT NOT NULL,
    target_kind TEXT NOT NULL CHECK (
        target_kind IN (
            'agent', 'rule', 'schedule', 'subscription', 'store', 'file',
            'settings'
        )
    ),
    target_id TEXT,
    target_path TEXT,
    target_version INTEGER,
    settings_entry_id INTEGER,
    approval_request_id TEXT,
    approved_by TEXT
) STRICT;

CREATE INDEX manage_changes_target ON manage_changes (target_kind, target_id);
CREATE INDEX manage_changes_actor ON manage_changes (actor_agent_id, changed_at);
