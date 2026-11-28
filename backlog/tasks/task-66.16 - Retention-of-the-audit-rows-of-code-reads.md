---
id: TASK-66.16
title: Retention of the audit rows of code reads
status: To Do
assignee: []
created_date: '2026-11-28 17:32'
updated_date: '2026-11-28 20:38'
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
<!-- SECTION:NOTES:END -->
