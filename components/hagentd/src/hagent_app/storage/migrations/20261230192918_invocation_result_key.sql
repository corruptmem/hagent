-- TASK-293.4. What the last result of an agent answers (``on_failure.mode``
-- ``last_result``): ``result_key`` is the name that the caller gave, and
-- ``result_schema`` is the JSON text of the schema of the request. The app sorts the
-- keys of a new one. A stored one keeps its order: SQLite cannot sort them.
-- Both are columns, and the index has all values of the search: the request itself
-- can hold attachments of some MiB. A stored invocation has no key.
ALTER TABLE invocations ADD COLUMN result_key TEXT;
ALTER TABLE invocations ADD COLUMN result_schema TEXT;
UPDATE invocations SET result_schema = json_extract(request, '$.result_schema')
WHERE status IN ('ok', 'queued', 'running') AND dry_run = 0
  AND source IN ('invoke', 'ai_task', 'ai_task_evaluate') AND json_valid(request);
CREATE INDEX invocations_last_answer ON invocations (
    agent_id, source, source_key, result_key, result_schema, finished_at
) WHERE status = 'ok' AND dry_run = 0;
