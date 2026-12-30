-- TASK-291: the list of the changes of notes (machine/note_api.py, design-machine
-- section 5.19) reads few rows of a large table. A query must name the tools literally
-- so that SQLite can use the index.
--
-- The migration of TASK-290 (20261230024137) already permits the request kind 'notes'.
-- This one does not build machine_requests again: a database can have the index
-- machine_requests_operation already, and a new table would lose it.
CREATE INDEX tool_audit_notes ON tool_audit (agent_id, id)
    WHERE tool IN ('notes.set', 'notes.restore');
