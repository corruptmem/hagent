-- TASK-268.1: the content of the calls between two agents (design-machine
-- section 18.16, ADR "Let agents talk in rooms").
--
-- machine_call_bodies holds one side of one exchange. It is apart from
-- machine_port_calls, because the hourly limit reads that table often.
--   ref           the exchange: 'call:<machine_port_calls.id>' for a call that
--                 the channel forwarded, 'inv:<invocations.id>' for a peer
--                 message of the router, 'read:<machine_call_reads.id>'
--   side          'request' or 'answer'
--   agent_id      the receiver of the call
--   sender_id     the sender of the call
--   content_type  the media type, or NULL
--   size          the bytes of the whole body, also when the record is cut
--   cut           1: the body is above the limit, so a part of it is missing
--   ended         'whole', or 'early' for an answer that broke off
--   summary       the text parts and the names of the other parts, as JSON.
--                 NULL when the body is no A2A message
--   body          the raw text with no known secret, or NULL: it is not text,
--                 or the app could not read it. Last, so that a query that does
--                 not read it stays fast.
--
-- machine_call_reads holds one row for each read path of a pair (the card, a
-- task and a cancel). These calls have no hourly limit, so one row counts them.
--
-- The indexes on invocations and machine_port_calls find the messages of an
-- agent. Without them, a query reads each trigger run and each webhook call.
--
-- Cost: two new tables, and one scan of a table for each of the three indexes. An older
-- release ignores them, so the change needs no revert.

CREATE TABLE machine_call_bodies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref TEXT NOT NULL,
    side TEXT NOT NULL CHECK (side IN ('request', 'answer')),
    agent_id TEXT NOT NULL,
    sender_id TEXT NOT NULL,
    at TEXT NOT NULL,
    content_type TEXT,
    size INTEGER NOT NULL,
    cut INTEGER NOT NULL DEFAULT 0 CHECK (cut IN (0, 1)),
    ended TEXT NOT NULL DEFAULT 'whole' CHECK (ended IN ('whole', 'early')),
    summary TEXT,
    body TEXT
) STRICT;

CREATE UNIQUE INDEX machine_call_bodies_ref ON machine_call_bodies (ref, side);
CREATE INDEX machine_call_bodies_agent ON machine_call_bodies (agent_id);
CREATE INDEX machine_call_bodies_at ON machine_call_bodies (at);

CREATE TABLE machine_call_reads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL,
    sender_id TEXT NOT NULL,
    method TEXT NOT NULL,
    path TEXT NOT NULL,
    at TEXT NOT NULL,
    count INTEGER NOT NULL,
    status INTEGER NOT NULL,
    code TEXT
) STRICT;

CREATE UNIQUE INDEX machine_call_reads_path
    ON machine_call_reads (agent_id, sender_id, method, path);
CREATE INDEX machine_call_reads_at ON machine_call_reads (at);

CREATE INDEX invocations_peer_in ON invocations (agent_id, created_at)
    WHERE source = 'peer';
CREATE INDEX machine_port_calls_counted ON machine_port_calls (agent_id, at)
    WHERE counted = 1;
CREATE INDEX invocations_peer_out
    ON invocations (json_extract(request, '$.caller.peer.agent_id'), created_at)
    WHERE source = 'peer';
