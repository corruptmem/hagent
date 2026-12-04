-- TASK-152: output attributes. A value write of a managed output can carry
-- a flat JSON object of attributes. HA shows them as the state attributes
-- of the output entity. The column attributes holds this object as JSON
-- text, or NULL for no attributes: in managed_outputs for the current
-- value, and in output_writes for each write of the history.
--
-- The release before this migration names its columns in each read and
-- write, so it ignores the new columns. It needs no revert file. A write
-- of that release leaves the old attributes in managed_outputs; the next
-- write of this release replaces them.

ALTER TABLE managed_outputs ADD COLUMN attributes TEXT;

ALTER TABLE output_writes ADD COLUMN attributes TEXT;
