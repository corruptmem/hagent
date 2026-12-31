-- TASK-299.2: a program pushes a plain branch in place of a proposal.
--
-- The commits of the open proposals are in the folder ``machine-proposals``, with one
-- git ref for each. The app makes a branch of each ref after its start
-- (``outside/branches.py``), so it needs no row. The records of the ended proposals go.
-- The way back is the backup of the database.

DROP TABLE outside_proposals;
DELETE FROM retention_runs WHERE job = 'proposals';
