-- The reply of a conversation turn to its chat messages (TASK-68, review
-- S1). reply is the final text of a turn that ended ok. When the app sends
-- a chat message again after a stop or a crash, the wake service finds the
-- ended ok turn that holds the message and ends its ticket with this reply.
-- The message then does not run a second time.
ALTER TABLE code_turns ADD COLUMN reply TEXT;
