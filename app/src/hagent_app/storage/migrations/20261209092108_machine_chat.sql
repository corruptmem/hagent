-- TASK-210.5: the operator chat of machine agents over AG-UI
-- (design-machine sections 5.6, 5.7, 7 and 9).
--
-- machine_ports holds the ports that a machine agent declares through the
-- channel path /ports. This task serves the reserved modes 'agui' and
-- 'mcp' only. TASK-210.6 adds the other modes. A machine has at most one
-- port of each reserved mode. The outer shell checks that rule.
--
-- machine_origins holds the sandbox origin of each machine agent: the
-- listener port of the app that serves the content of that agent only.
-- The app gives the port once and keeps it.
--
-- machine_runs holds each AG-UI run of a machine agent. A run that the app
-- starts has an invocation (invocation_id). A run that the agent starts
-- itself (POST /ui/events) has none. input is the RunAgentInput that the
-- app sent, as JSON, or NULL for a run of the agent. machine_run_events
-- holds the events of each run in their order (seq).
--
-- invocations.machine_path is 1 for an invocation that the machine harness
-- ended. The CHECK of invocations.path (migration 1480) does not allow
-- 'machine', and SQLite cannot change a CHECK in place. A rebuild rewrites
-- the whole table, and the live table is large. So such a row has the path
-- 'agent_turn' and the flag. router/store.py writes the flag and reads the
-- path as 'machine' when the flag is 1.
--
-- Cost: invocations is STRICT. SQLite runs a quick check of a STRICT
-- table after each ADD COLUMN, so the statement reads each row once. It
-- writes no row, so the WAL does not grow. An older release ignores the
-- column and the new tables, so the change needs no revert.

CREATE TABLE machine_ports (
    agent_id TEXT NOT NULL REFERENCES agents (id),
    name TEXT NOT NULL,
    mode TEXT NOT NULL,
    port INTEGER NOT NULL,
    title TEXT,
    path TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, name)
) STRICT;

CREATE TABLE machine_origins (
    agent_id TEXT PRIMARY KEY REFERENCES agents (id),
    port INTEGER NOT NULL UNIQUE,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE machine_runs (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    thread_id TEXT NOT NULL,
    invocation_id TEXT,
    source TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN (
        'running', 'finished', 'error', 'interrupted'
    )),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    error TEXT,
    input TEXT,
    result TEXT,
    event_count INTEGER NOT NULL DEFAULT 0,
    bytes INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE INDEX machine_runs_agent ON machine_runs (agent_id, started_at);
CREATE INDEX machine_runs_invocation ON machine_runs (invocation_id);

CREATE TABLE machine_run_events (
    run_id TEXT NOT NULL REFERENCES machine_runs (id),
    seq INTEGER NOT NULL,
    at TEXT NOT NULL,
    type TEXT NOT NULL,
    event TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
) STRICT;

ALTER TABLE invocations ADD COLUMN machine_path INTEGER NOT NULL DEFAULT 0;
