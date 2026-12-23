-- One chat for each agent (range 0400-0499, task-33).
--
-- Each agent now has one chat with the fixed conversation ID "chat". The
-- app no longer makes chat conversation IDs, so it does not need the
-- table of known IDs. Chat invocations and history entries stay. Rows
-- from before this change keep their old conversation IDs.

DROP INDEX chat_conversations_agent;
DROP TABLE chat_conversations;
