-- TASK-292.44: the daily OpenRouter refresh also keeps the highest output limit
-- of each model (top_provider.max_completion_tokens), or null when the list does
-- not give one. The model relay sets an output limit in a request that has none,
-- and OpenRouter finds no provider for a limit above this value.
--
-- The release before this migration reads only the old columns, so it can still
-- read the table. No revert file is needed.
ALTER TABLE openrouter_prices ADD COLUMN max_output INTEGER
    CHECK (max_output IS NULL OR max_output > 0);
