-- TASK-295: the key that an agent gives a message. A second post with the same key
-- gives the first message, so an agent can repeat a post whose response got lost.
--
-- The release before this migration can still read and write the table.
ALTER TABLE machine_messages ADD COLUMN message_key TEXT;
CREATE UNIQUE INDEX machine_messages_key ON machine_messages (agent_id, message_key)
    WHERE message_key IS NOT NULL;
