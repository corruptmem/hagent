-- The reasoning effort of each provider call (task-40).
--
-- reasoning_effort is the effort of the model reference: minimal, low,
-- medium or high. It is NULL when the definition sets none, for calls
-- that take no effort (embeddings, decisions), and for older rows.
-- reasoning_effort_sent is 1 when the request carried the effort. It is 0
-- when the model has no reasoning, so that the request left it out.

ALTER TABLE provider_calls ADD COLUMN reasoning_effort TEXT;
ALTER TABLE provider_calls ADD COLUMN reasoning_effort_sent INTEGER NOT NULL DEFAULT 0;
