-- No default limit of model calls per invocation (task-52).
--
-- guardrails.max_model_calls of the core had the default 10. A migrated
-- review handler needs 60 to 90 model calls, so the limit stopped each
-- review. The default is now null: no limit for one invocation. The daily
-- budget and the price limits still apply.
--
-- The stored JSON cannot show if a person set 10 or if 10 is the old
-- default, because to_json writes every field. This migration sets null in
-- every stored definition (each version and the built-in copy) that has
-- exactly 10. A value other than 10 (for example 100) stays. A definition
-- with no max_model_calls key (a copy of migration 1300) gets null from
-- the new default and does not change here.

UPDATE agent_versions
SET definition = json_set(definition, '$.guardrails.max_model_calls', json('null'))
WHERE json_type(definition, '$.guardrails.max_model_calls') = 'integer'
    AND json_extract(definition, '$.guardrails.max_model_calls') = 10;

UPDATE agents
SET builtin_definition = json_set(
    builtin_definition, '$.guardrails.max_model_calls', json('null')
)
WHERE builtin_definition IS NOT NULL
    AND json_type(builtin_definition, '$.guardrails.max_model_calls') = 'integer'
    AND json_extract(builtin_definition, '$.guardrails.max_model_calls') = 10;
