-- Chat conversations and the trace of a manual epoch (range 0400-0499,
-- task-23).
--
-- chat_conversations holds each chat conversation ID that the app made
-- for an agent (POST .../chat/conversations). A chat message is accepted
-- only for an ID in this table, so a client cannot open a new
-- conversation queue with an ID of its own.
--
-- history_epochs.trace_turn_id is the turn whose trace shows the start of
-- the epoch. A manual epoch (the "Compact now" action of the chat screen)
-- starts outside a turn. The first turn of that epoch then records the
-- epoch change and its summary in its trace, and sets this column. One
-- conditional UPDATE makes sure that only one turn records it.

ALTER TABLE history_epochs ADD COLUMN trace_turn_id TEXT;

CREATE TABLE chat_conversations (
    id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL REFERENCES agents (id),
    created_at TEXT NOT NULL
) STRICT;

CREATE INDEX chat_conversations_agent ON chat_conversations (agent_id);
