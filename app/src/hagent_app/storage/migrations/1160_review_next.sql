-- The pending next review of an agent in review mode 'flexible' (task-43,
-- design section 14).
--
-- An agent has at most one row. The scheduler keeps the row and a date job
-- in the APScheduler job store that matches it. A restart keeps the row,
-- so the pending review, its reason and its brief survive.
--
-- due_at is the due time (UTC, ISO 8601). reason is:
--   'default'  the runtime set the time: the last review plus the default
--              interval of the definition;
--   'agent'    the agent set the time with self.set_next_review.
-- note and data are the review brief: the agent gives them with
-- self.set_next_review, and the next review receives them as caller data.
-- data is JSON or NULL. base_at is the time from which the runtime counted
-- the due time (the last review, or the call of the agent). The scheduler
-- deletes the row when the review mode is no longer 'flexible'.

CREATE TABLE review_next (
    agent_id TEXT PRIMARY KEY REFERENCES agents (id),
    due_at TEXT NOT NULL,
    reason TEXT NOT NULL CHECK (reason IN ('default', 'agent')),
    note TEXT,
    data TEXT,
    base_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;
