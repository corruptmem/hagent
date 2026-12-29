-- TASK-282: the unit of each write of an output. The unit of an output can
-- change, so the unit of today is not the unit of an old value. The column unit
-- holds the unit that the output had at the write. The empty text is an output
-- with no unit. NULL is a unit that nobody recorded: each row from before this
-- migration, and each row that an older release writes after a downgrade.
--
-- The migration guesses no unit for the old rows, so it changes no row. SQLite
-- reads the table once, because it is STRICT: 0.7 s for 2 million rows.
--
-- The release before this migration names its columns in each read and
-- write, so it ignores the new column. It needs no revert file.

ALTER TABLE output_writes ADD COLUMN unit TEXT;
