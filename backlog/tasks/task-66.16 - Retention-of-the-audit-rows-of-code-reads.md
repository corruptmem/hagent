---
id: TASK-66.16
title: Retention of the audit rows of code reads
status: To Do
assignee: []
created_date: '2026-11-28 17:32'
updated_date: '2026-12-08 16:56'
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
- [ ] #1 The app deletes permitted read rows of origin `code` by a rule with an age limit, a row cap, or both, and the rule has a setting with a default
- [ ] #2 Rows of HA changes, audited (`manage`) tools and denied calls of any origin are never deleted by the rule
- [ ] #3 The pruning runs in the background and does not block a tool call or the audit write of a call
- [ ] #4 Tests prove the age or cap limit, and that the kept row kinds survive the pruning
- [ ] #5 design-code-first 10.2 and docs/api.md state the retention rule
<!-- AC:END -->

## Implementation Notes

<!-- SECTION:NOTES:BEGIN -->
From TASK-66.7: the table code_shadow_writes also has no age limit or row cap. Cover it here as well as the code audit rows.

From the TASK-66.8.1 review (S3, N4): add the tables code_turns, code_fingerprints and code_wakes of migration 1450 to the retention. code_turns has no limit (one row for each turn, with the full wake JSON). code_fingerprints keeps at most 200 rows for each agent, but the blocked rows have no limit. No table has a foreign key or a cleanup on agent removal: pending_agents returns the code_wakes row of a deleted agent at each 30 s tick.

From the TASK-71 review (S4): add the tables code_turn_tool_calls and code_turn_chats of migration 1480 to the retention, and the turn rows of code agents in invocations (source 'wake:'). code_turn_tool_calls has no prune. It is a trace index: each row holds a preview of at most 2,000 characters of the arguments and of the result, and one turn holds at most 2,000 rows (turns.max_tool_calls default 400). So one turn holds at most about 8 MB, and about 1.6 MB at the default limit. The full calls stay in the tree (.hagent/history/ at code_turns.history_commit), so a prune of the index loses only the trace view of old turns. code_turn_chats has one small row for each chat message. Delete the code_turn_chats rows of a turn with its code_turns row (foreign key turn_id).

2026-12-08 backlog review: TASK-204 is merged into this task: include code_turns and code_turn_tool_calls (AC of TASK-204: removal by age or a cap per agent, and the inspect API and UI handle a removed turn).
<!-- SECTION:NOTES:END -->
