---
id: TASK-66.16
title: Retention of the audit rows of code reads
status: Done
assignee:
  - '@claude'
created_date: '2026-11-28 17:32'
updated_date: '2026-12-09 04:08'
labels: []
dependencies: []
documentation:
  - docs/design-code-first.md
parent_task_id: TASK-66
priority: medium
type: task
ordinal: 93000
---

## Description

<!-- SECTION:DESCRIPTION:BEGIN -->
The executor writes one `tool_audit` row for each call from code, also a read (design-code-first 10.2, TASK-66.5). A code agent makes more calls than a turn. An event agent at 1 invocation per second with 10 reads writes 864,000 rows per day, each with its request JSON. The app never deletes `tool_audit` rows, so the database on the HA host grows with no limit. The review of TASK-66.5 (finding S2) asked for a retention rule.

Scope: the permitted read rows of origin `code`. Rows of HA changes, of audited tools and of denied calls stay as they are now.
<!-- SECTION:DESCRIPTION:END -->

## Acceptance Criteria
<!-- AC:BEGIN -->
- [x] #1 The app deletes permitted read rows of origin `code` by a rule with an age limit, a row cap, or both, and the rule has a setting with a default
- [x] #2 Rows of HA changes, audited (`manage`) tools and denied calls of any origin are never deleted by the rule
- [x] #3 The pruning runs in the background and does not block a tool call or the audit write of a call
- [x] #4 Tests prove the age or cap limit, and that the kept row kinds survive the pruning
- [x] #5 design-code-first 10.2 and docs/api.md state the retention rule
<!-- AC:END -->

## Implementation Plan

<!-- SECTION:PLAN:BEGIN -->
1. Migration (timestamp version): tool_audit.code_read flag (1 = permitted read from code, set by the executor; backfill of legacy rows by read tool names), partial indexes for the prune, table code_retention (per agent: turns_through, calls_through marks), removal of code_wakes and code_fingerprints rows of deleted agents.
2. Executor: set code_read for a permitted call from code that is no HA change, no audited tool and no write.
3. Setting code_retention (one object, operator only, so that TASK-208.4 moves it as a unit): audit_read_days, audit_reads_per_agent, turn_days, turns_per_agent, trace_days, shadow_write_days, with defaults.
4. code/retention.py: background prune task (hourly, small batches, one short transaction each, a sleep between batches). Rules: audit read rows by age and cap; code_turns with code_turn_chats, code_turn_tool_calls and the wake: invocation rows by age and cap (keep running turns, the newest turn of a live agent, the global max id, pinned turns); code_turn_tool_calls by trace age; code_shadow_writes by age; blocked code_fingerprints over a cap; rows of deleted agents (cap 0, code_wakes and code_fingerprints at once in delete_agent).
5. Inspect: trace of a pruned turn returns a pruned state; a turn with a pruned tool call index says so; Trace.tsx shows a neutral note.
6. Tests (age, cap, kept kinds, deleted agents, inspect), benchmark of 1,000,000 rows (gated), docs (design-code-first 10.2, api.md), changelog fragment, report.
<!-- SECTION:PLAN:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From TASK-66.7: the table code_shadow_writes also has no age limit or row cap. Cover it here as well as the code audit rows.

From the TASK-66.8.1 review (S3, N4): add the tables code_turns, code_fingerprints and code_wakes of migration 1450 to the retention. code_turns has no limit (one row for each turn, with the full wake JSON). code_fingerprints keeps at most 200 rows for each agent, but the blocked rows have no limit. No table has a foreign key or a cleanup on agent removal: pending_agents returns the code_wakes row of a deleted agent at each 30 s tick.

From the TASK-71 review (S4): add the tables code_turn_tool_calls and code_turn_chats of migration 1480 to the retention, and the turn rows of code agents in invocations (source 'wake:'). code_turn_tool_calls has no prune. It is a trace index: each row holds a preview of at most 2,000 characters of the arguments and of the result, and one turn holds at most 2,000 rows (turns.max_tool_calls default 400). So one turn holds at most about 8 MB, and about 1.6 MB at the default limit. The full calls stay in the tree (.hagent/history/ at code_turns.history_commit), so a prune of the index loses only the trace view of old turns. code_turn_chats has one small row for each chat message. Delete the code_turn_chats rows of a turn with its code_turns row (foreign key turn_id).

2026-12-08 backlog review: TASK-204 is merged into this task: include code_turns and code_turn_tool_calls (AC of TASK-204: removal by age or a cap per agent, and the inspect API and UI handle a removed turn).

Built on branch code-retention (commit 113de6ff): migration 20261209024912 (tool_audit.code_read, partial index, code_retention marks, legacy pass state), executor flag, code/retention.py (background prune, batches of 1,000 rows, 50 ms pause), operator setting code_retention, deletes of code_wakes and code_fingerprints with the agent, inspect 410 invocation_pruned and calls_pruned, Trace view state. Tests: test_code_retention.py 13 passed; related suites pass after mise run setup; npm run check passes. Benchmark: 1,000,000 rows in 71.6 s, longest batch 115 ms, longest write wait 110 ms. Not merged; report with open questions to the lead.

Fix round of the review (branch code-retention, after a merge of main): S1: the executor writes the audit row of a recorded shadow write with code_read = 0, so it stays while its code_shadow_writes row points at it. A read-path service call without shadow stays a permitted read (code_read = 1), as design 10.2 now states. S2: chosen rule: the turn cap can delete turns inside the 366-day window of the cost report; their cost moves to the path none, and the totals stay. api.md, design 11.3 and the setting text state it; a test pins it. S3: test for the read-path flag, live and shadow, with a prune 15 days later. N1: the turn tests use wake_store.start_turn, end_turn and turn_rows.add_tool_calls; a run_once test reads the stored setting through SettingsComponent. N2: docstring of pruned_turn. N3: one sentence in api.md. N4: the pacing limit is stated in api.md, design 11.3 and the setting defaults; the floor stays 100. N5: TASK-214 is not in this branch; name code_chat_posts in the follow-up task of Q1. N6: no change. The legacy pass is unchanged (optional item 4 of S1 not done). Tests: 631 passed, 2 skipped in the related suites.
<!-- SECTION:NOTES:END -->

## Final Summary

<!-- SECTION:FINAL_SUMMARY:BEGIN -->
Background retention (CodeRetention component) for tool_audit read rows of code (code_read flag plus a legacy pass by tool name), code_turn_tool_calls, code_turns/code_turn_chats/wake invocations, code_shadow_writes, blocked fingerprints, and rows of deleted agents; batches of 1,000 with pauses; setting code_retention (operator-only, floors). HA changes, manage tools and denied calls never go. Inspect answers 410 for a pruned turn. Review and fix round done; follow-ups TASK-214. Full check: 5169 passed.
<!-- SECTION:FINAL_SUMMARY:END -->
