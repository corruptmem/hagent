-- TASK-91: the provider request ID of a failed provider request. OpenAI
-- and OpenRouter send it in the response header x-request-id. The support
-- of the provider finds a request by it. The column is NULL when the
-- request did not fail, or when the response had no such header.
--
-- - provider_calls.request_id: the ID of the failed call.
-- - code_turns.request_id and invocations.request_id: the ID of the
--   provider error that ended the turn or the invocation.

ALTER TABLE provider_calls ADD COLUMN request_id TEXT;
ALTER TABLE code_turns ADD COLUMN request_id TEXT;
ALTER TABLE invocations ADD COLUMN request_id TEXT;
