-- TASK-295: the numbers of the inbox items and of the room messages start at the time
-- of the run, so they have gaps (storage/numbers.py). No table changes. This file is a
-- guard: an older app counts the messages of a room by their numbers and would delete
-- the messages before a gap. It refuses a database with a migration that it does not
-- know. So no revert file may exist for this migration.
SELECT 1;
