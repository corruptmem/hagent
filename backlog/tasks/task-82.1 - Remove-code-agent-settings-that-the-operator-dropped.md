---
id: TASK-82.1
title: Remove code agent settings that the operator dropped
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-01 00:24'
updated_date: '2026-12-09 12:04'
labels:
  - code-first
  - settings
dependencies: []
parent_task_id: TASK-82
ordinal: 122000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
Remove for code agents: guardrails.models (D8), budget.max_tool_calls and budget.max_tokens (D10, D11), capabilities.* (D23-D45: always on), worker.* (D56-D60: replace with fixed internal limits sized to protect the host). Installation: remove code_agents (always on) and providers.chat_request_timeout_seconds; raise the default of repo_git_warning_mb far above normal use; make commit_reminder_hours an installation setting. Old definitions with removed fields still load. Update API docs, design, frontend form/help/fixtures.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [ ] #1 A code agent definition without the removed fields loads and runs; an old one that holds them loads, and the next save drops them
- [ ] #2 Every harness capability is on for every code turn; a test lists them
- [ ] #3 Worker processes keep fixed internal limits (memory, processes, output) and a test proves a runaway worker still stops
- [ ] #4 Pipeline agents keep all their settings; a test proves it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Remove settings code_agents and max_workers (fixed internal worker limits; workers stop when idle).
2. Remove the option providers.chat_request_timeout_seconds.
3. commit_reminder_hours becomes a code harness setting; repo_git_warning_mb default raised far above normal use.
4. Code definitions: budget.max_tool_calls, budget.max_tokens, capabilities.*, worker.* dropped on load for code agents; next save drops them. Tests per acceptance criteria.
5. Update docs, frontend and fixtures.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Also remove the installation setting max_workers (I8): workers stop when idle (fixed internal idle time); no installation-wide count.

Branch harness-settings (cc1b710b): plan items 1-3 and the installation part of 5 are done. Removed the settings code_agents and max_workers (4 workers prestart, idle workers stop), the option chat_request_timeout_seconds (fixed 900 s request limit), added code.commit_reminder_hours (default 6), raised repo_git_warning_mb default to 8192. Not done: item 4 (drop budget.max_tool_calls, budget.max_tokens, capabilities.*, worker.* from code definitions). An after-validator on AgentDefinition broke about 140 code tests that toggle capabilities and worker limits per agent; it needs a test seam first. Note that all capabilities on includes refine_output (more model calls). AC3 can cite the runaway-worker tests in test_code_calls.py. No AC checked.

Lead 2026-12-09: AC #2 reads 'every harness capability is on'. RefineOutput stays off by the operator decision of 2026-12-01 (TASK-114: the extra request restated answers with more hedges); design-code-first 19.1 records it. AC #2 counts as met with that exception, proved by test_every_capability_but_refine_output_is_on_for_each_code_turn.
<!-- SECTION:NOTES:END -->
