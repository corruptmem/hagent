-- TASK-208.4: settings for each harness.
--
-- The operator decided (2026-12-09) that only the provider settings and the
-- UX settings apply to the whole installation. Each other setting is a
-- harness setting: the app stores it once for each harness, under the
-- scoped name <kind>.<name> (settings/model.py, LEGACY_SETTINGS).
--
-- This file copies each stored setting into each harness that read it, so
-- that the effective values of code and pipeline agents do not change:
--
-- - installation_daily_budget_usd becomes the daily budget of each harness
--   and the daily budget of the calls of no agent.
-- - a setting that both harnesses read goes to both.
-- - a setting that one harness read goes to that harness only.
-- - job_models goes to the code harness only: no pipeline agent reads it.
-- - decision_models and summary_instructions go to both harnesses: code
--   agents make decision calls (llm.decide) and compact their chat.
-- - code_agents and max_workers go (TASK-82.1): code agents are always on,
--   and workers stop when they are idle.
--
-- A scoped row that exists already stays. The file first copies each old
-- row to harness_settings_backup, then deletes it. The file
-- storage/revert/20261209032602_harness_settings.sql puts the old rows back
-- (app/README.md, "How to revert a migration").
--
-- agents.kind holds the kind of each agent, also of a deleted one, so that
-- the meter sums the spend of each harness. The kind of an agent is fixed
-- when the agent is made. A definition with no kind is a pipeline agent.
-- The trigger agents_kind_on_create sets it from version 1 of the
-- definition, so the code that makes an agent does not name the column.

CREATE TABLE IF NOT EXISTS harness_settings_backup (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
) STRICT;

CREATE TEMP TABLE harness_settings_map (old TEXT NOT NULL, new TEXT NOT NULL);

INSERT INTO harness_settings_map (old, new) VALUES
    ('installation_daily_budget_usd', 'pipeline.daily_budget_usd'),
    ('installation_daily_budget_usd', 'code.daily_budget_usd'),
    ('installation_daily_budget_usd', 'no_agent_daily_budget_usd'),
    ('agent_daily_budget_usd', 'pipeline.agent_daily_budget_usd'),
    ('agent_daily_budget_usd', 'code.agent_daily_budget_usd'),
    ('decision_models', 'pipeline.decision_models'),
    ('decision_models', 'code.decision_models'),
    ('default_cache_lifetime', 'pipeline.default_cache_lifetime'),
    ('default_cache_lifetime', 'code.default_cache_lifetime'),
    ('review_prompt', 'pipeline.review_prompt'),
    ('summary_instructions', 'pipeline.summary_instructions'),
    ('summary_instructions', 'code.summary_instructions'),
    ('workspace_quota_mb', 'pipeline.workspace_quota_mb'),
    ('workspace_quota_mb', 'code.workspace_quota_mb'),
    ('workspace_max_entries', 'pipeline.workspace_max_entries'),
    ('workspace_max_entries', 'code.workspace_max_entries'),
    ('tool_result_threshold_chars', 'pipeline.tool_result_threshold_chars'),
    ('tool_result_retention_days', 'pipeline.tool_result_retention_days'),
    ('sandbox_limits', 'pipeline.sandbox_limits'),
    ('sandbox_limits', 'code.sandbox_limits'),
    ('sandbox_min_free_disk_mb', 'pipeline.sandbox_min_free_disk_mb'),
    ('sandbox_min_free_disk_mb', 'code.sandbox_min_free_disk_mb'),
    ('rule_backtest_cases', 'pipeline.rule_backtest_cases'),
    ('rule_backtest_seconds', 'pipeline.rule_backtest_seconds'),
    ('repo_git_warning_mb', 'code.repo_git_warning_mb'),
    ('refusal_fallback_model', 'code.refusal_fallback_model'),
    ('job_models', 'code.job_models'),
    ('allowed_models', 'pipeline.allowed_models'),
    ('allowed_models', 'code.allowed_models'),
    ('library_skills_default', 'code.library_skills_default'),
    ('code_retention', 'code.code_retention');

CREATE TEMP TABLE harness_settings_old (old TEXT PRIMARY KEY);

INSERT INTO harness_settings_old (old) VALUES
    ('installation_daily_budget_usd'),
    ('agent_daily_budget_usd'),
    ('decision_models'),
    ('default_cache_lifetime'),
    ('review_prompt'),
    ('summary_instructions'),
    ('workspace_quota_mb'),
    ('workspace_max_entries'),
    ('tool_result_threshold_chars'),
    ('tool_result_retention_days'),
    ('sandbox_limits'),
    ('sandbox_min_free_disk_mb'),
    ('rule_backtest_cases'),
    ('rule_backtest_seconds'),
    ('code_agents'),
    ('max_workers'),
    ('repo_git_warning_mb'),
    ('refusal_fallback_model'),
    ('job_models'),
    ('allowed_models'),
    ('library_skills_default'),
    ('code_retention');

INSERT OR REPLACE INTO harness_settings_backup (key, value, updated_at)
SELECT key, value, updated_at FROM app_settings
WHERE key IN (SELECT old FROM harness_settings_old);

INSERT OR IGNORE INTO app_settings (key, value, updated_at)
SELECT m.new, s.value, s.updated_at
FROM app_settings AS s JOIN harness_settings_map AS m ON m.old = s.key;

DELETE FROM app_settings WHERE key IN (SELECT old FROM harness_settings_old);

DROP TABLE harness_settings_map;
DROP TABLE harness_settings_old;

ALTER TABLE agents ADD COLUMN kind TEXT NOT NULL DEFAULT 'pipeline';

UPDATE agents
SET kind = COALESCE(
    (
        SELECT json_extract(v.definition, '$.kind') FROM agent_versions AS v
        WHERE v.agent_id = agents.id AND v.version = agents.current_version
    ),
    'pipeline'
);

CREATE INDEX agents_kind ON agents (kind);

CREATE TRIGGER agents_kind_on_create
AFTER INSERT ON agent_versions
WHEN NEW.version = 1
BEGIN
    UPDATE agents
    SET kind = COALESCE(json_extract(NEW.definition, '$.kind'), 'pipeline')
    WHERE id = NEW.agent_id;
END;
