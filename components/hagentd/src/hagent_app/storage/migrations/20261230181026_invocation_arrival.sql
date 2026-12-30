-- TASK-292.24. The number of an invocation in the order of arrival. The router
-- gives it (``router/component.py``), and a start of the app keeps the order.
-- Only the rows that did not end need one.
ALTER TABLE invocations ADD COLUMN arrival INTEGER NOT NULL DEFAULT 0;
UPDATE invocations SET arrival = rowid WHERE status IN ('queued', 'running');
