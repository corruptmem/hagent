-- TASK-267.5: the people for whom a machine message is.
--
-- JSON: a list of {"id", "name"}, the HA user ID and the name at the time of
-- the post. Only these people get the notice of the message. NULL: the message
-- is for everyone. All people can read each message.

ALTER TABLE machine_messages ADD COLUMN addressed_to TEXT;
