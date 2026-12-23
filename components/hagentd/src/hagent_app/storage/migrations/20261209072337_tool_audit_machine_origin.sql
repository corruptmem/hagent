-- TASK-210.4: the origin 'machine' in the audit log (design-machine 5.2).
--
-- The channel of a machine records each HA call, also a read. The CHECK of
-- tool_audit.origin (migration 1420) allows only 'code', and SQLite cannot
-- change a CHECK in place. A rebuild of the column rewrites the whole
-- table and grows the WAL by about the table size. The live table is
-- large, so this migration adds a flag column instead.
--
-- machine is 1 for a row of the channel of a machine. Such a row has the
-- origin NULL. tools/audit.py writes the flag and reads the origin as
-- 'machine' when the flag is 1. A reader of origin = 'code' thus never
-- sees a machine row. The retention rule uses code_read and needs no
-- change.
--
-- Cost: tool_audit is STRICT. SQLite runs a quick check of a STRICT table
-- after each ADD COLUMN, so this statement reads each row once. It writes
-- no row, so the WAL does not grow. An older release ignores the column,
-- so the change needs no revert.

ALTER TABLE tool_audit ADD COLUMN machine INTEGER NOT NULL DEFAULT 0;
