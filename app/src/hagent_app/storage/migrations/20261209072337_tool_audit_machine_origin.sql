-- TASK-210.4: the origin 'machine' in the audit log (design-machine 5.2).
--
-- The channel of a machine records each HA call with the origin
-- 'machine', also a read. Migration 1420 allows only 'code'. SQLite
-- cannot change the CHECK of a column, so this migration adds a new
-- column with the new CHECK, copies the origins, drops the old column and
-- gives the new column the old name. The migration reads the table three
-- times at the app start: ADD COLUMN with a CHECK scans each row, the
-- UPDATE writes the rows with an origin, and DROP COLUMN rewrites the
-- table. The start time grows with the size of tool_audit. The column
-- moves to the end of the table; each reader uses column names. An older
-- release reads the origin as text (str | None), so it needs no revert.

ALTER TABLE tool_audit ADD COLUMN origin_next TEXT
    CHECK (origin_next IS NULL OR origin_next IN ('code', 'machine'));

UPDATE tool_audit SET origin_next = origin WHERE origin IS NOT NULL;

ALTER TABLE tool_audit DROP COLUMN origin;

ALTER TABLE tool_audit RENAME COLUMN origin_next TO origin;
