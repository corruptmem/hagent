-- The links that a machine agent declares for the header of its page
-- (TASK-297.5, design-machine section 5.7.9). A link has a port of the agent
-- (with a path, or NULL for the path of the port) or an https address. The rows
-- of a deleted agent go with its other machine rows (agents/retention.py).
CREATE TABLE machine_header_links (
    agent_id TEXT NOT NULL,
    key TEXT NOT NULL,
    label TEXT NOT NULL,
    icon TEXT NOT NULL,
    port TEXT,
    path TEXT,
    url TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, key),
    CHECK ((port IS NULL) <> (url IS NULL)),
    CHECK (path IS NULL OR port IS NOT NULL)
) STRICT;
