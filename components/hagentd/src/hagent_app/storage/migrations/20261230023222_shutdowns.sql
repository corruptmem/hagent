-- TASK-288: the planned shutdown and the maintenance mode (design-machine
-- section 22).
--
-- shutdowns holds each planned stop of the agents. At most one row is open.
--   state             'planned': the agents run and prepare. 'stopping': no agent
--                     starts, and the app stops the machines. 'maintenance': no
--                     machine runs. 'ended' and 'cancelled': over.
--   origin            'ui' or 'host': who started it.
--   by_id, by_name    the person of the session. NULL with the login off, and for
--                     the host.
--   stops_at          the end of the time to prepare.
--   closed_at         the time from which no agent could start.
--   reached_at        the time at which no machine ran any more.
--
-- shutdown_agents holds what the app knows about each agent.
--   notice   the row ID of the item in machine_inbox that told the agent.
--   ran      1: the machine ran at closed_at, so it starts again at the end.
--   wants    1: a start of the machine was asked for after closed_at.
--   was_on   1: the agent could run at closed_at: on, and not stopped by a person.
--   version  the definition version at closed_at. NULL: the agent, or this row, is
--            newer. The end compares was_on and version with the agent, so a crash
--            of the app loses no start.
--
-- Cost: an older release ignores both tables. It does not know the mode, so it
-- runs the agents. After the next update, the mode is on again until somebody
-- ends it. An older release gives an agent a waiting item 'shutdown' as each
-- other item. So a rollback needs no revert file.

CREATE TABLE shutdowns (
    id TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK (state IN (
        'planned', 'stopping', 'maintenance', 'ended', 'cancelled'
    )),
    origin TEXT NOT NULL CHECK (origin IN ('ui', 'host')),
    by_id TEXT,
    by_name TEXT,
    reason TEXT,
    prepare_seconds INTEGER NOT NULL,
    expected_seconds INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    stops_at TEXT NOT NULL,
    closed_at TEXT,
    reached_at TEXT,
    ended_at TEXT
) STRICT;

CREATE UNIQUE INDEX shutdowns_open ON shutdowns ((1))
    WHERE state IN ('planned', 'stopping', 'maintenance');

CREATE TABLE shutdown_agents (
    shutdown_id TEXT NOT NULL REFERENCES shutdowns (id) ON DELETE CASCADE,
    agent_id TEXT NOT NULL,
    notice INTEGER,
    ready_at TEXT,
    note TEXT,
    ran INTEGER NOT NULL DEFAULT 0 CHECK (ran IN (0, 1)),
    wants INTEGER NOT NULL DEFAULT 0 CHECK (wants IN (0, 1)),
    was_on INTEGER NOT NULL DEFAULT 0 CHECK (was_on IN (0, 1)),
    version INTEGER,
    PRIMARY KEY (shutdown_id, agent_id)
) STRICT;
