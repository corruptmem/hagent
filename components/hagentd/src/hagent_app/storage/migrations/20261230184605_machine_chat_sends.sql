-- The chat messages that their sender gave an ID (TASK-292.41). The key makes
-- one message of one ID. ``item_id`` is the inbox item, set in the transaction
-- that writes the item.
CREATE TABLE machine_chat_sends (
    agent_id TEXT NOT NULL,
    client_id TEXT NOT NULL,
    invocation_id TEXT NOT NULL,
    options TEXT NOT NULL,
    item_id INTEGER,
    created_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, client_id)
);
