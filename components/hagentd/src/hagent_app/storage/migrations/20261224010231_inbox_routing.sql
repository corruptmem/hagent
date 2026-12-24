-- TASK-266.2: the causes of inbox items can name the inbox (design-machine
-- section 5.7.6).
--
-- machine_messages.inbox: the inbox that gets the answer or the expiry of a
--   question. A message that is no question keeps 'default'.
-- machine_requests.inbox: the inbox that gets the decision or the expiry of a
--   request.
-- scheduler_runs.inbox: the inbox of a submitted run. The minimum interval
--   between the runs of an agent counts only the runs into 'default'. A row
--   with another status keeps 'default'.
--
-- The inbox of a trigger is the field 'inbox' of scheduler_items.spec. An
-- absent field means 'default'.

ALTER TABLE machine_messages ADD COLUMN inbox TEXT NOT NULL DEFAULT 'default';
ALTER TABLE machine_requests ADD COLUMN inbox TEXT NOT NULL DEFAULT 'default';
ALTER TABLE scheduler_runs ADD COLUMN inbox TEXT NOT NULL DEFAULT 'default';
