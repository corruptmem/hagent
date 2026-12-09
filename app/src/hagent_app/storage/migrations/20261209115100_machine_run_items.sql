-- TASK-210.5 (review S4): the chat items of each ended machine run.
--
-- The chat read folded every event of each run on each read. A run
-- publishes a change event while it streams, so each open chat read
-- again and folded up to 200 runs. machine_runs.items now holds the
-- folded items (JSON) of a run that ended. The read folds the events only
-- for a run that runs, or for a run that ended before this migration.
--
-- Cost: ADD COLUMN with no default writes no row. An older release
-- ignores the column.

ALTER TABLE machine_runs ADD COLUMN items TEXT;
