---
id: TASK-174
title: Remove the unused compaction job model
status: In Progress
assignee: []
created_date: '2026-12-06 03:27'
updated_date: '2026-12-09 03:22'
labels:
  - code-agents
  - cleanup
dependencies: []
priority: low
ordinal: 217000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Since TASK-167 the turn compaction is a reset (no model call) or the provider compaction with the chat model. models.jobs.compaction and the job_models setting row 'compaction' (TASK-168) no longer do anything, but the editor and Settings still offer them, a save still checks them, and the guard still lists them.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The definition editor and the Settings job models table no longer offer the compaction job.
- [x] #2 A migration removes compaction from stored definitions and agent.toml handling; old files still load.
- [x] #3 JOB_NAMES, DEFAULT_JOB_MODELS, the guard list, docs and help match; tests cover loading an old definition.
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Remove compaction from JOB_NAMES, ModelJob and ModelJobs; a before validator drops the key from old data (definitions, agent.toml, old clients). 2. Remove compaction from DEFAULT_JOB_MODELS; the job_models setting drops the key from old data. 3. Migration: json_remove of models.jobs.compaction from agent_versions and agents.builtin_definition, and of compaction from the app_settings row job_models. No revert: the release before reads data with no compaction key. 4. Frontend: types, Settings job list, help entry, tests. 5. Docs api.md and design 19.2. 6. Tests: load of an old definition and an old setting, the migration.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Removed compaction from JOB_NAMES, ModelJob, ModelJobs and DEFAULT_JOB_MODELS. ModelJobs drops the key in a before validator, SettingsPatch.job_models drops it in a field validator, so old clients, old versions and old agent.toml files load. Migration 20261209031621_remove_compaction_job removes the key from agent_versions, agents.builtin_definition and the app_settings row job_models; no revert file, because the release before treats the key as optional. Frontend: ModelJob type, Settings JOBS list, help entry and the defaults fixture. Docs: api.md (models.jobs, job_models and the example), design.md, design-code-first 19.2 and the stale cold-cache sentence in 11.3. Tests: new test_migration_remove_compaction_job.py, an old-definition and old-agent.toml load test, a settings drop test; existing tests moved to chat_compaction. Python: 133 passed in the touched files (job models, defaults, sub-agent models, context, migrations, settings, fixture). Frontend: tsc, prettier, eslint clean; help, Settings and DefinitionView tests 33 passed. Note: definition.py changed only in JOB_NAMES, ModelJob and ModelJobs (not in error texts).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Removed the unused compaction job from the definition, the job_models setting, the editor, the Settings table, docs and help. A migration cleans stored rows, and the models drop the key on load. Verified by new migration and load tests and by the touched Python and frontend tests.
<!-- SECTION:FINAL_SUMMARY:END -->
