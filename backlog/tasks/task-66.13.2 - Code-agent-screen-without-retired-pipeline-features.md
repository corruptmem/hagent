---
id: TASK-66.13.2
title: Code agent screen without retired pipeline features
status: Done
assignee:
  - '@claude'
created_date: '2026-11-29 13:22'
updated_date: '2026-11-29 19:24'
labels:
  - code-first
dependencies: []
parent_task_id: TASK-66.13
priority: high
ordinal: 103000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The agent screen of a code agent still shows the features that design-code-first section 18 retires or replaces for code agents: pipeline, rules, handlers, backtests, trials, fallback and minimum wake-up, rollback, the analysis workspace, the private store, memory, forks, sub-agents, reviews, definition versions, and definition fields and tool permissions that the code runtime does not read. Remove them from the view of kind code. Keep what still applies (for example HA scope, knowledge store attachments, budgets, models, turns limits, shadow mode, invocations, cost), and edit it where the code runtime reads it. Replace the Workspace tab with the Code tab of TASK-66.13.1. Pipeline agents keep the full view.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 A code agent's screen shows no tab, field or action for a retired feature
- [x] #2 Each definition field that the editor shows for a code agent is read by the code runtime (a test or a list in the implementation notes proves it)
- [x] #3 Pipeline agents keep the full view, and a test proves it
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Keep/remove table from design-code-first 18 and the code runtime (greps of code/, repos/, tools/executor CODE_TOOL_NAMES, tools/scope, sandbox effective_limits, scheduler, router).
2. Tabs for kind code: remove Pipeline, Rules, Versions; Workspace is already Code. Direct URLs of removed tabs redirect to the definition and send no pipeline request. Keep Chat, Invocations, Approvals, Changes to HA, Cost, Schedules (agent.toml declarations feed the scheduler), Permissions (HA scope), Test, Definition.
3. Definition form for kind code: hide the retired controls (rollback, pipeline change limit, sub-agent depth, memory/manage/skill/workspace/sandbox tool groups, workspace eviction, tool_results, history, sandbox.runs_per_turn, skills, retrieval, knowledge inject_main, budget.max_tokens, wake_up, summary.instructions). The form keeps the full definition, so a save keeps the hidden values.
4. Vitest: code agent shows exactly the kept field set and no retired tab; save keeps hidden values; pipeline agent keeps every field and tab.
5. Docs: frontend/README.md, CHANGELOG Unreleased. mise run check, commit, notes.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
Merged impl2 (backlog files only) into task-66.13.1 first.
Keep/remove table (design-code-first 18 plus greps of the code runtime):
- Tabs for kind code: removed Pipeline, Rules, Versions (PIPELINE_ONLY_TABS in agentTabs.ts); Workspace replaced by Code (TASK-66.13.1). Kept Chat, Invocations, Approvals, Changes to HA, Cost, Schedules (code/declarations puts agent.toml schedules into the same scheduler), Definition, Permissions (HA scope, tools/scope.agent_scope), Test (TASK-68).
- Direct URLs /pipeline, /rules, /rules/{id}, /versions of a code agent: PipelineOnly opens the definition and sends no pipeline, rules or versions request (test).
- Chat of a code agent: no Run review now / Compact now (reviews replaced by the [wake] schedule, own compaction by the harness).
- Fields hidden for kind code (RETIRED_FOR_CODE in src/definitionKinds.ts), with the reader that makes them pipeline-only: guardrails.max_pipeline_changes_per_day and guardrails.rollback (pipeline/rollback), guardrails.sub_agent_depth (sub-agents not offered), tools.memory/manage/skill/workspace/sandbox (not in CODE_TOOL_NAMES or TURN_TOOLS), workspace.eviction (workspace/files only), tool_results.* and history.* (turns/ only), skills (pipeline prompt; code skills live in .agents/skills), retrieval.* and knowledge[].inject_main (turns/prompt only), budget.max_tokens (turns/runner; code uses turns.max_tokens), wake_up.* (replaced by wake reasons), summary.instructions (agents/prompts, epoch summaries).
- Fields kept, with the code reader: name, kind, mode, instructions, operator_instructions (repos/render, code/conversation); models.chat/summary/cache_lifetime (code/conversation); guardrails.models, max_chain_depth, max_model_calls (guardrails/runtime, code/calls); guardrails.max_outputs/output_keys/output_platforms (code/declarations); inputs.*, outputs (tools/scope.agent_scope widens the read scope and names write targets for every kind); result.* (code/contract); tools.self (output.set is in group self), tools.knowledge, tools.peer, tools.ha.* (executor groups of CODE_TOOL_NAMES); workspace.quota_mb (code/runtime.quota_of, tree quota); sandbox.* (sandbox.effective_limits of the worker; runs_per_turn bounds the test runs of code/test_runs and the one-off runs of code/oneoff); worker.*, turns.* (code runtime and waker); knowledge store and access (knowledge tools); approval.* (executor); assist.enabled (router); budget.daily_usd, max_tool_calls (meter, code/conversation); concurrency.* (router); on_failure.* (router); scheduling.* (scheduler, code/declarations); peers.* (peers).
- The form keeps the whole definition in the draft, so a save keeps each hidden value (test compares the PUT body). FormSection reset paths leave out the hidden sections for kind code. KnowledgeEditor has injectMain (false for code).
Tests: frontend/src/screens/CodeAgentScreen.test.tsx (11): exact tab lists for both kinds, redirects with no pipeline request, chat actions, the shown field set equals the kept list, save keeps hidden values, pipeline agent keeps every field.
Docs: frontend/README.md, hagent/CHANGELOG.md Unreleased.

Fix round (review66.13, commit 410dc1b):
- S1: sandbox.runs_per_turn is shown for kind code again (removed from RETIRED_FOR_CODE). code/test_runs.py and code/oneoff.py count each test run and one-off run toward it. The kept-list test in CodeAgentScreen.test.tsx now asserts sandbox.runs_per_turn, models.summary, assist.enabled and tools.self. The field help (help.ts, docs/api.md) says code test and one-off runs count.
- N5: scheduler/component.py _wake_trigger returns None for kind code, and _fire_wake drops a stored wake job of a code agent. Before, each interval stored a refused invocation (code_source_unsupported). Test: test_scheduler.py test_a_code_agent_has_no_wake_up_job (fails without the fix).
- N3 and N4 left as they are (brief).
Checks: ruff, ruff format, mypy, npm run check (417 vitest) pass. CodeAgentScreen.test.tsx: 11 tests.

Verified: mise run check on impl2 after the merges (3639 passed, 11 skipped; integration 57 + 10; frontend 421), plus an independent hc review and a fix round. sandbox.runs_per_turn stays shown (the code runtime reads it); the scheduler makes no wake-up job for code agents.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The code agent screen hides the Pipeline, Rules and Versions tabs, the review and compaction actions and the definition fields that the code runtime does not read; hidden values are kept on save; pipeline agents keep the full screen. Verified: mise run check on impl2 after the merges (3639 passed, 11 skipped; integration 57 + 10; frontend 421), plus an independent hc review and a fix round.
<!-- SECTION:FINAL_SUMMARY:END -->
