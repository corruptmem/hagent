-- The prune state of the pipeline rows of deleted agents (TASK-219,
-- pipeline/retention.py).
--
-- pipeline_prune holds one row for each deleted agent whose pipeline rows
-- the background prune removes: turns with their tool calls and
-- compactions, history entries and epochs, invocation records, backtests,
-- trials, output writes and the history passages of the search index.
--
-- records_next is the next rowid of invocation_records that the prune
-- reads. The table has no index on agent_id, so the prune reads it in
-- rowid windows: one pass for all deleted agents of a prune.
--
-- done_at is the time at which the prune found no row of the agent. A row
-- with done_at is skipped.
--
-- The migration adds a row for each agent that was deleted before it. It
-- reads only the agents table, and rewrites no other table.

CREATE TABLE pipeline_prune (
    agent_id TEXT PRIMARY KEY,
    records_next INTEGER NOT NULL DEFAULT 0,
    done_at TEXT
) STRICT;

INSERT INTO pipeline_prune (agent_id)
SELECT id FROM agents WHERE deleted_at IS NOT NULL;
