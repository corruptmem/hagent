-- TASK-297.5: the daily OpenRouter refresh also keeps two dates of each model:
-- released (``created`` of the list) and expires (``expiration_date``), or null when
-- the list does not give one. The lists of models put the newest release first.
--
-- The release before this migration reads only the old columns, so it can still
-- read the table. No revert file is needed.
ALTER TABLE openrouter_prices ADD COLUMN released TEXT;
ALTER TABLE openrouter_prices ADD COLUMN expires TEXT;
