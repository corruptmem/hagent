-- TASK-210.6 (review B1): a freed sandbox origin port goes to a new agent as
-- late as possible. A browser keeps the data of an origin (the HTTP cache,
-- localStorage, service workers) after the delete of its agent. So the next
-- agent on that origin could get it.
--
-- machine_origin_freed holds each port of the range that an agent had, and
-- the time when the app freed it. The allocation gives a port that was never
-- used first. Then it gives the port that was freed longest ago.
--
-- The trigger writes the row at each delete of a machine_origins row, from
-- each place that deletes one.

CREATE TABLE machine_origin_freed (
    port INTEGER PRIMARY KEY,
    freed_at TEXT NOT NULL
) STRICT;

CREATE TRIGGER machine_origins_freed AFTER DELETE ON machine_origins BEGIN
    INSERT INTO machine_origin_freed (port, freed_at)
    VALUES (old.port, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
    ON CONFLICT (port) DO UPDATE SET freed_at = excluded.freed_at;
END;
