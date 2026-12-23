-- One append-only history per agent, in epochs (range 0400-0499, task-24).
--
-- An epoch is one base prompt plus the history that follows it (design
-- section 13.1). history_epochs holds one row for each epoch of an agent:
--
-- - base: the base prompt text, rendered once at the start of the epoch.
--   Each turn of the epoch sends this text unchanged.
-- - fingerprint and parts: hashes of the settings that the base prompt
--   comes from (tool definitions, instructions, scopes, store settings). A
--   different fingerprint at the start of a turn starts a new epoch.
-- - state: the rules, schedules, subscriptions, store files and main files
--   that the base prompt and the update entries describe. The runtime
--   compares it with the current state and writes update entries.
-- - reasons: why the epoch started, as a JSON list (first, instructions,
--   definition, stores, size, manual).
-- - summary: the summary of the previous epoch from the summary model.
--
-- history_entries holds the entries of the history in order. seq counts
-- per agent across all epochs. text is the rendered text of the entry: it
-- never changes, so the prompt prefix stays byte-identical.
--
-- turns.epoch is the epoch of the prompt of a turn. turns.history_seq is
-- the last history entry in that prompt.
--
-- The running summaries per source (source_summaries) end here. The app has
-- no stored agent data in use, so the table goes without a data migration.
-- turn_compactions gets the kind 'epoch' in place of 'running_summary'.

DROP TABLE source_summaries;

ALTER TABLE turns ADD COLUMN epoch INTEGER;
ALTER TABLE turns ADD COLUMN history_seq INTEGER;

CREATE TABLE turn_compactions_new (
    id INTEGER PRIMARY KEY,
    turn_id TEXT NOT NULL REFERENCES turns (id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (
        kind IN ('tool_result_cut', 'in_turn', 'epoch', 'main_file_request')
    ),
    detail TEXT NOT NULL,
    summary TEXT
) STRICT;

INSERT INTO turn_compactions_new (id, turn_id, created_at, kind, detail, summary)
SELECT
    id,
    turn_id,
    created_at,
    CASE kind WHEN 'running_summary' THEN 'epoch' ELSE kind END,
    detail,
    summary
FROM turn_compactions;

DROP TABLE turn_compactions;
ALTER TABLE turn_compactions_new RENAME TO turn_compactions;
CREATE INDEX turn_compactions_turn ON turn_compactions (turn_id);

CREATE TABLE history_epochs (
    agent_id TEXT NOT NULL REFERENCES agents (id),
    epoch INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    reasons TEXT NOT NULL,
    agent_version INTEGER NOT NULL,
    previous_version INTEGER,
    instructions_sha256 TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    parts TEXT NOT NULL,
    base TEXT NOT NULL,
    state TEXT NOT NULL,
    summary TEXT,
    summary_model TEXT,
    summary_error TEXT,
    PRIMARY KEY (agent_id, epoch)
) STRICT;

CREATE TABLE history_entries (
    agent_id TEXT NOT NULL REFERENCES agents (id),
    seq INTEGER NOT NULL,
    epoch INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('turn', 'update', 'summary', 'message')),
    turn_id TEXT,
    source TEXT,
    conversation_id TEXT,
    text TEXT NOT NULL,
    PRIMARY KEY (agent_id, seq),
    FOREIGN KEY (agent_id, epoch) REFERENCES history_epochs (agent_id, epoch)
) STRICT;

CREATE INDEX history_entries_epoch ON history_entries (agent_id, epoch, seq);
CREATE INDEX history_entries_turn ON history_entries (turn_id);
