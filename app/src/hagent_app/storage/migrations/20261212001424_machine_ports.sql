-- TASK-210.6: the port modes ui, api, a2a and webhook, and agent calls over
-- A2A (design-machine sections 5.5, 5.6, 7.3 and 8).
--
-- machine_ports.methods holds the HTTP methods of a webhook port, as a JSON
-- list. It is NULL for the other modes.
--
-- machine_port_optins holds the decision of the operator on each webhook
-- port. The row keeps the declaration that the operator saw: the port, the
-- methods and the path prefix. When the declaration changes, the row no
-- longer matches it, and the port waits for a new decision.
--   open  1: the operator turned the port on. 0: the operator refused it.
--
-- machine_port_calls holds a record of each webhook call and each A2A call.
--   agent_id   the receiver
--   kind       'webhook' or 'a2a'
--   port       the port name of a webhook call; NULL for A2A
--   sender_id  the sender of an A2A call; NULL for a webhook call
--   method     the HTTP method
--   path       the path, without the query
--   status     the HTTP status of the answer
--   code       the hagent code of a refusal or a fault, else NULL
--   counted    1 for an A2A send that counts for the hourly limit of the
--              pair (peers.max_per_hour)
--
-- Cost: one ADD COLUMN on a small table, and two new tables. An older
-- release ignores them, so the change needs no revert.

ALTER TABLE machine_ports ADD COLUMN methods TEXT;

CREATE TABLE machine_port_optins (
    agent_id TEXT NOT NULL,
    name TEXT NOT NULL,
    port INTEGER NOT NULL,
    methods TEXT NOT NULL,
    path TEXT NOT NULL,
    open INTEGER NOT NULL,
    decided_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, name)
) STRICT;

CREATE TABLE machine_port_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('webhook', 'a2a')),
    port TEXT,
    sender_id TEXT,
    at TEXT NOT NULL,
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    status INTEGER NOT NULL,
    code TEXT,
    counted INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE INDEX machine_port_calls_agent ON machine_port_calls (agent_id, id);
CREATE INDEX machine_port_calls_pair ON machine_port_calls (sender_id, agent_id, at);
CREATE INDEX machine_port_calls_at ON machine_port_calls (at);
