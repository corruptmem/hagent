-- TASK-222: an index for the model usage figures.
--
-- The model catalogue, self.list_models and llm.list_models give the
-- measured use of each model for each purpose over 7 or 30 days
-- (providers/usage.py). The query reads the meter rows of one model and
-- one purpose since a start time. This index serves that read. It also
-- serves the list of the model and purpose pairs.
--
-- The live table holds about 160,000 rows, so the index builds in about
-- one second at start.

CREATE INDEX provider_calls_model_usage
    ON provider_calls (model, purpose, started_at);
