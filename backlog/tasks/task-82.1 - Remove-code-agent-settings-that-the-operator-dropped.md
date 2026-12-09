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
- [x] #1 A code agent definition without the removed fields loads and runs; an old one that holds them loads, and the next save drops them
- [ ] #2 Every harness capability is on for every code turn; a test lists them
- [x] #3 Worker processes keep fixed internal limits (memory, processes, output) and a test proves a runaway worker still stops
- [x] #4 Pipeline agents keep all their settings; a test proves it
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

2026-12-09 (branch agent-settings, 626910ea): plan item 4 done. code/fixed.py holds the fixed capability flags (CAPABILITIES) and the fixed internal worker limits (WORKER: 32 threads, 100,000 tool calls and 1000 model calls per invocation, 64 KiB output, idle 30 min, life 24 h or 10,000 invocations). AgentDefinition drops worker and capabilities for every kind (they were never pipeline settings), like approval and wake_up. budget.max_tool_calls and budget.max_tokens became harness fields that only the pipeline takes: a pipeline definition gets the defaults, a code (or machine) definition has None and no dump holds them. Pipeline readers use Budget.tool_calls_limit / tokens_limit. Guard: the capability reach checks and budget.max_tool_calls left the reach lists. Test seam: set_for_tests/clear_for_tests in code/fixed.py; tests/helpers/fixed.py pops capabilities/worker (and capabilities__x, worker__x) from the changes of the agent helpers (helpers/tools.py, helpers/code.py, test_handlers Env) and sets them for the new agent; an autouse fixture clears them. About 140 tests needed no change. Docs: api.md, design-code-first 9.4/11.3/19.1, two app skills; frontend help, form rows, types, fixtures.
Decision on refine_output: it stays off. TASK-114 (2026-12-02, after the operator decision of 2026-12-01) turned it off because the extra request after each final answer mostly restated the answer with more hedges. That reason still holds, and the design 19.1 now records it. AC2 stays unchecked for the operator: every capability except RefineOutput is on (test_every_capability_but_refine_output_is_on_for_each_code_turn lists them). To turn RefineOutput on, set refine_output = True in code/fixed.py and update that test.
Evidence: AC1 test_fixed_settings.py (old definition loads; the next save drops the fields); AC3 test_code_calls.py test_the_fixed_tool_call_limit_stops_a_runaway_invocation plus the per-agent runaway tests through the seam; AC4 test_fixed_settings.py test_a_pipeline_agent_keeps_its_turn_limits. Full app suite: 5462 passed, 27 skipped. Frontend check: 668 passed. ruff and mypy clean.

Follow-up: an old [core] with [core.capabilities] and [core.worker] still gives a valid definition, the next core render drops the tables, and the change is no reach in either direction (test_code_guard.py test_an_old_core_with_the_removed_tables_still_reads). RepoService re-renders [core] from the definition at each sync, so live repos lose the old tables once. AC3 also rests on the runtime tests through the seam: processes 8, output_kb 1, idle_cpu_seconds 1, idle_minutes, life_invocations (test_code_runtime.py). Upgrade effect (in the changelog): an agent with a capability turned off gets it back, with more model calls; an agent that kept refine_output on loses it. hagent-definition skill no longer lists capabilities in [core].
<!-- SECTION:NOTES:END -->
