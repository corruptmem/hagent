-- TASK-266.3: the problems of each inbox, and a bound on the stored events
-- (design-machine sections 5.7.6 and 18.8).
--
-- Both indexes hold all that their query reads. The columns after ``data`` in a
-- row are slow to read: an event can have 64 KiB of data in front of them.
--
-- machine_inbox_waiting       the waiting items of each inbox, with their times.
-- machine_inbox_ended_events  the ended events of each agent, the oldest first,
--                             with the size of their data.
--                             ``kind`` is a column of the index, although its
--                             condition fixes it: else SQLite reads the rows.

CREATE INDEX machine_inbox_waiting ON machine_inbox
    (agent_id, inbox, state, created_at, deadline, lease_until)
    WHERE state IN ('queued', 'leased');
CREATE INDEX machine_inbox_ended_events ON machine_inbox
    (agent_id, kind, ended_at, length(CAST(data AS BLOB)))
    WHERE kind = 'event' AND ended_at IS NOT NULL;
