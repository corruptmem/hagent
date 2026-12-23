-- TASK-119: the per-agent number of each conversation turn of a code agent.
--
-- The turn ID (code_turns.id) comes from one counter for all code agents.
-- So the turns of one agent have gaps in their IDs (285, 292, 294). The
-- chat shows the number of the turn within its agent instead: 1, 2, 3.
--
-- - number: the place of the turn among the turns of its agent, in the
--   order of the turn IDs. The wake service writes it with the turn row:
--   the highest number of the agent plus 1. A new conversation does not
--   start the count again.
-- - The links, the traces, the run IDs and the commit messages keep the
--   turn ID.
--
-- This migration gives each earlier turn its number. The column is NULL
-- for a row that an older release writes: the API then gives null, and
-- the chat shows the turn ID. The unique index permits more than one NULL.

ALTER TABLE code_turns ADD COLUMN number INTEGER;

UPDATE code_turns
SET number = (
    SELECT COUNT(*) FROM code_turns t
    WHERE t.agent_id = code_turns.agent_id AND t.id <= code_turns.id
);

CREATE UNIQUE INDEX code_turns_agent_number ON code_turns (agent_id, number);
