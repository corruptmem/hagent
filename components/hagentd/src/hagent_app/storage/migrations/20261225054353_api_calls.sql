-- TASK-268.4: agents call the api ports of their peers (design-machine
-- section 5.15).
--
-- machine_ports.peers: 1 when linked peers can call the api port. Each stored
-- port gets 0, so it stays closed.
--
-- machine_api_calls holds one row for each call. It is apart from
-- machine_port_calls: the hourly limit reads that table on each send, and API
-- calls can be many. So the CHECK of its kind does not change.
--   id           a UUID. The exchange of machine_call_bodies is 'api:<id>'.
--   agent_id     the receiver
--   sender_id    the caller
--   port         the name of the port
--   path, query  with no known secret. query is NULL when there was none.
--   status       the HTTP status of the answer; 0 while the call is open
--   code         the hagent code of a fault, or NULL
--   stored       the bytes of the query, for the total limit of an agent
--   duration_ms  the time to the end of the answer; NULL while the call is open
--
-- machine_call_bodies.stored: the bytes that the row keeps, for the total limit
-- of an agent. The index holds the value, so the sum reads no body.
--
-- Cost: two ADD COLUMN, one new table, one read of each stored body and two new
-- indexes on the bodies. An older release ignores them, so the change needs no revert.

ALTER TABLE machine_ports ADD COLUMN peers INTEGER NOT NULL DEFAULT 0
    CHECK (peers IN (0, 1));

CREATE TABLE machine_api_calls (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    sender_id TEXT NOT NULL,
    port TEXT NOT NULL,
    at TEXT NOT NULL,
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    query TEXT,
    status INTEGER NOT NULL DEFAULT 0,
    code TEXT,
    duration_ms INTEGER,
    stored INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE INDEX machine_api_calls_agent ON machine_api_calls (agent_id, at, sender_id);
CREATE INDEX machine_api_calls_stored ON machine_api_calls (agent_id, stored);
CREATE INDEX machine_api_calls_query ON machine_api_calls (agent_id, at, id)
    WHERE stored > 0;
CREATE INDEX machine_api_calls_pair ON machine_api_calls (sender_id, agent_id, at);
CREATE INDEX machine_api_calls_at ON machine_api_calls (at);
CREATE INDEX machine_api_calls_open ON machine_api_calls (id) WHERE status = 0;

ALTER TABLE machine_call_bodies ADD COLUMN stored INTEGER NOT NULL DEFAULT 0;

UPDATE machine_call_bodies SET stored =
    length(CAST(COALESCE(body, '') AS BLOB))
    + length(CAST(COALESCE(summary, '') AS BLOB));

CREATE INDEX machine_call_bodies_stored ON machine_call_bodies (agent_id, stored);
CREATE INDEX machine_call_bodies_api ON machine_call_bodies (agent_id, id)
    WHERE ref GLOB 'api:*';
