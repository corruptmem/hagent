---
id: TASK-147
title: Move the run mode out of the agent repository; approvals for recorded writes
status: Done
assignee:
  - '@builder'
created_date: '2026-12-04 13:27'
updated_date: '2026-12-04 16:30'
labels:
  - app
  - shadow
dependencies: []
priority: medium
ordinal: 190000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
TASK-146 hid shadow mode from agent-visible text, but a code agent's agent.toml still holds [core].mode = "shadow", which the agent and its code can read, and the guard judge question names core.mode. Also, in shadow mode a call that needs approval is refused (approval_required) where a live call waits for the approver. Make the mode an operator record outside the agent repository (for example in the app DB with the other operator records, shown and set in the UI and API), remove it from agent.toml with a migration, and give recorded writes the same approval flow as live writes (the approver sees that the write is recorded only).
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 No file in the agent repository holds the run mode; a migration removes [core].mode from existing agent.toml files and keeps each agent's mode
- [x] #2 The operator sets and sees the mode in the UI and the management API as before; changing it needs no agent commit
- [x] #3 The guard judge prompt and its reasons do not name the mode
- [x] #4 In shadow mode, a call that needs approval waits for the approver as in live mode; the approval request tells the approver the write will be recorded only; the agent sees the same results as in live mode
- [x] #5 The scan test of TASK-146 also checks agent.toml and the guard texts; docs updated
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Mode stays an operator field of the agent definition in the app DB (versions, UI, API unchanged). Add mode to NOT_IN_CORE in repos/render.py: the [core] rendering leaves it out, and definition_data takes it from the current definition, so an accepted [core] and a core request never change it.
2. Migration: the start sync of each code agent re-renders [core] without mode and commits it as operator (no rendered_part_restored event, the written record matches). A mode change gives the same core bytes, so no commit. Test both.
3. Guard: drop core.mode from the wider-reach judge question and from wider_reach().
4. Executor: remove the shadow approval_required refusal. Run the approval hook before the shadow step, so a shadow call waits for the approver (or gets approval_pending for operator.request_call) as in live mode, then the shadow step records it (output.set runs). Calls from code stay refused in both modes.
5. Approvals: summarize() adds an operator-only line that the write is recorded only when ctx.shadow; the agent-visible decision data does not hold the summary.
6. Tests: test_shadow_invisible scans a rendered agent.toml and the guard texts; test_code_shadow approval tests (turn call waits and is recorded, request_call files, output.set, summary line, agent result same as live); render/guard tests updated.
7. Docs: design-code-first 7.1 and 16, design.md, api.md; changes/TASK-147.md.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the TASK-150 review: with own outputs now real in shadow mode, an approval rule on output.set makes the shadow approval gap (approval_required) matter for own outputs too. AC4 must cover output.set.

Implemented on branch task-147.

Part (a): the mode stays a field of the agent definition (the operator record in the app DB, with versions; UI and API unchanged). render.NOT_IN_CORE now holds mode, so [core] of agent.toml leaves it out and definition_data takes it from the current definition: an accepted [core] or a core request cannot change it (a mode key that the agent writes is ignored, and the sync writes the core back). A mode change gives the same core bytes: no commit. Migration of existing agents: the start sync re-renders each code agent's [core] without mode as an operator commit, with no rendered_part_restored event (the written record matches the old part). No DB migration was needed for the mode. Guard: the wider-reach question and wider_reach() no longer name core.mode.

Part (b): the executor gets Tool.shadow_action before the approval. refuse fails at once (no approver sees a request that cannot run). Then the approval hook runs in both modes; a record call sends Prepared.recorded_only. The approval row gets recorded=1 (migration 20261204160511_approval_recorded_only, ALTER TABLE ADD COLUMN, no revert needed) and summarize() adds RECORDED_ONLY_LINE. The agent never sees summary or recorded (decision_data and the pending-request prompt hold neither). The replay of an accepted recorded request runs with force_shadow (stays recorded after a switch to live), and ApprovalService.approved() refuses with approval_stale when a recorded request meets a call that would not be recorded. output.set (shadow_action run) gets a normal approval and runs for real. Calls from code keep approval_required in both modes.

Tests: test_shadow_invisible (agent.toml of a shadow agent equals a live one, no mode key; guard module texts and default questions do not name the mode), test_code_shadow (same approval flow and results in both modes, output.set approval, refused shared-store write reaches no approver), test_operator_requests (recorded request, live request has no line, stays recorded after switch to live, gate refuses a non-recorded run, waiting call tells the approver), test_code_repos (mode not in repo, mode change makes no commit, sync removes the mode of an old core), test_code_guard updated. Touched test files run via the test slot: 1389 passed, 3 skipped (test_approvals, test_code_capabilities, test_code_guard, test_code_repos, test_code_shadow, test_guardrails_rollback, test_manage_changes, test_operator_requests, test_tools_no_writer, test_shadow_invisible, test_tool_executor, test_code_async_approvals, test_chat_approvals, test_api_approvers, test_code_calls, test_migrations, test_shadow_overlay, test_changelog, test_manage_tools, test_turns, test_code_turn_tools, test_code_conversation). ruff, ruff format and mypy strict (501 files) pass. Full check not run.

Not done / for the lead: old git commits and .hagent history keep mode = "shadow" (no history rewrite; documented in design-code-first 16). A judge question that an agent copied into its own [judge] table stays. Audit rows do not carry the approval ID (same as live). Frontend unchanged: the summary carries the recorded-only line in the Requests tab, notification and chat.

Follow-up after the self-review: (1) checked that the production replay (approvals/delivery.py run_call) returns ToolResult.to_data(), and that the brain folder and the update entries hold no approval summary. (2) test_code_guard: the sync that removes the mode from an old [core] asks no judge, and the agent keeps the mode. (3) A recorded request and a live request of the same call are two requests: the pending lookup in ApprovalService._file and the unique index approval_requests_open_key now include recorded (same migration), so after a switch to live the call files a new request. Rerun: test_operator_requests, test_approvals, test_code_async_approvals, test_chat_approvals, test_migrations, test_migration_operator_requests, test_code_shadow, test_code_guard, test_code_repos, test_shadow_invisible, test_changelog: 381 passed, 1 skipped. mypy strict and ruff pass.

Lead: review B1 (downgrade could run an accepted recorded write) fixed with a revert file and tests; deviation accepted (wait-mode finished requests stay as they were).
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
The run mode is no longer in agent.toml (operator record in the definition, startup rewrite as an operator commit, guard texts cleaned); in shadow mode a call that needs approval waits for the approver as in live mode and an accepted recorded write is only recorded; revert file for the migration. Verified by test_shadow_invisible, shadow and operator request tests, the migration tests, a review and the fix.
<!-- SECTION:FINAL_SUMMARY:END -->
