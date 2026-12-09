---
id: TASK-214
title: >-
  Retention of the other code agent rows: code invocations, dry-run shadow audit
  rows, llm.ask/decide audit rows
status: In Progress
assignee:
  - '@claude'
created_date: '2026-12-09 03:20'
updated_date: '2026-12-09 06:40'
labels:
  - app
  - code-agents
dependencies:
  - TASK-66.16
priority: low
ordinal: 274000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
From TASK-66.16 open questions (lead decisions 2026-12-09): code_invocations (stdout/stderr of each code invocation) and the event, chat and test invocations rows of code agents grow with no limit: give them the turn rule (turn_days / turns_per_agent). The dry_run audit rows of shadow writes are not HA changes: prune them with shadow_write_days. The audit rows of llm.ask and llm.decide from code are not HA changes (their cost is in provider_calls): treat them as reads for the retention rule. No VACUUM: SQLite reuses the free pages.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 code_invocations and the non-wake invocations rows of code agents follow the turn rule, with Report and budgets unchanged (test)
- [x] #2 Dry-run shadow audit rows go with shadow_write_days; llm.ask/llm.decide audit rows follow the read rule (test)
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. code/retention.py: code_invocations, the invocations rows of code agents that are not turn rows (source not wake:%, not queued or running) and the posts of code_chat_posts with no turn follow the turn rule: older than turn_days, or past the newest turns_per_agent rows of the agent. The cap never deletes a row newer than CAP_FLOOR_DAYS (8 days: the readers look back at most 7 days) and never an invocation row that a provider call names (the cost report keeps its paths). A pinned post stays.
2. prune_turn_batch: the posts of a deleted turn go with it, except a pinned post.
3. prune_shadow_batch: the dry_run audit row of a would-be write goes when no shadow row of its call names it any more.
4. Executor: llm.ask and llm.decide from code get code_read=1; LEGACY_READ_TOOLS gets both (TASK-66.16 is unreleased, so the legacy pass covers every earlier row).
5. No settings/ change. Docs: retention.py docstring, design 10.2/11.3. Changelog fragment. Tests in test_code_retention.py.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From the 66.16 fix round (N5): include code_chat_posts in the rule.

Implemented in code/retention.py (_KINDS, other_cutoff, prune_other_batch, _prune_other; prune_turn_batch takes the posts and answered chat messages of a turn; prune_shadow_batch takes the dry_run audit row with the last shadow row of its call) and tools/executor.py (CODE_MODEL_TOOLS: llm.ask/llm.decide from code get code_read=1; LEGACY_READ_TOOLS has both, TASK-66.16 is unreleased). Decisions: the cap never deletes a row of the last 8 days (CAP_FLOOR_DAYS; logs.errors reads 7 days); the cap keeps each invocation that a provider call names (cost report by_path unchanged); a chat invocation that a turn answered goes only with that turn; a deleted agent loses its other rows at once except invocations with provider calls (after turn_days). No settings/ change. No new index: invocations_agent, code_invocations_agent, code_chat_posts_agent, provider_calls_invocation and the code_turn_chats key serve the queries.
Not covered: dry_run audit rows of test-mode dry runs (no shadow row) stay; router last_result reads the newest ok row of a source key, so a source key quiet for more than turn_days loses its fallback result.
Tests (slot bb3): test_code_retention, test_tool_executor, test_code_calls, test_code_shadow, test_http_server, test_frontend_fixture, test_migrations, test_migration_*, test_import_cycles, test_code_snapshot_loss, test_code_chat: 664 passed, 2 skipped. ruff and mypy strict clean.

Fix round (review rb3): S3: a deleted code agent keeps its row in code_retention (hold_agent) while it has invocation rows, so other_agents finds it and its provider-named invocations go after turn_days. New test test_a_deleted_agent_keeps_its_paid_invocations_for_turn_days. N6: new test test_a_chat_message_of_a_kept_and_a_deleted_turn_stays. N7: prune_other_batch keeps the top rowid of each table. N8: design 11.3 and api.md say that the cap can make the summary counts of ranges older than 8 days smaller. N5: fragment names code.code_retention. Open: a code agent deleted before this change with only provider-named invocation rows has no code_retention row, so its rows stay.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
code_invocations, the other invocation rows of code agents and posts with no turn now follow turn_days/turns_per_agent (cap floor 8 days, provider-named invocations and pinned posts kept); turn posts and answered chat messages go with their turn; dry_run shadow audit rows go with their last shadow row; llm.ask/llm.decide audit rows from code are reads. Verified by four new tests in test_code_retention.py (cost report and provider calls unchanged) and the cross-cutting suites. Stays In Progress for lead review.
<!-- SECTION:FINAL_SUMMARY:END -->
