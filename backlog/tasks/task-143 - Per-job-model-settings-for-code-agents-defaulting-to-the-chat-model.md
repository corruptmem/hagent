---
id: TASK-143
title: 'Per-job model settings for code agents, defaulting to the chat model'
status: Done
assignee:
  - '@builder'
created_date: '2026-12-04 12:38'
updated_date: '2026-12-04 13:29'
labels:
  - app
  - models
dependencies: []
priority: medium
ordinal: 186000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Code agents send several jobs to one shared summary model (models.summary): turn history compaction (TieredCompaction summary), chat epoch compaction, the capability model calls (advisor, judge, smart search, file understanding) and the goal verifier. The operator wants to choose a model for each job separately. Each job gets its own optional model setting. An unset job uses the chat model of the agent, not the summary model.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A code agent definition has one optional model setting for each job: turn compaction, chat compaction, advisor, judge, smart search, file understanding, goal verifier (names to fit the existing models table)
- [x] #2 An unset job runs on the chat model; models.summary no longer applies to code agents, and existing code agents move to the chat model for every job unless a job is set (migration or documented load rule)
- [x] #3 Each job model passes the same allowlist, price-limit, provider and reasoning checks as the summary model did, and its calls keep their own meter purpose
- [x] #4 Pipeline agents keep models.summary unchanged
- [x] #5 Ownership and validation of the new settings match models.summary today (who can edit them, the judge check of agent.toml core changes, bounds for sub-agents)
- [x] #6 The management UI and API show and edit the per-job models in the existing agent model settings; docs/api.md, docs/design.md and docs/design-code-first.md describe them
- [x] #7 Tests cover the default to the chat model, an explicit job model, the checks, and the migration of an agent with a summary model
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. definition.py: ModelJobs table (models.jobs) with seven optional ModelRef fields: compaction, chat_compaction, advisor, trajectory_judge, smart_search, file_understanding, goal_verify. Models.job(name) falls back to chat. Validators: jobs only for code agents, summary only for pipeline agents. allows_model includes job models.
2. Lists of models: allowed_models.definition_errors, bounds._check_models, any save-time checks; grep for each list of chat/summary/refusal_fallback.
3. conversation.py: compaction job for TieredCompaction and the context limit (chat + compaction job + refusal fallback); side_model resolves the job of each purpose lazily; sub-agent purpose maps to chat. capabilities.py: model_menu drops the summary entry.
4. turns/summaries.py summary_model_ref: chat_compaction job for code agents.
5. Migration (timestamp name) clears models.summary of code agent definitions, with backup and revert file.
6. Guard judge model stays the installation setting (out of scope).
7. Frontend: models.summary retired for code, models.jobs hidden for pipeline, help entries.
8. Docs: api.md, design.md, design-code-first.md; changes/TASK-143.md with the cost effect.
9. Tests: default to chat, explicit job model and purpose, checks, migration.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Built models.jobs (ModelJobs) with seven optional job models: compaction, chat_compaction, advisor, trajectory_judge, smart_search, file_understanding, goal_verify. Models.job(name) falls back to the chat model. The definition check refuses models.summary for code agents and job models for pipeline agents.
The code turn builds each side model from the job of its meter purpose (PURPOSE_JOBS in code/conversation.py), lazily. The context limit counts chat, the compaction job model and the refusal fallback only: the advisor gets no history (no forward_history), the trajectory judge a 20k-token window, the verifier at most 80 KB of evidence.
The model menu of delegate_task drops the summary entry. A job model is on it only when guardrails.models names it.
summary_model_ref uses chat_compaction for code agents (POST chat/compact). chat/component.py is unchanged.
The guard judge is not a job: its model stays the installation setting guard_judge_model (an agent must not choose its own judge).
Job models are in allows_model, allowed_models.definition_errors and bounds._check_models, like the summary model.
Migration 20261204124430_code_job_models sets models.summary to null in every version and built-in copy of each code agent, with backup table code_summary_backup and a revert file.
Frontend: Definition tab shows models.jobs.* for code agents (Chat model when unset), hides models.summary for code and models.jobs for pipeline; help texts added.
Docs: api.md, design.md 7.1/16, design-code-first.md 7.1, 11.2, 11.3, 19.1 and new 19.2. changes/TASK-143.md states the cost effect.
Tests run (touched only): test_code_job_models, test_migration_code_job_models, test_allowed_models, test_sub_agent_models, test_code_context, test_code_conversation, test_agent_definition, test_guardrails, test_migrations, test_sub_agents, test_code_capabilities, test_retry_layers, test_frontend_fixture, test_changelog, test_code_cli, test_code_guard, test_agents_api, test_turns, test_code_files, test_agent_core, test_code_repos, test_chat, test_tools_no_writer, reasoning and tool_results tests: all pass. Frontend: tsc, eslint, prettier, vitest for definition view and help pass. Full check not run (lead runs it after merge).

Lead: review approved with two text should-fixes, fixed in 09088049 (ask_model text, docstrings, regenerated client). Merge conflict in the template uv.lock resolved by regenerating the wheel hash.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Code agents have models.jobs (compaction, chat_compaction, advisor, judge, search, files, goal_verifier); each unset job uses the chat model; models.summary no longer applies to code agents and a migration clears it; checks, meter purposes, UI and docs updated. Verified by job-model and migration tests, 558 touched tests in review.
<!-- SECTION:FINAL_SUMMARY:END -->
