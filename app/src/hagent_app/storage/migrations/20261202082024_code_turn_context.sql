-- TASK-121: the context gauge of the chat of a code agent.
--
-- Before each model request of a turn, ReportContextUsage (pydantic-ai-
-- harness) measures the context of the request. The app writes the newest
-- reading to the row of the turn:
--
-- - context_tokens: the tokens of the request (the history, the
--   instructions and the tool definitions).
-- - context_limit: the effective limit of the turn in tokens, where the
--   automatic compaction starts (code/context.py). The gauge shows
--   context_tokens as a share of it.
-- - context_resolved: 1 when the window of the chat model came from the
--   model or the price registry, 0 when it is the fallback window of the
--   app.
--
-- The columns are NULL for a turn with no reading.

ALTER TABLE code_turns ADD COLUMN context_tokens INTEGER;
ALTER TABLE code_turns ADD COLUMN context_limit INTEGER;
ALTER TABLE code_turns ADD COLUMN context_resolved INTEGER;
