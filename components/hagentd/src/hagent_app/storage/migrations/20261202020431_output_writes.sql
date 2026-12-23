-- TASK-111: the write history of managed outputs (the Outputs tab).
--
-- The table managed_outputs keeps only the current value of an output.
-- This table keeps one row for each write of a value: a live write
-- (output.set or the outputs of a code result) and a would-be write of a
-- code agent in shadow mode.
--
-- invocation_id is the invocation that wrote the value, or NULL when the
-- writer had no invocation. value is the JSON value (NULL: HA shows
-- unknown). shadow is 1 for a would-be write: no value reached HA. changed
-- is 1 when a live write changed the value, and 0 when it sent the same
-- value again (a confirmation). A shadow row always has changed = 1.
--
-- The outputs component keeps at most a fixed number of rows for each
-- output, and deletes the rows of an output with the output.
--
-- The would-be writes of outputs that code_shadow_writes already holds
-- become rows here, so the shadow history starts complete. The copy takes
-- only the rows of outputs that exist now, of agents that are not deleted,
-- and only the newest 2000 rows for each output (MAX_ROWS_PER_OUTPUT in
-- outputs/history.py). The rows keep the order of code_shadow_writes.

CREATE TABLE output_writes (
    id INTEGER PRIMARY KEY,
    agent_id TEXT NOT NULL,
    key TEXT NOT NULL,
    invocation_id TEXT,
    written_at TEXT NOT NULL,
    value TEXT,
    shadow INTEGER NOT NULL CHECK (shadow IN (0, 1)),
    changed INTEGER NOT NULL CHECK (changed IN (0, 1))
) STRICT;

CREATE INDEX output_writes_key ON output_writes (agent_id, key, shadow, id);

INSERT INTO output_writes (agent_id, key, invocation_id, written_at, value,
    shadow, changed)
SELECT agent_id, key, invocation_id, written_at, value, 1, 1
FROM (
    SELECT w.id, w.agent_id, w.target AS key, w.invocation_id,
        w.created_at AS written_at, w.value,
        ROW_NUMBER() OVER (
            PARTITION BY w.agent_id, w.target ORDER BY w.id DESC
        ) AS n
    FROM code_shadow_writes AS w
    JOIN managed_outputs AS m ON m.agent_id = w.agent_id AND m.key = w.target
    JOIN agents AS a ON a.id = w.agent_id AND a.deleted_at IS NULL
    WHERE w.kind = 'output'
)
WHERE n <= 2000
ORDER BY id;
