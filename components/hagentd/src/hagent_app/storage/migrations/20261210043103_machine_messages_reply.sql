-- TASK-210.16: an index for the reply of a machine agent to an inbox item.
-- The end of each chat invocation reads the first final message of the
-- agent with in_reply_to set to the item (machine/messages.py,
-- reply_text). Without the index, the query reads each message of the
-- agent.
CREATE INDEX machine_messages_reply ON machine_messages (agent_id, in_reply_to)
    WHERE in_reply_to IS NOT NULL;
