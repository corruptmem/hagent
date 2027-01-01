-- TASK-306: 1 for a text that the agent wrote before more work of the same turn.
-- It is no answer and never counts as unread.
ALTER TABLE machine_messages ADD COLUMN interim INTEGER NOT NULL DEFAULT 0;
