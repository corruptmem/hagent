-- TASK-293.7: the operator sends a failed inbox item again. The new item is a row of
-- its own. ``resent_from`` is the ID of the failed item, and ``resent_as`` of the
-- failed item is the ID of the new one, so the app sends each item again one time.
ALTER TABLE machine_inbox ADD COLUMN resent_from INTEGER;
ALTER TABLE machine_inbox ADD COLUMN resent_as INTEGER;
