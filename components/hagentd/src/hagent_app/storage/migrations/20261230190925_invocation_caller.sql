-- TASK-292.24. What a start of the app needs to know about a call that did not end:
-- ``caller_waits`` is 1 while a caller waits for the result, and ``deadline`` is the
-- end of the time for the agent. The router sets both when it takes the call.
-- For a call from before, the app does not know if a caller waited. Its caller got
-- an error or a fallback result, so the start ends it.
ALTER TABLE invocations ADD COLUMN caller_waits INTEGER NOT NULL DEFAULT 0;
ALTER TABLE invocations ADD COLUMN deadline TEXT;
UPDATE invocations SET caller_waits = 1 WHERE status IN ('queued', 'running')
  AND source IN ('invoke', 'ai_task', 'ai_task_evaluate', 'parent');
