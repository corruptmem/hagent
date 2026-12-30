-- TASK-293.5: the count of the web searches that the model provider made in a call.
-- Each one has a fee, and the cost of the call has it.
--
-- The release before this migration can still read and write the table. The revert file
-- of the same name is for the definition field machine.provider_tools.
ALTER TABLE provider_calls ADD COLUMN web_searches INTEGER NOT NULL DEFAULT 0
    CHECK (web_searches >= 0);
