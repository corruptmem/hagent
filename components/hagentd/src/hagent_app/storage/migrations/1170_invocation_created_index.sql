-- An index on the creation time of the invocations (task-46).
--
-- The invocation summary and the invocation list of all agents select a
-- time range of invocations. Without this index, SQLite reads the whole
-- table for each request.

CREATE INDEX invocations_created ON invocations (created_at);
