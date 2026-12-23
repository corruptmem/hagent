-- TASK-210.17: harness requests of machine agents (design-machine section
-- 5.10).
--
-- machine_requests holds one row for each request. The agent asks for more
-- HA scope, and the operator approves or denies it. Only the management API
-- decides a request.
--   id          32 hex characters, the request ID without the prefix 'req-'.
--   message_id  the post ID of the chat card, without the prefix 'post-'.
--   ha          JSON: the level, read, control and services, without the
--               parts that the scope held at the request.
--   decision    JSON of the decision, or NULL for 'open' and 'withdrawn'.
--
-- machine_messages.request_id marks the app card of a request: the message
-- has the role 'app', and its pin does not count against the pins of the
-- agent.
--
-- agent_versions.note and agent_versions.request_id say why a version
-- exists. Only an approved request sets them. Older versions have NULL.

CREATE TABLE machine_requests (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('ha_scope')),
    state TEXT NOT NULL CHECK (state IN (
        'open', 'approved', 'partially_approved', 'denied', 'expired',
        'withdrawn'
    )),
    reason TEXT NOT NULL,
    ha TEXT NOT NULL,
    message_id TEXT NOT NULL,
    decision TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE INDEX machine_requests_agent ON machine_requests (agent_id, created_at);
CREATE INDEX machine_requests_open ON machine_requests (expires_at)
    WHERE state = 'open';

ALTER TABLE machine_messages ADD COLUMN request_id TEXT;

ALTER TABLE agent_versions ADD COLUMN note TEXT;
ALTER TABLE agent_versions ADD COLUMN request_id TEXT;
