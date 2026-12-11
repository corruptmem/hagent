-- TASK-210.9: the state records of the machines (design-machine section 13).
--
-- machine_states holds one row for each start, stop, crash and OOM kill.
--   at      the time of the change, or the time at which the app saw it
--   after   the app last saw the old state at this time; NULL when "at" is
--           the time of the change
--   cause   who caused it: the operator, the app, a program on the host, the
--           machine itself, or unknown
--   count   the number of stopped processes of an OOM record
--
-- machine_state_marks holds the last state that the app saw. The app compares
-- Incus with it, so an event that comes two times gives one record.
--   started_at  the start time from Incus
--   oom_kills   the OOM count of this run of the machine
--
-- machine_holds holds one row for each machine that the operator stopped. The
-- app does not start such a machine.
--
-- Cost: three new tables. No row of another table changes.

CREATE TABLE machine_states (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('start', 'stop', 'crash', 'oom')),
    cause TEXT NOT NULL CHECK (cause IN (
        'operator', 'app', 'host', 'machine', 'unknown'
    )),
    reason TEXT NOT NULL,
    at TEXT NOT NULL,
    after TEXT,
    count INTEGER
) STRICT;

CREATE INDEX machine_states_agent ON machine_states (agent_id, id);
CREATE INDEX machine_states_at ON machine_states (at);

CREATE TABLE machine_state_marks (
    agent_id TEXT PRIMARY KEY,
    running INTEGER NOT NULL,
    started_at TEXT,
    oom_kills INTEGER NOT NULL DEFAULT 0,
    seen_at TEXT NOT NULL
) STRICT;

CREATE TABLE machine_holds (
    agent_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
) STRICT;
