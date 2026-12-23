-- TASK-156: the model catalogue. The daily OpenRouter refresh already
-- stores the price of each model from GET /api/v1/models. It now also
-- keeps the other facts of the list that genai-prices does not give for
-- a new model:
--
-- context_length: the context window in tokens, or null.
-- reasoning: 1 when the model takes the reasoning parameter, 0 when it
--   does not, null when the list does not say.
-- first_seen: the time of the first refresh that listed the model. A
--   refresh keeps it. The rows of an older release get the time of their
--   last fetch.
--
-- The release before this migration reads only the old columns, so it can
-- still read the table. No revert file is needed.
ALTER TABLE openrouter_prices ADD COLUMN context_length INTEGER
    CHECK (context_length IS NULL OR context_length > 0);
ALTER TABLE openrouter_prices ADD COLUMN reasoning INTEGER
    CHECK (reasoning IS NULL OR reasoning IN (0, 1));
ALTER TABLE openrouter_prices ADD COLUMN first_seen TEXT;
UPDATE openrouter_prices SET first_seen = fetched_at;
